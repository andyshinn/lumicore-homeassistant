"""What is around the code: the README and the icon."""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.automation.config import async_validate_config_item
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.util.yaml import parse_yaml

from .conftest import SCHEMAS

ROOT = Path(__file__).parent.parent
EXAMPLES: list[dict[str, Any]] = [
    parse_yaml(block)  # type: ignore[misc]
    for block in re.findall(r"```yaml\n(.*?)```", (ROOT / "README.md").read_text(), re.DOTALL)
]
AUTOMATIONS = [example for example in EXAMPLES if "triggers" in example]
ACTIONS = [example for example in EXAMPLES if "triggers" not in example]


@pytest.mark.parametrize("example", AUTOMATIONS, ids=lambda example: example["alias"])
async def test_automations(hass: HomeAssistant, example: dict[str, Any]) -> None:
    """Home Assistant accepts the automations."""
    config = await async_validate_config_item(hass, "readme", example)
    assert config is not None
    assert config.validation_error is None


def test_actions() -> None:
    """The actions are valid, and their parameters are those of the effect."""
    actions = [*ACTIONS, *(action for item in AUTOMATIONS for action in item["actions"])]
    for action in actions:
        cv.SERVICE_SCHEMA(action)
    ours = [action for action in actions if action["action"] == "lumicore.set_effect"]
    assert len(ours) == 2
    for action in ours:
        assert action["data"]["params"].keys() <= SCHEMAS[action["data"]["effect"]].keys()


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_icon(name: str, size: int) -> None:
    """The icons have the sizes that Home Assistant asks for."""
    data = (ROOT / "custom_components/lumicore/brand" / name).read_bytes()
    assert data.startswith(b"\x89PNG")
    assert struct.unpack(">II", data[16:24]) == (size, size)
