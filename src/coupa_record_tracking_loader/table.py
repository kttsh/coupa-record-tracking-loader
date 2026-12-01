"""ターミナルに出す表の整形。全角の文字は幅2として数え、列をそろえる。"""

import unicodedata
from collections.abc import Sequence
from typing import Any


def text_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text)


def cell(value: Any) -> str:
    match value:
        case None:
            return "-"
        case bool():
            return "TRUE" if value else "FALSE"
        case int():
            return f"{value:,}"
        case float():
            return f"{value:,.1f}"
        case _:
            return str(value)


def format_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """数は右寄せ、それ以外は左寄せにする。"""
    texts = [[cell(v) for v in row] for row in rows]
    numeric = [
        all(
            (isinstance(row[i], int | float) and not isinstance(row[i], bool)) or row[i] is None
            for row in rows
        )
        and any(row[i] is not None for row in rows)
        for i in range(len(headers))
    ]
    widths = [
        max([text_width(h), *(text_width(row[i]) for row in texts)]) for i, h in enumerate(headers)
    ]

    def line(values: Sequence[str]) -> str:
        parts: list[str] = []
        for i, v in enumerate(values):
            pad = " " * (widths[i] - text_width(v))
            parts.append(pad + v if numeric[i] else v + pad)
        return "  ".join(parts).rstrip()

    rule = "  ".join("-" * w for w in widths)
    return "\n".join([line(headers), rule, *(line(row) for row in texts)])
