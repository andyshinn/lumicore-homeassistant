"""The same requests to the fake device and to a real one, to see that the fake is still like it.

With `LUMICORE_TEST_HOST` it uses that device, as an IP address and maybe a port. Boards are shared:

    LUMICORE_TEST_HOST=192.0.2.10 <firmware>/scripts/with-board.sh \
        uv run pytest tests/test_contract.py

It is at a low brightness meanwhile, and gets its state and segments back. No relay is switched, and
nothing needs the token. A device with a live script is skipped, because that cannot be put back.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

import pytest
import pytest_socket
from aiohttp import ClientError, ClientSession, ClientTimeout

from custom_components.lumicore.client import (
    ApiError,
    Changed,
    LiveFull,
    LiveMessage,
    LumicoreClient,
    Preset,
    SegmentCount,
    State,
    Telemetry,
)

from . import fake_device as fakes
from .fake_device import FakeDevice, Object

REAL = os.environ.get("LUMICORE_TEST_HOST", "")
BRIGHTNESS = 12
KEYS = ("name", "start", "length", "on", "brightness", "effect", "params")


class Board:
    """The device, with requests that the client does not have."""

    def __init__(self, session: ClientSession, host: str, port: int) -> None:
        """Nothing is sent yet."""
        self.session = session
        self.url = f"http://{host}:{port}/api/v1"
        self.client = LumicoreClient(session, host, port)
        # With a slash and more that must be encoded. Nothing on the device has this name.
        self.preset = f"test {secrets.token_hex(4)}/ä"
        self.preset_path = "/presets/" + self.preset.replace(" ", "%20").replace(
            "/", "%2F"
        ).replace("ä", "%C3%A4")

    async def send(self, method: str, path: str, body: str | Object = "") -> tuple[int, Any]:
        """One request. The answer is its status and the JSON in it."""
        async with self.session.request(
            method,
            self.url + path,
            data=(body if isinstance(body, str) else json.dumps(body)).encode() or None,
            timeout=ClientTimeout(total=20),
            allow_redirects=False,
        ) as response:
            text = await response.read()
            return response.status, json.loads(text) if text else None

    async def get(self, path: str) -> Any:
        """What a route answers."""
        status, value = await self.send("GET", path)
        assert status == 200, value
        return value

    async def insist(
        self, method: str, path: str, body: str | Object = "", also: int = 200
    ) -> str | None:
        """Send something that can be repeated, a few times if needed. Returns what is wrong."""
        problem = ""
        for pause in (0.1, 1, 2, 0):
            try:
                status, value = await self.send(method, path, body)
            except (ClientError, OSError, ValueError) as err:  # also an answer without JSON
                problem = f"{method} {path}: {err!r}"
            else:
                if status in (200, 204, also):
                    return None
                problem = f"{method} {path}: {status} {value}"
                if status != 503:
                    break
            await asyncio.sleep(pause)
        return problem

    async def put_back(self, state: Object, segments: list[Object]) -> list[str]:
        """Restore each part, whatever happens to the others. Returns what is wrong."""
        problems = [
            await self.insist("PUT", "/segments", {"segments": segments, "transition_ms": 0}),
            await self.insist(
                "PATCH", "/state", {"on": state["on"], "brightness": state["brightness"]}
            ),
            await self.insist("DELETE", self.preset_path, also=404),
        ]
        return [problem for problem in problems if problem]


def _parts(layout: Object) -> list[Object]:
    """What `PUT /segments` needs to restore them."""
    return [{key: segment[key] for key in KEYS} for segment in layout["segments"]]


def _in_use(fake: FakeDevice) -> None:
    """A device is not always as new."""
    fake.state |= {"on": False, "brightness": 100}
    fake.segments[0] |= {
        "name": "Mine",
        "on": False,
        "brightness": 3,
        "effect": "solid",
        "params": {"color": "#00ff00", "taper": 3, "ends": "start"},
    }


@pytest.fixture(params=["real"] if REAL else ["new", "in use"])
async def board(socket_enabled: None, request: pytest.FixtureRequest) -> AsyncGenerator[Board]:
    """The device at a known start: on and dim, and segment 0 has Fire as it is without changes.

    It is put back at the end.
    """
    async with FakeDevice() as fake, ClientSession() as session:
        if request.param == "in use":
            _in_use(fake)
        host, port = fake.host, fake.port
        if REAL:
            host, _, text = REAL.partition(":")
            port = int(text or 80)
            pytest_socket.socket_allow_hosts(["127.0.0.1", host])
        board = Board(session, host, port)
        state = await board.get("/state")
        layout = await board.get("/segments")
        if any(segment["effect"] is None or "live" in segment for segment in layout["segments"]):
            pytest.skip("a live script runs on this device, or its error is kept")
        back = _parts(layout)
        try:
            await board.client.set_state(on=True, brightness=BRIGHTNESS, transition_ms=0)
            # Only another effect starts with its defaults.
            await board.client.set_segment(0, effect="flow", transition_ms=0)
            await board.client.set_segment(
                0, on=True, brightness=255, effect="fire", transition_ms=0
            )
            yield board
        finally:
            assert not await board.put_back(state, back)
        assert await board.get("/state") == state
        assert _parts(await board.get("/segments")) == back
        assert Preset(name=board.preset) not in await board.client.get_presets()


@pytest.mark.skipif(bool(REAL), reason="only for the fake device")
async def test_put_back(socket_enabled: None) -> None:
    """A shared board gets everything back, also if it is busy or a part fails."""
    async with FakeDevice() as fake, ClientSession() as session:
        board = Board(session, fake.host, fake.port)
        state, back = await board.get("/state"), _parts(await board.get("/segments"))
        fake.save_preset(board.preset)
        _in_use(fake)
        # aiohttp itself repeats a PUT that breaks off once.
        fake.next(fakes.drop, fakes.drop, fakes.obey, fakes.busy, fakes.obey, fakes.busy)
        assert await board.put_back(state, back) == []
        assert (fake.state, _parts({"segments": fake.segments})) == (state, back)
        assert not fake.presets

        fake.save_preset(board.preset)
        _in_use(fake)
        # An answer without JSON is tried again, and one that says no is not.
        fake.next(fakes.answer(500, "no JSON"), fakes.refuse(500, "save_failed"))
        assert len(await board.put_back(state, back)) == 1
        assert fake.state == state
        assert not fake.presets


REFUSED = [
    ("GET", "/nope", "", 404, "not_found", None),
    ("DELETE", "/state", "", 405, "method_not_allowed", None),
    ("PATCH", "/state", "", 400, "empty_body", None),
    ("PATCH", "/state", '{"on":', 400, "invalid_json", None),
    ("PATCH", "/state", "[]", 400, "invalid_type", None),
    ("PATCH", "/state", '{"on":1}', 400, "invalid_type", "on"),
    ("PATCH", "/state", '{"brightness":256}', 400, "out_of_range", "brightness"),
    ("PATCH", "/state", '{"brightness":1.5}', 400, "invalid_type", "brightness"),
    ("PATCH", "/state", '{"bri":1}', 400, "unknown_key", "bri"),
    ("PATCH", "/state", '{"transition_ms":60001}', 400, "out_of_range", "transition_ms"),
    ("PATCH", "/state", " " * 1025, 413, "body_too_large", None),
    ("GET", "/segments/9", "", 404, "not_found", None),
    ("PATCH", "/segments/9", "{}", 404, "not_found", None),
    ("PATCH", "/segments/0", '{"effect":"no-such"}', 400, "unknown_effect", "effect"),
    ("PATCH", "/segments/0", '{"effect":1}', 400, "invalid_type", "effect"),
    ("PATCH", "/segments/0", '{"params":[]}', 400, "invalid_type", "params"),
    ("PATCH", "/segments/0", '{"params":{"x":1}}', 400, "unknown_key", "params.x"),
    ("PATCH", "/segments/0", '{"params":{"cooling":256}}', 400, "out_of_range", "params.cooling"),
    ("PATCH", "/segments/0", '{"params":{"cooling":1.5}}', 400, "invalid_type", "params.cooling"),
    ("PATCH", "/segments/0", '{"params":{"reverse":1}}', 400, "invalid_type", "params.reverse"),
    (
        "PATCH",
        "/segments/0",
        '{"params":{"palette":"x"}}',
        400,
        "unknown_palette",
        "params.palette",
    ),
    ("PATCH", "/segments/0", '{"on":"yes"}', 400, "invalid_type", "on"),
    ("PATCH", "/segments/0", '{"brightness":-1}', 400, "out_of_range", "brightness"),
    ("PATCH", "/segments/0", '{"start":1}', 400, "unknown_key", "start"),
    (
        "PATCH",
        "/segments/0",
        '{"effect":"solid","params":{"color":"red"}}',
        400,
        "invalid_type",
        "params.color",
    ),
    (
        "PATCH",
        "/segments/0",
        '{"effect":"solid","params":{"ends":"x"}}',
        400,
        "unknown_option",
        "params.ends",
    ),
    ("PUT", "/segments", '{"segments":[]}', 400, "invalid_type", "segments"),
    ("PUT", "/segments", '{"segments":[{"start":0}]}', 400, "missing_key", "segments[0].length"),
    (
        "PUT",
        "/segments",
        '{"segments":[{"start":0,"length":2},{"start":1,"length":1}]}',
        400,
        "invalid_value",
        "segments[1].start",
    ),
    ("GET", "/relays/9", "", 404, "not_found", None),
    ("PATCH", "/relays/9", '{"on":true}', 404, "not_found", None),
    ("GET", "/effects/no-such", "", 404, "not_found", None),
    ("POST", "/presets/no-such/apply", "", 404, "not_found", None),
    ("POST", "/presets/no-such/apply", '{"x":1}', 400, "unknown_key", "x"),
    ("GET", "/presets/no-such", "", 405, "method_not_allowed", None),
    ("GET", "/ws", "", 426, "websocket_only", None),
]


async def test_refused(board: Board) -> None:
    """The errors are the same, and nothing changes."""
    before = [await board.get(path) for path in ("/state", "/segments")]
    wrong = []
    for method, path, body, status, code, key in REFUSED:
        got, answer = await board.send(method, path, body)
        error = answer.get("error", {})
        if (got, error.get("code"), error.get("key")) != (status, code, key):
            wrong.append((method, path, body.strip(), got, answer))
        assert error["message"]
    assert not wrong
    assert [await board.get(path) for path in ("/state", "/segments")] == before


async def test_reads(board: Board) -> None:
    """Everything that the integration reads can be read."""
    client = board.client
    assert len((await client.get_info()).id) == 12
    assert await client.get_name()
    assert (await client.get_telemetry()).free_heap > 0
    assert await client.get_segments()
    await client.get_relays()
    await client.get_presets()
    assert {"solid", "fire", "flow"} <= {effect.slug for effect in await client.get_effects()}
    assert {"heat", "aurora"} <= {palette.slug for palette in await client.get_palettes()}
    hashes = {effect.slug: effect.hash for effect in await client.get_effects()}
    for slug, effect in FakeDevice().effects.items():
        schema = await client.get_effect_schema(slug)
        assert schema.types == {
            key: param["x-lumicore"]["type"] for key, param in effect.params.items()
        }
        assert schema.hash == hashes[slug]


async def test_same_fields(board: Board) -> None:
    """The real device has all fields of the fake one, with the same types."""
    async with FakeDevice() as fake:
        own = Board(board.session, fake.host, fake.port)
        for path in ("/info", "/config", "/state", "/segments", "/relays", "/effects", "/palettes"):
            missing = _missing(await own.get(path), await board.get(path), path)
            assert not missing
        await own.client.set_segment(0, effect="solid")
        await board.client.set_segment(0, effect="solid", transition_ms=0)
        assert not _missing(await own.get("/segments/0"), await board.get("/segments/0"), "")
        schema = _missing(await own.get("/effects/solid"), await board.get("/effects/solid"), "")
        assert not schema


def _missing(fake: Any, real: Any, where: str) -> list[str]:
    """What the fake has and the real one has not. Lists are compared by their first entry."""
    if isinstance(fake, dict) and isinstance(real, dict):
        return [
            text
            for key, value in fake.items()
            for text in (
                _missing(value, real[key], f"{where}.{key}") if key in real else [f"{where}.{key}"]
            )
        ]
    if isinstance(fake, list) and isinstance(real, list):
        return _missing(fake[0], real[0], f"{where}[0]") if fake and real else []
    # A number without decimals is an int. Null: none now, such as an error.
    kinds = [float if type(value) is int else type(value) for value in (fake, real)]
    if fake is None or real is None or kinds[0] is kinds[1]:
        return []
    return [f"{where} is {type(real)}"]


def test_missing() -> None:
    """A whole number is a number, and a bool is none."""
    assert not _missing({"fps": 59.99982}, {"fps": 60}, "")
    assert not _missing({"fps": 60}, {"fps": 59.99982, "more": 1}, "")
    assert _missing({"fps": 59.99982}, {"fps": True}, "") == [".fps is <class 'bool'>"]
    assert _missing({"fps": 59.99982}, {}, "") == [".fps"]


async def test_changes(board: Board) -> None:
    """Power, brightness, effects and colours."""
    client = board.client
    assert await client.set_state(on=False, transition_ms=0) == State(
        on=False, brightness=BRIGHTNESS
    )
    assert (await client.set_state(on=True)).on
    assert (await client.get_state()).on

    solid = await client.set_segment(
        0,
        on=True,
        brightness=200,
        effect="solid",
        params={"color": "#FF8000", "taper": 10},
        transition_ms=0,
    )
    assert (solid.on, solid.brightness, solid.effect) == (True, 200, "solid")
    assert solid.params == {"color": "#ff8000", "taper": 10, "ends": "both"}
    # Selecting the current effect only applies the values.
    again = await client.set_segment(0, effect="solid", params={"color": "#0000ff"})
    assert again.params == {**solid.params, "color": "#0000ff"}
    off = await client.set_segment(0, on=False)
    assert (off.on, off.brightness) == (False, 200)
    assert (await client.get_segments())[0] == off
    # Another one starts with its defaults.
    flow = await client.set_segment(0, on=True, effect="flow")
    assert flow.params == FakeDevice().effects["flow"].defaults
    with pytest.raises(ApiError):
        await client.set_segment(0, on=False, params={"speed": -1})
    assert (await client.get_segments())[0] == flow


async def test_layout_and_presets(board: Board) -> None:
    """A preset changes the layout, and keeps names."""
    client = board.client
    leds = (await board.get("/segments"))["leds"]
    half = leds // 2
    status, layout = await board.send(
        "PUT",
        "/segments",
        {
            "segments": [
                {"start": 0, "length": half, "name": "Left", "effect": "solid"},
                {"start": half, "length": leds - half, "name": "Right", "effect": "flow"},
            ],
            "transition_ms": 0,
        },
    )
    assert status == 200, layout
    await client.set_segment(1, on=False, brightness=100)
    both = await client.get_segments()
    assert [(s.name, s.effect, s.on) for s in both][1] == ("Right", "flow", False)

    status, answer = await board.send("PUT", board.preset_path)
    assert (status, answer["name"], len(answer["segments"])) == (201, board.preset, 2)
    assert Preset(name=board.preset) in await client.get_presets()

    one = {"start": 0, "length": leds, "effect": "solid"}
    status, layout = await board.send("PUT", "/segments", {"segments": [one], "transition_ms": 0})
    assert (status, len(layout["segments"])) == (200, 1)
    with pytest.raises(ApiError):
        await client.set_segment(1, on=True)

    after = await client.apply_preset(board.preset, transition_ms=0)
    # A segment that a preset adds has no name, and this one lost its name with the new layout.
    assert [s.name for s in after] == ["", ""]
    assert [(s.on, s.brightness, s.effect, s.params) for s in after] == [
        (s.on, s.brightness, s.effect, s.params) for s in both
    ]
    assert await client.get_segments() == after

    status, _ = await board.send("DELETE", board.preset_path)
    assert status == 204
    with pytest.raises(ApiError) as caught:
        await client.apply_preset(board.preset)
    assert caught.value.code == "not_found"


async def _until(messages: AsyncGenerator[LiveMessage], expected: LiveMessage) -> None:
    """Read until this comes. Others can come before, if somebody else changes something."""
    async with asyncio.timeout(10):
        while await anext(messages) != expected:
            pass


async def test_live(board: Board) -> None:
    """The first messages are what `GET` answers, and changes follow."""
    client = board.client
    await client.set_segment(0, effect="solid", transition_ms=0)
    segments = await client.get_segments()
    async with aclosing(client.listen()) as messages:
        async with asyncio.timeout(10):
            first = [await anext(messages) for _ in range(4 + len(segments))]
        assert isinstance(first.pop(), Telemetry)
        assert first == [
            await client.get_state(),
            SegmentCount(len(segments)),
            *segments,
            await client.get_relays(),
        ]
        state = await client.set_state(brightness=BRIGHTNESS - 1)
        await _until(messages, state)
        segment = await client.set_segment(0, params={"color": "#00ff00"})
        await _until(messages, segment)
        await board.send("PUT", board.preset_path)
        await _until(messages, Changed("/presets"))


async def test_live_places(board: Board) -> None:
    """There are 4, and somebody else may have some."""
    places = [board.client.listen() for _ in range(5)]
    try:
        with pytest.raises(LiveFull):  # noqa: PT012
            for place in places:
                await anext(place)
    finally:
        for place in places:
            await place.aclose()
