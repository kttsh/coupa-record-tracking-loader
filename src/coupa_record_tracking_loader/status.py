"""計画の進み具合（`status`）。

計画ファイルだけを読み、リソースごとの範囲の数を状態別に数える。
残りの時間は、取得し終えた試行の「idの幅あたりのページ数」と「1ページあたりの秒数」から出す目安である。
"""

from dataclasses import dataclass, field

from coupa_record_tracking_loader.plan_file import AttemptState, LoadStatus, Plan, PlanRange
from coupa_record_tracking_loader.table import format_table


@dataclass(slots=True)
class ResourceStatus:
    resource: str
    ranges: int = 0
    finished: int = 0
    failed: int = 0
    stopped: int = 0
    unwritten: int = 0
    """取得し終えたが、書き込みが終わっていない（uploadで書き込む）。"""
    interrupted: int = 0
    """取得の途中でプロセスが止まった（`fetching`）。"""
    pending: int = 0
    records: int = 0
    pages: int = 0
    scanned_ids: int = 0
    """取得し終えたidの幅。"""
    remaining_ids: int = 0
    estimated_pages: float | None = None


@dataclass(slots=True)
class StatusReport:
    plan: Plan
    resources: list[ResourceStatus] = field(default_factory=list[ResourceStatus])
    seconds_per_page: float | None = None
    remaining_pages: float | None = None

    @property
    def remaining_seconds(self) -> float | None:
        if self.seconds_per_page is None or self.remaining_pages is None:
            return None
        return self.seconds_per_page * self.remaining_pages


def summarize(plan: Plan) -> StatusReport:
    by_resource: dict[str, ResourceStatus] = {}
    total_pages = 0
    total_seconds = 0.0
    for rng in plan.ranges:
        st = by_resource.setdefault(rng.resource, ResourceStatus(rng.resource))
        st.ranges += 1
        _count_state(st, rng)
        for att in rng.attempts:
            if att.state in {AttemptState.PENDING, AttemptState.FETCHING}:
                continue
            st.records += att.records
            st.pages += att.pages
            total_pages += att.pages
            total_seconds += att.fetch_seconds
            end = rng.id_to if att.status is LoadStatus.SUCCEEDED else att.last_id
            if end is not None:
                st.scanned_ids += end - att.id_from + 1
        st.remaining_ids += _remaining_ids(rng)

    report = StatusReport(plan=plan, resources=list(by_resource.values()))
    if total_pages:
        report.seconds_per_page = total_seconds / total_pages
    overall_density = (
        sum(s.pages for s in report.resources) / sum(s.scanned_ids for s in report.resources)
        if any(s.scanned_ids for s in report.resources)
        else None
    )
    remaining = 0.0
    for st in report.resources:
        density = st.pages / st.scanned_ids if st.scanned_ids else overall_density
        if density is None:
            if st.remaining_ids:
                return report
            continue
        st.estimated_pages = st.remaining_ids * density
        remaining += st.estimated_pages
    report.remaining_pages = remaining
    return report


def format_status(report: StatusReport) -> str:
    plan = report.plan
    headers = ["リソース", "範囲", "完了", "失敗", "停止", "書き込み待ち", "中断", "未着手", "件数"]
    counts = [
        [
            s.ranges,
            s.finished,
            s.failed,
            s.stopped,
            s.unwritten,
            s.interrupted,
            s.pending,
            s.records,
        ]
        for s in report.resources
    ]
    rows: list[list[str | int]] = [
        [s.resource, *c] for s, c in zip(report.resources, counts, strict=True)
    ]
    rows.append(["合計", *(sum(c[i] for c in counts) for i in range(len(headers) - 1))])
    lines = [
        f"計画 {plan.plan_id}"
        f"（作成 {plan.created_at:%Y-%m-%d %H:%M} UTC、範囲 {len(plan.ranges)}）",
        "",
        format_table(headers, rows),
        "",
    ]
    if all(s.finished == s.ranges for s in report.resources):
        lines.append("すべての範囲が終わりました。")
    elif report.seconds_per_page is None:
        lines.append("まだ取得した範囲がないので、残りの時間は出せません。")
    else:
        lines.append(f"1ページあたり平均{report.seconds_per_page:.2f}秒")
        seconds = report.remaining_seconds
        if seconds is None or report.remaining_pages is None:
            lines.append("残りの時間は、どのリソースもまだ取得していないので出せません。")
        else:
            lines.append(f"残りの目安: 約{report.remaining_pages:,.0f}ページ、{_duration(seconds)}")
    if any(s.unwritten for s in report.resources):
        lines.append("書き込み待ちの範囲があります。uploadで書き込めます（runでも書き込みます）。")
    if any(s.failed for s in report.resources):
        lines.append(
            "失敗した範囲があります。ログで理由を確かめ、runを実行すると続きから取得します。"
        )
    return "\n".join(lines)


def _count_state(st: ResourceStatus, rng: PlanRange) -> None:
    att = rng.current
    if rng.finished:
        st.finished += 1
        return
    match att.state:
        case AttemptState.PENDING:
            st.pending += 1
        case AttemptState.FETCHING:
            st.interrupted += 1
        case AttemptState.FETCHED | AttemptState.RTS_LOADED:
            st.unwritten += 1
        case AttemptState.DONE if att.status is LoadStatus.STOPPED:
            st.stopped += 1
        case AttemptState.DONE:
            st.failed += 1


def _remaining_ids(rng: PlanRange) -> int:
    if rng.finished:
        return 0
    att = rng.current
    if att.state in {AttemptState.PENDING, AttemptState.FETCHING}:
        start = att.id_from
    elif att.status is LoadStatus.SUCCEEDED:
        return 0
    else:
        start = rng.next_id_from()
    return max(rng.id_to - start + 1, 0)


def _duration(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}時間{minutes}分"
    return f"{minutes}分" if minutes else f"{int(seconds)}秒"
