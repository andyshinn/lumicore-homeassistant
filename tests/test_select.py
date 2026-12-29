"""The palettes of segments."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.select import SERVICE_SELECT_OPTION
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lumicore.client import ApiError, CannotConnect, Palette

from .conftest import DEVICE_ID, FakeState, segment, setup

ENTITY = "select.shelf_palette"


async def choose(hass: HomeAssistant, entity_id: str, option: str) -> None:
    """Choose a palette."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {"entity_id": entity_id, "option": option},
        blocking=True,
    )


def state(hass: HomeAssistant, entity_id: str = ENTITY) -> str:
    """The state, which must exist."""
    found = hass.states.get(entity_id)
    assert found is not None
    return found.state


def name(hass: HomeAssistant, entity_id: str) -> str | None:
    """The name that the user sees."""
    found = hass.states.get(entity_id)
    assert found is not None
    return found.name


async def test_choose(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Only the palette is sent, so the other parameters stay."""
    await setup(hass, entry)
    found = hass.states.get(ENTITY)
    assert found is not None
    assert found.state == "Heat"
    assert found.attributes["options"] == ["Heat", "Aurora", "Ocean"]
    registered = entity_registry.async_get(ENTITY)
    assert registered is not None
    assert registered.unique_id == f"{DEVICE_ID}_segment_0_palette"

    await choose(hass, ENTITY, "Ocean")
    assert client.set_segment.await_args.args == (0,)
    sent = client.set_segment.await_args.kwargs
    assert {key: value for key, value in sent.items() if value is not None} == {
        "params": {"palette": "ocean"}
    }
    client.set_state.assert_not_awaited()
    assert state(hass) == "Ocean"


async def test_same_name(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """Two palettes with one name can both be chosen."""
    device.palettes = (*device.palettes, Palette(slug="mine", name="Heat"))
    await setup(hass, entry)
    assert state(hass) == "Heat (heat)"
    await choose(hass, ENTITY, "Heat (mine)")
    assert client.set_segment.await_args.kwargs["params"] == {"palette": "mine"}


@pytest.mark.parametrize("word", [STATE_UNKNOWN, STATE_UNAVAILABLE])
async def test_name_with_a_meaning(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    word: str,
) -> None:
    """A palette with a word of Home Assistant as its name does not look like a problem."""
    device.palettes = (*device.palettes, Palette(slug="mine", name=word))
    await setup(hass, entry)
    await choose(hass, ENTITY, f"{word} (mine)")
    assert client.set_segment.await_args.kwargs["params"] == {"palette": "mine"}
    assert state(hass) == f"{word} (mine)"


@pytest.mark.parametrize("palette", ["deleted", None, ["heat"]])
async def test_palette_that_is_not_listed(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    palette: object,
) -> None:
    """It is unknown, and another one can be chosen."""
    device.segments = (segment(0, params={"palette": palette}),)
    await setup(hass, entry)
    assert state(hass) == STATE_UNKNOWN
    await choose(hass, ENTITY, "Heat")
    assert state(hass) == "Heat"


async def test_effect_without_palette(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, device: FakeState
) -> None:
    """The select follows the effect that runs, and a live script has no known parameters."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    for effect, expected in (("solid", STATE_UNAVAILABLE), ("flow", "Aurora")):
        async with coordinator.lock:
            await coordinator.async_set_segment(0, effect=effect)
        assert state(hass) == expected

    device.segments = (replace(device.segments[0], effect=None),)
    await coordinator.async_refresh()
    assert state(hass) == STATE_UNAVAILABLE


async def test_parameters_that_cannot_be_read(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """Without the schema nobody knows which parameter is the palette."""
    client.get_effect_schema.side_effect = CannotConnect("no answer")
    await setup(hass, entry)
    assert state(hass) == STATE_UNAVAILABLE


async def test_effect_changes_while_waiting(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """A palette is never sent to an effect that has none."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    async with coordinator.lock:
        choosing = asyncio.create_task(choose(hass, ENTITY, "Ocean"))
        await asyncio.sleep(0)
        await coordinator.async_set_segment(0, effect="solid")
    with pytest.raises(HomeAssistantError) as caught:
        await choosing
    assert caught.value.translation_key == "no_palette"
    assert client.set_segment.await_count == 1


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (ApiError(503, "busy", "try again"), "refused"),
        (CannotConnect("no answer"), "cannot_connect"),
    ],
)
async def test_errors(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, error: Exception, key: str
) -> None:
    """The user sees an error, and the old palette."""
    await setup(hass, entry)
    client.set_segment.side_effect = error
    with pytest.raises(HomeAssistantError) as caught:
        await choose(hass, ENTITY, "Ocean")
    assert caught.value.translation_key == key
    assert state(hass) == "Heat"


async def test_segments_come_and_go(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: AsyncMock,
    device: FakeState,
    entity_registry: er.EntityRegistry,
) -> None:
    """New ones appear without a reload, and those that are gone wait for their return."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    assert name(hass, ENTITY) == "Shelf Palette"

    device.segments = (segment(0, name="Left"), segment(1, "flow"))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    second = "select.shelf_segment_2_palette"
    assert name(hass, ENTITY) == "Shelf Left palette"
    assert name(hass, second) == "Shelf Segment 2 palette"
    assert state(hass, second) == "Aurora"

    device.segments = (segment(0, name="Left"),)
    await coordinator.async_refresh()
    assert name(hass, ENTITY) == "Shelf Palette"
    assert state(hass, second) == STATE_UNAVAILABLE
    assert entity_registry.async_get(second) is not None

    device.segments = (segment(0), segment(1, name="Right"))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, second) == "Heat"
    assert name(hass, second) == "Shelf Right palette"
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2


async def test_device_is_gone(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    """A device that does not answer has no palette."""
    await setup(hass, entry)
    client.get_info.side_effect = CannotConnect("no answer")
    await entry.runtime_data.async_refresh()
    assert state(hass) == STATE_UNAVAILABLE
