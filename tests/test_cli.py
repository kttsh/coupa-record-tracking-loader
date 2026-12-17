import json
import shutil
from pathlib import Path

import pytest

from coupa_record_tracking_loader.cli import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_USAGE,
    build_parser,
    main,
)

ROOT = Path(__file__).parents[1]

COMMANDS = ["plan", "run", "upload", "status", "show", "verify", "export"]


def test_help_lists_all_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for command in COMMANDS:
        assert command in out


def test_plan_arguments() -> None:
    args = build_parser().parse_args(
        ["plan", "--resources", "purchase_orders, invoices", "--id-from", "10", "--id-to", "20"]
    )
    assert args.resources == ["purchase_orders", "invoices"]
    assert (args.id_from, args.id_to) == (10, 20)


def test_rejects_non_positive_id(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["plan", "--id-from", "0"])
    assert "1以上" in capsys.readouterr().err


def test_show_subviews() -> None:
    args = build_parser().parse_args(["show", "id", "--resource", "users", "--id", "5"])
    assert (args.view, args.resource, args.id) == ("id", "users", 5)
    assert build_parser().parse_args(["show"]).view is None


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """リポジトリと同じ形の作業場所。小さな偽のCoupaのシナリオを置く。"""
    (tmp_path / "examples").mkdir()
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "examples" / "resources.json", tmp_path / "examples")
    shutil.copy(ROOT / "config" / "api_keys.json", tmp_path / "config")
    scenario = json.loads((ROOT / "examples" / "fake_scenario.json").read_text(encoding="utf-8"))
    for spec in scenario["resources"].values():
        spec["count"] = min(spec["count"], 120)
    (tmp_path / "examples" / "fake_scenario.json").write_text(
        json.dumps(scenario), encoding="utf-8"
    )
    for name in [
        "SOURCE",
        "SINK",
        "SQLITE_PATH",
        "FAKE_SCENARIO",
        "RESOURCES_FROM",
        "SOURCE_INSTANCE_ID",
        "BQ_PROJECT",
        "BQ_DATASET",
        "RATE_LIMIT_RPS",
        "MAX_CONSECUTIVE_FAILURES",
    ]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def only_plan(workdir: Path) -> Path:
    (path,) = (workdir / "plans").glob("*.json")
    return path.relative_to(workdir)


def test_plan_run_status_show_check(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """フェーズ4・5の完了の条件: 14リソースのplan、run、status、showが最後まで通る。"""
    assert main(["plan"]) == EXIT_OK
    plan = only_plan(workdir)
    assert "計画ファイルを作りました" in capsys.readouterr().out

    assert main(["run", "--plan", str(plan)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "すべての範囲が終わりました" in out
    assert len(list((workdir / "logs").glob("*_run.log"))) == 1

    assert main(["status", "--plan", str(plan)]) == EXIT_OK
    status = capsys.readouterr().out
    assert len([line for line in status.splitlines() if line[:1].islower()]) == 14

    assert main(["show"]) == EXIT_OK
    assert "purchase_order_lines" in capsys.readouterr().out
    assert main(["show", "cycles", "--resource", "uoms"]) == EXIT_OK
    assert "succeeded" in capsys.readouterr().out
    assert main(["show", "id", "--resource", "uoms", "--id", "1"]) == EXIT_OK
    assert "load_cycle_id" in capsys.readouterr().out
    assert main(["show", "check", "--plan", str(plan)]) == EXIT_OK
    assert capsys.readouterr().out.rstrip().endswith("すべてOK")

    assert main(["upload", "--plan", str(plan)]) == EXIT_OK
    assert "残っている範囲はありません" in capsys.readouterr().out
    assert main(["run", "--plan", str(plan)]) == EXIT_OK


def test_log_file_is_json_lines(workdir: Path) -> None:
    main(["plan", "--resources", "uoms"])
    main(["run", "--plan", str(only_plan(workdir))])
    (log,) = (workdir / "logs").glob("*_run.log")
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    events = {e.get("event") for e in entries}
    assert {"range_start", "page", "range_fetched", "token"} <= events
    text = log.read_text(encoding="utf-8")
    assert "fake-token" not in text, "トークンをログに出さない"
    assert "Bearer" not in text


def test_refresh_needs_resources(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plan", "--id-from", "5"]) == EXIT_USAGE
    assert "--resources" in capsys.readouterr().err


def test_unknown_resource(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plan", "--resources", "nope"]) == EXIT_FAILED
    assert "nope（設定にありません）" in capsys.readouterr().err


def test_plan_for_other_instance_is_refused(
    workdir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    main(["plan", "--resources", "uoms"])
    monkeypatch.setenv("SOURCE_INSTANCE_ID", "other")
    assert main(["run", "--plan", str(only_plan(workdir))]) == EXIT_USAGE
    assert "SOURCE_INSTANCE_ID" in capsys.readouterr().err


def test_show_without_database(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["show"]) == EXIT_USAGE
    assert "SQLiteのファイルがありません" in capsys.readouterr().err


def test_show_check_fails_on_uncovered_plan(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["plan", "--resources", "uoms"])
    plan = only_plan(workdir)
    main(["plan", "--resources", "users"])
    main(["run", "--plan", str(plan)])
    other = next(p for p in (workdir / "plans").glob("*.json") if p.name != plan.name)
    capsys.readouterr()
    assert main(["show", "check", "--plan", str(other)]) == EXIT_FAILED
    assert "NGがあります" in capsys.readouterr().out


def test_missing_plan_file(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["status", "--plan", "plans/nope.json"]) == EXIT_FAILED
    assert "計画ファイルを読めません" in capsys.readouterr().err


def test_verify_needs_bigquery(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["verify"]) == EXIT_USAGE
    assert "BQ_PROJECT" in capsys.readouterr().err
    assert not (workdir / "logs").exists()
