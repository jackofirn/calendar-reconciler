"""Every error this package raises on purpose. Messages are safe to show: they never contain credentials."""


class ReconcilerError(Exception):
    """Base class."""


class ConfigError(ReconcilerError):
    """The config file, the item list or the command is wrong."""


class AuthError(ReconcilerError):
    """Not signed in to Google, or the sign-in no longer works."""


class SafetyStop(ReconcilerError):
    """A safety rule refused the run. Nothing was changed."""


class ApiError(ReconcilerError):
    """A Calendar API call failed. status 0 means no answer arrived (network trouble)."""

    def __init__(self, status: int, reason: str = "", message: str = "", retry_after: float | None = None):
        self.status, self.reason, self.retry_after = status, reason, retry_after
        what = "no answer from Google" if status == 0 else f"HTTP {status}"
        super().__init__(" - ".join(x for x in (what, reason, message[:200]) if x))

    @property
    def rate_limited(self) -> bool:
        return self.status == 429 or (
            self.status == 403 and self.reason in ("rateLimitExceeded", "userRateLimitExceeded"))

    @property
    def temporary(self) -> bool:
        return self.rate_limited or self.status == 0 or self.status >= 500

    @property
    def gone(self) -> bool:
        return self.status in (404, 410)
