"""A fake device: a server with the part of the firmware's API that the integration uses.

It follows §6 of the firmware's design and `components/lc_http`. `test_contract.py` sends the same
requests to it and to a real device. What is different on purpose:

- Lights change at once. Times of transitions are checked, and otherwise ignored.
- `transitions` of `/state`, `PUT /config` and what needs the token are missing.
- A number in a preset that is out of range becomes the default, and not the nearest one.
- A client of `/ws` gets a ping every 2 s, and not also after 1.5 KB.

In a test:

    async with FakeDevice() as device:
        client = LumicoreClient(session, device.host, device.port)
        device.next(busy, busy)         # what the next requests get instead of an answer
        device.state["on"] = False      # clients of /ws hear of it
        device.silent = True            # no answers and no messages, like during an update
        await device.stop()             # away, and back with start()

By itself, such as for a real Home Assistant: `uv run python -m tests.fake_device --help`
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Self
from urllib.parse import unquote_to_bytes

from aiohttp import WSMsgType, web

BASE = "/api/v1"
MAX_SEGMENTS = 8
MAX_LIVE = 4
MAX_PRESETS = 32
MAX_TRANSITION_MS = 60000

type Object = dict[str, Any]
type Answer = tuple[int, Object | None]
type Route = Callable[[bytes], Answer]
type Fault = Callable[[web.BaseRequest], Awaitable[web.StreamResponse | None]]


def _text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _hash(value: Any) -> str:
    return hashlib.sha256(_text(value).encode()).hexdigest()


class Refusal(Exception):
    """The device refuses a request."""

    def __init__(self, status: int, code: str, message: str, key: str | None = None) -> None:
        """What the answer says."""
        super().__init__(message)
        self.status = status
        self.error: Object = {"code": code, "message": message}
        if key is not None:
            self.error["key"] = key


@dataclass(frozen=True)
class Request:
    """A request that the device got."""

    method: str
    path: str
    """After `/api/v1`, still encoded."""
    body: bytes

    @property
    def json(self) -> Any:
        """The body."""
        return json.loads(self.body)


# What a request gets instead of an answer, for `FakeDevice.next()`.


def answer(status: int, body: str, headers: Mapping[str, str] | None = None) -> Fault:
    """Always this."""

    async def fault(request: web.BaseRequest) -> web.StreamResponse:
        return web.Response(status=status, text=body, headers=headers)

    return fault


def refuse(status: int, code: str, message: str = "try again") -> Fault:
    """An error as the device writes it."""
    return answer(status, _text({"error": {"code": code, "message": message}}))


busy = refuse(503, "busy")
out_of_memory = refuse(503, "out_of_memory")


async def obey(request: web.BaseRequest) -> None:
    """The usual answer, for one before the next fault."""


async def drop(request: web.BaseRequest) -> web.StreamResponse:
    """The connection breaks before the answer."""
    assert request.transport is not None
    request.transport.abort()
    return web.Response()


async def obey_and_drop(request: web.BaseRequest) -> None:
    """The connection breaks after the change, so the client cannot know that it was made."""
    assert request.transport is not None
    request.transport.abort()


def break_off(body: str) -> Fault:
    """The connection breaks after this part of the answer."""

    async def fault(request: web.BaseRequest) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        response.enable_chunked_encoding()
        await response.prepare(request)
        await response.write(body.encode())
        assert request.transport is not None
        request.transport.close()
        return response

    return fault


# Effects


def _param(kind: str, default: Any, schema: Object, **control: Any) -> Object:
    return {**schema, "default": default, "x-lumicore": {"type": kind, **control}}


def _int(title: str, low: int, high: int, default: int, **control: Any) -> Object:
    schema = {"title": title, "type": "integer", "minimum": low, "maximum": high}
    return _param("int", default, schema, scale="linear", decimals=0, transition="glide", **control)


def _palette(default: str) -> Object:
    schema = {"title": "Palette", "type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,31}$"}
    return _param("palette", default, schema, group="Colour", transition="glide")


_COLOR = "^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$"


@dataclass
class Effect:
    """A script on the device. Types of parameters are int, bool, enum, color and palette."""

    name: str
    params: dict[str, Object]
    builtin: bool = True
    damaged: bool = False

    @property
    def hash(self) -> str:
        """Another one after each change."""
        return _hash([self.name, self.params])

    @property
    def defaults(self) -> Object:
        """The values that it starts with."""
        return {key: param["default"] for key, param in self.params.items()}


def _effects() -> dict[str, Effect]:
    """Three built-in ones, as the firmware has them."""
    return {
        "solid": Effect(
            "Solid",
            {
                "color": _param(
                    "color",
                    "#ffa757",
                    {"title": "Color", "type": "string", "pattern": _COLOR},
                    group="Colour",
                    transition="glide",
                ),
                "taper": _int("Taper", 0, 100, 0, unit="%", group="Shape", ui=[0, 100]),
                "ends": _param(
                    "enum",
                    "both",
                    {"title": "Ends", "type": "string", "enum": ["both", "start", "end"]},
                    labels=["both", "start", "end"],
                    group="Shape",
                    dep={"key": "taper", "is_not": 0},
                    transition="crossfade",
                ),
            },
        ),
        "fire": Effect(
            "Fire",
            {
                "cooling": _int("Cooling", 0, 255, 55, group="Flame", ui=[20, 100]),
                "sparking": _int("Sparking", 0, 255, 120, group="Flame", ui=[50, 200]),
                "palette": _palette("heat"),
                "reverse": _param(
                    "bool", False, {"title": "Reverse", "type": "boolean"}, transition="crossfade"
                ),
            },
        ),
        "flow": Effect(
            "Flow",
            {
                "size": _int("Size", 1, 500, 20, unit="px", group="Shape", ui=[4, 100]),
                "speed": _int("Speed", 0, 400, 25, unit="%", group="Motion", ui=[0, 150]),
                "drift": _int("Drift", -200, 200, 4, unit="px/s", group="Motion", ui=[-40, 40]),
                "palette": _palette("aurora"),
            },
        ),
    }


def _palettes() -> dict[str, Object]:
    colors = {
        "heat": ("Heat", "#000000", "#ffffff"),
        "sunset": ("Sunset", "#1e005a", "#ff9628"),
        "ocean": ("Ocean", "#001040", "#40ffd0"),
        "aurora": ("Aurora", "#00ff80", "#8000ff"),
    }
    return {
        slug: {
            "name": name,
            "stops": [{"at": 0, "color": first}, {"at": 255, "color": last}],
            "builtin": True,
        }
        for slug, (name, first, last) in colors.items()
    }


@dataclass(eq=False)
class _LiveClient:
    socket: web.WebSocketResponse
    transport: asyncio.Transport
    pongs: int = 0
    waiting_since: float | None = None
    """When the ping was sent that has no answer yet."""


@dataclass(kw_only=True)
class FakeDevice:
    """A device on a port of this computer.

    Change its fields at any time. Clients of `/ws` hear of it within `interval`.
    """

    id: str = "0102a3040abc"
    name: str = "Shelf"
    leds: int = 60
    host: str = "127.0.0.1"
    port: int = 0
    """0: a free one, which it keeps after the first start."""
    interval: float = 0.1
    telemetry_interval: float = 2.0
    """Also of pings."""
    pong_timeout: float = 10.0

    state: Object = field(default_factory=lambda: {"on": True, "brightness": 40, "target_fps": 60})
    segments: list[Object] = field(default_factory=list)
    """As in `GET /segments`. Without any it starts with one that has Fire."""
    relays: list[Object] = field(
        default_factory=lambda: [
            {"name": "Strip power", "mode": "light", "on": True, "target": True},
            {"name": "Fan", "mode": "manual", "on": False, "target": False},
        ]
    )
    relays_wait: bool = False
    """A manual relay changes only its target, as during a delay."""
    effects: dict[str, Effect] = field(default_factory=_effects)
    palettes: dict[str, Object] = field(default_factory=_palettes)
    presets: dict[str, Object] = field(default_factory=dict)
    telemetry: Object = field(
        default_factory=lambda: {
            "heap": {"free": 97608, "min_free": 79476},
            "uptime_s": 4323,
            "light": {
                "fps": 59.99982,
                "render_us": 3447,
                "wire_us": 7480,
                "max_late_us": 0,
                "estimated_ma": 169,
                "limited": False,
            },
        }
    )

    silent: bool = False
    """Requests wait until it is over, and clients of `/ws` hear nothing, not even pongs."""
    log: Callable[[str], None] | None = None
    requests: list[Request] = field(default_factory=list, init=False)
    """Also those that got a fault."""
    most_at_once: int = field(default=0, init=False)
    """How many requests were open at the same time."""
    clients: list[_LiveClient] = field(default_factory=list, init=False)
    """Who has a place on `/ws`."""

    def __post_init__(self) -> None:
        """Nothing listens yet."""
        if not self.segments:
            self.segments = [self._new_segment(0, self.leds)]
        self._faults: list[Fault] = []
        self._open = 0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._server: asyncio.Server | None = None
        self._web: web.Server | None = None

    async def __aenter__(self) -> Self:
        """Start."""
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        """Stop."""
        await self.stop()

    async def start(self) -> None:
        """Listen, also again at the same port."""
        self._web = web.Server(self._serve, access_log=None)
        self._server = await asyncio.get_running_loop().create_server(
            self._web, self.host, self.port
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Be gone at once, as without power. Nothing says goodbye."""
        if self._server is None or self._web is None:
            return
        self._server.close()
        for connection in self._web.connections:
            if connection.transport is not None:
                connection.transport.abort()
        await self._web.shutdown(0.01)
        # A request whose client is gone goes on by itself, such as one that waits in silence.
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=2)
        self._server = self._web = None

    def next(self, *faults: Fault) -> None:
        """What the next requests get, one after the other. Also a handshake is a request."""
        self._faults.extend(faults)

    async def push(self, text: str) -> None:
        """Send a message to all clients of `/ws`, whatever it is."""
        for client in self.clients:
            await client.socket.send_str(text)

    async def close_live(self, code: int = 1012) -> None:
        """Close all connections of `/ws`. 1012 is what a restart does."""
        for client in list(self.clients):
            await client.socket.close(code=code)

    # HTTP

    def _watch(self, task: asyncio.Task[Any] | None) -> None:
        """Let `stop()` wait for the end of this task."""
        if task is not None and task not in self._tasks:
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _serve(self, request: web.BaseRequest) -> web.StreamResponse:
        self._watch(asyncio.current_task())
        body = await request.read()
        path = request.raw_path.partition("?")[0]
        self.requests.append(Request(request.method, path.removeprefix(BASE), body))
        if self.log:
            self.log(f"{request.method} {path} {body.decode(errors='replace')}")
        self._open += 1
        self.most_at_once = max(self.most_at_once, self._open)
        try:
            fault = self._faults.pop(0) if self._faults else obey
            if (response := await fault(request)) is not None:
                return response
            while self.silent:  # noqa: ASYNC110 (a test only has to set a field)
                await asyncio.sleep(0.01)
            if path == f"{BASE}/ws":
                if request.headers.get("Upgrade", "").lower() == "websocket":
                    return await self._live(request)
                raise Refusal(426, "websocket_only", "connect to this with a WebSocket")
            if "Transfer-Encoding" in request.headers:
                raise Refusal(411, "length_required", "send a Content-Length header")
            status, content = self._answer(request.method, path, body)
        except Refusal as refusal:
            status, content = refusal.status, {"error": refusal.error}
        finally:
            self._open -= 1
        if content is None:
            return web.Response(status=status)
        return web.Response(status=status, text=_text(content), content_type="application/json")

    def _answer(self, method: str, path: str, body: bytes) -> Answer:
        routes, limit = self._routes(path)
        if method not in routes:
            raise Refusal(405, "method_not_allowed", "method not supported here")
        if len(body) > limit:
            raise Refusal(413, "body_too_large", f"body is limited to {limit} bytes")
        return routes[method](body)

    def _routes(self, path: str) -> tuple[dict[str, Route], int]:
        """The methods of a path, and how long the body can be."""
        match path.removeprefix(f"{BASE}/").split("/"):
            case ["info"]:
                return {"GET": lambda _: (200, self._info())}, 1024
            case ["config"]:
                return {"GET": lambda _: (200, self._config())}, 4096
            case ["state"]:
                return {"GET": lambda _: (200, self.state), "PATCH": self._patch_state}, 1024
            case ["segments"]:
                return {
                    "GET": lambda _: (200, self._segment_list()),
                    "PUT": self._put_segments,
                }, 4096
            case ["segments", index]:
                return {
                    "GET": lambda _: (200, self.segments[self._segment(index)]),
                    "PATCH": lambda body: self._patch_segment(index, body),
                }, 2048
            case ["relays"]:
                return {"GET": lambda _: (200, self._relay_list())}, 1024
            case ["relays", index]:
                return {
                    "GET": lambda _: (200, self._relay(index)),
                    "PATCH": lambda body: self._patch_relay(index, body),
                }, 1024
            case ["effects"]:
                return {"GET": lambda _: (200, self._effect_list())}, 1024
            case ["effects", slug]:
                return {"GET": lambda _: (200, self._schema(slug))}, 1024
            case ["palettes"]:
                return {"GET": lambda _: (200, self._palette_list())}, 1024
            case ["presets"]:
                return {"GET": lambda _: (200, self._preset_list())}, 1024
            case ["presets", name]:
                return {
                    "PUT": lambda body: self._put_preset(name, body),
                    "DELETE": lambda _: self._delete_preset(name),
                }, 4096
            case ["presets", name, "apply"]:
                return {"POST": lambda body: self._apply_preset(name, body)}, 1024
        raise Refusal(404, "not_found", "no such resource")

    def _info(self) -> Object:
        return {
            "id": self.id,
            "version": "0.1.0",
            "firmware": {"build": "d6d4d7dad61c925c", "slot": "ota_0", "confirmed": True},
            "chip": {"model": "esp32", "cores": 2},
            "flash_size": 4 << 20,
            **self.telemetry,
            "lanes": [{"pixel_type": "ws2812", "data_pin": 16, "length": self.leds, "error": None}],
            "network": {
                "connected": True,
                "portal_active": False,
                "ssid": "Example",
                "ip": "192.0.2.10",
                "hostname": "lumicore",
            },
        }

    def _config(self) -> Object:
        """Only what somebody may want to read."""
        return {"device_name": self.name, "hostname": "lumicore", "mdns_enabled": True}

    # State and segments

    def _patch_state(self, body: bytes) -> Answer:
        new = dict(self.state)
        for key, value in _read_object(body).items():
            match key:
                case "on":
                    new[key] = _read_bool(value, key)
                case "brightness":
                    new[key] = _read_int(value, 0, 255, key)
                case "target_fps":
                    new[key] = _read_int(value, 1, 240, key)
                case "transition_ms":
                    _read_int(value, 0, MAX_TRANSITION_MS, key)
                case _:
                    raise _unknown(key)
        self.state = new
        return 200, new

    def _new_segment(self, start: int, length: int) -> Object:
        return {
            "name": "",
            "start": start,
            "length": length,
            "on": True,
            "brightness": 255,
            "effect": "fire",
            "params": self.effects["fire"].defaults,
            "error": None,
        }

    def _segment_list(self) -> Object:
        return {"segments": self.segments, "leds": self.leds}

    def _segment(self, text: str) -> int:
        index = int(text) if re.fullmatch("[0-7]", text) else MAX_SEGMENTS
        if index >= len(self.segments):
            raise Refusal(404, "not_found", "no such segment")
        return index

    def _patch_segment(self, text: str, body: bytes) -> Answer:
        index = self._segment(text)
        fields = _read_object(body)
        if "transition_ms" in fields:
            _read_int(fields.pop("transition_ms"), 0, MAX_TRANSITION_MS, "transition_ms")
        new = self._change(self.segments[index], fields)
        self.segments[index] = new
        return 200, new

    def _change(self, old: Object, fields: Object, prefix: str = "") -> Object:
        """The segment after a request, which is complete or not at all."""
        new = dict(old)
        for key, value in fields.items():
            match key:
                case "on":
                    new[key] = _read_bool(value, prefix + key)
                case "brightness":
                    new[key] = _read_int(value, 0, 255, prefix + key)
                case "name" | "effect":
                    if not isinstance(value, str):
                        raise Refusal(400, "invalid_type", "must be a string", prefix + key)
                    if key == "name" and not _valid_name(value):
                        raise Refusal(
                            400,
                            "invalid_value",
                            "must be at most 32 bytes of UTF-8 without control characters",
                            prefix + key,
                        )
                    new[key] = value
                case "params":
                    if not isinstance(value, dict):
                        raise Refusal(400, "invalid_type", "must be an object", prefix + key)
                case _:
                    raise _unknown(prefix + key)
        if "effect" in fields:
            effect = self._find_effect(new["effect"], prefix + "effect")
            # The current one keeps its values. A live script ends.
            if new["effect"] != old["effect"]:
                new |= {"params": effect.defaults, "error": None}
            for key in ("live", "hash", "live_error"):
                new.pop(key, None)
        if params := fields.get("params"):
            new["params"] = {
                **new["params"],
                **self._read_params(new["effect"], params, prefix + "params."),
            }
        return new

    def _find_effect(self, slug: str, key: str, status: int = 400) -> Effect:
        effect = self.effects.get(slug)
        if effect is None:
            raise Refusal(status, "unknown_effect", "there is no such effect", key)
        if effect.damaged:
            raise _damaged_script()
        return effect

    def _read_params(self, slug: str | None, params: Object, prefix: str) -> Object:
        # This does not know the parameters of a live script.
        known = self.effects[slug].params if slug else {}
        values = {}
        for key, value in params.items():
            if key not in known:
                raise Refusal(400, "unknown_key", "unknown parameter", prefix + key)
            values[key] = self._read_param(known[key], value, prefix + key)
        return values

    def _read_param(self, param: Object, value: Any, key: str) -> Any:
        wrong = "invalid_type"
        match param["x-lumicore"]["type"]:
            case "int":
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                return _read_int(value, param["minimum"], param["maximum"], key)
            case "bool":
                return _read_bool(value, key)
            case "enum":
                if not isinstance(value, str):
                    raise Refusal(400, wrong, "must be a string", key)
                if value not in param["enum"]:
                    options = ", ".join(param["enum"])
                    raise Refusal(400, "unknown_option", f"must be one of {options}", key)
            case "color":
                if not isinstance(value, str) or not re.fullmatch(_COLOR, value):
                    message = 'must be a color such as "#ff8000", or "#ff800020" with white'
                    raise Refusal(400, wrong, message, key)
                value = value.lower()
                return value[:7] if value[7:] == "00" else value
            case "palette":
                if not isinstance(value, str):
                    raise Refusal(400, wrong, "must be the slug of a palette", key)
                if value not in self.palettes:
                    raise Refusal(400, "unknown_palette", "there is no such palette", key)
            case kind:
                raise NotImplementedError(kind)
        return value

    def _put_segments(self, body: bytes) -> Answer:
        fields = _read_object(body)
        entries = fields.pop("segments", None)
        if "transition_ms" in fields:
            _read_int(fields.pop("transition_ms"), 0, MAX_TRANSITION_MS, "transition_ms")
        for key in fields:
            raise _unknown(key)
        _check_list(entries)
        new = []
        end = 0
        for index, entry in enumerate(entries):
            prefix = f"segments[{index}]."
            if not isinstance(entry, dict):
                raise Refusal(400, "invalid_type", "must be an object", prefix[:-1])
            rest = {key: value for key, value in entry.items() if key not in ("start", "length")}
            start, end = _read_place(entry, self.leds, end, prefix)
            old = self.segments[index] if index < len(self.segments) else self._new_segment(0, 1)
            place = {"name": "", "start": start, "length": end - start}
            new.append(self._change({**old, **place}, rest, prefix))
        self.segments = new
        return 200, self._segment_list()

    # Relays

    def _relay_list(self) -> Object:
        """Those that follow the light are switched here."""
        lit = self.state["on"] and any(segment.get("on") for segment in self.segments)
        for relay in self.relays:
            if relay["mode"] == "light":
                relay["on"] = relay["target"] = lit
        return {"relays": self.relays}

    def _relay(self, text: str) -> Object:
        relays: list[Object] = self._relay_list()["relays"]
        if not re.fullmatch("[0-9]", text) or int(text) >= len(relays):
            raise Refusal(404, "not_found", "no such relay")
        return relays[int(text)]

    def _patch_relay(self, text: str, body: bytes) -> Answer:
        relay = self._relay(text)
        fields = _read_object(body)
        for key, value in fields.items():
            if key != "on":
                raise _unknown(key)
            _read_bool(value, key)
        if fields and relay["mode"] != "manual":
            message = "this relay follows the light and cannot be switched"
            raise Refusal(409, "follows_light", message, "on")
        if fields:
            relay["target"] = fields["on"]
            if not self.relays_wait:
                relay["on"] = fields["on"]
        return 200, relay

    # Lists

    def _effect_list(self) -> Object:
        return {
            "effects": [
                {
                    "slug": slug,
                    "builtin": effect.builtin,
                    "name": slug if effect.damaged else effect.name,
                    "version": None if effect.damaged else 1,
                    "hash": None if effect.damaged else effect.hash,
                }
                for slug, effect in self.effects.items()
            ]
        }

    def _schema(self, slug: str) -> Object:
        effect = self.effects.get(slug)
        if effect is None:
            raise _no_file()
        if effect.damaged:
            raise _damaged_script()
        return {
            "slug": slug,
            "builtin": effect.builtin,
            "hash": effect.hash,
            "name": effect.name,
            "version": 1,
            "schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "additionalProperties": False,
                "properties": effect.params,
            },
            "saved_transition_ms": None,
        }

    def _palette_list(self) -> Object:
        return {
            "palettes": [
                {
                    "slug": slug,
                    "builtin": palette["builtin"],
                    "hash": _hash({"name": palette["name"], "stops": palette["stops"]}),
                    "name": palette["name"],
                    "stops": palette["stops"],
                }
                for slug, palette in self.palettes.items()
            ]
        }

    # Presets

    def _preset_list(self) -> Object:
        return {"presets": [{"name": name, **preset} for name, preset in self.presets.items()]}

    def save_preset(self, name: str, segments: list[Object] | None = None) -> None:
        """Store a preset with these segments, or with what is selected now."""
        keys = ("start", "length", "on", "brightness", "effect", "params")
        if segments is None:
            segments = [{key: segment[key] for key in keys} for segment in self.segments]
        self.presets[name] = {"transition_ms": None, "segments": segments}

    def _put_preset(self, encoded: str, body: bytes) -> Answer:
        name = _decode(encoded)
        fields = _read_object(body) if body else {}
        transition_ms = fields.pop("transition_ms", None)
        if transition_ms is not None:
            _read_int(transition_ms, 0, MAX_TRANSITION_MS, "transition_ms")
        segments = fields.pop("segments", None)
        for key in fields:
            raise _unknown(key)
        if segments is not None:
            _check_preset(segments)
        if not name or name in (".", "..") or not _valid_name(name):
            raise Refusal(
                400,
                "invalid_name",
                "must have 1 to 32 bytes of UTF-8 without control characters, "
                "and not be . or .. (send / as %2F)",
            )
        is_new = name not in self.presets
        if is_new and len(self.presets) >= MAX_PRESETS:
            raise Refusal(507, "storage_full", "there are 32 presets already, delete one")
        self.save_preset(name, segments)
        self.presets[name]["transition_ms"] = transition_ms
        return 201 if is_new else 200, {"name": name, **self.presets[name]}

    def _delete_preset(self, encoded: str) -> Answer:
        if self.presets.pop(_decode(encoded), None) is None:
            raise _no_file()
        return 204, None

    def _apply_preset(self, encoded: str, body: bytes) -> Answer:
        for key, value in (_read_object(body) if body else {}).items():
            if key != "transition_ms":
                raise _unknown(key)
            if value is not None:
                _read_int(value, 0, MAX_TRANSITION_MS, key)
        preset = self.presets.get(_decode(encoded))
        if preset is None:
            raise _no_file()
        if preset["segments"] is None:
            message = "the preset is damaged, save it again or delete it"
            raise Refusal(500, "preset_damaged", message)
        entries: list[Object] = preset["segments"]
        # Entries that do not fit are ignored, also if their effect does not exist.
        if has_layout := "start" in entries[0]:
            entries = [entry for entry in entries if entry["start"] < self.leds] or [
                {**entries[0], "start": 0, "length": self.leds}
            ]
        else:
            entries = entries[: len(self.segments)]
        for index, entry in enumerate(entries):
            self._find_effect(entry["effect"], f"segments[{index}].effect", 409)
        if has_layout:
            self.segments = [
                self._apply(self._place(index, entry), entry) for index, entry in enumerate(entries)
            ]
        else:
            # What has no entry stays as it is.
            for index, entry in enumerate(entries):
                self.segments[index] = self._apply(self.segments[index], entry)
        return 200, self._segment_list()

    def _place(self, index: int, entry: Object) -> Object:
        """The segment with this index at a new place. It keeps its name."""
        old = self.segments[index] if index < len(self.segments) else self._new_segment(0, 1)
        length = min(entry["length"], self.leds - entry["start"])
        return {**old, "start": entry["start"], "length": length}

    def _apply(self, segment: Object, entry: Object) -> Object:
        effect = self.effects[entry["effect"]]
        params = effect.defaults
        for key, value in entry["params"].items():
            # What cannot be used is the default.
            with contextlib.suppress(Refusal):
                params |= self._read_params(entry["effect"], {key: value}, "")
        return {
            **{key: segment[key] for key in ("name", "start", "length")},
            "on": entry.get("on", segment["on"]),
            "brightness": entry.get("brightness", segment["brightness"]),
            "effect": entry["effect"],
            "params": params,
            "error": None,
        }

    # /ws

    async def _live(self, request: web.BaseRequest) -> web.StreamResponse:
        socket = web.WebSocketResponse(autoping=False, compress=False, timeout=1)
        await socket.prepare(request)
        if len(self.clients) >= MAX_LIVE:
            await socket.close(code=1013)
            return socket
        assert request.transport is not None
        client = _LiveClient(socket, request.transport)
        self.clients.append(client)
        push = asyncio.create_task(self._push_to(client))
        self._watch(push)
        # It stays open for long, and is not a request that others wait for.
        self._open -= 1
        try:
            async for message in socket:
                if message.type is WSMsgType.PONG:
                    client.pongs += 1
                    client.waiting_since = None
                elif message.type is WSMsgType.PING:
                    if not self.silent:
                        await socket.pong(message.data)
                else:
                    await socket.close(code=1003)
        finally:
            self._open += 1
            self.clients.remove(client)
            push.cancel()
        return socket

    async def _push_to(self, client: _LiveClient) -> None:
        """Send what is different from what the client has heard, until it is gone."""
        heard: dict[str, str] = {}
        lists = self._list_texts()
        due = 0.0
        with contextlib.suppress(ConnectionError):
            while True:
                now = time.monotonic()
                if not self.silent:
                    messages = self._messages()
                    for key, text in messages.items():
                        if heard.get(key) != text:
                            await client.socket.send_str(text)
                    heard = messages
                    is_due = now >= due
                    if is_due:
                        due = now + self.telemetry_interval
                        text = _text({"type": "telemetry", "data": self.telemetry})
                        await client.socket.send_str(text)
                    old, lists = lists, self._list_texts()
                    for path, text in lists.items():
                        if old[path] != text:
                            await client.socket.send_str(_text({"type": "changed", "path": path}))
                    if client.waiting_since is None:
                        if is_due:
                            client.waiting_since = now
                            await client.socket.ping()
                    elif now - client.waiting_since > self.pong_timeout:
                        client.transport.abort()
                        return
                await asyncio.sleep(self.interval)

    def _messages(self) -> dict[str, str]:
        """In the order of the device: the number of segments comes before them."""
        messages: dict[str, Object] = {
            "state": {"type": "state", "data": self.state},
            "segments": {"type": "segments", "count": len(self.segments)},
        }
        for index, segment in enumerate(self.segments):
            messages[str(index)] = {"type": "segment", "index": index, "data": segment}
        messages["relays"] = {"type": "relays", "data": self._relay_list()}
        return {key: _text(message) for key, message in messages.items()}

    def _list_texts(self) -> dict[str, str]:
        return {
            "/config": _text(self._config()),
            "/effects": _text(self._effect_list()),
            "/palettes": _text(self._palette_list()),
            "/presets": _text(self._preset_list()),
        }


