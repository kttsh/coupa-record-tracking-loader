"""ログの出力先。

- ファイル: `logs/<開始日時>_<コマンド>.log`に、UTF-8のJSON Linesで書く。INFO以上をすべて書く
- コンソール: 範囲ごとの進捗（`extra={"progress": True}`）と、WARNING以上だけを出す

`httpx`と`google`などのライブラリのロガーはWARNING以上にする。要求の行（URLやヘッダー）や
トークンがログに出ないようにするためである。
"""

import json
import logging
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from coupa_record_tracking_loader.clock import Clock, SystemClock, utc_iso

LOGS_DIR = Path("logs")
QUIET_LOGGERS = ("httpx", "httpcore", "google", "urllib3", "requests")

_STANDARD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__.keys() | {"message", "asctime"}
)


class JsonLinesFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": utc_iso(_record_time(record)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and key != "progress":
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


class ConsoleFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or bool(getattr(record, "progress", False))


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        prefix = "" if record.levelno < logging.WARNING else f"{_LEVEL_NAMES[record.levelno]}: "
        return prefix + record.getMessage()


_LEVEL_NAMES = {
    logging.WARNING: "注意",
    logging.ERROR: "エラー",
    logging.CRITICAL: "エラー",
}


@contextmanager
def setup_logging(
    command: str,
    *,
    logs_dir: Path = LOGS_DIR,
    clock: Clock | None = None,
    console: TextIO | None = None,
) -> Generator[Path]:
    """この中にいる間、ログをファイルとコンソールに出す。ログのファイルの場所を返す。"""
    clock = clock or SystemClock()
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = clock.now().strftime("%Y%m%dT%H%M%SZ")
    path = logs_dir / f"{stamp}_{command}.log"

    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(JsonLinesFormatter())
    console_handler = logging.StreamHandler(console or sys.stderr)
    console_handler.setLevel(logging.INFO)
    console_handler.addFilter(ConsoleFilter())
    console_handler.setFormatter(ConsoleFormatter())

    root = logging.getLogger()
    previous_level = root.level
    quiet_levels = {name: logging.getLogger(name).level for name in QUIET_LOGGERS}
    root.setLevel(logging.INFO)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    try:
        yield path
    finally:
        root.removeHandler(file_handler)
        root.removeHandler(console_handler)
        file_handler.close()
        root.setLevel(previous_level)
        for name, level in quiet_levels.items():
            logging.getLogger(name).setLevel(level)


def _record_time(record: logging.LogRecord) -> datetime:
    # LogRecord.createdは、ログを作った時刻（time.time()の値）
    return datetime.fromtimestamp(record.created, UTC)
