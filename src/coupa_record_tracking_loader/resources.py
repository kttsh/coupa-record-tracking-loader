"""対象リソースの設定。

設定は2つから組み立てる。

- `record_tracking_resources`（設計書付録のDDL）の行。`RESOURCES_FROM=file`なら
  `examples/resources.json`、`bigquery`ならBigQueryの表から読む
- CoupaのAPIのキーの名前（`config/api_keys.json`）。DDLにはこれを書く列が無い。
  `parent_id_column`はBronze側の列（`order_header_id`）で、APIのキー（`order-header-id`）とは違う

キーの名前（`updated-at`か`updated_at`か）はコードに書かず、ここから読む（計画5章）。

    {
      "default": {"updated_at_key": "updated-at"},
      "resources": {
        "purchase_order_lines": {"parent_id_key": "order-header-id"}
      }
    }
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

from coupa_record_tracking_loader.paginate import FieldSpec
from coupa_record_tracking_loader.settings import ResourcesFrom, Settings

DEFAULT_UPDATED_AT_KEY = "updated-at"


class ResourcesError(ValueError):
    pass


@dataclass(slots=True, frozen=True, kw_only=True)
class ResourceConfig:
    # --- record_tracking_resourcesの列 ---
    resource: str
    bronze_table: str
    api_path: str | None
    parent_resource: str | None
    parent_id_column: str | None
    status_field: str | None
    lookback_lags_hours: tuple[int, ...]
    full_load_cycle_days: int | None
    full_load_chunk_ids: int | None
    refetch_grace_minutes: int | None
    refetch_max_per_run: int | None
    active: bool
    note: str | None
    # --- CoupaのAPIのキー（config/api_keys.json） ---
    updated_at_key: str
    parent_id_key: str | None

    @property
    def loadable(self) -> bool:
        """このローダーが全件ロードする対象か。独立にロードしない子は対象にしない。"""
        return self.active and self.api_path is not None and self.full_load_chunk_ids is not None

    @property
    def fields(self) -> list[FieldSpec]:
        """一覧で取得する項目。id、updated-at、status_field、親のidだけにする。"""
        fields: list[FieldSpec] = ["id", self.updated_at_key]
        if self.status_field:
            fields.append(self.status_field)
        if self.parent_id_key:
            fields.append(self.parent_id_key)
        return fields

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["lookback_lags_hours"] = list(self.lookback_lags_hours)
        return data

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ResourceConfig:
        """計画ファイルに写した設定を読む。"""
        return _build(raw, _ApiKeys(raw.get("updated_at_key"), raw.get("parent_id_key")))


@dataclass(slots=True, frozen=True)
class _ApiKeys:
    updated_at_key: Any
    parent_id_key: Any


def load_resources(settings: Settings) -> dict[str, ResourceConfig]:
    """`RESOURCES_FROM`に従って読む。APIのキーの設定は、どちらでも同じファイルから重ねる。"""
    match settings.resources_from:
        case ResourcesFrom.FILE:
            return load_resources_file(settings.resources_file, settings.api_keys_file)
        case ResourcesFrom.BIGQUERY:
            from coupa_record_tracking_loader.bq_writer import read_resource_rows  # noqa: PLC0415

            return resources_from_rows(
                read_resource_rows(settings), load_api_keys(settings.api_keys_file)
            )


def load_resources_file(path: Path, api_keys_file: Path) -> dict[str, ResourceConfig]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ResourcesError(f"リソースの設定を読めません: {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise ResourcesError(f"リソースの設定がJSONとして正しくありません: {path}: {e}") from e
    if not isinstance(rows, list):
        raise ResourcesError(f"リソースの設定は行の配列で書いてください: {path}")
    return resources_from_rows(rows, load_api_keys(api_keys_file))  # pyright: ignore[reportUnknownArgumentType]


def load_api_keys(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ResourcesError(f"APIのキーの設定を読めません: {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise ResourcesError(f"APIのキーの設定がJSONとして正しくありません: {path}: {e}") from e
    if not isinstance(data, dict):
        raise ResourcesError(f"APIのキーの設定はオブジェクトで書いてください: {path}")
    return data  # pyright: ignore[reportUnknownVariableType]


def resources_from_rows(
    rows: Iterable[Mapping[str, Any]], api_keys: Mapping[str, Any]
) -> dict[str, ResourceConfig]:
    """`record_tracking_resources`の行と、APIのキーの設定から組み立てる。"""
    default = api_keys.get("default", {})
    per_resource = api_keys.get("resources", {})
    if not isinstance(default, dict) or not isinstance(per_resource, dict):
        raise ResourcesError("APIのキーの設定のdefaultとresourcesはオブジェクトで書いてください")

    resources: dict[str, ResourceConfig] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, Mapping):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ResourcesError(f"{i}行目がオブジェクトではありません")
        name = row.get("resource")
        if not isinstance(name, str) or not name:
            raise ResourcesError(f"{i}行目のresourceがありません")
        if name in resources:
            raise ResourcesError(f"resourceが重複しています: {name}")
        own = per_resource.get(name, {})  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(own, dict):
            raise ResourcesError(f"APIのキーの設定のresources.{name}はオブジェクトで書いてください")
        keys = {**default, **own}  # pyright: ignore[reportUnknownVariableType]
        resources[name] = _build(
            row,
            _ApiKeys(
                keys.get("updated_at_key", DEFAULT_UPDATED_AT_KEY),  # pyright: ignore[reportUnknownMemberType]
                keys.get("parent_id_key"),  # pyright: ignore[reportUnknownMemberType]
            ),
        )
    unknown = sorted(str(k) for k in cast(dict[str, Any], per_resource) if k not in resources)
    if unknown:
        raise ResourcesError(
            f"APIのキーの設定に、リソースの設定に無いリソースがあります: {unknown}"
        )
    return resources


def select_resources(
    resources: Mapping[str, ResourceConfig], names: Iterable[str] | None
) -> list[ResourceConfig]:
    """`--resources`で指定したリソースを返す。省略したら、ロードの対象をすべて返す。"""
    if names is None:
        selected = [r for r in resources.values() if r.loadable]
        if not selected:
            raise ResourcesError("ロードの対象のリソースがありません")
        return selected
    problems: list[str] = []
    selected: list[ResourceConfig] = []
    for name in names:
        config = resources.get(name)
        if config is None:
            problems.append(f"{name}（設定にありません）")
        elif not config.loadable:
            problems.append(
                f"{name}（activeでない、api_pathが無い、またはfull_load_chunk_idsが無い）"
            )
        elif config not in selected:
            selected.append(config)
    if problems:
        choices = ", ".join(r.resource for r in resources.values() if r.loadable)
        raise ResourcesError(
            f"ロードできないリソースがあります: {'、'.join(problems)}。対象は: {choices}"
        )
    return selected


def _build(row: Mapping[str, Any], keys: _ApiKeys) -> ResourceConfig:
    name = str(row.get("resource"))

    def text(key: str, *, required: bool = False) -> str | None:
        value = row.get(key)
        if value is None:
            if required:
                raise ResourcesError(f"{name}: {key}がありません")
            return None
        if not isinstance(value, str):
            raise ResourcesError(f"{name}: {key}は文字列にしてください: {value!r}")
        return value

    def integer(key: str) -> int | None:
        value = row.get(key)
        if value is None:
            return None
        # boolはintの派生なので弾く。BigQueryのINT64は文字列で返ることがあるので読み直す
        if isinstance(value, bool):
            raise ResourcesError(f"{name}: {key}は整数にしてください: {value!r}")
        try:
            return int(value)
        except TypeError, ValueError:
            raise ResourcesError(f"{name}: {key}は整数にしてください: {value!r}") from None

    active = row.get("active")
    if not isinstance(active, bool):
        raise ResourcesError(f"{name}: activeはtrueかfalseにしてください: {active!r}")
    lags_value: Any = row.get("lookback_lags_hours") or []
    if not isinstance(lags_value, list | tuple):
        raise ResourcesError(f"{name}: lookback_lags_hoursは配列にしてください")
    lags_raw = cast(list[Any], lags_value)
    api_path = text("api_path")
    if api_path is not None and not api_path.startswith("/"):
        raise ResourcesError(f"{name}: api_pathは/で始めてください: {api_path}")
    chunk = integer("full_load_chunk_ids")
    if chunk is not None and chunk < 1:
        raise ResourcesError(f"{name}: full_load_chunk_idsは1以上にしてください: {chunk}")

    updated_at_key = keys.updated_at_key
    if not isinstance(updated_at_key, str) or not updated_at_key:
        raise ResourcesError(f"{name}: updated_at_keyは文字列にしてください: {updated_at_key!r}")
    parent_id_key = keys.parent_id_key
    if parent_id_key is not None and (not isinstance(parent_id_key, str) or not parent_id_key):
        raise ResourcesError(f"{name}: parent_id_keyは文字列にしてください: {parent_id_key!r}")
    parent_resource = text("parent_resource")
    config = ResourceConfig(
        resource=name,
        bronze_table=text("bronze_table", required=True) or "",
        api_path=api_path,
        parent_resource=parent_resource,
        parent_id_column=text("parent_id_column"),
        status_field=text("status_field"),
        lookback_lags_hours=tuple(int(v) for v in lags_raw),
        full_load_cycle_days=integer("full_load_cycle_days"),
        full_load_chunk_ids=chunk,
        refetch_grace_minutes=integer("refetch_grace_minutes"),
        refetch_max_per_run=integer("refetch_max_per_run"),
        active=active,
        note=text("note"),
        updated_at_key=updated_at_key,
        parent_id_key=parent_id_key,
    )
    if config.loadable and parent_resource is not None and parent_id_key is None:
        # 親を持つリソースは、RTSのsrc_parent_idに親のidを書くので、APIのキーが要る
        raise ResourcesError(
            f"{name}: 親（{parent_resource}）を持つので、"
            "APIのキーの設定にparent_id_keyを書いてください"
        )
    return config
