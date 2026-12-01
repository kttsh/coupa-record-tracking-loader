"""偽のCoupaのシナリオ（データと障害の定義）。

シナリオはJSONで書く。例は`examples/fake_scenario.json`。

    {
      "updated_at_range": ["2023-04-01T00:00:00+09:00", "2026-11-30T23:59:59+09:00"],
      "resources": {
        "purchase_orders": {
          "api_path": "/api/purchase_orders",
          "count": 3000, "id_start": 120001, "gap_ratio": 0.05, "seed": 1,
          "status_field": "status"
        },
        "purchase_order_lines": {
          "...": "...",
          "parent": {"resource": "purchase_orders", "field": "order-header-id",
                     "embedded_as": "order-lines"}
        }
      },
      "faults": [
        {"resource": "purchase_orders", "page": 3, "kind": "503", "times": 2}
      ]
    }

`parent.embedded_as`を書くと、親の一覧の各行に、その名前で子の行の配列を埋め込んで返す
（発注ヘッダの`order-lines`）。`fields=["id", {"order-lines": ["id"]}]`のように絞れる。

障害の`page`は、そのリソースの一覧のGETで200を返した回数に1を足した数で数える。
最大idや最小idの問い合わせ（`limit=1`）も1ページとして数える。
`times`は障害を起こす回数で、`null`なら止めずに起こし続ける。省略すると1回。
エラーを返す障害はページを進めないので、同じページで`times`回失敗してから成功する。
ページの中身を崩す障害は、`page`から続く`times`ページに起こす。
"""

import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


class FaultKind(StrEnum):
    TOO_MANY_REQUESTS = "429"
    INTERNAL_SERVER_ERROR = "500"
    BAD_GATEWAY = "502"
    SERVICE_UNAVAILABLE = "503"
    GATEWAY_TIMEOUT = "504"
    UNAUTHORIZED = "401"
    CONNECT_ERROR = "connect_error"
    READ_TIMEOUT = "read_timeout"
    UNSORTED = "unsorted"
    OUT_OF_RANGE = "out_of_range"
    IGNORE_FIELDS = "ignore_fields"
    IGNORE_ORDER_BY = "ignore_order_by"

    @property
    def status_code(self) -> int | None:
        """HTTPのエラーを返す障害なら、その状態コード。"""
        return int(self.value) if self.value.isdigit() else None

    @property
    def alters_page(self) -> bool:
        """200を返し、ページの中身を崩す障害か。"""
        return self in _PAGE_ALTERING


_PAGE_ALTERING = frozenset(
    {
        FaultKind.UNSORTED,
        FaultKind.OUT_OF_RANGE,
        FaultKind.IGNORE_FIELDS,
        FaultKind.IGNORE_ORDER_BY,
    }
)

DEFAULT_STATUS_VALUES = ("draft", "pending_approval", "approved", "issued", "closed", "cancelled")
DEFAULT_UPDATED_AT_RANGE = ("2023-04-01T00:00:00+09:00", "2026-11-30T23:59:59+09:00")


class ScenarioError(ValueError):
    pass


@dataclass(slots=True, frozen=True, kw_only=True)
class ParentSpec:
    resource: str
    field: str
    embedded_as: str | None = None
    """親の一覧に、この名前で子の行を埋め込む。Noneなら埋め込まない。"""


@dataclass(slots=True, frozen=True, kw_only=True)
class ResourceSpec:
    name: str
    api_path: str
    count: int
    id_start: int
    gap_ratio: float
    seed: int
    status_field: str | None
    status_values: tuple[str, ...]
    parent: ParentSpec | None


@dataclass(slots=True, frozen=True, kw_only=True)
class FaultSpec:
    kind: FaultKind
    resource: str | None
    page: int
    times: int | None
    retry_after: str | None


@dataclass(slots=True, frozen=True, kw_only=True)
class Scenario:
    resources: dict[str, ResourceSpec]
    faults: tuple[FaultSpec, ...]
    updated_from: datetime
    updated_to: datetime

    @classmethod
    def from_dict(cls, data: Any) -> Scenario:
        root = _as_dict(data, "シナリオ")
        range_raw = root.get("updated_at_range", list(DEFAULT_UPDATED_AT_RANGE))
        if not isinstance(range_raw, list) or len(range_raw) != 2:  # pyright: ignore[reportUnknownArgumentType]
            raise ScenarioError("updated_at_rangeは[開始, 終了]の配列で書いてください")
        updated_from = _parse_aware(range_raw[0], "updated_at_range[0]")
        updated_to = _parse_aware(range_raw[1], "updated_at_range[1]")
        if updated_from >= updated_to:
            raise ScenarioError("updated_at_rangeの開始は終了より前にしてください")

        resources_raw = _as_dict(root.get("resources"), "resources")
        resources = {
            name: _resource_spec(name, _as_dict(spec, f"resources.{name}"))
            for name, spec in resources_raw.items()
        }
        for spec in resources.values():
            if spec.parent and spec.parent.resource not in resources:
                raise ScenarioError(
                    f"resources.{spec.name}.parentのリソースがありません: {spec.parent.resource}"
                )
        paths = [spec.api_path for spec in resources.values()]
        if len(paths) != len(set(paths)):
            raise ScenarioError("api_pathが重複しています")

        faults_raw = root.get("faults", [])
        if not isinstance(faults_raw, list):
            raise ScenarioError("faultsは配列で書いてください")
        faults = tuple(
            _fault_spec(i, _as_dict(item, f"faults[{i}]"), resources)
            for i, item in enumerate(faults_raw)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        )
        return cls(
            resources=resources,
            faults=faults,
            updated_from=updated_from,
            updated_to=updated_to,
        )


