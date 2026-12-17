"""環境変数から設定を読む。

`.env`は`uv run --env-file .env`で読み込まれる前提で、ここでは環境変数だけを見る。
足りない変数や正しくない値は、まとめて`SettingsError`にする。
"""

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from coupa_record_tracking_loader.fake.coupa import FAKE_BASE_URL

DEFAULT_FAKE_SCENARIO = Path("examples/fake_scenario.json")
DEFAULT_SQLITE_PATH = Path("data/local.sqlite3")
DEFAULT_RESOURCES_FILE = Path("examples/resources.json")
DEFAULT_API_KEYS_FILE = Path("config/api_keys.json")
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3
DEFAULT_RATE_LIMIT_RPS = 5.0
DEFAULT_MAX_RETRIES = 8
DEFAULT_HTTP_TIMEOUT_SECONDS = 60.0
FAKE_SOURCE_INSTANCE_ID = "fake"
WRITABLE_DATASET = "bronze_tracking"
"""BigQueryで書き込んでよい唯一のデータセット。ほかのデータセット（bronzeなど）には書かない。
Terraformの`dataset_id`の検証、`BigQuerySink`、`export`の設定が、どれもこの値で確かめる。"""
TENANT_RATE_LIMIT_RPS = 25.0
"""テナント全体の上限（毎秒25リクエスト）。DataSpiderなどと共有している。"""


class Source(StrEnum):
    FAKE = "fake"
    COUPA = "coupa"


class SinkKind(StrEnum):
    SQLITE = "sqlite"
    BIGQUERY = "bigquery"


class ResourcesFrom(StrEnum):
    FILE = "file"
    BIGQUERY = "bigquery"


class SettingsError(Exception):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        lines = "\n".join(f"  - {p}" for p in problems)
        super().__init__(f"設定が足りないか、正しくありません（.envを確かめてください）:\n{lines}")


@dataclass(slots=True, frozen=True, kw_only=True)
class Settings:
    source: Source
    fake_scenario: Path
    sink: SinkKind
    sqlite_path: Path
    resources_from: ResourcesFrom
    resources_file: Path
    api_keys_file: Path

    coupa_host: str | None
    coupa_client_id: str | None = field(repr=False)
    coupa_client_secret: str | None = field(repr=False)
    coupa_scopes: str | None
    source_instance_id: str

    google_application_credentials: Path | None
    bq_project: str | None
    bq_dataset: str | None
    bq_job_project: str | None
    bq_location: str | None
    bq_bronze_dataset: str | None
    """`verify`が読むBronzeのparsedテーブルのデータセット。省略するとBQ_DATASETと同じ。"""

    rate_limit_rps: float | None
    """秒間の上限。Noneなら制限しない（SOURCE=fakeの既定）。"""
    max_retries: int
    http_timeout_seconds: float
    max_consecutive_failures: int
    """続けてこの数の範囲が失敗したら`run`を止める。"""

    @property
    def coupa_base_url(self) -> str:
        if self.source is Source.FAKE:
            return FAKE_BASE_URL
        host = self.coupa_host or ""
        if host.startswith(("https://", "http://")):
            return host.rstrip("/")
        return f"https://{host.rstrip('/')}"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        return _Reader(os.environ if environ is None else environ).read()


