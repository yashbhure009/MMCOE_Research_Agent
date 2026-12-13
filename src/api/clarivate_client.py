"""Single Clarivate Starter API client.

Features:
- One HTTP attempt per request.
- Minimum 1.2-second start-to-start spacing.
- Thread-safe serialized HTTP execution.
- No automatic retry on HTTP 429.
- Every attempt recorded in the request ledger.
- Request timing recorded for audit.
"""

import json
import logging
import re
import time

from datetime import datetime, timezone
from pathlib import Path

import requests

from .errors import ApiStop
from .rate_limiter import RequestBudget


logger = logging.getLogger("clarivate.client")

DEFAULT_BASE = (
    "https://api.clarivate.com/apis/wos-starter/v1"
)


def _simple_total(payload):

    meta = (
        payload.get("metadata")
        if isinstance(payload, dict)
        else None
    )

    return (
        meta.get("total", "NA")
        if isinstance(meta, dict)
        else "NA"
    )


class ClarivateClient:

    def __init__(
        self,
        api_key,
        base_url=DEFAULT_BASE,
        database="WOS",
        budget=50,
        interval_seconds=1.2,
        session=None,
        raw_dir=None,
        ledger_sink=None,
        start_request_number=0,
        run_id="",
        timeout=60,
        total_fn=_simple_total,
        sleep=time.sleep,
        clock=time.monotonic
    ):

        if not api_key:
            raise ApiStop(
                "Missing CLARIVATE_API_KEY.",
                kind="NO_API_KEY"
            )

        self.base_url = base_url.rstrip("/")
        self.database = database
        self.timeout = timeout

        self.session = session or requests.Session()

        self.session.headers.update({
            "X-ApiKey": api_key,
            "Accept": "application/json"
        })

        self.budget = RequestBudget(
            maximum=budget,
            interval_seconds=interval_seconds,
            sleep=sleep,
            clock=clock
        )

        self.raw_dir = (
            Path(raw_dir)
            if raw_dir
            else None
        )

        self.ledger = []
        self.ledger_sink = ledger_sink

        self.start_request_number = int(
            start_request_number
        )

        self.run_id = run_id
        self.total_fn = total_fn

    @property
    def calls(self):
        return self.budget.count

    def can_request(self):
        return self.budget.remaining() > 0

    def documents(
        self,
        query,
        page=1,
        limit=50,
        faculty="",
        mode=""
    ):

        # The request_slot lock remains held throughout the
        # HTTP request, preventing concurrent requests.

        with self.budget.request_slot() as timing:

            requested_at = datetime.now(
                timezone.utc
            ).isoformat()

            entry = {
                "request_number": (
                    self.start_request_number
                    + timing["request_number"]
                ),

                "timestamp_utc": requested_at,

                "request_start_monotonic": (
                    timing["request_start_monotonic"]
                ),

                "request_gap_seconds": (
                    timing["request_gap_seconds"]
                    if timing["request_gap_seconds"] is not None
                    else "NA"
                ),

                "request_duration_seconds": "NA",

                "faculty_name": faculty,
                "query": query,
                "endpoint": "/documents",

                "http_status": "TRANSPORT_ERROR",
                "result_count": "NA",

                "paginated": page > 1,

                "run_id": self.run_id,

                "retry_after": "NA",
                "error": "NA"
            }

            try:

                return self._request(
                    entry,
                    query,
                    page,
                    limit,
                    faculty,
                    mode,
                    requested_at
                )

            except ApiStop as exc:

                entry["error"] = exc.kind
                raise

            finally:

                self.ledger.append(entry)

                if self.ledger_sink:

                    self.ledger_sink(entry)

    def _request(
        self,
        entry,
        query,
        page,
        limit,
        faculty,
        mode,
        requested_at
    ):

        actual_start = time.monotonic()

        try:

            response = self.session.get(
                self.base_url + "/documents",

                timeout=self.timeout,

                params={
                    "q": query,
                    "db": self.database,
                    "limit": limit,
                    "page": page
                }
            )

        except requests.Timeout:

            entry["http_status"] = "TIMEOUT"

            raise ApiStop(
                "Request timed out; not retried.",
                kind="TIMEOUT"
            )

        except requests.RequestException as exc:

            raise ApiStop(
                f"Network/API transport failure: "
                f"{type(exc).__name__}",
                kind="TRANSPORT_ERROR"
            )

        finally:

            entry["request_duration_seconds"] = round(
                time.monotonic() - actual_start,
                3
            )

        status = entry["http_status"] = (
            response.status_code
        )

        retry = entry["retry_after"] = (
            response.headers.get(
                "Retry-After",
                "NA"
            )
        )

        # HTTP 429: stop immediately.
        if status == 429:

            raise ApiStop(
                f"HTTP 429 rate/quota limit. "
                f"Retry-After={retry}. "
                "Stopped without retry.",

                kind="HTTP_429",
                status=429,
                retry_after=retry
            )

        if status == 401:

            raise ApiStop(
                "HTTP 401: API key rejected "
                "or subscription not active.",

                kind="HTTP_401",
                status=401
            )

        if status == 403:

            raise ApiStop(
                "HTTP 403: Access forbidden "
                "or quota restriction.",

                kind="HTTP_403",
                status=403
            )

        if status >= 500:

            raise ApiStop(
                f"HTTP {status}: Clarivate server "
                "error; not retried.",

                kind="HTTP_5XX",
                status=status
            )

        if not response.ok:

            raise ApiStop(
                f"HTTP {status}: request rejected.",

                kind=f"HTTP_{status}",
                status=status
            )

        try:

            payload = response.json()

        except ValueError:

            raise ApiStop(
                "API returned non-JSON response.",

                kind="NON_JSON",
                status=status
            )

        entry["result_count"] = self.total_fn(
            payload
        )

        self._save_raw(
            payload,
            response,
            query,
            page,
            limit,
            faculty,
            mode,
            requested_at
        )

        return payload

    def _save_raw(
        self,
        payload,
        response,
        query,
        page,
        limit,
        faculty,
        mode,
        requested_at
    ):

        if not self.raw_dir:
            return

        try:

            self.raw_dir.mkdir(
                parents=True,
                exist_ok=True
            )

            stamp = datetime.now(
                timezone.utc
            ).strftime(
                "%Y%m%dT%H%M%S_%fZ"
            )

            safe = re.sub(
                r"[^A-Za-z0-9_-]+",
                "_",
                faculty
            ).strip("_")[:60] or "faculty"

            path = self.raw_dir / (
                f"{stamp}_{safe}_"
                f"{mode or 'query'}_page{page}.json"
            )

            keep = {
                "content-type",
                "date",
                "retry-after",
                "x-request-id",
                "x-ratelimit-limit",
                "x-ratelimit-remaining",
                "x-ratelimit-reset"
            }

            envelope = {

                "captured_at_utc": requested_at,

                "http_status": response.status_code,

                "endpoint": "/documents",

                "query": query,

                "database": self.database,

                "page": page,

                "limit": limit,

                "faculty_name_context": faculty,

                "search_mode": mode,

                "response_headers": {
                    k: v
                    for k, v in response.headers.items()
                    if k.lower() in keep
                },

                "response": payload
            }

            path.write_text(
                json.dumps(
                    envelope,
                    indent=2,
                    ensure_ascii=False
                ),
                encoding="utf-8"
            )

        except OSError as exc:

            logger.warning(
                "Could not save raw API response: %s",
                type(exc).__name__
            )