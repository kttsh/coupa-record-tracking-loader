"""Terraformのplanの検査。`bronze_tracking`の外を変えるplanを、applyの前に止める。

    uv run python scripts/terraform_guard.py plan dev    # planを作って検査するだけ
    uv run python scripts/terraform_guard.py apply dev   # 検査に通ったplanだけを適用する

workspaceを選び、planを作り、`terraform show -json`の出力を検査する。
次のどれかに当たれば、applyしない。

- 対象が`bronze_tracking`の外（`dataset_id`が違う）か、環境のプロジェクトの外
- 扱ってよい種類（データセット、テーブル、ビュー、関数）の外のリソース（IAM、job など）
- データソース（`data`ブロック）。`bronze`などを読み込んで管理に巻き込む入口になる
- データセットかテーブル（ビューを除く）の削除。作り直し（replace）も削除に含む
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from coupa_record_tracking_loader.settings import WRITABLE_DATASET

ALLOWED_TYPES = frozenset(
    {"google_bigquery_dataset", "google_bigquery_table", "google_bigquery_routine"}
)
"""このTerraformが作ってよいリソースの種類。"""


@dataclass(slots=True, frozen=True, kw_only=True)
class Change:
    address: str
    actions: tuple[str, ...]


@dataclass(slots=True, frozen=True, kw_only=True)
class PlanReport:
    changes: list[Change]
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def pending(self) -> list[Change]:
        """何かが変わるもの（no-op以外）。"""
        return [c for c in self.changes if c.actions != ("no-op",)]


def check_plan(plan: Mapping[str, Any], *, project: str) -> PlanReport:
    problems: list[str] = []
    changes: list[Change] = []
    if plan.get("errored"):
        problems.append("planが失敗しています")
    for raw in cast(Sequence[Mapping[str, Any]], plan.get("resource_changes") or []):
        address = str(raw.get("address"))
        change = cast(Mapping[str, Any], raw.get("change") or {})
        actions = tuple(str(a) for a in cast(Sequence[Any], change.get("actions") or []))
        changes.append(Change(address=address, actions=actions))

        if raw.get("mode") != "managed":
            problems.append(f"{address}: データソースは使いません（mode={raw.get('mode')}）")
            continue
        kind = str(raw.get("type"))
        if kind not in ALLOWED_TYPES:
            problems.append(
                f"{address}: {kind}は扱いません（扱うのは{', '.join(sorted(ALLOWED_TYPES))}）"
            )
        states = [
            cast(Mapping[str, Any], s)
            for s in (change.get("before"), change.get("after"))
            if isinstance(s, Mapping)
        ]
        for state in states:
            dataset = state.get("dataset_id")
            if dataset != WRITABLE_DATASET:
                problems.append(f"{address}: {WRITABLE_DATASET}の外です（dataset_id={dataset}）")
            if state.get("project") != project:
                problems.append(
                    f"{address}: プロジェクトが{project}ではありません"
                    f"（project={state.get('project')}）"
                )
        if "delete" in actions and not _replaceable(kind, states):
            problems.append(
                f"{address}: 削除か作り直しになります（{'、'.join(actions)}）。"
                "データを持つものは消しません"
            )
    return PlanReport(changes=changes, problems=problems)


def _replaceable(kind: str, states: Sequence[Mapping[str, Any]]) -> bool:
    """データを持たないもの（関数とビュー）だけは、作り直してよい。"""
    if kind == "google_bigquery_routine":
        return True
    if kind == "google_bigquery_table":
        return all(s.get("view") for s in states) and bool(states)
    return False


# --- terraformの実行（scripts/terraform_guard.py） ---

TF_DIR = Path(__file__).resolve().parents[2] / "terraform"
ENVIRONMENTS = ("dev", "prd")

type Runner = Callable[[list[str]], str]


def read_tfvars(environment: str, tf_dir: Path = TF_DIR) -> dict[str, str]:
    """`envs/<env>.tfvars`の文字列の値だけを読む。terraform fmtが=の位置をそろえても読める。"""
    text = (tf_dir / "envs" / f"{environment}.tfvars").read_text(encoding="utf-8")
    return dict(re.findall(r'^(\w+)\s*=\s*"([^"]*)"', text, flags=re.MULTILINE))


def run_terraform(args: list[str], tf_dir: Path = TF_DIR) -> str:
    result = subprocess.run(
        ["terraform", f"-chdir={tf_dir}", *args],
        check=False,
        capture_output=args[:2] == ["show", "-json"],
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise GuardError(
            f"terraform {' '.join(args)} が失敗しました（終了コード {result.returncode}）"
        )
    return result.stdout or ""


class GuardError(Exception):
    pass


def guard(
    command: str,
    environment: str,
    *,
    run: Runner = run_terraform,
    tf_dir: Path = TF_DIR,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> int:
    """planを作って検査する。`apply`なら、検査に通ったplanだけを、確かめてから適用する。"""
    tfvars = read_tfvars(environment, tf_dir)
    if tfvars.get("environment") != environment:
        raise GuardError(f"envs/{environment}.tfvarsのenvironmentが{environment}ではありません")
    if tfvars.get("dataset_id", WRITABLE_DATASET) != WRITABLE_DATASET:
        raise GuardError(f"envs/{environment}.tfvarsのdataset_idが{WRITABLE_DATASET}ではありません")
    project = tfvars["project_id"]
    plan_file = f"{environment}.tfplan"

    run(["init", "-input=false"])
    run(["workspace", "select", "-or-create", environment])
    try:
        run(["plan", "-input=false", f"-var-file=envs/{environment}.tfvars", f"-out={plan_file}"])
        report = check_plan(json.loads(run(["show", "-json", plan_file])), project=project)
        out(format_report(report, project=project))
        if not report.ok:
            return 1
        if command == "plan" or not report.pending:
            return 0
        answer = ask(
            f"{project}.{WRITABLE_DATASET}に適用します。"
            f"確かめるため、{environment}と入力してください: "
        )
        if answer.strip() != environment:
            out("適用しませんでした。")
            return 1
        run(["apply", "-input=false", plan_file])
        out("適用しました。terraform/terraform.tfstate.d/の状態をコミットしてpushしてください。")
        return 0
    finally:
        (tf_dir / plan_file).unlink(missing_ok=True)


def format_report(report: PlanReport, *, project: str) -> str:
    lines = [f"検査した書き込み先: {project}.{WRITABLE_DATASET}"]
    pending = report.pending
    if pending:
        lines.append("変わるもの:")
        lines.extend(f"  {'、'.join(c.actions)}: {c.address}" for c in pending)
    else:
        lines.append("変わるものはありません。")
    if report.problems:
        lines.append("止めました。次のことがplanに含まれています:")
        lines.extend(f"  - {p}" for p in report.problems)
    else:
        lines.append(f"検査はOKです（{WRITABLE_DATASET}の外を変えません）。")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="terraform_guard",
        description="Terraformのplanを検査し、bronze_trackingの外を変えないものだけを適用する",
    )
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("environment", choices=ENVIRONMENTS)
    args = parser.parse_args(argv)
    try:
        return guard(args.command, args.environment)
    except GuardError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
