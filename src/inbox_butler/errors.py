"""Errors raised by the toolkit. Messages never carry a token, a mail body or a client secret."""

from __future__ import annotations


class InboxButlerError(Exception):
    """Base class of every error the toolkit raises on purpose (``guard.GuardError`` aside)."""


class ConfigError(InboxButlerError):
    """A local file is missing, malformed or unsafe (client secret, token file)."""


class AuthError(InboxButlerError):
    """The authorisation failed or no longer holds: the operator re-runs ``inbox-butler auth``."""


class ApiError(InboxButlerError):
    """Gmail answered with an error that retrying will not fix."""

    def __init__(self, status: int, reason: str, message: str):
        super().__init__(f"Gmail API error {status} ({reason or 'no reason'}): {message}")
        self.status = status
        self.reason = reason


class QuotaError(ApiError):
    """A rate or quota limit that backing off did not clear (or that only a reset will clear)."""
