"""Thread-safe request budget and start-to-start rate limiter."""

import time
import threading
from contextlib import contextmanager

from .errors import ApiStop


class RequestBudgetExceeded(ApiStop):
    def __init__(self, message):
        super().__init__(message, kind="BUDGET_EXCEEDED")


class RequestBudget:
    """
    Enforces:
    - Maximum request count.
    - Minimum interval between HTTP request starts.
    - Sequential HTTP execution, even with multiple threads.

    The lock remains held during the HTTP request to guarantee
    that concurrent workers cannot bypass the rate limiter.
    """

    def __init__(
        self,
        maximum=50,
        interval_seconds=1.2,
        sleep=time.sleep,
        clock=time.monotonic
    ):
        self.maximum = int(maximum)

        # Never permit an interval below 1.2 seconds.
        self.interval_seconds = max(
            1.2,
            float(interval_seconds)
        )

        self.count = 0
        self._last_start = None

        self._sleep = sleep
        self._clock = clock

        self._lock = threading.Lock()

    def remaining(self):
        with self._lock:
            return max(0, self.maximum - self.count)

    @contextmanager
    def request_slot(self):
        """
        Reserves one request slot and serializes the HTTP request.

        The lock is held until the HTTP request finishes.
        This guarantees minimum start-to-start spacing.
        """

        with self._lock:

            if self.count >= self.maximum:
                raise RequestBudgetExceeded(
                    f"Local API request budget reached "
                    f"({self.maximum})."
                )

            if self._last_start is not None:

                elapsed = (
                    self._clock() - self._last_start
                )

                wait = self.interval_seconds - elapsed

                if wait > 0:
                    self._sleep(wait)

            # Record the actual request-slot start.
            start_time = self._clock()

            if self._last_start is None:
                gap_seconds = None
            else:
                gap_seconds = round(
                    start_time - self._last_start,
                    3
                )

            self._last_start = start_time
            self.count += 1

            yield {
                "request_start_monotonic": start_time,
                "request_gap_seconds": gap_seconds,
                "request_number": self.count
            }

    def reserve(self):
        """
        Compatibility method for code that previously used reserve().

        For HTTP requests, prefer request_slot() because it holds
        the lock throughout the request.
        """

        with self._lock:

            if self.count >= self.maximum:
                raise RequestBudgetExceeded(
                    f"Local API request budget reached "
                    f"({self.maximum})."
                )

            if self._last_start is not None:

                elapsed = (
                    self._clock() - self._last_start
                )

                wait = self.interval_seconds - elapsed

                if wait > 0:
                    self._sleep(wait)

            self.count += 1
            self._last_start = self._clock()