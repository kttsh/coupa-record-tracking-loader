"""実環境の計測（フェーズ7）。`scripts/probe.py`から呼ぶ。

リソースごとに、計画4章の仮定と、時間の見積もりに要る値を測り、Markdownにまとめる。

| 測るもの | 内容 |
| --- | --- |
| 最小id・最大id | `dir=desc&limit=1`と`dir=asc&limit=1`で取れるか。`order_by`が効いているか |
| keyset pagination | `id[gt]`と`id[lt_or_eq]`の同時指定で、ページの検査に通るか |
| 1ページの上限 | 50件で返るか |
| `fields` | 指定したときと指定しないときのバイト数。指定していないキーが返らないか |
| `updated-at` | タイムゾーン付きのISO 8601か（値は伏せ、形だけを書く） |
| 1ページの時間 | 中央値と95パーセンタイル（レート制限の待ちを含む） |
| 埋め込みの明細 | 発注明細の一部が、発注ヘッダの`order-lines`に欠けずに入っているか |

スコープが足りないリソースは403になる。結果の表に状態コードを書く。
応答の中身（名前、金額など）は結果に書かない。テナントの実データを残さないためである。
"""

import argparse
import logging
import re
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from coupa_record_tracking_loader.auth import TokenError
from coupa_record_tracking_loader.clock import Clock, SystemClock, utc_iso
from coupa_record_tracking_loader.files import atomic_write_text
from coupa_record_tracking_loader.http import CoupaClient, RequestFailed
from coupa_record_tracking_loader.logging_setup import setup_logging
from coupa_record_tracking_loader.paginate import (
    PAGE_LIMIT,
    PageValidationError,
    encode_fields,
    fetch_range,
    page_params,
)
from coupa_record_tracking_loader.planner import PlanError, fetch_bounds
from coupa_record_tracking_loader.resources import (
    ResourceConfig,
    ResourcesError,
    load_resources,
    select_resources,
)
from coupa_record_tracking_loader.settings import Settings, SettingsError
from coupa_record_tracking_loader.source import SourceError, open_coupa

log = logging.getLogger(__name__)

DEFAULT_OUT = Path("docs/probe-results.md")
DEFAULT_PAGES = 20
DEFAULT_EMBEDDED_KEY = "order-lines"
HEADERS_RESOURCE = "purchase_orders"
LINES_RESOURCE = "purchase_order_lines"

PROBE_FAILURES = (RequestFailed, PageValidationError, PlanError, TokenError)


@dataclass(slots=True)
class ResourceProbe:
    resource: str
    error: str | None = None
    status_code: int | None = None
    min_id: int | None = None
    max_id: int | None = None
    keyset_ok: bool | None = None
    keyset_note: str | None = None
    full_page_ok: bool | None = None
    bytes_with_fields: int | None = None
    bytes_without_fields: int | None = None
    unexpected_keys: list[str] = field(default_factory=list[str])
    updated_at_shape: str | None = None
    updated_at_ok: bool | None = None
    page_seconds: list[float] = field(default_factory=list[float])

    @property
    def fields_effective(self) -> bool | None:
        if self.bytes_with_fields is None:
            return None
        return not self.unexpected_keys

    @property
    def median_seconds(self) -> float | None:
        return statistics.median(self.page_seconds) if self.page_seconds else None

    @property
    def p95_seconds(self) -> float | None:
        if not self.page_seconds:
            return None
        if len(self.page_seconds) == 1:
            return self.page_seconds[0]
        return statistics.quantiles(self.page_seconds, n=20, method="inclusive")[-1]


@dataclass(slots=True)
class EmbeddedProbe:
    sampled_lines: int = 0
    headers: int = 0
    headers_missing: int = 0
    """発注明細の`order-header-id`に当たる発注ヘッダが、`id[in]`で返らなかった数。"""
    lines_missing: int = 0
    """発注ヘッダの`order-lines`に入っていなかった発注明細の数。"""
    error: str | None = None


