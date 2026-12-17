"""SQLiteに入ったRTSとロードの記録を、BigQueryに書き出す（`export`）。

取り込み（`run`）は別の環境でSQLiteに書く。ここではそのSQLiteを読み取り専用で開き、何も書かない。
書き出し先は`--target dev|prd`で選ぶ（`settings.read_export_settings`）。

漏れと二重を防ぐ仕組み

- 単位はロードの記録（`load_cycle_id`）。SQLiteにロードの記録がある範囲は、RTSの行がすべて
  入っている（`run`はRTSを先に、ロードの記録を後に書く）。ロードの記録がまだ無いRTSの行は
  書き出さず、数だけ知らせる（`upload`で記録を書いたあとの`export`で書き出される）
- BigQueryの`record_tracking_load_cycles`にすでにある`load_cycle_id`は書き出さない
- いくつかのロードを1つのバッチにまとめ、RTS、ロードの記録の順に、それぞれ1つのload jobで書く。
  BigQueryでもロードの記録があればRTSの行がすべてある、という約束を保つ
- バッチのjob ID（`rtsx_sat_{batch_id}`、`rtsx_cyc_{batch_id}`）はバッチのIDから決まる。
  バッチは、jobを投入する前に書き出し中のファイル（`data/export/<project>.<dataset>.pending.json`）に
  書く。途中で止まったら、次の`export`は同じバッチを同じjob IDで書き直す。`load_once`が二重を防ぐ
- 書き出し中のファイルが無いのに、RTSの行だけがBigQueryにあるロードがあれば、書き出さずに止める。
  ファイルを消したなど、想定の外のことが起きているので人が確かめる
- 同じ書き出し先への`export`を同時に2つ動かさない（ロックファイル）
"""

import contextlib
import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from google.api_core import exceptions as gexc
from google.cloud import bigquery

from coupa_record_tracking_loader.bq_writer import BigQueryClient, BigQuerySink
from coupa_record_tracking_loader.clock import Clock, SystemClock, parse_utc, utc_iso
from coupa_record_tracking_loader.files import atomic_write_lines, atomic_write_text
from coupa_record_tracking_loader.settings import BigQueryTarget, ExportSettings, ExportTarget
from coupa_record_tracking_loader.sink import SinkError, Table, load_once
from coupa_record_tracking_loader.stop import NeverStop, StopSignal

log = logging.getLogger(__name__)

EXPORT_DIR = Path("data") / "export"
DEFAULT_BATCH_ROWS = 200_000
"""1つのバッチ（load job）に入れるRTSの行の目安。1行は約300バイトで、60MBほどになる。
BigQueryのload jobは1テーブルにつき1日1,500回までなので、細かく分けすぎない。"""
BUSY_TIMEOUT_MS = 30_000
PENDING_VERSION = 1

BOOL_COLUMNS: dict[Table, frozenset[str]] = {
    Table.SATELLITE: frozenset(),
    Table.LOAD_CYCLES: frozenset({"completed"}),
}
"""SQLiteでは0と1で持ち、BigQueryではBOOLEANの列。"""


class ExportError(Exception):
    """書き出しを始められない、または続けられない。理由を利用者に見せる。"""


# --- SQLite（読むだけ） ---


@dataclass(slots=True, frozen=True, kw_only=True)
class LocalCycle:
    load_cycle_id: str
    started_at: datetime
    finished_at: datetime
    rts_rows: int


