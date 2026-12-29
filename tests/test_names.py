"""Names as options."""

from custom_components.lumicore.client import Effect
from custom_components.lumicore.names import options, segment_name

from .conftest import segment


def effect(slug: str, name: str) -> Effect:
    """An effect with these two."""
    return Effect(slug=slug, name=name, hash="")


def test_options() -> None:
    """Every slug has a name of its own."""
    effects = [
        effect("fire", "Fire"),
        effect("mine", "Fire"),
        effect("odd", "Fire (mine)"),
        effect("dark", "off"),
        effect("flow", "Flow"),
    ]
    assert options(effects, reserved=("off",)) == {
        "Fire (fire)": "fire",
        "Fire (mine) (mine)": "mine",
        "Fire (mine)": "odd",
        "off (dark)": "dark",
        "Flow": "flow",
    }


def test_segment_name() -> None:
    """A segment without a name has its number, counted from 1."""
    assert segment_name(segment(1)) == "Segment 2"
    assert segment_name(segment(1, name="Left")) == "Left"
