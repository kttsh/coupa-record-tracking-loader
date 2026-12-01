"""時刻と待ち。

取得の部品は、時刻と待ちをこの`Clock`で受け取る。テストでは`FakeClock`を渡し、
トークンの取得後の5秒、バックオフ、20時間でのトークンの更新を、実際には待たずに試す。
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def monotonic(self) -> float:
        """経過時間を測るための時刻（秒）。"""
        ...

    def now(self) -> datetime:
        """現在の日時（UTC）。"""
        ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class FakeClock:
    """`sleep`で時刻を進めるだけの時計。待った秒数は`sleeps`に残す。"""

    def __init__(self, start: datetime | None = None) -> None:
        self._start = start or datetime(2026, 12, 1, 3, 0, 0, tzinfo=UTC)
        self._elapsed = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self._elapsed

    def now(self) -> datetime:
        return self._start + timedelta(seconds=self._elapsed)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        if seconds > 0:
            self._elapsed += seconds


def utc_iso(value: datetime) -> str:
    """UTCのISO 8601で書く。

    マイクロ秒まで常に書き、文字列の並びが時刻の並びと一致するようにする。
    """
    if value.tzinfo is None:
        raise ValueError(f"タイムゾーンの無い日時はUTCに直せません: {value}")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    """タイムゾーン付きのISO 8601を読み、UTCに直す。タイムゾーンが無ければValueError。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"タイムゾーンがありません: {value}")
    return parsed.astimezone(UTC)
