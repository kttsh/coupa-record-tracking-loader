from urllib.parse import parse_qs

import httpx
import pytest

from coupa_record_tracking_loader.auth import TokenError, TokenProvider
from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from tests.conftest import ClientFactory, ScenarioFactory

HOUR = 3600.0


@pytest.fixture
def fake(make_scenario: ScenarioFactory, clock: FakeClock) -> FakeCoupa:
    return FakeCoupa(make_scenario(), clock=clock)


def provider(make_client: ClientFactory, target: FakeCoupa | httpx.BaseTransport) -> TokenProvider:
    tokens = make_client(target).tokens
    assert isinstance(tokens, TokenProvider)
    return tokens


def test_fetches_with_client_credentials_and_waits_5_seconds(
    make_client: ClientFactory, fake: FakeCoupa, clock: FakeClock
) -> None:
    tokens = provider(make_client, fake)
    assert tokens.token() == "fake-token-1"
    assert clock.sleeps == [5.0]

    request = fake.requests[0]
    form = parse_qs(request.content.decode())
    assert (request.method, request.url.path) == ("POST", "/oauth2/token")
    assert form["grant_type"] == ["client_credentials"]
    assert form["scope"] == ["core.purchase_order.read"]


def test_reuses_token(make_client: ClientFactory, fake: FakeCoupa, clock: FakeClock) -> None:
    tokens = provider(make_client, fake)
    tokens.token()
    clock.advance(19 * HOUR)
    assert tokens.token() == "fake-token-1"
    assert fake.tokens_issued == 1


def test_refreshes_after_20_hours(
    make_client: ClientFactory, fake: FakeCoupa, clock: FakeClock
) -> None:
    tokens = provider(make_client, fake)
    tokens.token()
    clock.advance(20 * HOUR)
    assert tokens.token() == "fake-token-2"
    assert clock.sleeps == [5.0, 5.0]


def test_refreshes_before_short_expiry(make_client: ClientFactory, clock: FakeClock) -> None:
    issued: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        issued.append(f"t{len(issued) + 1}")
        return httpx.Response(200, json={"access_token": issued[-1], "expires_in": 600})

    tokens = provider(make_client, httpx.MockTransport(handler))
    assert tokens.token() == "t1"
    clock.advance(600 - 60 - 5)  # 期限の60秒前。取得後の5秒の待ちを含める
    assert tokens.token() == "t2"


def test_invalidate_forces_refetch(make_client: ClientFactory, fake: FakeCoupa) -> None:
    tokens = provider(make_client, fake)
    tokens.token()
    tokens.invalidate()
    assert tokens.token() == "fake-token-2"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": "invalid_client"}),
        httpx.Response(200, json={"token_type": "bearer"}),
        httpx.Response(200, json={"access_token": "", "expires_in": 100}),
        httpx.Response(200, text="<html>"),
    ],
)
def test_bad_token_responses(make_client: ClientFactory, response: httpx.Response) -> None:
    tokens = provider(make_client, httpx.MockTransport(lambda _: response))
    with pytest.raises(TokenError):
        tokens.token()


def test_token_endpoint_errors_are_retried(
    make_client: ClientFactory, clock: FakeClock
) -> None:
    responses = iter(
        [httpx.Response(503), httpx.Response(200, json={"access_token": "t", "expires_in": 86399})]
    )
    tokens = provider(make_client, httpx.MockTransport(lambda _: next(responses)))
    assert tokens.token() == "t"


def test_secret_not_in_repr(make_client: ClientFactory, fake: FakeCoupa) -> None:
    tokens = provider(make_client, fake)
    tokens.token()
    text = repr(tokens)
    assert "client-secret-value" not in text
    assert "fake-token" not in text
