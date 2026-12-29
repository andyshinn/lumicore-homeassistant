"""The connection with the real client, over a socket to the fake device."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore import coordinator as module
from custom_components.lumicore.client import CannotConnect, LumicoreClient
from custom_components.lumicore.client import client as client_module
from custom_components.lumicore.const import DOMAIN

from . import fake_device as fake
from .conftest import setup
from .fake_device import FakeDevice

LIGHT = "light.shelf"
PALETTE = "select.shelf_palette"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait as long as for a real device."""
    monkeypatch.setattr(client_module, "_PAUSES", (0.0, 0.01, 0.02))
    monkeypatch.setattr(client_module, "_TIMEOUT", 0.5)
    monkeypatch.setattr(client_module, "_CONNECT_TIMEOUT", 0.5)
    monkeypatch.setattr(client_module, "_SILENCE", 0.5)
    monkeypatch.setattr(client_module, "_CLOSE_TIMEOUT", 0.1)
    monkeypatch.setattr(module, "FIRST_PAUSE", 0.05)
    monkeypatch.setattr(module, "MAX_PAUSE", 0.1)
    monkeypatch.setattr(module, "READ_AGAIN_AFTER", 0.1)
    monkeypatch.setattr(module, "POLL_INTERVAL", 0.05)


@pytest.fixture
async def device(socket_enabled: None) -> AsyncGenerator[FakeDevice]:
    """A device with one segment that sends quickly."""
    async with FakeDevice(interval=0.02, telemetry_interval=0.1) as device:
        yield device


@pytest.fixture
async def entry(hass: HomeAssistant, device: FakeDevice) -> AsyncGenerator[MockConfigEntry]:
    """An entry for it, which is unloaded before the device stops."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Shelf",
        unique_id=device.id,
        data={CONF_HOST: device.host, CONF_PORT: device.port},
    )
    entry.add_to_hass(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
    await until(lambda: not device.clients)


async def until(condition: Callable[[], bool]) -> None:
    """Wait for something that takes some time."""
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 (nothing tells when)
            await asyncio.sleep(0.01)


def state(hass: HomeAssistant, entity_id: str) -> str | None:
    """The state, or None without the entity."""
    found = hass.states.get(entity_id)
    return found.state if found else None


def record(hass: HomeAssistant, entity_id: str) -> list[tuple[str, object]]:
    """All states from now on, with the effect of a light."""
    seen: list[tuple[str, object]] = []

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if new := event.data["new_state"]:
            seen.append((new.state, new.attributes.get("effect")))

    async_track_state_change_event(hass, entity_id, changed)
    return seen


async def test_start_and_end(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """One request at a time, in the order of the design, and the place is free in the end."""
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert [request.path for request in device.requests] == [
        "/info",
        "/ws",
        "/config",
        "/effects",
        "/palettes",
        "/presets",
        "/effects/fire",
    ]
    assert device.most_at_once == 1
    assert len(device.clients) == 1
    assert state(hass, LIGHT) == STATE_ON
    assert state(hass, PALETTE) == "Heat"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await until(lambda: not device.clients)


async def test_change_of_another_client(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """It shows by itself. The palette of a new effect comes with it."""
    await setup(hass, entry)
    palettes = record(hass, PALETTE)
    other = LumicoreClient(async_get_clientsession(hass), device.host, device.port)
    await other.set_segment(0, effect="flow")
    await until(lambda: state(hass, PALETTE) == "Aurora")
    assert [each for each, _ in palettes] == ["Aurora"]
    await other.set_state(on=False)
    await until(lambda: state(hass, LIGHT) == STATE_OFF)


async def test_own_change(hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice) -> None:
    """The light and the palette go from the old state to the new one, without anything between."""
    await setup(hass, entry)
    lights, palettes = record(hass, LIGHT), record(hass, PALETTE)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": LIGHT, "effect": "Flow"}, blocking=True
    )
    await asyncio.sleep(module.SETTLE_TIME + 0.2)
    assert lights == [(STATE_ON, "Flow")]
    assert [each for each, _ in palettes] == ["Aurora"]


async def test_new_layout(hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice) -> None:
    """A preset of another client changes the lights without a reload."""
    first = device.segments[0]
    device.save_preset(
        "Two", [{**first, "length": 40}, {**first, "start": 40, "length": 20, "name": "End"}]
    )
    await setup(hass, entry)
    other = LumicoreClient(async_get_clientsession(hass), device.host, device.port)
    await other.apply_preset("Two")
    await until(lambda: len(hass.states.async_entity_ids("light")) == 3)
    assert len(entry.runtime_data.data.segments) == 2


async def test_gone_and_back(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """Everything is read again, also what has changed in the meantime."""
    device.save_preset("Evening")
    await setup(hass, entry)
    assert len(hass.states.async_entity_ids("scene")) == 1
    await device.stop()
    await until(lambda: state(hass, LIGHT) == STATE_UNAVAILABLE)
    assert len(hass.states.async_entity_ids("scene")) == 1
    device.state["on"] = False
    device.presets.clear()
    await device.start()
    await until(lambda: state(hass, LIGHT) == STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("scene") == []


async def test_silent(hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice) -> None:
    """As during a firmware update: the connection is open, but nobody answers."""
    await setup(hass, entry)
    device.silent = True
    await until(lambda: state(hass, LIGHT) == STATE_UNAVAILABLE)
    device.silent = False
    await until(lambda: state(hass, LIGHT) == STATE_ON)


async def test_wrong_message(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """The connection is made again. An error of the device is not the end."""
    await setup(hass, entry)
    lights = record(hass, LIGHT)
    await device.push('{"type": "state", "data": {}}')
    await until(lambda: [each for each, _ in lights] == [STATE_UNAVAILABLE, STATE_ON])


async def test_no_place(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    device: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HA polls while four others are connected, and takes a place when one is free."""
    monkeypatch.setattr(module, "POLLS", 2)
    session = async_get_clientsession(hass)
    others = [LumicoreClient(session, device.host, device.port).listen() for _ in range(4)]
    for other in others:
        await anext(other)
    async with aclosing(others[0]), aclosing(others[1]), aclosing(others[2]):
        async with aclosing(others[3]):
            await setup(hass, entry)
            assert entry.runtime_data.connection == "polling"
            assert entry.runtime_data.data.telemetry is None
            device.state["on"] = False
            await until(lambda: state(hass, LIGHT) == STATE_OFF)
            lights = record(hass, LIGHT)
        await until(lambda: entry.runtime_data.data.telemetry is not None)
        assert entry.runtime_data.connection == "live"
        device.state["on"] = True
        await until(lambda: state(hass, LIGHT) == STATE_ON)
        assert STATE_UNAVAILABLE not in [each for each, _ in lights]


