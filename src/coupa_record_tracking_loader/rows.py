"""RTSの行とロードの記録の行（構想3.2節、3.3節）と、NDJSONへの書き出し。

NDJSONはUTF-8、改行はLFで、日時はUTCのISO 8601で書く。列は設計書付録のDDLと同じにする。
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from coupa_record_tracking_loader.clock import Clock, parse_utc, utc_iso
from coupa_record_tracking_loader.files import atomic_write_lines
from coupa_record_tracking_loader.plan_file import LoadStatus
from coupa_record_tracking_loader.resources import ResourceConfig

DATA_DIR = Path("data")
HTTP_STATUS_LISTED = 200


class LoadType(StrEnum):
    FULL_LOAD = "full_load"


class RowError(ValueError):
    """Coupaの行をRTSの行に直せない。ページの検査の失敗と同じく、その範囲を`failed`で終える。"""


@dataclass(slots=True, frozen=True, kw_only=True)
class RtsRow:
    source_instance_id: str
    resource: str
    id: int
    src_updated_at: datetime
    src_status: str | None
    src_parent_id: int | None
    load_datetime: datetime
    load_cycle_id: str
    page_no: int

    def to_json(self) -> dict[str, Any]:
        return {
            "source_instance_id": self.source_instance_id,
            "resource": self.resource,
            "id": self.id,
            "src_updated_at": utc_iso(self.src_updated_at),
            "src_status": self.src_status,
            "src_parent_id": self.src_parent_id,
            "http_status": HTTP_STATUS_LISTED,
            "load_datetime": utc_iso(self.load_datetime),
            "load_cycle_id": self.load_cycle_id,
            "load_type": LoadType.FULL_LOAD.value,
            "page_no": self.page_no,
        }


def to_rts_row(
    record: dict[str, Any],
    *,
    resource: ResourceConfig,
    source_instance_id: str,
    load_cycle_id: str,
    load_datetime: datetime,
    page_no: int,
) -> RtsRow:
    record_id = record["id"]
    raw_updated = record.get(resource.updated_at_key)
    if not isinstance(raw_updated, str):
        raise RowError(f"id {record_id}: {resource.updated_at_key}がありません: {raw_updated!r}")
    try:
        # Coupaの+09:00付きの値は、読んだらすぐUTCに直す
        updated_at = parse_utc(raw_updated)
    except ValueError as e:
        raise RowError(f"id {record_id}: {resource.updated_at_key}を読めません: {e}") from None

    status: str | None = None
    if resource.status_field:
        raw_status = record.get(resource.status_field)
        if raw_status is not None and not isinstance(raw_status, str):
            raise RowError(f"id {record_id}: {resource.status_field}が文字列ではありません")
        status = raw_status

    parent_id: int | None = None
    if resource.parent_id_key:
        raw_parent = record.get(resource.parent_id_key)
        if raw_parent is not None and (
            not isinstance(raw_parent, int) or isinstance(raw_parent, bool)
        ):
            raise RowError(f"id {record_id}: {resource.parent_id_key}が整数ではありません")
        parent_id = raw_parent

    return RtsRow(
        source_instance_id=source_instance_id,
        resource=resource.resource,
        id=record_id,
        src_updated_at=updated_at,
        src_status=status,
        src_parent_id=parent_id,
        load_datetime=load_datetime,
        load_cycle_id=load_cycle_id,
        page_no=page_no,
    )


@dataclass(slots=True, frozen=True, kw_only=True)
class LoadCycleRow:
    load_cycle_id: str
    source_instance_id: str
    resource: str
    id_from: int
    id_to: int
    request_template: str
    started_at: datetime
    finished_at: datetime
    status: LoadStatus
    completed: bool
    pages: int
    records: int
    api_calls: int
    http_errors: int
    last_id: int | None
    error_message: str | None
    code_version: str

    def to_json(self) -> dict[str, Any]:
        return {
            "load_cycle_id": self.load_cycle_id,
            "source_instance_id": self.source_instance_id,
            "resource": self.resource,
            "load_type": LoadType.FULL_LOAD.value,
            "window_start": None,
            "window_end": None,
            "id_from": self.id_from,
            "id_to": self.id_to,
            "request_template": self.request_template,
            "started_at": utc_iso(self.started_at),
            "finished_at": utc_iso(self.finished_at),
            "status": self.status.value,
            "completed": self.completed,
            "pages": self.pages,
            "records": self.records,
            "api_calls": self.api_calls,
            "http_errors": self.http_errors,
            "last_id": self.last_id,
            "error_message": self.error_message,
            "code_version": self.code_version,
        }


def rts_ndjson_path(load_cycle_id: str, data_dir: Path = DATA_DIR) -> Path:
    return data_dir / f"{load_cycle_id}.ndjson"


def cycle_ndjson_path(load_cycle_id: str, data_dir: Path = DATA_DIR) -> Path:
    return data_dir / f"{load_cycle_id}.cycle.ndjson"


def write_ndjson(path: Path, rows: Iterable[dict[str, Any]], *, clock: Clock | None = None) -> None:
    """一時ファイルに書いてから置き換える。書きかけのNDJSONを書き込まないように。"""
    lines = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)
    atomic_write_lines(path, lines, clock=clock)
