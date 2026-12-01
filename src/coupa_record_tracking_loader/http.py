"""Coupaへの呼び出し。

- `httpx.Client`を1つ使い回す。`Accept: application/json`とタイムアウトを明示する
- プロセス全体で1つの`RateLimiter`を通す
- 応答を`match`文で「成功」「トークンを取り直す」「再試行」「失敗」に分ける
- 429・5xx・接続の失敗は、指数バックオフとゆらぎで再試行する。Retry-Afterがあればそれに従う
- 401は、トークンを取り直して1回だけやり直す

ログにはAuthorizationやトークンを出さない。
"""

import json
import logging
import random
import threading
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Protocol

import httpx

from coupa_record_tracking_loader.clock import Clock

log = logging.getLogger(__name__)

USER_AGENT = "coupa-record-tracking-loader"
CONNECT_TIMEOUT_SECONDS = 15.0

RETRYABLE_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
"""再試行する例外。ConnectError・ReadErrorはNetworkError、ReadTimeoutはTimeoutExceptionの派生。"""


class Action(StrEnum):
    OK = "ok"
    REFRESH_TOKEN = "refresh_token"
    RETRY = "retry"
    FAIL = "fail"


def classify(resp: httpx.Response) -> Action:
    match resp.status_code:
        case 200:
            return Action.OK
        case 401:
            return Action.REFRESH_TOKEN
        case 429 | 500 | 502 | 503 | 504:
            return Action.RETRY
        case _:
            return Action.FAIL


class RequestFailed(Exception):
    """再試行しても成功しなかった呼び出し。"""

    def __init__(self, message: str, *, status_code: int | None, attempts: int) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts


