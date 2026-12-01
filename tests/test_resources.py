import json
from pathlib import Path
from typing import Any

import pytest

from coupa_record_tracking_loader.resources import (
    ResourceConfig,
    ResourcesError,
    load_resources,
    load_resources_file,
    resources_from_rows,
    select_resources,
)
from coupa_record_tracking_loader.settings import Settings

ROOT = Path(__file__).parents[1]
EXAMPLE_RESOURCES = ROOT / "examples" / "resources.json"
API_KEYS = ROOT / "config" / "api_keys.json"


def row(name: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "resource": name,
        "bronze_table": name,
        "api_path": f"/api/{name}",
        "parent_resource": None,
        "parent_id_column": None,
        "status_field": "status",
        "lookback_lags_hours": [2, 26],
        "full_load_cycle_days": 14,
        "full_load_chunk_ids": 50000,
        "refetch_grace_minutes": 180,
        "refetch_max_per_run": 2000,
        "active": True,
        "note": None,
    }
    return {**base, **overrides}


def test_example_has_the_14_loadable_resources() -> None:
    resources = load_resources_file(EXAMPLE_RESOURCES, API_KEYS)
    loadable = [r.resource for r in resources.values() if r.loadable]
    assert len(resources) == 20, "record_tracking_resourcesの初期値（設計書付録）の写し"
    assert len(loadable) == 14
    assert "invoice_lines" not in loadable, "親に埋め込まれて取り込まれる子はロードしない"


def test_example_matches_the_ddl_columns() -> None:
    ddl = (ROOT / "docs" / "record-tracking-ddl.sql").read_text(encoding="utf-8")
    block = ddl.split("record_tracking_resources` (")[1].split(")\nOPTIONS")[0]
    columns = [line.split()[0] for line in block.strip().splitlines()]
    rows = json.loads(EXAMPLE_RESOURCES.read_text(encoding="utf-8"))
    assert all(list(r) == columns for r in rows)


def test_example_matches_the_fake_scenario() -> None:
    """既定の設定（SOURCE=fake）で全リソースを取得できるように、api_pathを偽のCoupaと合わせる。"""
    scenario = json.loads((ROOT / "examples" / "fake_scenario.json").read_text(encoding="utf-8"))
    resources = load_resources_file(EXAMPLE_RESOURCES, API_KEYS)
    for r in resources.values():
        if r.loadable:
            assert scenario["resources"][r.resource]["api_path"] == r.api_path


def test_fields_come_from_the_config() -> None:
    resources = load_resources_file(EXAMPLE_RESOURCES, API_KEYS)
    assert resources["purchase_order_lines"].fields == [
        "id",
        "updated-at",
        "status",
        "order-header-id",
    ]
    assert resources["users"].fields == ["id", "updated-at"]


def test_api_keys_can_be_overridden() -> None:
    keys = {"default": {"updated_at_key": "updated_at"}, "resources": {"a": {"parent_id_key": "p"}}}
    resources = resources_from_rows([row("a", parent_resource="b"), row("b")], keys)
    assert resources["a"].fields == ["id", "updated_at", "status", "p"]
    assert resources["b"].parent_id_key is None


def test_child_with_api_path_needs_parent_key() -> None:
    with pytest.raises(ResourcesError, match="parent_id_key"):
        resources_from_rows([row("lines", parent_resource="orders")], {})


def test_rejects_unknown_resource_in_api_keys() -> None:
    with pytest.raises(ResourcesError, match="無いリソース"):
        resources_from_rows([row("a")], {"resources": {"zzz": {}}})


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"active": "yes"}, "active"),
        ({"full_load_chunk_ids": 0}, "1以上"),
        ({"full_load_chunk_ids": "x"}, "整数"),
        ({"api_path": "api/a"}, "/で始め"),
        ({"bronze_table": None}, "bronze_table"),
    ],
)
def test_rejects_bad_rows(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ResourcesError, match=message):
        resources_from_rows([row("a", **overrides)], {})


def test_bigquery_int64_as_string_is_read() -> None:
    resources = resources_from_rows([row("a", full_load_chunk_ids="1000")], {})
    assert resources["a"].full_load_chunk_ids == 1000


def test_roundtrip_through_plan_file_dict() -> None:
    config = load_resources_file(EXAMPLE_RESOURCES, API_KEYS)["purchase_order_lines"]
    assert ResourceConfig.from_dict(json.loads(json.dumps(config.to_dict()))) == config


def test_select_resources() -> None:
    resources = load_resources_file(EXAMPLE_RESOURCES, API_KEYS)
    assert len(select_resources(resources, None)) == 14
    picked = select_resources(resources, ["users", "invoices", "users"])
    assert [r.resource for r in picked] == ["users", "invoices"]
    with pytest.raises(ResourcesError) as exc:
        select_resources(resources, ["nope", "invoice_lines"])
    assert "nope（設定にありません）" in str(exc.value)
    assert "invoice_lines（active" in str(exc.value)


def test_load_resources_from_file_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    resources = load_resources(Settings.from_env({}))
    assert "purchase_orders" in resources