class LocalStore:
    """取り込みのSQLiteを読み取り専用で開く。スキーマも当てない。"""

    def __init__(self, path: Path) -> None:
        if not path.exists():
            raise ExportError(f"SQLiteのファイルがありません: {path}")
        self.path = path
        # mode=roで開くと、取り込みの実行中でも書き込みの邪魔をしない（WALなので読める）
        self._conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")

    def close(self) -> None:
        self._conn.close()

    def cycles(self) -> list[LocalCycle]:
        try:
            rows = self._conn.execute(
                "SELECT c.load_cycle_id, c.started_at, c.finished_at,"
                " (SELECT COUNT(*) FROM record_tracking_satellite AS s"
                "   WHERE s.load_cycle_id = c.load_cycle_id)"
                " FROM record_tracking_load_cycles AS c"
                " ORDER BY c.started_at, c.load_cycle_id"
            ).fetchall()
        except sqlite3.Error as e:
            raise ExportError(f"SQLiteを読めません（{self.path}）: {e}") from e
        return [
            LocalCycle(
                load_cycle_id=cycle_id,
                started_at=parse_utc(started),
                finished_at=parse_utc(finished),
                rts_rows=count,
            )
            for cycle_id, started, finished, count in rows
        ]

    def orphan_rts_rows(self) -> int:
        """ロードの記録がまだ無いRTSの行の数。"""
        (count,) = self._conn.execute(
            "SELECT COUNT(*) FROM record_tracking_satellite AS s WHERE NOT EXISTS ("
            " SELECT 1 FROM record_tracking_load_cycles AS c"
            " WHERE c.load_cycle_id = s.load_cycle_id)"
        ).fetchone()
        return int(count)

    def rows(self, table: Table, load_cycle_ids: Iterable[str]) -> Iterator[dict[str, Any]]:
        """BigQueryのNDJSONの行にして返す。列はSQLiteのテーブルの列（DDLと同じ）。"""
        bools = BOOL_COLUMNS[table]
        for cycle_id in load_cycle_ids:
            cur = self._conn.execute(
                f"SELECT * FROM {table} WHERE load_cycle_id = ? ORDER BY rowid", (cycle_id,)
            )
            columns = [d[0] for d in cur.description]
            for values in cur:
                row = dict(zip(columns, values, strict=True))
                for name in bools:
                    if row[name] is not None:
                        row[name] = bool(row[name])
                yield row


# --- BigQuery ---


def make_target_client(target: BigQueryTarget) -> BigQueryClient:
    """資格情報は`BQ_<TARGET>_CREDENTIALS`、無ければ`GOOGLE_APPLICATION_CREDENTIALS`から読む。"""
    if target.credentials is not None:
        client = bigquery.Client.from_service_account_json(  # pyright: ignore[reportUnknownMemberType]
            str(target.credentials), project=target.job_project, location=target.location
        )
    else:
        client = bigquery.Client(project=target.job_project, location=target.location)
    return cast(BigQueryClient, client)


class Destination:
    """書き出し先の状態を問い合わせる。"""

    def __init__(self, client: BigQueryClient, target: BigQueryTarget) -> None:
        self.client = client
        self.target = target

    def table_id(self, table: Table) -> str:
        return f"{self.target.destination}.{table}"

    def loaded_cycle_ids(self, cycles: Sequence[LocalCycle]) -> set[str]:
        """`record_tracking_load_cycles`にすでにある`load_cycle_id`。"""
        if not cycles:
            return set()
        sql = (
            f"SELECT DISTINCT load_cycle_id FROM `{self.table_id(Table.LOAD_CYCLES)}`"
            " WHERE started_at BETWEEN @lo AND @hi AND load_cycle_id IN UNNEST(@ids)"
        )
        return self._ids(
            sql,
            [c.load_cycle_id for c in cycles],
            min(c.started_at for c in cycles),
            max(c.started_at for c in cycles),
        )

    def cycles_with_rts(self, cycles: Sequence[LocalCycle]) -> set[str]:
        """RTSに行がある`load_cycle_id`。パーティションで絞るため、前後1日を見る。"""
        if not cycles:
            return set()
        sql = (
            f"SELECT DISTINCT load_cycle_id FROM `{self.table_id(Table.SATELLITE)}`"
            " WHERE load_datetime >= TIMESTAMP_SUB(@lo, INTERVAL 1 DAY)"
            " AND load_datetime < TIMESTAMP_ADD(@hi, INTERVAL 1 DAY)"
            " AND load_cycle_id IN UNNEST(@ids)"
        )
        return self._ids(
            sql,
            [c.load_cycle_id for c in cycles],
            min(c.started_at for c in cycles),
            max(c.finished_at for c in cycles),
        )

    def _ids(self, sql: str, ids: list[str], lo: datetime, hi: datetime) -> set[str]:
        config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ArrayQueryParameter("ids", "STRING", ids),
                bigquery.ScalarQueryParameter("lo", "TIMESTAMP", lo),
                bigquery.ScalarQueryParameter("hi", "TIMESTAMP", hi),
            ]
        )
        try:
            result = self.client.query(sql, job_config=config).result()
        except gexc.GoogleAPIError as e:
            raise SinkError(f"書き出し先を問い合わせられません: {e}") from e
        return {str(row["load_cycle_id"]) for row in cast(Iterable[Any], result)}