def build_http_client(
    base_url: str, *, timeout_seconds: float, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """プロキシは環境変数`HTTPS_PROXY`から`httpx`が読む。"""
    return httpx.Client(
        base_url=base_url,
        transport=transport,
        timeout=httpx.Timeout(
            timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        ),
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        follow_redirects=False,
    )


class RateLimiter:
    """呼び出しの間隔を`1 / rps`秒以上あける。rpsがNoneなら制限しない。"""

    def __init__(self, rps: float | None, clock: Clock) -> None:
        self._interval = 0.0 if rps is None else 1.0 / rps
        self._clock = clock
        self._next_at: float | None = None
        self._lock = threading.Lock()

    def acquire(self) -> None:
        if self._interval == 0:
            return
        with self._lock:
            now = self._clock.monotonic()
            if self._next_at is not None and now < self._next_at:
                self._clock.sleep(self._next_at - now)
                now = self._next_at
            self._next_at = now + self._interval


@dataclass(slots=True, frozen=True, kw_only=True)
class RetryPolicy:
    max_retries: int = 8
    """最初の1回に加えて、再試行する回数。"""
    base_delay: float = 1.0
    max_delay: float = 120.0
    max_retry_after: float = 600.0
    """Retry-Afterに従って待つ上限。"""

    def backoff(self, retry_no: int, rng: random.Random) -> float:
        """`retry_no`回目（1始まり）の再試行の前に待つ秒数。上限の半分に、残り半分のゆらぎを足す。"""
        cap = min(self.max_delay, self.base_delay * 2 ** (retry_no - 1))
        return cap / 2 + rng.uniform(0, cap / 2)


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Retry-Afterを秒に直す。秒数とHTTPの日付の両方を受ける。読めなければNone。"""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        at = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    return max((at - now).total_seconds(), 0.0)


@dataclass(slots=True)
class CallStats:
    """呼び出しの回数。ロードの記録の`api_calls`と`http_errors`に使う。"""

    api_calls: int = 0
    """送った回数（再試行を含む）。"""
    http_errors: int = 0
    """200以外の応答と、接続の失敗の数。"""


@dataclass(slots=True, frozen=True)
class Exchange:
    response: httpx.Response
    attempts: int
    """この応答を得るまでに送った回数。"""
    elapsed: float
    """待ちを含めた秒数。"""


@dataclass(slots=True)
class HttpSender:
    """レート制限と再試行を付けて送る。401や404などはそのまま返し、扱いは呼び出し側が決める。"""

    client: httpx.Client
    limiter: RateLimiter
    policy: RetryPolicy
    clock: Clock
    rng: random.Random = field(default_factory=random.Random)
    stats: CallStats = field(default_factory=CallStats)

    def send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Exchange:
        started = self.clock.monotonic()
        attempt = 0
        while True:
            attempt += 1
            self.limiter.acquire()
            self.stats.api_calls += 1
            request = self.client.build_request(
                method, url, params=params, data=data, headers=headers
            )
            retry_after: float | None = None
            status_code: int | None = None
            try:
                resp = self.client.send(request)
            except RETRYABLE_ERRORS as e:
                self.stats.http_errors += 1
                problem = f"{type(e).__name__}: {e}"
            else:
                if resp.status_code != 200:
                    self.stats.http_errors += 1
                if classify(resp) is not Action.RETRY:
                    return Exchange(resp, attempt, self.clock.monotonic() - started)
                status_code = resp.status_code
                problem = f"HTTP {resp.status_code}"
                retry_after = parse_retry_after(resp.headers.get("Retry-After"), self.clock.now())

            if attempt > self.policy.max_retries:
                raise RequestFailed(
                    f"{method} {request.url.path}: 再試行の上限（{self.policy.max_retries}回）を"
                    f"超えました。最後は{problem}",
                    status_code=status_code,
                    attempts=attempt,
                )
            if retry_after is not None:
                delay = min(retry_after, self.policy.max_retry_after)
            else:
                delay = self.policy.backoff(attempt, self.rng)
            log.warning(
                "%s %s: %s。%.1f秒待って再試行します（%d回目）",
                method,
                request.url.path,
                problem,
                delay,
                attempt,
                extra={"event": "retry", "path": request.url.path, "attempt": attempt},
            )
            self.clock.sleep(delay)


class TokenSource(Protocol):
    def token(self) -> str: ...

    def invalidate(self) -> None: ...


@dataclass(slots=True, frozen=True)
class JsonResult:
    body: Any
    attempts: int
    elapsed: float
    size: int = 0
    """応答の本文のバイト数。`fields`の効きを測るのに使う（scripts/probe.py）。"""


class CoupaClient:
    """トークンを付けてGETし、JSONを返す。"""

    def __init__(self, sender: HttpSender, tokens: TokenSource) -> None:
        self.sender = sender
        self.tokens = tokens

    @property
    def stats(self) -> CallStats:
        return self.sender.stats

    def get_json(self, path: str, params: dict[str, str]) -> JsonResult:
        attempts = 0
        started = self.sender.clock.monotonic()
        refreshed = False
        while True:
            exchange = self.sender.send(
                "GET",
                path,
                params=params,
                headers={"Authorization": f"Bearer {self.tokens.token()}"},
            )
            attempts += exchange.attempts
            resp = exchange.response
            match classify(resp):
                case Action.OK:
                    return JsonResult(
                        _decode_json(resp, path, attempts),
                        attempts,
                        self.sender.clock.monotonic() - started,
                        len(resp.content),
                    )
                case Action.REFRESH_TOKEN if not refreshed:
                    log.warning("GET %s: 401。トークンを取り直して再試行します", path)
                    self.tokens.invalidate()
                    refreshed = True
                case _:
                    raise RequestFailed(
                        f"GET {path}: HTTP {resp.status_code}: {_snippet(resp)}",
                        status_code=resp.status_code,
                        attempts=attempts,
                    )


def _decode_json(resp: httpx.Response, path: str, attempts: int) -> Any:
    try:
        return resp.json()
    except json.JSONDecodeError, UnicodeDecodeError:
        content_type = resp.headers.get("Content-Type", "")
        raise RequestFailed(
            f"GET {path}: JSONでない応答です（Content-Type: {content_type}）: {_snippet(resp)}",
            status_code=resp.status_code,
            attempts=attempts,
        ) from None


def _snippet(resp: httpx.Response, limit: int = 300) -> str:
    text = resp.text.replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"
