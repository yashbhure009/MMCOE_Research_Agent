"""Exceptions shared by the API layer."""


class ApiStop(RuntimeError):
    """Raised when an API request fails or must not be made; the run must stop safely.

    No request that raises ApiStop is ever retried automatically.
    """

    def __init__(self, message, kind="API_ERROR", status=None, retry_after=None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after
