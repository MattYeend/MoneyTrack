"""Domain errors that are safe to show to the user."""


class MoneyTrackError(Exception):
    """Base class for expected, user-facing errors."""


class ValidationError(MoneyTrackError):
    """Input failed validation."""


class NotFoundError(MoneyTrackError):
    """A requested record does not exist."""


class DuplicateError(MoneyTrackError):
    """A record with the same unique value already exists."""


class FetchError(MoneyTrackError):
    """A price could not be fetched or parsed safely."""
