import json
import unittest

from fakes import FakeCredentials, FakeTransport, NoNetwork, gmail_error, json_response

from inbox_butler.client import GmailClient
from inbox_butler.errors import ApiError, AuthError, QuotaError
from inbox_butler.guard import API_PREFIX, GuardError
from inbox_butler.transport import Response

P = API_PREFIX


def client(transport, creds=None, **kw):
    sleeps = []
    c = GmailClient(creds or FakeCredentials(), transport=transport, sleep=sleeps.append, jitter=lambda: 0.0, **kw)
    return c, sleeps


class GuardFirst(unittest.TestCase):
    """A refused request never reaches the transport, whatever the layer above does."""

    def test_send_refused_before_any_request(self):
        c, _ = client(NoNetwork())
        with self.assertRaises(GuardError):
            c.request("POST", P + "/messages/send", body={"raw": "x"})
        with self.assertRaises(GuardError):
            c.request("POST", P + "/drafts/send", body={"id": "r1"})

    def test_trash_label_refused_before_any_request(self):
        c, _ = client(NoNetwork())
        with self.assertRaises(GuardError):
            c.request("POST", P + "/messages/abc/modify", body={"addLabelIds": ["TRASH"]})

    def test_path_outside_the_api_refused(self):
        c, _ = client(NoNetwork())
        for path in ("https://evil.example.com/gmail/v1/users/me/messages", "/gmail/v1/users/me/messages/a%2F..",
                     "//evil.example.com" + P + "/messages", P + "/messages\r\nX: y"):
            with self.assertRaises(GuardError, msg=path):
                c.request("GET", path)


class Requests(unittest.TestCase):
    def test_get_with_params_and_bearer(self):
        t = FakeTransport(json_response(200, {"messages": [{"id": "m1"}]}))
        c, _ = client(t)
        out = c.request("GET", P + "/messages", params={"q": "from:a@example.com", "maxResults": 5})
        self.assertEqual(out, {"messages": [{"id": "m1"}]})
        call = t.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertTrue(call["url"].startswith("https://gmail.googleapis.com" + P + "/messages?"))
        self.assertIn("q=from%3Aa%40example.com", call["url"])
        self.assertEqual(call["headers"]["Authorization"], "Bearer ya29.fake-access")
        self.assertIsNone(call["body"])

    def test_post_json_body(self):
        t = FakeTransport(json_response(200, {"id": "r1"}))
        c, _ = client(t)
        c.request("POST", P + "/drafts", body={"message": {"raw": "abc"}})
        self.assertEqual(json.loads(t.calls[0]["body"]), {"message": {"raw": "abc"}})
        self.assertEqual(t.calls[0]["headers"]["Content-Type"], "application/json")

    def test_empty_response(self):
        t = FakeTransport(Response(204, {}, b""))
        c, _ = client(t)
        self.assertEqual(c.request("DELETE", P + "/settings/filters/f1"), {})


