from datetime import UTC, datetime
from typing import Any

import pytest

from coupa_record_tracking_loader.clock import parse_utc, utc_iso
from coupa_record_tracking_loader.rows import RowError, to_rts_row
from tests.conftest import resource_config

LINES = resource_config(
    "purchase_order_lines", parent_resource="purchase_orders", parent_id_key="order-header-id"
)
NOW = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


def convert(record: dict[str, Any], resource: Any = LINES) -> dict[str, Any]:
    return to_rts_row(
        record,
        resource=resource,
        source_instance_id="mssa-prd",
        load_cycle_id="019",
        load_datetime=NOW,
        page_no=3,
    ).to_json()


def test_converts_to_utc_and_keeps_parent() -> None:
    row = convert(
        {
            "id": 7,
            "updated-at": "2026-11-25T13:05:12+09:00",
            "status": "issued",
            "order-header-id": 5,
        }
    )
    assert row == {
        "source_instance_id": "mssa-prd",
        "resource": "purchase_order_lines",
        "id": 7,
        "src_updated_at": "2026-11-25T04:05:12.000000Z",
        "src_status": "issued",
        "src_parent_id": 5,
        "http_status": 200,
        "load_datetime": "2026-12-01T03:00:00.000000Z",
        "load_cycle_id": "019",
        "load_type": "full_load",
        "page_no": 3,
    }


def test_resource_without_status_and_parent() -> None:
    users = resource_config("users", status_field=None)
    row = convert({"id": 1, "updated-at": "2026-11-25T13:05:12Z", "status": "x"}, users)
    assert (row["src_status"], row["src_parent_id"]) == (None, None)


def test_null_status_and_parent_are_kept_as_null() -> None:
    row = convert({"id": 1, "updated-at": "2026-11-25T13:05:12+09:00", "status": None})
    assert (row["src_status"], row["src_parent_id"]) == (None, None)


@pytest.mark.parametrize(
    "record",
    [
        {"id": 1},
        {"id": 1, "updated-at": "2026-11-25T13:05:12"},
        {"id": 1, "updated-at": "yesterday"},
        {"id": 1, "updated-at": "2026-11-25T13:05:12Z", "status": 3},
        {"id": 1, "updated-at": "2026-11-25T13:05:12Z", "order-header-id": "5"},
    ],
)
def test_rejects_bad_records(record: dict[str, Any]) -> None:
    with pytest.raises(RowError):
        convert(record)


def test_utc_iso_sorts_like_time() -> None:
    a = datetime(2026, 1, 1, 0, 0, 5, tzinfo=UTC)
    b = datetime(2026, 1, 1, 0, 0, 5, 500000, tzinfo=UTC)
    assert utc_iso(a) < utc_iso(b)
    assert parse_utc(utc_iso(b)) == b
    with pytest.raises(ValueError, match="タイムゾーン"):
        utc_iso(datetime(2026, 1, 1))  # noqa: DTZ001
