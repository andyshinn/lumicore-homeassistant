"""The lights of a device: itself, and one for each segment if there are several (DESIGN.md §4)."""

from __future__ import annotations

import re
from abc import abstractmethod
from collections.abc import Coroutine, Mapping
from math import hypot
from typing import Any

from homeassistant.components.light import (
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import Effect, Segment, State
from .const import DOMAIN, SOLID, SOLID_COLOR
from .coordinator import LumicoreConfigEntry, LumicoreCoordinator
from .entity import LumicoreEntity, LumicoreSegmentEntity
from .names import options, segment_name

# Actions wait for the lock of the coordinator.
PARALLEL_UPDATES = 0

LIVE_SCRIPT = "Live script"
"""Shown as the effect while a live script runs, which has no name."""
RESERVED = (EFFECT_OFF, LIVE_SCRIPT)
"""Effects with these names are shown with their slug."""

DEFAULT_BRIGHTNESS = 128
MAX_TRANSITION_MS = 60_000


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LumicoreConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the light of the device, and those of segments as soon as there are several."""
    coordinator = entry.runtime_data
    last = SegmentBrightness(coordinator)
    known: set[int] = set()

    @callback
    def add_segments() -> None:
        segments = coordinator.data.segments
        new = {segment.index for segment in segments} - known if len(segments) > 1 else set()
        known.update(new)
        async_add_entities(LumicoreSegmentLight(coordinator, index, last) for index in sorted(new))

    entry.async_on_unload(coordinator.async_add_listener(last.update))
    entry.async_on_unload(coordinator.async_add_listener(add_segments))
    async_add_entities([LumicoreDeviceLight(coordinator, last)])
    add_segments()


def is_lit(part: State | Segment) -> bool:
    """Whether the device or a segment is on for Home Assistant, which knows no brightness of 0."""
    return part.on and part.brightness > 0


def parse_color(color: object) -> tuple[int, int, int] | None:
    """The colour of `#rrggbb` or `#rrggbbww`, or None if it is something else."""
    if not isinstance(color, str) or not re.fullmatch("#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", color):
        return None
    red, green, blue, *white = bytes.fromhex(color[1:])
    if white:
        # Like Solid itself, which adds white to all three as light.
        red, green, blue = (min(round(hypot(part, *white)), 255) for part in (red, green, blue))
    return red, green, blue


def to_ms(transition: float | None) -> int | None:
    """Seconds as the device wants them. None stays, so that its own settings apply."""
    return None if transition is None else min(round(transition * 1000), MAX_TRANSITION_MS)


class SegmentBrightness:
    """The last brightness above 0 of each segment. The coordinator has that of the device."""

    def __init__(self, coordinator: LumicoreCoordinator) -> None:
        """Start with what is known now."""
        self._coordinator = coordinator
        self._last: dict[int, int] = {}
        self.update()

    @callback
    def update(self) -> None:
        """Remember every brightness above 0."""
        for segment in self._coordinator.data.segments:
            if segment.brightness > 0:
                self._last[segment.index] = segment.brightness

    def missing(self, segment: Segment) -> int | None:
        """The brightness to send so that the segment lights up, or None if it has one."""
        if segment.brightness > 0:
            return None
        return self._last.get(segment.index, DEFAULT_BRIGHTNESS)


class LumicoreLight(LumicoreEntity, LightEntity):
    """What the light of the device and those of segments have in common."""

    _last: SegmentBrightness

    @property
    @abstractmethod
    def _shown(self) -> Segment | None:
        """The segment whose effect and colour this light has, if there is one."""

    @property
    def _has_effects(self) -> bool:
        """Whether this light can have effects and colours, which belong to segments."""
        return self._shown is not None

    @abstractmethod
    async def _light_up(
        self,
        look: Mapping[str, Any],
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        """Turn on, with a new effect or new parameters in `look`. The lock is held."""

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """This changes with the number of segments."""
        return {ColorMode.RGB if self._has_effects else ColorMode.BRIGHTNESS}

    @property
    def supported_features(self) -> LightEntityFeature:
        """This changes with the number of segments."""
        if self._has_effects:
            return LightEntityFeature.TRANSITION | LightEntityFeature.EFFECT
        return LightEntityFeature.TRANSITION

    @property
    def color_mode(self) -> ColorMode:
        """Only Solid has a colour."""
        segment = self._shown
        return ColorMode.RGB if segment and segment.effect == SOLID else ColorMode.BRIGHTNESS

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """The colour of Solid."""
        segment = self._shown
        if segment is None or segment.effect != SOLID:
            return None
        return parse_color(segment.params.get(SOLID_COLOR))

    @property
    def effect_list(self) -> list[str] | None:
        """All effects of the device."""
        return list(self._effects) if self._has_effects else None

    @property
    def effect(self) -> str | None:
        """The name of the effect that runs.

        Never None or "off" with a segment: then Home Assistant refuses the colour mode.
        """
        if (segment := self._shown) is None:
            return None
        if (slug := segment.effect) is None:
            return LIVE_SCRIPT
        effects = self._effects
        for name, known in effects.items():
            if known == slug:
                return name
        # It is not in the list yet, or not any more.
        unknown = Effect(slug=slug, name=slug, hash=None)
        return next(iter(options([unknown], reserved=(*RESERVED, *effects))))

    async def async_request_call[T](self, coro: Coroutine[Any, Any, T]) -> T:
        """Hold the lock for the whole call of an action.

        Before `async_turn_on`, Home Assistant looks at the state for `toggle` and
        `brightness_step`, and at what the light supports. All of that must be the newest.
        """
        async with self.coordinator.lock:
            return await super().async_request_call(coro)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, and change what is in the call."""
        await self._light_up(
            self._look(
                kwargs.get(LightServiceArgument.EFFECT),
                kwargs.get(LightServiceArgument.RGB_COLOR),
            ),
            kwargs.get(LightServiceArgument.BRIGHTNESS),
            to_ms(kwargs.get(LightServiceArgument.TRANSITION)),
        )

    async def async_set_effect(
        self,
        effect: str | None = None,
        params: Mapping[str, Any] | None = None,
        transition: float | None = None,
    ) -> None:
        """The action `lumicore.set_effect`."""
        self._need_segment()
        look: dict[str, Any] = {}
        if effect is not None and (slug := self._slug(effect)) is not None:
            look["effect"] = slug
        if params:
            look["params"] = params
        await self._light_up(look, transition_ms=to_ms(transition))

    async def _turn_device_on(self, brightness: int | None, transition_ms: int | None) -> None:
        """Turn on the device itself, with a brightness if it has none."""
        if brightness is None and self.coordinator.data.state.brightness == 0:
            brightness = self.coordinator.last_brightness
        await self.coordinator.async_set_state(
            on=True, brightness=brightness, transition_ms=transition_ms
        )

    @property
    def _effects(self) -> dict[str, str]:
        """The slug of each effect by its name. No name is the slug of another effect."""
        effects = self.coordinator.data.effects
        slugs = {effect.slug for effect in effects}
        taken = {effect.name for effect in effects if effect.name != effect.slug} & slugs
        return options(effects, reserved=(*RESERVED, *taken))

    @abstractmethod
    def _need_segment(self) -> Segment:
        """The segment for an action, or an error if there is none."""

    def _look(self, effect: str | None, color: tuple[int, int, int] | None) -> dict[str, Any]:
        """What `turn_on` changes of the segment. With both, the effect counts."""
        if effect is None and color is None:
            return {}
        slug = SOLID if effect is None else self._slug(effect)
        look: dict[str, Any] = {} if slug is None else {"effect": slug}
        if slug == SOLID and color is not None:
            look["params"] = {SOLID_COLOR: "#{:02x}{:02x}{:02x}".format(*color)}
        return look

    def _slug(self, effect: str) -> str | None:
        """The slug for a name or a slug, or None for the live script that runs already."""
        effects = self._effects
        if effect in effects:
            return effects[effect]
        if effect in effects.values():
            return effect
        # A scene of Home Assistant sends it back.
        if effect == LIVE_SCRIPT and self._need_segment().effect is None:
            return None
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_effect",
            translation_placeholders={"effect": effect},
        )


