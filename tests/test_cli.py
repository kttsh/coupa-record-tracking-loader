import pytest

from coupa_record_tracking_loader.cli import build_parser, main

COMMANDS = ["plan", "run", "upload", "status", "show", "verify"]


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


def test_unimplemented_command_fails(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["verify"]) == 1
    assert "まだ実装していません" in capsys.readouterr().err
