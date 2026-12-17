"""BigQueryへの書き込み（`SINK=bigquery`）と、`record_tracking_resources`の読み込み。

load jobは次の設定で投入する。

- `NEWLINE_DELIMITED_JSON`、`WRITE_APPEND`、`CREATE_NEVER`、`max_bad_records = 0`
- job IDは`rts_sat_{load_cycle_id}`、`rts_cyc_{load_cycle_id}`（`_r1`などの番号付きを含む）
- jobが終わったら、`output_rows`がNDJSONの行数と一致することを確かめる

すでにあるjob IDで投入すると409（`Conflict`）が返る。これを「すでにある」として返し、
成功していたかどうかは`load_once`（`sink.py`）が`get_job`で確かめる（計画8章の指摘1）。

`google-cloud-bigquery`は、`SINK=bigquery`か`RESOURCES_FROM=bigquery`のときだけ読み込む。
テストでは`BigQueryClient`の偽物を渡す。
"""

import contextlib
import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import IO, Any, Protocol, cast

from google.api_core import exceptions as gexc
from google.cloud import bigquery

from coupa_record_tracking_loader.settings import WRITABLE_DATASET, Settings
from coupa_record_tracking_loader.sink import JobState, JobStatus, LoadResult, SinkError, Table

log = logging.getLogger(__name__)

RESOURCES_TABLE = "record_tracking_resources"
JOB_TIMEOUT_SECONDS = 1800.0


class BigQueryJob(Protocol):
    @property
    def state(self) -> str | None: ...

    @property
    def error_result(self) -> Mapping[str, Any] | None: ...

    def result(self, timeout: float | None = None) -> Any: ...


class BigQueryClient(Protocol):
    """使う分だけを書いた`google.cloud.bigquery.Client`の形。"""

    def load_table_from_file(
        self,
        file_obj: IO[bytes],
        destination: str,
        *,
        job_id: str,
        location: str | None,
        job_config: bigquery.LoadJobConfig,
    ) -> BigQueryJob: ...

    def get_job(self, job_id: str, *, location: str | None) -> BigQueryJob: ...

    def query(self, query: str, *, job_config: bigquery.QueryJobConfig | None = None) -> Any: ...

    def close(self) -> None: ...


def make_client(settings: Settings) -> BigQueryClient:
    """資格情報は`GOOGLE_APPLICATION_CREDENTIALS`、プロキシは`HTTPS_PROXY`からライブラリが読む。"""
    client = bigquery.Client(project=settings.bq_job_project, location=settings.bq_location)
    return cast(BigQueryClient, client)


def load_job_config() -> bigquery.LoadJobConfig:
    return bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        create_disposition=bigquery.CreateDisposition.CREATE_NEVER,
        max_bad_records=0,
        ignore_unknown_values=False,
    )


class BigQuerySink:
    def __init__(
        self, client: BigQueryClient, *, project: str, dataset: str, location: str | None
    ) -> None:
        # 書き込み先を作る唯一の場所。ここで止めれば、ほかのデータセットにload jobを投入しない
        if dataset != WRITABLE_DATASET:
            raise SinkError(
                f"書き込めるのは{WRITABLE_DATASET}だけです（指定されたデータセット: {dataset}）"
            )
        self.client = client
        self.project = project
        self.dataset = dataset
        self.location = location

    def close(self) -> None:
        self.client.close()

    def table_id(self, table: Table | str) -> str:
        return f"{self.project}.{self.dataset}.{table}"

    def load(self, *, table: Table, ndjson_path: Path, job_id: str) -> LoadResult:
        try:
            expected = _count_lines(ndjson_path)
            with ndjson_path.open("rb") as f:
                job = self.client.load_table_from_file(
                    f,
                    self.table_id(table),
                    job_id=job_id,
                    location=self.location,
                    job_config=load_job_config(),
                )
        except gexc.Conflict:
            return LoadResult(rows=0, already_exists=True)
        except (OSError, gexc.GoogleAPIError) as e:
            raise SinkError(f"{table}: load jobを投入できません（job {job_id}）: {e}") from e

        try:
            job.result(timeout=JOB_TIMEOUT_SECONDS)
        except (gexc.GoogleAPIError, TimeoutError) as e:
            raise SinkError(f"{table}: load jobが失敗しました（job {job_id}）: {e}") from e
        rows = _output_rows(job)
        if rows is None or rows != expected:
            raise SinkError(
                f"{table}: load jobの行数（{rows}）がNDJSONの行数（{expected}）と合いません"
                f"（job {job_id}）"
            )
        log.info(
            "%s: %d行を書き込みました（job %s）",
            table,
            rows,
            job_id,
            extra={"event": "load_job", "table": str(table), "job_id": job_id, "rows": rows},
        )
        return LoadResult(rows=rows, already_exists=False)

    def get_job(self, job_id: str) -> JobState | None:
        try:
            job = self.client.get_job(job_id, location=self.location)
        except gexc.NotFound:
            return None
        except gexc.GoogleAPIError as e:
            raise SinkError(f"jobの状態を取得できません（job {job_id}）: {e}") from e
        if job.state != "DONE":
            # 実行中なら終わるまで待つ。失敗はerror_resultで見るので、ここでは例外を握る
            with contextlib.suppress(gexc.GoogleAPIError, TimeoutError):
                job.result(timeout=JOB_TIMEOUT_SECONDS)
        if job.state != "DONE":
            raise SinkError(f"jobが終わりません（job {job_id}、状態 {job.state}）")
        if job.error_result:
            return JobState(
                job_id=job_id,
                status=JobStatus.FAILED,
                rows=None,
                error=str(job.error_result.get("message", job.error_result)),
            )
        return JobState(
            job_id=job_id, status=JobStatus.SUCCEEDED, rows=_output_rows(job), error=None
        )


def open_bigquery_sink(settings: Settings) -> BigQuerySink:
    project, dataset = _dataset(settings)
    return BigQuerySink(
        make_client(settings), project=project, dataset=dataset, location=settings.bq_location
    )


def read_resource_rows(
    settings: Settings, client: BigQueryClient | None = None
) -> list[dict[str, Any]]:
    """`record_tracking_resources`を全部読む。"""
    project, dataset = _dataset(settings)
    owned = client is None
    client = client or make_client(settings)
    try:
        result = client.query(f"SELECT * FROM `{project}.{dataset}.{RESOURCES_TABLE}`").result()
        return [_row_dict(row) for row in cast(Iterable[Any], result)]
    except gexc.GoogleAPIError as e:
        raise SinkError(f"{RESOURCES_TABLE}を読めません: {e}") from e
    finally:
        if owned:
            client.close()


def _dataset(settings: Settings) -> tuple[str, str]:
    if not settings.bq_project or not settings.bq_dataset:
        raise SinkError("BQ_PROJECTとBQ_DATASETを設定してください")
    return settings.bq_project, settings.bq_dataset


def _row_dict(row: Any) -> dict[str, Any]:
    return {str(k): v for k, v in row.items()}


def _output_rows(job: BigQueryJob) -> int | None:
    rows = getattr(job, "output_rows", None)
    return None if rows is None else int(rows)


def _count_lines(path: Path) -> int:
    with path.open("rb") as f:
        return sum(1 for line in f if line.strip())
