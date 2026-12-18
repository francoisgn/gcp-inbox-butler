"""Gmail API client: every request goes through :func:`inbox_butler.guard.check` before it leaves the process.

Errors (https://developers.google.com/workspace/gmail/api/guides/handle-errors):
- 401: one token refresh, one new attempt, then :class:`AuthError` (no loop);
- 429, 403 ``rateLimitExceeded`` / ``userRateLimitExceeded``, 500/502/503/504: truncated exponential backoff
  (1, 2, 4… seconds, capped at 32), at most ``max_retries`` times, then :class:`QuotaError` / :class:`ApiError`;
- 403 ``dailyLimitExceeded``: stop at once (only the daily reset clears it);
- anything else: :class:`ApiError`, not retried.
"""

from __future__ import annotations

import json
import random
import time
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from . import guard
from .errors import ApiError, AuthError, QuotaError
from .transport import urllib_transport

BASE_URL = "https://gmail.googleapis.com"
RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
STOP_REASONS = frozenset({"dailyLimitExceeded"})
SERVER_ERRORS = frozenset({500, 502, 503, 504})
MAX_DELAY = 32.0


def _error_of(body: bytes) -> tuple[str, str]:
    try:
        err = json.loads(body or b"{}").get("error") or {}
    except (ValueError, AttributeError):
        return "", ""
    if not isinstance(err, dict):
        return str(err), ""
    reasons = [e.get("reason", "") for e in err.get("errors") or [] if isinstance(e, dict)]
    reason = reasons[0] if reasons else str(err.get("status") or "")
    return reason, str(err.get("message") or "")


class GmailClient:
    def __init__(self, credentials, transport=urllib_transport, *, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 5, jitter: Callable[[], float] = random.random, timeout: float = 60,
                 base_url: str = BASE_URL, on_request: Callable[[dict], None] | None = None):
        self.credentials = credentials
        self.transport = transport
        self.sleep = sleep
        self.max_retries = max_retries
        self.jitter = jitter
        self.timeout = timeout
        self.base_url = base_url
        self.on_request = on_request  # audit hook (step 7): receives method, path, rule, outcome; never a body

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                body: Mapping[str, Any] | None = None) -> dict:
        method = method.upper()
        try:
            rule = guard.check(method, path, body)  # raises GuardError: nothing is sent
        except guard.GuardError:
            self._record(method, path, None, "refused")
            raise
        url = self.base_url + path.split("?", 1)[0]
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        refreshed = False
        attempt = 0
        while True:
            headers = {"Authorization": "Bearer " + self.credentials.access_token(), "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            resp = self.transport(method, url, headers, data, timeout=self.timeout)
            if 200 <= resp.status < 300:
                self._record(method, path, rule, "ok", resp.status)
                return json.loads(resp.body) if resp.body else {}
            reason, message = _error_of(resp.body)
            if resp.status == 401:
                if refreshed:
                    self._record(method, path, rule, "auth-error", resp.status)
                    raise AuthError("Gmail still refuses the credentials after a refresh; "
                                    "run `inbox-butler auth` again")
                self.credentials.force_refresh()
                refreshed = True
                continue
            if resp.status == 403 and reason in STOP_REASONS:
                self._record(method, path, rule, "quota", resp.status)
                raise QuotaError(resp.status, reason, message or "daily limit reached; wait for the reset")
            retryable = resp.status == 429 or (resp.status == 403 and reason in RATE_REASONS) \
                or resp.status in SERVER_ERRORS
            if retryable and attempt < self.max_retries:
                self.sleep(min(2.0 ** attempt, MAX_DELAY) + self.jitter())
                attempt += 1
                continue
            outcome = "quota" if retryable and resp.status not in SERVER_ERRORS else "error"
            self._record(method, path, rule, outcome, resp.status)
            if outcome == "quota":
                raise QuotaError(resp.status, reason, f"{message or 'rate limited'}; stopped after "
                                 f"{attempt} backoff(s)")
            raise ApiError(resp.status, reason, message or "request failed")

    def _record(self, method: str, path: str, rule, outcome: str, status: int | None = None) -> None:
        if self.on_request is not None:
            self.on_request({"method": method, "path": path.split("?", 1)[0],
                             "rule": rule.name if rule else None, "outcome": outcome, "status": status})
