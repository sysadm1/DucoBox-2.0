"""Tests for the CO2 limit decisions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.ducobox_api.co2_control import (
    CO2,
    HUMIDITY,
    LimitController,
    LimitKind,
    controlled_by,
)

POLL = 30
RUN = 900


@pytest.fixture
def controller() -> LimitController:
    """Return a controller guarding 500 ppm with MAN3."""
    return LimitController(enabled=True, limit=500)


def start(controller: LimitController) -> float:
    """Raise CO2 until the level is requested and return that moment."""
    for now in range(0, 121, POLL):
        level = controller.decide("AUTO", 0, 600, now)
    assert level == "MAN3"
    return float(now)


def test_off_by_default() -> None:
    """Nothing is requested until the user turns control on."""
    controller = LimitController()
    assert all(
        controller.decide("AUTO", 0, 5000, now) is None for now in range(0, 900, POLL)
    )


def test_ignores_a_short_peak(controller: LimitController) -> None:
    """A peak shorter than two minutes does not open the valve."""
    readings = [600, 600, 600, 490, 600, 600, 600, 600]
    assert [
        controller.decide("AUTO", 0, co2, i * POLL) for i, co2 in enumerate(readings)
    ] == [None] * len(readings)


def test_renews_while_co2_stays_high(controller: LimitController) -> None:
    """The level is requested again when it expires and CO2 is still high."""
    now = start(controller)
    assert controller.decide("MAN3", RUN, 600, now + POLL) is None
    assert controller.decide("MAN3", 10, 480, now + RUN) is None
    # 480 ppm is below the limit, but not by the full hysteresis.
    assert controller.decide("AUTO", 0, 480, now + RUN + POLL) == "MAN3"


def test_ends_when_co2_recovered(controller: LimitController) -> None:
    """The box's own timer ends the level; no extra write is needed."""
    now = start(controller)
    controller.decide("MAN3", RUN, 600, now + POLL)
    assert controller.decide("MAN3", 10, 420, now + RUN) is None
    assert controller.decide("AUTO", 0, 420, now + RUN + POLL) is None
    assert not controller.active


def test_waits_for_a_slow_valve_then_retries(controller: LimitController) -> None:
    """One request is sent while the valve has yet to respond."""
    now = start(controller)
    assert controller.decide("AUTO", 0, 600, now + POLL) is None
    assert controller.decide("AUTO", 0, 600, now + 120) == "MAN3"


def test_respects_a_manual_return_to_auto(controller: LimitController) -> None:
    """After a manual AUTO, wait until CO2 has recovered once."""
    now = start(controller)
    controller.decide("MAN3", RUN, 600, now + POLL)
    later = now + 300
    assert all(
        controller.decide("AUTO", 0, 600, later + i * POLL) is None for i in range(60)
    )
    controller.decide("AUTO", 0, 420, later + 2000)
    results = [
        controller.decide("AUTO", 0, 600, later + 2030 + i * POLL) for i in range(5)
    ]
    assert results[-1] == "MAN3"


@pytest.mark.parametrize("state", ["MAN1", "CNT3", "EMPT"])
def test_never_overrides_a_manual_choice(
    controller: LimitController, state: str
) -> None:
    """States chosen by a person win, before and during a boost."""
    assert all(
        controller.decide(state, 0, 2000, now) is None for now in range(0, 900, POLL)
    )
    now = 1000 + start(LimitController(enabled=True, limit=500))
    controller.decide("AUTO", 0, 600, now)
    assert controller.decide("AUTO", 0, 600, now + 120) == "MAN3"
    assert controller.decide(state, 0, 600, now + 150) is None
    assert not controller.active


def test_missing_reading_does_nothing(controller: LimitController) -> None:
    """No CO2 value means no decision."""
    assert all(
        controller.decide("AUTO", 0, None, now) is None for now in range(0, 900, POLL)
    )


def test_humidity_uses_its_own_hysteresis() -> None:
    """A humidity limit keeps going until humidity is 5 points lower."""
    controller = LimitController(
        enabled=True, limit=HUMIDITY.default, hysteresis=HUMIDITY.hysteresis
    )
    for now in range(0, 121, POLL):
        level = controller.decide("AUTO", 0, 90.0, now)
    assert level == "MAN3"
    controller.decide("MAN3", RUN, 90.0, 150)
    # Still above 75 % when the level ends: renew.
    assert controller.decide("AUTO", 0, 76.0, 150 + RUN) == "MAN3"
    controller.decide("MAN3", RUN, 76.0, 180 + RUN)
    # At 75 % or lower the valve goes back to AUTO.
    assert controller.decide("AUTO", 0, 75.0, 180 + 2 * RUN) is None
    assert not controller.active


def test_kinds_read_their_own_sensor() -> None:
    """CO2 and humidity limits read different values from a node."""
    node = SimpleNamespace(co2=900, rh=61.0)
    assert CO2.reading(node) == 900
    assert HUMIDITY.reading(node) == 61.0


@pytest.mark.parametrize(
    ("state", "requests", "expected"),
    [
        ("AUTO", [], "box"),
        ("AUT3", [(CO2, None)], "box"),
        ("MAN3", [(CO2, "MAN3")], "automation_co2"),
        ("MAN3", [(CO2, None), (HUMIDITY, "MAN3")], "automation_humidity"),
        # The request has not reached the box yet.
        ("AUTO", [(CO2, "MAN3")], "box"),
        # Someone picked another level while a request was running.
        ("MAN2", [(CO2, "MAN3")], "manual"),
        ("MAN3x2", [(CO2, "MAN3")], "manual"),
        ("CNT1", [], "manual"),
        ("EMPT", [(HUMIDITY, None)], "manual"),
        (None, [(CO2, "MAN3")], None),
        ("-", [], None),
    ],
)
def test_controlled_by(
    state: str | None,
    requests: list[tuple[LimitKind, str | None]],
    expected: str | None,
) -> None:
    """The requests of a valve's controllers tell automation from a person."""
    assert controlled_by(state, requests) == expected


def test_requested_follows_the_controller(controller: LimitController) -> None:
    """The running request is exposed until the controller hands over."""
    assert controller.requested is None
    now = start(controller)
    assert controller.requested == "MAN3"
    # A person picks MAN1: the controller lets go.
    assert controller.decide("MAN1", RUN, 600, now + POLL) is None
    assert controller.requested is None
    assert controlled_by("MAN1", [(CO2, controller.requested)]) == "manual"
