"""Exceptions for RO Bills integration."""

from __future__ import annotations


class RoBillsError(Exception):
    """Base exception for RO Bills."""


class RoBillsAuthError(RoBillsError):
    """Authentication failed due to invalid credentials."""


class RoBillsConnectionError(RoBillsError):
    """Connection or network timeout error."""


class RoBillsParseError(RoBillsError):
    """Response or invoice payload could not be parsed."""


class RoBillsReauthRequired(RoBillsAuthError):
    """Saved session or cookies expired and require re-authentication."""


class RoBillsTwoFactorRequired(RoBillsError):
    """Two-factor authentication step is required."""


class RoBillsAccountSelectionRequired(RoBillsError):
    """Account or address selection step is required."""
