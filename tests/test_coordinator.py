"""The connection to a device (DESIGN.md §6)."""

import asyncio
import logging
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore import coordinator as module
from custom_components.lumicore.client import (
    ApiError,
    BadAnswer,
    CannotConnect,
    Changed,
    DeviceInfo,
    Effect,
    EffectSchema,
    LiveFull,
    Palette,
    Preset,
    Relay,
    Segment,
    SegmentCount,
    State,
    Telemetry,
    UnsupportedFirmware,
)
from custom_components.lumicore.const import DOMAIN
from custom_components.lumicore.coordinator import LumicoreCoordinator, LumicoreData
from custom_components.lumicore.entity import LumicoreEntity

from .conftest import DEVICE_ID, FakeState, idle, segment, setup, wait

TELEMETRY = Telemetry(free_heap=1, uptime_s=2, fps=3, estimated_ma=4, limited=True)
BUSY = ApiError(503, "busy", "try again")


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> LumicoreCoordinator:
    """A device with two segments that is connected."""
    device.segments = (segment(0), segment(1))
    await setup(hass, entry)
    result: LumicoreCoordinator = entry.runtime_data
    assert result.connection == "live"
    return result


def names(client: AsyncMock) -> list[str]:
    """The requests so far."""
    return [call[0] for call in client.method_calls]


def with_hash(device: FakeState, script: str | None) -> tuple[Effect, ...]:
    """The list of effects with another script for Fire."""
    return tuple(
        replace(each, hash=script) if each.slug == "fire" else each for each in device.effects
    )


# Start


