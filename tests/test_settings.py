import dataclasses
import re
from pathlib import Path

import pytest

from coupa_record_tracking_loader.fake.coupa import FAKE_BASE_URL
from coupa_record_tracking_loader.settings import (
    DEFAULT_FAKE_SCENARIO,
    DEFAULT_RATE_LIMIT_RPS,
    DEFAULT_SQLITE_PATH,
    ExportTarget,
    ResourcesFrom,
    Settings,
    SettingsError,
    SinkKind,
    Source,
    read_export_settings,
)

COUPA_ENV = {
    "SOURCE": "coupa",
    "COUPA_HOST": "example.coupahost.com",
    "COUPA_CLIENT_ID": "the-client-id",
    "COUPA_CLIENT_SECRET": "the-client-secret",
    "COUPA_SCOPES": "core.purchase_order.read core.invoice.read",
    "SOURCE_INSTANCE_ID": "mssa-prd",
}


def problems_of(env: dict[str, str]) -> list[str]:
    with pytest.raises(SettingsError) as exc:
        Settings.from_env(env)
    return exc.value.problems


def test_defaults_need_no_credentials() -> None:
    s = Settings.from_env({})
    assert s.source is Source.FAKE
    assert s.sink is SinkKind.SQLITE
    assert s.resources_from is ResourcesFrom.FILE
    assert s.fake_scenario == DEFAULT_FAKE_SCENARIO
    assert s.sqlite_path == DEFAULT_SQLITE_PATH
    assert s.source_instance_id == "fake"
    assert s.rate_limit_rps is None
    assert s.coupa_base_url == FAKE_BASE_URL


def test_empty_values_are_unset() -> None:
    """`.env.example`をコピーしたままの空の行は、未設定とみなす。"""
    s = Settings.from_env({"SOURCE": "", "SINK": " ", "MAX_RETRIES": ""})
    assert s.source is Source.FAKE
    assert s.max_retries == 8


def test_coupa_settings() -> None:
    s = Settings.from_env(COUPA_ENV | {"SQLITE_PATH": "x/y.sqlite3", "MAX_RETRIES": "3"})
    assert s.source is Source.COUPA
    assert s.coupa_base_url == "https://example.coupahost.com"
    assert s.rate_limit_rps == DEFAULT_RATE_LIMIT_RPS
    assert s.sqlite_path == Path("x/y.sqlite3")
    assert s.max_retries == 3


def test_missing_coupa_variables_are_listed_together() -> None:
    problems = problems_of({"SOURCE": "coupa"})
    joined = "\n".join(problems)
    for name in [
        "COUPA_HOST",
        "COUPA_CLIENT_ID",
        "COUPA_CLIENT_SECRET",
        "COUPA_SCOPES",
        "SOURCE_INSTANCE_ID",
    ]:
        assert name in joined
    assert len(problems) == 5


def test_bigquery_variables_required_for_bigquery_sink() -> None:
    problems = problems_of({"SINK": "bigquery", "RESOURCES_FROM": "bigquery"})
    assert len(problems) == 4
    assert "SINK=bigquery" in problems[0]
    assert "RESOURCES_FROM=bigquery" in problems[0]


def test_bq_job_project_defaults_to_bq_project() -> None:
    env = {
        "SINK": "bigquery",
        "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json",
        "BQ_PROJECT": "lake",
        "BQ_DATASET": "bronze_tracking",
        "BQ_LOCATION": "asia-northeast1",
    }
    assert Settings.from_env(env).bq_job_project == "lake"
    assert Settings.from_env(env | {"BQ_JOB_PROJECT": "jobs"}).bq_job_project == "jobs"


def test_invalid_values_are_listed_together() -> None:
    problems = problems_of(
        {"SOURCE": "coupa-prd", "MAX_RETRIES": "many", "RATE_LIMIT_RPS": "30", "SINK": "gcs"}
    )
    joined = "\n".join(problems)
    for name in ["SOURCE", "SINK", "MAX_RETRIES", "RATE_LIMIT_RPS"]:
        assert name in joined


def test_rate_limit_with_fake_when_given() -> None:
    assert Settings.from_env({"RATE_LIMIT_RPS": "2.5"}).rate_limit_rps == 2.5


