"""Quota admission is a fresh decision for each call and monitoring interval."""

from dataclasses import dataclass
from time import time


@dataclass(frozen=True)
class Window:
    name: str
    used_percent: int
    minutes: int
    reset_at: int


@dataclass(frozen=True)
class Usage:
    observed_at: float
    windows: tuple[Window, ...]
    included_usage: bool | None


@dataclass(frozen=True)
class Budget:
    reserve: int = 20
    buffer: int = 5
    max_age: int = 60

    def __post_init__(self):
        if (any(type(n) is not int or n < 0 for n in (self.reserve, self.buffer, self.max_age))
                or self.reserve + self.buffer >= 100 or not self.max_age):
            raise ValueError("Invalid budget settings")

    def block_reason(self, usage: Usage | None, *, in_flight: int = 0,
                     now: float | None = None) -> str | None:
        now = time() if now is None else now
        if not usage or not usage.windows or usage.included_usage is not True:
            return "included usage unavailable or unconfirmed"
        if not 0 <= now - usage.observed_at < self.max_age:
            return "stale quota telemetry"
        if type(in_flight) is not int or not 0 <= in_flight <= 100:
            return "unknown in-flight usage"
        for w in usage.windows:
            if (any(type(n) is not int for n in (w.used_percent, w.minutes, w.reset_at))
                    or not 0 <= w.used_percent <= 100 or w.minutes <= 0 or w.reset_at <= now):
                return "invalid or expired quota window"
            if 100 - w.used_percent <= self.reserve + self.buffer + in_flight:
                return "quota reserve reached"
        return None
