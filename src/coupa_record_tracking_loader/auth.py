"""Coupaのトークン（OAuth 2.0のclient credentials）。

- 取得したあと5秒待つ。取得の直後に呼ぶと失敗することがあるため
- 有効期限は24時間（`expires_in` 86399秒）だが、Coupaの勧めに従って20時間で取り直す
- 401が返ったときは、呼び出し側（`http.CoupaClient`）が`invalidate`して1回だけ取り直す
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from coupa_record_tracking_loader.clock import Clock
from coupa_record_tracking_loader.http import HttpSender

log = logging.getLogger(__name__)

TOKEN_PATH = "/oauth2/token"
WARMUP_SECONDS = 5.0
REFRESH_AFTER_SECONDS = 20 * 60 * 60
EXPIRY_MARGIN_SECONDS = 60.0


class TokenError(Exception):
    pass


@dataclass(slots=True, kw_only=True)
class TokenProvider:
    sender: HttpSender
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    scopes: str
    clock: Clock
    warmup_seconds: float = WARMUP_SECONDS
    refresh_after_seconds: float = REFRESH_AFTER_SECONDS
    _token: str | None = field(default=None, init=False, repr=False)
    _refresh_at: float = field(default=0.0, init=False)
    fetch_count: int = field(default=0, init=False)

    def token(self) -> str:
        if self._token is None or self.clock.monotonic() >= self._refresh_at:
            self._token = self._fetch()
        return self._token

    def invalidate(self) -> None:
        self._token = None

    def _fetch(self) -> str:
        exchange = self.sender.send(
            "POST",
            TOKEN_PATH,
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "scope": self.scopes,
            },
        )
        resp = exchange.response
        if resp.status_code != 200:
            # 応答の本文には秘密情報が入らないが、念のため状態コードだけを出す
            raise TokenError(f"トークンを取得できません: HTTP {resp.status_code}")
        try:
            body: Any = resp.json()
            token = body["access_token"]
            expires_in = float(body["expires_in"])
        except ValueError, KeyError, TypeError:
            raise TokenError("トークンの応答にaccess_tokenとexpires_inがありません") from None
        if not isinstance(token, str) or not token:
            raise TokenError("トークンの応答のaccess_tokenが空です")

        obtained_at = self.clock.monotonic()
        lifetime = min(self.refresh_after_seconds, max(expires_in - EXPIRY_MARGIN_SECONDS, 0.0))
        self._refresh_at = obtained_at + lifetime
        self.fetch_count += 1
        log.info(
            "トークンを取得しました（有効期限%d秒、%.1f時間後に取り直す）",
            expires_in,
            lifetime / 3600,
            extra={"event": "token", "expires_in": expires_in},
        )
        self.clock.sleep(self.warmup_seconds)
        return token