def test_message_lists_problems() -> None:
    with pytest.raises(SettingsError, match=r"(?s)\.env.*COUPA_HOST"):
        Settings.from_env({"SOURCE": "coupa"})


def test_secrets_are_not_in_repr() -> None:
    text = repr(Settings.from_env(COUPA_ENV))
    assert "the-client-secret" not in text
    assert "the-client-id" not in text
    assert "example.coupahost.com" in text


def test_frozen() -> None:
    s = Settings.from_env({})
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.max_retries = 1  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("example.coupahost.com", "https://example.coupahost.com"),
        ("https://example.coupahost.com/", "https://example.coupahost.com"),
    ],
)
def test_base_url(host: str, url: str) -> None:
    assert Settings.from_env(COUPA_ENV | {"COUPA_HOST": host}).coupa_base_url == url


def test_export_targets_default_to_the_terraform_values() -> None:
    dev = read_export_settings(ExportTarget.DEV, {})
    assert dev.target.destination == "mhi-gcp-general-lake-jp-dev.bronze_tracking"
    assert dev.target.job_project == "mhi-gcp-general-lake-jp-dev"
    assert dev.target.credentials is None
    assert dev.sqlite_path == Path("data/local.sqlite3")
    prd = read_export_settings(ExportTarget.PRD, {})
    assert prd.target.destination == "mhi-gcp-general-lake-jp-prd.bronze_tracking"


def test_export_target_reads_only_its_own_variables() -> None:
    env = {
        "SQLITE_PATH": "data/coupa.sqlite3",
        "BQ_PRD_PROJECT": "other-prd",
        "BQ_PRD_JOB_PROJECT": "jobs",
        "BQ_PRD_LOCATION": "US",
        "BQ_PRD_CREDENTIALS": "/keys/prd.json",
        # 取り込みの変数が足りなくても、exportは困らない
        "SOURCE": "coupa",
    }
    prd = read_export_settings(ExportTarget.PRD, env)
    assert prd.sqlite_path == Path("data/coupa.sqlite3")
    assert prd.target.destination == "other-prd.bronze_tracking"
    assert (prd.target.job_project, prd.target.location) == ("jobs", "US")
    assert prd.target.credentials == Path("/keys/prd.json")
    dev = read_export_settings(ExportTarget.DEV, env)
    assert dev.target.destination == "mhi-gcp-general-lake-jp-dev.bronze_tracking"


def test_terraform_tfvars_match_export_defaults() -> None:
    root = Path(__file__).parents[1] / "terraform" / "envs"
    for target in ExportTarget:
        text = (root / f"{target}.tfvars").read_text(encoding="utf-8")
        # terraform fmtが=の位置をそろえるので、空白を問わずに読む
        tfvars = dict(re.findall(r'^(\w+)\s*=\s*"([^"]*)"', text, flags=re.MULTILINE))
        t = read_export_settings(target, {}).target
        assert tfvars["environment"] == target.value
        assert tfvars["project_id"] == t.project
        assert tfvars["dataset_id"] == t.dataset
        assert tfvars["location"] == t.location


@pytest.mark.parametrize("dataset", ["bronze", "bronze_tracking_old", "BRONZE_TRACKING"])
def test_export_refuses_other_datasets(dataset: str) -> None:
    with pytest.raises(SettingsError, match="bronze_tracking"):
        read_export_settings(ExportTarget.DEV, {"BQ_DEV_DATASET": dataset})


def test_bigquery_sink_refuses_other_datasets() -> None:
    env = {
        "SINK": "bigquery",
        "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json",
        "BQ_PROJECT": "lake",
        "BQ_DATASET": "bronze",
        "BQ_LOCATION": "asia-northeast1",
    }
    with pytest.raises(SettingsError, match="BQ_DATASETはbronze_tracking"):
        Settings.from_env(env)
    # 読むだけ（RESOURCES_FROM=bigquery、verify）なら、ほかのデータセットを指定できる
    reading = Settings.from_env(env | {"SINK": "sqlite", "RESOURCES_FROM": "bigquery"})
    assert reading.bq_dataset == "bronze"