@pytest.mark.parametrize(
    "faults",
    [
        [fake.break_off('{"presets": [')],
        [fake.answer(200, "{}")],
        [fake.busy] * 4,
        [fake.drop] * 2,  # aiohttp repeats the first one itself
    ],
)
async def test_unreadable_presets(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice, faults: list[fake.Fault]
) -> None:
    """The scenes stay until there is a whole list."""
    device.save_preset("Evening")
    await setup(hass, entry)
    lengths = []
    entry.runtime_data.async_add_listener(
        lambda: lengths.append(len(entry.runtime_data.data.presets))
    )
    device.next(*faults)
    device.save_preset("Morning")
    await until(lambda: len(hass.states.async_entity_ids("scene")) == 2)
    assert set(lengths) <= {1, 2}
    paths = [request.path for request in device.requests]
    assert paths.count("/presets") > 2


async def test_another_device_while_a_change_waits(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """The change waits for the request that finds it out, and is not sent."""
    asked, answer = asyncio.Event(), asyncio.Event()

    async def other_device(request: web.BaseRequest) -> None:
        if not request.path.endswith("/info"):
            device.next(other_device)
            return
        asked.set()
        await answer.wait()
        device.id = "ffffffffffff"

    session = async_get_clientsession(hass)
    others = [LumicoreClient(session, device.host, device.port).listen() for _ in range(4)]
    for other in others:
        await anext(other)
    await setup(hass, entry)
    coordinator = entry.runtime_data
    assert coordinator.connection == "polling"
    device.next(other_device)
    await asked.wait()
    # Not with the lock of the coordinator, which a poll holds as well.
    change = asyncio.create_task(coordinator.client.set_state(on=False))
    await asyncio.sleep(0.05)
    answer.set()
    with pytest.raises(CannotConnect):
        await change
    assert device.state["on"]
    assert "PATCH" not in [request.method for request in device.requests]
    for other in others:
        await other.aclose()


async def test_unreadable_presets_at_the_start(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeDevice
) -> None:
    """The scenes of the last start would be removed, so the setup fails."""
    device.next(*[fake.obey] * 5, fake.break_off('{"presets": ['))
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
