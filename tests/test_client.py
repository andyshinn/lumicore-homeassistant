"""The client against the fake device, also when the device refuses or does not answer."""

from __future__ import annotations

import ast
import asyncio
import json
import socket
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import aclosing
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, TCPConnector, web
from aiohttp.abc import AbstractResolver, ResolveResult

from custom_components.lumicore.client import (
    ApiError,
    BadAnswer,
    CannotConnect,
    Changed,
    InvalidValue,
    LiveFull,
    LiveMessage,
    LumicoreClient,
    LumicoreError,
    Preset,
    Relay,
    SegmentCount,
    State,
    Telemetry,
    UnsupportedFirmware,
)
from custom_components.lumicore.client import client as module

from . import fake_device as fake
from .fake_device import FakeDevice


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait as long as for a real device."""
    monkeypatch.setattr(module, "_PAUSES", (0.0, 0.01, 0.02))
    monkeypatch.setattr(module, "_TIMEOUT", 0.3)
    monkeypatch.setattr(module, "_CONNECT_TIMEOUT", 0.3)
    monkeypatch.setattr(module, "_SILENCE", 0.3)
    monkeypatch.setattr(module, "_CLOSE_TIMEOUT", 0.1)


@pytest.fixture
async def device(socket_enabled: None) -> AsyncGenerator[FakeDevice]:
    """A device with one segment."""
    async with FakeDevice(interval=0.01, telemetry_interval=0.05) as device:
        yield device


@pytest.fixture
async def session() -> AsyncGenerator[ClientSession]:
    """The session that Home Assistant shares."""
    async with ClientSession() as session:
        yield session


@pytest.fixture
def client(device: FakeDevice, session: ClientSession) -> LumicoreClient:
    """A client of the device."""
    return LumicoreClient(session, device.host, device.port)


def two_segments(device: FakeDevice) -> None:
    """Give the device a second segment."""
    first = device.segments[0]
    device.segments = [{**first, "length": 40}, {**first, "start": 40, "length": 20}]


# Requests


async def test_reads(device: FakeDevice, client: LumicoreClient) -> None:
    """Everything that the integration reads."""
    two_segments(device)
    device.segments[1] |= {"name": "Right", "on": False, "error": "fire:3: no"}
    device.effects["fire"].damaged = True
    device.save_preset("Evening")
    device.presets["Broken"] = {"transition_ms": None, "segments": None}

    info = await client.get_info()
    assert (info.id, info.version, info.chip) == (device.id, "0.1.0", "esp32")
    assert await client.get_telemetry() == Telemetry(
        free_heap=97608, uptime_s=4323, fps=59.99982, estimated_ma=169, limited=False
    )
    assert await client.get_name() == "Shelf"
    assert await client.get_state() == State(on=True, brightness=40)
    segments = await client.get_segments()
    assert [(s.index, s.name, s.on, s.effect, s.error) for s in segments] == [
        (0, "", True, "fire", None),
        (1, "Right", False, "fire", "fire:3: no"),
    ]
    assert segments[0].params["cooling"] == 55
    assert await client.get_relays() == (
        Relay(index=0, name="Strip power", manual=False, on=True, target=True),
        Relay(index=1, name="Fan", manual=True, on=False, target=False),
    )
    assert [(e.slug, e.name, e.hash is None) for e in await client.get_effects()] == [
        ("solid", "Solid", False),
        ("fire", "fire", True),
        ("flow", "Flow", False),
    ]
    schema = await client.get_effect_schema("flow")
    assert schema.palette_key == "palette"
    assert schema.hash == device.effects["flow"].hash
    assert [p.slug for p in await client.get_palettes()] == ["heat", "sunset", "ocean", "aurora"]
    assert await client.get_presets() == (
        Preset(name="Evening"),
        Preset(name="Broken", damaged=True),
    )


async def test_empty_lists(device: FakeDevice, client: LumicoreClient) -> None:
    """A device can have no relays and no presets."""
    device.relays = []
    assert await client.get_relays() == ()
    assert await client.get_presets() == ()


async def test_changes(device: FakeDevice, client: LumicoreClient) -> None:
    """A change answers with the new state, and sends only what is not None."""
    device.save_preset("Evening")
    two_segments(device)

    assert await client.set_state(brightness=20) == State(on=True, brightness=20)
    assert await client.set_state(on=False, transition_ms=0) == State(on=False, brightness=20)
    segment = await client.set_segment(
        1, on=False, brightness=0, effect="solid", params={"color": "#FF0000"}, transition_ms=500
    )
    assert (segment.index, segment.on, segment.brightness) == (1, False, 0)
    assert segment.params == {"color": "#ff0000", "taper": 0, "ends": "both"}
    assert (await client.set_segment(1, params={"taper": 5})).params["color"] == "#ff0000"
    relay = await client.set_relay(1, True)
    assert relay.on
    assert relay.index == 1
    assert len(await client.apply_preset("Evening")) == 1
    await client.apply_preset("Evening", transition_ms=3000)

    assert [(r.method, r.path, r.json) for r in device.requests] == [
        ("PATCH", "/state", {"brightness": 20}),
        ("PATCH", "/state", {"on": False, "transition_ms": 0}),
        (
            "PATCH",
            "/segments/1",
            {
                "on": False,
                "brightness": 0,
                "effect": "solid",
                "params": {"color": "#FF0000"},
                "transition_ms": 500,
            },
        ),
        ("PATCH", "/segments/1", {"params": {"taper": 5}}),
        ("PATCH", "/relays/1", {"on": True}),
        ("POST", "/presets/Evening/apply", {}),
        ("POST", "/presets/Evening/apply", {"transition_ms": 3000}),
    ]


@pytest.mark.parametrize(
    ("name", "encoded"),
    [
        ("Movie night", "Movie%20night"),
        ("a/b", "a%2Fb"),
        ("50% + ä?#", "50%25%20%2B%20%C3%A4%3F%23"),
        ("..", ".."),
        ("%2F", "%252F"),
        ("🎄", "%F0%9F%8E%84"),
        ("(it's~!*)", "(it's~!*)"),
    ],
)
async def test_preset_names(
    device: FakeDevice, client: LumicoreClient, name: str, encoded: str
) -> None:
    """Names go through a URL and come out the same."""
    device.save_preset(name)
    await client.apply_preset(name)
    assert device.requests[0].path == f"/presets/{encoded}/apply"


async def test_one_at_a_time(device: FakeDevice, client: LumicoreClient) -> None:
    """The device is small. The connection stays the same, too."""

    async def slowly(request: web.BaseRequest) -> None:
        await asyncio.sleep(0.01)

    device.next(*[slowly] * 6)
    await asyncio.gather(*[client.get_state() for _ in range(3)], *[client.get_info()] * 1)
    await asyncio.gather(client.set_state(on=True), client.get_relays())
    assert len(device.requests) == 6
    assert device.most_at_once == 1


# When something goes wrong


@pytest.mark.parametrize("fault", [fake.busy, fake.out_of_memory])
async def test_busy(device: FakeDevice, client: LumicoreClient, fault: fake.Fault) -> None:
    """Nothing has changed then, so it is tried again, up to 3 times."""
    device.next(fault, fault, fault)
    assert not (await client.set_state(on=False)).on
    assert len(device.requests) == 4

    device.next(*[fault] * 4)
    with pytest.raises(ApiError) as caught:
        await client.get_state()
    assert caught.value.status == 503
    assert len(device.requests) == 8


async def test_change_that_is_not_wanted_any_more(
    device: FakeDevice, client: LumicoreClient
) -> None:
    """The connection can be lost between two tries. Reading goes on."""
    wanted = iter([True, False])
    client.may_change = lambda: next(wanted)
    device.next(fake.busy)
    with pytest.raises(CannotConnect):
        await client.set_state(on=False)
    assert [request.method for request in device.requests] == ["PATCH"]
    assert (await client.get_state()).on


async def test_firmware_without_segments(device: FakeDevice, client: LumicoreClient) -> None:
    """Early builds do not know `/segments`."""
    device.next(fake.refuse(404, "not_found"))
    with pytest.raises(UnsupportedFirmware):
        await client.get_segments()
    device.next(fake.refuse(500, "internal"))
    with pytest.raises(ApiError):
        await client.get_segments()


async def test_pauses_grow(
    device: FakeDevice, client: LumicoreClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device gets more time with each try."""
    monkeypatch.undo()
    assert list(module._PAUSES) == sorted(set(module._PAUSES))
    assert len(module._PAUSES) == 3


