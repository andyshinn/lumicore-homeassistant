"""What the fake device does by itself. `test_contract.py` compares it with a real one."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncGenerator

import pytest
from aiohttp import ClientSession, WSMsgType

from custom_components.lumicore.client import ApiError, LumicoreClient

from . import fake_device as fake
from .fake_device import FakeDevice


@pytest.fixture
async def device(socket_enabled: None) -> AsyncGenerator[FakeDevice]:
    """A device with one segment."""
    async with FakeDevice(interval=0.01, telemetry_interval=0.02) as device:
        yield device


@pytest.fixture
async def client(device: FakeDevice) -> AsyncGenerator[LumicoreClient]:
    """A client of the device."""
    async with ClientSession() as session:
        yield LumicoreClient(session, device.host, device.port)


async def test_relays(device: FakeDevice, client: LumicoreClient) -> None:
    """One follows the light, and is off with the last segment. The other can have a delay."""
    assert (await client.get_relays())[0].on
    await client.set_segment(0, on=False)
    assert not (await client.get_relays())[0].on
    device.relays_wait = True
    relay = await client.set_relay(1, True)
    assert (relay.on, relay.target) == (False, True)


async def test_live_script(device: FakeDevice, client: LumicoreClient) -> None:
    """It has no slug, and choosing an effect ends it."""
    device.segments[0] |= {"effect": None, "params": {"a": 1}, "live": True, "hash": "x"}
    assert (await client.get_segments())[0].effect is None
    assert (await client.set_segment(0, brightness=9)).effect is None
    assert (await client.set_segment(0, effect="fire")).params["cooling"] == 55
    assert "live" not in device.segments[0]


async def test_presets(device: FakeDevice, client: LumicoreClient) -> None:
    """Presets that cannot be applied, and those that do not fit."""
    device.presets["Broken"] = {"transition_ms": None, "segments": None}
    solid = {"effect": "solid", "params": {"color": 1, "taper": 7}}
    device.save_preset("Gone", [{"effect": "gone", "params": {}}])
    gone = {"effect": "gone", "params": {}}
    device.save_preset("Old", [solid, gone])
    beyond = {**gone, "start": 100, "length": 9}
    device.save_preset("Long", [{**solid, "start": 50, "length": 50}, beyond])
    device.save_preset("Far", [{**solid, "start": 90, "length": 50}])

    for name, code in (("Broken", "preset_damaged"), ("Gone", "unknown_effect")):
        with pytest.raises(ApiError) as caught:
            await client.apply_preset(name)
        assert caught.value.code == code
    await client.set_segment(0, on=False)
    # Without a layout, on or brightness these stay as they are. A bad value is the default, and an
    # entry without a segment does not count, whatever its effect is.
    (segment,) = await client.apply_preset("Old")
    assert (segment.on, segment.effect) == (False, "solid")
    assert segment.params == {"color": "#ffa757", "taper": 7, "ends": "both"}
    for name, place in (("Long", (50, 10)), ("Far", (0, 60))):
        await client.apply_preset(name)
        assert (device.segments[0]["start"], device.segments[0]["length"]) == place


async def test_live_rules(device: FakeDevice) -> None:
    """Clients only listen, and must answer pings."""
    url = f"ws://{device.host}:{device.port}/api/v1/ws"
    async with ClientSession() as session:
        async with session.ws_connect(url) as socket:
            await socket.send_str("{}")
            async for message in socket:
                assert message.type is WSMsgType.TEXT
            assert socket.close_code == 1003
        device.pong_timeout = 0.05
        async with session.ws_connect(url, autoping=False) as socket, asyncio.timeout(2):
            async for _ in socket:
                pass
            assert socket.close_code == 1006


async def test_faults_take_turns(device: FakeDevice, client: LumicoreClient) -> None:
    """Each request gets the next one."""
    device.next(fake.obey, fake.refuse(500, "save_failed"))
    await client.get_state()
    with pytest.raises(ApiError):
        await client.get_state()
    await client.get_state()


async def test_by_itself(socket_enabled: None) -> None:
    """As a program, for a real Home Assistant."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-m",
        "tests.fake_device",
        *("--port", "0", "--segments", "2", "--name", "Desk"),
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(20):
            line = (await process.stdout.readline()).decode()
        host, _, port = line.split()[-1].partition(":")
        async with ClientSession() as session:
            client = LumicoreClient(session, host, int(port))
            assert await client.get_name() == "Desk"
            assert len(await client.get_segments()) == 2
            names = [preset.name for preset in await client.get_presets()]
            assert names == ["Evening", "Movie night / ä"]
            assert [s.effect for s in await client.apply_preset(names[1])] == ["flow", "solid"]
            assert len(await client.apply_preset(names[0])) == 1
    finally:
        process.terminate()
        await process.wait()


def test_effect_hash() -> None:
    """It tells of each change, or a client would keep an old schema."""
    effect = FakeDevice().effects["fire"]
    before = effect.hash
    del effect.params["reverse"]
    assert effect.hash != before
    assert json.dumps(effect.defaults)
