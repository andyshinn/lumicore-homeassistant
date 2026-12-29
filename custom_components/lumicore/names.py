"""Names to show: of segments, and of effects and palettes as options."""

from collections import Counter
from collections.abc import Iterable

from .client import Effect, Palette, Segment


def options(items: Iterable[Effect | Palette], reserved: Iterable[str] = ()) -> dict[str, str]:
    """The slug of each item by the name to show, in the same order.

    A name that exists twice or is reserved gets its slug: "Fire (my-fire)".
    """
    items = tuple(items)
    names = Counter(item.name for item in items)
    names.update(reserved)
    # A name such as "Fire (my-fire)" can also be the name of another item.
    taken = {name for name, count in names.items() if count == 1} | set(reserved)
    result: dict[str, str] = {}
    for item in items:
        name = item.name
        if names[name] > 1 or name in reserved:
            name = f"{name} ({item.slug})"
            while name in taken:
                name += f" ({item.slug})"
        result[name] = item.slug
    return result


def segment_name(segment: Segment) -> str:
    """The name of a segment inside of other texts."""
    return segment.name or f"Segment {segment.index + 1}"
