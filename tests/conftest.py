from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.scenario import Scenario

EXAMPLE_SCENARIO = Path(__file__).parents[1] / "examples" / "fake_scenario.json"

type ScenarioFactory = Callable[..., Scenario]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_scenario() -> ScenarioFactory:
    """小さなシナリオを作る。`faults`と、リソースごとの上書きを受け取る。"""

    def factory(
        *, faults: list[dict[str, Any]] | None = None, **overrides: dict[str, Any]
    ) -> Scenario:
        resources: dict[str, dict[str, Any]] = {
            "purchase_orders": {
                "api_path": "/api/purchase_orders",
                "count": 120,
                "id_start": 1001,
                "gap_ratio": 0.2,
                "seed": 1,
                "status_field": "status",
            },
            "purchase_order_lines": {
                "api_path": "/api/purchase_order_lines",
                "count": 200,
                "id_start": 5001,
                "gap_ratio": 0.1,
                "seed": 2,
                "status_field": "status",
                "parent": {"resource": "purchase_orders", "field": "order-header-id"},
            },
            "users": {
                "api_path": "/api/users",
                "count": 30,
                "id_start": 11,
                "gap_ratio": 0.0,
                "seed": 3,
                "status_field": None,
            },
        }
        for name, override in overrides.items():
            resources[name] = {**resources.get(name, {}), **override}
        return Scenario.from_dict({"resources": resources, "faults": faults or []})

    return factory
