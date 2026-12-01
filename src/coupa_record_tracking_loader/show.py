"""結果の閲覧（`show`）。SQLiteに入った結果をターミナルに表で出す。

集計は`sql/sqlite_schema.sql`のビュー（`v_resource_summary`、`v_cycles`、`v_check`）に置き、
ここではビューを読むだけにする。計画ファイルとの突き合わせ（`show check --plan`）だけは、
計画ファイルがSQLiteの外にあるのでここで行う。

`show check`の検査は、フェーズ6の障害の試験の判定にも使う（`run_checks`）。
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from coupa_record_tracking_loader.plan_file import Plan
from coupa_record_tracking_loader.table import format_table

PLAN_COVERAGE_CHECK_NO = 6


@dataclass(slots=True, frozen=True, kw_only=True)
class CheckResult:
    check_no: int
    description: str
    ng: int
    details: list[str] = field(default_factory=list[str])

    @property
    def ok(self) -> bool:
        return self.ng == 0


def show_summary(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        "SELECT resource, rts_rows, ids, min_id, max_id, succeeded, failed, stopped,"
        " last_finished_at FROM v_resource_summary"
    ).fetchall()
    if not rows:
        return "まだ何も書き込まれていません。"
    headers = [
        "リソース",
        "行数",
        "idの数",
        "最小id",
        "最大id",
        "succeeded",
        "failed",
        "stopped",
        "最後のロード（UTC）",
    ]
    return format_table(headers, [[*r[:8], _short_time(r[8])] for r in rows])


def show_cycles(
    conn: sqlite3.Connection, *, resource: str | None = None, status: str | None = None
) -> str:
    sql = (
        "SELECT load_cycle_id, resource, id_from, id_to, last_id, status, completed, pages,"
        " records, rts_rows, started_at, finished_at, error_message FROM v_cycles"
    )
    conditions: list[str] = []
    params: list[Any] = []
    if resource is not None:
        conditions.append("resource = ?")
        params.append(resource)
    if status is not None:
        conditions.append("status = ?")
        params.append(status)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY started_at, load_cycle_id"
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return "当てはまるロードの記録はありません。"
    headers = [
        "load_cycle_id",
        "リソース",
        "id_from",
        "id_to",
        "last_id",
        "status",
        "completed",
        "ページ",
        "records",
        "RTSの行",
        "開始（UTC）",
        "終了（UTC）",
    ]
    table = format_table(
        headers,
        [[*r[:6], bool(r[6]), *r[7:10], _short_time(r[10]), _short_time(r[11])] for r in rows],
    )
    errors = [f"  {r[0]}: {r[12]}" for r in rows if r[12]]
    if errors:
        table += "\n\n失敗の内容:\n" + "\n".join(errors)
    return table


def show_id(conn: sqlite3.Connection, *, resource: str, record_id: int) -> str:
    rows = conn.execute(
        "SELECT s.src_updated_at, s.src_status, s.src_parent_id, s.load_datetime,"
        " s.load_cycle_id, s.page_no, c.status"
        " FROM record_tracking_satellite AS s"
        " LEFT JOIN record_tracking_load_cycles AS c USING (load_cycle_id)"
        " WHERE s.resource = ? AND s.id = ?"
        " ORDER BY s.load_datetime, s.load_cycle_id",
        (resource, record_id),
    ).fetchall()
    if not rows:
        return f"{resource}のid {record_id}はRTSにありません。"
    headers = [
        "src_updated_at",
        "src_status",
        "src_parent_id",
        "load_datetime",
        "load_cycle_id",
        "ページ",
        "ロードの結果",
    ]
    return format_table(headers, [list(r) for r in rows])


def run_checks(conn: sqlite3.Connection, plan: Plan | None = None) -> list[CheckResult]:
    results = [
        CheckResult(check_no=no, description=description, ng=ng)
        for no, description, ng in conn.execute(
            "SELECT check_no, description, ng FROM v_check ORDER BY check_no"
        )
    ]
    if plan is not None:
        results.append(check_plan_coverage(conn, plan))
    return results


def check_plan_coverage(conn: sqlite3.Connection, plan: Plan) -> CheckResult:
    """計画の範囲が、ロードで覆われているか。

    `succeeded`のロードは`id_from`〜`id_to`を、`failed`と`stopped`のロードは`id_from`〜`last_id`を
    覆う。続きの試行は`last_id + 1`から始まるので、試行を合わせて範囲を覆えばよい。
    """
    cycles: dict[str, tuple[int, int, str, int | None]] = {
        row[0]: (row[1], row[2], row[3], row[4])
        for row in conn.execute(
            "SELECT load_cycle_id, id_from, id_to, status, last_id FROM record_tracking_load_cycles"
            " WHERE load_cycle_id IS NOT NULL"
        )
    }
    details: list[str] = []
    for rng in plan.ranges:
        intervals: list[tuple[int, int]] = []
        for att in rng.attempts:
            if att.load_cycle_id is None or att.load_cycle_id not in cycles:
                continue
            id_from, id_to, status, last_id = cycles[att.load_cycle_id]
            if status == "succeeded":
                intervals.append((id_from, id_to))
            elif last_id is not None:
                intervals.append((id_from, last_id))
        gaps = _gaps(rng.id_from, rng.id_to, intervals)
        if gaps:
            parts = "、".join(f"{lo}〜{hi}" for lo, hi in gaps)
            details.append(f"{rng.resource} {rng.id_from}〜{rng.id_to}: {parts}が覆われていません")
    return CheckResult(
        check_no=PLAN_COVERAGE_CHECK_NO,
        description="計画の範囲のうち、ロードで覆われていない部分がある範囲",
        ng=len(details),
        details=details,
    )


def format_checks(results: Sequence[CheckResult]) -> str:
    rows = [[r.check_no, "OK" if r.ok else "NG", r.ng, r.description] for r in results]
    lines = [format_table(["No", "結果", "件数", "検査"], rows)]
    details = [d for r in results for d in r.details]
    if details:
        lines += ["", *details[:50]]
        if len(details) > 50:
            lines.append(f"ほか{len(details) - 50}件")
    lines += ["", "すべてOK" if all(r.ok for r in results) else "NGがあります"]
    return "\n".join(lines)


def _gaps(lower: int, upper: int, intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    gaps: list[tuple[int, int]] = []
    cursor = lower
    for lo, hi in sorted(intervals):
        if lo > cursor:
            gaps.append((cursor, min(lo - 1, upper)))
        cursor = max(cursor, hi + 1)
        if cursor > upper:
            break
    if cursor <= upper:
        gaps.append((cursor, upper))
    return [(lo, hi) for lo, hi in gaps if lo <= hi]


def _short_time(value: str | None) -> str | None:
    """`2026-12-01T03:00:00.000000Z`を`2026-12-01 03:00:00`にする。"""
    if value is None:
        return None
    return value.replace("T", " ")[:19]
