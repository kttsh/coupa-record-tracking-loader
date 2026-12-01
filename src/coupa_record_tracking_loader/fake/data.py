"""偽のCoupaが返すデータの生成。

本物に近い形にする。

- idは`id_start`から始め、`gap_ratio`の割合で欠番を入れる
- `created-at`と`updated-at`は`+09:00`付きの文字列にする
- `status_field`があるリソースは、その値を持つ
- 親を持つリソース（発注明細など）は、親のidを`parent.field`（`order-header-id`など）に持つ
- `fields`で絞らないときに返す項目（`created-by`など）も持たせる

同じシナリオからは、毎回同じデータを作る。
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from coupa_record_tracking_loader.fake.scenario import ResourceSpec, Scenario, ScenarioError

JST = timezone(timedelta(hours=9))

type Record = dict[str, Any]


@dataclass(slots=True, frozen=True)
class ResourceData:
    spec: ResourceSpec
    ids: list[int]
    """昇順のid。`records`と同じ並び。"""
    records: list[Record]


def generate(scenario: Scenario) -> dict[str, ResourceData]:
    """シナリオのすべてのリソースのデータを作る。親を子より先に作る。"""
    generated: dict[str, ResourceData] = {}

    def build(name: str, chain: tuple[str, ...]) -> ResourceData:
        if name in generated:
            return generated[name]
        if name in chain:
            raise ScenarioError(f"parentが循環しています: {' -> '.join((*chain, name))}")
        spec = scenario.resources[name]
        parent_ids = build(spec.parent.resource, (*chain, name)).ids if spec.parent else None
        data = generate_resource(spec, scenario.updated_from, scenario.updated_to, parent_ids)
        generated[name] = data
        return data

    for name in scenario.resources:
        build(name, ())
    return {name: generated[name] for name in scenario.resources}


def generate_resource(
    spec: ResourceSpec,
    updated_from: datetime,
    updated_to: datetime,
    parent_ids: list[int] | None = None,
) -> ResourceData:
    rng = random.Random(spec.seed)
    span = (updated_to - updated_from).total_seconds()
    ids: list[int] = []
    records: list[Record] = []
    next_id = spec.id_start
    while len(ids) < spec.count:
        if rng.random() < spec.gap_ratio:
            next_id += 1
            continue
        created = updated_from + timedelta(seconds=rng.uniform(0, span))
        updated = created + timedelta(
            seconds=rng.uniform(0, (updated_to - created).total_seconds())
        )
        user_id = rng.randint(1, 500)
        record: Record = {
            "id": next_id,
            "created-at": _coupa_datetime(created),
            "updated-at": _coupa_datetime(updated),
        }
        if spec.status_field:
            record[spec.status_field] = rng.choice(spec.status_values)
        if spec.parent:
            if not parent_ids:
                raise ScenarioError(f"{spec.name}の親({spec.parent.resource})のデータが0件です")
            record[spec.parent.field] = rng.choice(parent_ids)
        record["created-by"] = {"id": user_id, "login": f"user{user_id:04d}"}
        record["updated-by"] = {"id": user_id, "login": f"user{user_id:04d}"}
        record["custom-fields"] = {}
        ids.append(next_id)
        records.append(record)
        next_id += 1
    return ResourceData(spec=spec, ids=ids, records=records)


def _coupa_datetime(value: datetime) -> str:
    return value.astimezone(JST).isoformat(timespec="seconds")