# --- バッチ ---


@dataclass(slots=True, frozen=True, kw_only=True)
class Batch:
    batch_id: str
    destination: str
    load_cycle_ids: tuple[str, ...]
    rts_rows: int
    created_at: str

    @property
    def rts_job_id(self) -> str:
        return f"rtsx_sat_{self.batch_id}"

    @property
    def cycle_job_id(self) -> str:
        return f"rtsx_cyc_{self.batch_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": PENDING_VERSION,
            "batch_id": self.batch_id,
            "destination": self.destination,
            "load_cycle_ids": list(self.load_cycle_ids),
            "rts_rows": self.rts_rows,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Batch:
        if raw.get("version") != PENDING_VERSION:
            raise ExportError(f"書き出し中のファイルの版が違います: {raw.get('version')}")
        return cls(
            batch_id=str(raw["batch_id"]),
            destination=str(raw["destination"]),
            load_cycle_ids=tuple(str(i) for i in raw["load_cycle_ids"]),
            rts_rows=int(raw["rts_rows"]),
            created_at=str(raw["created_at"]),
        )


def split_batches(cycles: Sequence[LocalCycle], batch_rows: int) -> list[list[LocalCycle]]:
    """RTSの行が`batch_rows`を超えないように分ける。1つのロードが超えるときは、それだけで1つにする。"""
    batches: list[list[LocalCycle]] = []
    current: list[LocalCycle] = []
    rows = 0
    for cycle in cycles:
        if current and rows + cycle.rts_rows > batch_rows:
            batches.append(current)
            current, rows = [], 0
        current.append(cycle)
        rows += cycle.rts_rows
    if current:
        batches.append(current)
    return batches


@dataclass(slots=True, kw_only=True)
class ExportSummary:
    destination: str
    local_cycles: int = 0
    already_loaded: int = 0
    batches: int = 0
    cycles: int = 0
    rts_rows: int = 0
    orphan_rts_rows: int = 0
    resumed_batch: str | None = None
    planned_batches: list[int] = field(default_factory=list[int])
    """dry runで、書き出すはずだったバッチごとのRTSの行数。"""
    stopped: bool = False


