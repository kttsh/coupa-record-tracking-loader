"""書き込み先（`Sink`）。

`run`と`upload`は`Sink`だけを見て、書き込み先がSQLiteかBigQueryかを知らない。
どちらも「job IDで二重を防ぐ」振る舞いを持つ。

- 1つのNDJSONは全部書くか何も書かないか（SQLiteは1トランザクション、BigQueryは1つのload job）
- job IDがすでにあれば何も書かず、`LoadResult.already_exists`を返す（BigQueryの409）

job IDがすでにあっても、そのjobが成功したとは限らない（計画8章の指摘1）。
`load_once`は`get_job`で結果を見て、失敗していれば`_r1`のように番号を付けて投入し直す。
"""

import itertools
import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from coupa_record_tracking_loader.settings import Settings, SinkKind

log = logging.getLogger(__name__)

MAX_JOB_SUFFIX = 20
"""`_r1`から数える上限。これを超えて失敗が続くのは、NDJSONか書き込み先の設定がおかしい。"""


class Table(StrEnum):
    SATELLITE = "record_tracking_satellite"
    LOAD_CYCLES = "record_tracking_load_cycles"


class JobStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class SinkError(Exception):
    """書き込みに失敗した。NDJSONは残っているので、あとで`upload`で書き込める。"""


@dataclass(slots=True, frozen=True, kw_only=True)
class LoadResult:
    rows: int
    """書き込んだ行数。`already_exists`なら0。"""
    already_exists: bool


@dataclass(slots=True, frozen=True, kw_only=True)
class JobState:
    job_id: str
    status: JobStatus
    rows: int | None
    error: str | None


class Sink(Protocol):
    def load(self, *, table: Table, ndjson_path: Path, job_id: str) -> LoadResult:
        """NDJSONを書く。失敗したら`SinkError`。job IDがすでにあれば何も書かない。"""
        ...

    def get_job(self, job_id: str) -> JobState | None:
        """jobの結果。無ければNone。実行中なら終わるまで待つ。"""
        ...

    def close(self) -> None: ...


@dataclass(slots=True, frozen=True, kw_only=True)
class LoadOutcome:
    job_id: str
    """実際に書き込んだ（または書き込み済みだった）job ID。"""
    rows: int | None
    """書き込んだ行数。書き込み済みだったjobで、行数がわからなければNone。"""
    already_loaded: bool


def load_once(sink: Sink, *, table: Table, ndjson_path: Path, base_job_id: str) -> LoadOutcome:
    """`base_job_id`のNDJSONを1回だけ書き込む。

    すでにあるjob IDは、成功していれば書き込み済みとし、失敗していれば次の番号に進む。
    """
    for n in itertools.count():
        if n > MAX_JOB_SUFFIX:
            raise SinkError(f"{base_job_id}: 失敗したjobが{MAX_JOB_SUFFIX}個を超えました")
        job_id = base_job_id if n == 0 else f"{base_job_id}_r{n}"
        result = sink.load(table=table, ndjson_path=ndjson_path, job_id=job_id)
        if not result.already_exists:
            return LoadOutcome(job_id=job_id, rows=result.rows, already_loaded=False)
        state = sink.get_job(job_id)
        if state is None:
            raise SinkError(f"{job_id}: すでにあると言われたjobが見つかりません")
        match state.status:
            case JobStatus.SUCCEEDED:
                log.info(
                    "%s: 書き込み済みです（job %s、%s行）",
                    table,
                    job_id,
                    state.rows,
                    extra={"event": "job_exists", "job_id": job_id, "table": str(table)},
                )
                return LoadOutcome(job_id=job_id, rows=state.rows, already_loaded=True)
            case JobStatus.FAILED:
                log.warning(
                    "%s: 前のjob %sは失敗していました（%s）。番号を付けて投入し直します",
                    table,
                    job_id,
                    state.error,
                    extra={"event": "job_failed_before", "job_id": job_id, "table": str(table)},
                )
    raise AssertionError("unreachable")


def open_sink(settings: Settings) -> Sink:
    """`SINK`で書き込み先を選ぶ。BigQueryのライブラリは使うときだけ読み込む。"""
    match settings.sink:
        case SinkKind.SQLITE:
            from coupa_record_tracking_loader.sqlite_sink import SqliteSink  # noqa: PLC0415

            return SqliteSink(settings.sqlite_path)
        case SinkKind.BIGQUERY:
            from coupa_record_tracking_loader.bq_writer import open_bigquery_sink  # noqa: PLC0415

            return open_bigquery_sink(settings)
