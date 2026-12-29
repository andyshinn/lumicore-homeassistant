"""What all entities have in common."""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import replace
from time import monotonic
from typing import Any

from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import Segment
from .const import DOMAIN
from .coordinator import LumicoreCoordinator, LumicoreData

TELEMETRY_INTERVAL = 30.0
"""Seconds between two states that differ only in telemetry."""


class LumicoreEntity(CoordinatorEntity[LumicoreCoordinator]):
    """An entity of a device. `key` is the part of the unique ID after the device's id."""

    _attr_has_entity_name = True
    _shows_telemetry = False
    """Telemetry comes every 2 s. Entities without this do not write their state for it."""
    _last_update: tuple[bool, LumicoreData] | None = None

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

    def _update(self) -> tuple[bool, LumicoreData]:
        """What an entity without telemetry can show."""
        data = replace(self.coordinator.data, telemetry=None)
        return self.coordinator.last_update_success, data

    async def async_added_to_hass(self) -> None:
        """Home Assistant writes the first state right after this."""
        await super().async_added_to_hass()
        self._last_update = self._update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the state, unless there is only new telemetry and the entity shows none."""
        if not self._shows_telemetry:
            if (new := self._update()) == self._last_update:
                return
            self._last_update = new
        super()._handle_coordinator_update()

    async def async_request_call[T](self, coro: Coroutine[Any, Any, T]) -> T:
        """Hold the lock for the whole call of an action.

        Before `async_turn_on`, Home Assistant looks at the state for `toggle` and
        `brightness_step`, and at what a light supports. All of that must be the newest. So the
        methods of entities that carry out an action must not take the lock again.
        """
        async with self.coordinator.lock:
            return await super().async_request_call(coro)


class LumicoreTelemetryEntity(LumicoreEntity):
    """An entity that shows telemetry. It is written less often than telemetry arrives."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _shows_telemetry = True
    _written = 0.0
    _written_kind = (False, False)

    @property
    def _kind(self) -> tuple[bool, bool]:
        """What is never written late: whether there is an answer, and telemetry."""
        return self.available, self.coordinator.data.telemetry is not None

    async def async_added_to_hass(self) -> None:
        """Home Assistant writes the first state right after this."""
        await super().async_added_to_hass()
        self._written, self._written_kind = monotonic(), self._kind

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the newest values, if the last ones are old enough."""
        now, kind = monotonic(), self._kind
        if kind == self._written_kind and now - self._written < TELEMETRY_INTERVAL:
            return
        self._written, self._written_kind = now, kind
        super()._handle_coordinator_update()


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
