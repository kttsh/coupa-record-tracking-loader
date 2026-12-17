from coupa_record_tracking_loader.settings import Settings
from coupa_record_tracking_loader.verify import build_query, run_verify
from tests.conftest import scenario_resources
from tests.fake_bigquery import FakeBigQuery
from tests.test_bq_writer import BQ_ENV

RESOURCES = list(scenario_resources().values())


def test_query_reads_each_bronze_table() -> None:
    sql = build_query("proj", "bronze", RESOURCES)
    assert "`proj.bronze.record_tracking_satellite`" in sql
    for r in RESOURCES:
        assert f"SELECT '{r.resource}' AS resource, id FROM `proj.bronze.{r.bronze_table}`" in sql
    assert sql.count("\n    UNION ALL\n") == len(RESOURCES) - 1
    assert all(line.startswith("--") for line in sql.splitlines() if "$" in line), "埋め残しが無い"


def test_bronze_is_limited_to_fetched_ranges() -> None:
    """一部の範囲だけをロードしたとき、残りの範囲のBronzeのidを「Bronzeだけ」に数えない。

    取得した範囲は`show check --plan`の覆いと同じで、succeededはid_to、failedとstoppedは
    last_idまでを覆う。
    """
    sql = build_query("proj", "bronze_tracking", RESOURCES, bronze_dataset="bronze")
    assert "FROM `proj.bronze_tracking.record_tracking_load_cycles`" in sql
    assert "load_type = 'full_load'" in sql
    assert "IF(status = 'succeeded', id_to, last_id) AS id_to" in sql
    assert "AND b.id BETWEEN c.id_from AND c.id_to" in sql


def test_dry_run_first_and_declining_runs_nothing() -> None:
    bq = FakeBigQuery()
    out: list[str] = []
    code = run_verify(
        Settings.from_env(BQ_ENV),
        RESOURCES,
        assume_yes=False,
        client=bq,
        ask=lambda _: "n",
        out=out.append,
    )
    assert code == 1
    assert len(bq.queries) == 1
    config = bq.queries[0][1]
    assert config is not None
    assert config.dry_run  # pyright: ignore[reportUnknownMemberType]
    assert "3.00 GiB" in out[0]


def test_runs_after_confirmation_and_prints_table() -> None:
    bq = FakeBigQuery(
        query_rows=[
            {
                "resource": "users",
                "covered_from": 1,
                "covered_to": 500,
                "covered_ranges": 2,
                "rts_ids": 30,
                "bronze_ids": 29,
                "both_ids": 29,
                "only_in_rts": 1,
                "only_in_bronze": 0,
            }
        ]
    )
    out: list[str] = []
    code = run_verify(
        Settings.from_env(BQ_ENV),
        RESOURCES,
        assume_yes=False,
        client=bq,
        ask=lambda _: "y",
        out=out.append,
    )
    assert code == 0
    assert len(bq.queries) == 2
    config = bq.queries[1][1]
    assert config is not None
    names = [str(p.name) for p in config.query_parameters]  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    assert names == ["source_instance_id", "resources"]
    assert "users" in out[1]
    assert "1〜500（2区間）" in out[1]
    assert "取得したidの範囲" in out[2]
    assert "RTSにもBronzeにも行が無いリソース: purchase_orders, purchase_order_lines" in out[3]


def test_bronze_tables_can_live_in_another_dataset() -> None:
    """RTSはbronze_tracking、Bronzeのparsedテーブルはbronzeに置く（BQ_BRONZE_DATASET）。"""
    sql = build_query("proj", "bronze_tracking", RESOURCES, bronze_dataset="bronze")
    assert "`proj.bronze_tracking.record_tracking_satellite`" in sql
    for r in RESOURCES:
        assert f"FROM `proj.bronze.{r.bronze_table}`" in sql
    settings = Settings.from_env({**BQ_ENV, "BQ_BRONZE_DATASET": "parsed"})
    assert settings.bq_bronze_dataset == "parsed"
    assert Settings.from_env(BQ_ENV).bq_bronze_dataset == BQ_ENV["BQ_DATASET"]
