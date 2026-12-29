"""The state of one device, its connection, and all changes to it."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import aclosing, suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    ApiError,
    CannotConnect,
    Changed,
    DeviceInfo,
    Effect,
    EffectSchema,
    InvalidValue,
    LiveFull,
    LiveMessage,
    LumicoreClient,
    LumicoreError,
    Palette,
    Preset,
    Relay,
    Segment,
    SegmentCount,
    State,
    Telemetry,
    UnsupportedFirmware,
)
from .const import DOMAIN, SOLID

_LOGGER = logging.getLogger(__name__)

START_TIMEOUT = 30
"""Seconds until `/ws` must have sent the whole state."""
FIRST_PAUSE = 1
MAX_PAUSE = 30
"""Seconds between two attempts to connect: the first pause, then twice as long up to the last."""
STABLE_AFTER = 60
"""Seconds after which a lost connection starts with short pauses again."""
POLL_INTERVAL = 10
POLLS = 6
"""How often to poll before `/ws` is tried again."""
READ_AGAIN_AFTER = 30
"""Seconds until a list or a schema is read again that the device could not send."""
LAYOUT_TIME = 0.2
"""Seconds after a new number of segments in which the segments themselves arrive."""
SETTLE_TIME = 0.5
"""Seconds after a change in which `/ws` can still bring what was true before it. The device sends
a change within 0.2 s (its DESIGN.md §6.8)."""

# The lists that `changed` can name: the field of `LumicoreData`, and the method of the client.
_LISTS = {
    "/config": ("name", "get_name"),
    "/effects": ("effects", "get_effects"),
    "/palettes": ("palettes", "get_palettes"),
    "/presets": ("presets", "get_presets"),
}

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
    """None while there is no place on `/ws`."""


class WrongDevice(LumicoreError):
    """Another device answers at the address."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Live:
    """What one connection has said so far: the last message of each kind."""

    state: State | None = None
    count: int | None = None
    segments: Mapping[int, Segment] = field(default_factory=dict)
    relays: tuple[Relay, ...] | None = None
    telemetry: Telemetry | None = None

    def heard(self, message: State | SegmentCount | Segment | tuple[Relay, ...]) -> _Live:
        """The same with this message."""
        match message:
            case State():
                return replace(self, state=message)
            case SegmentCount(count):
                kept = {index: each for index, each in self.segments.items() if index < count}
                return replace(self, count=count, segments=kept)
            case Segment():
                return replace(self, segments={**self.segments, message.index: message})
            case _:
                return replace(self, relays=message)

    def parts(self) -> dict[str, Any]:
        """The fields of `LumicoreData` that are there.

        Some are missing at the start, and `segments` from their number to the last new one.
        """
        parts: dict[str, Any] = {}
        if self.state is not None:
            parts["state"] = self.state
        if self.count is not None and all(index in self.segments for index in range(self.count)):
            parts["segments"] = tuple(self.segments[index] for index in range(self.count))
        if self.relays is not None:
            parts["relays"] = self.relays
        return parts

    @property
    def whole(self) -> bool:
        """Whether nothing is missing."""
        return len(self.parts()) == 3


def check_effects(effects: Iterable[Effect]) -> None:
    """Refuse firmware without Solid (DESIGN.md §8). What is built in cannot be deleted."""
    if not any(effect.slug == SOLID and effect.builtin for effect in effects):
        raise UnsupportedFirmware("the effect Solid is missing")


def _translation(err: LumicoreError) -> dict[str, Any]:
    """The arguments of an exception that Home Assistant shows."""
    match err:
        case ApiError():
            key = "refused"
        case UnsupportedFirmware():
            key = "unsupported_firmware"
        case WrongDevice():
            key = "wrong_device"
        case InvalidValue():
            key = "invalid_value"
        case _:
            key = "cannot_connect"
    return {
        "translation_domain": DOMAIN,
        "translation_key": key,
        "translation_placeholders": {"error": str(err)},
    }


