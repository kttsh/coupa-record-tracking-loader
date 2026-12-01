"""Ctrl+Cでの停止。

1回目のCtrl+Cではフラグを立てるだけにし、`run`はページの区切りで止まる。
それまでの行と`status = stopped`のロードの記録を書き込んでから終わる。
2回目のCtrl+Cでは待たずに止める（`KeyboardInterrupt`）。取得中の範囲は計画ファイルで
`fetching`のまま残り、次の`run`で同じ`load_cycle_id`のまま最初から取得し直す。

WindowsのコンソールでもCtrl+Cは`SIGINT`として届く。`taskkill /F`は捕まえられないが、
2回目のCtrl+Cと同じく`fetching`から再開できる。
"""

import logging
import signal
from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType
from typing import Protocol

log = logging.getLogger(__name__)


class StopSignal(Protocol):
    def requested(self) -> bool: ...


class StopRequest:
    def __init__(self) -> None:
        self._requested = False

    def requested(self) -> bool:
        return self._requested

    def request(self) -> None:
        self._requested = True

    @contextmanager
    def handle_sigint(self) -> Generator[None]:
        """この中にいる間、Ctrl+Cでフラグを立てる。抜けたら元の扱いに戻す。"""
        previous = signal.signal(signal.SIGINT, self._on_sigint)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)

    def _on_sigint(self, signum: int, frame: FrameType | None) -> None:
        if self._requested:
            raise KeyboardInterrupt
        self._requested = True
        log.warning(
            "止めます。ページの区切りで止まり、取得した行を書き込みます"
            "（すぐに止めるにはもう一度Ctrl+Cを押してください）",
            extra={"event": "stop_requested", "progress": True},
        )


class NeverStop:
    def requested(self) -> bool:
        return False
