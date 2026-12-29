"""The manual relays of a device (DESIGN.md §5)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import Relay
from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreEntity

# Actions wait for the lock of the coordinator.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a switch for each manual relay, also for those that come later."""
    coordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def add_new() -> None:
        new = {relay.index for relay in coordinator.data.relays if relay.manual} - known
        known.update(new)
        async_add_entities(LumicoreRelay(coordinator, index) for index in sorted(new))

    entry.async_on_unload(coordinator.async_add_listener(add_new))
    add_new()


class LumicoreRelay(LumicoreEntity, SwitchEntity):
    """A relay. It is unavailable while there is none, or while it follows the light."""

    _attr_translation_key = "relay"

    def __init__(self, coordinator: LumicoreCoordinator, index: int) -> None:
        """The index is the identity of a relay."""
        super().__init__(coordinator, f"relay_{index}")
        self.index = index
        self._update_name()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow the name of the relay."""
        self._update_name()
        super()._handle_coordinator_update()

    @callback
    def _update_name(self) -> None:
        if relay := self.relay:
            self._attr_name = relay.name

    @property
    def relay(self) -> Relay | None:
        """The relay, if there is one that can be switched."""
        relays = self.coordinator.data.relays
        relay = relays[self.index] if self.index < len(relays) else None
        return relay if relay and relay.manual else None

    @property
    def available(self) -> bool:
        """Whether the device answers and has the relay."""
        return super().available and self.relay is not None

    @property
    def is_on(self) -> bool | None:
        """What was asked for. The relay itself may still wait for a delay."""
        return self.relay.target if self.relay else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch the relay on."""
        await self._switch(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch the relay off."""
        await self._switch(False)

    async def _switch(self, on: bool) -> None:
        async with self.coordinator.lock:
            await self.coordinator.async_set_relay(self.index, on)