@pytest.mark.parametrize(
    "fault",
    [
        fake.refuse(503, "storage_unavailable"),
        fake.refuse(500, "busy"),
        fake.answer(503, "<html>"),
        fake.answer(500, '{"error":"no"}'),
    ],
)
async def test_other_errors(device: FakeDevice, client: LumicoreClient, fault: fake.Fault) -> None:
    """These are not tried again, and always are an `ApiError`."""
    device.next(fault)
    with pytest.raises(ApiError):
        await client.set_state(on=False)
    assert len(device.requests) == 1


async def test_refused(device: FakeDevice, client: LumicoreClient) -> None:
    """The message of the device is kept, with its key."""
    with pytest.raises(ApiError) as caught:
        await client.set_segment(0, on=False, params={"cooling": 256})
    assert (caught.value.status, caught.value.code) == (400, "out_of_range")
    assert caught.value.key == "params.cooling"
    assert str(caught.value) == "params.cooling: must be from 0 to 255"
    assert (await client.get_segments())[0].on

    with pytest.raises(ApiError) as caught:
        await client.set_relay(0, False)
    assert caught.value.code == "follows_light"
    with pytest.raises(ApiError) as caught:
        await client.apply_preset("nope")
    assert caught.value.code == "not_found"
    assert caught.value.key is None


