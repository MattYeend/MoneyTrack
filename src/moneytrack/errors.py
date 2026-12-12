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


class MigrationError(MoneyTrackError):
    """A database migration could not be applied safely."""


class AuthenticationError(MoneyTrackError):
    """Login failed. The message never says which part was wrong."""


class PermissionDeniedError(MoneyTrackError):
    """The signed-in user's role does not allow this action."""


class MailError(MoneyTrackError):
    """An alert email could not be built or sent."""


class BackupError(MoneyTrackError):
    """A backup or restore check could not be completed safely."""


class RateLimitedError(MoneyTrackError):
    """Too many requests. ``retry_after`` is the number of seconds to wait."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after
