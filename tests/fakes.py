"""Simulated Gmail and Google OAuth endpoints: no network, no credential."""

import json

from inbox_butler.transport import Response


class FakeTransport:
    """Replays queued responses and records every request it receives."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body=None, timeout=60):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        if not self.queue:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def json_response(status, payload, headers=None):
    return Response(status, headers or {"Content-Type": "application/json"}, json.dumps(payload).encode())


def gmail_error(status, reason, message="error"):
    return json_response(status, {"error": {"code": status, "message": message,
                                            "errors": [{"domain": "usageLimits", "reason": reason, "message": message}]}})


class NoNetwork:
    """A transport that fails the test if anything is sent."""

    def __call__(self, *args, **kwargs):
        raise AssertionError("a request left the process")


class FakeCredentials:
    def __init__(self, token="ya29.fake-access", refreshed="ya29.fake-refreshed"):
        self.token = token
        self.refreshed = refreshed
        self.refresh_calls = 0

    def access_token(self):
        return self.token

    def force_refresh(self):
        self.refresh_calls += 1
        self.token = self.refreshed
        return self.token
