import json
import logging
from typing import Any

import httpx
import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.paginate import (
    PAGE_LIMIT,
    Page,
    PageValidationError,
    fetch_range,
    request_template,
)
from coupa_record_tracking_loader.settings import Settings
from coupa_record_tracking_loader.source import open_coupa
from tests.conftest import EXAMPLE_SCENARIO, ClientFactory, ScenarioFactory

FIELDS: list[Any] = ["id", "updated-at", "status", "order-header-id"]


def fetch_all(
    make_client: ClientFactory,
    fake: FakeCoupa,
    resource: str,
    *,
    id_from: int | None = None,
    id_to: int | None = None,
    fields: list[Any] | None = FIELDS,
) -> list[Page]:
    ids = fake.data[resource].ids
    return list(
        fetch_range(
            make_client(fake),
            api_path=fake.data[resource].spec.api_path,
            id_from=ids[0] if id_from is None else id_from,
            id_to=ids[-1] if id_to is None else id_to,
            fields=fields,
        )
    )


def faulty(make_scenario: ScenarioFactory, clock: FakeClock, **fault: Any) -> FakeCoupa:
    faults = [{"resource": "purchase_order_lines", **fault}]
    return FakeCoupa(make_scenario(faults=faults), clock=clock)


def test_fetches_whole_range(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    pages = fetch_all(make_client, fake, "purchase_order_lines")
    got = [r["id"] for p in pages for r in p.records]
    assert got == fake.data["purchase_order_lines"].ids
    # 200件ちょうどなので、最後に空のページを1つ取得して終わる
    assert [p.page_no for p in pages] == [1, 2, 3, 4, 5]
    assert [len(p.records) for p in pages] == [50, 50, 50, 50, 0]
    assert [p.is_last for p in pages] == [False] * 4 + [True]
    assert all(len(p.records) <= PAGE_LIMIT for p in pages)


def test_range_is_inclusive_on_both_ends(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    ids = fake.data["purchase_orders"].ids
    pages = fetch_all(make_client, fake, "purchase_orders", id_from=ids[10], id_to=ids[70])
    assert [r["id"] for p in pages for r in p.records] == ids[10:71]


def test_sends_keyset_query(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    pages = fetch_all(make_client, fake, "purchase_orders", id_from=1000, id_to=5000)
    lists = [r for r in fake.requests if r.method == "GET"]
    first, second = lists[0].url.params, lists[1].url.params
    assert first["id[gt]"] == "999"
    assert first["id[lt_or_eq]"] == "5000"
    assert (first["order_by"], first["dir"], first["limit"]) == ("id", "asc", "50")
    assert json.loads(first["fields"]) == FIELDS
    assert second["id[gt]"] == str(pages[0].last_id)
    assert pages[1].after_id == pages[0].last_id


def test_exactly_full_last_page_fetches_one_empty_page(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    scenario = make_scenario(users={"count": 100, "gap_ratio": 0.0})
    fake = FakeCoupa(scenario, clock=clock)
    pages = fetch_all(make_client, fake, "users", fields=["id", "updated-at"])
    assert [len(p.records) for p in pages] == [50, 50, 0]
    assert pages[-1].last_id is None


def test_empty_range_is_one_empty_page(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    pages = fetch_all(make_client, fake, "purchase_orders", id_from=1, id_to=1000)
    assert [len(p.records) for p in pages] == [0]


def test_page_metadata(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = faulty(make_scenario, clock, kind="503", page=2)
    pages = fetch_all(make_client, fake, "purchase_order_lines")
    assert [p.attempts for p in pages] == [1, 2, 1, 1, 1]
    assert pages[1].elapsed > 0, "再試行の待ちを含む"
    assert pages[1].fetched_at > pages[0].fetched_at
    assert pages[0].fetched_at.tzinfo is not None


def test_stopping_between_pages(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    data = fake.data["purchase_order_lines"]
    pages = fetch_range(
        make_client(fake),
        api_path=data.spec.api_path,
        id_from=data.ids[0],
        id_to=data.ids[-1],
        fields=FIELDS,
    )
    first = next(pages)
    pages.close()
    assert first.page_no == 1
    assert len([r for r in fake.requests if r.method == "GET"]) == 1


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("unsorted", "昇順"),
        ("ignore_order_by", "昇順"),
        ("out_of_range", "上限"),
    ],
)
def test_page_check_failures(
    make_scenario: ScenarioFactory,
    clock: FakeClock,
    make_client: ClientFactory,
    kind: str,
    message: str,
) -> None:
    fake = faulty(make_scenario, clock, kind=kind, page=3)
    ids = fake.data["purchase_order_lines"].ids
    with pytest.raises(PageValidationError, match=message) as exc:
        fetch_all(make_client, fake, "purchase_order_lines", id_to=ids[-30])
    assert exc.value.page_no == 3


def test_ignored_fields_warn_once_and_continue(
    make_scenario: ScenarioFactory,
    clock: FakeClock,
    make_client: ClientFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = faulty(make_scenario, clock, kind="ignore_fields", page=1, times=None)
    pages = fetch_all(make_client, fake, "purchase_order_lines")
    assert sum(len(p.records) for p in pages) == 200
    assert "created-by" in pages[0].unexpected_keys
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "fields" in warnings[0].getMessage()


def test_no_warning_when_fields_work(
    make_scenario: ScenarioFactory,
    clock: FakeClock,
    make_client: ClientFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    pages = fetch_all(make_client, fake, "purchase_order_lines")
    assert all(not p.unexpected_keys for p in pages)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_full_records_without_fields(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    pages = fetch_all(make_client, fake, "users", fields=None)
    assert "created-by" in pages[0].records[0]
    assert "fields" not in fake.requests[-1].url.params


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"id": 1}, "配列"),
        ([1, 2], "オブジェクト"),
        ([{"id": "1"}], "整数"),
        ([{"id": True}], "整数"),
        ([{"id": i} for i in range(1, 52)], "件数"),
        ([{"id": 5}, {"id": 5}], "昇順"),
        ([{"id": 1}], "前ページ"),
    ],
)
def test_malformed_pages(make_client: ClientFactory, body: Any, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 86399})
        return httpx.Response(200, json=body)

    client = make_client(httpx.MockTransport(handler))
    with pytest.raises(PageValidationError, match=message):
        list(fetch_range(client, api_path="/api/x", id_from=2, id_to=100, fields=None))


def test_rejects_reversed_range(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    with pytest.raises(ValueError, match="id_from"):
        fetch_all(make_client, fake, "users", id_from=10, id_to=9)


def test_request_template() -> None:
    template = request_template("/api/purchase_orders", id_to=50000, fields=["id", "updated-at"])
    assert template == (
        "GET /api/purchase_orders?id[gt]={last_id}&id[lt_or_eq]=50000"
        '&order_by=id&dir=asc&limit=50&fields=["id","updated-at"]'
    )


def test_open_coupa_with_fake_source() -> None:
    """SOURCE=fakeなら、資格情報なしで偽のCoupaから取得できる。"""
    settings = Settings.from_env({"FAKE_SCENARIO": str(EXAMPLE_SCENARIO)})
    client = open_coupa(settings)
    pages = list(
        fetch_range(
            client,
            api_path="/api/asn/headers",
            id_from=1,
            id_to=10**9,
            fields=["id", "updated-at", "status"],
        )
    )
    assert sum(len(p.records) for p in pages) == 500
