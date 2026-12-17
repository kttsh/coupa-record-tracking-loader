"""BigQueryのクライアントの偽物。`bq_writer.BigQueryClient`の形だけを持つ。

load jobはjob IDごとに覚え、同じjob IDでは`Conflict`を投げる（本物の409）。
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO, Any

from google.api_core import exceptions as gexc
from google.cloud import bigquery


@dataclass
class FakeJob:
    job_id: str
    state: str | None = "DONE"
    error_result: dict[str, Any] | None = None
    output_rows: int | None = None
    total_bytes_processed: int | None = None
    rows: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    finish_on_result: bool = False

    def result(self, timeout: float | None = None) -> Any:
        if self.finish_on_result:
            self.state = "DONE"
        if self.error_result:
            raise gexc.BadRequest(self.error_result.get("message", "失敗"))
        return self.rows


@dataclass
class FakeBigQuery:
    jobs: dict[str, FakeJob] = field(default_factory=dict[str, FakeJob])
    tables: dict[str, list[bytes]] = field(default_factory=dict[str, list[bytes]])
    fail_next_load: str | None = None
    """次のload jobを、このメッセージで失敗させる。"""
    queries: list[tuple[str, bigquery.QueryJobConfig | None]] = field(
        default_factory=list[tuple[str, bigquery.QueryJobConfig | None]]
    )
    query_rows: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    query_handler: Callable[[str, bigquery.QueryJobConfig | None], list[dict[str, Any]]] | None = (
        None
    )
    """クエリの結果を、SQLとパラメーターから作る。Noneなら`query_rows`を返す。"""
    configs: list[bigquery.LoadJobConfig] = field(default_factory=list[bigquery.LoadJobConfig])
    closed: bool = False

    def load_table_from_file(
        self,
        file_obj: IO[bytes],
        destination: str,
        *,
        job_id: str,
        location: str | None,
        job_config: bigquery.LoadJobConfig,
    ) -> FakeJob:
        if job_id in self.jobs:
            raise gexc.Conflict(f"Already Exists: Job {job_id}")
        self.configs.append(job_config)
        lines = [line for line in file_obj.read().splitlines() if line.strip()]
        job = FakeJob(job_id)
        if self.fail_next_load is not None:
            job.error_result = {"reason": "invalid", "message": self.fail_next_load}
            self.fail_next_load = None
        else:
            self.tables.setdefault(destination, []).extend(lines)
            job.output_rows = len(lines)
        self.jobs[job_id] = job
        return job

    def get_job(self, job_id: str, *, location: str | None) -> FakeJob:
        if job_id not in self.jobs:
            raise gexc.NotFound(f"Not found: Job {job_id}")
        return self.jobs[job_id]

    def query(self, query: str, *, job_config: bigquery.QueryJobConfig | None = None) -> FakeJob:
        self.queries.append((query, job_config))
        if job_config is not None and job_config.dry_run:  # pyright: ignore[reportUnknownMemberType]
            return FakeJob("dry", total_bytes_processed=3 * 1024**3)
        if self.query_handler is not None:
            return FakeJob("q", rows=self.query_handler(query, job_config))
        return FakeJob("q", rows=self.query_rows)

    def close(self) -> None:
        self.closed = True
