"""The telemetry of a device (DESIGN.md §5)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfElectricCurrent, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.dt import utcnow

from .client import Telemetry
from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreTelemetryEntity

PARALLEL_UPDATES = 0

RESTART_TOLERANCE = timedelta(minutes=1)


@dataclass(frozen=True, kw_only=True)
class LumicoreSensorDescription(SensorEntityDescription):
    """A sensor with a number from the telemetry."""

    value: Callable[[Telemetry], int]


SENSORS = (
    LumicoreSensorDescription(
        key="estimated_current",
        translation_key="estimated_current",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        value=lambda telemetry: telemetry.estimated_ma,
    ),
    LumicoreSensorDescription(
        key="fps",
        translation_key="fps",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="fps",
        value=lambda telemetry: round(telemetry.fps),
    ),
    LumicoreSensorDescription(
        key="free_heap",
        translation_key="free_heap",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KILOBYTES,
        suggested_display_precision=1,
        value=lambda telemetry: telemetry.free_heap,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add all sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            *(LumicoreSensor(coordinator, description) for description in SENSORS),
            LumicoreLastRestart(coordinator),
        ]
    )


class LumicoreSensor(LumicoreTelemetryEntity, SensorEntity):
    """A number from the telemetry."""

    entity_description: LumicoreSensorDescription

    def __init__(
        self, coordinator: LumicoreCoordinator, description: LumicoreSensorDescription
    ) -> None:
        """The key is also that of the unique ID."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | None:
        """The newest value."""
        telemetry = self.coordinator.data.telemetry
        return self.entity_description.value(telemetry) if telemetry else None


class LumicoreLastRestart(LumicoreTelemetryEntity, SensorEntity):
    """When the device started. It says only for how long it has been running."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_restart"

    def __init__(self, coordinator: LumicoreCoordinator) -> None:
        """Compute the first value."""
        super().__init__(coordinator, "last_restart")
        self._telemetry: Telemetry | None = None
        self._restart: datetime | None = None
        self._compute()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Compute it when telemetry arrives, not when it is written."""
        self._compute()
        super()._handle_coordinator_update()

    @callback
    def _compute(self) -> None:
        telemetry = self.coordinator.data.telemetry
        # The same telemetry comes again with every other change, and is older then.
        if telemetry is None or telemetry is self._telemetry:
            return
        self._telemetry = telemetry
        restart = utcnow() - timedelta(seconds=telemetry.uptime_s)
        if self._restart is None or abs(restart - self._restart) > RESTART_TOLERANCE:
            self._restart = restart

    @property
    def native_value(self) -> datetime | None:
        """The time, which stays the same until the device restarts."""
        return self._restart if self.coordinator.data.telemetry else None
