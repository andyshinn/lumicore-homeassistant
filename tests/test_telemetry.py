"""Sensors and binary sensors."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import CannotConnect, LiveFull
from custom_components.lumicore.coordinator import LumicoreCoordinator

from .conftest import DEVICE_ID, FakeState, segment, setup

CURRENT = "sensor.shelf_estimated_current"
RESTART = "sensor.shelf_last_restart"
LIMITED = "binary_sensor.shelf_power_limit_active"
PROBLEM = "binary_sensor.shelf_effect_problem"


def get(hass: HomeAssistant, entity_id: str) -> State:
    """The state, which must exist."""
    found = hass.states.get(entity_id)
    assert found is not None
    return found


@pytest.fixture
def all_enabled() -> Any:
    """Enable the entities that are off by default."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock(return_value=True),
    ):
        yield


@pytest.fixture
def push(entry: MockConfigEntry, device: FakeState) -> Callable[..., None]:
    """Let telemetry arrive, as from the live connection."""

    def push(**changes: Any) -> None:
        coordinator: LumicoreCoordinator = entry.runtime_data
        device.telemetry = replace(device.telemetry, **changes)
        coordinator.async_set_updated_data(replace(coordinator.data, telemetry=device.telemetry))

    return push


async def test_defaults(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Telemetry is off until the user wants it. All of it is diagnostic."""
    await setup(hass, entry)
    found = {
        each.unique_id: each.disabled
        for each in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if each.entity_category is EntityCategory.DIAGNOSTIC
    }
    assert found == {
        f"{DEVICE_ID}_effect_problem": False,
        f"{DEVICE_ID}_power_limited": True,
        f"{DEVICE_ID}_estimated_current": True,
        f"{DEVICE_ID}_fps": True,
        f"{DEVICE_ID}_free_heap": True,
        f"{DEVICE_ID}_last_restart": True,
    }


@pytest.mark.usefixtures("all_enabled")
async def test_values(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every value has its unit."""
    freezer.move_to("2026-12-28T12:00:00+00:00")
    await setup(hass, entry)
    values = {
        entity_id: (
            get(hass, entity_id).state,
            get(hass, entity_id).attributes.get("unit_of_measurement"),
        )
        for entity_id in hass.states.async_entity_ids("sensor")
    }
    assert values == {
        CURRENT: ("169", "mA"),
        "sensor.shelf_frame_rate": ("60", "fps"),
        "sensor.shelf_free_memory": ("97.608", "kB"),
        RESTART: ("2026-12-28T10:47:57+00:00", None),
    }
    assert get(hass, LIMITED).state == STATE_OFF


@pytest.mark.usefixtures("all_enabled")
async def test_written_every_30_seconds(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    push: Callable[..., None],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Telemetry comes every 2 s, and each entity shows the newest one every 30 s."""
    await setup(hass, entry)
    for second in range(2, 62, 2):
        freezer.tick(2)
        push(estimated_ma=second, limited=second % 4 == 2, uptime_s=4323 + second)
        written = second // 30 * 30
        assert get(hass, CURRENT).state == str(written or 169)
        assert get(hass, LIMITED).state == (STATE_ON if written == 30 else STATE_OFF)


@pytest.mark.usefixtures("all_enabled")
async def test_never_late(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    push: Callable[..., None],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that goes or returns shows at once."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    freezer.tick(2)
    client.get_info.side_effect = CannotConnect("no answer")
    await coordinator.async_refresh()
    for entity_id in (CURRENT, RESTART, LIMITED, PROBLEM):
        assert get(hass, entity_id).state == STATE_UNAVAILABLE

    freezer.tick(2)
    push(estimated_ma=7, limited=True)
    assert get(hass, CURRENT).state == "7"
    assert get(hass, LIMITED).state == STATE_ON


@pytest.mark.usefixtures("all_enabled")
async def test_without_telemetry(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    push: Callable[..., None],
    device: FakeState,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The values are unknown, not unavailable, and come back at once."""
    device.live.error = LiveFull("no place")
    await setup(hass, entry)
    for entity_id in (CURRENT, RESTART, LIMITED):
        assert get(hass, entity_id).state == STATE_UNKNOWN
    push()
    assert get(hass, CURRENT).state == "169"
    before = get(hass, RESTART).state
    assert before != STATE_UNKNOWN

    freezer.tick(3)
    await entry.runtime_data.async_refresh()
    for entity_id in (CURRENT, RESTART, LIMITED):
        assert get(hass, entity_id).state == STATE_UNKNOWN
    push()
    assert get(hass, RESTART).state == before


@pytest.mark.usefixtures("all_enabled")
async def test_last_restart(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    push: Callable[..., None],
    device: FakeState,
    freezer: FrozenDateTimeFactory,
) -> None:
    """It does not jitter, not even when old telemetry stays for long, and shows a restart."""
    await setup(hass, entry)
    first = get(hass, RESTART).state
    uptime = device.telemetry.uptime_s
    for late in (0, 1, 59, 3):
        freezer.tick(31)
        uptime += 31
        push(uptime_s=uptime - late)
        assert get(hass, RESTART).state == first

    freezer.tick(600)
    coordinator = entry.runtime_data
    async with coordinator.lock:
        await coordinator.async_set_state(brightness=30)
    assert get(hass, RESTART).state == first

    freezer.tick(31)
    push(uptime_s=5)
    assert datetime.fromisoformat(get(hass, RESTART).state) == (
        utcnow() - timedelta(seconds=5)
    ).replace(microsecond=0)


async def test_effect_problem(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The user can see which segment fails, and why."""
    device.segments = (segment(0), segment(1), segment(2, name="Right"))
    await setup(hass, entry)
    assert get(hass, PROBLEM).state == STATE_OFF
    assert get(hass, PROBLEM).attributes["errors"] == []

    device.segments = (
        segment(0),
        segment(1, error="line 3: bad argument"),
        segment(2, name="Right", error="out of memory"),
    )
    await entry.runtime_data.async_refresh()
    assert get(hass, PROBLEM).state == STATE_ON
    assert get(hass, PROBLEM).attributes["errors"] == [
        {"segment": "Segment 2", "error": "line 3: bad argument"},
        {"segment": "Right", "error": "out of memory"},
    ]
