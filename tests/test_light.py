"""The lights, by the state that Home Assistant publishes and the requests that a device gets."""

import asyncio
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import probatio
import pytest
from homeassistant.components.light import (
    ColorMode,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.core import State as HaState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.yaml import load_yaml_dict
from pytest_homeassistant.common import MockConfigEntry

from custom_components import lumicore
from custom_components.lumicore.client import ApiError, CannotConnect, Effect, InvalidValue, State
from custom_components.lumicore.light import parse_color

from .conftest import DEVICE_ID, FakeState, segment, setup

DEVICE = "light.shelf"
FIRST = "light.shelf_segment_1"
SECOND = "light.shelf_segment_2"
THIRD = "light.shelf_segment_3"

type Request = tuple[int | str, dict[str, Any]]


def requests(client: AsyncMock) -> list[Request]:
    """The changes sent so far: "state" or the index of a segment, and what is in the request."""
    result: list[Request] = []
    for name, args, kwargs in client.mock_calls:
        if name in ("set_state", "set_segment"):
            fields = {key: value for key, value in kwargs.items() if value is not None}
            result.append((args[0] if args else "state", fields))
    return result


async def call(hass: HomeAssistant, action: str, entity_id: str | list[str], **data: Any) -> None:
    """Call an action of lights, or of this integration."""
    domain = "lumicore" if action == "set_effect" else "light"
    await hass.services.async_call(domain, action, {"entity_id": entity_id, **data}, blocking=True)


def state_of(hass: HomeAssistant, entity_id: str) -> HaState:
    """The published state."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state


def states(hass: HomeAssistant, *entity_ids: str) -> list[str]:
    """Only on, off or unavailable."""
    return [state_of(hass, entity_id).state for entity_id in entity_ids]


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Let Home Assistant see what was changed in the device."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


# The published state


async def test_effect(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """An effect without a colour."""
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["friendly_name"] == "Shelf"
    assert state.attributes["brightness"] == 40
    assert state.attributes["effect"] == "Fire"
    assert state.attributes["effect_list"] == ["Solid", "Fire", "Flow"]
    assert state.attributes["color_mode"] == ColorMode.BRIGHTNESS
    assert state.attributes["rgb_color"] is None
    assert state.attributes["supported_color_modes"] == [ColorMode.RGB]
    assert state.attributes["supported_features"] == (
        LightEntityFeature.EFFECT | LightEntityFeature.TRANSITION
    )
    assert hass.states.async_entity_ids("light") == [DEVICE]
    registered = er.async_get(hass).async_get(DEVICE)
    assert registered is not None
    assert registered.unique_id == DEVICE_ID


@pytest.mark.parametrize(
    ("color", "expected"),
    [("#0a141e", (10, 20, 30)), ("#0a141eff", (255, 255, 255)), ("#000000ff", (255, 255, 255))],
)
async def test_solid(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    color: str,
    expected: tuple[int, int, int],
) -> None:
    """Solid is an effect that has a colour, also one with white."""
    device.segments = (segment(0, "solid", params={"color": color, "taper": 0}),)
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["effect"] == "Solid"
    assert state.attributes["color_mode"] == ColorMode.RGB
    assert state.attributes["rgb_color"] == expected


def test_parse_color() -> None:
    """White adds up as light, and whatever is no colour does no harm."""
    assert parse_color("#FFa757") == (255, 167, 87)
    assert parse_color("#1e000028") == (50, 40, 40)
    for bad in (None, 5, "", "red", "#fff", "#12345g", "#1234567", "#ffffff\n"):
        assert parse_color(bad) is None


async def test_solid_without_color(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """An answer without the colour still makes a state."""
    device.segments = (segment(0, "solid", params={}),)
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["rgb_color"] is None


async def test_live_script(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A live script has no slug, and one that is on must still have a state."""
    device.segments = (replace(segment(0), effect=None),)
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["effect"] == "Live script"
    assert "Live script" not in state.attributes["effect_list"]
    assert state.attributes["color_mode"] == ColorMode.BRIGHTNESS


async def test_effect_names(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Names that mean something else, exist twice, or are not in the list."""
    device.effects = (
        Effect(slug="fire", name="off", hash="1"),
        Effect(slug="flow", name="Live script", hash="2"),
        Effect(slug="solid", name="Same", hash="3", builtin=True),
        Effect(slug="other", name="Same", hash="4"),
    )
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["effect"] == "off (fire)"
    assert state.attributes["color_mode"] == ColorMode.BRIGHTNESS
    assert state.attributes["effect_list"] == [
        "off (fire)",
        "Live script (flow)",
        "Same (solid)",
        "Same (other)",
    ]

    device.segments = (segment(0, "flow"),)
    await refresh(hass, entry)
    assert state_of(hass, DEVICE).attributes["effect"] == "Live script (flow)"

    device.effects = ()
    await refresh(hass, entry)
    assert state_of(hass, DEVICE).attributes["effect"] == "flow"


async def test_name_like_another_slug(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A slug in an automation never means another effect, whatever its name is."""
    device.effects = (
        Effect(slug="fire", name="flow", hash="1"),
        Effect(slug="flow", name="Flow", hash="2"),
        Effect(slug="solid", name="solid", hash="3", builtin=True),
    )
    await setup(hass, entry)
    names = ["flow (fire)", "Flow", "solid"]
    assert state_of(hass, DEVICE).attributes["effect_list"] == names
    for effect in ("flow", *names):
        await call(hass, "set_effect", DEVICE, effect=effect)
    assert [fields["effect"] for _, fields in requests(client)] == ["flow", "fire", "flow", "solid"]


async def test_unknown_slug_off(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A slug that is not in the list and called "off" is not taken for no effect."""
    device.segments = (replace(segment(0), effect="off"),)
    client.get_effect_schema.side_effect = ApiError(404, "not_found", "no such effect")
    await setup(hass, entry)
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["effect"] == "off (off)"


@pytest.mark.parametrize(
    ("state", "changes"),
    [
        (State(on=False, brightness=40), {}),
        (State(on=True, brightness=0), {}),
        (State(on=True, brightness=40), {"on": False}),
        (State(on=True, brightness=40), {"brightness": 0}),
    ],
)
async def test_off(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    state: State,
    changes: dict[str, Any],
) -> None:
    """Whatever keeps the strip dark, the light is off, with one segment and with several."""
    device.state = state
    device.segments = (segment(0, **changes),)
    await setup(hass, entry)
    assert states(hass, DEVICE) == ["off"]

    device.segments = (segment(0, **changes), segment(1, **changes))
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND) == ["off", "off", "off"]


async def test_several_segments(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The device keeps power and brightness, and each segment has the rest."""
    device.segments = (
        segment(0, "solid", brightness=70),
        segment(1, name="Left", on=False),
    )
    await setup(hass, entry)
    whole = state_of(hass, DEVICE)
    assert whole.state == "on"
    assert whole.attributes["brightness"] == 40
    assert whole.attributes["color_mode"] == ColorMode.BRIGHTNESS
    assert whole.attributes["supported_color_modes"] == [ColorMode.BRIGHTNESS]
    assert whole.attributes["supported_features"] == LightEntityFeature.TRANSITION
    assert "effect" not in whole.attributes
    assert "effect_list" not in whole.attributes

    first = state_of(hass, FIRST)
    assert first.state == "on"
    assert first.attributes["friendly_name"] == "Shelf Segment 1"
    assert first.attributes["brightness"] == 70
    assert first.attributes["rgb_color"] == (255, 167, 87)
    assert first.attributes["effect"] == "Solid"

    second = state_of(hass, "light.shelf_left")
    assert second.state == "off"
    assert second.attributes["friendly_name"] == "Shelf Left"
    registered = er.async_get(hass).async_get("light.shelf_left")
    assert registered is not None
    assert registered.unique_id == f"{DEVICE_ID}_segment_1"


async def test_segment_name_changes(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A name given or taken away in the app shows."""
    device.segments = (segment(0), segment(1))
    await setup(hass, entry)
    names = []
    for name in ("Left", "Right", ""):
        device.segments = (segment(0), segment(1, name=name))
        await refresh(hass, entry)
        names.append(state_of(hass, SECOND).attributes["friendly_name"])
    assert names == ["Shelf Left", "Shelf Right", "Shelf Segment 2"]


# Segments that come and go


async def test_layout_changes(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """From one segment to several, fewer, one, and back, without a reload."""
    await setup(hass, entry)
    assert hass.states.async_entity_ids("light") == [DEVICE]

    device.segments = (segment(0), segment(1), segment(2))
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on"] * 4
    whole = state_of(hass, DEVICE)
    assert whole.attributes["supported_color_modes"] == [ColorMode.BRIGHTNESS]
    assert "effect" not in whole.attributes

    device.segments = (segment(0), segment(1))
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on", "on", "on", "unavailable"]

    # The light of the device is that of the only segment again.
    device.segments = (segment(0, "solid"),)
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on"] + ["unavailable"] * 3
    whole = state_of(hass, DEVICE)
    assert whole.attributes["supported_color_modes"] == [ColorMode.RGB]
    assert whole.attributes["effect"] == "Solid"
    assert whole.attributes["rgb_color"] == (255, 167, 87)

    device.segments = (segment(0), segment(1), segment(2))
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on"] * 4
    assert len(hass.states.async_entity_ids("light")) == 4


async def test_device_gone(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Without the device, no light is available."""
    device.segments = (segment(0), segment(1))
    await setup(hass, entry)
    client.get_info.side_effect = CannotConnect("silent")
    await refresh(hass, entry)
    assert states(hass, DEVICE, FIRST, SECOND) == ["unavailable"] * 3


# Turning on and off with one segment


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, [("state", {"on": True})]),
        ({"brightness": 9}, [("state", {"on": True, "brightness": 9})]),
        ({"effect": "Flow"}, [(0, {"on": True, "effect": "flow"})]),
        ({"effect": "flow"}, [(0, {"on": True, "effect": "flow"})]),
        (
            {"rgb_color": [0, 10, 255]},
            [(0, {"on": True, "effect": "solid", "params": {"color": "#000aff"}})],
        ),
        (
            {"rgb_color": [0, 10, 255], "effect": "Solid"},
            [(0, {"on": True, "effect": "solid", "params": {"color": "#000aff"}})],
        ),
        ({"rgb_color": [0, 10, 255], "effect": "Flow"}, [(0, {"on": True, "effect": "flow"})]),
        (
            {"color_temp_kelvin": 2700},
            [(0, {"on": True, "effect": "solid", "params": {"color": "#ffa757"}})],
        ),
        (
            {"rgb_color": [1, 2, 3], "brightness": 9, "transition": 1.5},
            [
                (
                    0,
                    {
                        "on": True,
                        "effect": "solid",
                        "params": {"color": "#010203"},
                        "transition_ms": 1500,
                    },
                ),
                ("state", {"on": True, "brightness": 9, "transition_ms": 1500}),
            ],
        ),
        ({"transition": 0}, [("state", {"on": True, "transition_ms": 0})]),
        ({"transition": 300}, [("state", {"on": True, "transition_ms": 60000})]),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    data: dict[str, Any],
    expected: list[Request],
) -> None:
    """Only what is needed is sent, while the light is on already."""
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE, **data)
    assert requests(client) == expected
    assert states(hass, DEVICE) == ["on"]


async def test_turn_on_from_dark(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The segment comes first, so the old effect does not show. The answers are the new state."""
    device.state = State(on=False, brightness=40)
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE, rgb_color=[0, 0, 255])
    assert requests(client) == [
        (0, {"on": True, "effect": "solid", "params": {"color": "#0000ff"}}),
        ("state", {"on": True}),
    ]
    state = state_of(hass, DEVICE)
    assert state.state == "on"
    assert state.attributes["rgb_color"] == (0, 0, 255)
    assert state.attributes["brightness"] == 40


async def test_turn_on_with_dark_segment(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The brightness in the call is that of the device, and the segment gets its last one."""
    device.segments = (segment(0, brightness=90),)
    await setup(hass, entry)
    device.segments = (segment(0, brightness=0, on=False),)
    await refresh(hass, entry)
    await call(hass, "turn_on", DEVICE, brightness=20)
    assert requests(client) == [
        (0, {"on": True, "brightness": 90}),
        ("state", {"on": True, "brightness": 20}),
    ]


async def test_turn_on_without_brightness(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A brightness of 0 is replaced by the last one, or by 128."""
    device.state = State(on=True, brightness=0)
    device.segments = (segment(0, brightness=0),)
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE)
    assert requests(client) == [
        (0, {"on": True, "brightness": 128}),
        ("state", {"on": True, "brightness": 128}),
    ]

    await call(hass, "turn_on", DEVICE, brightness=33)
    device.state = State(on=False, brightness=0)
    await refresh(hass, entry)
    client.reset_mock()
    await call(hass, "turn_on", DEVICE)
    assert requests(client) == [("state", {"on": True, "brightness": 33})]


async def test_turn_off(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """The brightness stays, and a brightness of 0 means the same."""
    await setup(hass, entry)
    await call(hass, "turn_off", DEVICE, transition=2)
    await call(hass, "turn_on", DEVICE, brightness=0)
    assert requests(client) == [
        ("state", {"on": False, "transition_ms": 2000}),
        ("state", {"on": False}),
    ]
    assert states(hass, DEVICE) == ["off"]


async def test_unknown_effect(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """An effect that is not there sends nothing."""
    await setup(hass, entry)
    for effect in ("Nothing", "off", "Live script"):
        with pytest.raises(ServiceValidationError) as caught:
            await call(hass, "turn_on", DEVICE, effect=effect, brightness=9)
        assert caught.value.translation_key == "unknown_effect"
    assert requests(client) == []


async def test_scene_with_live_script(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A state that was saved while the live script ran can come back while it still runs."""
    device.segments = (replace(segment(0), effect=None),)
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE, effect="Live script", brightness=9)
    assert requests(client) == [("state", {"on": True, "brightness": 9})]


async def test_refused(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """The first request that fails ends the action, with the message of the device."""
    await setup(hass, entry)
    client.set_segment.side_effect = ApiError(400, "out_of_range", "too bright", "params.color")
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "turn_on", DEVICE, rgb_color=[1, 2, 3], brightness=9)
    assert caught.value.translation_placeholders == {"error": "params.color: too bright"}
    assert [target for target, _ in requests(client)] == [0]
    assert state_of(hass, DEVICE).attributes["effect"] == "Fire"


# The device with several segments


async def test_device_with_segments(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Power and brightness leave the segments alone, if one of them is lit."""
    device.state = State(on=False, brightness=40)
    device.segments = (segment(0, on=False), segment(1))
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE, brightness=9)
    await call(hass, "turn_off", DEVICE)
    assert requests(client) == [("state", {"on": True, "brightness": 9}), ("state", {"on": False})]


@pytest.mark.parametrize("on", [True, False])
async def test_all_segments_off(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState, on: bool
) -> None:
    """If all segments are dark, the device light turns them all on, and itself last."""
    device.state = State(on=on, brightness=40)
    device.segments = (segment(0, on=False), segment(1, brightness=0))
    await setup(hass, entry)
    await call(hass, "turn_on", DEVICE, transition=1)
    expected: list[Request] = [
        (0, {"on": True, "transition_ms": 1000}),
        (1, {"on": True, "brightness": 128, "transition_ms": 1000}),
    ]
    if not on:
        expected.append(("state", {"on": True, "transition_ms": 1000}))
    assert requests(client) == expected
    assert states(hass, DEVICE, FIRST, SECOND) == ["on", "on", "on"]


# Segments


async def test_segment_while_device_is_on(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """One request, and the others stay as they are."""
    device.segments = (segment(0), segment(1, on=False))
    await setup(hass, entry)
    await call(hass, "turn_on", SECOND, rgb_color=[255, 0, 0], brightness=50, transition=1)
    await call(hass, "turn_off", FIRST, transition=2)
    assert requests(client) == [
        (
            1,
            {
                "on": True,
                "brightness": 50,
                "effect": "solid",
                "params": {"color": "#ff0000"},
                "transition_ms": 1000,
            },
        ),
        (0, {"on": False, "transition_ms": 2000}),
    ]
    assert states(hass, DEVICE, FIRST, SECOND) == ["on", "off", "on"]
    assert state_of(hass, SECOND).attributes["rgb_color"] == (255, 0, 0)


async def test_last_segment_off(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The device stays on, but its light shows off. Then a segment needs one request."""
    device.segments = (segment(0), segment(1, on=False))
    await setup(hass, entry)
    await call(hass, "turn_off", FIRST)
    assert device.state.on
    assert states(hass, DEVICE, FIRST, SECOND) == ["off", "off", "off"]
    await call(hass, "turn_on", SECOND)
    assert requests(client) == [(0, {"on": False}), (1, {"on": True})]
    assert states(hass, DEVICE, FIRST, SECOND) == ["on", "off", "on"]


@pytest.mark.parametrize(
    ("state", "brightness"),
    [(State(on=False, brightness=40), {}), (State(on=True, brightness=0), {"brightness": 128})],
)
async def test_segment_while_device_is_off(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    state: State,
    brightness: dict[str, int],
) -> None:
    """First the others off, then this one on, then the device."""
    device.state = state
    device.segments = (segment(0), segment(1), segment(2, on=False), segment(3))
    await setup(hass, entry)
    await call(hass, "turn_on", SECOND, effect="Flow", brightness=50, transition=1)
    assert requests(client) == [
        (0, {"on": False, "transition_ms": 0}),
        (3, {"on": False, "transition_ms": 0}),
        (1, {"on": True, "brightness": 50, "effect": "flow", "transition_ms": 1000}),
        ("state", {"on": True, "transition_ms": 1000, **brightness}),
    ]
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on", "off", "on", "off"]


async def test_two_segments_in_one_action(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Both light up, although each turns off the others while the device is off."""
    device.state = State(on=False, brightness=40)
    device.segments = (segment(0), segment(1), segment(2))
    await setup(hass, entry)
    await call(hass, "turn_on", [FIRST, SECOND])
    sent = requests(client)
    # Home Assistant calls the two in any order.
    first, second = (0, 1) if sent[-1][0] == 1 else (1, 0)
    assert sent == [
        *((each, {"on": False, "transition_ms": 0}) for each in (0, 1, 2) if each != first),
        (first, {"on": True}),
        ("state", {"on": True}),
        (second, {"on": True}),
    ]
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["on", "on", "on", "off"]


@pytest.mark.parametrize("error", [ApiError(503, "busy", "try again"), CannotConnect("silent")])
@pytest.mark.parametrize(
    ("failing", "sent", "segments_on"),
    [
        (2, [0, 2], [False, False, True]),
        (1, [0, 2, 1], [False, False, False]),
    ],
)
async def test_failure_in_the_middle(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    error: Exception,
    failing: int,
    sent: list[int],
    segments_on: list[bool],
) -> None:
    """The action ends there, the device stays off, and what was changed is known."""
    device.state = State(on=False, brightness=40)
    device.segments = (segment(0), segment(1, on=False), segment(2))
    await setup(hass, entry)
    works = client.set_segment.side_effect

    async def fail(index: int, **changes: Any) -> Any:
        if index == failing:
            raise error
        return await works(index, **changes)

    client.set_segment.side_effect = fail
    with pytest.raises(HomeAssistantError):
        await call(hass, "turn_on", SECOND)
    assert [target for target, _ in requests(client)] == sent
    data = entry.runtime_data.data
    assert [each.on for each in data.segments] == segments_on
    assert not data.state.on
    assert states(hass, DEVICE, FIRST, SECOND, THIRD) == ["off"] * 4
    assert not entry.runtime_data.lock.locked()


@pytest.mark.parametrize(
    ("before", "after", "entity_id", "action", "data", "error"),
    [
        (2, 1, SECOND, "turn_on", {}, "segment_gone"),
        (2, 1, SECOND, "turn_off", {}, "segment_gone"),
        (2, 1, FIRST, "turn_on", {}, "segment_gone"),
        (2, 1, FIRST, "set_effect", {"effect": "flow"}, "segment_gone"),
        (2, 1, SECOND, "toggle", {}, "segment_gone"),
        (1, 2, DEVICE, "set_effect", {"effect": "flow"}, "choose_segment"),
    ],
)
async def test_layout_changes_while_an_action_waits(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    before: int,
    after: int,
    entity_id: str,
    action: str,
    data: dict[str, Any],
    error: str,
) -> None:
    """The state counts that is there when the action gets the lock."""
    device.segments = tuple(segment(index) for index in range(before))
    await setup(hass, entry)
    coordinator = entry.runtime_data
    async with coordinator.lock:
        waiting = asyncio.create_task(call(hass, action, entity_id, **data))
        await asyncio.sleep(0.01)
        device.segments = tuple(segment(index) for index in range(after))
        await coordinator.async_apply_preset("Other")
    with pytest.raises(ServiceValidationError) as caught:
        await waiting
    assert caught.value.translation_key == error
    assert requests(client) == []


async def test_colour_for_a_light_that_loses_it(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Home Assistant leaves out what a light cannot do, also if that changes in between."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    async with coordinator.lock:
        waiting = asyncio.create_task(call(hass, "turn_on", DEVICE, rgb_color=[1, 2, 3]))
        await asyncio.sleep(0.01)
        device.segments = (segment(0), segment(1))
        await coordinator.async_apply_preset("Other")
    await waiting
    assert requests(client) == [("state", {"on": True})]


@pytest.mark.parametrize("entity_id", [DEVICE, FIRST])
async def test_actions_that_depend_on_the_state(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_id: str,
) -> None:
    """Each sees what the one before has changed, although they wait at the same time."""
    device.segments = (segment(0, brightness=40), segment(1))
    await setup(hass, entry)

    async def twice(action: str, **data: Any) -> list[dict[str, Any]]:
        client.reset_mock()
        async with entry.runtime_data.lock:
            waiting = [asyncio.create_task(call(hass, action, entity_id, **data)) for _ in range(2)]
            await asyncio.sleep(0.01)
        await asyncio.gather(*waiting)
        return [fields for _, fields in requests(client)]

    assert [each["on"] for each in await twice("toggle")] == [False, True]
    steps = await twice("turn_on", brightness_step=10)
    assert [each["brightness"] for each in steps] == [50, 60]


# The action


async def test_set_effect(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """An effect by name or slug with values, and values alone. It turns on like `turn_on`."""
    device.state = State(on=False, brightness=40)
    await setup(hass, entry)
    params = {"speed": 60, "palette": "ocean"}
    await call(hass, "set_effect", DEVICE, effect="flow", params=params, transition=3)
    await call(hass, "set_effect", DEVICE, params={"speed": 61})
    await call(hass, "set_effect", DEVICE, effect="Fire")
    assert requests(client) == [
        (0, {"on": True, "effect": "flow", "params": params, "transition_ms": 3000}),
        ("state", {"on": True, "transition_ms": 3000}),
        (0, {"on": True, "params": {"speed": 61}}),
        (0, {"on": True, "effect": "fire"}),
    ]


async def test_set_effect_of_segment(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The light of the device is refused if there are several."""
    device.segments = (segment(0), segment(1))
    await setup(hass, entry)
    with pytest.raises(ServiceValidationError) as caught:
        await call(hass, "set_effect", DEVICE, effect="flow")
    assert caught.value.translation_key == "choose_segment"
    assert caught.value.translation_placeholders == {"name": "Shelf"}
    assert requests(client) == []

    await call(hass, "set_effect", SECOND, effect="flow", params={"speed": 1})
    assert requests(client) == [(1, {"on": True, "effect": "flow", "params": {"speed": 1}})]


async def test_set_effect_refused(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Bad data never reaches the device, and its own message reaches the user."""
    await setup(hass, entry)
    for data in ({}, {"transition": 1}, {"params": "fast"}, {"effect": "flow", "speed": 1}):
        with pytest.raises(probatio.Invalid):
            await call(hass, "set_effect", DEVICE, **data)
    with pytest.raises(ServiceValidationError):
        await call(hass, "set_effect", DEVICE, effect="nothing")
    assert requests(client) == []

    client.set_segment.side_effect = ApiError(
        400, "out_of_range", "must be 0 to 255", "params.speed"
    )
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "set_effect", DEVICE, params={"speed": 999})
    assert caught.value.translation_placeholders == {"error": "params.speed: must be 0 to 255"}

    # Such as a date in YAML. It must not look as if the device were away.
    client.set_segment.side_effect = InvalidValue("date is not JSON serializable")
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "set_effect", DEVICE, params={"speed": date(2026, 1, 1)})
    assert caught.value.translation_key == "invalid_value"


async def test_action_without_devices(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """The action stays when a device is unloaded, so automations can be checked."""
    await setup(hass, entry)
    await hass.config_entries.async_unload(entry.entry_id)
    assert hass.services.has_service("lumicore", "set_effect")


def test_action_is_described() -> None:
    """The description, texts and icon are for the same action and fields."""
    folder = Path(lumicore.__file__).parent
    described = load_yaml_dict(str(folder / "services.yaml"))
    texts = json.loads((folder / "translations" / "en.json").read_text())["services"]
    icons = json.loads((folder / "icons.json").read_text())["services"]
    assert set(described) == set(texts) == set(icons) == {"set_effect"}
    fields = {"effect", "params", "transition"}
    assert set(described["set_effect"]["fields"]) == fields
    assert set(texts["set_effect"]["fields"]) == fields
