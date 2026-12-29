"""Presets as scenes."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, call

import pytest
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN
from homeassistant.const import SERVICE_TURN_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import ApiError, CannotConnect, Preset, Segment, State

from .conftest import DEVICE_ID, FakeState, segment, setup

ENTITY = "scene.shelf_evening"


@pytest.fixture(autouse=True)
def presets(device: FakeState) -> None:
    """Every test starts with one preset."""
    device.presets = (Preset(name="Evening"),)


async def activate(hass: HomeAssistant, entity_id: str = ENTITY, **data: Any) -> None:
    """Turn on a scene."""
    await hass.services.async_call(
        SCENE_DOMAIN, SERVICE_TURN_ON, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_device_is_on(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """The answer has the new segments. A device that is on needs nothing else."""
    await setup(hass, entry)
    registered = entity_registry.async_get(ENTITY)
    assert registered is not None
    assert registered.unique_id == f"{DEVICE_ID}_preset_Evening"

    device.segments = (segment(0, "flow"), segment(1, "solid"))
    await activate(hass)
    client.apply_preset.assert_awaited_once_with("Evening", transition_ms=None)
    client.set_state.assert_not_awaited()
    assert entry.runtime_data.data.segments == device.segments


@pytest.mark.parametrize(
    ("before", "brightness"),
    [
        (State(on=False, brightness=40), None),
        (State(on=True, brightness=0), 90),
        (State(on=False, brightness=0), 90),
    ],
)
async def test_device_is_dark(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    before: State,
    brightness: int | None,
) -> None:
    """It is turned on after the preset, so the old effect never shows."""
    device.state = State(on=True, brightness=90)
    await setup(hass, entry)
    device.state = before
    await entry.runtime_data.async_refresh()
    client.reset_mock()

    await activate(hass, transition=2.5)
    changes = [each for each in client.mock_calls if not each[0].startswith("get_")]
    assert changes == [
        call.apply_preset("Evening", transition_ms=2500),
        call.set_state(on=True, brightness=brightness, transition_ms=2500),
    ]
    assert entry.runtime_data.data.state == State(on=True, brightness=brightness or 40)


@pytest.mark.parametrize(("seconds", "expected"), [(0, 0), (0.0004, 0), (60, 60000), (600, 60000)])
async def test_transition(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    seconds: float,
    expected: int,
) -> None:
    """Seconds become milliseconds, up to what the device takes."""
    await setup(hass, entry)
    await activate(hass, transition=seconds)
    client.apply_preset.assert_awaited_once_with("Evening", transition_ms=expected)


async def test_nothing_comes_in_between(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Another action waits until the device is on."""
    device.state = State(on=False, brightness=40)
    await setup(hass, entry)
    coordinator = entry.runtime_data
    applying, go_on = asyncio.Event(), asyncio.Event()

    async def slow_apply(name: str, *, transition_ms: int | None) -> tuple[Segment, ...]:
        applying.set()
        await go_on.wait()
        return device.segments

    async def turn_off() -> None:
        async with coordinator.lock:
            await coordinator.async_set_state(on=False)

    client.apply_preset.side_effect = slow_apply
    scene = asyncio.create_task(activate(hass))
    await applying.wait()
    off = asyncio.create_task(turn_off())
    await asyncio.sleep(0)
    go_on.set()
    await asyncio.gather(scene, off)
    assert [each.kwargs["on"] for each in client.set_state.await_args_list] == [True, False]


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (ApiError(409, "unknown_effect", "no such effect", "segments[0].effect"), "refused"),
        (CannotConnect("no answer"), "cannot_connect"),
    ],
)
async def test_preset_fails(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    error: Exception,
    key: str,
) -> None:
    """The device stays off, because it would show something else."""
    device.state = State(on=False, brightness=40)
    await setup(hass, entry)
    client.apply_preset.side_effect = error
    with pytest.raises(HomeAssistantError) as caught:
        await activate(hass)
    assert caught.value.translation_key == key
    client.set_state.assert_not_awaited()
    assert not entry.runtime_data.lock.locked()


async def test_turning_on_fails(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The user sees an error, and what the preset has changed."""
    device.state = State(on=False, brightness=40)
    await setup(hass, entry)
    device.segments = (segment(0, "flow"),)
    client.set_state.side_effect = CannotConnect("no answer")
    with pytest.raises(HomeAssistantError):
        await activate(hass)
    assert entry.runtime_data.data.segments == device.segments
    assert not entry.runtime_data.data.state.on


async def test_presets_come_and_go(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """A renamed preset is a new scene, and the old one leaves the registry."""
    await setup(hass, entry)
    device.presets = (Preset(name="Night"), Preset(name="Movie/1 ü"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert set(hass.states.async_entity_ids(SCENE_DOMAIN)) == {
        "scene.shelf_night",
        "scene.shelf_movie_1_u",
    }
    assert entity_registry.async_get(ENTITY) is None

    # The same name again is the same scene, with the entity ID that it had.
    device.presets = (*device.presets, Preset(name="Evening"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert entity_registry.async_get(ENTITY) is not None
    assert len(hass.states.async_entity_ids(SCENE_DOMAIN)) == 3


async def test_deleted_while_nobody_looked(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """Presets that were deleted meanwhile are removed at the start, also the last one."""
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    others = {each.entity_id for each in entity_registry.entities.values()} - {ENTITY}
    device.presets = ()
    await setup(hass, entry)
    assert {each.entity_id for each in entity_registry.entities.values()} == others


async def test_deleted_while_disabled(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """A scene that the user has disabled goes too."""
    await setup(hass, entry)
    entity_registry.async_update_entity(ENTITY, disabled_by=er.RegistryEntryDisabler.USER)
    device.presets = ()
    await entry.runtime_data.async_refresh()
    assert entity_registry.async_get(ENTITY) is None


async def test_unavailable(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """A damaged preset cannot be applied, and a device that is gone keeps its scenes."""

    def state() -> str:
        found = hass.states.get(ENTITY)
        assert found is not None
        return found.state

    device.presets = (Preset(name="Evening", damaged=True),)
    await setup(hass, entry)
    assert state() == STATE_UNAVAILABLE
    await activate(hass)
    client.apply_preset.assert_not_awaited()

    device.presets = (Preset(name="Evening"),)
    await entry.runtime_data.async_refresh()
    assert state() == STATE_UNKNOWN

    client.get_info.side_effect = CannotConnect("no answer")
    await entry.runtime_data.async_refresh()
    assert state() == STATE_UNAVAILABLE
    assert entity_registry.async_get(ENTITY) is not None
