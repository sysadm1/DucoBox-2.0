"""
CO2 limit per valve.

The Connectivity Board offers no CO2 setpoint, so Home Assistant watches the
valve's CO2 reading and requests a manual level when it stays above the limit.

Only the timed MAN levels are used. They fall back to AUTO on the box itself
after about 15 minutes, so a valve never stays open when Home Assistant stops.
"""

from __future__ import annotations

from dataclasses import dataclass

CO2_LEVELS = ["MAN1", "MAN2", "MAN3"]
DEFAULT_LEVEL = "MAN3"
DEFAULT_LIMIT = 800
MIN_LIMIT = 450
MAX_LIMIT = 2000
LIMIT_STEP = 10

# Keep going until CO2 is this far below the limit, to avoid switching often.
HYSTERESIS = 75
# Seconds CO2 must stay above the limit. Ignores someone breathing on a sensor.
CONFIRM_SECONDS = 120
# Seconds to wait for a request to show up in the node's state.
SETTLE_SECONDS = 120
# A level that ends more than this many seconds early was ended by a person.
EARLY_END_SECONDS = 60
# Leave these writes of the board's daily budget for manual control.
RESERVED_WRITES = 50


@dataclass
class Co2Controller:
    """Decide when one valve needs a higher level. Free of I/O, for testing."""

    enabled: bool = False
    limit: int = DEFAULT_LIMIT
    level: str = DEFAULT_LEVEL

    _requested: str | None = None
    _requested_at: float = 0.0
    _expected_end: float | None = None
    _above_since: float | None = None
    _paused: bool = False

    @property
    def active(self) -> bool:
        """Return whether the current level was requested by this controller."""
        return self._requested is not None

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
        co2: int | None,
        now: float,
    ) -> str | None:
        """Return the ventilation state to request now, or None."""
        if not self.enabled or state is None or co2 is None:
            self._above_since = None
            return None

        recovered = co2 <= self.limit - HYSTERESIS
        if recovered:
            self._paused = False

        if self._requested is not None:
            return self._decide_active(state, remaining, now, recovered=recovered)

        # Any state other than AUTO was chosen by a person: leave it alone.
        if state != "AUTO" or self._paused or co2 <= self.limit:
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
            # Someone set the valve back to AUTO; respect that until CO2 drops.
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
