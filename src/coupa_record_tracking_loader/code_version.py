"""ロードの記録の`code_version`。

`git rev-parse --short HEAD`に、コミットしていない変更があれば`-dirty`を付ける。
`git`が無い環境やリポジトリの外では`unknown`とする。
"""

import subprocess
from pathlib import Path

UNKNOWN = "unknown"
_PACKAGE_DIR = Path(__file__).resolve().parent


def code_version(cwd: Path = _PACKAGE_DIR) -> str:
    try:
        sha = _git(cwd, "rev-parse", "--short", "HEAD")
        dirty = _git(cwd, "status", "--porcelain")
    except OSError, subprocess.SubprocessError:
        return UNKNOWN
    if not sha:
        return UNKNOWN
    return f"{sha}-dirty" if dirty else sha


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=True,
    )
    return result.stdout.strip()
