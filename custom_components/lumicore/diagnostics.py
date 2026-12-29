"""What a user can download to report a problem."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import LumicoreConfigEntry

TO_REDACT = {CONF_HOST, "id"}
"""DESIGN.md §6. The network name and the hostname are never read."""


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LumicoreConfigEntry
) -> dict[str, Any]:
    """Everything that is known about the device, without what tells whose it is."""
    coordinator = entry.runtime_data
    error = coordinator.last_exception
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "connection": coordinator.connection,
        # Only the kind: the text can have the address in it.
        "last_error": type(error).__name__ if error else None,
        "device": async_redact_data(asdict(coordinator.data), TO_REDACT),
    }