class LumicoreDeviceLight(LumicoreLight):
    """The whole device. With one segment, it is also the light of that segment."""

    _attr_name = None

    def __init__(self, coordinator: LumicoreCoordinator, last: SegmentBrightness) -> None:
        """It has the unique ID of the device."""
        super().__init__(coordinator)
        self._last = last

    @property
    def _shown(self) -> Segment | None:
        segments = self.coordinator.data.segments
        return segments[0] if len(segments) == 1 else None

    def _need_segment(self) -> Segment:
        if (segment := self._shown) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="choose_segment",
                translation_placeholders={"name": self.coordinator.data.name},
            )
        return segment

    @property
    def is_on(self) -> bool:
        """Whether anything is lit."""
        data = self.coordinator.data
        return is_lit(data.state) and any(map(is_lit, data.segments))

    @property
    def brightness(self) -> int:
        """That of the device, also with one segment."""
        return self.coordinator.data.state.brightness

    async def _light_up(
        self,
        look: Mapping[str, Any],
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        segments = self.coordinator.data.segments
        # If all are dark, nothing would light up. A new look is only for a single one.
        change_segments = bool(look) or not any(map(is_lit, segments))
        if change_segments:
            for segment in segments:
                await self.coordinator.async_set_segment(
                    segment.index,
                    on=True,
                    brightness=self._last.missing(segment),
                    transition_ms=transition_ms,
                    **look,
                )
        if brightness is not None or not change_segments or not is_lit(self.coordinator.data.state):
            await self._turn_device_on(brightness, transition_ms)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the device, and leave its segments as they are."""
        await self.coordinator.async_set_state(
            on=False, transition_ms=to_ms(kwargs.get(LightServiceArgument.TRANSITION))
        )


class LumicoreSegmentLight(LumicoreSegmentEntity, LumicoreLight):
    """One of several segments."""

    def __init__(
        self, coordinator: LumicoreCoordinator, index: int, last: SegmentBrightness
    ) -> None:
        """The index is the identity of a segment."""
        super().__init__(coordinator, index)
        self._last = last
        self._update_name()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow the name of the segment."""
        self._update_name()
        super()._handle_coordinator_update()

    @callback
    def _update_name(self) -> None:
        if segment := self.segment:
            self._attr_name = segment_name(segment)

    @property
    def available(self) -> bool:
        """With one segment, the light of the device is the one for it."""
        return super().available and self._shown is not None

    @property
    def _shown(self) -> Segment | None:
        return self.segment if len(self.coordinator.data.segments) > 1 else None

    @property
    def _has_effects(self) -> bool:
        return True

    def _need_segment(self) -> Segment:
        if (segment := self._shown) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="segment_gone",
                translation_placeholders={"number": str(self.index + 1)},
            )
        return segment

    @property
    def is_on(self) -> bool:
        """Whether the segment is lit, which also needs the device."""
        segment = self._shown
        return segment is not None and is_lit(segment) and is_lit(self.coordinator.data.state)

    @property
    def brightness(self) -> int | None:
        """That of the segment."""
        return segment.brightness if (segment := self._shown) else None

    async def _light_up(
        self,
        look: Mapping[str, Any],
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        segment = self._need_segment()
        device_is_dark = not is_lit(self.coordinator.data.state)
        if device_is_dark:
            for other in self.coordinator.data.segments:
                if other.index != self.index and is_lit(other):
                    # At once, or it would still be fading out when the device comes on.
                    await self.coordinator.async_set_segment(other.index, on=False, transition_ms=0)
        await self.coordinator.async_set_segment(
            self.index,
            on=True,
            brightness=self._last.missing(segment) if brightness is None else brightness,
            transition_ms=transition_ms,
            **look,
        )
        if device_is_dark:
            await self._turn_device_on(None, transition_ms)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off this segment. The device stays on, also after the last one."""
        self._need_segment()
        await self.coordinator.async_set_segment(
            self.index,
            on=False,
            transition_ms=to_ms(kwargs.get(LightServiceArgument.TRANSITION)),
        )
