import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.sink import JobStatus, SinkError, Table, load_once
from coupa_record_tracking_loader.sqlite_sink import SqliteSink


def rts_row(record_id: int, cycle: str = "c1") -> dict[str, Any]:
    return {
        "source_instance_id": "fake",
        "resource": "purchase_orders",
        "id": record_id,
        "src_updated_at": "2026-11-25T04:05:12.000000Z",
        "src_status": "issued",
        "src_parent_id": None,
        "http_status": 200,
        "load_datetime": "2026-12-01T03:00:00.000000Z",
        "load_cycle_id": cycle,
        "load_type": "full_load",
        "page_no": 1,
    }


def write(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


@pytest.fixture
def sink(tmp_path: Path, clock: FakeClock) -> Any:
    s = SqliteSink(tmp_path / "db" / "local.sqlite3", clock=clock)
    yield s
    s.close()


def count(sink: SqliteSink, table: str = "record_tracking_satellite") -> int:
    return sink._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # pyright: ignore[reportPrivateUsage]


def test_load_and_same_job_id_writes_nothing(sink: SqliteSink, tmp_path: Path) -> None:
    path = write(tmp_path / "a.ndjson", [rts_row(1), rts_row(2)])
    first = sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="rts_sat_c1")
    second = sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="rts_sat_c1")
    assert (first.rows, first.already_exists) == (2, False)
    assert (second.rows, second.already_exists) == (0, True)
    assert count(sink) == 2, "同じjob IDでは行が増えない"
    job = sink.get_job("rts_sat_c1")
    assert job is not None
    assert (job.status, job.rows) == (JobStatus.SUCCEEDED, 2)
    assert sink.get_job("nope") is None


def test_failure_writes_nothing_and_burns_the_job_id(sink: SqliteSink, tmp_path: Path) -> None:
    """NOT NULLの列が空の行があると、その前の行も含めて何も書かない（全部か何もないか）。"""
    bad = {**rts_row(3), "load_datetime": None}
    path = write(tmp_path / "a.ndjson", [rts_row(1), rts_row(2), bad])
    with pytest.raises(SinkError):
        sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")
    assert count(sink) == 0
    job = sink.get_job("j")
    assert job is not None
    assert job.status is JobStatus.FAILED
    assert job.error


def test_unknown_column_fails_like_bigquery(sink: SqliteSink, tmp_path: Path) -> None:
    path = write(tmp_path / "a.ndjson", [{**rts_row(1), "extra": 1}])
    with pytest.raises(SinkError, match="表に無い列"):
        sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")
    assert count(sink) == 0


def test_wrong_type_fails(sink: SqliteSink, tmp_path: Path) -> None:
    path = write(tmp_path / "a.ndjson", [{**rts_row(1), "id": "abc"}])
    with pytest.raises(SinkError):
        sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")


def test_missing_file_fails(sink: SqliteSink, tmp_path: Path) -> None:
    with pytest.raises(SinkError, match="読めません"):
        sink.load(table=Table.SATELLITE, ndjson_path=tmp_path / "nope.ndjson", job_id="j")


def test_load_once_retries_with_suffix_after_failed_job(sink: SqliteSink, tmp_path: Path) -> None:
    bad = write(tmp_path / "bad.ndjson", [{**rts_row(1), "load_datetime": None}])
    with pytest.raises(SinkError):
        sink.load(table=Table.SATELLITE, ndjson_path=bad, job_id="rts_sat_c1")
    good = write(tmp_path / "good.ndjson", [rts_row(1)])
    outcome = load_once(sink, table=Table.SATELLITE, ndjson_path=good, base_job_id="rts_sat_c1")
    assert (outcome.job_id, outcome.rows, outcome.already_loaded) == ("rts_sat_c1_r1", 1, False)
    again = load_once(sink, table=Table.SATELLITE, ndjson_path=good, base_job_id="rts_sat_c1")
    assert (again.job_id, again.rows, again.already_loaded) == ("rts_sat_c1_r1", 1, True)
    assert count(sink) == 1


def test_wal_lets_another_connection_read(sink: SqliteSink, tmp_path: Path) -> None:
    mode = sink._conn.execute("PRAGMA journal_mode").fetchone()[0]  # pyright: ignore[reportPrivateUsage]
    assert mode == "wal"
    write(tmp_path / "a.ndjson", [rts_row(1)])
    sink.load(table=Table.SATELLITE, ndjson_path=tmp_path / "a.ndjson", job_id="j")
    with sqlite3.connect(sink.path) as other:
        assert other.execute("SELECT COUNT(*) FROM record_tracking_satellite").fetchone()[0] == 1


def test_tables_have_the_ddl_columns(sink: SqliteSink) -> None:
    ddl = (Path(__file__).parents[1] / "docs" / "record-tracking-ddl.sql").read_text(
        encoding="utf-8"
    )
    for table in Table:
        block = ddl.split(f"{table}` (")[1].split(")\n")[0]
        expected = [line.split()[0] for line in block.strip().splitlines()]
        actual = [r[1] for r in sink._conn.execute(f"PRAGMA table_info({table})")]  # pyright: ignore[reportPrivateUsage]
        assert actual == expected


def test_locked_database_is_a_sink_error(sink: SqliteSink, tmp_path: Path) -> None:
    """ほかのプロセスが書き込み中で待ちきれなかったときも、SinkErrorにして次へ進めるようにする。"""
    sink._conn.execute("PRAGMA busy_timeout = 0")  # pyright: ignore[reportPrivateUsage]
    path = write(tmp_path / "a.ndjson", [rts_row(1)])
    with sqlite3.connect(sink.path, autocommit=True) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(SinkError):
            sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")
        other.execute("ROLLBACK")
    assert count(sink) == 0
