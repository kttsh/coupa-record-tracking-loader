import json
import os
from pathlib import Path

import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.files import REPLACE_ATTEMPTS, atomic_write_text
from coupa_record_tracking_loader.plan_file import (
    Attempt,
    AttemptState,
    LoadStatus,
    PlanFile,
    PlanFileError,
    PlanRange,
)
from tests.conftest import Harness


def done(id_from: int, status: LoadStatus, last_id: int | None) -> Attempt:
    return Attempt(id_from=id_from, state=AttemptState.DONE, status=status, last_id=last_id)


def test_roundtrip(harness: Harness) -> None:
    plan_file = harness.plan()
    rng = plan_file.plan.ranges[0]
    rng.attempts[0] = done(rng.id_from, LoadStatus.STOPPED, rng.id_from + 3)
    rng.attempts[0].load_cycle_id = "019abc"
    rng.attempts[0].started_at = harness.clock.now()
    rng.add_attempt()
    plan_file.save()
    loaded = PlanFile.load(plan_file.path)
    assert loaded.plan == plan_file.plan
    assert not list(plan_file.path.parent.glob(".*.tmp")), "一時ファイルを残さない"


def test_file_is_utf8_with_lf(harness: Harness) -> None:
    plan_file = harness.plan()
    raw = plan_file.path.read_bytes()
    assert b"\r\n" not in raw
    assert json.loads(raw.decode("utf-8"))["format_version"] == 1


def test_finished_and_next_id_from() -> None:
    rng = PlanRange(resource="r", id_from=10, id_to=100, attempts=[Attempt(id_from=10)])
    assert not rng.finished
    rng.attempts[0] = done(10, LoadStatus.STOPPED, 40)
    assert not rng.finished
    assert rng.next_id_from() == 41
    rng.attempts[0] = done(10, LoadStatus.FAILED, None)
    assert rng.next_id_from() == 10, "何も取得できていなければ同じ下限から"
    rng.attempts[0] = done(10, LoadStatus.STOPPED, 100)
    assert rng.finished, "id_toまで取得し終えていれば、succeededでなくても終わり"
    rng.attempts[0] = done(10, LoadStatus.SUCCEEDED, 90)
    assert rng.finished


def test_add_attempt_continues_after_last_id() -> None:
    rng = PlanRange(resource="r", id_from=10, id_to=100, attempts=[done(10, LoadStatus.FAILED, 55)])
    att = rng.add_attempt()
    assert (att.id_from, att.state, att.load_cycle_id) == (56, AttemptState.PENDING, None)
    with pytest.raises(PlanFileError, match="終わっていません"):
        rng.add_attempt()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{", "JSONとして"),
        ('{"format_version": 99}', "形式の版"),
        ('{"format_version": 1}', "中身が正しくありません"),
    ],
)
def test_rejects_broken_files(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "plan.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(PlanFileError, match=message):
        PlanFile.load(path)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PlanFileError, match="読めません"):
        PlanFile.load(tmp_path / "nope.json")


def test_replace_retries_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    """Windowsでほかのプロセスが開いているときのPermissionErrorを、短い間隔でやり直す。"""
    calls: list[int] = []
    real_replace = os.replace

    def flaky(src: str, dst: str) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("使用中")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    path = tmp_path / "a.json"
    atomic_write_text(path, "x", clock=clock)
    assert path.read_text(encoding="utf-8") == "x"
    assert len(clock.sleeps) == 2


def test_replace_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    def always(src: str, dst: str) -> None:
        raise PermissionError("使用中")

    monkeypatch.setattr(os, "replace", always)
    path = tmp_path / "a.json"
    path.write_text("old", encoding="utf-8")
    with pytest.raises(PermissionError):
        atomic_write_text(path, "new", clock=clock)
    assert path.read_text(encoding="utf-8") == "old", "置き換えに失敗しても元のファイルは残る"
    assert len(clock.sleeps) == REPLACE_ATTEMPTS - 1
    assert not list(tmp_path.glob(".*.tmp"))