class Exporter:
    def __init__(
        self,
        store: LocalStore,
        client: BigQueryClient,
        target: BigQueryTarget,
        *,
        export_dir: Path = EXPORT_DIR,
        clock: Clock | None = None,
        stop: StopSignal | None = None,
        batch_rows: int = DEFAULT_BATCH_ROWS,
    ) -> None:
        self.store = store
        self.target = target
        self.destination = Destination(client, target)
        self.sink = BigQuerySink(
            client, project=target.project, dataset=target.dataset, location=target.location
        )
        self.export_dir = export_dir
        self.clock = clock or SystemClock()
        self.stop = stop or NeverStop()
        self.batch_rows = batch_rows

    @property
    def pending_path(self) -> Path:
        return self.export_dir / f"{self.target.destination}.pending.json"

    @property
    def lock_path(self) -> Path:
        return self.export_dir / f"{self.target.destination}.lock"

    def run(self, *, dry_run: bool = False) -> ExportSummary:
        summary = ExportSummary(destination=self.target.destination)
        if dry_run:
            self._run(summary, dry_run=True)
        else:
            with self._lock():
                self._run(summary, dry_run=False)
        return summary

    def _run(self, summary: ExportSummary, *, dry_run: bool) -> None:
        pending = self._read_pending()
        if pending is not None:
            summary.resumed_batch = pending.batch_id
            if not dry_run:
                log.warning(
                    "前の書き出しが途中で止まっていました。同じバッチ（%s）を書き直します",
                    pending.batch_id,
                    extra={"event": "export_resume", "batch_id": pending.batch_id},
                )
                self._write(pending, summary)

        cycles = self.store.cycles()
        summary.local_cycles = len(cycles)
        summary.orphan_rts_rows = self.store.orphan_rts_rows()
        loaded = self.destination.loaded_cycle_ids(cycles)
        summary.already_loaded = len(loaded)
        # dry runでは書き直していないので、書き出し中のバッチのロードを、書き出すものに数えない
        in_pending: set[str] = set()
        if pending is not None and dry_run:
            in_pending = set(pending.load_cycle_ids)
        todo = [
            c for c in cycles if c.load_cycle_id not in loaded and c.load_cycle_id not in in_pending
        ]

        stray = self.destination.cycles_with_rts(todo)
        if stray:
            raise ExportError(
                f"BigQueryにRTSの行だけがあり、ロードの記録が無いロードが{len(stray)}個あります"
                f"（例: {sorted(stray)[0]}）。書き出し中のファイル（{self.pending_path}）を"
                "消していないか確かめてください。二重に書かないよう、書き出しを止めます"
            )

        chunks = split_batches(todo, self.batch_rows)
        if dry_run:
            summary.planned_batches = [sum(c.rts_rows for c in chunk) for chunk in chunks]
            return
        for chunk in chunks:
            if self.stop.requested():
                summary.stopped = True
                return
            batch = Batch(
                batch_id=str(uuid.uuid7()),
                destination=self.target.destination,
                load_cycle_ids=tuple(c.load_cycle_id for c in chunk),
                rts_rows=sum(c.rts_rows for c in chunk),
                created_at=utc_iso(self.clock.now()),
            )
            # jobを投入する前に書く。途中で止まっても、次は同じjob IDで書き直せる
            atomic_write_text(
                self.pending_path,
                json.dumps(batch.to_dict(), ensure_ascii=False, indent=1) + "\n",
                clock=self.clock,
            )
            self._write(batch, summary)

    def _write(self, batch: Batch, summary: ExportSummary) -> None:
        if batch.destination != self.target.destination:
            raise ExportError(
                f"書き出し中のバッチの書き出し先（{batch.destination}）が、"
                f"今の書き出し先（{self.target.destination}）と違います"
            )
        rts_path = self.export_dir / f"{batch.batch_id}.rts.ndjson"
        cycle_path = self.export_dir / f"{batch.batch_id}.cycle.ndjson"
        written = _write_ndjson(
            rts_path, self.store.rows(Table.SATELLITE, batch.load_cycle_ids), self.clock
        )
        if written != batch.rts_rows:
            raise ExportError(
                f"バッチ {batch.batch_id}: SQLiteのRTSの行数（{written}）が、"
                f"バッチを作ったときの数（{batch.rts_rows}）と合いません"
            )
        cycles = _write_ndjson(
            cycle_path, self.store.rows(Table.LOAD_CYCLES, batch.load_cycle_ids), self.clock
        )
        if cycles != len(batch.load_cycle_ids):
            raise ExportError(
                f"バッチ {batch.batch_id}: SQLiteのロードの記録が{cycles}行しかありません"
                f"（{len(batch.load_cycle_ids)}行のはず）"
            )

        if batch.rts_rows > 0:
            outcome = load_once(
                self.sink,
                table=Table.SATELLITE,
                ndjson_path=rts_path,
                base_job_id=batch.rts_job_id,
            )
            if outcome.rows is not None and outcome.rows != batch.rts_rows:
                raise SinkError(
                    f"RTSに書いた行数（{outcome.rows}）がバッチの行数（{batch.rts_rows}）と"
                    f"合いません（job {outcome.job_id}）"
                )
        load_once(
            self.sink,
            table=Table.LOAD_CYCLES,
            ndjson_path=cycle_path,
            base_job_id=batch.cycle_job_id,
        )

        with contextlib.suppress(FileNotFoundError):
            self.pending_path.unlink()
        for path in (rts_path, cycle_path):
            with contextlib.suppress(OSError):
                path.unlink()
        summary.batches += 1
        summary.cycles += len(batch.load_cycle_ids)
        summary.rts_rows += batch.rts_rows
        log.info(
            "バッチ %s: ロード%d個、RTS %d行を書き出しました",
            batch.batch_id,
            len(batch.load_cycle_ids),
            batch.rts_rows,
            extra={
                "event": "export_batch",
                "batch_id": batch.batch_id,
                "cycles": len(batch.load_cycle_ids),
                "rts_rows": batch.rts_rows,
                "progress": True,
            },
        )

    def _read_pending(self) -> Batch | None:
        try:
            text = self.pending_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return Batch.from_dict(cast(dict[str, Any], json.loads(text)))
        except (ValueError, KeyError, TypeError) as e:
            raise ExportError(
                f"書き出し中のファイルを読めません（{self.pending_path}）: {e}"
            ) from e

    @contextmanager
    def _lock(self) -> Generator[None]:
        self.export_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ExportError(
                f"同じ書き出し先へのexportが動いています（{self.lock_path}）。"
                "動いていないなら、このファイルを消してから実行してください"
            ) from None
        try:
            os.write(fd, f"pid={os.getpid()} started_at={utc_iso(self.clock.now())}\n".encode())
            os.close(fd)
            yield
        finally:
            with contextlib.suppress(FileNotFoundError):
                self.lock_path.unlink()


