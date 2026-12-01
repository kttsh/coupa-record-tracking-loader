"""計画ファイル（`plans/<計画ID>.json`）の読み書き。

計画ファイルは、範囲ごとに試行（attempt）の一覧を持つ。`failed`や`stopped`で終わった範囲の続きは、
同じ範囲の新しい試行として記録する。試行の状態は次のように移る（計画9.4節）。

    pending → fetching → fetched → rts_loaded → done

| 状態 | 意味 | `run`を再実行したときの扱い |
| --- | --- | --- |
| `pending` | 未着手 | 取得を始める |
| `fetching` | 取得中にプロセスが止まった | 同じ`load_cycle_id`で、試行の`id_from`から取得し直す |
| `fetched` | NDJSONを書いたが、RTSへの書き込みが終わっていない | 取得し直さず、NDJSONを書き込む |
| `rts_loaded` | RTSに書いたが、ロードの記録が終わっていない | ロードの記録だけを書き込む |
| `done` | ロードの記録まで書いた | `failed`か`stopped`なら`last_id + 1`から新しい試行を作る |

`load_cycle_id`は、その試行のロードの記録を書き終えるまで変えない。job IDが`load_cycle_id`から
決まるので、変えると二重書き込みの防止が効かなくなるためである。

正はロードの記録（書き込み先）で、計画ファイルは「次にどこから取得するか」を決めるためだけに使う。
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from coupa_record_tracking_loader.clock import Clock, parse_utc, utc_iso
from coupa_record_tracking_loader.files import atomic_write_text
from coupa_record_tracking_loader.resources import ResourceConfig

FORMAT_VERSION = 1
PLANS_DIR = Path("plans")


class PlanFileError(ValueError):
    pass


class AttemptState(StrEnum):
    PENDING = "pending"
    FETCHING = "fetching"
    FETCHED = "fetched"
    RTS_LOADED = "rts_loaded"
    DONE = "done"


class LoadStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"


def rts_job_id(load_cycle_id: str) -> str:
    return f"rts_sat_{load_cycle_id}"


def cycle_job_id(load_cycle_id: str) -> str:
    return f"rts_cyc_{load_cycle_id}"


@dataclass(slots=True, kw_only=True)
class Attempt:
    id_from: int
    """この試行の下限（含む）。続きの試行では、前の試行の`last_id + 1`。"""
    state: AttemptState = AttemptState.PENDING
    load_cycle_id: str | None = None
    status: LoadStatus | None = None
    completed: bool | None = None
    last_id: int | None = None
    pages: int = 0
    records: int = 0
    fetch_seconds: float = 0.0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_message: str | None = None
    rts_job_id: str | None = None
    """RTSへの書き込みに使ったjob ID。前のjobが失敗していたら`_r1`のように番号が付く。"""
    cycle_job_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "load_cycle_id": self.load_cycle_id,
            "id_from": self.id_from,
            "state": self.state.value,
            "status": None if self.status is None else self.status.value,
            "completed": self.completed,
            "last_id": self.last_id,
            "pages": self.pages,
            "records": self.records,
            "fetch_seconds": round(self.fetch_seconds, 3),
            "started_at": None if self.started_at is None else utc_iso(self.started_at),
            "finished_at": None if self.finished_at is None else utc_iso(self.finished_at),
            "error_message": self.error_message,
            "rts_job_id": self.rts_job_id,
            "cycle_job_id": self.cycle_job_id,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Attempt:
        status = raw.get("status")
        started_at = raw.get("started_at")
        finished_at = raw.get("finished_at")
        return cls(
            id_from=int(raw["id_from"]),
            state=AttemptState(raw["state"]),
            load_cycle_id=raw.get("load_cycle_id"),
            status=None if status is None else LoadStatus(status),
            completed=raw.get("completed"),
            last_id=raw.get("last_id"),
            pages=int(raw.get("pages", 0)),
            records=int(raw.get("records", 0)),
            fetch_seconds=float(raw.get("fetch_seconds", 0.0)),
            started_at=None if started_at is None else parse_utc(started_at),
            finished_at=None if finished_at is None else parse_utc(finished_at),
            error_message=raw.get("error_message"),
            rts_job_id=raw.get("rts_job_id"),
            cycle_job_id=raw.get("cycle_job_id"),
        )


@dataclass(slots=True, kw_only=True)
class PlanRange:
    resource: str
    id_from: int
    id_to: int
    attempts: list[Attempt] = field(default_factory=list[Attempt])

    @property
    def current(self) -> Attempt:
        return self.attempts[-1]

    @property
    def finished(self) -> bool:
        """これ以上取得しなくてよいか。

        最後の試行が`succeeded`か、`failed`・`stopped`でも`id_to`まで取得し終えていれば終わり。
        """
        att = self.current
        if att.state is not AttemptState.DONE:
            return False
        if att.status is LoadStatus.SUCCEEDED:
            return True
        return att.last_id is not None and att.last_id >= self.id_to

    def next_id_from(self) -> int:
        """最後の試行の続きの下限。何も取得できていなければ、その試行と同じ下限から。"""
        att = self.current
        return att.id_from if att.last_id is None else att.last_id + 1

    def add_attempt(self) -> Attempt:
        if self.attempts and self.current.state is not AttemptState.DONE:
            raise PlanFileError(
                f"{self.resource} {self.id_from}〜{self.id_to}: 前の試行が終わっていません"
            )
        att = Attempt(id_from=self.next_id_from() if self.attempts else self.id_from)
        self.attempts.append(att)
        return att

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource": self.resource,
            "id_from": self.id_from,
            "id_to": self.id_to,
            "attempts": [a.to_dict() for a in self.attempts],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlanRange:
        return cls(
            resource=raw["resource"],
            id_from=int(raw["id_from"]),
            id_to=int(raw["id_to"]),
            attempts=[Attempt.from_dict(a) for a in raw.get("attempts", [])],
        )


@dataclass(slots=True, kw_only=True)
class Plan:
    plan_id: str
    created_at: datetime
    code_version: str
    source_instance_id: str
    resources: dict[str, ResourceConfig]
    ranges: list[PlanRange]

    def to_dict(self) -> dict[str, Any]:
        return {
            "format_version": FORMAT_VERSION,
            "plan_id": self.plan_id,
            "created_at": utc_iso(self.created_at),
            "code_version": self.code_version,
            "source_instance_id": self.source_instance_id,
            "resources": {name: r.to_dict() for name, r in self.resources.items()},
            "ranges": [r.to_dict() for r in self.ranges],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Plan:
        version = raw.get("format_version")
        if version != FORMAT_VERSION:
            raise PlanFileError(
                f"計画ファイルの形式の版が違います: {version}（{FORMAT_VERSION}を読めます）"
            )
        plan = cls(
            plan_id=raw["plan_id"],
            created_at=parse_utc(raw["created_at"]),
            code_version=raw["code_version"],
            source_instance_id=raw["source_instance_id"],
            resources={name: ResourceConfig.from_dict(r) for name, r in raw["resources"].items()},
            ranges=[PlanRange.from_dict(r) for r in raw["ranges"]],
        )
        for rng in plan.ranges:
            if rng.resource not in plan.resources:
                raise PlanFileError(f"範囲のリソースの設定がありません: {rng.resource}")
            if not rng.attempts:
                raise PlanFileError(f"{rng.resource} {rng.id_from}〜{rng.id_to}: 試行がありません")
        return plan


class PlanFile:
    """計画と、その置き場所。書き換えるたびに`save`する。"""

    def __init__(self, path: Path, plan: Plan, *, clock: Clock | None = None) -> None:
        self.path = path
        self.plan = plan
        self._clock = clock

    @classmethod
    def load(cls, path: Path, *, clock: Clock | None = None) -> PlanFile:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except OSError as e:
            raise PlanFileError(f"計画ファイルを読めません: {path}: {e}") from e
        except json.JSONDecodeError as e:
            raise PlanFileError(f"計画ファイルがJSONとして正しくありません: {path}: {e}") from e
        try:
            plan = Plan.from_dict(raw)
        except (KeyError, TypeError, ValueError) as e:
            if isinstance(e, PlanFileError):
                raise
            raise PlanFileError(f"計画ファイルの中身が正しくありません: {path}: {e!r}") from e
        return cls(path, plan, clock=clock)

    def save(self) -> None:
        text = json.dumps(self.plan.to_dict(), ensure_ascii=False, indent=2) + "\n"
        atomic_write_text(self.path, text, clock=self._clock)


def plan_path(plan_id: str, plans_dir: Path = PLANS_DIR) -> Path:
    return plans_dir / f"{plan_id}.json"