class Errors(unittest.TestCase):
    def test_401_refreshes_once_then_succeeds(self):
        creds = FakeCredentials()
        t = FakeTransport(gmail_error(401, "authError"), json_response(200, {"ok": 1}))
        c, _ = client(t, creds)
        self.assertEqual(c.request("GET", P + "/profile"), {"ok": 1})
        self.assertEqual(creds.refresh_calls, 1)
        self.assertEqual(t.calls[1]["headers"]["Authorization"], "Bearer ya29.fake-refreshed")

    def test_401_twice_stops_without_loop(self):
        creds = FakeCredentials()
        t = FakeTransport(gmail_error(401, "authError"), gmail_error(401, "authError"))
        c, _ = client(t, creds)
        with self.assertRaises(AuthError) as ctx:
            c.request("GET", P + "/profile")
        self.assertEqual(creds.refresh_calls, 1)
        self.assertEqual(len(t.calls), 2)
        self.assertIn("inbox-butler auth", str(ctx.exception))
        self.assertNotIn("ya29", str(ctx.exception))

    def test_429_backoff_then_success(self):
        t = FakeTransport(gmail_error(429, "rateLimitExceeded"), gmail_error(403, "userRateLimitExceeded"),
                          json_response(200, {"ok": 1}))
        c, sleeps = client(t)
        self.assertEqual(c.request("GET", P + "/messages"), {"ok": 1})
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_rate_limit_backoff_is_bounded_then_stops(self):
        t = FakeTransport(*[gmail_error(429, "rateLimitExceeded")] * 4)
        c, sleeps = client(t, max_retries=3)
        with self.assertRaises(QuotaError):
            c.request("GET", P + "/messages")
        self.assertEqual(sleeps, [1.0, 2.0, 4.0])
        self.assertEqual(len(t.calls), 4)

    def test_backoff_capped(self):
        t = FakeTransport(*[gmail_error(503, "backendError")] * 8)
        c, sleeps = client(t, max_retries=7)
        with self.assertRaises(ApiError):
            c.request("GET", P + "/messages")
        self.assertEqual(sleeps, [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 32.0])

    def test_post_not_retried_on_server_error(self):
        t = FakeTransport(gmail_error(503, "backendError"))
        c, sleeps = client(t)
        with self.assertRaises(ApiError):
            c.request("POST", P + "/drafts", body={"message": {"raw": "x"}})
        self.assertEqual((sleeps, len(t.calls)), ([], 1))

    def test_post_retried_on_rate_limit(self):
        t = FakeTransport(gmail_error(429, "rateLimitExceeded"), json_response(200, {"id": "r1"}))
        c, sleeps = client(t)
        self.assertEqual(c.request("POST", P + "/drafts", body={"message": {"raw": "x"}}), {"id": "r1"})
        self.assertEqual(sleeps, [1.0])

    def test_retry_after_honoured_and_capped(self):
        t = FakeTransport(Response(429, {"Retry-After": "7"}, b"{}"), Response(429, {"Retry-After": "600"}, b"{}"),
                          json_response(200, {}))
        c, sleeps = client(t)
        c.request("GET", P + "/messages")
        self.assertEqual(sleeps, [7.0, 32.0])

    def test_jitter_within_cap(self):
        t = FakeTransport(*[gmail_error(503, "backendError")] * 8)
        sleeps = []
        c = GmailClient(FakeCredentials(), transport=t, sleep=sleeps.append, jitter=lambda: 0.9, max_retries=7)
        with self.assertRaises(ApiError):
            c.request("GET", P + "/messages")
        self.assertLessEqual(max(sleeps), 32.0)

    def test_any_rate_reason_and_grpc_status(self):
        body = {"error": {"code": 403, "message": "m", "errors": [{"reason": "other"}, {"reason": "rateLimitExceeded"}]}}
        grpc = {"error": {"code": 403, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}
        t = FakeTransport(json_response(403, body), json_response(403, grpc), json_response(200, {}))
        c, sleeps = client(t)
        c.request("GET", P + "/messages")
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_sent_url_is_the_checked_path(self):
        t = FakeTransport(json_response(200, {"id": "r1"}))
        c, _ = client(t)
        c.request("POST", P + "/drafts/", body={"message": {"raw": "x"}})
        self.assertEqual(t.calls[0]["url"], "https://gmail.googleapis.com" + P + "/drafts")

    def test_response_repr_hides_body(self):
        self.assertNotIn("ya29", repr(Response(200, {}, b'{"access_token": "ya29.x"}')))

    def test_daily_limit_stops_at_once(self):
        t = FakeTransport(gmail_error(403, "dailyLimitExceeded", "Daily Limit Exceeded"))
        c, sleeps = client(t)
        with self.assertRaises(QuotaError) as ctx:
            c.request("GET", P + "/messages")
        self.assertEqual(sleeps, [])
        self.assertIn("dailyLimitExceeded", str(ctx.exception))

    def test_other_error_not_retried(self):
        t = FakeTransport(gmail_error(404, "notFound", "Requested entity was not found."))
        c, sleeps = client(t)
        with self.assertRaises(ApiError) as ctx:
            c.request("GET", P + "/messages/nope")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(sleeps, [])

    def test_permission_403_not_retried(self):
        t = FakeTransport(gmail_error(403, "insufficientPermissions"))
        c, sleeps = client(t)
        with self.assertRaises(ApiError):
            c.request("GET", P + "/settings/filters")
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
