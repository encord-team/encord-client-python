"""Errors specific to native workflow operations."""

from encord.exceptions import EncordException


class StaleTaskError(EncordException):
    """The requested task is unavailable or a label review decision has changed.

    This does not confirm that an earlier submission succeeded.
    """
