"""A device with one segment, and helpers to give it another state."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.lumicore.client import (
    DeviceInfo,
    Effect,
    EffectSchema,
    LiveMessage,
    LumicoreClient,
    Palette,
    Preset,
    Relay,
    Segment,
    SegmentCount,
    State,
    Telemetry,
)
from custom_components.lumicore.const import DOMAIN

DEVICE_ID = "0102a3040abc"

SCHEMAS = {
    "solid": {"color": "color", "taper": "int", "ends": "enum"},
    "fire": {"cooling": "int", "sparking": "int", "palette": "palette", "reverse": "bool"},
    "flow": {"size": "int", "speed": "int", "drift": "int", "palette": "palette"},
}
DEFAULTS: dict[str, dict[str, Any]] = {
    "solid": {"color": "#ffa757", "taper": 0, "ends": "both"},
    "fire": {"cooling": 55, "sparking": 120, "palette": "heat", "reverse": False},
    "flow": {"size": 20, "speed": 25, "drift": 4, "palette": "aurora"},
}


class FakeLive:
    """`/ws` of the device. It sends the whole state at first, and then only what a test sends."""

    def __init__(self, device: FakeState) -> None:
        """Nobody is connected."""
        self.device = device
        self.error: Exception | None = None
        """What the next attempts to connect raise."""
        self.attempts = 0
        self.connected = False
        self._messages: asyncio.Queue[LiveMessage | Exception] = asyncio.Queue()

    def whole_state(self) -> list[LiveMessage]:
        """What a client hears at first."""
        device = self.device
        return [
            device.state,
            SegmentCount(len(device.segments)),
            *device.segments,
            device.relays,
            device.telemetry,
        ]

    async def listen(self) -> AsyncGenerator[LiveMessage]:
        """`LumicoreClient.listen()`."""
        self.attempts += 1
        if self.error:
            raise self.error
        self._messages = asyncio.Queue()
        self.connected = True
        try:
            for message in self.whole_state():
                yield message
            while True:
                item = await self._messages.get()
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            self.connected = False

    async def send(self, *messages: LiveMessage | Exception) -> None:
        """Send messages, or end the connection with an error, and wait until that has an effect."""
        for message in messages:
            self._messages.put_nowait(message)
        await idle()


class FakeState:
    """What the mocked client answers. Tests may change it before they set up the entry."""

    def __init__(self) -> None:
        """One segment with Fire."""
        self.info = DeviceInfo(id=DEVICE_ID, version="0.1.0", chip="esp32")
        self.name = "Shelf"
        self.state = State(on=True, brightness=40)
        self.segments: tuple[Segment, ...] = (segment(0),)
        self.relays: tuple[Relay, ...] = ()
        self.effects = tuple(
            Effect(slug=slug, name=slug.capitalize(), hash=f"hash-{slug}", builtin=True)
            for slug in SCHEMAS
        )
        self.palettes: tuple[Palette, ...] = (
            Palette(slug="heat", name="Heat"),
            Palette(slug="aurora", name="Aurora"),
            Palette(slug="ocean", name="Ocean"),
        )
        self.presets: tuple[Preset, ...] = ()
        self.telemetry = Telemetry(
            free_heap=97608, uptime_s=4323, fps=59.99982, estimated_ma=169, limited=False
        )
        self.live = FakeLive(self)


def segment(index: int, effect: str = "fire", **changes: Any) -> Segment:
    """A segment that is on, with the defaults of its effect."""
    new = Segment(
        index=index, name="", on=True, brightness=255, effect=effect, params=DEFAULTS[effect]
    )
    return replace(new, **changes)


@pytest.fixture
def device() -> FakeState:
    """The device behind `client`."""
    return FakeState()


@pytest.fixture
def client(device: FakeState) -> Generator[AsyncMock]:
    """A client that behaves like one with a real device, without a network."""
    mock: AsyncMock = create_autospec(LumicoreClient, instance=True)

    async def get_effect_schema(slug: str) -> EffectSchema:
        return EffectSchema(slug=slug, hash=f"hash-{slug}", types=SCHEMAS[slug])

    async def set_state(*, transition_ms: int | None = None, **changes: Any) -> State:
        device.state = replace(
            device.state, **{key: value for key, value in changes.items() if value is not None}
        )
        return device.state

    async def set_segment(
        index: int, *, transition_ms: int | None = None, **changes: Any
    ) -> Segment:
        old = device.segments[index]
        params = changes.pop("params") if "params" in changes else None
        fields = {key: value for key, value in changes.items() if value is not None}
        if fields.get("effect", old.effect) != old.effect:
            old = replace(old, params=DEFAULTS[fields["effect"]])
        new = replace(old, **fields, params={**old.params, **(params or {})})
        device.segments = (*device.segments[:index], new, *device.segments[index + 1 :])
        return new

    async def apply_preset(name: str, *, transition_ms: int | None = None) -> tuple[Segment, ...]:
        return device.segments

    async def set_relay(index: int, on: bool) -> Relay:
        new = replace(device.relays[index], on=on, target=on)
        device.relays = (*device.relays[:index], new, *device.relays[index + 1 :])
        return new

    mock.get_info.side_effect = lambda: device.info
    mock.get_name.side_effect = lambda: device.name
    mock.get_state.side_effect = lambda: device.state
    mock.get_segments.side_effect = lambda: device.segments
    mock.get_relays.side_effect = lambda: device.relays
    mock.get_effects.side_effect = lambda: device.effects
    mock.get_palettes.side_effect = lambda: device.palettes
    mock.get_presets.side_effect = lambda: device.presets
    mock.get_telemetry.side_effect = lambda: device.telemetry
    mock.get_effect_schema.side_effect = get_effect_schema
    mock.set_state.side_effect = set_state
    mock.set_segment.side_effect = set_segment
    mock.apply_preset.side_effect = apply_preset
    mock.set_relay.side_effect = set_relay
    mock.listen.side_effect = device.live.listen
    with (
        patch("custom_components.lumicore.LumicoreClient", return_value=mock),
        patch("custom_components.lumicore.config_flow.LumicoreClient", return_value=mock),
    ):
        yield mock


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry that is not set up yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Shelf",
        unique_id=DEVICE_ID,
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 80},
    )
    entry.add_to_hass(hass)
    return entry


async def idle() -> None:
    """Let the background tasks do what they can do now. Home Assistant does not wait for them."""
    for _ in range(50):
        await asyncio.sleep(0)


async def wait(hass: HomeAssistant, seconds: float) -> None:
    """Let all timers up to this time run, without waiting for them."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await idle()
    await hass.async_block_till_done()


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry, with the mocked client if the test uses it."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