def probe_resource(client: CoupaClient, resource: ResourceConfig, *, pages: int) -> ResourceProbe:
    result = ResourceProbe(resource.resource)
    assert resource.api_path is not None
    try:
        bounds = fetch_bounds(client, resource)
    except PROBE_FAILURES as e:
        result.error = f"最小id・最大id: {e}"
        result.status_code = getattr(e, "status_code", None)
        return result
    if bounds is None:
        result.error = "1件もありません"
        return result
    result.min_id, result.max_id = bounds.min_id, bounds.max_id

    try:
        with_fields = client.get_json(
            resource.api_path,
            page_params(after_id=bounds.min_id - 1, id_to=bounds.max_id, fields=resource.fields),
        )
        without_fields = client.get_json(
            resource.api_path,
            page_params(after_id=bounds.min_id - 1, id_to=bounds.max_id, fields=None),
        )
    except PROBE_FAILURES as e:
        result.error = f"fields: {e}"
        return result
    result.bytes_with_fields = with_fields.size
    result.bytes_without_fields = without_fields.size
    records = _records(with_fields.body)
    requested = {k for k in resource.fields if isinstance(k, str)}
    result.unexpected_keys = sorted({k for r in records for k in r if k not in requested})
    if records:
        raw = records[0].get(resource.updated_at_key)
        result.updated_at_shape = _shape(raw)
        result.updated_at_ok = isinstance(raw, str) and _is_aware(raw)

    try:
        for page in fetch_range(
            client,
            api_path=resource.api_path,
            id_from=bounds.min_id,
            id_to=bounds.max_id,
            fields=resource.fields,
        ):
            result.page_seconds.append(page.elapsed)
            if page.page_no == 1:
                result.full_page_ok = len(page.records) == PAGE_LIMIT or page.is_last
            if len(result.page_seconds) >= pages:
                break
        result.keyset_ok = True
    except PROBE_FAILURES as e:
        result.keyset_ok = False
        result.keyset_note = str(e)
    return result


def probe_embedded_lines(
    client: CoupaClient,
    headers: ResourceConfig,
    lines: ResourceConfig,
    *,
    embedded_key: str = DEFAULT_EMBEDDED_KEY,
) -> EmbeddedProbe:
    """発注明細の先頭の1ページについて、親の発注ヘッダの`order-lines`に入っているかを見る。"""
    result = EmbeddedProbe()
    assert headers.api_path is not None
    assert lines.api_path is not None
    parent_key = lines.parent_id_key
    if parent_key is None:
        result.error = f"{lines.resource}にparent_id_keyがありません"
        return result
    try:
        bounds = fetch_bounds(client, lines)
        if bounds is None:
            result.error = f"{lines.resource}が1件もありません"
            return result
        first = next(
            fetch_range(
                client,
                api_path=lines.api_path,
                id_from=bounds.min_id,
                id_to=bounds.max_id,
                fields=lines.fields,
            )
        )
        parent_of: dict[int, int] = {}
        for r in first.records:
            parent = r.get(parent_key)
            if isinstance(parent, int):
                parent_of[r["id"]] = parent
        header_ids = sorted(set(parent_of.values()))
        body = client.get_json(
            headers.api_path,
            {
                "id[in]": ",".join(str(i) for i in header_ids),
                "order_by": "id",
                "dir": "asc",
                "limit": str(PAGE_LIMIT),
                "fields": encode_fields(["id", {embedded_key: ["id"]}]),
            },
        ).body
    except PROBE_FAILURES as e:
        result.error = str(e)
        return result

    embedded: dict[int, set[int]] = {}
    for header in _records(body):
        children = header.get(embedded_key)
        items = cast(list[Any], children) if isinstance(children, list) else []
        embedded[header["id"]] = {
            child_id
            for c in items
            if isinstance(c, dict)
            and isinstance(child_id := cast(dict[str, Any], c).get("id"), int)
        }
    result.sampled_lines = len(parent_of)
    result.headers = len(header_ids)
    result.headers_missing = sum(1 for h in header_ids if h not in embedded)
    result.lines_missing = sum(
        1 for line_id, h in parent_of.items() if h in embedded and line_id not in embedded[h]
    )
    return result