@pytest.mark.parametrize("fault", [fake.drop, fake.obey_and_drop, fake.break_off('{"on":')])
async def test_change_is_not_repeated(
    device: FakeDevice, client: LumicoreClient, fault: fake.Fault
) -> None:
    """If the connection breaks the change may have been made. Also on a connection in use."""
    await client.get_state()
    device.next(fault)
    with pytest.raises(CannotConnect):
        await client.set_state(on=False)
    device.next(fault)
    with pytest.raises(CannotConnect):
        await client.apply_preset("Evening")
    assert [r.method for r in device.requests] == ["GET", "PATCH", "POST"]
    await client.get_state()


async def test_no_answer(device: FakeDevice, client: LumicoreClient) -> None:
    """An updating device is silent. Later the client works again."""
    device.silent = True
    with pytest.raises(CannotConnect):
        await client.set_state(on=False)
    device.silent = False
    assert (await client.get_state()).brightness == 40
    assert [r.method for r in device.requests] == ["PATCH", "GET"]


async def test_endless_answer(device: FakeDevice, client: LumicoreClient) -> None:
    """The time counts until the end of the answer, not from one part to the next."""

    async def endless(request: web.BaseRequest) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        while True:
            await response.write(b" ")
            await asyncio.sleep(0.05)

    device.next(endless)
    async with asyncio.timeout(2):
        with pytest.raises(CannotConnect):
            await client.get_effects()


async def test_away(device: FakeDevice, client: LumicoreClient) -> None:
    """No device at the address, and then there is one again."""
    await client.get_state()
    await device.stop()
    with pytest.raises(CannotConnect):
        await client.get_state()
    await device.start()
    await client.get_state()


