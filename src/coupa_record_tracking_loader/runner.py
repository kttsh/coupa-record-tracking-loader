"""取得の本体（`run`）と、書き込みの残りの処理（`upload`）。

範囲ごとに次の順で進める。計画ファイルは状態が変わるたびに書き直す。

1. `load_cycle_id`（UUIDv7）を振り、`fetching`にする
2. ページを順に取得し、行をメモリに集める。Ctrl+Cのフラグはページの区切りで見る
3. RTSの行とロードの記録の行をNDJSONに書き、`fetched`にする
4. RTSに書き込み、`rts_loaded`にする。行が1件も無ければRTSには書かない
5. ロードの記録を書き込み、`done`にする

順序はRTSが先、ロードの記録が後である。ロードの記録がある範囲は、RTSの行がすべて入っている。

失敗の扱い（構想5.5節）:

| 状況 | 扱い |
| --- | --- |
| HTTPエラーが再試行の上限を超えた | それまでの行を書き、`failed`と理由を書く |
| ページの検査に通らなかった | 同上 |
| Ctrl+C | ページの区切りで止め、それまでの行を書き、`stopped`を書いて`run`を終える |
| 書き込みに失敗した | NDJSONを残して次の範囲に進む。あとで`upload`で書き込める |
| 続けて決まった数の範囲が失敗した | `run`を止める。ネットワークの断で残りをすべて失敗させないため |
| プロセスが異常終了した | `fetching`のまま残り、次の`run`で同じ`load_cycle_id`で取得し直す |
"""

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import httpx

from coupa_record_tracking_loader.auth import TokenError
from coupa_record_tracking_loader.clock import Clock
from coupa_record_tracking_loader.http import CoupaClient, RequestFailed
from coupa_record_tracking_loader.paginate import PageValidationError, fetch_range, request_template
from coupa_record_tracking_loader.plan_file import (
    Attempt,
    AttemptState,
    LoadStatus,
    PlanFile,
    PlanRange,
    cycle_job_id,
    rts_job_id,
)
from coupa_record_tracking_loader.rows import (
    DATA_DIR,
    LoadCycleRow,
    RowError,
    RtsRow,
    cycle_ndjson_path,
    rts_ndjson_path,
    to_rts_row,
    write_ndjson,
)
from coupa_record_tracking_loader.settings import DEFAULT_MAX_CONSECUTIVE_FAILURES
from coupa_record_tracking_loader.sink import Sink, SinkError, Table, load_once
from coupa_record_tracking_loader.stop import NeverStop, StopSignal

log = logging.getLogger(__name__)

FETCH_FAILURES = (RequestFailed, PageValidationError, RowError, TokenError, httpx.HTTPError)
"""範囲を`failed`で終える例外。これ以外の例外では`fetching`のまま抜ける（異常終了と同じ）。"""


class RangeOutcome(StrEnum):
    SKIPPED = "skipped"
    """前の`run`で終わっていた。"""
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"
    WRITE_FAILED = "write_failed"


@dataclass(slots=True)
class RunSummary:
    outcomes: dict[RangeOutcome, int] = field(default_factory=dict[RangeOutcome, int])
    aborted: bool = False
    """続けて失敗したので止めた。"""
    stopped: bool = False

    def add(self, outcome: RangeOutcome) -> None:
        self.outcomes[outcome] = self.outcomes.get(outcome, 0) + 1

    def count(self, outcome: RangeOutcome) -> int:
        return self.outcomes.get(outcome, 0)

    @property
    def ok(self) -> bool:
        return (
            not self.aborted
            and self.count(RangeOutcome.FAILED) == 0
            and self.count(RangeOutcome.WRITE_FAILED) == 0
        )


@dataclass(slots=True)
class _Collected:
    rows: list[RtsRow] = field(default_factory=list[RtsRow])
    pages: int = 0
    last_id: int | None = None
    status: LoadStatus = LoadStatus.FAILED
    error: str | None = None


