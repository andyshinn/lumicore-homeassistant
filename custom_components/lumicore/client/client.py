"""The only code that speaks HTTP and WebSocket to a device."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Mapping
from typing import Any
from urllib.parse import quote

from aiohttp import (
    ClientError,
    ClientHandlerType,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    ClientWSTimeout,
    DummyCookieJar,
    WSCloseCode,
    WSMsgType,
)
from yarl import URL

from .errors import ApiError, BadAnswer, CannotConnect, InvalidValue, LiveFull, UnsupportedFirmware
from .models import (
    Changed,
    DeviceInfo,
    Effect,
    EffectSchema,
    Json,
    LiveMessage,
    Palette,
    Preset,
    Relay,
    Segment,
    SegmentCount,
    State,
    Telemetry,
    _get,
    _get_optional,
)

DEFAULT_PORT = 80

_API = "/api/v1"
# For one try, until the end of the answer. The longest list takes half a second.
_TIMEOUT = 15.0
# Also for finding the address.
_CONNECT_TIMEOUT = 5.0
_MAX_ANSWER = 1 << 20
# Before each further try while the device is busy.
_PAUSES = (0.25, 0.5, 1.0)

# The device sends telemetry and a ping every 2 s.
_SILENCE = 10.0
# For the answer to our close. An updating device does not answer.
_CLOSE_TIMEOUT = 2.0
# The firmware cannot send more in one message.
_MAX_MESSAGE = 1 << 16
_LISTS = ("/config", "/effects", "/palettes", "/presets")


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
        self.may_change: Callable[[], bool] = lambda: True
        """Asked right before a change is sent, which can be long after it was asked for: it waits
        for other requests, and is sent again while the device is busy."""
        self._lock = asyncio.Lock()

    async def get_info(self) -> DeviceInfo:
        """Who the device is."""
        return DeviceInfo.from_json(await self._request("GET", "/info"))

    async def get_telemetry(self) -> Telemetry:
        """The telemetry in `GET /info`."""
        return Telemetry.from_json(await self._request("GET", "/info"))

    async def get_name(self) -> str:
        """`device_name` in `GET /config`, which needs no token."""
        return _get(await self._request("GET", "/config"), "device_name", str)

    async def get_state(self) -> State:
        """Power and brightness of the device."""
        return State.from_json(await self._request("GET", "/state"))

    async def get_segments(self) -> tuple[Segment, ...]:
        """All segments, by index."""
        try:
            return _read_segments(await self._request("GET", "/segments"))
        except ApiError as err:
            if err.status == 404:
                raise UnsupportedFirmware("there are no segments") from err
            raise

    async def get_relays(self) -> tuple[Relay, ...]:
        """All relays, by index, also those that follow the light."""
        return _read_relays(await self._request("GET", "/relays"))

    async def get_effects(self) -> tuple[Effect, ...]:
        """The catalogue."""
        answer = await self._request("GET", "/effects")
        return tuple(Effect.from_json(entry) for entry in _get(answer, "effects", list))

    async def get_effect_schema(self, slug: str) -> EffectSchema:
        """The parameters of one effect. Expensive for the device, so only for effects that run."""
        return EffectSchema.from_json(await self._request("GET", f"/effects/{_encode(slug)}"))

    async def get_palettes(self) -> tuple[Palette, ...]:
        """All palettes."""
        answer = await self._request("GET", "/palettes")
        return tuple(Palette.from_json(entry) for entry in _get(answer, "palettes", list))

    async def get_presets(self) -> tuple[Preset, ...]:
        """All presets, in no fixed order."""
        answer = await self._request("GET", "/presets")
        return tuple(Preset.from_json(entry) for entry in _get(answer, "presets", list))

    async def set_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        transition_ms: int | None = None,
    ) -> State:
        """Change what is not None."""
        return State.from_json(
            await self._request(
                "PATCH", "/state", on=on, brightness=brightness, transition_ms=transition_ms
            )
        )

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
        answer = await self._request(
            "PATCH",
            f"/segments/{index}",
            on=on,
            brightness=brightness,
            effect=effect,
            params=None if params is None else dict(params),
            transition_ms=transition_ms,
        )
        return Segment.from_json(index, answer)

    async def apply_preset(
        self, name: str, *, transition_ms: int | None = None
    ) -> tuple[Segment, ...]:
        """Apply a preset. It can change the number of segments."""
        path = f"/presets/{_encode(name)}/apply"
        return _read_segments(await self._request("POST", path, transition_ms=transition_ms))

    async def set_relay(self, index: int, on: bool) -> Relay:
        """Switch a manual relay."""
        return Relay.from_json(index, await self._request("PATCH", f"/relays/{index}", on=on))

    async def listen(self) -> AsyncGenerator[LiveMessage]:
        """Connect to `/ws` and yield each message that is known.

        Raises `LiveFull` if there is no place, `CannotConnect` when the connection cannot be
        made, ends, or is silent for 10 s, and `BadAnswer` for a known message that is wrong. It
        never just stops. `aclose()` disconnects, and leaving a loop does not, so use it with
        `contextlib.aclosing`: there are only 4 places.

        Take each message soon. Pings are only answered while this waits for the next one, and the
        device drops who does not answer for 10 s.
        """
        url = self._url("/ws")
        # ws_connect() itself follows redirects, which only a session can prevent. This one uses the
        # connections of the other, and does not close them.
        async with ClientSession(
            connector=self.session.connector,
            connector_owner=False,
            cookie_jar=DummyCookieJar(),
            middlewares=(_refuse_redirect,),
            timeout=ClientTimeout(total=None),
        ) as session:
            async with self._lock:
                socket = await _connect(session, url)
            async with socket:
                while True:
                    message = _read_message(await _receive(socket))
                    if message is not None:
                        yield message

    async def _request(self, method: str, path: str, **fields: Any) -> Json:
        """Send a request, with the fields that are not None, and return the object it answers."""
        data = None
        if method != "GET":
            data = _write_json({key: value for key, value in fields.items() if value is not None})
        async with self._lock:
            for pause in _PAUSES:
                try:
                    return await self._try(method, path, data)
                except ApiError as err:
                    # Only then it is certain that nothing has changed.
                    if err.status != 503 or err.code not in ("busy", "out_of_memory"):
                        raise
                await asyncio.sleep(pause)
            return await self._try(method, path, data)

    async def _try(self, method: str, path: str, data: bytes | None) -> Json:
        url = self._url(path)
        if method != "GET" and not self.may_change():
            raise CannotConnect("the connection is lost")
        try:
            async with self.session.request(
                method,
                url,
                data=data,
                headers=None if data is None else {"Content-Type": "application/json"},
                allow_redirects=False,
                raise_for_status=False,
                timeout=ClientTimeout(total=_TIMEOUT, connect=_CONNECT_TIMEOUT),
            ) as response:
                text = await _read_body(response)
        except TimeoutError as err:
            raise CannotConnect("no complete answer in time") from err
        except (ClientError, OSError) as err:
            raise CannotConnect(_reason(err)) from err
        if 300 <= response.status < 400:
            raise BadAnswer("a redirect, which a Lumicore device never sends")
        if response.status >= 400:
            raise _read_error(response.status, text)
        return _read_json(text)

    def _url(self, path: str) -> URL:
        if self.session.closed:
            raise CannotConnect("the session is closed")
        try:
            address = URL.build(scheme="http", host=self.host, port=self.port)
        except ValueError as err:
            raise CannotConnect(f"{self.host} is not an address") from err
        return address.with_path(_API + path, encoded=True)


async def _refuse_redirect(request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
    response = await handler(request)
    if 300 <= response.status < 400:
        response.close()
        raise BadAnswer("a redirect, which a Lumicore device never sends")
    return response


async def _connect(session: ClientSession, url: URL) -> ClientWebSocketResponse:
    try:
        async with asyncio.timeout(_CONNECT_TIMEOUT):
            return await session.ws_connect(
                url,
                timeout=ClientWSTimeout(ws_receive=_SILENCE, ws_close=_CLOSE_TIMEOUT),
                max_msg_size=_MAX_MESSAGE,
            )
    except TimeoutError as err:
        raise CannotConnect("no answer in time") from err
    except (ClientError, OSError) as err:
        raise CannotConnect(_reason(err)) from err


async def _receive(socket: ClientWebSocketResponse) -> str:
    """Wait for the next text. A ping counts as a sign of life, but is not returned."""
    while True:
        try:
            message = await socket.receive()
        except TimeoutError as err:
            raise CannotConnect(f"silent for {_SILENCE:g} s") from err
        except (ClientError, OSError) as err:
            raise CannotConnect(_reason(err)) from err
        if message.type is WSMsgType.TEXT:
            return str(message.data)
        if message.type is WSMsgType.BINARY:
            continue  # unknown, like a type that is not known
        if message.type is WSMsgType.ERROR:
            raise CannotConnect(_reason(message.data))
        if socket.close_code == WSCloseCode.TRY_AGAIN_LATER:
            raise LiveFull("all places for live connections are taken")
        raise CannotConnect(f"the connection has ended ({socket.close_code})")


def _read_message(text: str) -> LiveMessage | None:
    """None if it is not known."""
    message = _read_json(text)
    match message.get("type"):
        case "state":
            return State.from_json(_get(message, "data", dict))
        case "segments":
            return SegmentCount(_get(message, "count", int))
        case "segment":
            return Segment.from_json(_get(message, "index", int), _get(message, "data", dict))
        case "relays":
            return _read_relays(_get(message, "data", dict))
        case "telemetry":
            return Telemetry.from_json(_get(message, "data", dict))
        case "changed":
            path = _get(message, "path", str)
            return Changed(path) if path in _LISTS else None
    return None


def _read_segments(answer: Json) -> tuple[Segment, ...]:
    return tuple(
        Segment.from_json(index, entry)
        for index, entry in enumerate(_get(answer, "segments", list))
    )


def _read_relays(answer: Json) -> tuple[Relay, ...]:
    return tuple(
        Relay.from_json(index, entry) for index, entry in enumerate(_get(answer, "relays", list))
    )


def _read_error(status: int, text: bytes) -> ApiError:
    try:
        error = _get(_read_json(text), "error", dict)
        return ApiError(
            status,
            _get(error, "code", str),
            _get(error, "message", str),
            _get_optional(error, "key", str),
        )
    except BadAnswer:
        return ApiError(status, f"http_{status}", f"the answer has the status {status}")


async def _read_body(response: ClientResponse) -> bytes:
    """Read all of it, or raise the error of aiohttp if it breaks off."""
    body = bytearray()
    async for part in response.content.iter_chunked(1 << 16):
        body += part
        if len(body) > _MAX_ANSWER:
            raise BadAnswer("the answer is too long")
    return bytes(body)


def _read_json(text: bytes | str) -> Json:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError) as err:
        raise BadAnswer("the answer is not JSON") from err
    if not isinstance(value, dict):
        raise BadAnswer("the answer is not an object")
    return value


def _write_json(fields: Json) -> bytes:
    try:
        return json.dumps(fields, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError) as err:
        raise InvalidValue(str(err)) from err


def _encode(name: str) -> str:
    """As `encodeURIComponent` does it, which the firmware expects."""
    return quote(name, safe="!*'()", errors="replace")


def _reason(err: BaseException) -> str:
    return str(err) or type(err).__name__
