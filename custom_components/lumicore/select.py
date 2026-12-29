"""The palette of each segment (DESIGN.md §5)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreSegmentEntity
from .names import options, segment_name

# Actions wait for the lock of the coordinator.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a select for each segment, also for those that come later."""
    coordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def add_new() -> None:
        new = {segment.index for segment in coordinator.data.segments} - known
        known.update(new)
        async_add_entities(LumicorePalette(coordinator, index) for index in sorted(new))

    entry.async_on_unload(coordinator.async_add_listener(add_new))
    add_new()


class LumicorePalette(LumicoreSegmentEntity, SelectEntity):
    """The first palette among the parameters of the effect that runs."""

    def __init__(self, coordinator: LumicoreCoordinator, index: int) -> None:
        """The name depends on the segments, which can change."""
        super().__init__(coordinator, index, "palette")
        self._update_name()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow the name of the segment."""
        self._update_name()
        super()._handle_coordinator_update()

    @callback
    def _update_name(self) -> None:
        if (segment := self.segment) is None:
            return
        if len(self.coordinator.data.segments) == 1:
            self._attr_translation_key = "palette"
            self._attr_translation_placeholders = {}
        else:
            self._attr_translation_key = "segment_palette"
            self._attr_translation_placeholders = {"segment": segment_name(segment)}
        # Home Assistant keeps the texts that it made from these two.
        self.__dict__.pop("_name_translation_key", None)
        self.__dict__.pop("name", None)

    @property
    def _key(self) -> str | None:
        """The key of the parameter, or None if the effect has no palette."""
        if (segment := self.segment) is None or segment.effect is None:
            return None
        schema = self.coordinator.data.schemas.get(segment.effect)
        return schema.palette_key if schema else None

    @property
    def available(self) -> bool:
        """Whether there is a palette to choose."""
        return super().available and self._key is not None

    @property
    def _slugs(self) -> dict[str, str]:
        """The slug of each palette by its name. The name is the state, where two words are taken."""
        return options(self.coordinator.data.palettes, reserved=(STATE_UNKNOWN, STATE_UNAVAILABLE))

    @property
    def options(self) -> list[str]:
        """The names of all palettes."""
        return list(self._slugs)

    @property
    def current_option(self) -> str | None:
        """The name of the palette, or None if it is not in the list, such as a deleted one."""
        if (segment := self.segment) is None or (key := self._key) is None:
            return None
        current = segment.params.get(key)
        return next((name for name, slug in self._slugs.items() if slug == current), None)

    async def async_select_option(self, option: str) -> None:
        """Set the parameter, and leave the others as they are."""
        slug = self._slugs[option]
        async with self.coordinator.lock:
            # An action before this one may have changed the effect or the layout.
            if (key := self._key) is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_palette")
            await self.coordinator.async_set_segment(self.index, params={key: slug})
