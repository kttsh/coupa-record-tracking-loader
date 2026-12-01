import io
import json
import logging
from pathlib import Path

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.logging_setup import setup_logging

log = logging.getLogger("coupa_record_tracking_loader.test")


def test_file_gets_everything_console_gets_progress(tmp_path: Path, clock: FakeClock) -> None:
    console = io.StringIO()
    before = list(logging.getLogger().handlers)
    with setup_logging("run", logs_dir=tmp_path, clock=clock, console=console) as path:
        log.info("ページ", extra={"event": "page", "page_no": 1})
        log.info("範囲の進み", extra={"event": "range_start", "progress": True})
        log.warning("注意すること")
        logging.getLogger("httpx").info("HTTP Request: GET https://x/?token=secret")
    assert path.name == "20261201T030000Z_run.log"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [e["message"] for e in entries] == ["ページ", "範囲の進み", "注意すること"]
    assert entries[0]["event"] == "page"
    assert entries[0]["page_no"] == 1
    assert entries[0]["ts"].endswith("Z")
    assert "progress" not in entries[1]
    assert console.getvalue().splitlines() == ["範囲の進み", "注意: 注意すること"]
    assert logging.getLogger().handlers == before, "抜けたらハンドラーを外す"
