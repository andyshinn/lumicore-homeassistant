"""What a user can download."""

import json
from unittest.mock import AsyncMock

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.lumicore.client import CannotConnect

from .conftest import DEVICE_ID, FakeState, setup


async def test_diagnostics(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    hass_client: ClientSessionGenerator,
) -> None:
    """The state is there. What tells whose device it is, is not."""
    await setup(hass, entry)
    await device.live.send(CannotConnect("no route to 192.0.2.10"))
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert result["connection"] == "lost"
    assert result["last_error"] == "CannotConnect"
    text = json.dumps(result)
    assert DEVICE_ID not in text
    assert "192.0.2.10" not in text
    assert '"cooling": 55' in text
    assert '"version": "0.1.0"' in text
