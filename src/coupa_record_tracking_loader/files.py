"""ファイルの置き換え。

計画ファイルとNDJSONは、一時ファイルに書いてから`os.replace`で置き換える。
途中でプロセスが止まっても、書きかけのファイルが本来の名前で残らない。

Windowsでは、ウイルス対策ソフトやエディターが置き換え先を開いていると、
`os.replace`が`PermissionError`になることがある。短い間隔で数回やり直す。
"""

import contextlib
import os
import uuid
from collections.abc import Iterable
from pathlib import Path

from coupa_record_tracking_loader.clock import Clock, SystemClock

REPLACE_ATTEMPTS = 6
REPLACE_INTERVAL_SECONDS = 0.5


def atomic_write_text(path: Path, text: str, *, clock: Clock | None = None) -> None:
    atomic_write_lines(path, [text], clock=clock)


def atomic_write_lines(path: Path, chunks: Iterable[str], *, clock: Clock | None = None) -> None:
    """`chunks`をつなげて`path`に書く。改行はLFのまま書く（`newline=""`）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as f:
            for chunk in chunks:
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        replace_with_retry(tmp, path, clock=clock)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def replace_with_retry(src: Path, dst: Path, *, clock: Clock | None = None) -> None:
    clock = clock or SystemClock()
    for attempt in range(1, REPLACE_ATTEMPTS + 1):
        try:
            os.replace(src, dst)
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS:
                raise
            clock.sleep(REPLACE_INTERVAL_SECONDS)
        else:
            return
