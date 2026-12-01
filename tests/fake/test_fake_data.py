from datetime import datetime, timedelta

import pytest

from coupa_record_tracking_loader.fake.data import generate
from coupa_record_tracking_loader.fake.scenario import Scenario, ScenarioError
from tests.conftest import ScenarioFactory


def test_ids_start_from_id_start_and_have_gaps(make_scenario: ScenarioFactory) -> None:
    data = generate(make_scenario())["purchase_orders"]
    assert len(data.ids) == 120
    assert data.ids[0] >= 1001
    assert data.ids == sorted(set(data.ids))
    assert data.ids[-1] - data.ids[0] + 1 > len(data.ids), "欠番がある"
    assert [r["id"] for r in data.records] == data.ids


def test_timestamps_are_jst_strings(make_scenario: ScenarioFactory) -> None:
    for record in generate(make_scenario())["purchase_orders"].records:
        updated = datetime.fromisoformat(record["updated-at"])
        created = datetime.fromisoformat(record["created-at"])
        assert record["updated-at"].endswith("+09:00")
        assert updated.utcoffset() == timedelta(hours=9)
        assert created <= updated


def test_status_field_only_when_configured(make_scenario: ScenarioFactory) -> None:
    data = generate(make_scenario())
    assert all("status" in r for r in data["purchase_orders"].records)
    assert all("status" not in r for r in data["users"].records)


def test_children_reference_existing_parents(make_scenario: ScenarioFactory) -> None:
    data = generate(make_scenario())
    parent_ids = set(data["purchase_orders"].ids)
    assert all(r["order-header-id"] in parent_ids for r in data["purchase_order_lines"].records)


def test_same_scenario_same_data(make_scenario: ScenarioFactory) -> None:
    assert generate(make_scenario()) == generate(make_scenario())


def test_records_have_fields_beyond_tracking_ones(make_scenario: ScenarioFactory) -> None:
    record = generate(make_scenario())["purchase_orders"].records[0]
    assert {"created-by", "custom-fields"} <= record.keys()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"resources": {"x": {"api_path": "/x", "count": 1, "id_start": 1, "seed": 1}}}, "/api/"),
        ({"resources": {"x": {"api_path": "/api/x", "count": 1, "seed": 1}}}, "id_start"),
        (
            {
                "resources": {
                    "x": {"api_path": "/api/x", "count": 1, "id_start": 1, "seed": 1},
                },
                "faults": [{"kind": "418", "page": 1}],
            },
            "kind",
        ),
        (
            {
                "resources": {
                    "x": {
                        "api_path": "/api/x",
                        "count": 1,
                        "id_start": 1,
                        "seed": 1,
                        "parent": {"resource": "y", "field": "y-id"},
                    }
                }
            },
            "parent",
        ),
    ],
)
def test_invalid_scenarios_are_rejected(raw: dict[str, object], message: str) -> None:
    with pytest.raises(ScenarioError, match=message):
        Scenario.from_dict(raw)
