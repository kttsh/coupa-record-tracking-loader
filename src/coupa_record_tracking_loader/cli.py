"""コマンドの入口。

uv run --env-file .env record-tracking <コマンド>
"""

import argparse
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path

from coupa_record_tracking_loader.auth import TokenError
from coupa_record_tracking_loader.clock import SystemClock
from coupa_record_tracking_loader.code_version import code_version
from coupa_record_tracking_loader.http import RequestFailed
from coupa_record_tracking_loader.logging_setup import setup_logging
from coupa_record_tracking_loader.plan_file import PlanFile, PlanFileError, plan_path
from coupa_record_tracking_loader.planner import PlanError, make_plan
from coupa_record_tracking_loader.resources import ResourcesError, load_resources, select_resources
from coupa_record_tracking_loader.runner import Loader
from coupa_record_tracking_loader.settings import (
    ExportTarget,
    Settings,
    SettingsError,
    read_export_settings,
)
from coupa_record_tracking_loader.show import (
    format_checks,
    run_checks,
    show_cycles,
    show_id,
    show_summary,
)
from coupa_record_tracking_loader.sink import SinkError, open_sink
from coupa_record_tracking_loader.source import SourceError, open_coupa
from coupa_record_tracking_loader.sqlite_sink import connect
from coupa_record_tracking_loader.status import format_status, summarize
from coupa_record_tracking_loader.stop import StopRequest

type Handler = Callable[[argparse.Namespace], int]

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

USER_ERRORS = (
    SettingsError,
    ResourcesError,
    PlanFileError,
    PlanError,
    SourceError,
    RequestFailed,
    TokenError,
    SinkError,
)
"""利用者に理由を見せて終える例外。それ以外はトレースバックを出す（バグ）。"""


class CommandError(Exception):
    """利用者の指定が正しくない。"""


def _resource_list(value: str) -> list[str]:
    names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        raise argparse.ArgumentTypeError("リソースを1つ以上指定してください")
    return names


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"整数ではありません: {value}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"1以上を指定してください: {value}")
    return number


# --- コマンド ---


def cmd_plan(args: argparse.Namespace) -> int:
    if (args.id_from is not None or args.id_to is not None) and not args.resources:
        raise CommandError("--id-fromと--id-toを使うときは、--resourcesも指定してください")
    settings = Settings.from_env()
    resources = select_resources(load_resources(settings), args.resources)
    clock = SystemClock()
    with _logging("plan"):
        client = open_coupa(settings, clock=clock)
        with closing(client.sender.client):
            plan = make_plan(
                client,
                resources,
                clock=clock,
                code_version=code_version(),
                source_instance_id=settings.source_instance_id,
                id_from=args.id_from,
                id_to=args.id_to,
            )
        if not plan.ranges:
            raise CommandError("範囲が1つもできませんでした（対象のリソースに行がありません）")
        plan_file = PlanFile(plan_path(plan.plan_id), plan, clock=clock)
        plan_file.save()
    print(f"計画ファイルを作りました: {plan_file.path}（範囲 {len(plan.ranges)}）")
    print(f"続けて実行するには: record-tracking run --plan {plan_file.path}")
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    clock = SystemClock()
    plan_file = PlanFile.load(args.plan, clock=clock)
    _check_instance(plan_file, settings)
    stop = StopRequest()
    with _logging("run"):
        client = open_coupa(settings, clock=clock)
        sink = open_sink(settings)
        try:
            loader = Loader(
                plan_file,
                client=client,
                sink=sink,
                clock=clock,
                source_instance_id=settings.source_instance_id,
                code_version=code_version(),
                stop=stop,
                max_consecutive_failures=settings.max_consecutive_failures,
            )
            with stop.handle_sigint():
                summary = loader.run()
        finally:
            sink.close()
            client.sender.client.close()
    print()
    print(format_status(summarize(plan_file.plan)))
    if summary.stopped:
        print("\nCtrl+Cで止めました。もう一度runを実行すると続きから取得します。")
        return EXIT_INTERRUPTED
    if summary.aborted:
        print("\n続けて失敗したので止めました。ログで理由を確かめてください。")
    return EXIT_OK if summary.ok else EXIT_FAILED


