"""The only code that speaks HTTP and WebSocket to a device."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from typing import Any

from aiohttp import ClientSession

from .models import (
    DeviceInfo,
    Effect,
    EffectSchema,
    LiveMessage,
    Palette,
    Preset,
    Relay,
    Segment,
    State,
    Telemetry,
)

DEFAULT_PORT = 80


class LumicoreClient:
    """A client for one device, by the rules of DESIGN.md §6.

    Requests go one at a time. Changes return the new state, which is what `GET` would answer.
    `transition_ms` is missing in the request if it is None, so the settings of the device apply.
    Everything raises only `LumicoreError`.
    """

    def __init__(self, session: ClientSession, host: str, port: int = DEFAULT_PORT) -> None:
        """Nothing is sent yet."""
        self.session = session
        self.host = host
        self.port = port

    async def get_info(self) -> DeviceInfo:
        """Who the device is."""
        raise NotImplementedError

    async def get_telemetry(self) -> Telemetry:
        """The telemetry in `GET /info`."""
        raise NotImplementedError

    async def get_name(self) -> str:
        """`device_name` in `GET /config`, which needs no token."""
        raise NotImplementedError

    async def get_state(self) -> State:
        """Power and brightness of the device."""
        raise NotImplementedError

    async def get_segments(self) -> tuple[Segment, ...]:
        """All segments, by index."""
        raise NotImplementedError

    async def get_relays(self) -> tuple[Relay, ...]:
        """All relays, by index, also those that follow the light."""
        raise NotImplementedError

    async def get_effects(self) -> tuple[Effect, ...]:
        """The catalogue."""
        raise NotImplementedError

    async def get_effect_schema(self, slug: str) -> EffectSchema:
        """The parameters of one effect. Expensive for the device, so only for effects that run."""
        raise NotImplementedError

    async def get_palettes(self) -> tuple[Palette, ...]:
        """All palettes."""
        raise NotImplementedError

    async def get_presets(self) -> tuple[Preset, ...]:
        """All presets, in no fixed order."""
        raise NotImplementedError

    async def set_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> State:
        """Change what is not None."""
        raise NotImplementedError

    async def set_segment(
        self,
        index: int,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        effect: str | None = None,
        params: Mapping[str, Any] | None = None,
        transition_ms: int | None = None,
    ) -> Segment:
        """Change what is not None, completely or not at all."""
        raise NotImplementedError

    async def apply_preset(
        self, name: str, *, transition_ms: int | None = None
    ) -> tuple[Segment, ...]:
        """Apply a preset. It can change the number of segments."""
        raise NotImplementedError

    async def set_relay(self, index: int, on: bool) -> Relay:
        """Switch a manual relay."""
        raise NotImplementedError

    def listen(self) -> AsyncGenerator[LiveMessage]:
        """Connect to `/ws` and yield each message that is known.

        Raises `LiveFull` if there is no place, and `CannotConnect` when the connection cannot be
        made, ends, or is silent for 10 s. It never just stops. `aclose()` disconnects, and
        leaving a loop does not, so use it with `contextlib.aclosing`: there are only 4 places.
        """
        raise NotImplementedError
