"""SQLiteへの書き込み（`SINK=sqlite`）。

BigQueryのload jobと同じ振る舞いにする。

- 1つのNDJSONは1つのトランザクションで書く。途中で失敗したら何も残らない
- 行の追加と`load_jobs`への1行の追加を、同じトランザクションで行う
- job IDがすでにあれば何も書かず、「すでにある」と返す（BigQueryの409）
- 失敗したjobも`load_jobs`に`failed`で残す。BigQueryで失敗したjobのIDが使えなくなるのと同じ

`PRAGMA journal_mode = WAL`にして、`run`の実行中でも別のターミナルから`show`で読めるようにする。
"""

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, cast

from coupa_record_tracking_loader.clock import Clock, SystemClock, utc_iso
from coupa_record_tracking_loader.sink import JobState, JobStatus, LoadResult, SinkError, Table

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "sql" / "sqlite_schema.sql"
BUSY_TIMEOUT_MS = 30_000


def connect(path: Path) -> sqlite3.Connection:
    """スキーマを当てたうえで開く。トランザクションは呼び出し側が明示する（autocommit）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


class SqliteSink:
    def __init__(self, path: Path, *, clock: Clock | None = None) -> None:
        self.path = path
        self._clock = clock or SystemClock()
        self._conn = connect(path)
        self._columns = {table: self._table_columns(table) for table in Table}

    def close(self) -> None:
        self._conn.close()

    def load(self, *, table: Table, ndjson_path: Path, job_id: str) -> LoadResult:
        try:
            rows = list(self._read_rows(table, ndjson_path))
        except (OSError, ValueError) as e:
            self._record_failure(table, job_id, str(e))
            raise SinkError(f"{table}: NDJSONを読めません（job {job_id}）: {e}") from e

        columns = self._columns[table]
        placeholders = ", ".join("?" for _ in columns)
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
        conn = self._conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            if self._job_exists(job_id):
                conn.execute("ROLLBACK")
                return LoadResult(rows=0, already_exists=True)
            conn.executemany(sql, ([row.get(c) for c in columns] for row in rows))
            conn.execute(
                "INSERT INTO load_jobs (job_id, table_name, rows, state, error_message, created_at)"
                " VALUES (?, ?, ?, ?, NULL, ?)",
                (
                    job_id,
                    str(table),
                    len(rows),
                    JobStatus.SUCCEEDED.value,
                    utc_iso(self._clock.now()),
                ),
            )
            conn.execute("COMMIT")
        except BaseException as e:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            if isinstance(e, sqlite3.Error):
                self._record_failure(table, job_id, str(e))
                raise SinkError(f"{table}: 書き込みに失敗しました（job {job_id}）: {e}") from e
            raise
        return LoadResult(rows=len(rows), already_exists=False)

    def get_job(self, job_id: str) -> JobState | None:
        row = self._conn.execute(
            "SELECT state, rows, error_message FROM load_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        state, rows, error = row
        return JobState(job_id=job_id, status=JobStatus(state), rows=rows, error=error)

    def _job_exists(self, job_id: str) -> bool:
        return (
            self._conn.execute("SELECT 1 FROM load_jobs WHERE job_id = ?", (job_id,)).fetchone()
            is not None
        )

    def _record_failure(self, table: Table, job_id: str, error: str) -> None:
        """失敗したjobを残す。同じjob IDでは二度と書き込めなくなる（BigQueryと同じ）。

        残せなくても（ほかのプロセスが書き込み中など）、何も書いていないことに変わりはないので続ける。
        """
        with contextlib.suppress(sqlite3.Error), closing(self._conn.cursor()) as cur:
            cur.execute(
                "INSERT OR IGNORE INTO load_jobs"
                " (job_id, table_name, rows, state, error_message, created_at)"
                " VALUES (?, ?, 0, ?, ?, ?)",
                (
                    job_id,
                    str(table),
                    JobStatus.FAILED.value,
                    error[:1000],
                    utc_iso(self._clock.now()),
                ),
            )

    def _table_columns(self, table: Table) -> list[str]:
        return [row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")]

    def _read_rows(self, table: Table, path: Path) -> Iterator[dict[str, Any]]:
        """NDJSONを読む。表に無い列があれば、BigQueryと同じく失敗にする。"""
        known = set(self._columns[table])
        with path.open(encoding="utf-8") as f:
            for line_no, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"{path.name}の{line_no}行目がオブジェクトではありません")
                record = cast(dict[str, Any], row)
                unknown = set(record) - known
                if unknown:
                    raise ValueError(f"{path.name}の{line_no}行目に表に無い列があります: {unknown}")
                yield record