def cmd_upload(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    clock = SystemClock()
    plan_file = PlanFile.load(args.plan, clock=clock)
    _check_instance(plan_file, settings)
    with _logging("upload"):
        sink = open_sink(settings)
        try:
            loader = Loader(
                plan_file,
                sink=sink,
                clock=clock,
                source_instance_id=settings.source_instance_id,
                code_version=code_version(),
            )
            summary = loader.upload()
        finally:
            sink.close()
    if summary.written == 0 and summary.failed == 0:
        print("書き込みの残っている範囲はありません。")
    else:
        print(f"書き込んだ範囲: {summary.written}、失敗した範囲: {summary.failed}")
    return EXIT_OK if summary.failed == 0 else EXIT_FAILED


def cmd_status(args: argparse.Namespace) -> int:
    plan_file = PlanFile.load(args.plan)
    print(format_status(summarize(plan_file.plan)))
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    path = settings.sqlite_path
    if not path.exists():
        raise CommandError(f"SQLiteのファイルがありません: {path}（まだrunで書き込んでいません）")
    with closing(connect(path)) as conn:
        match args.view:
            case None:
                print(show_summary(conn))
            case "cycles":
                print(show_cycles(conn, resource=args.resource, status=args.status))
            case "id":
                print(show_id(conn, resource=args.resource, record_id=args.id))
            case "check":
                plan = PlanFile.load(args.plan).plan if args.plan else None
                results = run_checks(conn, plan)
                print(format_checks(results))
                return EXIT_OK if all(r.ok for r in results) else EXIT_FAILED
            case other:
                raise CommandError(f"知らない表示です: {other}")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    from coupa_record_tracking_loader.verify import run_verify  # noqa: PLC0415

    settings = Settings.from_env()
    if not settings.bq_project or not settings.bq_dataset:
        raise CommandError("verifyにはBQ_PROJECTとBQ_DATASETが要ります（.envを確かめてください）")
    resources = select_resources(load_resources(settings), args.resources)
    with _logging("verify"):
        return run_verify(settings, resources, assume_yes=args.yes)


def cmd_export(args: argparse.Namespace) -> int:
    # BigQueryのライブラリは、使うコマンドのときだけ読み込む（取り込みの起動を重くしない）
    from coupa_record_tracking_loader.bq_export import (  # noqa: PLC0415
        DEFAULT_BATCH_ROWS,
        ExportError,
        run_export,
    )

    settings = read_export_settings(ExportTarget(args.target))
    if args.sqlite is not None:
        settings = replace(settings, sqlite_path=args.sqlite)
    stop = StopRequest()
    try:
        with _logging("export"), stop.handle_sigint():
            summary = run_export(
                settings,
                dry_run=args.dry_run,
                assume_yes=args.yes,
                batch_rows=args.batch_rows or DEFAULT_BATCH_ROWS,
                stop=stop,
            )
    except ExportError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return EXIT_FAILED
    if summary is None:
        return EXIT_FAILED
    return EXIT_INTERRUPTED if summary.stopped else EXIT_OK


def _check_instance(plan_file: PlanFile, settings: Settings) -> None:
    planned = plan_file.plan.source_instance_id
    if planned != settings.source_instance_id:
        raise CommandError(
            f"計画のSOURCE_INSTANCE_ID（{planned}）と今の設定（{settings.source_instance_id}）が"
            "違います。.envを確かめてください"
        )


@contextmanager
def _logging(command: str) -> Generator[None]:
    with setup_logging(command) as log_path:
        print(f"ログ: {log_path}", file=sys.stderr)
        yield


# --- 引数 ---


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="record-tracking",
        description="CoupaからRecord Tracking Satelliteへ、idの範囲ごとに全件ロードを行う。",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="<コマンド>")

    plan = commands.add_parser(
        "plan", help="最小idと最大idを取得し、idの範囲に分けた計画ファイルを作る"
    )
    plan.add_argument(
        "--resources",
        type=_resource_list,
        help="対象のリソース（カンマ区切り）。省略するとすべての対象リソース",
    )
    plan.add_argument("--id-from", type=_positive_int, help="リフレッシュする範囲の下限（含む）")
    plan.add_argument("--id-to", type=_positive_int, help="リフレッシュする範囲の上限（含む）")
    plan.set_defaults(handler=cmd_plan)

    run = commands.add_parser("run", help="計画ファイルの範囲を順に取得し、書き込む")
    run.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    run.set_defaults(handler=cmd_run)

    upload = commands.add_parser("upload", help="取得済みで書き込みが終わっていない範囲を書き込む")
    upload.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    upload.set_defaults(handler=cmd_upload)

    status = commands.add_parser("status", help="計画ファイルの進み具合と残りの時間を出す")
    status.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    status.set_defaults(handler=cmd_status)

    show = commands.add_parser("show", help="書き込んだ結果を表で出す（SQLite）")
    show_views = show.add_subparsers(dest="view", metavar="<表示>")
    cycles = show_views.add_parser("cycles", help="ロードの記録の一覧")
    cycles.add_argument("--resource", help="リソースで絞る")
    cycles.add_argument(
        "--status", choices=["succeeded", "failed", "stopped"], help="ロードの結果で絞る"
    )
    one_id = show_views.add_parser("id", help="1つのidについて、RTSに入っているすべての版")
    one_id.add_argument("--resource", required=True, help="リソース")
    one_id.add_argument("--id", type=_positive_int, required=True, help="Coupaのid")
    check = show_views.add_parser("check", help="整合の検査")
    check.add_argument("--plan", type=Path, help="計画ファイル。範囲が覆われているかも確かめる")
    show.set_defaults(handler=cmd_show)

    verify = commands.add_parser("verify", help="RTSとBronzeのidの数を比べる（BigQuery）")
    verify.add_argument(
        "--resources",
        type=_resource_list,
        help="対象のリソース（カンマ区切り）。省略するとすべての対象リソース",
    )
    verify.add_argument(
        "--yes", action="store_true", help="dry runの読み取り量を確かめずに実行する"
    )
    verify.set_defaults(handler=cmd_verify)

    export = commands.add_parser(
        "export", help="SQLiteに入ったRTSとロードの記録を、BigQuery（devかprd）に書き出す"
    )
    export.add_argument(
        "--target",
        required=True,
        choices=[t.value for t in ExportTarget],
        help="書き出し先。dev（開発）かprd（本番）",
    )
    export.add_argument("--sqlite", type=Path, help="書き出し元のSQLite。省略するとSQLITE_PATH")
    export.add_argument(
        "--batch-rows",
        type=_positive_int,
        help="1つのload jobに入れるRTSの行の目安（既定は20万行）",
    )
    export.add_argument(
        "--dry-run", action="store_true", help="書き出すものを数えるだけで、書き込まない"
    )
    export.add_argument("--yes", action="store_true", help="prdへの書き込みの確認を省く")
    export.set_defaults(handler=cmd_export)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler: Handler = args.handler
    try:
        return handler(args)
    except CommandError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return EXIT_USAGE
    except USER_ERRORS as e:
        print(f"エラー: {e}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print(
            "\n止めました。runの途中だったなら、取得中だった範囲は次のrunで最初から取得し直します。",
            file=sys.stderr,
        )
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
