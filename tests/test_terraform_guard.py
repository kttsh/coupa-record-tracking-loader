"""bronze_tracking以外のデータセットに触れないためのガードレール。

1. Terraformの定義そのもの（静的な検査）
2. planの検査（`tf_guard.check_plan`）
3. planを検査してから適用する入口（`tf_guard.guard`）
"""

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from coupa_record_tracking_loader.settings import WRITABLE_DATASET
from coupa_record_tracking_loader.tf_guard import (
    ALLOWED_TYPES,
    GuardError,
    check_plan,
    guard,
    read_tfvars,
)

TF_DIR = Path(__file__).parents[1] / "terraform"
PROJECT = "mhi-gcp-general-lake-jp-dev"


def resource_blocks() -> list[tuple[str, str, str]]:
    """(種類, 名前, 本体)。トップレベルのブロックは`}`だけの行で終わる。"""
    blocks: list[tuple[str, str, str]] = []
    for path in sorted(TF_DIR.glob("*.tf")):
        text = path.read_text(encoding="utf-8")
        blocks.extend(
            (m.group(1), m.group(2), m.group(3))
            for m in re.finditer(
                r'^resource "(\w+)" "(\w+)" \{\n(.*?)^\}', text, flags=re.MULTILINE | re.DOTALL
            )
        )
    return blocks


# --- 1. Terraformの定義 ---


def test_terraform_has_no_data_sources_or_provisioners() -> None:
    for path in TF_DIR.glob("*.tf"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r'^data "', text, flags=re.MULTILINE), path.name
        assert "provisioner" not in text, path.name
        assert "module " not in text, path.name


def test_terraform_resources_stay_in_bronze_tracking() -> None:
    blocks = resource_blocks()
    assert blocks
    datasets = [b for b in blocks if b[0] == "google_bigquery_dataset"]
    assert [(k, n) for k, n, _ in datasets] == [("google_bigquery_dataset", "tracking")]
    for kind, name, body in blocks:
        assert kind in ALLOWED_TYPES, f"{kind}.{name}"
        assert re.search(r"^\s*project\s*=\s*var\.project_id$", body, flags=re.MULTILINE), name
        (dataset,) = re.findall(r"^\s*dataset_id\s*=\s*(\S+)$", body, flags=re.MULTILINE)
        expected = (
            "var.dataset_id"
            if kind == "google_bigquery_dataset"
            else "google_bigquery_dataset.tracking.dataset_id"
        )
        assert dataset == expected, f"{kind}.{name}"


def test_dataset_variable_only_accepts_bronze_tracking() -> None:
    text = (TF_DIR / "variables.tf").read_text(encoding="utf-8")
    assert f'condition     = var.dataset_id == "{WRITABLE_DATASET}"' in text
    for env in ("dev", "prd"):
        assert read_tfvars(env)["dataset_id"] == WRITABLE_DATASET


def test_view_and_function_sql_only_read() -> None:
    """ビューと関数の本文に、書き込みや定義の変更の文が無い。"""
    for path in (TF_DIR / "sql").iterdir():
        sql = re.sub(r"--.*", "", path.read_text(encoding="utf-8")).upper()
        found = re.findall(r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|TRUNCATE)\b", sql)
        assert not found, (path.name, found)


# --- 2. planの検査 ---


def change(
    address: str,
    actions: list[str],
    *,
    kind: str = "google_bigquery_table",
    mode: str = "managed",
    dataset: str = WRITABLE_DATASET,
    project: str = PROJECT,
    view: bool = False,
    before: bool = False,
) -> dict[str, Any]:
    state: dict[str, Any] = {"project": project, "dataset_id": dataset}
    if view:
        state["view"] = [{"query": "SELECT 1", "use_legacy_sql": False}]
    return {
        "address": address,
        "mode": mode,
        "type": kind,
        "change": {
            "actions": actions,
            "before": state if before or "delete" in actions else None,
            "after": None if actions == ["delete"] else state,
        },
    }


def plan_of(*changes: dict[str, Any]) -> dict[str, Any]:
    return {"resource_changes": list(changes), "errored": False}


DATASET = "google_bigquery_dataset"
ROUTINE = "google_bigquery_routine"


def test_plan_inside_bronze_tracking_is_ok() -> None:
    report = check_plan(
        plan_of(
            change("google_bigquery_dataset.tracking", ["create"], kind=DATASET),
            change("google_bigquery_table.satellite", ["create"]),
            change("google_bigquery_table.resources", ["no-op"], before=True),
            change("google_bigquery_table.landed_versions[0]", ["delete", "create"], view=True),
            change("google_bigquery_routine.classify[0]", ["create", "delete"], kind=ROUTINE),
        ),
        project=PROJECT,
    )
    assert report.ok, report.problems
    assert len(report.pending) == 4


