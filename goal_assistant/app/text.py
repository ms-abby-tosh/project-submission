"""Small formatting helpers shared by every screen."""

from datetime import date


def fmt_minutes(minutes: int) -> str:
    """95 -> '1 h 35 min', 240 -> '4 h', 30 -> '30 min'."""
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours} h {mins} min"
    if hours:
        return f"{hours} h"
    return f"{mins} min"


def fmt_day(iso_date: str) -> str:
    """'2026-11-17' -> 'Tuesday, 17 November'."""
    return date.fromisoformat(iso_date).strftime("%A, %d %B")


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"
