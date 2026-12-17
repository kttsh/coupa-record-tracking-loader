"""件数の確認（`verify`）。リソースごとに、RTSのidの数とBronzeのidの数を比べる（構想5.6節）。

クエリは`sql/verify_counts.sql`に置き、Bronzeのテーブルは`record_tracking_resources`の
`bronze_table`から埋める。先にdry runで読み取り量を表示し、確かめてから実行する。
Bronzeは、全件ロードで取得したidの範囲（ロードの記録から決める）に入るものだけを数える。
一部の範囲だけをロードしたときに、残りの範囲のidが「Bronzeだけ」に出ないようにするためである。
"""

import logging
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from string import Template
from typing import Any, cast

from google.cloud import bigquery

from coupa_record_tracking_loader.bq_writer import BigQueryClient, make_client
from coupa_record_tracking_loader.resources import ResourceConfig
from coupa_record_tracking_loader.settings import Settings
from coupa_record_tracking_loader.sink import SinkError, Table
from coupa_record_tracking_loader.table import format_table

log = logging.getLogger(__name__)

VERIFY_SQL_PATH = Path(__file__).resolve().parents[2] / "sql" / "verify_counts.sql"
GIB = 1024**3


def build_query(
    project: str,
    dataset: str,
    resources: Sequence[ResourceConfig],
    *,
    bronze_dataset: str | None = None,
) -> str:
    """RTSは`dataset`、Bronzeのparsedテーブルは`bronze_dataset`（省略すると`dataset`）から読む。"""
    bronze = bronze_dataset or dataset
    blocks = [
        f"    SELECT '{_literal(r.resource)}' AS resource, id"
        f" FROM `{project}.{bronze}.{r.bronze_table}`"
        " WHERE source_instance_id = @source_instance_id"
        for r in resources
    ]
    template = Template(VERIFY_SQL_PATH.read_text(encoding="utf-8"))
    return template.substitute(
        rts_table=f"{project}.{dataset}.{Table.SATELLITE}",
        cycles_table=f"{project}.{dataset}.{Table.LOAD_CYCLES}",
        bronze_ids="\n    UNION ALL\n".join(blocks),
    )


def query_config(
    source_instance_id: str, resources: Sequence[ResourceConfig], *, dry_run: bool
) -> bigquery.QueryJobConfig:
    return bigquery.QueryJobConfig(
        dry_run=dry_run,
        use_query_cache=not dry_run,
        query_parameters=[
            bigquery.ScalarQueryParameter("source_instance_id", "STRING", source_instance_id),
            bigquery.ArrayQueryParameter("resources", "STRING", [r.resource for r in resources]),
        ],
    )


def run_verify(
    settings: Settings,
    resources: Sequence[ResourceConfig],
    *,
    assume_yes: bool,
    client: BigQueryClient | None = None,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> int:
    if not settings.bq_project or not settings.bq_dataset:
        raise SinkError("verifyにはBQ_PROJECTとBQ_DATASETが要ります")
    sql = build_query(
        settings.bq_project,
        settings.bq_dataset,
        resources,
        bronze_dataset=settings.bq_bronze_dataset,
    )
    owned = client is None
    client = client or make_client(settings)
    try:
        dry = client.query(
            sql, job_config=query_config(settings.source_instance_id, resources, dry_run=True)
        )
        scanned = int(getattr(dry, "total_bytes_processed", 0) or 0)
        out(f"読み取り量の見込み: {scanned / GIB:,.2f} GiB（{scanned:,}バイト）")
        if not assume_yes:
            answer = ask("実行しますか？ [y/N]: ").strip().lower()
            if answer not in {"y", "yes"}:
                out("実行しませんでした。")
                return 1
        job = client.query(
            sql, job_config=query_config(settings.source_instance_id, resources, dry_run=False)
        )
        rows = [_values(row) for row in cast(Iterable[Any], job.result())]
    finally:
        if owned:
            client.close()

    headers = ["リソース", "比べた範囲", "RTSのid", "Bronzeのid", "両方", "RTSだけ", "Bronzeだけ"]
    out(format_table(headers, rows))
    out("Bronzeは、全件ロードで取得したidの範囲（比べた範囲）に入るものだけを数えています。")
    missing = [r.resource for r in resources if r.resource not in {row[0] for row in rows}]
    if missing:
        out(f"RTSにもBronzeにも行が無いリソース: {', '.join(missing)}")
    log.info("件数を確かめました", extra={"event": "verify", "rows": rows})
    return 0


def _values(row: Any) -> list[Any]:
    return [
        row["resource"],
        _coverage(row["covered_from"], row["covered_to"], row["covered_ranges"]),
        row["rts_ids"],
        row["bronze_ids"],
        row["both_ids"],
        row["only_in_rts"],
        row["only_in_bronze"],
    ]


def _coverage(covered_from: Any, covered_to: Any, ranges: Any) -> str:
    """`1〜1000000`のように出す。範囲が飛び飛びなら区間の数を添える。"""
    if covered_from is None or covered_to is None:
        return "なし"
    text = f"{covered_from}〜{covered_to}"
    if ranges is not None and int(ranges) > 1:
        text += f"（{int(ranges)}区間）"
    return text


def _literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")
