"""Gmail API client: every request goes through :func:`inbox_butler.guard.check` before it leaves the process.

Errors (https://developers.google.com/workspace/gmail/api/guides/handle-errors):
- 401: one token refresh, one new attempt, then :class:`AuthError` (no loop);
- 429, 403 ``rateLimitExceeded`` / ``userRateLimitExceeded`` (or status ``RESOURCE_EXHAUSTED``): truncated
  exponential backoff (1, 2, 4… seconds plus jitter, ``Retry-After`` when given, capped at 32), at most
  ``max_retries`` times, then :class:`QuotaError` (the request was rejected, so retrying cannot duplicate it);
- 500/502/503/504: the same backoff for reads (GET) only; a write may already have happened, so it stops at once;
- 403 ``dailyLimitExceeded``: stop at once (only the daily reset clears it);
- anything else: :class:`ApiError`, not retried.
"""

from __future__ import annotations

import json
import random
import sys
import time
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from . import guard
from .audit import units as audit_units
from .errors import ApiError, AuthError, InboxButlerError, QuotaError
from .transport import urllib_transport

BASE_URL = "https://gmail.googleapis.com"
RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "RESOURCE_EXHAUSTED"})
STOP_REASONS = frozenset({"dailyLimitExceeded"})
SERVER_ERRORS = frozenset({500, 502, 503, 504})
MAX_DELAY = 32.0


def _error_of(body: bytes) -> tuple[list[str], str]:
    """Every reason of a Gmail error body (``errors[].reason`` and the gRPC-style ``status``), and its message."""
    try:
        err = json.loads(body or b"{}").get("error") or {}
    except (ValueError, AttributeError):
        return [], ""
    if not isinstance(err, dict):
        return [str(err)], ""
    reasons = [str(e.get("reason", "")) for e in err.get("errors") or [] if isinstance(e, dict)]
    if err.get("status"):
        reasons.append(str(err["status"]))
    return [r for r in reasons if r], str(err.get("message") or "")


def _retry_after(headers: Mapping[str, str]) -> float | None:
    for k, v in headers.items():
        if k.lower() == "retry-after":
            try:
                return max(0.0, float(v))
            except ValueError:
                return None  # an HTTP date: fall back to the exponential delay
    return None


class GmailClient:
    def __init__(self, credentials, transport=urllib_transport, *, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 5, jitter: Callable[[], float] = random.random, timeout: float = 60,
                 base_url: str = BASE_URL, on_request: Callable[[dict], None] | None = None,
                 audit=None, quota=None):
        self.credentials = credentials
        self.transport = transport
        self.sleep = sleep
        self.max_retries = max_retries
        self.jitter = jitter
        self.timeout = timeout
        self.base_url = base_url
        self.on_request = on_request  # receives method, path, rule, outcome; never a body
        self.audit = audit  # audit.AuditLog: a "sent" line before each request (else refused), a "done" line after
        self.quota = quota  # audit.QuotaCounter: waits before the per-minute budget is exceeded
        # state of the request in flight, for its audit line: one request at a time (no thread here)
        self._audit_id, self._attempts, self._cost = None, 0, 0

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                body: Mapping[str, Any] | None = None) -> dict:
        method = method.upper()
        try:
            rule = guard.check(method, path, body)  # raises GuardError: nothing is sent
        except guard.GuardError:
            self._record(method, path, None, "refused")
            if self.audit is not None:
                self._audit_done({"phase": "done", "id": self.audit.next_id(), "method": method,
                                  "path": path.split("?", 1)[0][:200], "rule": None, "outcome": "refused",
                                  "units": 0})
            raise
        path = guard.normalize(path)  # send exactly the path that was checked
        cost = audit_units(rule.name, params)
        self._audit_id = self.audit.next_id() if self.audit is not None else None
        if self.audit is not None:  # nothing leaves the process unaudited
            self.audit.write({"phase": "sent", "id": self._audit_id, "method": method, "path": path,
                              "rule": rule.name})
        self._attempts = 0
        self._cost = cost
        self._done = False
        try:
            return self._send(method, path, rule, params, body, cost)
        finally:
            if not self._done:  # an exception before any outcome: still one "done" line per "sent" line
                self._record(method, path, rule, "aborted")

    def _send(self, method: str, path: str, rule, params, body, cost: int) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        refreshed = False
        attempt = 0
        while True:
            headers = {"Authorization": "Bearer " + self.credentials.access_token(), "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            if self.quota is not None:
                self.quota.take(cost)
            self._attempts += 1
            try:
                resp = self.transport(method, url, headers, data, timeout=self.timeout)
            except InboxButlerError:
                self._record(method, path, rule, "network-error")
                raise
            if 200 <= resp.status < 300:
                self._record(method, path, rule, "ok", resp.status)
                return json.loads(resp.body) if resp.body else {}
            reasons, message = _error_of(resp.body)
            reason = next((r for r in reasons if r in STOP_REASONS | RATE_REASONS), reasons[0] if reasons else "")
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
            rate_limited = resp.status == 429 or (resp.status == 403 and reason in RATE_REASONS)
            retryable = rate_limited or (resp.status in SERVER_ERRORS and method == "GET")
            if retryable and attempt < self.max_retries:
                wait = _retry_after(resp.headers)
                if wait is None:
                    wait = 2.0 ** attempt + self.jitter()
                self.sleep(min(wait, MAX_DELAY))
                attempt += 1
                continue
            outcome = "quota" if rate_limited else "error"
            self._record(method, path, rule, outcome, resp.status)
            if outcome == "quota":
                raise QuotaError(resp.status, reason, f"{message or 'rate limited'}; stopped after "
                                 f"{attempt} backoff(s)")
            raise ApiError(resp.status, reason, message or "request failed")

    def _audit_done(self, event: dict) -> None:
        """Gmail has answered: a failed "done" line is a warning, never a reason to report a success as failed."""
        try:
            self.audit.write(event)
        except InboxButlerError as e:
            print(f"warn  audit \"done\" line not written: {e} (the request itself went through)", file=sys.stderr)

    def _record(self, method: str, path: str, rule, outcome: str, status: int | None = None) -> None:
        self._done = True
        if self.audit is not None and rule is not None:
            self._audit_done({"phase": "done", "id": self._audit_id, "method": method, "path": path,
                              "rule": rule.name, "outcome": outcome, "status": status, "attempts": self._attempts,
                              "units": self._cost * self._attempts})
        if self.on_request is not None:
            self.on_request({"method": method, "path": path.split("?", 1)[0],
                             "rule": rule.name if rule else None, "outcome": outcome, "status": status})
