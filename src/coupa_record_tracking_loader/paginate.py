"""idの範囲1つを、keyset paginationでページごとに取得する。

    GET {api_path}?id[gt]={前ページの最大id}&id[lt_or_eq]={id_to}
        &order_by=id&dir=asc&limit=50&fields=[...]

最初のページの`id[gt]`は`id_from - 1`にする。件数が50未満のページで終わる。
最後のページがちょうど50件なら、次の空のページを取得して終わる。

ページごとに次を確かめ、当てはまらなければ`PageValidationError`を投げる（構想5.3）。

- 応答がidを持つオブジェクトの配列である
- 件数が50以下である
- idが昇順に並んでいる
- どのidも前ページの最大idより大きく、`id_to`以下である

`fields`で指定していないキーが返ったときは、`fields`が効いていない疑いとして警告をログに書く。
取得は続ける。

止めるときは、呼び出し側がイテレーターを読むのをやめる。ページの区切りで止まる。
"""

import itertools
import json
import logging
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from coupa_record_tracking_loader.http import CoupaClient

log = logging.getLogger(__name__)

PAGE_LIMIT = 50

type FieldSpec = str | dict[str, Any]


class PageValidationError(Exception):
    def __init__(self, reason: str, *, page_no: int, after_id: int) -> None:
        super().__init__(f"{page_no}ページ目（id[gt]={after_id}）: {reason}")
        self.reason = reason
        self.page_no = page_no
        self.after_id = after_id


@dataclass(slots=True, frozen=True, kw_only=True)
class Page:
    page_no: int
    """範囲の中で何ページ目か（1始まり）。"""
    after_id: int
    """このページの`id[gt]`。"""
    records: list[dict[str, Any]]
    fetched_at: datetime
    """このページを取得し終えた時刻（UTC）。"""
    elapsed: float
    attempts: int
    unexpected_keys: frozenset[str]
    """`fields`で指定していないのに返ったキー。"""

    @property
    def last_id(self) -> int | None:
        return self.records[-1]["id"] if self.records else None

    @property
    def is_last(self) -> bool:
        return len(self.records) < PAGE_LIMIT


def encode_fields(fields: Sequence[FieldSpec]) -> str:
    return json.dumps(list(fields), ensure_ascii=False, separators=(",", ":"))


def page_params(*, after_id: int, id_to: int, fields: Sequence[FieldSpec] | None) -> dict[str, str]:
    params = {
        "id[gt]": str(after_id),
        "id[lt_or_eq]": str(id_to),
        "order_by": "id",
        "dir": "asc",
        "limit": str(PAGE_LIMIT),
    }
    if fields is not None:
        params["fields"] = encode_fields(fields)
    return params


def request_template(api_path: str, *, id_to: int, fields: Sequence[FieldSpec] | None) -> str:
    """ロードの記録の`request_template`に書く、送ったクエリの雛形。"""
    query = "&".join(
        f"{k}={v}"
        for k, v in page_params(after_id=0, id_to=id_to, fields=fields).items()
        if k != "id[gt]"
    )
    return f"GET {api_path}?id[gt]={{last_id}}&{query}"


def fetch_range(
    client: CoupaClient,
    *,
    api_path: str,
    id_from: int,
    id_to: int,
    fields: Sequence[FieldSpec] | None,
) -> Generator[Page]:
    """`id_from`から`id_to`まで（両端を含む）のページを順に返す。"""
    if id_from > id_to:
        raise ValueError(f"id_from（{id_from}）がid_to（{id_to}）より大きい")
    requested = _requested_keys(fields)
    warned_fields = False
    after_id = id_from - 1
    page_no = 0
    while True:
        page_no += 1
        result = client.get_json(
            api_path, page_params(after_id=after_id, id_to=id_to, fields=fields)
        )
        records = _validate(result.body, page_no=page_no, after_id=after_id, id_to=id_to)
        unexpected = _unexpected_keys(records, requested)
        if unexpected and not warned_fields:
            warned_fields = True
            log.warning(
                "%s: fieldsで指定していないキーが返りました（fieldsが効いていない疑い）: %s",
                api_path,
                ", ".join(sorted(unexpected)),
                extra={"event": "fields_ignored", "path": api_path, "keys": sorted(unexpected)},
            )
        page = Page(
            page_no=page_no,
            after_id=after_id,
            records=records,
            fetched_at=client.sender.clock.now(),
            elapsed=result.elapsed,
            attempts=result.attempts,
            unexpected_keys=unexpected,
        )
        yield page
        if page.is_last:
            return
        after_id = records[-1]["id"]


def _validate(body: Any, *, page_no: int, after_id: int, id_to: int) -> list[dict[str, Any]]:
    def fail(reason: str) -> PageValidationError:
        return PageValidationError(reason, page_no=page_no, after_id=after_id)

    if not isinstance(body, list):
        raise fail(f"応答が配列ではありません（{type(body).__name__}）")
    records: list[dict[str, Any]] = []
    for i, item in enumerate(body):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(item, dict):
            raise fail(f"{i}件目がオブジェクトではありません")
        record: dict[str, Any] = item  # pyright: ignore[reportUnknownVariableType]
        record_id = record.get("id")
        if not isinstance(record_id, int) or isinstance(record_id, bool):
            raise fail(f"{i}件目のidが整数ではありません: {record_id!r}")
        records.append(record)

    if len(records) > PAGE_LIMIT:
        raise fail(f"件数が上限（{PAGE_LIMIT}）を超えています: {len(records)}件")
    ids = [r["id"] for r in records]
    for prev, cur in itertools.pairwise(ids):
        if cur <= prev:
            raise fail(f"idが昇順に並んでいません: {prev}の次が{cur}")
    if ids and ids[0] <= after_id:
        raise fail(f"前ページの最大id（{after_id}）以下のidがあります: {ids[0]}")
    if ids and ids[-1] > id_to:
        raise fail(f"範囲の上限（{id_to}）を超えるidがあります: {ids[-1]}")
    return records


def _requested_keys(fields: Sequence[FieldSpec] | None) -> frozenset[str] | None:
    if fields is None:
        return None
    keys: set[str] = set()
    for item in fields:
        if isinstance(item, str):
            keys.add(item)
        else:
            keys.update(item.keys())
    return frozenset(keys)


def _unexpected_keys(
    records: list[dict[str, Any]], requested: frozenset[str] | None
) -> frozenset[str]:
    if requested is None:
        return frozenset()
    return frozenset(key for record in records for key in record if key not in requested)