async def test_slow_name(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> None:
    """Finding the address counts as connecting, and has less time than the answer."""
    monkeypatch.setattr(module, "_CONNECT_TIMEOUT", 0.05)
    monkeypatch.setattr(module, "_TIMEOUT", 5)

    class SlowResolver(AbstractResolver):
        async def resolve(
            self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
        ) -> list[ResolveResult]:
            await asyncio.sleep(10)
            return []

        async def close(self) -> None:
            pass

    async with ClientSession(connector=TCPConnector(resolver=SlowResolver())) as session:
        client = LumicoreClient(session, "shelf.local", device.port)
        async with asyncio.timeout(1):
            with pytest.raises(CannotConnect):
                await client.get_state()


@pytest.mark.parametrize("host", ["", "a b", "http://192.0.2.1", "192.0.2.1/x", "user@host"])
async def test_no_address(session: ClientSession, host: str) -> None:
    """What a user can type is not always an address."""
    client = LumicoreClient(session, host)
    with pytest.raises(CannotConnect):
        await client.get_info()
    with pytest.raises(CannotConnect):
        await anext(client.listen())


async def test_closed_session(device: FakeDevice) -> None:
    """Home Assistant stops."""
    async with ClientSession() as session:
        client = LumicoreClient(session, device.host, device.port)
    with pytest.raises(CannotConnect):
        await client.get_info()
    with pytest.raises(CannotConnect):
        await anext(client.listen())


@pytest.mark.parametrize("body", ['{"effects":[{"slug":"fire"', '{"effects":[]}'])
async def test_broken_list(device: FakeDevice, client: LumicoreClient, body: str) -> None:
    """A list that breaks off is an error and never a shorter list, even if it looks complete."""
    device.next(fake.break_off(body))
    with pytest.raises(CannotConnect):
        await client.get_effects()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirect(device: FakeDevice, client: LumicoreClient, status: int) -> None:
    """The device never sends one, so nothing follows it."""
    redirect = fake.answer(status, "", {"Location": "/api/v1/state"})
    device.next(redirect, redirect, redirect)
    with pytest.raises(BadAnswer):
        await client.get_state()
    with pytest.raises(BadAnswer):
        await client.set_state(on=False)
    with pytest.raises(BadAnswer):
        await anext(client.listen())
    assert [r.path for r in device.requests] == ["/state", "/state", "/ws"]


@pytest.mark.parametrize("body", ["", "<html>", "[]", "null", "{}", "[" * 100000, '{"on":1}'])
async def test_bad_answer(device: FakeDevice, client: LumicoreClient, body: str) -> None:
    """Something else than a Lumicore device can be at the address."""
    device.next(*[fake.answer(200, body)] * 3)
    for call in (client.get_state, client.get_segments, client.get_info):
        with pytest.raises(BadAnswer):
            await call()


async def test_long_answer(device: FakeDevice, client: LumicoreClient) -> None:
    """Nothing can fill the memory of Home Assistant."""
    device.next(fake.answer(200, '{"on":true,"brightness":1}' + " " * (1 << 20)))
    with pytest.raises(BadAnswer, match="too long"):
        await client.get_state()
    await client.get_state()


@pytest.mark.parametrize("value", [object(), float("nan"), {1, 2}])
async def test_values_without_json(device: FakeDevice, client: LumicoreClient, value: Any) -> None:
    """Values from an automation can be anything."""
    with pytest.raises(InvalidValue):
        await client.set_segment(0, params={"cooling": value})
    assert device.requests == []


async def test_old_firmware(device: FakeDevice, client: LumicoreClient) -> None:
    """Segments without power are from firmware that is too old."""
    del device.segments[0]["on"]
    with pytest.raises(UnsupportedFirmware):
        await client.get_segments()
    async with aclosing(client.listen()) as messages:
        with pytest.raises(UnsupportedFirmware):
            await take(messages, 3)


# Live


async def take(messages: AsyncGenerator[LiveMessage], count: int) -> list[LiveMessage]:
    """The next messages, without telemetry."""
    found: list[LiveMessage] = []
    async with asyncio.timeout(2):
        while len(found) < count:
            message = await anext(messages)
            if not isinstance(message, Telemetry):
                found.append(message)
    return found


async def until(condition: Callable[[], object]) -> None:
    """Wait for something that happens in the device."""
    async with asyncio.timeout(2):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def fails(messages: AsyncGenerator[LiveMessage]) -> LumicoreError:
    """Read until the error. It never just stops."""
    try:
        async with asyncio.timeout(2):
            async for _ in messages:
                pass
    except LumicoreError as err:
        return err
    raise AssertionError("it just stopped")


async def test_first_messages(device: FakeDevice, client: LumicoreClient) -> None:
    """Everything that a client needs comes by itself, and is what `GET` answers."""
    two_segments(device)
    async with aclosing(client.listen()) as messages:
        assert await take(messages, 5) == [
            await client.get_state(),
            SegmentCount(2),
            *await client.get_segments(),
            await client.get_relays(),
        ]
        assert await anext(messages) == await client.get_telemetry()


async def test_live_changes(device: FakeDevice, client: LumicoreClient) -> None:
    """Changes come whoever makes them."""
    device.save_preset("Evening")
    two_segments(device)
    async with aclosing(client.listen()) as messages:
        await take(messages, 5)
        state = await client.set_state(brightness=10)
        assert await take(messages, 1) == [state]
        segment = await client.set_segment(1, effect="flow")
        assert await take(messages, 1) == [segment]
        await client.apply_preset("Evening")
        assert await take(messages, 2) == [SegmentCount(1), (await client.get_segments())[0]]
        device.relays[1]["target"] = True
        assert await take(messages, 1) == [await client.get_relays()]
        device.name = "Desk"
        device.effects["fire"].name = "Flames"
        del device.palettes["ocean"]
        device.save_preset("New")
        assert await take(messages, 4) == [
            Changed("/config"),
            Changed("/effects"),
            Changed("/palettes"),
            Changed("/presets"),
        ]


async def test_unknown_messages(device: FakeDevice, client: LumicoreClient) -> None:
    """New types, fields and paths may be added."""
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        for text in (
            '{"type":"weather","data":1}',
            '{"kind":"state"}',
            '{"type":["state"]}',
            '{"type":"changed","path":"/scripts"}',
        ):
            await device.push(text)
        await device.clients[0].socket.send_bytes(b"\x00")
        await device.push('{"type":"state","data":{"on":true,"brightness":7,"mood":1},"more":1}')
        assert await take(messages, 1) == [State(on=True, brightness=7)]


@pytest.mark.parametrize(
    "text", ["", "no", "[]", '{"type":"state"}', '{"type":"segments","count":"1"}', '{"type":"st']
)
async def test_bad_message(device: FakeDevice, client: LumicoreClient, text: str) -> None:
    """A known message that is wrong is an error, because a state would be missing."""
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        await device.push(text)
        assert isinstance(await fails(messages), BadAnswer)
    await until(lambda: not device.clients)


async def test_long_message(device: FakeDevice, client: LumicoreClient) -> None:
    """The firmware cannot send as much as this."""
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        await device.push(json.dumps({"type": "state", "x": "x" * (1 << 16)}))
        assert isinstance(await fails(messages), CannotConnect)


async def test_live_full(device: FakeDevice, client: LumicoreClient) -> None:
    """There are 4 places. `aclose()` gives one back."""
    others = [client.listen() for _ in range(4)]
    for other in others:
        await anext(other)
    assert len(device.clients) == 4
    assert isinstance(await fails(client.listen()), LiveFull)
    await others[0].aclose()
    await until(lambda: len(device.clients) == 3)
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
    for other in others:
        await other.aclose()
    await until(lambda: not device.clients)
    await client.get_state()  # the shared session is still open


async def test_cancelled(device: FakeDevice, client: LumicoreClient) -> None:
    """Unloading the entry cancels a task that waits for the next message."""

    async def listen() -> None:
        async with aclosing(client.listen()) as messages:
            async for _ in messages:
                pass

    task = asyncio.create_task(listen())
    await until(lambda: device.clients)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: not device.clients)


