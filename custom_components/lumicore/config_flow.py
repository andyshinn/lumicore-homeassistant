"""Adding a device (DESIGN.md §3)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class LumicoreConfigFlow(ConfigFlow, domain=DOMAIN):
    """Not written yet."""

    VERSION = 1
