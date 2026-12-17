import json
from pathlib import Path

import pytest
from google.cloud import bigquery

from coupa_record_tracking_loader.bq_writer import BigQuerySink, read_resource_rows
from coupa_record_tracking_loader.resources import resources_from_rows
from coupa_record_tracking_loader.settings import Settings
from coupa_record_tracking_loader.sink import JobStatus, SinkError, Table, load_once
from tests.conftest import Harness
from tests.fake_bigquery import FakeBigQuery, FakeJob
from tests.test_runner import Crash, FlakySink

BQ_ENV = {
    "SINK": "bigquery",
    "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json",
    "BQ_PROJECT": "proj",
    "BQ_DATASET": "bronze_tracking",
    "BQ_LOCATION": "asia-northeast1",
}
RTS = "proj.bronze_tracking.record_tracking_satellite"


def ndjson(tmp_path: Path, n: int) -> Path:
    path = tmp_path / "rows.ndjson"
    path.write_text("".join(json.dumps({"id": i}) + "\n" for i in range(n)), encoding="utf-8")
    return path


@pytest.fixture
def bq() -> FakeBigQuery:
    return FakeBigQuery()


@pytest.fixture
def sink(bq: FakeBigQuery) -> BigQuerySink:
    return BigQuerySink(bq, project="proj", dataset="bronze_tracking", location="asia-northeast1")


def test_load_job_settings(sink: BigQuerySink, bq: FakeBigQuery, tmp_path: Path) -> None:
    result = sink.load(table=Table.SATELLITE, ndjson_path=ndjson(tmp_path, 3), job_id="rts_sat_x")
    assert (result.rows, result.already_exists) == (3, False)
    assert len(bq.tables[RTS]) == 3
    (config,) = bq.configs
    # google-cloud-bigqueryのプロパティは型が付いていない
    assert config.source_format == bigquery.SourceFormat.NEWLINE_DELIMITED_JSON  # pyright: ignore[reportUnknownMemberType]
    assert config.write_disposition == bigquery.WriteDisposition.WRITE_APPEND  # pyright: ignore[reportUnknownMemberType]
    assert config.create_disposition == bigquery.CreateDisposition.CREATE_NEVER  # pyright: ignore[reportUnknownMemberType]
    assert config.max_bad_records == 0


def test_conflict_is_already_exists(sink: BigQuerySink, bq: FakeBigQuery, tmp_path: Path) -> None:
    path = ndjson(tmp_path, 3)
    sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")
    again = sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="j")
    assert again.already_exists
    assert len(bq.tables[RTS]) == 3


def test_failed_job_raises_and_get_job_reports_it(
    sink: BigQuerySink, bq: FakeBigQuery, tmp_path: Path
) -> None:
    bq.fail_next_load = "JSON table encountered too many errors"
    with pytest.raises(SinkError, match="load jobが失敗"):
        sink.load(table=Table.SATELLITE, ndjson_path=ndjson(tmp_path, 2), job_id="j")
    state = sink.get_job("j")
    assert state is not None
    assert state.status is JobStatus.FAILED
    assert state.error is not None
    assert "too many errors" in state.error
    assert sink.get_job("nope") is None


def test_409_after_failed_job_goes_to_suffix(
    sink: BigQuerySink, bq: FakeBigQuery, tmp_path: Path
) -> None:
    """計画8章の指摘1: 409をすぐに書き込み済みとみなさない。"""
    path = ndjson(tmp_path, 4)
    bq.fail_next_load = "boom"
    with pytest.raises(SinkError):
        sink.load(table=Table.SATELLITE, ndjson_path=path, job_id="rts_sat_c")
    outcome = load_once(sink, table=Table.SATELLITE, ndjson_path=path, base_job_id="rts_sat_c")
    assert (outcome.job_id, outcome.rows, outcome.already_loaded) == ("rts_sat_c_r1", 4, False)
    again = load_once(sink, table=Table.SATELLITE, ndjson_path=path, base_job_id="rts_sat_c")
    assert (again.job_id, again.already_loaded) == ("rts_sat_c_r1", True)
    assert len(bq.tables[RTS]) == 4


def test_row_count_mismatch_is_an_error(
    sink: BigQuerySink, bq: FakeBigQuery, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bq.load_table_from_file

    def short(*args: object, **kwargs: object) -> FakeJob:
        job = real(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        job.output_rows = 1
        return job

    monkeypatch.setattr(bq, "load_table_from_file", short)
    with pytest.raises(SinkError, match="合いません"):
        sink.load(table=Table.SATELLITE, ndjson_path=ndjson(tmp_path, 2), job_id="j")


def test_get_job_waits_for_running_job(sink: BigQuerySink, bq: FakeBigQuery) -> None:
    bq.jobs["j"] = FakeJob("j", state="RUNNING", output_rows=5, finish_on_result=True)
    state = sink.get_job("j")
    assert state is not None
    assert (state.status, state.rows) == (JobStatus.SUCCEEDED, 5)


def test_runner_with_bigquery_sink_survives_crash(
    harness: Harness, sink: BigQuerySink, bq: FakeBigQuery
) -> None:
    """書き込みの直後に落ちても、再実行で409になり、行が二重に入らない（BigQuery版）。"""
    plan_file = harness.plan(["users"])
    with pytest.raises(Crash):
        harness.loader(plan_file, sink=FlakySink(sink, crash_after=Table.SATELLITE)).run()
    assert harness.loader(plan_file, sink=sink).run().ok
    assert len(bq.tables[RTS]) == 30
    assert len(bq.tables["proj.bronze_tracking.record_tracking_load_cycles"]) == 1


def test_read_resource_rows(bq: FakeBigQuery) -> None:
    bq.query_rows = [
        {
            "resource": "users",
            "bronze_table": "users",
            "api_path": "/api/users",
            "parent_resource": None,
            "parent_id_column": None,
            "status_field": None,
            "lookback_lags_hours": [],
            "full_load_cycle_days": 1,
            "full_load_chunk_ids": 50000,
            "refetch_grace_minutes": 180,
            "refetch_max_per_run": 2000,
            "active": True,
            "note": None,
        }
    ]
    settings = Settings.from_env({**BQ_ENV, "RESOURCES_FROM": "bigquery"})
    rows = read_resource_rows(settings, bq)
    assert "proj.bronze_tracking.record_tracking_resources" in bq.queries[0][0]
    resources = resources_from_rows(rows, {"default": {"updated_at_key": "updated-at"}})
    assert resources["users"].loadable


@pytest.mark.parametrize("dataset", ["bronze", "other"])
def test_sink_refuses_datasets_other_than_bronze_tracking(bq: FakeBigQuery, dataset: str) -> None:
    with pytest.raises(SinkError, match="bronze_trackingだけ"):
        BigQuerySink(bq, project="proj", dataset=dataset, location="asia-northeast1")
    assert bq.jobs == {}
