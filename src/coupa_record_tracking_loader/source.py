"""取得元の組み立て。`SOURCE`で、偽のCoupaと本物のCoupaを切り替える。

取得、検査、再開の処理は、どちらでも同じ`CoupaClient`を使う。違いは次だけである。

| | `SOURCE=fake` | `SOURCE=coupa` |
| --- | --- | --- |
| transport | `httpx.MockTransport`（偽のCoupa） | 既定（`HTTPS_PROXY`を読む） |
| 資格情報 | 要らない | `.env`の値 |
| トークンの取得後の待ち | なし | 5秒 |
| 秒間の上限 | `RATE_LIMIT_RPS`を指定したときだけ | `RATE_LIMIT_RPS`（既定5） |
"""

import httpx

from coupa_record_tracking_loader.auth import WARMUP_SECONDS, TokenProvider
from coupa_record_tracking_loader.clock import Clock, SystemClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.fake.scenario import ScenarioError, load_scenario
from coupa_record_tracking_loader.http import (
    CoupaClient,
    HttpSender,
    RateLimiter,
    RetryPolicy,
    build_http_client,
)
from coupa_record_tracking_loader.settings import Settings, Source

FAKE_CREDENTIAL = "fake"


class SourceError(Exception):
    """取得元を組み立てられない（偽のCoupaのシナリオが読めないなど）。"""


def open_coupa(
    settings: Settings,
    *,
    clock: Clock | None = None,
    transport: httpx.BaseTransport | None = None,
) -> CoupaClient:
    """`transport`を渡すと、`SOURCE`に関わらずそれを使う（テスト用）。"""
    clock = clock or SystemClock()
    fake = settings.source is Source.FAKE
    if fake and transport is None:
        try:
            scenario = load_scenario(settings.fake_scenario)
        except ScenarioError as e:
            raise SourceError(str(e)) from e
        transport = FakeCoupa(scenario, clock=clock).transport()

    sender = HttpSender(
        client=build_http_client(
            settings.coupa_base_url,
            timeout_seconds=settings.http_timeout_seconds,
            transport=transport,
        ),
        limiter=RateLimiter(settings.rate_limit_rps, clock),
        policy=RetryPolicy(max_retries=settings.max_retries),
        clock=clock,
    )
    tokens = TokenProvider(
        sender=sender,
        client_id=settings.coupa_client_id or FAKE_CREDENTIAL,
        client_secret=settings.coupa_client_secret or FAKE_CREDENTIAL,
        scopes=settings.coupa_scopes or "",
        clock=clock,
        warmup_seconds=0.0 if fake else WARMUP_SECONDS,
    )
    return CoupaClient(sender, tokens)
