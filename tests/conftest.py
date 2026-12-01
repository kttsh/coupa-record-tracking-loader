import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from coupa_record_tracking_loader.auth import TokenProvider
from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FAKE_BASE_URL, FakeCoupa
from coupa_record_tracking_loader.fake.scenario import Scenario
from coupa_record_tracking_loader.http import (
    CoupaClient,
    HttpSender,
    RateLimiter,
    RetryPolicy,
    build_http_client,
)
from coupa_record_tracking_loader.plan_file import PlanFile
from coupa_record_tracking_loader.planner import make_plan
from coupa_record_tracking_loader.resources import ResourceConfig
from coupa_record_tracking_loader.runner import Loader
from coupa_record_tracking_loader.show import CheckResult, run_checks
from coupa_record_tracking_loader.sink import Sink
from coupa_record_tracking_loader.sqlite_sink import SqliteSink
from coupa_record_tracking_loader.stop import StopSignal

EXAMPLE_SCENARIO = Path(__file__).parents[1] / "examples" / "fake_scenario.json"

type ScenarioFactory = Callable[..., Scenario]
type ClientFactory = Callable[..., CoupaClient]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_client(clock: FakeClock) -> ClientFactory:
    """偽のCoupa（または任意のtransport）につないだ`CoupaClient`を作る。時計は`clock`を使う。"""

    def factory(
        target: FakeCoupa | httpx.BaseTransport,
        *,
        max_retries: int = 3,
        rps: float | None = None,
        warmup: float = 5.0,
    ) -> CoupaClient:
        transport = target.transport() if isinstance(target, FakeCoupa) else target
        sender = HttpSender(
            client=build_http_client(FAKE_BASE_URL, timeout_seconds=10, transport=transport),
            limiter=RateLimiter(rps, clock),
            policy=RetryPolicy(max_retries=max_retries),
            clock=clock,
            rng=random.Random(0),
        )
        tokens = TokenProvider(
            sender=sender,
            client_id="client-id",
            client_secret="client-secret-value",
            scopes="core.purchase_order.read",
            clock=clock,
            warmup_seconds=warmup,
        )
        return CoupaClient(sender, tokens)

    return factory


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


# --- フェーズ3以降: 計画、書き込み、取得の本体 ---


def resource_config(
    name: str,
    *,
    api_path: str | None = None,
    status_field: str | None = "status",
    parent_resource: str | None = None,
    parent_id_key: str | None = None,
    chunk: int | None = 50000,
    active: bool = True,
) -> ResourceConfig:
    return ResourceConfig(
        resource=name,
        bronze_table=name,
        api_path=api_path if api_path is not None else f"/api/{name}",
        parent_resource=parent_resource,
        parent_id_column=None,
        status_field=status_field,
        lookback_lags_hours=(),
        full_load_cycle_days=14,
        full_load_chunk_ids=chunk,
        refetch_grace_minutes=180,
        refetch_max_per_run=2000,
        active=active,
        note=None,
        updated_at_key="updated-at",
        parent_id_key=parent_id_key,
    )


def scenario_resources(chunk: int = 50000) -> dict[str, ResourceConfig]:
    """`make_scenario`の既定の3リソースの設定。"""
    return {
        "purchase_orders": resource_config("purchase_orders", chunk=chunk),
        "purchase_order_lines": resource_config(
            "purchase_order_lines",
            parent_resource="purchase_orders",
            parent_id_key="order-header-id",
            chunk=chunk,
        ),
        "users": resource_config("users", status_field=None, chunk=chunk),
    }


class Crash(Exception):
    """プロセスの異常終了の代わり。`run`の外まで抜ける。"""


@dataclass
class Harness:
    """偽のCoupaとSQLiteで、計画、取得、書き込みを試すための道具。

    計画は障害の無い偽のCoupaで作る。`run`ごとに`fake()`で偽のCoupaを作り直すと、
    プロセスを起動し直したのと同じになる（障害の数え方が1ページ目から始まる）。
    """

    tmp: Path
    clock: FakeClock
    make_scenario: ScenarioFactory
    make_client: ClientFactory
    chunk: int = 50000
    overrides: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    _sink: SqliteSink | None = None

    @property
    def resources(self) -> dict[str, ResourceConfig]:
        return scenario_resources(self.chunk)

    @property
    def data_dir(self) -> Path:
        return self.tmp / "data"

    @property
    def db_path(self) -> Path:
        return self.tmp / "data" / "local.sqlite3"

    def fake(self, faults: list[dict[str, Any]] | None = None) -> FakeCoupa:
        return FakeCoupa(self.make_scenario(faults=faults, **self.overrides), clock=self.clock)

    def plan(self, names: list[str] | None = None, **kwargs: Any) -> PlanFile:
        selected = [self.resources[n] for n in (names or list(self.resources))]
        plan = make_plan(
            self.make_client(self.fake()),
            selected,
            clock=self.clock,
            code_version="test",
            source_instance_id="fake",
            **kwargs,
        )
        plan_file = PlanFile(self.tmp / "plans" / f"{plan.plan_id}.json", plan, clock=self.clock)
        plan_file.save()
        return plan_file

    def sink(self) -> SqliteSink:
        if self._sink is None:
            self._sink = SqliteSink(self.db_path, clock=self.clock)
        return self._sink

    def loader(
        self,
        plan_file: PlanFile,
        target: FakeCoupa | httpx.BaseTransport | None = None,
        *,
        sink: Sink | None = None,
        stop: StopSignal | None = None,
        max_retries: int = 3,
        max_consecutive_failures: int = 3,
        reload: bool = True,
    ) -> Loader:
        """`reload`なら計画ファイルを読み直す（再起動したのと同じ）。"""
        if reload:
            plan_file = PlanFile.load(plan_file.path, clock=self.clock)
        return Loader(
            plan_file,
            client=self.make_client(target or self.fake(), max_retries=max_retries),
            sink=sink or self.sink(),
            clock=self.clock,
            source_instance_id="fake",
            code_version="test",
            stop=stop,
            data_dir=self.data_dir,
            max_consecutive_failures=max_consecutive_failures,
        )

    def reload(self, plan_file: PlanFile) -> PlanFile:
        return PlanFile.load(plan_file.path, clock=self.clock)

    def checks(self, plan_file: PlanFile | None = None) -> list[CheckResult]:
        plan = None if plan_file is None else self.reload(plan_file).plan
        return run_checks(self.sink()._conn, plan)  # pyright: ignore[reportPrivateUsage]

    def assert_consistent(self, plan_file: PlanFile | None = None) -> None:
        """`show check`と同じ検査がすべてOKであること。"""
        bad = [r for r in self.checks(plan_file) if not r.ok]
        assert not bad, [(r.description, r.ng, r.details) for r in bad]

    def rts_ids(self, resource: str) -> list[int]:
        rows = self.sink()._conn.execute(  # pyright: ignore[reportPrivateUsage]
            "SELECT DISTINCT id FROM record_tracking_satellite WHERE resource = ? ORDER BY id",
            (resource,),
        )
        return [r[0] for r in rows]

    def count(self, sql: str, *params: Any) -> int:
        return self.sink()._conn.execute(sql, params).fetchone()[0]  # pyright: ignore[reportPrivateUsage]

    def close(self) -> None:
        if self._sink is not None:
            self._sink.close()


@pytest.fixture
def harness(
    tmp_path: Path, clock: FakeClock, make_scenario: ScenarioFactory, make_client: ClientFactory
) -> Iterator[Harness]:
    h = Harness(tmp_path, clock, make_scenario, make_client)
    yield h
    h.close()
