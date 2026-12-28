"""What every power meter kind has in common."""
from __future__ import annotations

from typing import NamedTuple


class Reading(NamedTuple):
    watts: float
    kwh: float | None  # the meter's own energy counter; None when it has none or no field is chosen


class MeterError(Exception):
    """The meter gave no usable reading. The text is for the user. `refused` is True when it did not accept the login."""

    def __init__(self, message: str, refused: bool = False):
        super().__init__(message)
        self.refused = refused


class Meter:
    """Base class. A subclass sets `type` and `label`, and implements `read`."""

    type = ''
    label = ''
    default_path = ''  # added to an address without a path
    defaults: dict = {}  # values that the Settings form fills in when the user picks this kind

    def __init__(self, config: dict):
        self.config = config

    def read(self) -> Reading:
        """Ask the meter once. Raises MeterError."""
        raise NotImplementedError
