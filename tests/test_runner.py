"""取得の本体（フェーズ4）と、障害の試験（フェーズ6、計画4.7節）。

障害の試験は、どれも最後に`show check`と同じ検査がOKになることを確かめる（`assert_consistent`）。
プロセスの再起動は、計画ファイルを読み直し、偽のCoupaを作り直すことで再現する。
"""

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.plan_file import AttemptState, LoadStatus, PlanFile
from coupa_record_tracking_loader.rows import cycle_ndjson_path, rts_ndjson_path
from coupa_record_tracking_loader.runner import Loader, RangeOutcome
from coupa_record_tracking_loader.sink import JobState, LoadResult, Sink, SinkError, Table
from tests.conftest import Crash, Harness

# --- 障害を起こす道具 ---


class StopAfter:
    """Ctrl+Cの代わり。`n`回目に見られたときからフラグを立てる。

    `run`は、各範囲の前に1回、最後でないページを取得するたびに1回フラグを見る。
    1つ目の範囲の1ページ目の後で止めるなら`StopAfter(2)`。
    """

    def __init__(self, n: int) -> None:
        self.n = n
        self.calls = 0

    def requested(self) -> bool:
        self.calls += 1
        return self.calls >= self.n


def crash_on_page(fake: FakeCoupa, resource: str, page: int) -> httpx.MockTransport:
    """`resource`の一覧の`page`回目のGETで、プロセスが落ちたのと同じく例外を投げる。"""
    path = fake.data[resource].spec.api_path
    seen = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        if request.method == "GET" and request.url.path == path:
            seen += 1
            if seen == page:
                raise Crash(f"{resource}の{page}ページ目で落ちた")
        return fake.handle(request)

    return httpx.MockTransport(handle)


class FlakySink:
    """本物のSinkに、失敗と異常終了を差し込む。"""

    def __init__(
        self,
        inner: Sink,
        *,
        fail_loads: int = 0,
        crash_before: Table | None = None,
        crash_after: Table | None = None,
    ) -> None:
        self.inner = inner
        self.fail_loads = fail_loads
        self.crash_before = crash_before
        self.crash_after = crash_after
        self.loads: list[tuple[Table, str]] = []

    def load(self, *, table: Table, ndjson_path: Path, job_id: str) -> LoadResult:
        self.loads.append((table, job_id))
        if self.fail_loads > 0:
            self.fail_loads -= 1
            raise SinkError("書き込み先の障害（試験）")
        if self.crash_before is table:
            raise Crash("書き込みの直前で落ちた")
        result = self.inner.load(table=table, ndjson_path=ndjson_path, job_id=job_id)
        if self.crash_after is table:
            raise Crash("書き込みの直後、計画ファイルを更新する前に落ちた")
        return result

    def get_job(self, job_id: str) -> JobState | None:
        return self.inner.get_job(job_id)

    def close(self) -> None:
        pass


def cycles(h: Harness, resource: str) -> list[dict[str, Any]]:
    conn = h.sink()._conn  # pyright: ignore[reportPrivateUsage]
    cur = conn.execute(
        "SELECT * FROM record_tracking_load_cycles WHERE resource = ? ORDER BY started_at",
        (resource,),
    )
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur]


def single_range_plan(h: Harness, resource: str) -> PlanFile:
    return h.plan([resource])


# --- 通常の取得 ---


def test_run_loads_every_id(harness: Harness) -> None:
    harness.chunk = 60
    plan_file = harness.plan()
    fake = harness.fake()
    summary = harness.loader(plan_file, fake).run()

    assert summary.ok
    assert summary.count(RangeOutcome.SUCCEEDED) == len(plan_file.plan.ranges)
    for resource in ["purchase_orders", "purchase_order_lines", "users"]:
        assert harness.rts_ids(resource) == fake.data[resource].ids
    plan = harness.reload(plan_file).plan
    assert all(r.finished and r.current.state is AttemptState.DONE for r in plan.ranges)
    harness.assert_consistent(plan_file)