def _write_ndjson(path: Path, rows: Iterable[dict[str, Any]], clock: Clock) -> int:
    count = 0

    def lines() -> Iterator[str]:
        nonlocal count
        for row in rows:
            count += 1
            yield json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"

    atomic_write_lines(path, lines(), clock=clock)
    return count


# --- コマンドの本体 ---


def run_export(
    settings: ExportSettings,
    *,
    dry_run: bool,
    assume_yes: bool,
    batch_rows: int = DEFAULT_BATCH_ROWS,
    client: BigQueryClient | None = None,
    export_dir: Path = EXPORT_DIR,
    stop: StopSignal | None = None,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> ExportSummary | None:
    """書き出す。本番（prd）に書くときは、書き出し先を入力して確かめる。やめたらNone。"""
    target = settings.target
    out(f"書き出し元: {settings.sqlite_path}")
    out(f"書き出し先: {target.destination}（{target.name}、ロケーション {target.location}）")
    if target.name is ExportTarget.PRD and not dry_run and not assume_yes:
        answer = ask(f"本番に書き込みます。確かめるため、{target.project}と入力してください: ")
        if answer.strip() != target.project:
            out("書き出しませんでした。")
            return None

    store = LocalStore(settings.sqlite_path)
    owned = client is None
    client = client or make_target_client(target)
    try:
        exporter = Exporter(
            store, client, target, export_dir=export_dir, stop=stop, batch_rows=batch_rows
        )
        summary = exporter.run(dry_run=dry_run)
    finally:
        store.close()
        if owned:
            client.close()
    out(format_summary(summary, dry_run=dry_run))
    return summary


def format_summary(summary: ExportSummary, *, dry_run: bool) -> str:
    lines = [
        f"SQLiteのロードの記録: {summary.local_cycles}",
        f"書き出し先にすでにあるもの: {summary.already_loaded}",
    ]
    if summary.resumed_batch is not None:
        verb = "書き直すバッチ" if dry_run else "書き直したバッチ"
        lines.append(f"{verb}: {summary.resumed_batch}")
    if dry_run:
        total = sum(summary.planned_batches)
        lines.append(
            f"書き出すもの: バッチ {len(summary.planned_batches)}、RTS {total}行"
            "（dry run。書いていません）"
        )
    else:
        lines.append(
            f"書き出したもの: バッチ {summary.batches}、ロード {summary.cycles}、"
            f"RTS {summary.rts_rows}行"
        )
    if summary.orphan_rts_rows:
        lines.append(
            f"ロードの記録がまだ無いRTSの行: {summary.orphan_rts_rows}（書き出していません。"
            "取り込み側でrunかuploadを終えてから、もう一度exportしてください）"
        )
    if summary.stopped:
        lines.append("Ctrl+Cで止めました。もう一度exportを実行すると続きから書き出します。")
    return "\n".join(lines)
