"""SQLiteからBigQueryへの書き出し（`export`）。

偽のCoupaからSQLiteに取り込み、偽のBigQueryに書き出す。途中で止まっても、
書き出し先に漏れも二重も無いことを確かめる。
"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import pytest
from google.cloud import bigquery

from coupa_record_tracking_loader.bq_export import (
    BOOL_COLUMNS,
    Exporter,
    ExportError,
    LocalStore,
    run_export,
    split_batches,
)
from coupa_record_tracking_loader.settings import (
    ExportSettings,
    ExportTarget,
    read_export_settings,
)
from coupa_record_tracking_loader.sink import Table
from tests.conftest import Crash, Harness
from tests.fake_bigquery import FakeBigQuery, FakeJob
from tests.test_runner import FlakySink

ROOT = Path(__file__).parents[1]
TARGET = read_export_settings(ExportTarget.DEV, {}).target
RTS = f"{TARGET.destination}.{Table.SATELLITE}"
CYCLES = f"{TARGET.destination}.{Table.LOAD_CYCLES}"


@dataclass
class ExportBigQuery(FakeBigQuery):
    """クエリに、書き込まれた行から答える。`crash_after`のjobを書いた直後に落ちる。"""

    crash_after: str | None = None

    def __post_init__(self) -> None:
        self.query_handler = self._answer

    def _answer(self, sql: str, config: bigquery.QueryJobConfig | None) -> list[dict[str, Any]]:
        assert config is not None
        params = {p.name: p for p in config.query_parameters}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        ids_param = params["ids"]
        assert isinstance(ids_param, bigquery.ArrayQueryParameter)
        ids = {str(v) for v in ids_param.values}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType, reportUnknownArgumentType]
        table = sql.split("`")[1]
        present = {row["load_cycle_id"] for row in self.rows(table)}
        return [{"load_cycle_id": i} for i in sorted(present & ids)]

    def rows(self, table: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.tables.get(table, [])]

    def load_table_from_file(
        self,
        file_obj: IO[bytes],
        destination: str,
        *,
        job_id: str,
        location: str | None,
        job_config: bigquery.LoadJobConfig,
    ) -> FakeJob:
        job = super().load_table_from_file(
            file_obj, destination, job_id=job_id, location=location, job_config=job_config
        )
        if self.crash_after is not None and job_id.startswith(self.crash_after):
            self.crash_after = None
            raise Crash(f"{job_id}のあとで落ちた")
        return job


@pytest.fixture
def bq() -> ExportBigQuery:
    return ExportBigQuery()


def loaded(harness: Harness, *, chunk: int = 60) -> None:
    harness.chunk = chunk
    plan_file = harness.plan()
    assert harness.loader(plan_file).run().ok


def exporter(
    harness: Harness, bq: FakeBigQuery, *, batch_rows: int = 10_000, store: LocalStore | None = None
) -> Exporter:
    return Exporter(
        store or LocalStore(harness.db_path),
        bq,
        TARGET,
        export_dir=harness.tmp / "export",
        clock=harness.clock,
        batch_rows=batch_rows,
    )


def local_count(harness: Harness, table: Table) -> int:
    return harness.count(f"SELECT COUNT(*) FROM {table}")


def assert_same_as_sqlite(harness: Harness, bq: ExportBigQuery) -> None:
    """書き出し先のRTSとロードの記録が、SQLiteと過不足なく一致する。"""
    rts = bq.rows(RTS)
    keys = Counter((r["resource"], r["id"], r["load_cycle_id"]) for r in rts)
    assert not [k for k, n in keys.items() if n > 1], "RTSに二重の行がある"
    assert len(rts) == local_count(harness, Table.SATELLITE)
    cycles = Counter(r["load_cycle_id"] for r in bq.rows(CYCLES))
    assert set(cycles.values()) == {1}, "ロードの記録に二重の行がある"
    assert len(cycles) == local_count(harness, Table.LOAD_CYCLES)
    # BigQueryでも、ロードの記録があるロードはRTSの行がすべてそろっている
    per_cycle = Counter(r["load_cycle_id"] for r in rts)
    for row in bq.rows(CYCLES):
        assert per_cycle[row["load_cycle_id"]] == row["records"]


def test_export_writes_everything_once(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    summary = exporter(harness, bq).run()
    assert summary.cycles == local_count(harness, Table.LOAD_CYCLES) > 3
    assert summary.rts_rows == local_count(harness, Table.SATELLITE)
    assert_same_as_sqlite(harness, bq)

    again = exporter(harness, bq).run()
    assert (again.batches, again.already_loaded) == (0, summary.cycles)
    assert_same_as_sqlite(harness, bq)
    # 書き出し中のファイル、ロック、NDJSONを残さない
    assert list((harness.tmp / "export").iterdir()) == []


def test_rows_match_the_bigquery_schema(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    exporter(harness, bq).run()
    for table in Table:
        schema = json.loads(
            (ROOT / "terraform" / "schemas" / f"{table}.json").read_text(encoding="utf-8")
        )
        (row, *_) = bq.rows(f"{TARGET.destination}.{table}")
        assert list(row) == [c["name"] for c in schema], "NDJSONのキーはスキーマの列と同じ順"
        booleans = {c["name"] for c in schema if c["type"] == "BOOLEAN"}
        assert booleans == BOOL_COLUMNS[table]
        for name in booleans:
            assert isinstance(row[name], bool)


def test_rts_is_written_before_cycles_in_batches(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    summary = exporter(harness, bq, batch_rows=100).run()
    assert summary.batches > 1
    jobs = list(bq.jobs)
    assert len(jobs) == summary.batches * 2
    for sat, cyc in zip(jobs[::2], jobs[1::2], strict=True):
        assert sat.startswith("rtsx_sat_")
        assert cyc == sat.replace("rtsx_sat_", "rtsx_cyc_")
    assert_same_as_sqlite(harness, bq)


def test_split_batches_keeps_a_large_cycle_whole(harness: Harness) -> None:
    loaded(harness)
    cycles = LocalStore(harness.db_path).cycles()
    batches = split_batches(cycles, 1)
    assert [len(b) for b in batches] == [1] * len(cycles)
    assert [c for b in split_batches(cycles, 10**9) for c in b] == cycles


@pytest.mark.parametrize("crash_after", ["rtsx_sat_", "rtsx_cyc_"])
def test_crash_mid_batch_resumes_without_duplicates(
    harness: Harness, bq: ExportBigQuery, crash_after: str
) -> None:
    loaded(harness)
    bq.crash_after = crash_after
    first = exporter(harness, bq, batch_rows=100)
    with pytest.raises(Crash):
        first.run()
    assert first.pending_path.exists()
    assert not first.lock_path.exists()

    summary = exporter(harness, bq, batch_rows=100).run()
    assert summary.resumed_batch is not None
    assert_same_as_sqlite(harness, bq)


def test_failed_load_job_is_retried_with_suffix(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    bq.fail_next_load = "JSON table encountered too many errors"
    with pytest.raises(Exception, match="load jobが失敗"):
        exporter(harness, bq).run()
    exporter(harness, bq).run()
    assert any(job.endswith("_r1") for job in bq.jobs)
    assert_same_as_sqlite(harness, bq)


def test_exports_only_new_cycles(harness: Harness, bq: ExportBigQuery) -> None:
    harness.chunk = 60
    first_plan = harness.plan(["users"])
    harness.loader(first_plan).run()
    first = exporter(harness, bq).run()

    second_plan = harness.plan(["purchase_orders"])
    harness.loader(second_plan).run()
    second = exporter(harness, bq).run()
    assert second.already_loaded == first.cycles
    assert second.cycles == local_count(harness, Table.LOAD_CYCLES) - first.cycles
    assert_same_as_sqlite(harness, bq)


def test_rts_without_cycle_is_left_for_later(harness: Harness, bq: ExportBigQuery) -> None:
    """取り込みがRTSを書いたあと、ロードの記録を書く前に落ちた範囲は書き出さない。"""
    harness.chunk = 60
    plan_file = harness.plan(["users"])
    flaky = FlakySink(harness.sink(), crash_after=Table.SATELLITE)
    with pytest.raises(Crash):
        harness.loader(plan_file, sink=flaky).run()

    summary = exporter(harness, bq).run()
    assert summary.orphan_rts_rows > 0
    assert bq.rows(RTS) == []

    harness.loader(plan_file).upload()
    after = exporter(harness, bq).run()
    assert after.orphan_rts_rows == 0
    assert_same_as_sqlite(harness, bq)


def test_stops_when_bigquery_has_rts_without_cycles(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    bq.crash_after = "rtsx_sat_"
    first = exporter(harness, bq)
    with pytest.raises(Crash):
        first.run()
    first.pending_path.unlink()  # 書き出し中のファイルを消してしまった

    with pytest.raises(ExportError, match="RTSの行だけ"):
        exporter(harness, bq).run()
    rts = Counter((r["id"], r["load_cycle_id"]) for r in bq.rows(RTS))
    assert set(rts.values()) == {1}


def test_lock_blocks_a_second_export(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    ex = exporter(harness, bq)
    ex.lock_path.parent.mkdir(parents=True)
    ex.lock_path.write_text("pid=1\n", encoding="utf-8")
    with pytest.raises(ExportError, match="動いています"):
        ex.run()
    assert bq.jobs == {}


def test_dry_run_writes_nothing(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    summary = exporter(harness, bq, batch_rows=100).run(dry_run=True)
    assert len(summary.planned_batches) > 1
    assert sum(summary.planned_batches) == local_count(harness, Table.SATELLITE)
    assert bq.jobs == {}
    assert not (harness.tmp / "export").exists()


def test_sqlite_is_not_modified(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    harness.close()  # 取り込みの接続を閉じ、WALをファイルに書き戻す
    before = hashlib.sha256(harness.db_path.read_bytes()).hexdigest()
    exporter(harness, bq).run()
    assert hashlib.sha256(harness.db_path.read_bytes()).hexdigest() == before


def test_missing_sqlite_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="ありません"):
        LocalStore(tmp_path / "none.sqlite3")


def settings_for(harness: Harness, target: ExportTarget) -> ExportSettings:
    return read_export_settings(target, {"SQLITE_PATH": str(harness.db_path)})


def test_prd_asks_for_the_project_name(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)
    settings = settings_for(harness, ExportTarget.PRD)
    out: list[str] = []
    declined = run_export(
        settings,
        dry_run=False,
        assume_yes=False,
        client=bq,
        export_dir=harness.tmp / "export",
        ask=lambda _: "yes",
        out=out.append,
    )
    assert declined is None
    assert bq.jobs == {}

    summary = run_export(
        settings,
        dry_run=False,
        assume_yes=False,
        client=bq,
        export_dir=harness.tmp / "export",
        ask=lambda _: settings.target.project,
        out=out.append,
    )
    assert summary is not None
    assert summary.batches > 0
    assert any(t.startswith("mhi-gcp-general-lake-jp-prd.bronze_tracking.") for t in bq.tables)


def test_dev_does_not_ask(harness: Harness, bq: ExportBigQuery) -> None:
    loaded(harness)

    def never(_: str) -> str:
        raise AssertionError("devでは確かめない")

    out: list[str] = []
    summary = run_export(
        settings_for(harness, ExportTarget.DEV),
        dry_run=False,
        assume_yes=False,
        client=bq,
        export_dir=harness.tmp / "export",
        ask=never,
        out=out.append,
    )
    assert summary is not None
    assert "書き出したもの" in out[-1]