def test_rows_follow_the_ddl(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_order_lines"])
    fake = harness.fake()
    harness.loader(plan_file, fake).run()
    record = fake.data["purchase_order_lines"].records[0]
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    row = conn.execute(
        "SELECT source_instance_id, src_updated_at, src_status, src_parent_id, http_status,"
        " load_type, page_no FROM record_tracking_satellite WHERE id = ?",
        (record["id"],),
    ).fetchone()
    assert row[0] == "fake"
    assert row[1].endswith("Z"), "UTCで書く"
    assert row[1][:19] != record["updated-at"][:19], "+09:00からUTCに直している"
    assert (row[2], row[3], row[4], row[5], row[6]) == (
        record["status"],
        record["order-header-id"],
        200,
        "full_load",
        1,
    )
    (cycle,) = cycles(harness, "purchase_order_lines")
    att = harness.reload(plan_file).plan.ranges[0].current
    assert cycle["load_cycle_id"] == att.load_cycle_id
    assert (cycle["status"], cycle["completed"], cycle["records"]) == ("succeeded", 1, 200)
    assert cycle["last_id"] == fake.data["purchase_order_lines"].ids[-1]
    assert cycle["api_calls"] == cycle["pages"] + 1, "トークンの取得を含む"
    assert "fields=" in cycle["request_template"]
    assert cycle["code_version"] == "test"
    assert att.rts_job_id == f"rts_sat_{att.load_cycle_id}"
    assert att.cycle_job_id == f"rts_cyc_{att.load_cycle_id}"


def test_ndjson_is_lf_utf8_and_kept(harness: Harness) -> None:
    plan_file = harness.plan(["users"])
    harness.loader(plan_file).run()
    att = harness.reload(plan_file).plan.ranges[0].current
    assert att.load_cycle_id is not None
    raw = rts_ndjson_path(att.load_cycle_id, harness.data_dir).read_bytes()
    assert b"\r\n" not in raw
    assert len(raw.decode("utf-8").splitlines()) == 30
    assert cycle_ndjson_path(att.load_cycle_id, harness.data_dir).exists()


def test_rerun_after_success_does_nothing(harness: Harness) -> None:
    plan_file = harness.plan()
    harness.loader(plan_file).run()
    before = harness.count("SELECT COUNT(*) FROM record_tracking_satellite")
    fake = harness.fake()
    summary = harness.loader(plan_file, fake).run()
    assert summary.count(RangeOutcome.SKIPPED) == len(plan_file.plan.ranges)
    assert not [r for r in fake.requests if r.method == "GET"]
    assert harness.count("SELECT COUNT(*) FROM record_tracking_satellite") == before


def test_upload_twice_adds_nothing(harness: Harness) -> None:
    """フェーズ3の完了の条件: 同じ範囲のuploadを2回実行しても行が増えない。"""
    plan_file = harness.plan(["users"])
    harness.loader(plan_file, sink=FlakySink(harness.sink(), fail_loads=1)).run()
    for _ in range(2):
        Loader(
            harness.reload(plan_file),
            sink=harness.sink(),
            clock=harness.clock,
            source_instance_id="fake",
            code_version="test",
            data_dir=harness.data_dir,
        ).upload()
    assert harness.count("SELECT COUNT(*) FROM record_tracking_satellite") == 30
    harness.assert_consistent(plan_file)


def test_empty_range_writes_only_the_load_cycle(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_orders"])
    rng = plan_file.plan.ranges[0]
    rng.id_from, rng.id_to = 1, 1000  # 偽のCoupaのidは1001から
    rng.current.id_from = 1
    plan_file.save()
    harness.loader(plan_file).run()
    att = harness.reload(plan_file).plan.ranges[0].current
    assert att.status is LoadStatus.SUCCEEDED
    assert att.rts_job_id is None
    assert att.load_cycle_id is not None
    assert not rts_ndjson_path(att.load_cycle_id, harness.data_dir).exists()
    (cycle,) = cycles(harness, "purchase_orders")
    assert (cycle["records"], cycle["last_id"], cycle["completed"]) == (0, None, 1)
    harness.assert_consistent(plan_file)


# --- 障害の試験（計画4.7節） ---


def test_ctrl_c_stops_at_page_boundary_and_resumes(harness: Harness) -> None:
    plan_file = harness.plan()
    fake = harness.fake()
    summary = harness.loader(plan_file, fake, stop=StopAfter(2)).run()

    assert summary.stopped
    ids = fake.data["purchase_orders"].ids
    (stopped,) = cycles(harness, "purchase_orders")
    assert (stopped["status"], stopped["completed"]) == ("stopped", 0)
    assert stopped["last_id"] == ids[49]
    assert harness.rts_ids("purchase_orders") == ids[:50]
    plan = harness.reload(plan_file).plan
    assert [r.current.state for r in plan.ranges[1:]] == [AttemptState.PENDING] * 2
    harness.assert_consistent()

    summary = harness.loader(plan_file).run()
    assert summary.ok
    first, second = cycles(harness, "purchase_orders")
    assert first == stopped
    assert second["id_from"] == ids[49] + 1, "last_id + 1から続ける"
    assert second["status"] == "succeeded"
    assert harness.rts_ids("purchase_orders") == ids
    harness.assert_consistent(plan_file)


def test_process_crash_writes_nothing_and_refetches_same_cycle(harness: Harness) -> None:
    plan_file = harness.plan()
    fake = harness.fake()
    with pytest.raises(Crash):
        harness.loader(plan_file, crash_on_page(fake, "purchase_order_lines", 2)).run()

    rng = harness.reload(plan_file).plan.ranges[1]
    assert rng.resource == "purchase_order_lines"
    assert rng.current.state is AttemptState.FETCHING
    crashed_cycle = rng.current.load_cycle_id
    assert harness.rts_ids("purchase_order_lines") == []
    assert cycles(harness, "purchase_order_lines") == []
    harness.assert_consistent()

    assert harness.loader(plan_file).run().ok
    (cycle,) = cycles(harness, "purchase_order_lines")
    assert cycle["load_cycle_id"] == crashed_cycle, "load_cycle_idを変えない"
    assert cycle["id_from"] == rng.id_from, "最初から取得し直す"
    assert harness.rts_ids("purchase_order_lines") == fake.data["purchase_order_lines"].ids
    harness.assert_consistent(plan_file)


def test_write_failure_keeps_ndjson_and_moves_on(harness: Harness) -> None:
    plan_file = harness.plan()
    summary = harness.loader(plan_file, sink=FlakySink(harness.sink(), fail_loads=1)).run()

    assert summary.count(RangeOutcome.WRITE_FAILED) == 1
    assert summary.count(RangeOutcome.SUCCEEDED) == 2, "次の範囲に進む"
    att = harness.reload(plan_file).plan.ranges[0].current
    assert att.state is AttemptState.FETCHED
    assert att.load_cycle_id is not None
    assert rts_ndjson_path(att.load_cycle_id, harness.data_dir).exists()
    harness.assert_consistent()

    loader = Loader(
        harness.reload(plan_file),
        sink=harness.sink(),
        clock=harness.clock,
        source_instance_id="fake",
        code_version="test",
        data_dir=harness.data_dir,
    )
    result = loader.upload()
    assert (result.written, result.failed) == (1, 0)
    assert harness.rts_ids("purchase_orders") == harness.fake().data["purchase_orders"].ids
    harness.assert_consistent(plan_file)


def test_run_also_writes_leftover_ndjson(harness: Harness) -> None:
    plan_file = harness.plan(["users"])
    harness.loader(plan_file, sink=FlakySink(harness.sink(), fail_loads=1)).run()
    fake = harness.fake()
    summary = harness.loader(plan_file, fake).run()
    assert summary.count(RangeOutcome.SUCCEEDED) == 1
    assert not [r for r in fake.requests if r.method == "GET"], "取得し直さない"
    harness.assert_consistent(plan_file)


@pytest.mark.parametrize(
    ("table", "state"),
    [(Table.SATELLITE, AttemptState.FETCHED), (Table.LOAD_CYCLES, AttemptState.RTS_LOADED)],
)
def test_crash_between_write_and_plan_update_does_not_duplicate(
    harness: Harness, table: Table, state: AttemptState
) -> None:
    plan_file = harness.plan(["purchase_orders"])
    with pytest.raises(Crash):
        harness.loader(plan_file, sink=FlakySink(harness.sink(), crash_after=table)).run()
    assert harness.reload(plan_file).plan.ranges[0].current.state is state

    assert harness.loader(plan_file).run().ok
    ids = harness.fake().data["purchase_orders"].ids
    assert harness.count("SELECT COUNT(*) FROM record_tracking_satellite") == len(ids)
    assert len(cycles(harness, "purchase_orders")) == 1
    att = harness.reload(plan_file).plan.ranges[0].current
    assert att.rts_job_id == f"rts_sat_{att.load_cycle_id}", "書き込み済みとみなし、番号を付けない"
    harness.assert_consistent(plan_file)


def test_previous_failed_job_is_resubmitted_with_suffix(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_orders"])
    with pytest.raises(Crash):
        harness.loader(
            plan_file, sink=FlakySink(harness.sink(), crash_before=Table.SATELLITE)
        ).run()
    att = harness.reload(plan_file).plan.ranges[0].current
    job_id = f"rts_sat_{att.load_cycle_id}"
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    conn.execute(
        "INSERT INTO load_jobs VALUES (?, 'record_tracking_satellite', 0, 'failed', 'x', 'now')",
        (job_id,),
    )

    assert harness.loader(plan_file).run().ok
    att = harness.reload(plan_file).plan.ranges[0].current
    assert att.rts_job_id == f"{job_id}_r1"
    assert harness.rts_ids("purchase_orders") == harness.fake().data["purchase_orders"].ids
    harness.assert_consistent(plan_file)


def test_retry_limit_fails_range_with_last_id(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_orders"])
    fake = harness.fake([{"resource": "purchase_orders", "kind": "503", "page": 2, "times": 10}])
    summary = harness.loader(plan_file, fake, max_retries=3).run()

    assert summary.count(RangeOutcome.FAILED) == 1
    ids = fake.data["purchase_orders"].ids
    (failed,) = cycles(harness, "purchase_orders")
    assert (failed["status"], failed["completed"], failed["last_id"]) == ("failed", 0, ids[49])
    assert "再試行の上限" in failed["error_message"]
    assert failed["http_errors"] == 4
    harness.assert_consistent()

    assert harness.loader(plan_file).run().ok
    _, resumed = cycles(harness, "purchase_orders")
    assert resumed["id_from"] == ids[50]
    assert harness.rts_ids("purchase_orders") == ids
    harness.assert_consistent(plan_file)


def test_consecutive_failures_stop_the_run(harness: Harness) -> None:
    harness.chunk = 20
    plan_file = harness.plan(["purchase_orders"])
    total = len(plan_file.plan.ranges)
    assert total > 4
    fake = harness.fake([{"kind": "connect_error", "page": 1, "times": None}])
    summary = harness.loader(plan_file, fake, max_retries=1, max_consecutive_failures=3).run()

    assert summary.aborted
    assert summary.count(RangeOutcome.FAILED) == 3
    plan = harness.reload(plan_file).plan
    states = [r.current.state for r in plan.ranges]
    assert states[3:] == [AttemptState.PENDING] * (total - 3), "残りの範囲に手を付けない"
    assert [c["status"] for c in cycles(harness, "purchase_orders")] == ["failed"] * 3
    harness.assert_consistent()

    assert harness.loader(plan_file).run().ok
    harness.assert_consistent(plan_file)


def test_success_resets_the_consecutive_count(harness: Harness) -> None:
    harness.chunk = 20
    plan_file = harness.plan(["purchase_orders"])
    # 1ページ目（1つ目の範囲）と3ページ目（3つ目の範囲）だけ失敗させる
    faults = [
        {"kind": "503", "page": 1, "times": 2},
        {"kind": "503", "page": 3, "times": 2},
    ]
    summary = harness.loader(
        plan_file, harness.fake(faults), max_retries=1, max_consecutive_failures=2
    ).run()
    assert not summary.aborted
    assert summary.count(RangeOutcome.FAILED) == 2


def test_token_expiry_refreshes_and_continues(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_orders"])
    fake = harness.fake([{"resource": "purchase_orders", "kind": "401", "page": 2}])
    assert harness.loader(plan_file, fake).run().ok
    assert fake.tokens_issued == 2
    assert harness.rts_ids("purchase_orders") == fake.data["purchase_orders"].ids
    harness.assert_consistent(plan_file)


@pytest.mark.parametrize(
    ("kind", "reason"),
    [("unsorted", "昇順"), ("out_of_range", "上限"), ("ignore_order_by", "昇順")],
)
def test_page_validation_failure_fails_range_with_reason(
    harness: Harness, kind: str, reason: str
) -> None:
    plan_file = harness.plan(["purchase_orders"])
    fake = harness.fake([{"resource": "purchase_orders", "kind": kind, "page": 2}])
    summary = harness.loader(plan_file, fake).run()

    assert summary.count(RangeOutcome.FAILED) == 1
    (failed,) = cycles(harness, "purchase_orders")
    assert failed["status"] == "failed"
    assert reason in failed["error_message"]
    assert "PageValidationError" in failed["error_message"]
    assert failed["last_id"] == fake.data["purchase_orders"].ids[49], "検査に通ったページまで"
    harness.assert_consistent()

    assert harness.loader(plan_file).run().ok
    harness.assert_consistent(plan_file)


def test_ignored_fields_warn_and_continue(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    plan_file = harness.plan(["purchase_orders"])
    fake = harness.fake([{"resource": "purchase_orders", "kind": "ignore_fields", "page": 1}])
    with caplog.at_level(logging.WARNING):
        assert harness.loader(plan_file, fake).run().ok
    assert any(getattr(r, "event", None) == "fields_ignored" for r in caplog.records)
    harness.assert_consistent(plan_file)


def test_bad_record_fails_range(harness: Harness) -> None:
    plan_file = harness.plan(["users"])
    fake = harness.fake()

    def handle(request: httpx.Request) -> httpx.Response:
        resp = fake.handle(request)
        if request.method == "GET" and resp.status_code == 200:
            body = resp.json()
            if body:
                body[3]["updated-at"] = "2026-11-25T13:05:12"  # タイムゾーンが無い
            return httpx.Response(200, json=body)
        return resp

    summary = harness.loader(plan_file, httpx.MockTransport(handle)).run()
    assert summary.count(RangeOutcome.FAILED) == 1
    (failed,) = cycles(harness, "users")
    assert "RowError" in failed["error_message"]
    assert (failed["records"], failed["last_id"]) == (0, None), "そのページは入れない"
    harness.assert_consistent()


def test_stop_before_a_range_fetches_nothing(harness: Harness) -> None:
    plan_file = harness.plan()
    fake = harness.fake()
    summary = harness.loader(plan_file, fake, stop=StopAfter(1)).run()
    assert summary.stopped
    assert not [r for r in fake.requests if r.method == "GET"]


def test_status_last_page_wins_over_stop(harness: Harness) -> None:
    """最後のページを取得したあとにCtrl+Cが来ても、その範囲はsucceededにする。"""
    plan_file = harness.plan(["users"])  # 30件で1ページ
    stop = StopAfter(2)
    summary = harness.loader(plan_file, stop=stop).run()
    assert stop.calls == 1, "最後のページの後ではフラグを見ない"
    assert summary.ok
    assert cycles(harness, "users")[0]["status"] == "succeeded"
