"""Adding a device, and changing its address (DESIGN.md §3)."""

from collections.abc import Generator
from dataclasses import replace
from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import (
    ApiError,
    BadAnswer,
    CannotConnect,
    UnsupportedFirmware,
)
from custom_components.lumicore.config_flow import _address, _plain
from custom_components.lumicore.const import DOMAIN

from .conftest import DEVICE_ID, FakeState, idle, setup

OTHER = "ffffffffffff"
ADDRESS = {CONF_HOST: "192.0.2.10", CONF_PORT: 80}
NEW_ADDRESS = {CONF_HOST: "192.0.2.77", CONF_PORT: 80}

ERRORS = pytest.mark.parametrize(
    ("method", "error", "reason"),
    [
        ("get_info", CannotConnect("no route"), "cannot_connect"),
        ("get_info", BadAnswer("id is missing"), "cannot_connect"),
        ("get_name", ApiError(503, "busy", "try again"), "cannot_connect"),
        ("get_segments", UnsupportedFirmware("no power"), "unsupported_firmware"),
    ],
)


@pytest.fixture(autouse=True)
def created(client: AsyncMock) -> Generator[AsyncMock]:
    """The clients that were made, with their addresses."""
    with patch(
        "custom_components.lumicore.config_flow.LumicoreClient", return_value=client
    ) as made:
        yield made


def announcement(host: str = "192.0.2.10", **properties: Any) -> ZeroconfServiceInfo:
    """What mDNS says."""
    address = ip_address(host)
    return ZeroconfServiceInfo(
        ip_address=address,
        ip_addresses=[address],
        port=80,
        hostname="lumicore.local.",
        type="_lumicore._tcp.local.",
        name="Shelf._lumicore._tcp.local.",
        properties={"id": DEVICE_ID, "version": "0.1.0", "api": "/api/v1", **properties},
    )


async def discover(hass: HomeAssistant, info: ZeroconfServiceInfo) -> ConfigFlowResult:
    """Let a device announce itself."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )
    await hass.async_block_till_done()
    return result


async def enter(hass: HomeAssistant, address: dict[str, Any]) -> ConfigFlowResult:
    """Enter an address."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    return await submit(hass, result, address)


async def submit(
    hass: HomeAssistant, form: ConfigFlowResult, data: dict[str, Any]
) -> ConfigFlowResult:
    """Send a form."""
    result = await hass.config_entries.flow.async_configure(form["flow_id"], data)
    await hass.async_block_till_done()
    return result


# mDNS


async def test_discovery(hass: HomeAssistant, device: FakeState) -> None:
    """The user only confirms."""
    result = await discover(hass, announcement())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["description_placeholders"] == {"name": "Shelf", "host": "192.0.2.10"}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Shelf"
    assert result["data"] == ADDRESS
    assert result["result"].unique_id == DEVICE_ID
    assert result["result"].state is ConfigEntryState.LOADED


@ERRORS
async def test_discovery_fails(
    hass: HomeAssistant, client: AsyncMock, method: str, error: Exception, reason: str
) -> None:
    """Nothing is offered that cannot be used."""
    getattr(client, method).side_effect = error
    result = await discover(hass, announcement())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_discovery_of_another_device(hass: HomeAssistant, device: FakeState) -> None:
    """Who answers must be who was announced."""
    device.info = replace(device.info, id=OTHER)
    result = await discover(hass, announcement())
    assert result["reason"] == "unique_id_mismatch"


@pytest.mark.parametrize("properties", [{"api": "/api/v2"}, {"api": None}, {"id": None}])
async def test_unknown_announcement(
    hass: HomeAssistant, client: AsyncMock, properties: dict[str, Any]
) -> None:
    """A device with another API is not even asked."""
    result = await discover(hass, announcement(**properties))
    assert result["reason"] == "unknown_announcement"
    client.get_info.assert_not_called()


async def test_new_address(hass: HomeAssistant, entry: MockConfigEntry, created: AsyncMock) -> None:
    """A known device is found at another address."""
    await setup(hass, entry)
    old = entry.runtime_data
    result = await discover(hass, announcement("192.0.2.77"))
    assert result["reason"] == "already_configured"
    assert created.call_args.args[1:] == ("192.0.2.77", 80)
    assert entry.data == NEW_ADDRESS
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not old


async def test_new_address_of_somebody_else(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeState
) -> None:
    """An announcement alone does not move an entry."""
    await setup(hass, entry)
    device.info = replace(device.info, id=OTHER)
    result = await discover(hass, announcement("192.0.2.77"))
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == ADDRESS


