"""Setting up a device and forgetting it."""

from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import ApiError, CannotConnect

from .conftest import FakeState, segment, setup


async def test_load_and_unload(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """The data is there after the setup."""
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.data.name == "Shelf"
    assert entry.runtime_data.data.schemas["fire"].palette_key == "palette"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_retry(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """A device that does not answer is tried again."""
    client.get_info.side_effect = CannotConnect("no route")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_changes_show_at_once(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The answer to a change is the new state, and brings the parameters of a new effect."""
    device.segments = (segment(0), segment(1))
    await setup(hass, entry)
    coordinator = entry.runtime_data

    await coordinator.async_set_state(brightness=10)
    assert coordinator.data.state.brightness == 10

    await coordinator.async_set_segment(1, effect="solid", params={"color": "#0000ff"})
    assert [each.effect for each in coordinator.data.segments] == ["fire", "solid"]
    assert coordinator.data.segments[1].params["color"] == "#0000ff"
    assert set(coordinator.data.schemas) == {"fire", "solid"}


async def test_refused(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """The message of the device reaches the user, and nothing changes."""
    await setup(hass, entry)
    client.set_state.side_effect = ApiError(400, "out_of_range", "must be 0 to 255", "brightness")
    with pytest.raises(HomeAssistantError) as caught:
        await entry.runtime_data.async_set_state(brightness=300)
    assert caught.value.translation_placeholders == {"error": "brightness: must be 0 to 255"}
    assert entry.runtime_data.data.state.brightness == 40
