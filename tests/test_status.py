from coupa_record_tracking_loader.status import format_status, summarize
from tests.conftest import Harness
from tests.test_runner import FlakySink, StopAfter


def test_status_before_run(harness: Harness) -> None:
    plan = harness.plan().plan
    report = summarize(plan)
    assert [(s.resource, s.ranges, s.pending) for s in report.resources] == [
        ("purchase_orders", 1, 1),
        ("purchase_order_lines", 1, 1),
        ("users", 1, 1),
    ]
    assert report.remaining_seconds is None
    assert "残りの時間は出せません" in format_status(report)


def test_status_counts_states_and_estimates_time(harness: Harness) -> None:
    # 1つの範囲に50件より多く入るようにする（1つ目は2ページ、2つ目は1ページ目の後で止める）
    harness.chunk = 100
    harness.overrides = {"purchase_orders": {"count": 400}}
    plan_file = harness.plan()
    sink = FlakySink(harness.sink(), fail_loads=1)
    harness.loader(plan_file, stop=StopAfter(4), sink=sink).run()
    report = summarize(harness.reload(plan_file).plan)
    po = report.resources[0]
    assert po.resource == "purchase_orders"
    assert po.unwritten == 1, "書き込みに失敗した1つ目の範囲"
    assert po.stopped == 1, "Ctrl+Cで止めた2つ目の範囲"
    assert po.pending == po.ranges - 2
    assert report.seconds_per_page is not None
    assert report.remaining_pages is not None
    assert report.remaining_pages > 0
    text = format_status(report)
    assert "書き込み待ち" in text
    assert "uploadで書き込めます" in text
    assert "合計" in text


def test_status_after_everything(harness: Harness) -> None:
    plan_file = harness.plan()
    harness.loader(plan_file).run()
    report = summarize(harness.reload(plan_file).plan)
    assert all(s.finished == s.ranges for s in report.resources)
    assert report.remaining_pages == 0
    assert "すべての範囲が終わりました" in format_status(report)
