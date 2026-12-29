"""The actions of the integration (DESIGN.md §5.1)."""

from __future__ import annotations

import probatio
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.light import VALID_TRANSITION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service

from .const import DOMAIN

SERVICE_SET_EFFECT = "set_effect"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register them."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_EFFECT,
        entity_domain=LIGHT_DOMAIN,
        schema=probatio.All(
            cv.make_entity_service_schema(
                {
                    probatio.Optional("effect"): cv.string,
                    probatio.Optional("params"): dict,
                    probatio.Optional("transition"): VALID_TRANSITION,
                }
            ),
            cv.has_at_least_one_key("effect", "params"),
        ),
        func="async_set_effect",
    )
