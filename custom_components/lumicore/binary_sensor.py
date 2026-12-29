"""Whether an effect fails, and whether the power limit is active (DESIGN.md §2)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreEntity, LumicoreTelemetryEntity
from .names import segment_name

PARALLEL_UPDATES = 0

ATTR_ERRORS = "errors"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add both."""
    coordinator = entry.runtime_data
    async_add_entities([LumicoreEffectProblem(coordinator), LumicorePowerLimited(coordinator)])


class LumicoreEffectProblem(LumicoreEntity, BinarySensorEntity):
    """On while the script of a segment has failed, which only looks like a dark strip."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "effect_problem"

    def __init__(self, coordinator: LumicoreCoordinator) -> None:
        """There is one for all segments."""
        super().__init__(coordinator, "effect_problem")

    @property
    def is_on(self) -> bool:
        """Whether any segment has an error."""
        return any(segment.error is not None for segment in self.coordinator.data.segments)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which segments, and what the device says about them."""
        return {
            ATTR_ERRORS: [
                {"segment": segment_name(segment), "error": segment.error}
                for segment in self.coordinator.data.segments
                if segment.error is not None
            ]
        }


class LumicorePowerLimited(LumicoreTelemetryEntity, BinarySensorEntity):
    """On while the power limit makes the picture darker."""

    _attr_translation_key = "power_limited"

    def __init__(self, coordinator: LumicoreCoordinator) -> None:
        """There is one for the whole device."""
        super().__init__(coordinator, "power_limited")

    @property
    def is_on(self) -> bool | None:
        """What the last telemetry says."""
        telemetry = self.coordinator.data.telemetry
        return telemetry.limited if telemetry else None