# Strict reading of requests, as in json_body.cpp


def _read_object(body: bytes) -> Object:
    if not body.strip():
        raise Refusal(400, "empty_body", "request body is empty")
    try:
        value = json.loads(body)
    except ValueError as err:
        raise Refusal(400, "invalid_json", "body is not valid JSON: InvalidInput") from err
    if not isinstance(value, dict):
        raise Refusal(400, "invalid_type", "body must be a JSON object")
    return value


def _read_bool(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise Refusal(400, "invalid_type", "must be true or false", key)
    return value


def _read_int(value: Any, low: int, high: int, key: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise Refusal(400, "invalid_type", "must be an integer", key)
    if not low <= value <= high:
        raise Refusal(400, "out_of_range", f"must be from {low} to {high}", key)
    return value


def _read_place(entry: Object, leds: int, end: int, prefix: str) -> tuple[int, int]:
    """Start and end of a segment. `end` is that of the one before."""
    for key in ("start", "length"):
        if key not in entry:
            raise Refusal(400, "missing_key", "this field is required", prefix + key)
    start = _read_int(entry["start"], 0, leds - 1, prefix + "start")
    length = _read_int(entry["length"], 1, leds - start, prefix + "length")
    if start < end:
        message = f"must be behind the segment before, which ends at {end}"
        raise Refusal(400, "invalid_value", message, prefix + "start")
    return start, start + length


def _check_list(segments: Any) -> None:
    if not isinstance(segments, list) or not 1 <= len(segments) <= MAX_SEGMENTS:
        raise Refusal(400, "invalid_type", "must be a list of 1 to 8 segments", "segments")


def _check_preset(segments: Any) -> None:
    """Only the form: an effect may come later."""
    _check_list(segments)
    known = {"start", "length", "on", "brightness", "effect", "params"}
    for index, entry in enumerate(segments):
        if not isinstance(entry, dict):
            raise Refusal(400, "invalid_type", "must be an object", f"segments[{index}]")
    has_layout = any("start" in entry or "length" in entry for entry in segments)
    end = 0
    for index, entry in enumerate(segments):
        prefix = f"segments[{index}]."
        for key, value in entry.items():
            if key not in known:
                raise _unknown(prefix + key)
            if key == "on":
                _read_bool(value, prefix + key)
            if key == "brightness":
                _read_int(value, 0, 255, prefix + key)
        if not isinstance(entry.get("effect"), str):
            message = "must be the slug of an effect"
            raise Refusal(400, "invalid_type", message, prefix + "effect")
        if not isinstance(entry.get("params"), dict):
            raise Refusal(400, "invalid_type", "must be an object", prefix + "params")
        if has_layout:
            _, end = _read_place(entry, 65535, end, prefix)


def _unknown(key: str) -> Refusal:
    return Refusal(400, "unknown_key", "unknown field", key)


def _no_file() -> Refusal:
    return Refusal(404, "not_found", "there is no such file")


def _damaged_script() -> Refusal:
    message = "the stored script is damaged, upload it again or delete it"
    return Refusal(500, "script_error", message)


def _valid_name(name: str) -> bool:
    return len(name.encode(errors="replace")) <= 32 and not re.search("[\x00-\x1f\x7f]", name)


def _decode(encoded: str) -> str:
    """The name of a preset. A `+` is a plus. Empty if there cannot be such a name."""
    try:
        return unquote_to_bytes(encoded).decode()
    except UnicodeDecodeError:
        return ""


# By itself


def _demo(args: argparse.Namespace) -> FakeDevice:
    device = FakeDevice(id=args.id, name=args.name, host=args.host, port=args.port, log=print)
    flow = {"effect": "flow", "params": device.effects["flow"].defaults}
    solid = {"effect": "solid", "params": device.effects["solid"].defaults}
    whole = {"start": 0, "length": 60, "on": True, "brightness": 255}
    left = {"start": 0, "length": 40, "on": True, "brightness": 255}
    right = {"start": 40, "length": 20, "on": True, "brightness": 128}
    device.save_preset("Evening", [{**whole, **solid}])
    device.save_preset("Movie night / ä", [{**left, **flow}, {**right, **solid}])
    if args.segments > 1:
        size = device.leds // args.segments
        new = [device._new_segment(index * size, size) for index in range(args.segments)]
        device.segments = new
    return device


async def _run(device: FakeDevice) -> None:
    async with device:
        print(f"{device.name} ({device.id}) is at {device.host}:{device.port}", flush=True)
        start = time.monotonic()
        uptime = device.telemetry["uptime_s"]
        while True:
            await asyncio.sleep(1)
            device.telemetry["uptime_s"] = uptime + int(time.monotonic() - start)


def main() -> None:
    """Run until Ctrl+C, and print each request."""
    parser = argparse.ArgumentParser(description="A fake Lumicore device.")
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 for others in the network")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--id", default="0102a3040abc")
    parser.add_argument("--name", default="Shelf")
    parser.add_argument("--segments", type=int, choices=range(1, MAX_SEGMENTS + 1), default=1)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run(_demo(parser.parse_args())))


if __name__ == "__main__":
    main()