@dataclass(slots=True)
class UploadSummary:
    written: int = 0
    failed: int = 0


class Loader:
    def __init__(
        self,
        plan_file: PlanFile,
        *,
        sink: Sink,
        clock: Clock,
        source_instance_id: str,
        code_version: str,
        client: CoupaClient | None = None,
        stop: StopSignal | None = None,
        data_dir: Path = DATA_DIR,
        max_consecutive_failures: int = DEFAULT_MAX_CONSECUTIVE_FAILURES,
    ) -> None:
        self.plan_file = plan_file
        self.plan = plan_file.plan
        self.client = client
        self.sink = sink
        self.clock = clock
        self.source_instance_id = source_instance_id
        self.code_version = code_version
        self.stop = stop or NeverStop()
        self.data_dir = data_dir
        self.max_consecutive_failures = max_consecutive_failures

    # --- run ---

    def run(self) -> RunSummary:
        summary = RunSummary()
        consecutive = 0
        total = len(self.plan.ranges)
        for index, rng in enumerate(self.plan.ranges, start=1):
            if self.stop.requested():
                summary.stopped = True
                break
            outcome = self._process_range(rng, f"[{index}/{total}]")
            summary.add(outcome)
            match outcome:
                case RangeOutcome.SUCCEEDED:
                    consecutive = 0
                case RangeOutcome.FAILED | RangeOutcome.WRITE_FAILED:
                    consecutive += 1
                case RangeOutcome.STOPPED:
                    summary.stopped = True
                    break
                case RangeOutcome.SKIPPED:
                    pass
            if consecutive >= self.max_consecutive_failures:
                summary.aborted = True
                log.error(
                    "続けて%d個の範囲が失敗したので止めます。ログで理由を確かめてから、"
                    "もう一度runを実行してください",
                    consecutive,
                    extra={"event": "run_aborted", "consecutive": consecutive, "progress": True},
                )
                break
        return summary

    def _process_range(self, rng: PlanRange, label: str) -> RangeOutcome:
        att = rng.current
        wrote_leftover = False
        # 前の`run`で書き込みが終わっていなかった試行を先に片づける
        if att.state in {AttemptState.FETCHED, AttemptState.RTS_LOADED}:
            if not self._write(rng, att, label):
                return RangeOutcome.WRITE_FAILED
            wrote_leftover = True
        if att.state is AttemptState.DONE:
            if rng.finished:
                return RangeOutcome.SUCCEEDED if wrote_leftover else RangeOutcome.SKIPPED
            att = rng.add_attempt()
        self._fetch(rng, att, label)
        if not self._write(rng, att, label):
            return RangeOutcome.WRITE_FAILED
        match att.status:
            case LoadStatus.SUCCEEDED:
                return RangeOutcome.SUCCEEDED
            case LoadStatus.STOPPED:
                return RangeOutcome.STOPPED
            case _:
                return RangeOutcome.FAILED

    def _fetch(self, rng: PlanRange, att: Attempt, label: str) -> None:
        """試行を取得し、NDJSONを書いて`fetched`にする。"""
        if self.client is None:
            raise RuntimeError("取得元が無いLoaderでは取得できません")
        resource = self.plan.resources[rng.resource]
        assert resource.api_path is not None
        load_cycle_id = self._begin_fetch(rng, att, label)
        started_at = att.started_at
        assert started_at is not None

        stats = self.client.stats
        calls_before, errors_before = stats.api_calls, stats.http_errors
        started = self.clock.monotonic()
        got = self._collect(self.client, rng, att, load_cycle_id)

        finished_at = self.clock.now()
        att.status = got.status
        att.completed = got.status is LoadStatus.SUCCEEDED
        att.last_id = got.last_id
        att.pages = got.pages
        att.records = len(got.rows)
        att.fetch_seconds = self.clock.monotonic() - started
        att.finished_at = finished_at
        att.error_message = got.error
        cycle = LoadCycleRow(
            load_cycle_id=load_cycle_id,
            source_instance_id=self.source_instance_id,
            resource=rng.resource,
            id_from=att.id_from,
            id_to=rng.id_to,
            request_template=request_template(
                resource.api_path, id_to=rng.id_to, fields=resource.fields
            ),
            started_at=started_at,
            finished_at=finished_at,
            status=got.status,
            completed=att.completed,
            pages=got.pages,
            records=len(got.rows),
            api_calls=stats.api_calls - calls_before,
            http_errors=stats.http_errors - errors_before,
            last_id=got.last_id,
            error_message=got.error,
            code_version=self.code_version,
        )
        if got.rows:
            write_ndjson(
                rts_ndjson_path(load_cycle_id, self.data_dir),
                (row.to_json() for row in got.rows),
                clock=self.clock,
            )
        write_ndjson(
            cycle_ndjson_path(load_cycle_id, self.data_dir), [cycle.to_json()], clock=self.clock
        )
        att.state = AttemptState.FETCHED
        self.plan_file.save()

        log.log(
            logging.INFO if got.status is LoadStatus.SUCCEEDED else logging.WARNING,
            "%s %s %d〜%d: %s（%d件、%dページ、%.1f秒、last_id=%s）%s",
            label,
            rng.resource,
            att.id_from,
            rng.id_to,
            got.status,
            len(got.rows),
            got.pages,
            att.fetch_seconds,
            got.last_id,
            f": {got.error}" if got.error else "",
            extra={
                "event": "range_fetched",
                "resource": rng.resource,
                "load_cycle_id": load_cycle_id,
                "status": got.status.value,
                "records": len(got.rows),
                "pages": got.pages,
                "last_id": got.last_id,
                "progress": True,
            },
        )

    def _begin_fetch(self, rng: PlanRange, att: Attempt, label: str) -> str:
        """`load_cycle_id`を決め、`fetching`にして計画ファイルに書く。"""
        if att.state is AttemptState.PENDING:
            att.load_cycle_id = str(uuid.uuid7())
            att.rts_job_id = rts_job_id(att.load_cycle_id)
            att.cycle_job_id = cycle_job_id(att.load_cycle_id)
        elif att.state is AttemptState.FETCHING:
            log.warning(
                "%s %s %d〜%d: 前の取得が途中で止まっていました。同じload_cycle_idで取得し直します",
                label,
                rng.resource,
                att.id_from,
                rng.id_to,
                extra={"event": "refetch", "load_cycle_id": att.load_cycle_id, "progress": True},
            )
        else:
            raise AssertionError(f"取得できない状態です: {att.state}")
        load_cycle_id = att.load_cycle_id
        assert load_cycle_id is not None
        att.state = AttemptState.FETCHING
        att.started_at = self.clock.now()
        att.status = None
        self.plan_file.save()
        log.info(
            "%s %s %d〜%d: 取得を始めます",
            label,
            rng.resource,
            att.id_from,
            rng.id_to,
            extra={
                "event": "range_start",
                "resource": rng.resource,
                "id_from": att.id_from,
                "id_to": rng.id_to,
                "load_cycle_id": load_cycle_id,
                "progress": True,
            },
        )
        return load_cycle_id

    def _collect(
        self, client: CoupaClient, rng: PlanRange, att: Attempt, load_cycle_id: str
    ) -> _Collected:
        """ページを順に取得し、行をメモリに集める。Ctrl+Cのフラグはページの区切りで見る。"""
        resource = self.plan.resources[rng.resource]
        assert resource.api_path is not None
        got = _Collected()
        try:
            for page in fetch_range(
                client,
                api_path=resource.api_path,
                id_from=att.id_from,
                id_to=rng.id_to,
                fields=resource.fields,
            ):
                # 1ページを全部直せたときだけ行に足す。途中の行で失敗したら、そのページは入れない
                page_rows = [
                    to_rts_row(
                        record,
                        resource=resource,
                        source_instance_id=self.source_instance_id,
                        load_cycle_id=load_cycle_id,
                        load_datetime=page.fetched_at,
                        page_no=page.page_no,
                    )
                    for record in page.records
                ]
                got.rows.extend(page_rows)
                got.pages += 1
                if page.last_id is not None:
                    got.last_id = page.last_id
                log.info(
                    "%s: %dページ目 %d件",
                    rng.resource,
                    page.page_no,
                    len(page.records),
                    extra={
                        "event": "page",
                        "resource": rng.resource,
                        "load_cycle_id": load_cycle_id,
                        "page_no": page.page_no,
                        "last_id": got.last_id,
                        "records": len(page.records),
                        "elapsed": round(page.elapsed, 3),
                        "attempts": page.attempts,
                    },
                )
                if page.is_last:
                    got.status = LoadStatus.SUCCEEDED
                    break
                if self.stop.requested():
                    got.status = LoadStatus.STOPPED
                    break
        except FETCH_FAILURES as e:
            got.status = LoadStatus.FAILED
            got.error = f"{type(e).__name__}: {e}"
        return got

    def _write(self, rng: PlanRange, att: Attempt, label: str) -> bool:
        """`fetched`か`rts_loaded`の試行を、ロードの記録まで書き込む。失敗したらFalse。"""
        load_cycle_id = att.load_cycle_id
        assert load_cycle_id is not None
        try:
            if att.state is AttemptState.FETCHED:
                if att.records > 0:
                    outcome = load_once(
                        self.sink,
                        table=Table.SATELLITE,
                        ndjson_path=rts_ndjson_path(load_cycle_id, self.data_dir),
                        base_job_id=rts_job_id(load_cycle_id),
                    )
                    if outcome.rows is not None and outcome.rows != att.records:
                        raise SinkError(
                            f"RTSに書いた行数（{outcome.rows}）が取得した件数（{att.records}）と"
                            f"合いません（job {outcome.job_id}）"
                        )
                    att.rts_job_id = outcome.job_id
                else:
                    # 行が1件も無い範囲は、RTSには書かず、ロードの記録だけを書く
                    att.rts_job_id = None
                att.state = AttemptState.RTS_LOADED
                self.plan_file.save()
            if att.state is AttemptState.RTS_LOADED:
                outcome = load_once(
                    self.sink,
                    table=Table.LOAD_CYCLES,
                    ndjson_path=cycle_ndjson_path(load_cycle_id, self.data_dir),
                    base_job_id=cycle_job_id(load_cycle_id),
                )
                att.cycle_job_id = outcome.job_id
                att.state = AttemptState.DONE
                self.plan_file.save()
        except SinkError as e:
            log.error(
                "%s %s %d〜%d: 書き込みに失敗しました。NDJSONを残して次に進みます"
                "（あとでuploadで書き込めます）: %s",
                label,
                rng.resource,
                att.id_from,
                rng.id_to,
                e,
                extra={
                    "event": "write_failed",
                    "resource": rng.resource,
                    "load_cycle_id": load_cycle_id,
                    "state": att.state.value,
                    "progress": True,
                },
            )
            return False
        return True

    # --- upload ---

    def upload(self) -> UploadSummary:
        summary = UploadSummary()
        pending = list(self._unwritten())
        for index, rng in enumerate(pending, start=1):
            if self._write(rng, rng.current, f"[{index}/{len(pending)}]"):
                summary.written += 1
                log.info(
                    "[%d/%d] %s %d〜%d: 書き込みました",
                    index,
                    len(pending),
                    rng.resource,
                    rng.current.id_from,
                    rng.id_to,
                    extra={"event": "uploaded", "resource": rng.resource, "progress": True},
                )
            else:
                summary.failed += 1
        return summary

    def _unwritten(self) -> Iterable[PlanRange]:
        for rng in self.plan.ranges:
            if rng.current.state in {AttemptState.FETCHED, AttemptState.RTS_LOADED}:
                yield rng
