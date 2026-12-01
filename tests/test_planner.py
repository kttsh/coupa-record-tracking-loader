import itertools
from typing import Any

import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.plan_file import AttemptState, PlanFile
from coupa_record_tracking_loader.planner import (
    IdBounds,
    PlanError,
    fetch_bounds,
    make_plan,
    split_ranges,
)
from tests.conftest import ClientFactory, Harness, ScenarioFactory, scenario_resources


def test_split_ranges() -> None:
    assert split_ranges(5, 14, 4) == [(5, 8), (9, 12), (13, 14)]
    assert split_ranges(5, 8, 4) == [(5, 8)]
    assert split_ranges(7, 7, 100) == [(7, 7)]
    assert split_ranges(8, 7, 100) == []


def test_plan_starts_at_min_id_and_ends_at_max_id(harness: Harness) -> None:
    harness.chunk = 100
    fake = harness.fake()
    ids = fake.data["purchase_order_lines"].ids
    plan = harness.plan(["purchase_order_lines"]).plan
    ranges = [(r.id_from, r.id_to) for r in plan.ranges]
    assert ranges[0][0] == ids[0], "1からではなく最小idから始める"
    assert ranges[-1][1] == ids[-1], "最後の範囲の上限は最大id"
    assert all(hi - lo + 1 <= 100 for lo, hi in ranges)
    assert all(b[0] == a[1] + 1 for a, b in itertools.pairwise(ranges)), "隙間なく並ぶ"


def test_plan_records_resources_and_pending_attempts(harness: Harness) -> None:
    plan_file = harness.plan()
    plan = PlanFile.load(plan_file.path).plan
    assert set(plan.resources) == {"purchase_orders", "purchase_order_lines", "users"}
    assert plan.resources["purchase_order_lines"].parent_id_key == "order-header-id"
    assert plan.source_instance_id == "fake"
    assert plan.code_version == "test"
    for rng in plan.ranges:
        assert len(rng.attempts) == 1
        att = rng.current
        assert (att.state, att.id_from, att.load_cycle_id) == (
            AttemptState.PENDING,
            rng.id_from,
            None,
        )


def test_refresh_range_is_clamped_to_existing_ids(harness: Harness) -> None:
    ids = harness.fake().data["purchase_orders"].ids
    plan = harness.plan(["purchase_orders"], id_from=ids[10], id_to=ids[-1] + 1000).plan
    assert [(r.id_from, r.id_to) for r in plan.ranges] == [(ids[10], ids[-1])]
    plan = harness.plan(["purchase_orders"], id_from=1, id_to=ids[5]).plan
    assert [(r.id_from, r.id_to) for r in plan.ranges] == [(ids[0], ids[5])]


def test_refresh_range_outside_ids_makes_no_range(harness: Harness) -> None:
    ids = harness.fake().data["purchase_orders"].ids
    plan = harness.plan(["purchase_orders"], id_from=ids[-1] + 1).plan
    assert plan.ranges == []


def test_rejects_reversed_refresh_range(harness: Harness) -> None:
    with pytest.raises(PlanError, match="大きい"):
        harness.plan(["purchase_orders"], id_from=10, id_to=5)


def test_empty_resource_makes_no_range(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(users={"count": 0}), clock=clock)
    plan = make_plan(
        make_client(fake),
        [scenario_resources()["users"]],
        clock=clock,
        code_version="test",
        source_instance_id="fake",
    )
    assert plan.ranges == []


def test_bounds_queries_count_as_pages(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    bounds = fetch_bounds(make_client(fake), scenario_resources()["purchase_orders"])
    ids = fake.data["purchase_orders"].ids
    assert bounds == IdBounds(min_id=ids[0], max_id=ids[-1])
    # 最大id、最小id、それを超えるidが無いことの確かめ2回
    assert fake.served_pages("purchase_orders") == 4
    gets = [r.url.params for r in fake.requests if r.method == "GET"]
    assert [(p["dir"], p["limit"]) for p in gets[:2]] == [("desc", "1"), ("asc", "1")]
    assert gets[2]["id[gt]"] == str(ids[-1])
    assert gets[3]["id[lt]"] == str(ids[0])


@pytest.mark.parametrize("page", [1, 2])
def test_ignored_order_by_on_bounds_is_caught(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory, page: int
) -> None:
    """order_byが無視されると、最大でないidを最大idとみなしてしまう。確かめの問い合わせで気づく。"""
    faults: list[dict[str, Any]] = [
        {"resource": "purchase_orders", "kind": "ignore_order_by", "page": page}
    ]
    fake = FakeCoupa(make_scenario(faults=faults), clock=clock)
    with pytest.raises(PlanError, match="order_by"):
        fetch_bounds(make_client(fake), scenario_resources()["purchase_orders"])
