"""偽のCoupa。`httpx.MockTransport`に渡すhandlerとして作る。

| エンドポイント | 振る舞い |
| --- | --- |
| `POST /oauth2/token` | client credentialsでトークンを発行する。`expires_in`は86399 |
| `GET /api/...` | `id[gt]`、`id[gt_or_eq]`、`id[lt]`、`id[lt_or_eq]`、`id[in]`（カンマ区切り）、
|                | `order_by=id`、`dir`、`limit`（50が上限）、`fields`を解釈して、JSONの配列を返す |

子のシナリオに`parent.embedded_as`があれば、親の一覧の各行にその名前で子の行を埋め込む。

本物のCoupaと同じく、`Accept: application/json`が無ければXMLを返す。
トークンが無い、期限切れ、または失効させたものなら401を返す。
障害はシナリオの`faults`で起こす（`fake/scenario.py`）。
"""

import bisect
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx

from coupa_record_tracking_loader.clock import Clock, SystemClock
from coupa_record_tracking_loader.fake.data import Record, ResourceData, generate
from coupa_record_tracking_loader.fake.scenario import FaultKind, FaultSpec, Scenario

FAKE_BASE_URL = "https://fake-coupa.test"
TOKEN_PATH = "/oauth2/token"
TOKEN_EXPIRES_IN = 86399
PAGE_LIMIT = 50


@dataclass(slots=True)
class _Fault:
    spec: FaultSpec
    remaining: int | None = field(init=False)

    def __post_init__(self) -> None:
        self.remaining = self.spec.times

    def matches(self, resource: str, page: int) -> bool:
        if self.remaining == 0:
            return False
        if self.spec.resource is not None and self.spec.resource != resource:
            return False
        return page >= self.spec.page

    def consume(self) -> None:
        if self.remaining is not None:
            self.remaining -= 1


@dataclass(slots=True, frozen=True, kw_only=True)
class _Query:
    gt: int | None
    lt_or_eq: int | None
    id_in: frozenset[int] | None
    descending: bool
    limit: int
    fields: list[Any] | None


class _BadRequest(Exception):
    pass


