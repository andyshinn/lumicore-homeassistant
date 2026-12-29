"""Relays as switches."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import ApiError, CannotConnect, Relay

from .conftest import DEVICE_ID, FakeState, setup

ENTITY = "switch.shelf_fan"
POWER = Relay(index=0, name="Strip power", manual=False, on=True, target=True)
FAN = Relay(index=1, name="Fan", manual=True, on=False, target=False)


@pytest.fixture(autouse=True)
def relays(device: FakeState) -> None:
    """Every test starts with one relay of each kind."""
    device.relays = (POWER, FAN)


async def switch(hass: HomeAssistant, service: str) -> None:
    """Use the switch."""
    await hass.services.async_call(SWITCH_DOMAIN, service, {"entity_id": ENTITY}, blocking=True)


def get(hass: HomeAssistant) -> State:
    """The state, which must exist."""
    found = hass.states.get(ENTITY)
    assert found is not None
    return found


async def test_switch(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Only the manual relay has a switch."""
    await setup(hass, entry)
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == [ENTITY]
    registered = entity_registry.async_get(ENTITY)
    assert registered is not None
    assert registered.unique_id == f"{DEVICE_ID}_relay_1"

    await switch(hass, SERVICE_TURN_ON)
    client.set_relay.assert_awaited_once_with(1, True)
    assert get(hass).state == STATE_ON
    await switch(hass, SERVICE_TURN_OFF)
    client.set_relay.assert_awaited_with(1, False)
    assert get(hass).state == STATE_OFF


async def test_delay(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """During a delay the switch shows what was asked for."""
    await setup(hass, entry)
    client.set_relay.side_effect = None
    client.set_relay.return_value = replace(FAN, on=False, target=True)
    await switch(hass, SERVICE_TURN_ON)
    assert get(hass).state == STATE_ON


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (ApiError(409, "follows_light", "this relay follows the light"), "refused"),
        (CannotConnect("no answer"), "cannot_connect"),
    ],
)
async def test_errors(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, error: Exception, key: str
) -> None:
    """The user sees an error, and the switch stays as it was."""
    await setup(hass, entry)
    client.set_relay.side_effect = error
    with pytest.raises(HomeAssistantError) as caught:
        await switch(hass, SERVICE_TURN_ON)
    assert caught.value.translation_key == key
    assert get(hass).state == STATE_OFF


@pytest.mark.parametrize("later", [(POWER,), (POWER, replace(FAN, manual=False)), ()])
async def test_relays_come_and_go(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    later: tuple[Relay, ...],
) -> None:
    """A relay appears without a reload, and is unavailable when it is gone."""
    device.relays = later
    await setup(hass, entry)
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)

    device.relays = (POWER, FAN)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert get(hass).state == STATE_OFF

    device.relays = later
    await entry.runtime_data.async_refresh()
    assert get(hass).state == STATE_UNAVAILABLE

    device.relays = (POWER, replace(FAN, name="Pump", target=True))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert get(hass).state == STATE_ON
    assert get(hass).name == "Shelf Pump"
    assert hass.states.async_entity_ids(SWITCH_DOMAIN) == [ENTITY]


async def test_toggle_twice(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """The second one sees what the first one has changed, although both wait at the same time."""
    await setup(hass, entry)
    async with entry.runtime_data.lock:
        waiting = [asyncio.create_task(switch(hass, "toggle")) for _ in range(2)]
        await asyncio.sleep(0.01)
    await asyncio.gather(*waiting)
    assert [each.args for each in client.set_relay.await_args_list] == [(1, True), (1, False)]
