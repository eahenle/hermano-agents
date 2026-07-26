"""Clock boundaries used by the deterministic kernel."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol


def require_utc(value: datetime, field_name: str = "timestamp") -> datetime:
    """Return *value* if it is timezone-aware UTC, otherwise raise."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must be timezone-aware UTC")
    return value


class Clock(Protocol):
    """Wall clock interface. Durable timestamps always come from UTC time."""

    def now(self) -> datetime:
        """Return the current timezone-aware UTC time."""


class SystemClock:
    """Production wall clock."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


@dataclass
class FakeClock:
    """Explicitly advanced clock for deterministic simulation and replay tests."""

    current: datetime

    def __post_init__(self) -> None:
        require_utc(self.current, "current")

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("fake clock cannot move backwards")
        self.current += delta
        return self.current

    def set(self, value: datetime) -> None:
        require_utc(value, "value")
        if value < self.current:
            raise ValueError("fake clock cannot move backwards")
        self.current = value