async def test_announcement_connects(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeState, client: AsyncMock
) -> None:
    """A lost device that announces itself is tried at once."""
    await setup(hass, entry)
    await device.live.send(CannotConnect("silent"))
    assert entry.runtime_data.connection == "lost"
    result = await discover(hass, announcement())
    await idle()
    assert result["reason"] == "already_configured"
    assert entry.runtime_data.connection == "live"


async def test_announcement_retries_the_setup(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The same for a device that was not there at the start."""
    device.live.error = CannotConnect("no route")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    device.live.error = None
    await discover(hass, announcement())
    assert entry.state is ConfigEntryState.LOADED


async def test_ignored(hass: HomeAssistant, client: AsyncMock) -> None:
    """A device that the user has ignored stays so, but can be added by its address."""
    MockConfigEntry(domain=DOMAIN, unique_id=DEVICE_ID, source=SOURCE_IGNORE, data={}).add_to_hass(
        hass
    )
    result = await discover(hass, announcement())
    assert result["reason"] == "already_configured"
    client.get_info.assert_not_called()

    result = await enter(hass, ADDRESS)
    assert result["type"] is FlowResultType.CREATE_ENTRY


# By address


async def test_by_address(hass: HomeAssistant) -> None:
    """The id comes from the device."""
    result = await enter(hass, {CONF_HOST: " http://lumicore.local/ ", CONF_PORT: 80})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Shelf"
    assert result["data"] == {CONF_HOST: "lumicore.local", CONF_PORT: 80}
    assert result["result"].unique_id == DEVICE_ID


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("192.0.2.1", ("192.0.2.1", 80)),
        ("192.0.2.1:8080", ("192.0.2.1", 8080)),
        ("http://lumicore.local:81/x", ("lumicore.local", 81)),
        ("[2001:db8::1]", ("2001:db8::1", 80)),
        ("2001:db8::1", ("2001:db8::1", 80)),
    ],
)
def test_address(host: str, expected: tuple[str, int]) -> None:
    """What users type."""
    result = _address({CONF_HOST: host, CONF_PORT: 80})
    assert (result[CONF_HOST], result[CONF_PORT]) == expected


@ERRORS
async def test_by_address_fails(
    hass: HomeAssistant, client: AsyncMock, method: str, error: Exception, reason: str
) -> None:
    """The form stays, and works when the device does."""
    with patch.object(client, method, side_effect=error):
        result = await enter(hass, ADDRESS)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    result = await submit(hass, result, ADDRESS)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_firmware_without_solid(hass: HomeAssistant, device: FakeState) -> None:
    """It has the fields of the segments, but not the effect that shows a colour."""
    effects = device.effects
    device.effects = tuple(each for each in effects if each.slug != "solid")
    result = await enter(hass, ADDRESS)
    assert result["errors"] == {"base": "unsupported_firmware"}
    device.effects = effects
    result = await submit(hass, result, ADDRESS)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_unexpected_error(hass: HomeAssistant, client: AsyncMock) -> None:
    """A bug shows as one."""
    client.get_info.side_effect = RuntimeError("oops")
    result = await enter(hass, ADDRESS)
    assert result["errors"] == {"base": "unknown"}


async def test_known_device_by_address(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """There is one entry for each device, and it gets the address that works."""
    await setup(hass, entry)
    result = await enter(hass, NEW_ADDRESS)
    assert result["reason"] == "already_configured"
    assert entry.data == NEW_ADDRESS


# Reconfigure


async def test_reconfigure(hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock) -> None:
    """The same device at another address, after a first try that fails."""
    await setup(hass, entry)
    form = await entry.start_reconfigure_flow(hass)
    assert form["step_id"] == "reconfigure"
    with patch.object(client, "get_info", side_effect=CannotConnect("no route")):
        form = await submit(hass, form, NEW_ADDRESS)
    assert form["errors"] == {"base": "cannot_connect"}
    result = await submit(hass, form, NEW_ADDRESS)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == NEW_ADDRESS
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure_to_another_device(
    hass: HomeAssistant, entry: MockConfigEntry, device: FakeState
) -> None:
    """The entry stays with its device."""
    await setup(hass, entry)
    device.info = replace(device.info, id=OTHER)
    form = await entry.start_reconfigure_flow(hass)
    result = await submit(hass, form, NEW_ADDRESS)
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == ADDRESS


def test_names_are_text() -> None:
    """A name that anybody can announce does not become a link."""
    assert _plain("Shelf 2") == "Shelf 2"
    assert _plain("[a](http://x)\n<b>") == r"\[a\]\(http\:\/\/x\) \<b\>"