@pytest.mark.parametrize(
    ("address", "actions", "options", "message"),
    [
        ("t.x", ["create"], {"dataset": "bronze"}, "bronze_trackingの外"),
        ("t.x", ["update"], {"dataset": "bronze", "before": True}, "bronze_trackingの外"),
        ("t.x", ["create"], {"project": "other"}, "プロジェクト"),
        ("t.x", ["delete"], {}, "削除"),
        ("t.x", ["delete", "create"], {}, "削除"),
        ("d.tracking", ["delete", "create"], {"kind": DATASET}, "削除"),
        ("i.x", ["create"], {"kind": "google_bigquery_dataset_iam_member"}, "扱いません"),
        ("j.x", ["create"], {"kind": "google_bigquery_job"}, "扱いません"),
        ("data.d.bronze", ["read"], {"mode": "data", "dataset": "bronze"}, "データソース"),
    ],
)
def test_plan_outside_bronze_tracking_is_stopped(
    address: str, actions: list[str], options: dict[str, Any], message: str
) -> None:
    bad = change(address, actions, **options)
    report = check_plan(
        plan_of(change("google_bigquery_table.satellite", ["create"]), bad), project=PROJECT
    )
    assert not report.ok
    assert any(message in p for p in report.problems), report.problems


def test_errored_plan_is_stopped() -> None:
    assert not check_plan({"resource_changes": [], "errored": True}, project=PROJECT).ok


# --- 3. planを検査してから適用する入口 ---


class FakeTerraform:
    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        return json.dumps(self.plan) if args[:2] == ["show", "-json"] else ""

    @property
    def applied(self) -> bool:
        return any(a[0] == "apply" for a in self.calls)


@pytest.fixture
def tf_dir(tmp_path: Path) -> Path:
    shutil.copytree(TF_DIR / "envs", tmp_path / "envs")
    return tmp_path


def run_guard(
    tf_dir: Path, terraform: FakeTerraform, command: str, answer: str = "dev"
) -> tuple[int, list[str]]:
    out: list[str] = []
    (tf_dir / "dev.tfplan").write_text("plan", encoding="utf-8")
    code = guard(command, "dev", run=terraform, tf_dir=tf_dir, ask=lambda _: answer, out=out.append)
    assert not (tf_dir / "dev.tfplan").exists(), "planのファイルを残さない"
    return code, out


def test_guard_selects_the_workspace_and_applies_the_checked_plan(tf_dir: Path) -> None:
    terraform = FakeTerraform(plan_of(change("google_bigquery_table.satellite", ["create"])))
    code, _ = run_guard(tf_dir, terraform, "apply")
    assert code == 0
    assert terraform.calls[1] == ["workspace", "select", "-or-create", "dev"]
    assert terraform.calls[2] == [
        "plan",
        "-input=false",
        "-var-file=envs/dev.tfvars",
        "-out=dev.tfplan",
    ]
    assert terraform.calls[-1] == ["apply", "-input=false", "dev.tfplan"]


def test_guard_plan_never_applies(tf_dir: Path) -> None:
    terraform = FakeTerraform(plan_of(change("google_bigquery_table.satellite", ["create"])))
    code, _ = run_guard(tf_dir, terraform, "plan")
    assert code == 0
    assert not terraform.applied


def test_guard_refuses_a_plan_outside_bronze_tracking(tf_dir: Path) -> None:
    terraform = FakeTerraform(
        plan_of(change("google_bigquery_table.parsed", ["update"], dataset="bronze", before=True))
    )
    code, out = run_guard(tf_dir, terraform, "apply")
    assert code == 1
    assert not terraform.applied
    assert "止めました" in out[-1]


def test_guard_needs_the_environment_typed(tf_dir: Path) -> None:
    terraform = FakeTerraform(plan_of(change("google_bigquery_table.satellite", ["create"])))
    code, _ = run_guard(tf_dir, terraform, "apply", answer="yes")
    assert code == 1
    assert not terraform.applied


def test_guard_refuses_tfvars_for_another_dataset(tf_dir: Path) -> None:
    path = tf_dir / "envs" / "dev.tfvars"
    path.write_text(
        path.read_text(encoding="utf-8").replace('"bronze_tracking"', '"bronze"'), encoding="utf-8"
    )
    terraform = FakeTerraform(plan_of())
    with pytest.raises(GuardError, match="dataset_id"):
        guard("plan", "dev", run=terraform, tf_dir=tf_dir, ask=lambda _: "dev", out=print)
    assert terraform.calls == []
