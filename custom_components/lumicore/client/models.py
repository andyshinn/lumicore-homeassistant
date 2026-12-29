"""What a device answers, as far as the integration needs it.

Each `from_json` ignores fields that it does not know, and raises `BadAnswer` if one is missing or
has the wrong type.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Self

from .errors import BadAnswer, UnsupportedFirmware

type Json = Mapping[str, Any]


def _get[T](data: Json, key: str, kind: type[T]) -> T:
    if not isinstance(data, Mapping) or key not in data:
        raise BadAnswer(f"{key} is missing")
    value = data[key]
    # bool is an int in Python, but not in JSON.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise BadAnswer(f"{key} has the wrong type")
    return value


def _get_number(data: Json, key: str) -> float:
    """A number that can have decimals. The device leaves them out if they are 0."""
    if isinstance(data, Mapping) and isinstance(value := data.get(key), float):
        if math.isfinite(value):
            return value
        raise BadAnswer(f"{key} is not finite")
    return _get(data, key, int)


def _get_optional[T](data: Json, key: str, kind: type[T]) -> T | None:
    if isinstance(data, Mapping) and data.get(key) is None:
        return None
    return _get(data, key, kind)


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceInfo:
    """`GET /info`, without the telemetry in it."""

    id: str
    version: str
    chip: str

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        return cls(
            id=_get(data, "id", str),
            version=_get(data, "version", str),
            chip=_get(_get(data, "chip", dict), "model", str),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Telemetry:
    """The `telemetry` message of `/ws`. `GET /info` has the same fields."""

    free_heap: int
    uptime_s: int
    fps: float
    estimated_ma: int
    limited: bool

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        light = _get(data, "light", dict)
        return cls(
            free_heap=_get(_get(data, "heap", dict), "free", int),
            uptime_s=_get(data, "uptime_s", int),
            fps=_get_number(light, "fps"),
            estimated_ma=_get(light, "estimated_ma", int),
            limited=_get(light, "limited", bool),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class State:
    """`/state`: power and brightness of the whole device."""

    on: bool
    brightness: int

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        return cls(on=_get(data, "on", bool), brightness=_get(data, "brightness", int))


@dataclass(frozen=True, slots=True, kw_only=True)
class Segment:
    """One entry of `/segments`."""

    index: int
    name: str
    on: bool
    brightness: int
    effect: str | None
    """The slug, or None while a live script runs."""
    params: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None

    @classmethod
    def from_json(cls, index: int, data: Json) -> Self:
        """Read an answer. The index is not in it."""
        name = _get(data, "name", str)
        if "on" not in data or "brightness" not in data:
            raise UnsupportedFirmware("segments have no power and brightness of their own")
        return cls(
            index=index,
            name=name,
            on=_get(data, "on", bool),
            brightness=_get(data, "brightness", int),
            effect=_get_optional(data, "effect", str),
            params=_get(data, "params", dict),
            error=_get_optional(data, "error", str),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Relay:
    """One entry of `/relays`."""

    index: int
    name: str
    manual: bool
    """False if it follows the light. Such a relay cannot be switched."""
    on: bool
    target: bool
    """What was asked for. It differs from `on` during a delay."""

    @classmethod
    def from_json(cls, index: int, data: Json) -> Self:
        """Read an answer. The index is not in it."""
        return cls(
            index=index,
            name=_get(data, "name", str),
            manual=_get(data, "mode", str) == "manual",
            on=_get(data, "on", bool),
            target=_get(data, "target", bool),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Effect:
    """One entry of `/effects`."""

    slug: str
    name: str
    hash: str | None
    """None if the script is damaged."""
    builtin: bool = False
    """Whether it is part of the firmware. Otherwise somebody has uploaded it."""

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        return cls(
            slug=_get(data, "slug", str),
            name=_get(data, "name", str),
            hash=_get_optional(data, "hash", str),
            builtin=_get(data, "builtin", bool),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class EffectSchema:
    """`GET /effects/{slug}`: the parameters of an effect."""

    slug: str
    hash: str | None
    types: Mapping[str, str]
    """The Lumicore type of each parameter by its key, in the order of the script."""

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        properties = _get(_get(data, "schema", dict), "properties", dict)
        return cls(
            slug=_get(data, "slug", str),
            hash=_get_optional(data, "hash", str),
            types={
                key: _get(_get(value, "x-lumicore", dict), "type", str)
                for key, value in properties.items()
            },
        )

    @property
    def palette_key(self) -> str | None:
        """The key of the first parameter that is a palette."""
        return next((key for key, kind in self.types.items() if kind == "palette"), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class Palette:
    """One entry of `/palettes`."""

    slug: str
    name: str

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        return cls(slug=_get(data, "slug", str), name=_get(data, "name", str))


@dataclass(frozen=True, slots=True, kw_only=True)
class Preset:
    """One entry of `/presets`. The name is its identity."""

    name: str
    damaged: bool = False

    @classmethod
    def from_json(cls, data: Json) -> Self:
        """Read an answer."""
        name = _get(data, "name", str)
        return cls(name=name, damaged=data.get("segments") is None)


@dataclass(frozen=True, slots=True)
class SegmentCount:
    """The `segments` message: segments from this index on do not exist any more."""

    count: int


@dataclass(frozen=True, slots=True)
class Changed:
    """The `changed` message: the answer of this route may be different now."""

    path: str


type LiveMessage = State | SegmentCount | Segment | tuple[Relay, ...] | Telemetry | Changed