class _Reader:
    def __init__(self, environ: Mapping[str, str]) -> None:
        self._env = environ
        self.problems: list[str] = []

    def get(self, name: str) -> str | None:
        """値を返す。空文字（`.env.example`のままの行）は未設定とみなす。"""
        value = self._env.get(name, "").strip()
        return value or None

    def require(self, name: str, reason: str) -> str | None:
        value = self.get(name)
        if value is None:
            self.problems.append(f"{name}がありません（{reason}）")
        return value

    def choice[E: StrEnum](self, name: str, enum: type[E], default: E) -> E:
        raw = self.get(name)
        if raw is None:
            return default
        try:
            return enum(raw.lower())
        except ValueError:
            choices = "、".join(e.value for e in enum)
            self.problems.append(f"{name}は{choices}のどれかにしてください: {raw}")
            return default

    def number[N: (int, float)](
        self, name: str, kind: Callable[[str], N], default: N, valid: Callable[[N], bool], rule: str
    ) -> N:
        raw = self.get(name)
        if raw is None:
            return default
        try:
            value = kind(raw)
        except ValueError:
            self.problems.append(f"{name}は数で書いてください: {raw}")
            return default
        if not valid(value):
            self.problems.append(f"{name}は{rule}にしてください: {raw}")
            return default
        return value

    def read(self) -> Settings:
        source = self.choice("SOURCE", Source, Source.FAKE)
        sink = self.choice("SINK", SinkKind, SinkKind.SQLITE)
        resources_from = self.choice("RESOURCES_FROM", ResourcesFrom, ResourcesFrom.FILE)

        if source is Source.COUPA:
            why = "SOURCE=coupaのとき必須"
            coupa_host = self.require("COUPA_HOST", why)
            client_id = self.require("COUPA_CLIENT_ID", why)
            client_secret = self.require("COUPA_CLIENT_SECRET", why)
            scopes = self.require("COUPA_SCOPES", why)
            source_instance_id = self.require("SOURCE_INSTANCE_ID", why) or ""
        else:
            coupa_host = self.get("COUPA_HOST")
            client_id = self.get("COUPA_CLIENT_ID")
            client_secret = self.get("COUPA_CLIENT_SECRET")
            scopes = self.get("COUPA_SCOPES")
            source_instance_id = self.get("SOURCE_INSTANCE_ID") or FAKE_SOURCE_INSTANCE_ID

        bq_reasons = [
            f"{name}=bigqueryのとき必須"
            for name, uses_bq in [
                ("SINK", sink is SinkKind.BIGQUERY),
                ("RESOURCES_FROM", resources_from is ResourcesFrom.BIGQUERY),
            ]
            if uses_bq
        ]
        if bq_reasons:
            why = "、".join(bq_reasons)
            credentials = self.require("GOOGLE_APPLICATION_CREDENTIALS", why)
            bq_project = self.require("BQ_PROJECT", why)
            bq_dataset = self.require("BQ_DATASET", why)
            bq_location = self.require("BQ_LOCATION", why)
            if sink is SinkKind.BIGQUERY and bq_dataset not in {None, WRITABLE_DATASET}:
                self.problems.append(
                    f"BQ_DATASETは{WRITABLE_DATASET}にしてください（SINK=bigqueryで書き込むのは"
                    f"{WRITABLE_DATASET}だけです）: {bq_dataset}"
                )
        else:
            credentials = self.get("GOOGLE_APPLICATION_CREDENTIALS")
            bq_project = self.get("BQ_PROJECT")
            bq_dataset = self.get("BQ_DATASET")
            bq_location = self.get("BQ_LOCATION")

        # 偽のCoupaは、指定がなければ制限しない。手元で全件を流すのに時間がかからないように
        rate_limit_rps: float | None = None
        if source is Source.COUPA or self.get("RATE_LIMIT_RPS") is not None:
            rate_limit_rps = self.number(
                "RATE_LIMIT_RPS",
                float,
                DEFAULT_RATE_LIMIT_RPS,
                lambda v: 0 < v <= TENANT_RATE_LIMIT_RPS,
                f"0より大きく{TENANT_RATE_LIMIT_RPS:g}以下",
            )
        max_retries = self.number(
            "MAX_RETRIES", int, DEFAULT_MAX_RETRIES, lambda v: v >= 0, "0以上の整数"
        )
        timeout = self.number(
            "HTTP_TIMEOUT_SECONDS",
            float,
            DEFAULT_HTTP_TIMEOUT_SECONDS,
            lambda v: v > 0,
            "0より大きい数",
        )

        max_consecutive_failures = self.number(
            "MAX_CONSECUTIVE_FAILURES",
            int,
            DEFAULT_MAX_CONSECUTIVE_FAILURES,
            lambda v: v >= 1,
            "1以上の整数",
        )

        if self.problems:
            raise SettingsError(self.problems)
        return Settings(
            source=source,
            fake_scenario=Path(self.get("FAKE_SCENARIO") or DEFAULT_FAKE_SCENARIO),
            sink=sink,
            sqlite_path=Path(self.get("SQLITE_PATH") or DEFAULT_SQLITE_PATH),
            resources_from=resources_from,
            resources_file=DEFAULT_RESOURCES_FILE,
            api_keys_file=DEFAULT_API_KEYS_FILE,
            coupa_host=coupa_host,
            coupa_client_id=client_id,
            coupa_client_secret=client_secret,
            coupa_scopes=scopes,
            source_instance_id=source_instance_id,
            google_application_credentials=Path(credentials) if credentials else None,
            bq_project=bq_project,
            bq_dataset=bq_dataset,
            bq_job_project=self.get("BQ_JOB_PROJECT") or bq_project,
            bq_location=bq_location,
            bq_bronze_dataset=self.get("BQ_BRONZE_DATASET") or bq_dataset,
            rate_limit_rps=rate_limit_rps,
            max_retries=max_retries,
            http_timeout_seconds=timeout,
            max_consecutive_failures=max_consecutive_failures,
        )


