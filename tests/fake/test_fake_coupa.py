import json
import time
from typing import Any

import httpx
import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FAKE_BASE_URL, TOKEN_EXPIRES_IN, FakeCoupa
from coupa_record_tracking_loader.fake.scenario import load_scenario
from tests.conftest import EXAMPLE_SCENARIO, ScenarioFactory


def connect(fake: FakeCoupa) -> httpx.Client:
    """トークンを取り、Authorizationを付けたクライアントを返す。"""
    client = httpx.Client(base_url=FAKE_BASE_URL, transport=fake.transport())
    token = client.post(
        "/oauth2/token",
        data={"grant_type": "client_credentials", "client_id": "id", "client_secret": "s"},
    ).json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})
    return client


def list_ids(client: httpx.Client, path: str, params: dict[str, Any]) -> list[int]:
    resp = client.get(path, params=params)
    assert resp.status_code == 200, resp.text
    return [r["id"] for r in resp.json()]


@pytest.fixture
def fake(make_scenario: ScenarioFactory, clock: FakeClock) -> FakeCoupa:
    return FakeCoupa(make_scenario(), clock=clock)


# --- トークン ---


def test_token_endpoint(fake: FakeCoupa) -> None:
    client = httpx.Client(base_url=FAKE_BASE_URL, transport=fake.transport())
    resp = client.post(
        "/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": "id",
            "client_secret": "s",
            "scope": "core.purchase_order.read",
        },
    )
    body = resp.json()
    assert resp.status_code == 200
    assert body["expires_in"] == TOKEN_EXPIRES_IN
    assert body["access_token"]


def test_requires_valid_token(fake: FakeCoupa, clock: FakeClock) -> None:
    client = httpx.Client(base_url=FAKE_BASE_URL, transport=fake.transport())
    assert client.get("/api/users").status_code == 401

    client = connect(fake)
    assert client.get("/api/users").status_code == 200
    clock.advance(TOKEN_EXPIRES_IN)
    assert client.get("/api/users").status_code == 401


def test_returns_xml_without_accept_json(fake: FakeCoupa) -> None:
    client = connect(fake)
    del client.headers["Accept"]
    resp = client.get("/api/users")
    assert resp.headers["Content-Type"] == "application/xml"


def test_unknown_path_is_404(fake: FakeCoupa) -> None:
    assert connect(fake).get("/api/nothing").status_code == 404


# --- 一覧 ---


def test_keyset_page(fake: FakeCoupa) -> None:
    ids = fake.data["purchase_orders"].ids
    client = connect(fake)
    got = list_ids(
        client,
        "/api/purchase_orders",
        {"id[gt]": ids[9], "id[lt_or_eq]": ids[29], "order_by": "id", "dir": "asc", "limit": 50},
    )
    assert got == ids[10:30]


def test_limit_is_capped_at_50(fake: FakeCoupa) -> None:
    got = list_ids(connect(fake), "/api/purchase_orders", {"limit": 500})
    assert got == fake.data["purchase_orders"].ids[:50]


def test_max_and_min_id(fake: FakeCoupa) -> None:
    ids = fake.data["purchase_orders"].ids
    client = connect(fake)
    params = {"order_by": "id", "limit": 1}
    assert list_ids(client, "/api/purchase_orders", {**params, "dir": "desc"}) == [ids[-1]]
    assert list_ids(client, "/api/purchase_orders", {**params, "dir": "asc"}) == [ids[0]]


def test_other_operators(fake: FakeCoupa) -> None:
    ids = fake.data["users"].ids
    got = list_ids(connect(fake), "/api/users", {"id[gt_or_eq]": ids[3], "id[lt]": ids[6]})
    assert got == ids[3:6]


def test_fields_selects_keys(fake: FakeCoupa) -> None:
    client = connect(fake)
    fields = json.dumps(["id", "updated-at", "status", "order-header-id"])
    resp = client.get("/api/purchase_order_lines", params={"fields": fields, "limit": 5})
    assert all(r.keys() == {"id", "updated-at", "status", "order-header-id"} for r in resp.json())

    full = client.get("/api/purchase_order_lines", params={"limit": 5}).json()
    assert all("created-by" in r for r in full)


def test_fields_nested(fake: FakeCoupa) -> None:
    fields = json.dumps(["id", {"created-by": ["login"]}])
    resp = connect(fake).get("/api/users", params={"fields": fields, "limit": 1})
    assert resp.json()[0].keys() == {"id", "created-by"}
    assert resp.json()[0]["created-by"].keys() == {"login"}


@pytest.mark.parametrize(
    "params",
    [{"id[gt]": "x"}, {"dir": "up"}, {"order_by": "updated-at"}, {"fields": "id"}],
)
def test_bad_request(fake: FakeCoupa, params: dict[str, str]) -> None:
    assert connect(fake).get("/api/users", params=params).status_code == 400


# --- 障害 ---


def fault_fake(make_scenario: ScenarioFactory, clock: FakeClock, **fault: Any) -> FakeCoupa:
    return FakeCoupa(make_scenario(faults=[{"resource": "purchase_orders", **fault}]), clock=clock)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_errors_on_given_page(
    make_scenario: ScenarioFactory, clock: FakeClock, status: int
) -> None:
    fake = fault_fake(make_scenario, clock, kind=str(status), page=2, times=2)
    client = connect(fake)
    assert client.get("/api/purchase_orders").status_code == 200
    assert client.get("/api/purchase_orders").status_code == status
    assert client.get("/api/purchase_orders").status_code == status
    assert client.get("/api/purchase_orders").status_code == 200
    assert client.get("/api/users").status_code == 200, "ほかのリソースには起こさない"
    assert fake.served_pages("purchase_orders") == 2


