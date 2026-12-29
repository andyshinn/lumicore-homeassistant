"""Reading what a device answers."""

from typing import Any

import pytest

from custom_components.lumicore.client import (
    BadAnswer,
    Effect,
    Palette,
    Preset,
    Segment,
    Telemetry,
    UnsupportedFirmware,
)

SEGMENT = {
    "name": "Left",
    "start": 0,
    "length": 60,
    "on": True,
    "brightness": 128,
    "effect": "fire",
    "params": {"cooling": 30},
    "error": None,
}


def test_segment() -> None:
    """Fields that are not needed are ignored."""
    assert Segment.from_json(1, SEGMENT) == Segment(
        index=1, name="Left", on=True, brightness=128, effect="fire", params={"cooling": 30}
    )


def test_live_script() -> None:
    """A live script has no slug."""
    assert Segment.from_json(0, {**SEGMENT, "effect": None, "live": True}).effect is None


@pytest.mark.parametrize("data", [None, 1, "on brightness", [], {}, {**SEGMENT, "on": 1}])
def test_bad_segment(data: Any) -> None:
    """Whatever comes, the error is one of the client, and not about the firmware."""
    with pytest.raises(BadAnswer) as caught:
        Segment.from_json(0, data)
    assert not isinstance(caught.value, UnsupportedFirmware)


def test_old_firmware() -> None:
    """Segments without power are from firmware that is too old."""
    old = {key: value for key, value in SEGMENT.items() if key not in ("on", "brightness")}
    with pytest.raises(UnsupportedFirmware):
        Segment.from_json(0, old)


@pytest.mark.parametrize("kind", [Effect, Palette, Preset])
@pytest.mark.parametrize("data", [None, 1, "name", [], {}])
def test_bad_entries(kind: type[Effect | Palette | Preset], data: Any) -> None:
    """The same goes for the lists."""
    with pytest.raises(BadAnswer):
        kind.from_json(data)


def test_damaged_preset() -> None:
    """A damaged preset is in the list without its segments."""
    assert Preset.from_json({"name": "Evening", "segments": None}).damaged
    assert not Preset.from_json({"name": "Evening", "segments": []}).damaged


@pytest.mark.parametrize("fps", [60, 38.30179])
def test_frame_rate(fps: float) -> None:
    """The device leaves out the decimals only when they are 0."""
    light = {"fps": fps, "estimated_ma": 169, "limited": False}
    telemetry = {"heap": {"free": 1}, "uptime_s": 2, "light": light}
    assert Telemetry.from_json(telemetry).fps == fps
    for wrong in (True, None, "60", float("inf"), float("nan")):
        with pytest.raises(BadAnswer):
            Telemetry.from_json({**telemetry, "light": {**light, "fps": wrong}})
