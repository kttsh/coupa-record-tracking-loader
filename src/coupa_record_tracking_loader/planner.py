"""計画（`plan`）: 最小idと最大idを取得し、idの範囲に分ける。

- 最小idから`full_load_chunk_ids`の幅で範囲を分ける。idが1から始まらないリソースで、
  空の範囲を作らないためである
- 最後の範囲の`id_to`は、計画を作った時点の最大idにする。ロード中に作られた新しいidを、
  不在と誤って判定しないためである（設計書10章）
- リフレッシュでは`--id-from`と`--id-to`で範囲を絞る。上限は最大idを超えないようにする

最大idは`order_by=id&dir=desc&limit=1`、最小idは`order_by=id&dir=asc&limit=1`で取得する
（計画5章の仮定）。`order_by`が無視されると、最大でないidを最大idとみなし、それより大きいidが
どの範囲にも入らない。これを防ぐため、`id[gt]=最大id`と`id[lt]=最小id`が空であることを確かめる。
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from coupa_record_tracking_loader.clock import Clock
from coupa_record_tracking_loader.http import CoupaClient
from coupa_record_tracking_loader.paginate import encode_fields
from coupa_record_tracking_loader.plan_file import Attempt, Plan, PlanRange
from coupa_record_tracking_loader.resources import ResourceConfig

log = logging.getLogger(__name__)


class PlanError(Exception):
    pass


@dataclass(slots=True, frozen=True, kw_only=True)
class IdBounds:
    min_id: int
    max_id: int


def fetch_bounds(client: CoupaClient, resource: ResourceConfig) -> IdBounds | None:
    """そのリソースの最小idと最大id。1件も無ければNone。"""
    assert resource.api_path is not None
    max_id = _edge_id(client, resource.api_path, {"dir": "desc"})
    min_id = _edge_id(client, resource.api_path, {"dir": "asc"})
    if max_id is None or min_id is None:
        return None
    beyond_max = _edge_id(client, resource.api_path, {"dir": "asc", "id[gt]": str(max_id)})
    if beyond_max is not None:
        raise PlanError(
            f"{resource.resource}: 最大idとして得た{max_id}より大きいid（{beyond_max}）があります。"
            "order_byが効いていない疑いがあります"
        )
    below_min = _edge_id(client, resource.api_path, {"dir": "desc", "id[lt]": str(min_id)})
    if below_min is not None:
        raise PlanError(
            f"{resource.resource}: 最小idとして得た{min_id}より小さいid（{below_min}）があります。"
            "order_byが効いていない疑いがあります"
        )
    if min_id > max_id:
        raise PlanError(f"{resource.resource}: 最小id（{min_id}）が最大id（{max_id}）より大きい")
    return IdBounds(min_id=min_id, max_id=max_id)


def split_ranges(lower: int, upper: int, chunk: int) -> list[tuple[int, int]]:
    """`lower`から`upper`まで（両端を含む）を、幅`chunk`の範囲に分ける。"""
    if chunk < 1:
        raise ValueError(f"chunkは1以上: {chunk}")
    ranges: list[tuple[int, int]] = []
    start = lower
    while start <= upper:
        end = min(start + chunk - 1, upper)
        ranges.append((start, end))
        start = end + 1
    return ranges


def make_plan(
    client: CoupaClient,
    resources: Sequence[ResourceConfig],
    *,
    clock: Clock,
    code_version: str,
    source_instance_id: str,
    id_from: int | None = None,
    id_to: int | None = None,
) -> Plan:
    if id_from is not None and id_to is not None and id_from > id_to:
        raise PlanError(f"--id-from（{id_from}）が--id-to（{id_to}）より大きい")
    ranges: list[PlanRange] = []
    for resource in resources:
        assert resource.full_load_chunk_ids is not None
        bounds = fetch_bounds(client, resource)
        if bounds is None:
            log.warning(
                "%s: 1件もありません。範囲を作りません",
                resource.resource,
                extra={"event": "plan_empty", "resource": resource.resource, "progress": True},
            )
            continue
        lower = bounds.min_id if id_from is None else max(id_from, bounds.min_id)
        upper = bounds.max_id if id_to is None else min(id_to, bounds.max_id)
        pieces = split_ranges(lower, upper, resource.full_load_chunk_ids)
        log.info(
            "%s: id %d〜%d（最小%d、最大%d）を%d個の範囲に分けました",
            resource.resource,
            lower,
            upper,
            bounds.min_id,
            bounds.max_id,
            len(pieces),
            extra={
                "event": "plan_resource",
                "resource": resource.resource,
                "min_id": bounds.min_id,
                "max_id": bounds.max_id,
                "ranges": len(pieces),
                "progress": True,
            },
        )
        ranges.extend(
            PlanRange(
                resource=resource.resource,
                id_from=lo,
                id_to=hi,
                attempts=[Attempt(id_from=lo)],
            )
            for lo, hi in pieces
        )
    return Plan(
        plan_id=str(uuid.uuid7()),
        created_at=clock.now(),
        code_version=code_version,
        source_instance_id=source_instance_id,
        resources={r.resource: r for r in resources},
        ranges=ranges,
    )


def _edge_id(client: CoupaClient, api_path: str, extra: dict[str, str]) -> int | None:
    params = {"order_by": "id", "limit": "1", "fields": encode_fields(["id"]), **extra}
    body: Any = client.get_json(api_path, params).body
    if not isinstance(body, list):
        raise PlanError(f"{api_path}: 応答が配列ではありません（{type(body).__name__}）")
    items = cast(list[Any], body)
    if not items:
        return None
    if len(items) > 1:
        raise PlanError(f"{api_path}: limit=1が効いていません（{len(items)}件）")
    first = items[0]
    record_id: Any = cast(dict[str, Any], first).get("id") if isinstance(first, dict) else None
    if not isinstance(record_id, int) or isinstance(record_id, bool):
        raise PlanError(f"{api_path}: idが整数ではありません: {record_id!r}")
    return record_id