def load_scenario(path: Path) -> Scenario:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ScenarioError(f"シナリオのファイルを読めません: {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise ScenarioError(f"シナリオのファイルがJSONとして正しくありません: {path}: {e}") from e
    return Scenario.from_dict(data)


def _resource_spec(name: str, raw: dict[str, Any]) -> ResourceSpec:
    where = f"resources.{name}"
    api_path = _require(raw, "api_path", str, where)
    if not api_path.startswith("/api/"):
        raise ScenarioError(f"{where}.api_pathは/api/で始めてください: {api_path}")
    count = _require(raw, "count", int, where)
    id_start = _require(raw, "id_start", int, where)
    if count < 0 or id_start < 1:
        raise ScenarioError(f"{where}: countは0以上、id_startは1以上にしてください")
    gap_ratio = float(raw.get("gap_ratio", 0.0))
    if not 0.0 <= gap_ratio < 1.0:
        raise ScenarioError(f"{where}.gap_ratioは0以上1未満にしてください")
    status_field = raw.get("status_field")
    if status_field is not None and not isinstance(status_field, str):
        raise ScenarioError(f"{where}.status_fieldは文字列かnullにしてください")
    status_values = tuple(str(v) for v in raw.get("status_values", DEFAULT_STATUS_VALUES))
    parent_raw = raw.get("parent")
    parent = None
    if parent_raw is not None:
        p = _as_dict(parent_raw, f"{where}.parent")
        parent = ParentSpec(
            resource=_require(p, "resource", str, f"{where}.parent"),
            field=_require(p, "field", str, f"{where}.parent"),
            embedded_as=_optional_str(p, "embedded_as", f"{where}.parent"),
        )
    return ResourceSpec(
        name=name,
        api_path=api_path,
        count=count,
        id_start=id_start,
        gap_ratio=gap_ratio,
        seed=_require(raw, "seed", int, where),
        status_field=status_field,
        status_values=status_values,
        parent=parent,
    )


def _fault_spec(index: int, raw: dict[str, Any], resources: dict[str, ResourceSpec]) -> FaultSpec:
    where = f"faults[{index}]"
    try:
        kind = FaultKind(str(raw.get("kind")))
    except ValueError:
        choices = ", ".join(k.value for k in FaultKind)
        raise ScenarioError(f"{where}.kindは次のどれかにしてください: {choices}") from None
    resource = raw.get("resource")
    if resource is not None and resource not in resources:
        raise ScenarioError(f"{where}.resourceがresourcesにありません: {resource}")
    page = _require(raw, "page", int, where)
    if page < 1:
        raise ScenarioError(f"{where}.pageは1以上にしてください")
    times = raw.get("times", 1)
    if times is not None and (not isinstance(times, int) or times < 1):
        raise ScenarioError(f"{where}.timesは1以上の整数かnullにしてください")
    retry_after = raw.get("retry_after")
    if retry_after is not None and kind is not FaultKind.TOO_MANY_REQUESTS:
        raise ScenarioError(f"{where}.retry_afterは429にだけ指定できます")
    return FaultSpec(
        kind=kind,
        resource=resource,
        page=page,
        times=times,
        retry_after=None if retry_after is None else str(retry_after),
    )


def _as_dict(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScenarioError(f"{where}はオブジェクトで書いてください")
    return value  # pyright: ignore[reportUnknownVariableType]


def _require[T](raw: dict[str, Any], key: str, kind: type[T], where: str) -> T:
    value = raw.get(key)
    # boolはintの派生なので、intを求めるところでは弾く
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ScenarioError(f"{where}.{key}は{kind.__name__}で書いてください")
    return value


def _optional_str(raw: dict[str, Any], key: str, where: str) -> str | None:
    value = raw.get(key)
    if value is not None and not isinstance(value, str):
        raise ScenarioError(f"{where}.{key}は文字列かnullにしてください")
    return value


def _parse_aware(value: Any, where: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        raise ScenarioError(f"{where}はISO 8601の日時で書いてください: {value}") from None
    if parsed.tzinfo is None:
        raise ScenarioError(f"{where}にはタイムゾーンを付けてください: {value}")
    return parsed