def render_markdown(
    results: Sequence[ResourceProbe],
    embedded: EmbeddedProbe | None,
    *,
    measured_at: datetime,
    source: str,
    rate_limit_rps: float | None,
) -> str:
    lines = [
        "# 実環境の計測結果",
        "",
        f"- 計測: {utc_iso(measured_at)}（`scripts/probe.py`）",
        f"- 取得元: {source}",
        f"- 秒間の上限: {rate_limit_rps if rate_limit_rps is not None else 'なし'}",
        "- 1ページの時間はレート制限の待ちを含む",
        "",
        "## リソースごと",
        "",
        "| リソース | 最小id | 最大id | keyset | 50件 | fieldsあり（バイト） | fieldsなし（バイト）"
        " | fieldsの効き | updated-atの形 | 中央値（秒） | 95%（秒） | ページ数 | 備考 |",
        "| --- | ---: | ---: | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | --- |",
    ]
    for r in results:
        note = r.error or r.keyset_note or ""
        if r.unexpected_keys:
            note = (note + " " if note else "") + f"指定外のキー: {', '.join(r.unexpected_keys)}"
        if r.status_code == 403:
            note += "（スコープが足りない疑い）"
        lines.append(
            "| "
            + " | ".join(
                [
                    r.resource,
                    _fmt(r.min_id),
                    _fmt(r.max_id),
                    _ok(r.keyset_ok),
                    _ok(r.full_page_ok),
                    _fmt(r.bytes_with_fields),
                    _fmt(r.bytes_without_fields),
                    _ok(r.fields_effective),
                    f"`{r.updated_at_shape}`" if r.updated_at_shape else "-",
                    _sec(r.median_seconds),
                    _sec(r.p95_seconds),
                    str(len(r.page_seconds)),
                    note.replace("|", "\\|"),
                ]
            )
            + " |"
        )
    lines += ["", "## 発注ヘッダに埋め込んだ発注明細", ""]
    if embedded is None:
        lines.append("測っていない（発注ヘッダか発注明細が対象に無い）。")
    elif embedded.error:
        lines.append(f"測れなかった: {embedded.error}")
    else:
        lines += [
            f"- 発注明細の先頭の1ページ: {embedded.sampled_lines}件"
            f"（発注ヘッダ{embedded.headers}件）",
            f"- `id[in]`で返らなかった発注ヘッダ: {embedded.headers_missing}件",
            f"- 発注ヘッダの明細に入っていなかった発注明細: {embedded.lines_missing}件",
        ]
    lines += [
        "",
        "## 計画4章の仮定との照合",
        "",
        "結果を見て、`docs/plan.md`4章の表に「確かめた」「違った」を書き、"
        "違った仮定は偽のCoupaと本体の両方を直す（`fake-coupa`のskill）。",
        "",
    ]
    return "\n".join(lines)


def run_probe(
    client: CoupaClient,
    resources: Sequence[ResourceConfig],
    *,
    pages: int,
    embedded_key: str,
    clock: Clock,
    source: str,
    rate_limit_rps: float | None,
) -> str:
    results: list[ResourceProbe] = []
    for i, resource in enumerate(resources, start=1):
        log.info(
            "[%d/%d] %sを測ります",
            i,
            len(resources),
            resource.resource,
            extra={"event": "probe", "resource": resource.resource, "progress": True},
        )
        results.append(probe_resource(client, resource, pages=pages))
    by_name = {r.resource: r for r in resources}
    embedded = None
    if HEADERS_RESOURCE in by_name and LINES_RESOURCE in by_name:
        embedded = probe_embedded_lines(
            client, by_name[HEADERS_RESOURCE], by_name[LINES_RESOURCE], embedded_key=embedded_key
        )
    return render_markdown(
        results,
        embedded,
        measured_at=clock.now(),
        source=source,
        rate_limit_rps=rate_limit_rps,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="probe", description="Coupaの振る舞いを測り、結果をMarkdownにまとめる。"
    )
    parser.add_argument("--resources", help="対象のリソース（カンマ区切り）。省略するとすべて")
    parser.add_argument(
        "--pages", type=int, default=DEFAULT_PAGES, help="1ページの時間を測るページ数"
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="結果の書き先")
    parser.add_argument(
        "--embedded-key", default=DEFAULT_EMBEDDED_KEY, help="発注ヘッダに埋め込む明細のキー"
    )
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
        names = [n.strip() for n in args.resources.split(",")] if args.resources else None
        resources = select_resources(load_resources(settings), names)
        clock = SystemClock()
        with setup_logging("probe"):
            client = open_coupa(settings, clock=clock)
            try:
                text = run_probe(
                    client,
                    resources,
                    pages=args.pages,
                    embedded_key=args.embedded_key,
                    clock=clock,
                    source=f"{settings.source}（{settings.source_instance_id}）",
                    rate_limit_rps=settings.rate_limit_rps,
                )
            finally:
                client.sender.client.close()
    except (SettingsError, ResourcesError, SourceError, TokenError, RequestFailed) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    atomic_write_text(args.out, text)
    print(text)
    print(f"結果を書きました: {args.out}", file=sys.stderr)
    return 0


def _records(body: Any) -> list[dict[str, Any]]:
    if not isinstance(body, list):
        return []
    items = cast(list[Any], body)
    return [cast(dict[str, Any], r) for r in items if isinstance(r, dict) and "id" in r]


def _shape(value: Any) -> str | None:
    """値を伏せて形だけにする。`2026-11-25T13:05:12+09:00`は`9999-99-99T99:99:99+99:99`。"""
    if value is None:
        return None
    return re.sub(r"\d", "9", str(value))


def _is_aware(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _fmt(value: int | None) -> str:
    return "-" if value is None else f"{value:,}"


def _ok(value: bool | None) -> str:
    return "-" if value is None else ("OK" if value else "NG")


def _sec(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"
