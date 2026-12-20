"""
CO2 and humidity limits per valve.

The Connectivity Board offers no CO2 or humidity setpoint, so Home Assistant
watches the valve's reading and requests a manual level when it stays above
the limit.

Only the timed MAN levels are used. They fall back to AUTO on the box itself
after about 15 minutes, so a valve never stays open when Home Assistant stops.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import DucoBoxNode

LIMIT_LEVELS = ["MAN1", "MAN2", "MAN3"]
DEFAULT_LEVEL = "MAN3"
# Seconds CO2 must stay above the limit. Ignores someone breathing on a sensor.
CONFIRM_SECONDS = 120
# Seconds to wait for a request to show up in the node's state.
SETTLE_SECONDS = 120
# A level that ends more than this many seconds early was ended by a person.
EARLY_END_SECONDS = 60
# Leave these writes of the board's daily budget for manual control.
RESERVED_WRITES = 50


@dataclass(frozen=True)
class LimitKind:
    """A reading that can be limited, with the range a user may choose."""

    key: str
    unit: str
    default: int
    minimum: int
    maximum: int
    step: int
    # Keep going until the reading is this far below the limit.
    hysteresis: int
    reading: Callable[[DucoBoxNode], float | None]


CO2 = LimitKind(
    key="co2",
    unit="ppm",
    default=800,
    minimum=450,
    maximum=2000,
    step=10,
    hysteresis=75,
    reading=lambda node: node.co2,
)
HUMIDITY = LimitKind(
    key="humidity",
    unit="%",
    default=80,
    minimum=40,
    maximum=95,
    step=1,
    hysteresis=5,
    reading=lambda node: node.rh,
)
LIMIT_KINDS = (CO2, HUMIDITY)


@dataclass
class LimitController:
    """Decide when one valve needs a higher level. Free of I/O, for testing."""

    enabled: bool = False
    limit: int = CO2.default
    level: str = DEFAULT_LEVEL
    hysteresis: int = CO2.hysteresis

    _requested: str | None = None
    _requested_at: float = 0.0
    _expected_end: float | None = None
    _above_since: float | None = None
    _paused: bool = False

    @property
    def active(self) -> bool:
        """Return whether the current level was requested by this controller."""
        return self._requested is not None

    @property
    def requested(self) -> str | None:
        """Return the level this controller requested, if one is running."""
        return self._requested

    def stop(self) -> None:
        """Forget the current request."""
        self._requested = None
        self._expected_end = None
        self._above_since = None

    def set_enabled(self, *, enabled: bool) -> None:
        """Turn control on or off, starting from a clean state."""
        self.enabled = enabled
        self._paused = False
        self.stop()

    def decide(
        self,
        state: str | None,
        remaining: int | None,
        value: float | None,
        now: float,
    ) -> str | None:
        """Return the ventilation state to request now, or None."""
        if not self.enabled or state is None or value is None:
            self._above_since = None
            return None

        recovered = value <= self.limit - self.hysteresis
        if recovered:
            self._paused = False

        if self._requested is not None:
            return self._decide_active(state, remaining, now, recovered=recovered)

        # Any state other than AUTO was chosen by a person: leave it alone.
        if state != "AUTO" or self._paused or value <= self.limit:
            self._above_since = None
            return None
        if self._above_since is None:
            self._above_since = now
        if now - self._above_since < CONFIRM_SECONDS:
            return None
        return self._request(now)

    def _decide_active(
        self, state: str, remaining: int | None, now: float, *, recovered: bool
    ) -> str | None:
        """Follow a level requested earlier until it ends."""
        if state == self._requested:
            if remaining:
                self._expected_end = now + remaining
            return None
        if state != "AUTO":
            # Someone picked another level; hand over control.
            self.stop()
            return None
        if self._expected_end is None:
            # The request has not become visible yet, or it was lost.
            if now - self._requested_at < SETTLE_SECONDS:
                return None
        elif now < self._expected_end - EARLY_END_SECONDS:
            # Someone set the valve back to AUTO; respect that until it recovers.
            self.stop()
            self._paused = not recovered
            return None
        if recovered:
            self.stop()
            return None
        return self._request(now)

    def _request(self, now: float) -> str:
        """Register and return a request for the configured level."""
        self._requested = self.level
        self._requested_at = now
        self._expected_end = None
        self._above_since = None
        return self.level


CONTROLLED_BY_BOX = "box"
CONTROLLED_BY_MANUAL = "manual"
CONTROLLED_BY_OPTIONS = [
    CONTROLLED_BY_BOX,
    *(f"automation_{kind.key}" for kind in LIMIT_KINDS),
    CONTROLLED_BY_MANUAL,
]


def controlled_by(
    state: str | None, requests: list[tuple[LimitKind, str | None]]
) -> str | None:
    """
    Tell who chose the current ventilation state.

    The box reports a level set by this integration and one set with a button
    the same way, so the requests of the valve's controllers decide.
    """
    if state is None or state == "-":
        return None
    for kind, requested in requests:
        if requested is not None and requested == state:
            return f"automation_{kind.key}"
    # AUTO, and the short-lived AUT1-AUT3 the box reports on its way back.
    if state.startswith("AUT"):
        return CONTROLLED_BY_BOX
    return CONTROLLED_BY_MANUAL
