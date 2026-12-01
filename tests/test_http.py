import logging
import random
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.http import (
    Action,
    RateLimiter,
    RequestFailed,
    RetryPolicy,
    classify,
    parse_retry_after,
)
from tests.conftest import ClientFactory, ScenarioFactory

WARMUP = 5.0


def faulty(make_scenario: ScenarioFactory, clock: FakeClock, **fault: Any) -> FakeCoupa:
    return FakeCoupa(make_scenario(faults=[{"resource": "users", "page": 1, **fault}]), clock=clock)


def retry_sleeps(clock: FakeClock) -> list[float]:
    """トークンの取得後の5秒を除いた待ち。"""
    sleeps = list(clock.sleeps)
    sleeps.remove(WARMUP)
    return sleeps


# --- 部品 ---


@pytest.mark.parametrize(
    ("status", "action"),
    [
        (200, Action.OK),
        (401, Action.REFRESH_TOKEN),
        (429, Action.RETRY),
        (500, Action.RETRY),
        (502, Action.RETRY),
        (503, Action.RETRY),
        (504, Action.RETRY),
        (400, Action.FAIL),
        (403, Action.FAIL),
        (404, Action.FAIL),
        (501, Action.FAIL),
    ],
)
def test_classify(status: int, action: Action) -> None:
    assert classify(httpx.Response(status)) is action


def test_parse_retry_after() -> None:
    now = datetime(2026, 12, 1, 3, 0, 0, tzinfo=UTC)
    assert parse_retry_after(None, now) is None
    assert parse_retry_after("7", now) == 7.0
    assert parse_retry_after("Tue, 01 Dec 2026 03:00:30 GMT", now) == 30.0
    assert parse_retry_after("Tue, 01 Dec 2026 02:00:00 GMT", now) == 0.0
    assert parse_retry_after("soon", now) is None


def test_backoff_grows_with_jitter_and_cap() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=30.0)
    rng = random.Random(1)
    for retry_no, cap in [(1, 1.0), (2, 2.0), (3, 4.0), (5, 16.0), (6, 30.0), (20, 30.0)]:
        delays = {policy.backoff(retry_no, rng) for _ in range(20)}
        assert all(cap / 2 <= d <= cap for d in delays)
        assert len(delays) > 1, "ゆらぎがある"


def test_rate_limiter_spaces_calls(clock: FakeClock) -> None:
    limiter = RateLimiter(4.0, clock)
    for _ in range(3):
        limiter.acquire()
    assert clock.sleeps == [0.25, 0.25]
    clock.advance(10)
    limiter.acquire()
    assert clock.sleeps == [0.25, 0.25], "間があいていれば待たない"


def test_rate_limiter_disabled(clock: FakeClock) -> None:
    limiter = RateLimiter(None, clock)
    for _ in range(5):
        limiter.acquire()
    assert clock.sleeps == []


# --- 偽のCoupaに対する再試行 ---


def test_success_sends_accept_json(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    client = make_client(fake)
    result = client.get_json("/api/users", {"limit": "3"})
    assert [r["id"] for r in result.body] == fake.data["users"].ids[:3]
    assert result.attempts == 1
    request = fake.requests[-1]
    assert request.headers["Accept"] == "application/json"
    assert request.headers["Authorization"] == "Bearer fake-token-1"
    assert client.stats.api_calls == 2  # トークンと一覧
    assert client.stats.http_errors == 0


@pytest.mark.parametrize("kind", ["500", "502", "503", "504", "connect_error", "read_timeout"])
def test_retries_then_succeeds(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory, kind: str
) -> None:
    client = make_client(faulty(make_scenario, clock, kind=kind, times=2))
    result = client.get_json("/api/users", {})
    assert result.attempts == 3
    assert client.stats.http_errors == 2
    sleeps = retry_sleeps(clock)
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 1.0
    assert 1.0 <= sleeps[1] <= 2.0


def test_429_follows_retry_after(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(faulty(make_scenario, clock, kind="429", retry_after=7))
    assert client.get_json("/api/users", {}).attempts == 2
    assert retry_sleeps(clock) == [7.0]


def test_429_without_retry_after_backs_off(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(faulty(make_scenario, clock, kind="429"))
    client.get_json("/api/users", {})
    [sleep] = retry_sleeps(clock)
    assert 0.5 <= sleep <= 1.0


def test_remote_protocol_error_is_retried(make_client: ClientFactory) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 86399})
        calls += 1
        if calls == 1:
            raise httpx.RemoteProtocolError("接続が切れた", request=request)
        return httpx.Response(200, json=[])

    assert make_client(httpx.MockTransport(handler)).get_json("/api/users", {}).attempts == 2


def test_gives_up_after_max_retries(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(faulty(make_scenario, clock, kind="503", times=None), max_retries=3)
    with pytest.raises(RequestFailed, match="再試行の上限") as exc:
        client.get_json("/api/users", {})
    assert exc.value.status_code == 503
    assert exc.value.attempts == 4
    assert len(retry_sleeps(clock)) == 3


def test_gives_up_on_persistent_connect_error(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(faulty(make_scenario, clock, kind="connect_error", times=None))
    with pytest.raises(RequestFailed, match="ConnectError") as exc:
        client.get_json("/api/users", {})
    assert exc.value.status_code is None


def test_401_refreshes_token_once(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = faulty(make_scenario, clock, kind="401")
    client = make_client(fake)
    result = client.get_json("/api/users", {})
    assert result.attempts == 2
    assert fake.tokens_issued == 2
    assert fake.requests[-1].headers["Authorization"] == "Bearer fake-token-2"


def test_401_twice_fails(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = faulty(make_scenario, clock, kind="401", times=None)
    with pytest.raises(RequestFailed) as exc:
        make_client(fake).get_json("/api/users", {})
    assert exc.value.status_code == 401
    assert fake.tokens_issued == 2


def test_expired_token_is_refreshed_after_20_hours(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    client = make_client(fake)
    client.get_json("/api/users", {})
    clock.advance(20 * 3600)
    client.get_json("/api/users", {})
    assert fake.tokens_issued == 2


def test_other_errors_fail_without_retry(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(FakeCoupa(make_scenario(), clock=clock))
    with pytest.raises(RequestFailed, match="HTTP 404") as exc:
        client.get_json("/api/nothing", {})
    assert exc.value.attempts == 1
    assert retry_sleeps(clock) == []


def test_non_json_response_fails(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    client = make_client(FakeCoupa(make_scenario(), clock=clock))
    client.sender.client.headers["Accept"] = "*/*"
    with pytest.raises(RequestFailed, match="JSONでない応答"):
        client.get_json("/api/users", {})


def test_logs_do_not_contain_secrets(
    make_scenario: ScenarioFactory,
    clock: FakeClock,
    make_client: ClientFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    client = make_client(faulty(make_scenario, clock, kind="503", times=2))
    client.get_json("/api/users", {})
    client.tokens.invalidate()
    client.get_json("/api/users", {})
    assert "再試行" in caplog.text
    for secret in ["fake-token", "client-secret-value", "Bearer"]:
        assert secret not in caplog.text
