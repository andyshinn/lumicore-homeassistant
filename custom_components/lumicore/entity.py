"""What all entities have in common."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import Segment
from .const import DOMAIN
from .coordinator import LumicoreCoordinator


class LumicoreEntity(CoordinatorEntity[LumicoreCoordinator]):
    """An entity of a device. `key` is the part of the unique ID after the device's id."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: LumicoreCoordinator, key: str | None = None) -> None:
        """Read what does not change."""
        super().__init__(coordinator)
        data = coordinator.data
        self._attr_unique_id = f"{data.info.id}_{key}" if key else data.info.id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, data.info.id)},
            connections={(CONNECTION_NETWORK_MAC, format_mac(data.info.id))},
            name=data.name,
            manufacturer="Lumicore",
            model=data.info.chip,
            sw_version=data.info.version,
        )


class LumicoreSegmentEntity(LumicoreEntity):
    """An entity of one segment. It is unavailable while the layout has no such segment."""

    def __init__(
        self, coordinator: LumicoreCoordinator, index: int, key: str | None = None
    ) -> None:
        """`key` comes after the segment in the unique ID."""
        super().__init__(coordinator, f"segment_{index}" + (f"_{key}" if key else ""))
        self.index = index

    @property
    def segment(self) -> Segment | None:
        """The segment, if there is one."""
        segments = self.coordinator.data.segments
        return segments[self.index] if self.index < len(segments) else None

    @property
    def available(self) -> bool:
        """Whether the device answers and has the segment."""
        return super().available and self.segment is not None