async def test_order_of_the_start(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """The id first, then `/ws`, then what it does not bring."""
    await setup(hass, entry)
    assert names(client) == [
        "get_info",
        "listen",
        "get_name",
        "get_effects",
        "get_palettes",
        "get_presets",
        "get_effect_schema",
    ]
    assert entry.runtime_data.data.telemetry is not None


@pytest.mark.parametrize(
    ("method", "error", "key"),
    [
        ("get_info", CannotConnect("no route"), "cannot_connect"),
        ("get_presets", BadAnswer("name is missing"), "cannot_connect"),
        ("get_effects", BUSY, "refused"),
        ("listen", CannotConnect("silent"), "cannot_connect"),
        ("listen", UnsupportedFirmware("no power"), "unsupported_firmware"),
    ],
)
async def test_start_fails(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    method: str,
    error: Exception,
    key: str,
) -> None:
    """Home Assistant tries it again, and shows why."""
    getattr(client, method).side_effect = error
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == key
    assert not device.live.connected


async def test_another_device(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """One that got the address in the meantime is left alone."""
    device.info = replace(device.info, id="ffffffffffff")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "wrong_device"
    assert names(client) == ["get_info"]


@pytest.mark.parametrize("uploaded", [(), (Effect(slug="solid", name="Mine", hash="1"),)])
async def test_firmware_without_solid(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    uploaded: tuple[Effect, ...],
) -> None:
    """Nobody knows what an effect of a user with this name does with a colour."""
    device.effects = (*(each for each in device.effects if each.slug != "solid"), *uploaded)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "unsupported_firmware"
    assert not device.live.connected


async def test_state_never_complete(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A device that does not send all segments does not block the setup for ever."""
    with (
        patch.object(module, "START_TIMEOUT", 0.01),
        patch.object(device.live, "whole_state", return_value=[device.state, SegmentCount(1)]),
    ):
        await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_changed_while_starting(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A list that changes while the others are read is read again."""

    async def get_palettes() -> Any:
        if client.get_palettes.call_count == 1:
            device.presets = (Preset(name="Evening"),)
            device.effects = device.effects[:1]
            await device.live.send(Changed("/effects"), State(on=False, brightness=3))
        return device.palettes

    client.get_palettes.side_effect = get_palettes
    await setup(hass, entry)
    await idle()
    data = entry.runtime_data.data
    assert len(data.effects) == 1
    assert data.presets == device.presets
    assert data.state == State(on=False, brightness=3)
    assert client.get_effects.call_count == 2
    assert client.get_presets.call_count == 1


async def test_layout_changes_while_starting(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The start waits until the new layout is complete."""
    go_on = asyncio.Event()

    async def get_presets() -> tuple[Preset, ...]:
        await device.live.send(SegmentCount(2))
        hass.loop.call_soon(go_on.set)
        return ()

    async def finish() -> None:
        await go_on.wait()
        await idle()
        await device.live.send(segment(1, name="Late"))

    client.get_presets.side_effect = get_presets
    finishing = asyncio.create_task(finish())
    await setup(hass, entry)
    await finishing
    assert [each.name for each in entry.runtime_data.data.segments] == ["", "Late"]


@pytest.mark.parametrize("again", [False, True])
async def test_smaller_layout_while_starting(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    again: bool,
) -> None:
    """The segments that stay do not show with their old values, also after a lost connection."""
    device.segments = (segment(0), segment(1))
    if again:
        await setup(hass, entry)
        await device.live.send(CannotConnect("silent"))
    changed = segment(0, brightness=9)
    late: list[asyncio.Task[None]] = []

    async def finish() -> None:
        await asyncio.sleep(module.LAYOUT_TIME / 4)
        await device.live.send(changed)

    async def get_presets() -> tuple[Preset, ...]:
        await device.live.send(SegmentCount(1))
        late.append(asyncio.create_task(finish()))
        return ()

    client.get_presets.side_effect = get_presets
    started = []

    def start(self: LumicoreCoordinator, data: LumicoreData) -> None:
        started.append(data.segments)
        original(self, data)

    original = LumicoreCoordinator._start
    with patch.object(LumicoreCoordinator, "_start", start):
        if again:
            entry.runtime_data.async_connect_now()
            await asyncio.sleep(module.LAYOUT_TIME * 1.5)
        else:
            await setup(hass, entry)
    await asyncio.gather(*late)
    assert started == [(changed,)]
    assert entry.runtime_data.data.segments == (changed,)


async def test_effect_changes_while_starting(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The schema is that of the effect that runs in the end."""
    read = client.get_effect_schema.side_effect

    async def get_effect_schema(slug: str) -> EffectSchema:
        if slug == "fire":
            await device.live.send(segment(0, "flow"))
        result: EffectSchema = await read(slug)
        return result

    client.get_effect_schema.side_effect = get_effect_schema
    await setup(hass, entry)
    data = entry.runtime_data.data
    assert data.segments[0].effect == "flow"
    assert set(data.schemas) == {"flow"}


async def test_unload(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    coordinator: LumicoreCoordinator,
    device: FakeState,
) -> None:
    """The place on `/ws` is free again, also right after a change."""
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=10)
    assert device.live.connected
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not device.live.connected
    await wait(hass, 100)
    assert device.live.attempts == 1


# Messages


async def test_messages(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """Each message replaces its part, in new data."""
    old = coordinator.data
    relay = Relay(index=0, name="Power", manual=True, on=False, target=True)
    await device.live.send(State(on=False, brightness=7))
    await device.live.send(segment(1, brightness=8))
    await device.live.send((relay,))
    await device.live.send(TELEMETRY)
    assert coordinator.data.state == State(on=False, brightness=7)
    assert [each.brightness for each in coordinator.data.segments] == [255, 8]
    assert coordinator.data.relays == (relay,)
    assert coordinator.data.telemetry == TELEMETRY
    assert coordinator.last_brightness == 7
    assert old.state.brightness == 40
    assert old.segments[1].brightness == 255


async def test_same_message(coordinator: LumicoreCoordinator, device: FakeState) -> None:
    """Nothing new is no update."""
    listener = Mock()
    coordinator.async_add_listener(listener)
    await device.live.send(device.state, segment(1), Changed("/unknown"))
    listener.assert_not_called()


async def test_number_of_segments(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """Never a layout with only some of the new segments."""
    await device.live.send(SegmentCount(4), segment(2))
    await wait(hass, 1)
    assert len(coordinator.data.segments) == 2
    await device.live.send(segment(3, name="Last"))
    assert [each.index for each in coordinator.data.segments] == [0, 1, 2, 3]
    await device.live.send(SegmentCount(1))
    await wait(hass, 1)
    assert [each.index for each in coordinator.data.segments] == [0]
    # One that comes back is not what it was.
    await device.live.send(SegmentCount(2))
    await wait(hass, 1)
    assert len(coordinator.data.segments) == 1
    await device.live.send(segment(1, name="New"))
    assert coordinator.data.segments[1].name == "New"


async def test_segment_that_does_not_come(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """Without the memory for one message, the device still sends the others."""
    old = coordinator.data.segments
    fan = Relay(index=0, name="Fan", manual=True, on=True, target=True)
    await device.live.send(SegmentCount(3))
    await wait(hass, 1)
    await device.live.send(State(on=False, brightness=3), (fan,))
    assert coordinator.data.state == State(on=False, brightness=3)
    assert coordinator.data.relays == (fan,)
    assert coordinator.data.segments == old
    await device.live.send(segment(2))
    assert len(coordinator.data.segments) == 3


async def test_smaller_layout_with_changes(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """The segments that stay do not show with their old values."""
    seen = []
    coordinator.async_add_listener(lambda: seen.append(coordinator.data.segments))
    await device.live.send(SegmentCount(1))
    await device.live.send(segment(0, brightness=9))
    await wait(hass, 1)
    assert seen == [(segment(0, brightness=9),)]


async def test_changed(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """Only the list that has changed is read again."""
    client.reset_mock()
    device.presets = (Preset(name="Evening"),)
    await device.live.send(Changed("/presets"))
    assert coordinator.data.presets == device.presets
    assert names(client) == ["get_presets"]


async def test_changed_name(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """A new name of the device is that of the device in Home Assistant."""
    devices = dr.async_get(hass)
    known = devices.async_get_or_create(
        config_entry_id=coordinator.config_entry.entry_id,
        identifiers={(DOMAIN, DEVICE_ID)},
        name="Shelf",
    )
    device.name = "Desk"
    await device.live.send(Changed("/config"))
    assert coordinator.data.name == "Desk"
    updated = devices.async_get(known.id)
    assert updated is not None
    assert updated.name == "Desk"


async def test_list_that_cannot_be_read(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """The old list stays, and it is read again later."""
    device.effects = device.effects[:2]
    read = client.get_effects.side_effect
    client.get_effects.side_effect = BUSY
    await device.live.send(Changed("/effects"))
    assert len(coordinator.data.effects) == 3
    assert coordinator.connection == "live"
    client.get_effects.side_effect = read
    await wait(hass, module.READ_AGAIN_AFTER + 1)
    assert len(coordinator.data.effects) == 2


# Schemas


async def test_schemas_only_once(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """Only of effects that run, and not again when one comes back."""
    assert client.get_effect_schema.call_count == 1  # two segments with Fire
    await device.live.send(segment(0, "flow"))
    assert set(coordinator.data.schemas) == {"fire", "flow"}
    await device.live.send(segment(1, "flow"))
    assert set(coordinator.data.schemas) == {"flow"}
    await device.live.send(segment(0))
    assert set(coordinator.data.schemas) == {"fire", "flow"}
    assert client.get_effect_schema.call_count == 2


async def test_segments_and_schemas_together(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """No update has an effect without its schema, whoever changes it."""
    complete = []

    def look() -> None:
        running = {each.effect for each in coordinator.data.segments}
        complete.append(running == set(coordinator.data.schemas))

    coordinator.async_add_listener(look)
    await device.live.send(segment(1, "flow"), State(on=True, brightness=5))
    assert coordinator.data.segments[1].effect == "flow"
    async with coordinator.lock:
        await coordinator.async_set_segment(0, effect="solid")
    assert coordinator.data.segments[0].effect == "solid"
    assert complete
    assert all(complete)


async def test_cancelled_while_reading_a_schema(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """The change was made, so it shows, and the schema follows."""
    read = client.get_effect_schema.side_effect

    async def never(slug: str) -> EffectSchema:
        client.get_effect_schema.side_effect = read
        await asyncio.Event().wait()
        raise AssertionError

    client.get_effect_schema.side_effect = never

    async def change() -> None:
        async with coordinator.lock:
            await coordinator.async_set_segment(0, effect="flow")

    changing = asyncio.create_task(change())
    await idle()
    assert coordinator.data.segments[0].effect == "fire"
    changing.cancel()
    await idle()
    assert coordinator.data.segments[0].effect == "flow"
    assert set(coordinator.data.schemas) == {"fire", "flow"}


async def test_effect_before_its_list(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """The schema of an effect that is not in the list yet waits for the list."""
    new = Segment(index=0, name="", on=True, brightness=255, effect="mine")
    await device.live.send(new)
    assert coordinator.data.segments[0].effect == "mine"
    assert client.get_effect_schema.call_count == 1

    client.get_effect_schema.side_effect = lambda slug: EffectSchema(slug=slug, hash="1", types={})
    device.effects = (*device.effects, Effect(slug="mine", name="Mine", hash="1"))
    await device.live.send(Changed("/effects"))
    assert set(coordinator.data.schemas) == {"fire", "mine"}


async def test_new_script(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """A script with another hash has another schema. The old one stays until then."""
    new = EffectSchema(slug="fire", hash="2", types={})
    seen = []

    def read(slug: str) -> EffectSchema:
        seen.append(coordinator.data.schemas["fire"].hash)
        return new

    client.get_effect_schema.side_effect = read
    device.effects = with_hash(device, "2")
    await device.live.send(Changed("/effects"))
    assert coordinator.data.schemas["fire"] is new
    assert seen == ["hash-fire"]


async def test_damaged_script(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """There is nothing to read."""
    device.effects = with_hash(device, None)
    await device.live.send(Changed("/effects"))
    assert coordinator.data.schemas == {}
    assert client.get_effect_schema.call_count == 1


@pytest.mark.parametrize(("error", "calls"), [(BUSY, 2), (ApiError(500, "script_error", "x"), 1)])
async def test_schema_that_cannot_be_read(
    hass: HomeAssistant,
    coordinator: LumicoreCoordinator,
    device: FakeState,
    client: AsyncMock,
    error: Exception,
    calls: int,
) -> None:
    """It is asked for again only if that can help, and not at each message."""
    client.get_effect_schema.reset_mock()
    client.get_effect_schema.side_effect = error
    await device.live.send(segment(0, "flow"))
    await device.live.send(segment(0, "flow", brightness=3))
    assert set(coordinator.data.schemas) == {"fire"}
    assert client.get_effect_schema.call_count == 1
    now = hass.loop.time()
    with patch.object(hass.loop, "time", return_value=now + module.READ_AGAIN_AFTER + 1):
        await wait(hass, module.READ_AGAIN_AFTER + 1)
    assert client.get_effect_schema.call_count == calls


# Changes


async def test_older_message_after_a_change(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """What was sent before the change does not come back, not even for a moment."""
    seen = []
    coordinator.async_add_listener(lambda: seen.append(coordinator.data.state.brightness))
    old = device.state
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=10)
    await device.live.send(old, TELEMETRY)
    await device.live.send(device.state)
    await wait(hass, 1)
    assert set(seen) == {10}


async def test_newer_message_during_a_change(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """If somebody else changes it at the same time, that is not lost with our answer."""

    async def set_segment(index: int, **_: Any) -> Segment:
        await device.live.send(segment(0, brightness=99))
        return segment(0, brightness=10)

    client.set_segment.side_effect = set_segment
    async with coordinator.lock:
        await coordinator.async_set_segment(0, brightness=10)
    assert coordinator.data.segments[0].brightness == 10
    await wait(hass, 1)
    assert coordinator.data.segments[0].brightness == 99


async def test_answer_stays_until_the_next_message(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """A device that is slow to send the change does not bring back the old state."""
    async with coordinator.lock:
        await coordinator.async_set_segment(0, brightness=10)
    await wait(hass, 1)
    assert coordinator.data.segments[0].brightness == 10
    await device.live.send(segment(0, brightness=10), segment(1, brightness=12))
    assert [each.brightness for each in coordinator.data.segments] == [10, 12]


async def test_change_that_is_undone_at_once(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """The device sends nothing then, as its last message is true again. Telemetry shows that."""
    async with coordinator.lock:
        await coordinator.async_set_segment(0, brightness=10)
    await wait(hass, 1)
    assert coordinator.data.segments[0].brightness == 10
    await device.live.send(TELEMETRY)
    assert coordinator.data.segments[0].brightness == 255


async def test_preset_with_another_layout(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """The answer has the new segments, and older messages do not bring back the others."""
    device.segments = (segment(0, "flow"),)
    async with coordinator.lock:
        await coordinator.async_apply_preset("Evening")
    assert coordinator.data.segments == device.segments
    assert set(coordinator.data.schemas) == {"flow"}
    await device.live.send(segment(1, brightness=3))
    assert len(coordinator.data.segments) == 1
    await device.live.send(SegmentCount(1), *device.segments)
    await wait(hass, 1)
    assert coordinator.data.segments == device.segments


async def test_relay(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """Relays are one message, but one request each."""
    first = Relay(index=0, name="A", manual=True, on=False, target=False)
    device.relays = (first, replace(first, index=1, name="B"))
    await device.live.send(device.relays)
    async with coordinator.lock:
        await coordinator.async_set_relay(1, True)
    await wait(hass, 1)
    assert [each.target for each in coordinator.data.relays] == [False, True]


async def test_change_without_an_answer(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """It is not repeated. If it was made, `/ws` shows it."""
    client.set_state.side_effect = CannotConnect("reset")
    async with coordinator.lock:
        with pytest.raises(HomeAssistantError) as caught:
            await coordinator.async_set_state(brightness=10)
    assert caught.value.translation_key == "cannot_connect"
    assert client.set_state.call_count == 1
    assert coordinator.data.state.brightness == 40
    await device.live.send(State(on=True, brightness=10))
    await wait(hass, 1)
    assert coordinator.data.state.brightness == 10


async def test_refresh_does_not_undo_a_message(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """What `/ws` brings while a refresh is reading is newer."""

    async def get_presets() -> tuple[Preset, ...]:
        await device.live.send(State(on=False, brightness=3))
        return ()

    client.get_presets.side_effect = get_presets
    await coordinator.async_refresh()
    assert coordinator.data.state == State(on=False, brightness=3)


@pytest.mark.parametrize(
    ("path", "method", "key", "new"),
    [
        ("/config", "get_name", "name", "Desk"),
        ("/effects", "get_effects", "effects", (Effect(slug="solid", name="New", hash="1"),)),
        ("/palettes", "get_palettes", "palettes", (Palette(slug="new", name="New"),)),
        ("/presets", "get_presets", "presets", (Preset(name="New"),)),
    ],
)
async def test_refresh_does_not_undo_a_list(
    coordinator: LumicoreCoordinator,
    device: FakeState,
    client: AsyncMock,
    path: str,
    method: str,
    key: str,
    new: Any,
) -> None:
    """A list that was read again next to a refresh is newer, and `changed` comes only once."""
    old = getattr(device, key)

    async def get_telemetry() -> Telemetry:
        setattr(device, key, new)
        await device.live.send(Changed(path))
        return TELEMETRY

    client.get_telemetry.side_effect = get_telemetry
    assert getattr(coordinator.data, key) == old
    await coordinator.async_refresh()
    assert getattr(coordinator.data, key) == new


async def test_refresh_does_not_bring_back_a_preset(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """Also if the newer list is the one that Home Assistant shows already."""
    device.presets = (Preset(name="Gone soon"),)

    async def get_telemetry() -> Telemetry:
        assert client.get_presets.call_count == 2
        device.presets = ()
        await device.live.send(Changed("/presets"))
        return TELEMETRY

    client.get_telemetry.side_effect = get_telemetry
    await coordinator.async_refresh()
    assert client.get_presets.call_count == 3
    assert coordinator.data.presets == ()


# Losing it


async def test_lost_and_back(
    hass: HomeAssistant,
    coordinator: LumicoreCoordinator,
    device: FakeState,
    client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One line in the log each way, and everything is read again."""
    caplog.set_level(logging.INFO, module.__name__)
    caplog.clear()
    listener = Mock()
    coordinator.async_add_listener(listener)
    device.live.error = CannotConnect("no route")
    await device.live.send(CannotConnect("silent for 10 s"))
    assert not coordinator.last_update_success
    assert listener.call_count == 1
    await wait(hass, 1.1)
    await wait(hass, 2.1)
    assert device.live.attempts == 3
    assert listener.call_count == 1

    device.live.error = None
    device.state = State(on=False, brightness=1)
    device.info = replace(device.info, version="0.2.0")
    device.presets = (Preset(name="Evening"),)
    client.get_effect_schema.reset_mock()
    await wait(hass, 4.1)
    assert coordinator.last_update_success
    assert coordinator.data.state == device.state
    assert coordinator.data.info.version == "0.2.0"
    assert coordinator.data.presets == device.presets
    client.get_effect_schema.assert_not_called()
    assert [record.message for record in caplog.records if record.name == module.__name__] == [
        "The connection to Shelf is lost: silent for 10 s",
        "Shelf is connected again",
    ]


async def test_growing_pauses(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """1, 2, 4, 8, 16, 30 and 30 seconds. An announcement starts an attempt at once."""
    device.live.error = CannotConnect("no route")
    await device.live.send(CannotConnect("silent"))
    for count, pause in enumerate([1, 2, 4, 8, 16, 30, 30], start=1):
        if pause > 2:
            await wait(hass, pause - 1.5)
            assert device.live.attempts == count
        await wait(hass, pause + 0.1)
        assert device.live.attempts == count + 1

    coordinator.async_connect_now()
    await idle()
    assert device.live.attempts == 9
    await wait(hass, 1.1)
    assert device.live.attempts == 10


async def test_another_device_later(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """The id is checked at each attempt."""
    device.info = replace(device.info, id="ffffffffffff")
    await device.live.send(CannotConnect("silent"))
    await wait(hass, 1.1)
    assert coordinator.connection == "lost"
    assert device.live.attempts == 1


async def test_refresh_finds_another_device(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """Then `/ws` does not count any more either, whatever it brings."""
    right = device.info
    device.info = replace(right, id="ffffffffffff")

    async def get_info() -> DeviceInfo:
        # It is there when the refresh ends, so it comes before the connection does.
        device.live._messages.put_nowait(TELEMETRY)
        return device.info

    client.get_info.side_effect = get_info
    await coordinator.async_refresh()
    await idle()
    assert coordinator.connection == "lost"
    assert not coordinator.last_update_success
    async with coordinator.lock:
        with pytest.raises(HomeAssistantError):
            await coordinator.async_set_state(brightness=7)
    client.set_state.assert_not_called()

    device.info = right
    await wait(hass, 1.1)
    assert coordinator.connection == "live"
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=7)
    assert coordinator.data.state.brightness == 7


async def test_lost_while_a_change_is_made(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """An answer does not make a lost device available."""

    async def set_state(**_: Any) -> State:
        await device.live.send(CannotConnect("silent"))
        return State(on=True, brightness=10)

    client.set_state.side_effect = set_state
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=10)
    assert coordinator.connection == "lost"
    assert not coordinator.last_update_success


async def test_lost_before_a_change(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """An action that has waited is not sent to who has the address now."""
    entity = LumicoreEntity(coordinator)
    async with coordinator.lock:
        action = hass.async_create_task(
            entity.async_request_call(coordinator.async_set_relay(1, True))
        )
        device.info = replace(device.info, id="ffffffffffff")
        await device.live.send(CannotConnect("silent"))
    with pytest.raises(HomeAssistantError) as caught:
        await action
    assert caught.value.translation_key == "cannot_connect"
    client.set_relay.assert_not_called()


async def test_lost_between_two_changes(
    coordinator: LumicoreCoordinator, device: FakeState, client: AsyncMock
) -> None:
    """The rest of an action is not sent either."""

    async def set_state(**_: Any) -> State:
        await device.live.send(CannotConnect("silent"))
        return State(on=True, brightness=10)

    client.set_state.side_effect = set_state
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=10)
        with pytest.raises(HomeAssistantError):
            await coordinator.async_set_segment(0, brightness=10)
    client.set_segment.assert_not_called()


async def test_refresh_while_lost(
    hass: HomeAssistant, coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """Somebody who asks for a refresh gets an attempt to connect."""
    await device.live.send(CannotConnect("silent"))
    await coordinator.async_refresh()
    await idle()
    assert coordinator.connection == "live"
    assert coordinator.last_update_success


async def test_bug_is_not_the_end(
    hass: HomeAssistant,
    coordinator: LumicoreCoordinator,
    device: FakeState,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An error that nobody has thought of is logged, and the connection made again."""
    await device.live.send(RuntimeError("oops"))
    assert "Unexpected error in the connection to Shelf" in caplog.text
    await wait(hass, 1.1)
    assert coordinator.connection == "live"
    caplog.clear()


# No place on /ws


async def test_polling(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Without a place HA polls, and tries again each minute."""
    device.live.error = LiveFull("1013")
    await setup(hass, entry)
    coordinator = entry.runtime_data
    assert coordinator.connection == "polling"
    assert coordinator.data.telemetry is None

    client.reset_mock()
    device.state = State(on=False, brightness=2)
    device.segments = (segment(0, "flow"),)
    await wait(hass, module.POLL_INTERVAL + 0.1)
    assert names(client) == [
        "get_info",
        "get_state",
        "get_segments",
        "get_relays",
        "get_effect_schema",
    ]
    assert coordinator.data.state == device.state
    assert set(coordinator.data.schemas) == {"flow"}

    async with coordinator.lock:
        await coordinator.async_set_state(brightness=20)
    assert coordinator.data.state.brightness == 20

    for _ in range(module.POLLS - 2):
        await wait(hass, module.POLL_INTERVAL + 0.1)
    assert device.live.attempts == 1
    device.live.error = None
    await wait(hass, module.POLL_INTERVAL + 0.1)
    assert device.live.attempts == 2
    assert coordinator.connection == "live"
    assert coordinator.data.telemetry == device.telemetry


async def test_lost_while_polling(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A poll without an answer is a lost connection."""
    device.live.error = LiveFull("1013")
    await setup(hass, entry)
    read = client.get_state.side_effect
    client.get_state.side_effect = CannotConnect("no route")
    await wait(hass, module.POLL_INTERVAL + 0.1)
    assert not entry.runtime_data.last_update_success
    client.get_state.side_effect = read
    await wait(hass, 1.1)
    assert entry.runtime_data.last_update_success
    assert entry.runtime_data.connection == "polling"


async def test_another_device_while_polling(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Its state is never shown, and an action that waits for a refresh does not reach it."""
    device.live.error = LiveFull("1013")
    await setup(hass, entry)
    coordinator = entry.runtime_data
    device.info = replace(device.info, id="ffffffffffff")
    device.state = State(on=False, brightness=3)

    async def change() -> None:
        async with coordinator.lock:
            await coordinator.async_set_state(brightness=7)

    refreshing = asyncio.create_task(coordinator.async_refresh())
    changing = asyncio.create_task(change())
    await refreshing
    with pytest.raises(HomeAssistantError):
        await changing
    client.set_state.assert_not_called()
    await wait(hass, module.POLL_INTERVAL + 0.1)
    assert coordinator.connection == "lost"
    assert coordinator.data.state.brightness == 40


async def test_poll_does_not_undo_a_change(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """A change waits for a poll that is reading."""
    device.live.error = LiveFull("1013")
    await setup(hass, entry)
    coordinator = entry.runtime_data
    go_on = asyncio.Event()

    async def slow_relays() -> tuple[Relay, ...]:
        await go_on.wait()
        return ()

    client.get_relays.side_effect = slow_relays
    async_poll = asyncio.create_task(wait(hass, module.POLL_INTERVAL + 0.1))
    await async_poll
    assert coordinator.lock.locked()

    async def change() -> None:
        async with coordinator.lock:
            await coordinator.async_set_state(brightness=7)

    changing = asyncio.create_task(change())
    await idle()
    client.set_state.assert_not_called()
    go_on.set()
    await changing
    assert coordinator.data.state.brightness == 7


# Entities


async def test_telemetry_is_not_written(
    coordinator: LumicoreCoordinator, device: FakeState
) -> None:
    """No entity writes its state for telemetry, also not once. Those that show it are off."""
    with patch.object(Entity, "async_write_ha_state", autospec=True) as write:
        await device.live.send(TELEMETRY)
        write.assert_not_called()
        await device.live.send(State(on=True, brightness=3))
        write.assert_called()
        write.reset_mock()
        await device.live.send(replace(TELEMETRY, uptime_s=4))
        write.assert_not_called()
        await device.live.send(CannotConnect("silent"))
        write.assert_called()
