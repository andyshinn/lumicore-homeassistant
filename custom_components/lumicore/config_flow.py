"""Adding a device, and changing its address (DESIGN.md §3)."""

from __future__ import annotations

import logging
import string
from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryState, ConfigFlow
from homeassistant.config_entries import ConfigFlowResult as Result
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from yarl import URL

from .client import DEFAULT_PORT, LumicoreClient, LumicoreError, UnsupportedFirmware
from .const import DOMAIN
from .coordinator import LumicoreConfigEntry, check_effects

_LOGGER = logging.getLogger(__name__)

API = "/api/v1"
SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
    }
)


def _address(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Host and port, also if the host was copied from a browser."""
    host, port = user_input[CONF_HOST].strip(), user_input[CONF_PORT]
    try:
        url = URL(host if "://" in host else f"http://{host}")
        host, port = url.host or host, url.explicit_port or port
    except ValueError:
        pass  # such as an IPv6 address without brackets
    return {CONF_HOST: host, CONF_PORT: port}


def _plain(name: str) -> str:
    """A name in a description, which Home Assistant shows as Markdown."""
    escapes = {ord(char): f"\\{char}" for char in string.punctuation}
    return " ".join(name.split()).translate(escapes)


class LumicoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Every address is asked who it is before it is stored."""

    VERSION = 1

    _found: dict[str, Any]
    _name: str

    async def _ask(self, address: Mapping[str, Any]) -> tuple[str, str]:
        """The id and the name of the device. Raises if it cannot be used."""
        client = LumicoreClient(
            async_get_clientsession(self.hass), address[CONF_HOST], address[CONF_PORT]
        )
        info = await client.get_info()
        # Old firmware lacks something in both (DESIGN.md §8).
        await client.get_segments()
        check_effects(await client.get_effects())
        return info.id, await client.get_name()

    async def _ask_for_form(
        self, address: Mapping[str, Any]
    ) -> tuple[tuple[str, str] | None, dict[str, str]]:
        """The same, or an error to show in the form."""
        try:
            return await self._ask(address), {}
        except UnsupportedFirmware:
            error = "unsupported_firmware"
        except LumicoreError:
            error = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error")
            error = "unknown"
        return None, {"base": error}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> Result:
        """Add a device by its address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = _address(user_input)
            device, errors = await self._ask_for_form(address)
            if device:
                device_id, name = device
                await self.async_set_unique_id(device_id, raise_on_progress=False)
                self._abort_if_unique_id_configured(updates=address)
                return self.async_create_entry(title=name, data=address)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> Result:
        """Change the address of a device."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            address = _address(user_input)
            device, errors = await self._ask_for_form(address)
            if device:
                await self.async_set_unique_id(device[0], raise_on_progress=False)
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(entry, data_updates=address)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input or entry.data),
            errors=errors,
            description_placeholders={"name": _plain(entry.title)},
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> Result:
        """A device has announced itself, or something that claims to be one."""
        device_id = discovery_info.properties.get("id")
        if not device_id or discovery_info.properties.get("api") != API:
            return self.async_abort(reason="unknown_announcement")
        self._found = {
            CONF_HOST: discovery_info.host,
            CONF_PORT: discovery_info.port or DEFAULT_PORT,
        }
        await self.async_set_unique_id(device_id)
        entry: LumicoreConfigEntry | None = (
            self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, device_id)
        )
        if entry and entry.source == SOURCE_IGNORE:
            return self.async_abort(reason="already_configured")
        if entry and self._found.items() <= entry.data.items():
            if entry.state is ConfigEntryState.LOADED:
                entry.runtime_data.async_connect_now()
            self._abort_if_unique_id_configured()

        try:
            found_id, self._name = await self._ask(self._found)
        except UnsupportedFirmware:
            return self.async_abort(reason="unsupported_firmware")
        except LumicoreError:
            return self.async_abort(reason="cannot_connect")
        if found_id != device_id:
            return self.async_abort(reason="unique_id_mismatch")
        self._abort_if_unique_id_configured(updates=self._found)

        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input: dict[str, Any] | None = None) -> Result:
        """Add the device if the user wants it."""
        if user_input is not None:
            return self.async_create_entry(title=self._name, data=self._found)
        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={
                "name": _plain(self._name),
                "host": self._found[CONF_HOST],
            },
        )
