"""The state of one device, and all changes to it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    ApiError,
    DeviceInfo,
    Effect,
    EffectSchema,
    LumicoreClient,
    LumicoreError,
    Palette,
    Preset,
    Relay,
    Segment,
    State,
    Telemetry,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

type LumicoreConfigEntry = ConfigEntry[LumicoreCoordinator]


@dataclass(frozen=True, slots=True, kw_only=True)
class LumicoreData:
    """Everything that is known about a device. Never changed, only replaced."""

    info: DeviceInfo
    name: str
    state: State
    segments: tuple[Segment, ...]
    relays: tuple[Relay, ...]
    effects: tuple[Effect, ...]
    palettes: tuple[Palette, ...]
    presets: tuple[Preset, ...]
    schemas: Mapping[str, EffectSchema] = field(default_factory=dict)
    """By slug, for the effects that run. One that could not be read is missing."""
    telemetry: Telemetry | None = None


class LumicoreCoordinator(DataUpdateCoordinator[LumicoreData]):
    """Reads a device and changes it.

    Entities read `data` and change the device only with the methods below. `LumicoreEntity` holds
    `lock` for the whole action, and whoever else calls one of them must do that too:

        async with coordinator.lock:
            await coordinator.async_set_state(on=True)

    So no other action comes in between, and a refresh cannot bring back what it has read before
    the change. Do not ask for a refresh while you hold it.
    """

    config_entry: LumicoreConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: LumicoreConfigEntry, client: LumicoreClient
    ) -> None:
        """Nothing is read yet."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=timedelta(seconds=10),
            always_update=False,
        )
        self.client = client
        self.lock = asyncio.Lock()
        self.last_brightness = 128
        """The last brightness of the device above 0, for turning it on when it is 0 now."""

    async def _async_update_data(self) -> LumicoreData:
        """Read everything. The live connection of DESIGN.md §6 is still missing."""
        async with self.lock:
            data = await self._read_all()
        self._remember_brightness(data)
        return data

    @callback
    def async_set_updated_data(self, data: LumicoreData) -> None:
        """Every new state comes through here, or is what a refresh returns."""
        self._remember_brightness(data)
        super().async_set_updated_data(data)

    def _remember_brightness(self, data: LumicoreData) -> None:
        self.last_brightness = data.state.brightness or self.last_brightness

    async def _read_all(self) -> LumicoreData:
        try:
            info = await self.client.get_info()
            segments = await self.client.get_segments()
            effects = await self.client.get_effects()
            return LumicoreData(
                info=info,
                name=await self.client.get_name(),
                state=await self.client.get_state(),
                segments=segments,
                relays=await self.client.get_relays(),
                effects=effects,
                palettes=await self.client.get_palettes(),
                presets=await self.client.get_presets(),
                schemas=await self._read_schemas(segments, effects),
                telemetry=await self.client.get_telemetry(),
            )
        except LumicoreError as err:
            raise UpdateFailed(str(err)) from err

    async def async_set_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        """Change power and brightness of the device."""
        state = await self._call(
            self.client.set_state(on=on, brightness=brightness, transition_ms=transition_ms)
        )
        self.async_set_updated_data(replace(self.data, state=state))

    async def async_set_segment(
        self,
        index: int,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        effect: str | None = None,
        params: Mapping[str, Any] | None = None,
        transition_ms: int | None = None,
    ) -> None:
        """Change one segment."""
        segment = await self._call(
            self.client.set_segment(
                index,
                on=on,
                brightness=brightness,
                effect=effect,
                params=params,
                transition_ms=transition_ms,
            )
        )
        await self._set_segments(
            tuple(segment if old.index == index else old for old in self.data.segments)
        )

    async def async_apply_preset(self, name: str, *, transition_ms: int | None = None) -> None:
        """Apply a preset."""
        await self._set_segments(
            await self._call(self.client.apply_preset(name, transition_ms=transition_ms))
        )

    async def async_set_relay(self, index: int, on: bool) -> None:
        """Switch a manual relay."""
        relay = await self._call(self.client.set_relay(index, on))
        relays = tuple(relay if old.index == index else old for old in self.data.relays)
        self.async_set_updated_data(replace(self.data, relays=relays))

    async def _set_segments(self, segments: tuple[Segment, ...]) -> None:
        """Show new segments at once, and the schemas of their effects when they are read."""
        self.async_set_updated_data(replace(self.data, segments=segments))
        schemas = await self._read_schemas(segments, self.data.effects)
        self.async_set_updated_data(replace(self.data, schemas=schemas))

    async def _read_schemas(
        self, segments: tuple[Segment, ...], effects: tuple[Effect, ...]
    ) -> dict[str, EffectSchema]:
        """Keep the schemas that still fit, and read those that are missing."""
        known = self.data.schemas if self.data else {}
        hashes = {effect.slug: effect.hash for effect in effects}
        schemas: dict[str, EffectSchema] = {}
        for slug in dict.fromkeys(segment.effect for segment in segments):
            if slug is None:
                continue
            if (old := known.get(slug)) and old.hash == hashes.get(slug):
                schemas[slug] = old
                continue
            try:
                schemas[slug] = await self.client.get_effect_schema(slug)
            except LumicoreError as err:
                _LOGGER.debug("Cannot read the parameters of %s: %s", slug, err)
        return schemas

    async def _call[T](self, request: Awaitable[T]) -> T:
        """Turn the errors of a change into those that Home Assistant shows."""
        assert self.lock.locked(), "hold the lock for the whole action"
        try:
            return await request
        except ApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refused",
                translation_placeholders={"error": str(err)},
            ) from err
        except LumicoreError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