# --- SQLiteからBigQueryへの書き出し（export） ---
# 取り込み（plan、run）の設定とは別に読む。exportに要らない変数（SOURCE、Coupaの資格情報など）を
# 求めないようにするためである。


class ExportTarget(StrEnum):
    DEV = "dev"
    PRD = "prd"


DEFAULT_EXPORT_DATASET = WRITABLE_DATASET
DEFAULT_EXPORT_LOCATION = "asia-northeast1"
DEFAULT_EXPORT_PROJECTS: dict[ExportTarget, str] = {
    ExportTarget.DEV: "mhi-gcp-general-lake-jp-dev",
    ExportTarget.PRD: "mhi-gcp-general-lake-jp-prd",
}
"""既定の書き出し先。Terraform（`terraform/envs/*.tfvars`）と合わせる。"""


@dataclass(slots=True, frozen=True, kw_only=True)
class BigQueryTarget:
    """書き出し先のBigQuery。変数は`BQ_DEV_*`、`BQ_PRD_*`から読む。"""

    name: ExportTarget
    project: str
    dataset: str
    job_project: str
    """load jobとクエリを実行するプロジェクト。"""
    location: str
    credentials: Path | None
    """サービスアカウントのキー。Noneなら`GOOGLE_APPLICATION_CREDENTIALS`か既定の資格情報を使う。"""

    @property
    def destination(self) -> str:
        return f"{self.project}.{self.dataset}"


@dataclass(slots=True, frozen=True, kw_only=True)
class ExportSettings:
    sqlite_path: Path
    target: BigQueryTarget


def read_export_settings(
    target: ExportTarget, environ: Mapping[str, str] | None = None
) -> ExportSettings:
    reader = _Reader(os.environ if environ is None else environ)
    prefix = f"BQ_{target.value.upper()}_"
    project = reader.get(f"{prefix}PROJECT") or DEFAULT_EXPORT_PROJECTS[target]
    credentials = reader.get(f"{prefix}CREDENTIALS")
    dataset = reader.get(f"{prefix}DATASET") or DEFAULT_EXPORT_DATASET
    if dataset != WRITABLE_DATASET:
        raise SettingsError(
            [
                f"{prefix}DATASETは{WRITABLE_DATASET}にしてください"
                f"（書き出せるのは{WRITABLE_DATASET}だけです）: {dataset}"
            ]
        )
    return ExportSettings(
        sqlite_path=Path(reader.get("SQLITE_PATH") or DEFAULT_SQLITE_PATH),
        target=BigQueryTarget(
            name=target,
            project=project,
            dataset=dataset,
            job_project=reader.get(f"{prefix}JOB_PROJECT") or project,
            location=reader.get(f"{prefix}LOCATION") or DEFAULT_EXPORT_LOCATION,
            credentials=Path(credentials) if credentials else None,
        ),
    )
