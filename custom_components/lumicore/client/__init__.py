"""A client for Lumicore devices. It knows nothing about Home Assistant."""

from .client import DEFAULT_PORT, LumicoreClient
from .errors import (
    ApiError,
    BadAnswer,
    CannotConnect,
    InvalidValue,
    LiveFull,
    LumicoreError,
    UnsupportedFirmware,
)
from .models import (
    Changed,
    DeviceInfo,
    Effect,
    EffectSchema,
    LiveMessage,
    Palette,
    Preset,
    Relay,
    Segment,
    SegmentCount,
    State,
    Telemetry,
)

__all__ = [
    "DEFAULT_PORT",
    "ApiError",
    "BadAnswer",
    "CannotConnect",
    "Changed",
    "DeviceInfo",
    "Effect",
    "EffectSchema",
    "InvalidValue",
    "LiveFull",
    "LiveMessage",
    "LumicoreClient",
    "LumicoreError",
    "Palette",
    "Preset",
    "Relay",
    "Segment",
    "SegmentCount",
    "State",
    "Telemetry",
    "UnsupportedFirmware",
]
