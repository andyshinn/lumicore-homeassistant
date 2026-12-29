"""What can go wrong when talking to a device."""


class LumicoreError(Exception):
    """Base class of all errors of the client."""


class CannotConnect(LumicoreError):
    """There was no complete answer. A change may have been made or not."""


class LiveFull(CannotConnect):
    """All places for live connections are taken (close code 1013)."""


class BadAnswer(LumicoreError):
    """The answer is not what the firmware's API promises."""


class UnsupportedFirmware(BadAnswer):
    """The firmware lacks something that the integration needs (DESIGN.md §8)."""


class InvalidValue(LumicoreError):
    """A value cannot be sent, because JSON has nothing like it. Nothing was sent."""


class ApiError(LumicoreError):
    """The device refused a request."""

    def __init__(self, status: int, code: str, message: str, key: str | None = None) -> None:
        """Keep what the device said."""
        super().__init__(f"{key}: {message}" if key else message)
        self.status = status
        self.code = code
        self.message = message
        self.key = key