@pytest.mark.parametrize(("retry_after", "expected"), [(None, None), (7, "7")])
def test_429(
    make_scenario: ScenarioFactory, clock: FakeClock, retry_after: int | None, expected: str | None
) -> None:
    fake = fault_fake(make_scenario, clock, kind="429", page=1, retry_after=retry_after)
    resp = connect(fake).get("/api/purchase_orders")
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After") == expected


def test_401_revokes_tokens(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    fake = fault_fake(make_scenario, clock, kind="401", page=1)
    client = connect(fake)
    assert client.get("/api/purchase_orders").status_code == 401
    assert client.get("/api/users").status_code == 401, "古いトークンは使えない"
    assert connect(fake).get("/api/purchase_orders").status_code == 200


@pytest.mark.parametrize(
    ("kind", "error"),
    [("connect_error", httpx.ConnectError), ("read_timeout", httpx.ReadTimeout)],
)
def test_transport_errors(
    make_scenario: ScenarioFactory, clock: FakeClock, kind: str, error: type[Exception]
) -> None:
    client = connect(fault_fake(make_scenario, clock, kind=kind, page=1))
    with pytest.raises(error):
        client.get("/api/purchase_orders")
    assert client.get("/api/purchase_orders").status_code == 200


def test_unlimited_fault(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    client = connect(fault_fake(make_scenario, clock, kind="connect_error", page=1, times=None))
    for _ in range(20):
        with pytest.raises(httpx.ConnectError):
            client.get("/api/purchase_orders")


def test_unsorted(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    fake = fault_fake(make_scenario, clock, kind="unsorted", page=1)
    ids = list_ids(connect(fake), "/api/purchase_orders", {"order_by": "id"})
    assert ids == sorted(ids, reverse=True)


def test_out_of_range(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    fake = fault_fake(make_scenario, clock, kind="out_of_range", page=1)
    upper = fake.data["purchase_orders"].ids[9]
    ids = list_ids(connect(fake), "/api/purchase_orders", {"id[lt_or_eq]": upper})
    assert ids[-1] == upper + 1


def test_ignore_fields(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    fake = fault_fake(make_scenario, clock, kind="ignore_fields", page=1, times=1)
    client = connect(fake)
    params = {"fields": json.dumps(["id"]), "limit": 1}
    assert "created-by" in client.get("/api/purchase_orders", params=params).json()[0]
    assert client.get("/api/purchase_orders", params=params).json()[0].keys() == {"id"}


def test_ignore_order_by(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    fake = fault_fake(make_scenario, clock, kind="ignore_order_by", page=1)
    ids = list_ids(connect(fake), "/api/purchase_orders", {"order_by": "id", "dir": "asc"})
    assert ids != sorted(ids)


# --- 例のシナリオ ---


def test_example_scenario_is_fast_to_drain() -> None:
    """14リソースを数千件ずつ作り、全件を50件ずつ取り出しても数秒で終わる。"""
    started = time.perf_counter()
    fake = FakeCoupa(load_scenario(EXAMPLE_SCENARIO))
    client = connect(fake)
    assert len(fake.data) == 14
    for data in fake.data.values():
        got: list[int] = []
        last = 0
        while True:
            ids = list_ids(
                client,
                data.spec.api_path,
                {"id[gt]": last, "order_by": "id", "dir": "asc", "limit": 50},
            )
            got.extend(ids)
            if len(ids) < 50:
                break
            last = ids[-1]
        assert got == data.ids
    assert time.perf_counter() - started < 5


# --- 発注ヘッダに埋め込んだ明細、id[in] ---


def test_id_in(fake: FakeCoupa) -> None:
    ids = fake.data["users"].ids
    wanted = [ids[7], ids[2], ids[20]]
    got = list_ids(connect(fake), "/api/users", {"id[in]": ",".join(map(str, wanted))})
    assert got == sorted(wanted)


def test_embedded_children(make_scenario: ScenarioFactory, clock: FakeClock) -> None:
    lines = {
        "parent": {
            "resource": "purchase_orders",
            "field": "order-header-id",
            "embedded_as": "order-lines",
        }
    }
    fake = FakeCoupa(make_scenario(purchase_order_lines=lines), clock=clock)
    fields = json.dumps(["id", {"order-lines": ["id"]}])
    headers = connect(fake).get("/api/purchase_orders", params={"fields": fields}).json()
    expected: dict[int, list[int]] = {}
    for line in fake.data["purchase_order_lines"].records:
        expected.setdefault(line["order-header-id"], []).append(line["id"])
    for header in headers:
        assert header.keys() == {"id", "order-lines"}
        assert [line["id"] for line in header["order-lines"]] == expected.get(header["id"], [])
    assert "order-lines" not in fake.data["purchase_orders"].records[0], "元のデータは変えない"


def test_no_embedding_without_embedded_as(fake: FakeCoupa) -> None:
    full = connect(fake).get("/api/purchase_orders", params={"limit": 1}).json()
    assert "order-lines" not in full[0]
