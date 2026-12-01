"""コマンドの入口。

uv run --env-file .env record-tracking <コマンド>
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

type Handler = Callable[[argparse.Namespace], int]


def _not_implemented(phase: str) -> Handler:
    def handler(args: argparse.Namespace) -> int:
        print(f"{args.command}はまだ実装していません（{phase}）。", file=sys.stderr)
        return 1

    return handler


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="record-tracking",
        description="CoupaからRecord Tracking Satelliteへ、idの範囲ごとに全件ロードを行う。",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="<コマンド>")

    plan = commands.add_parser("plan", help="最大idを取得し、idの範囲に分けた計画ファイルを作る")
    plan.add_argument(
        "--resources",
        type=_resource_list,
        help="対象のリソース（カンマ区切り）。省略するとすべての対象リソース",
    )
    plan.add_argument("--id-from", type=_positive_int, help="リフレッシュする範囲の下限（含む）")
    plan.add_argument("--id-to", type=_positive_int, help="リフレッシュする範囲の上限（含む）")
    plan.set_defaults(handler=_not_implemented("フェーズ3"))

    run = commands.add_parser("run", help="計画ファイルの範囲を順に取得し、書き込む")
    run.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    run.set_defaults(handler=_not_implemented("フェーズ4"))

    upload = commands.add_parser("upload", help="取得済みで書き込みが終わっていない範囲を書き込む")
    upload.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    upload.set_defaults(handler=_not_implemented("フェーズ3"))

    status = commands.add_parser("status", help="計画ファイルの進み具合と残りの時間を出す")
    status.add_argument("--plan", type=Path, required=True, help="計画ファイル")
    status.set_defaults(handler=_not_implemented("フェーズ4"))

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
    show.set_defaults(handler=_not_implemented("フェーズ5"))

    verify = commands.add_parser("verify", help="RTSとBronzeのidの数を比べる")
    verify.set_defaults(handler=_not_implemented("フェーズ9"))

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler: Handler = args.handler
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
