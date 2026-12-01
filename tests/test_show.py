from coupa_record_tracking_loader.plan_file import PlanFile
from coupa_record_tracking_loader.show import (
    PLAN_COVERAGE_CHECK_NO,
    format_checks,
    run_checks,
    show_cycles,
    show_id,
    show_summary,
)
from tests.conftest import Harness
from tests.test_runner import StopAfter


def loaded(h: Harness) -> PlanFile:
    plan_file = h.plan()
    h.loader(plan_file).run()
    return plan_file


def ng(h: Harness, plan_file: PlanFile | None = None) -> dict[int, int]:
    return {r.check_no: r.ng for r in h.checks(plan_file) if not r.ok}


def test_summary(harness: Harness) -> None:
    loaded(harness)
    out = show_summary(harness.sink()._conn)  # pyright: ignore[reportPrivateUsage]
    lines = out.splitlines()
    assert lines[0].split()[:3] == ["リソース", "行数", "idの数"]
    users = next(line for line in lines if line.startswith("users"))
    assert users.split()[1:3] == ["30", "30"]


def test_summary_when_empty(harness: Harness) -> None:
    assert "まだ" in show_summary(harness.sink()._conn)  # pyright: ignore[reportPrivateUsage]


def test_cycles_filter_and_errors(harness: Harness) -> None:
    plan_file = harness.plan(["purchase_orders"])
    harness.loader(plan_file, harness.fake([{"kind": "unsorted", "page": 2}])).run()
    harness.loader(plan_file).run()
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    failed = show_cycles(conn, status="failed")
    assert "failed" in failed
    assert "succeeded" not in failed
    assert "失敗の内容" in failed
    assert "昇順" in failed
    table = show_cycles(conn, resource="purchase_orders").split("\n\n")[0]
    assert len(table.splitlines()) == 4, "見出し、罫線、2つのロード"
    assert "ありません" in show_cycles(conn, resource="nope")


def test_id_shows_all_versions(harness: Harness) -> None:
    plan_file = loaded(harness)
    record_id = harness.fake().data["users"].ids[0]
    # 同じ範囲をもう一度ロードすると、同じidの版が2つになる
    refresh = harness.plan(["users"])
    harness.loader(refresh).run()
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    out = show_id(conn, resource="users", record_id=record_id)
    assert len(out.splitlines()) == 4
    assert "ありません" in show_id(conn, resource="users", record_id=1)
    harness.assert_consistent(plan_file)


def test_check_is_ok_after_load(harness: Harness) -> None:
    plan_file = loaded(harness)
    results = harness.checks(plan_file)
    assert [r.check_no for r in results] == [1, 2, 3, 4, 5, PLAN_COVERAGE_CHECK_NO]
    assert all(r.ok for r in results)
    assert format_checks(results).endswith("すべてOK")


def test_check_finds_duplicates(harness: Harness) -> None:
    loaded(harness)
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    conn.execute(
        "INSERT INTO record_tracking_satellite SELECT * FROM record_tracking_satellite LIMIT 1"
    )
    assert ng(harness) == {1: 1, 5: 1}


def test_check_finds_rows_without_cycle_and_out_of_range(harness: Harness) -> None:
    loaded(harness)
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    conn.execute(
        "UPDATE record_tracking_satellite SET load_cycle_id = 'orphan'"
        " WHERE rowid = (SELECT MIN(rowid) FROM record_tracking_satellite)"
    )
    conn.execute("UPDATE record_tracking_satellite SET id = 999999 WHERE rowid = 2")
    assert ng(harness) == {3: 1, 4: 1, 5: 1}


def test_check_finds_duplicate_cycles(harness: Harness) -> None:
    loaded(harness)
    conn = harness.sink()._conn  # pyright: ignore[reportPrivateUsage]
    conn.execute(
        "INSERT INTO record_tracking_load_cycles SELECT * FROM record_tracking_load_cycles LIMIT 1"
    )
    assert ng(harness) == {2: 1}


def test_plan_coverage(harness: Harness) -> None:
    plan_file = harness.plan()
    harness.loader(plan_file, stop=StopAfter(2)).run()
    result = next(r for r in harness.checks(plan_file) if r.check_no == PLAN_COVERAGE_CHECK_NO)
    assert result.ng == 3, "止めた範囲の残りと、手を付けていない2つの範囲"
    ids = harness.fake().data["purchase_orders"].ids
    assert f"{ids[49] + 1}〜{ids[-1]}が覆われていません" in result.details[0]
    out = format_checks(run_checks(harness.sink()._conn, plan_file.plan))  # pyright: ignore[reportPrivateUsage]
    assert out.endswith("NGがあります")
