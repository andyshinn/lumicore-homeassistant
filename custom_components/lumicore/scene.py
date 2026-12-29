"""The presets of a device as scenes (DESIGN.md §5)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.scene import ATTR_TRANSITION, Scene
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreEntity

# Actions wait for the lock of the coordinator.
PARALLEL_UPDATES = 0

MAX_TRANSITION_MS = 60000


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a scene for each preset, and remove those of presets that are deleted."""
    coordinator = entry.runtime_data
    scenes: dict[str, LumicorePreset] = {}
    first = True

    @callback
    def follow_presets() -> None:
        nonlocal first
        names = {preset.name for preset in coordinator.data.presets}
        if names == scenes.keys() and not first:
            return
        first = False
        for name in scenes.keys() - names:
            del scenes[name]
        new = [LumicorePreset(coordinator, name) for name in sorted(names - scenes.keys())]
        scenes.update({scene.preset: scene for scene in new})

        # The registry also has the disabled ones, and those that went while nobody looked.
        unique_ids = {scene.unique_id for scene in scenes.values()}
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain == SCENE_DOMAIN and entity.unique_id not in unique_ids:
                registry.async_remove(entity.entity_id)
        async_add_entities(new)

    entry.async_on_unload(coordinator.async_add_listener(follow_presets))
    follow_presets()


class LumicorePreset(LumicoreEntity, Scene):
    """A preset. Its name is its identity."""

    _attr_translation_key = "preset"

    def __init__(self, coordinator: LumicoreCoordinator, name: str) -> None:
        """A renamed preset is another one."""
        super().__init__(coordinator, f"preset_{name}")
        self.preset = name
        self._attr_name = name

    @property
    def available(self) -> bool:
        """Whether the preset can be applied."""
        return super().available and any(
            preset.name == self.preset and not preset.damaged
            for preset in self.coordinator.data.presets
        )

    async def async_activate(self, **kwargs: Any) -> None:
        """Apply the preset, then turn the device on, so it never shows its old effect."""
        transition_ms = None
        if (transition := kwargs.get(ATTR_TRANSITION)) is not None:
            transition_ms = min(round(transition * 1000), MAX_TRANSITION_MS)
        async with self.coordinator.lock:
            await self.coordinator.async_apply_preset(self.preset, transition_ms=transition_ms)
            state = self.coordinator.data.state
            if not state.on or state.brightness == 0:
                await self.coordinator.async_set_state(
                    on=True,
                    brightness=None if state.brightness else self.coordinator.last_brightness,
                    transition_ms=transition_ms,
                )