class LumicoreCoordinator(DataUpdateCoordinator[LumicoreData]):
    """Keeps the connection to a device and changes it.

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
        super().__init__(hass, _LOGGER, config_entry=entry, name=entry.title, always_update=False)
        self.client = client
        client.may_change = self._may_change
        self.lock = asyncio.Lock()
        self.last_brightness = 128
        """The last brightness of the device above 0, for turning it on when it is 0 now."""

        self._first: asyncio.Future[None] = hass.loop.create_future()
        self._connected = False
        self._connected_at = -math.inf
        self._stranger = False
        """Whether another device gave the last answer to `_identify()`."""
        self._announced = asyncio.Event()

        # Only while `/ws` is connected.
        self._live: _Live | None = None
        self._complete = asyncio.Event()
        self._new_layout_at = -math.inf

        # Between a change and the end of `SETTLE_TIME`, messages are kept in `_live` only.
        self._changing = False
        self._settling: CALLBACK_TYPE | None = None
        # What `/ws` had said before the last change. Until it says anything more, the answer
        # counts. Answers are never put into `_live`: if somebody undoes a change at once, the
        # device sends nothing, because the last message is true again.
        self._before: _Live | None = None

        # How often each field was read that `/ws` does not bring.
        self._reads: Counter[str] = Counter()
        # What has to be read again.
        self._outdated: set[str] = set()
        self._work = asyncio.Event()

        # Also of effects that do not run now, so that they are not read again.
        self._schemas: dict[str, EffectSchema] = {}
        # The hash in the list for which a schema was asked, and when to ask again.
        self._asked: dict[str, tuple[str, float]] = {}
        self._schema_lock = asyncio.Lock()

    @property
    def _known(self) -> LumicoreData | None:
        """`data`, or None before the first connection.

        `data_or_none` of the base class is the same, but Home Assistant 2026.11 does not have it.
        """
        return self.data

    # The connection (DESIGN.md §6)

    @property
    def connection(self) -> str:
        """How the state arrives, for the diagnostics."""
        if not self._connected:
            return "lost"
        return "polling" if self._live is None else "live"

    @callback
    def async_connect_now(self) -> None:
        """Do not wait for the next attempt to connect: the device has announced itself."""
        self._announced.set()

    async def async_shutdown(self) -> None:
        """Forget what is planned. The entry ends its background tasks itself."""
        await super().async_shutdown()
        if self._settling:
            self._settling()
            self._settling = None

    async def _async_update_data(self) -> LumicoreData:
        """Connect for the first time, or read everything because somebody asks for it."""
        try:
            if self._known is None:
                self.config_entry.async_create_background_task(
                    self.hass, self._run(), f"{self.name} connection"
                )
                await self._first
                return self.data
            if not self._connected:
                self.async_connect_now()
                raise UpdateFailed(str(self.last_exception))
            async with self.lock:
                data = await self._read_all()
            if not self._connected:
                raise CannotConnect("the connection was lost")
            self._remember_brightness(data)
            return data
        except LumicoreError as err:
            raise UpdateFailed(**_translation(err)) from err

    @callback
    def async_set_updated_data(self, data: LumicoreData) -> None:
        """Hand a new state to the entities. `_show()` is for this class."""
        self._remember_brightness(data)
        super().async_set_updated_data(data)

    def _remember_brightness(self, data: LumicoreData) -> None:
        self.last_brightness = data.state.brightness or self.last_brightness

    async def _run(self) -> None:
        """Stay connected until the entry is unloaded, or the first attempt fails."""
        pause: float = FIRST_PAUSE
        while True:
            error: Exception
            try:
                await self._connect()
                continue
            except LumicoreError as err:
                error = err
            except Exception as err:
                _LOGGER.exception("Unexpected error in the connection to %s", self.name)
                error = err
            if not self._first.done():
                self._first.set_exception(error)
                return
            if self._connected and self.hass.loop.time() - self._connected_at > STABLE_AFTER:
                pause = FIRST_PAUSE
            self._lost(error)
            try:
                async with asyncio.timeout(pause):
                    await self._announced.wait()
                self._announced.clear()
                pause = FIRST_PAUSE
            except TimeoutError:
                pause = min(2 * pause, MAX_PAUSE)

    async def _connect(self) -> None:
        """Connect once. Raises when the connection is lost, and returns to try `/ws` again."""
        info = await self._identify()
        self._asked.clear()
        try:
            await self._listen(info)
        except LiveFull as err:
            _LOGGER.debug("%s is polled: %s", self.name, err)
        await self._poll(info)

    async def _identify(self) -> DeviceInfo:
        """Anybody can have the address by now, so check who answers."""
        info = await self.client.get_info()
        self._stranger = info.id != self.config_entry.unique_id
        if self._stranger:
            self._work.set()  # ends `/ws`, if a refresh has found it out
            raise WrongDevice("another device answers at this address")
        return info

    async def _listen(self, info: DeviceInfo) -> None:
        """Follow the messages of `/ws`, and read next to it what they do not bring."""
        self._live = _Live()
        self._complete.clear()
        self._new_layout_at = -math.inf
        self._outdated.clear()
        try:
            async with aclosing(self.client.listen()) as messages, asyncio.TaskGroup() as tasks:
                tasks.create_task(self._keep_lists(info))
                # Nothing here may wait: pings are answered only while somebody reads.
                async for message in messages:
                    self._receive(message)
                raise CannotConnect("the live connection ended")
        except ExceptionGroup as errors:
            raise errors.exceptions[0] from None
        finally:
            self._live = None

    @callback
    def _receive(self, message: LiveMessage) -> None:
        """Take one message."""
        assert self._live is not None
        match message:
            case Changed(path):
                if path in _LISTS:
                    self._outdated.add(path)
                    self._work.set()
            case Telemetry():
                self._live = replace(self._live, telemetry=message)
                if self._known is not None:
                    self._show(telemetry=message)
                    self._show_live()  # it can be what a change waits for
            case _:
                if isinstance(message, SegmentCount) and self._live.count not in (
                    None,
                    message.count,
                ):
                    # The segments of the new layout follow.
                    self._new_layout_at = self.hass.loop.time()
                    if self._connected:
                        self._settle(SETTLE_TIME if self._held else LAYOUT_TIME)
                self._live = self._live.heard(message)
                if self._live.whole:
                    self._complete.set()
                self._show_live()

    @callback
    def _show_live(self) -> None:
        """Show what `/ws` has said, unless it can be older than the answer to a change."""
        if self._known is None or self._live is None or self._held:
            return
        parts = self._live.parts()
        if self._missing_schemas(parts.get("segments", ()), self.data.effects):
            # Without them the palettes would be unavailable for a moment.
            del parts["segments"]
            self._work.set()
        self._show(**parts)

    @property
    def _held(self) -> bool:
        """Whether what `/ws` has said can be older than what HA shows, or half of a layout."""
        return (
            self._changing
            or self._settling is not None
            or (self._before is not None and self._live is self._before)
        )

    async def _whole_state(self) -> dict[str, Any]:
        """Wait until all of it is there. While messages do not count, it is what HA shows."""
        if self._held:
            # Only after polling or a short loss. `_show_live()` follows.
            return {key: getattr(self.data, key) for key in ("state", "segments", "relays")}
        try:
            async with asyncio.timeout(START_TIMEOUT):
                while True:
                    ready_in = self._new_layout_at + LAYOUT_TIME - self.hass.loop.time()
                    if ready_in > 0:
                        await asyncio.sleep(ready_in)
                    elif self._live and self._live.whole:
                        return self._live.parts()
                    else:
                        self._complete.clear()
                        await self._complete.wait()
        except TimeoutError:
            raise CannotConnect("the live connection did not bring the whole state") from None

    async def _keep_lists(self, info: DeviceInfo) -> None:
        """Read the lists once the state is there, and again what has changed."""
        await self._whole_state()
        lists = await self._read_lists()
        while True:
            # The layout and the effects can change during each request.
            parts = await self._whole_state()
            if not self._missing_schemas(parts["segments"], lists["effects"]):
                break
            await self._read_schemas(parts["segments"], lists["effects"])
        assert self._live is not None
        self._start(LumicoreData(info=info, **lists, **parts, telemetry=self._live.telemetry))

        while True:
            again = self._outdated or any(math.isfinite(when) for _, when in self._asked.values())
            with suppress(TimeoutError):
                async with asyncio.timeout(READ_AGAIN_AFTER if again else None):
                    await self._work.wait()
            self._work.clear()
            if self._stranger:
                raise WrongDevice("another device answers at this address")
            for path in [path for path in _LISTS if path in self._outdated]:
                self._outdated.discard(path)
                key, method = _LISTS[path]
                try:
                    value = await getattr(self.client, method)()
                except LumicoreError as err:
                    _LOGGER.debug("Cannot read %s of %s: %s", path, self.name, err)
                    self._outdated.add(path)
                else:
                    self._reads[key] += 1
                    self._show(**{key: value})
            parts = {} if self._held else self._live.parts()
            await self._read_schemas(parts.get("segments", self.data.segments), self.data.effects)
            self._show()
            self._show_live()

    async def _poll(self, info: DeviceInfo) -> None:
        """Do without `/ws` until it is time to try it again."""
        async with self.lock:
            self._start(await self._read_all(info))
        for _ in range(POLLS - 1):
            await asyncio.sleep(POLL_INTERVAL)
            async with self.lock:
                info = await self._identify()
                parts = await self._read_state()
                await self._read_schemas(parts["segments"], self.data.effects)
                self._show(info=info, **parts)
        await asyncio.sleep(POLL_INTERVAL)

    @callback
    def _start(self, data: LumicoreData) -> None:
        """Show everything after connecting."""
        check_effects(data.effects)
        old = self._known
        self._reads.update(("info", *(key for key, _ in _LISTS.values())))
        if old and not self._connected:
            _LOGGER.info("%s is connected again", self.name)
        self._connected = True
        self._connected_at = self.hass.loop.time()
        if old is None:
            # The first refresh hands it to the entities, which do not exist yet.
            self.data = self._with_schemas(data)
            self._remember_brightness(data)
            self._first.set_result(None)
        else:
            self._show(data)

    @callback
    def _lost(self, err: Exception) -> None:
        """Make all entities unavailable."""
        self.last_exception = err
        if self._connected:
            _LOGGER.info("The connection to %s is lost: %s", self.name, err)
            self._connected = False
            self.last_update_success = False
            self.async_update_listeners()

    @callback
    def _show(self, data: LumicoreData | None = None, **changes: Any) -> None:
        """Hand a new state to the entities, if it is one."""
        old = self.data
        data = self._with_schemas(replace(data or old, **changes))
        if not self._connected:
            self.data = data
            self._remember_brightness(data)
        elif data != old or not self.last_update_success:
            self.async_set_updated_data(data)
        if (data.info, data.name) != (old.info, old.name):
            devices = dr.async_get(self.hass)
            if device := devices.async_get_device(identifiers={(DOMAIN, data.info.id)}):
                devices.async_update_device(device.id, name=data.name, sw_version=data.info.version)

    # Reading

    async def _read_all(self, info: DeviceInfo | None = None) -> LumicoreData:
        """Read everything with requests. Hold the lock."""
        reads, before = self._reads.copy(), self._live
        info = info or await self._identify()
        parts = await self._read_state()
        lists = await self._read_lists()
        await self._read_schemas(parts["segments"], lists["effects"])
        telemetry = await self.client.get_telemetry() if self._live else None
        live = self._live
        if live and not self._held:
            # A message that came in the meantime is newer, or a newer one follows.
            for key, heard in live.parts().items():
                if before is None or getattr(live, key) is not getattr(before, key):
                    parts[key] = heard
        data = LumicoreData(info=info, **parts, **lists, telemetry=telemetry)
        # The same for what was read next to this, because of `changed` or a new connection.
        again = [key for key, count in self._reads.items() if count != reads[key]]
        return self._with_schemas(replace(data, **{key: getattr(self.data, key) for key in again}))

    async def _read_state(self) -> dict[str, Any]:
        """What `/ws` would bring."""
        return {
            "state": await self.client.get_state(),
            "segments": await self.client.get_segments(),
            "relays": await self.client.get_relays(),
        }

    async def _read_lists(self) -> dict[str, Any]:
        return {key: await getattr(self.client, method)() for key, method in _LISTS.values()}

    def _missing_schemas(
        self, segments: Iterable[Segment], effects: Iterable[Effect]
    ) -> dict[str, str]:
        """The effects that run and whose schemas should be read now, with their hashes.

        An effect that is not in the list yet is left out: `changed` will bring a new list.
        """
        hashes = {effect.slug: effect.hash for effect in effects}
        now = self.hass.loop.time()
        missing = {}
        for slug in dict.fromkeys(segment.effect for segment in segments):
            if slug is None or (script := hashes.get(slug)) is None:
                continue
            known = self._schemas.get(slug)
            asked, again = self._asked.get(slug, (None, 0.0))
            if (known is None or known.hash != script) and (asked != script or now >= again):
                missing[slug] = script
        return missing

    async def _read_schemas(self, segments: Iterable[Segment], effects: Iterable[Effect]) -> None:
        """Read what is missing, but nothing twice for the same script."""
        async with self._schema_lock:
            for slug, script in self._missing_schemas(segments, effects).items():
                again = math.inf
                try:
                    self._schemas[slug] = await self.client.get_effect_schema(slug)
                except LumicoreError as err:
                    _LOGGER.debug("Cannot read the parameters of %s: %s", slug, err)
                    self._schemas.pop(slug, None)
                    busy = isinstance(err, ApiError) and err.status == 503
                    if busy or isinstance(err, CannotConnect):
                        again = self.hass.loop.time() + READ_AGAIN_AFTER
                self._asked[slug] = (script, again)

    def _with_schemas(self, data: LumicoreData) -> LumicoreData:
        """Add the known schemas. One of an older script stays until the new one is read."""
        listed = {effect.slug for effect in data.effects if effect.hash is not None}
        running = {segment.effect for segment in data.segments} & listed
        return replace(
            data,
            schemas={slug: each for slug, each in self._schemas.items() if slug in running},
        )

    # Changes

    async def async_set_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> None:
        """Change power and brightness of the device."""
        state = await self._call(
            self.client.set_state, on=on, brightness=brightness, transition_ms=transition_ms
        )
        self._show(state=state)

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
            self.client.set_segment,
            index,
            on=on,
            brightness=brightness,
            effect=effect,
            params=params,
            transition_ms=transition_ms,
        )
        await self._show_segments(
            tuple(segment if old.index == index else old for old in self.data.segments)
        )

    async def async_apply_preset(self, name: str, *, transition_ms: int | None = None) -> None:
        """Apply a preset."""
        segments = await self._call(self.client.apply_preset, name, transition_ms=transition_ms)
        await self._show_segments(segments)

    async def async_set_relay(self, index: int, on: bool) -> None:
        """Switch a manual relay."""
        relay = await self._call(self.client.set_relay, index, on)
        relays = tuple(relay if old.index == index else old for old in self.data.relays)
        self._show(relays=relays)

    async def _show_segments(self, segments: tuple[Segment, ...]) -> None:
        """Show new segments together with the schemas of their effects.

        They are read only at the first use of an effect. Otherwise this does not wait.
        """
        self._changing = True
        try:
            await self._read_schemas(segments, self.data.effects)
        finally:
            self._changing = False
            self._show(segments=segments)
            self._settle()
            self._work.set()  # one that could not be read is tried again there

    def _may_change(self) -> bool:
        """Whether the last answer was that of the device, as far as is known.

        An action can wait while the connection is lost, and then another device can have the
        address. Between a wrong answer to `_identify()` and `_lost()`, nothing else runs.
        """
        return self._connected and self.last_update_success and not self._stranger

    async def _call[**P, T](
        self, method: Callable[P, Awaitable[T]], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        """Make a change, and turn its errors into those that Home Assistant shows."""
        assert self.lock.locked(), "hold the lock for the whole action"
        if not self._may_change():
            raise HomeAssistantError(**_translation(CannotConnect("the connection is lost")))
        self._changing = True
        self._before = self._live
        try:
            return await method(*args, **kwargs)
        except LumicoreError as err:
            raise HomeAssistantError(**_translation(err)) from err
        finally:
            self._changing = False
            self._settle()

    @callback
    def _settle(self, seconds: float = SETTLE_TIME) -> None:
        """Follow `/ws` again after this time."""

        @callback
        def settled(_: datetime) -> None:
            self._settling = None
            self._show_live()

        if self._settling:
            self._settling()
            self._settling = None
        if self._live:
            self._settling = async_call_later(
                self.hass, seconds, HassJob(settled, cancel_on_shutdown=True)
            )