class FakeCoupa:
    def __init__(self, scenario: Scenario, *, clock: Clock | None = None) -> None:
        self.scenario = scenario
        self.data = generate(scenario)
        self._by_path = {d.spec.api_path: d for d in self.data.values()}
        self._embedded = _embedded_children(self.data)
        self._clock = clock or SystemClock()
        self._faults = [_Fault(spec) for spec in scenario.faults]
        self._tokens: dict[str, float] = {}
        self._served_pages: Counter[str] = Counter()
        self.tokens_issued = 0
        self.requests: list[httpx.Request] = []
        """受けたすべての要求。テストで送った内容を確かめるのに使う。"""

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def served_pages(self, resource: str) -> int:
        """そのリソースの一覧のGETで、200を返した回数。"""
        return self._served_pages[resource]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path == TOKEN_PATH:
            return self._issue_token(request)
        data = self._by_path.get(path)
        if request.method != "GET" or data is None:
            return _error(404, "not_found", f"{request.method} {path}")
        return self._list(request, data)

    # --- トークン ---

    def _issue_token(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8"))
        if form.get("grant_type") != ["client_credentials"]:
            return _error(400, "unsupported_grant_type", "grant_typeはclient_credentials")
        if not form.get("client_id") or not form.get("client_secret"):
            return _error(401, "invalid_client", "client_idとclient_secretが要ります")
        self.tokens_issued += 1
        token = f"fake-token-{self.tokens_issued}"
        self._tokens[token] = self._clock.monotonic() + TOKEN_EXPIRES_IN
        body = {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": TOKEN_EXPIRES_IN,
            "scope": form.get("scope", [""])[0],
        }
        return httpx.Response(200, json=body)

    def _authorized(self, request: httpx.Request) -> bool:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            return False
        expires_at = self._tokens.get(token)
        return expires_at is not None and self._clock.monotonic() < expires_at

    # --- 一覧 ---

    def _list(self, request: httpx.Request, data: ResourceData) -> httpx.Response:
        if not self._authorized(request):
            return _error(401, "invalid_token", "トークンが無いか、期限が切れています")

        resource = data.spec.name
        alteration: FaultKind | None = None
        if (fault := self._next_fault(resource)) is not None:
            fault.consume()
            if fault.spec.kind.alters_page:
                alteration = fault.spec.kind
            else:
                return self._fail(fault.spec, request)

        if "application/json" not in request.headers.get("Accept", ""):
            # 本物は、形式を指定しなければXMLで返す
            xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<{resource} type="array"/>\n'
            return httpx.Response(200, text=xml, headers={"Content-Type": "application/xml"})

        try:
            query = _parse_query(request.url.params)
        except _BadRequest as e:
            return _error(400, "bad_request", str(e))

        page = _select(data, query, ignore_order_by=alteration is FaultKind.IGNORE_ORDER_BY)
        for key, children in self._embedded.get(resource, []):
            for record in page:
                record[key] = [dict(c) for c in children.get(record["id"], [])]
        match alteration:
            case FaultKind.UNSORTED:
                page.reverse()
            case FaultKind.OUT_OF_RANGE:
                page = _with_out_of_range(page, data, query)
            case _:
                pass
        if query.fields is not None and alteration is not FaultKind.IGNORE_FIELDS:
            page = [_project(record, query.fields) for record in page]

        self._served_pages[resource] += 1
        return httpx.Response(200, json=page)

    def _next_fault(self, resource: str) -> _Fault | None:
        page = self._served_pages[resource] + 1
        return next((f for f in self._faults if f.matches(resource, page)), None)

    def _fail(self, spec: FaultSpec, request: httpx.Request) -> httpx.Response:
        """エラーを返す障害。例外を投げるか、エラーの応答を返す。"""
        match spec.kind:
            case FaultKind.CONNECT_ERROR:
                raise httpx.ConnectError("偽のCoupa: 接続できません", request=request)
            case FaultKind.READ_TIMEOUT:
                raise httpx.ReadTimeout("偽のCoupa: 読み取りの時間切れ", request=request)
            case FaultKind.UNAUTHORIZED:
                self._tokens.clear()
                return _error(401, "invalid_token", "トークンを失効させました")
            case FaultKind.TOO_MANY_REQUESTS:
                headers: dict[str, str] = {}
                if spec.retry_after is not None:
                    headers["Retry-After"] = spec.retry_after
                return _error(429, "too_many_requests", "上限を超えました", headers)
            case kind:
                assert kind.status_code is not None, kind
                return _error(kind.status_code, "server_error", "偽のCoupaの障害")


def _parse_query(params: httpx.QueryParams) -> _Query:
    def int_param(name: str) -> int | None:
        raw = params.get(name)
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            raise _BadRequest(f"{name}が整数ではありません: {raw}") from None

    # 下限と上限は、どちらも「より大きい」「以下」の形にそろえる
    gt = int_param("id[gt]")
    if (gt_or_eq := int_param("id[gt_or_eq]")) is not None:
        gt = gt_or_eq - 1 if gt is None else max(gt, gt_or_eq - 1)
    lt_or_eq = int_param("id[lt_or_eq]")
    id_in: frozenset[int] | None = None
    if (raw_in := params.get("id[in]")) is not None:
        try:
            id_in = frozenset(int(v) for v in raw_in.split(",") if v.strip())
        except ValueError:
            raise _BadRequest(f"id[in]が整数のカンマ区切りではありません: {raw_in}") from None
    if (lt := int_param("id[lt]")) is not None:
        lt_or_eq = lt - 1 if lt_or_eq is None else min(lt_or_eq, lt - 1)

    order_by = params.get("order_by", "id")
    if order_by != "id":
        raise _BadRequest(f"偽のCoupaはorder_by=idだけを扱います: {order_by}")
    direction = params.get("dir", "asc")
    if direction not in {"asc", "desc"}:
        raise _BadRequest(f"dirはascかdescです: {direction}")

    limit = int_param("limit")
    limit = PAGE_LIMIT if limit is None else min(max(limit, 1), PAGE_LIMIT)

    fields: list[Any] | None = None
    if (raw_fields := params.get("fields")) is not None:
        try:
            parsed = json.loads(raw_fields)
        except json.JSONDecodeError:
            raise _BadRequest(f"fieldsがJSONではありません: {raw_fields}") from None
        if not isinstance(parsed, list):
            raise _BadRequest("fieldsはJSONの配列で指定します")
        fields = parsed  # pyright: ignore[reportUnknownVariableType]

    return _Query(
        gt=gt,
        lt_or_eq=lt_or_eq,
        id_in=id_in,
        descending=direction == "desc",
        limit=limit,
        fields=fields,
    )


def _select(data: ResourceData, query: _Query, *, ignore_order_by: bool) -> list[Record]:
    lo = 0 if query.gt is None else bisect.bisect_right(data.ids, query.gt)
    hi = len(data.ids) if query.lt_or_eq is None else bisect.bisect_right(data.ids, query.lt_or_eq)
    if query.id_in is not None:
        id_in = query.id_in
        selected = [i for i in range(lo, hi) if data.ids[i] in id_in]
        if query.descending:
            selected.reverse()
        return [dict(data.records[i]) for i in selected[: query.limit]]
    if ignore_order_by:
        # order_byを無視したときは、更新の新しい順に返すことにする
        indices = sorted(range(lo, hi), key=lambda i: data.records[i]["updated-at"], reverse=True)
        indices = indices[: query.limit]
    elif query.descending:
        indices = range(hi - 1, lo - 1, -1)[: query.limit]
    else:
        indices = range(lo, hi)[: query.limit]
    return [dict(data.records[i]) for i in indices]


def _embedded_children(
    data: dict[str, ResourceData],
) -> dict[str, list[tuple[str, dict[int, list[Record]]]]]:
    """親のリソースごとに、（埋め込む名前、親のid → 子の行）の一覧を作る。"""
    embedded: dict[str, list[tuple[str, dict[int, list[Record]]]]] = {}
    for child in data.values():
        parent = child.spec.parent
        if parent is None or parent.embedded_as is None:
            continue
        by_parent: dict[int, list[Record]] = {}
        for record in child.records:
            by_parent.setdefault(record[parent.field], []).append(record)
        embedded.setdefault(parent.resource, []).append((parent.embedded_as, by_parent))
    return embedded


def _with_out_of_range(page: list[Record], data: ResourceData, query: _Query) -> list[Record]:
    upper = query.lt_or_eq if query.lt_or_eq is not None else (data.ids[-1] if data.ids else 0)
    template = page[-1] if page else (data.records[0] if data.records else {"id": 0})
    bad = {**template, "id": upper + 1}
    if len(page) >= query.limit:
        return [*page[: query.limit - 1], bad]
    return [*page, bad]


def _project(record: Record, fields: list[Any]) -> Record:
    """`fields`で指定した項目だけを残す。`{"order-lines": [...]}`のような入れ子も扱う。"""
    projected: Record = {}
    for item in fields:
        if isinstance(item, str):
            if item in record:
                projected[item] = record[item]
        elif isinstance(item, dict):
            for key, sub_fields in item.items():  # pyright: ignore[reportUnknownVariableType]
                value = record.get(key)  # pyright: ignore[reportUnknownArgumentType]
                if not isinstance(sub_fields, list):
                    continue
                if isinstance(value, dict):
                    projected[key] = _project(value, sub_fields)  # pyright: ignore[reportUnknownArgumentType]
                elif isinstance(value, list):
                    projected[key] = [  # pyright: ignore[reportUnknownArgumentType]
                        _project(v, sub_fields) if isinstance(v, dict) else v  # pyright: ignore[reportUnknownArgumentType]
                        for v in value  # pyright: ignore[reportUnknownVariableType]
                    ]
    return projected


def _error(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(
        status, json={"errors": [{"code": code, "message": message}]}, headers=headers
    )