async def test_silence(device: FakeDevice, client: LumicoreClient) -> None:
    """A device that updates says nothing. It does not answer the close either."""
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        device.silent = True
        error = await fails(messages)
        assert isinstance(error, CannotConnect)
        assert not isinstance(error, LiveFull)
        assert "silent" in str(error)
    device.silent = False
    await until(lambda: not device.clients)


async def test_ping_is_a_sign_of_life(
    device: FakeDevice, client: LumicoreClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device pings also when it has no memory for a message. It needs the answers."""
    device.pong_timeout = 0.2
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        with monkeypatch.context() as patch:
            patch.setattr(device.clients[0].socket, "send_str", _nothing)
            waiting = asyncio.create_task(take(messages, 1))
            await asyncio.sleep(0.6)
            assert not waiting.done()
        assert device.clients[0].pongs > 5
        device.state["brightness"] = 1
        assert await waiting == [State(on=True, brightness=1)]


async def _nothing(text: str) -> None:
    pass


@pytest.mark.parametrize("end", [FakeDevice.close_live, FakeDevice.stop])
async def test_live_ends(
    device: FakeDevice,
    client: LumicoreClient,
    end: Callable[[FakeDevice], Coroutine[Any, Any, None]],
) -> None:
    """A planned restart says goodbye, and a power cut does not."""
    async with aclosing(client.listen()) as messages:
        await take(messages, 4)
        ending = asyncio.create_task(end(device))
        error = await fails(messages)
        assert isinstance(error, CannotConnect)
        assert not isinstance(error, LiveFull)
        await ending


@pytest.mark.parametrize("fault", [fake.drop, fake.busy, fake.answer(200, "{}")])
async def test_no_live(device: FakeDevice, client: LumicoreClient, fault: fake.Fault) -> None:
    """The handshake fails. aiohttp repeats one that breaks off once, like each `GET`."""
    device.next(fault, fault)
    assert isinstance(await fails(client.listen()), CannotConnect)


async def test_live_without_answer(device: FakeDevice, client: LumicoreClient) -> None:
    """The handshake is never answered, and then nobody is there."""
    device.silent = True
    assert isinstance(await fails(client.listen()), CannotConnect)
    assert not device.clients
    await device.stop()
    assert isinstance(await fails(client.listen()), CannotConnect)


def test_no_home_assistant() -> None:
    """The client can become a package of its own."""
    assert module.__file__
    for file in Path(module.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import):
                assert not any(alias.name.startswith("homeassistant") for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                assert node.level <= 1
                assert not (node.module or "").startswith("homeassistant")
