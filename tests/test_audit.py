"""Audit log (JSONL) and quota counter. Unit costs: https://developers.google.com/workspace/gmail/api/reference/quota
(per-method table, read 2026-12-18): messages.get 20, or 60 with format full/raw/html; 6,000 units per minute per
user."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from fakes import FakeCredentials, FakeTransport, gmail_error, json_response

from inbox_butler import audit as A
from inbox_butler.client import GmailClient
from inbox_butler.errors import InboxButlerError
from inbox_butler.guard import API_PREFIX, GuardError

P = API_PREFIX
SECRET = "ya29.secret-token"


class Units(unittest.TestCase):
    def test_table(self):
        self.assertEqual(A.units("messages.list", {}), 5)
        self.assertEqual(A.units("messages.get", {"format": "metadata"}), 20)
        self.assertEqual(A.units("messages.get", {"format": "full"}), 60)
        self.assertEqual(A.units("messages.get", {}), 60)  # Gmail's default format is full
        self.assertEqual(A.units("threads.get", {"format": "full"}), 120)
        self.assertEqual(A.units("threads.get", {"format": "minimal"}), 40)
        self.assertEqual(A.units("attachments.get", {}), 20)
        self.assertEqual(A.units("drafts.update", {}), 15)
        self.assertEqual(A.units("filters.create", {}), 5)
        self.assertEqual(A.units("messages.batchModify", {}), 50)

    def test_every_guard_rule_has_a_cost(self):
        from inbox_butler.guard import RULES
        for rule in RULES:
            self.assertGreater(A.units(rule.name, {}), 0, rule.name)


class Log(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "logs" / "audit.jsonl"
        self.log = A.AuditLog(self.path)
        self.transport = FakeTransport()
        creds = FakeCredentials()
        creds.token = SECRET
        self.client = GmailClient(creds, transport=self.transport, sleep=lambda s: None, audit=self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        return [json.loads(x) for x in self.path.read_text().splitlines()]

    def test_one_sent_and_one_done_line_never_a_body_or_token(self):
        self.transport.queue.append(json_response(200, {"id": "r1", "message": {"raw": "U0VDUkVUIEJPRFk"}}))
        self.client.request("POST", P + "/drafts", body={"message": {"raw": "U0VDUkVUIEJPRFk"}})
        text = self.path.read_text()
        self.assertNotIn("U0VDUkVUIEJPRFk", text)
        self.assertNotIn(SECRET, text)
        sent, done = self.lines()
        self.assertEqual((sent["phase"], done["phase"]), ("sent", "done"))
        self.assertEqual((done["rule"], done["outcome"], done["status"], done["units"]),
                         ("drafts.create", "ok", 200, 10))
        self.assertEqual(sent["path"], P + "/drafts")
        self.assertEqual(sent["id"], done["id"])
        self.assertIn("ts", done)

    def test_query_never_logged(self):
        self.transport.queue.append(json_response(200, {}))
        self.client.request("GET", P + "/messages", params={"q": "from:boss@example.com secret"})
        self.assertNotIn("boss", self.path.read_text())

    def test_file_is_private(self):
        self.transport.queue.append(json_response(200, {}))
        self.client.request("GET", P + "/labels")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_refusal_is_logged(self):
        with self.assertRaises(GuardError):
            self.client.request("POST", P + "/messages/send", body={})
        (line,) = self.lines()
        self.assertEqual((line["outcome"], line["units"]), ("refused", 0))

    def test_retries_count_every_attempt(self):
        self.transport.queue += [gmail_error(429, "rateLimitExceeded"), json_response(200, {})]
        self.client.request("GET", P + "/labels")
        done = self.lines()[-1]
        self.assertEqual((done["attempts"], done["units"]), (2, 2))

    def test_unwritable_log_refuses_before_sending(self):
        self.path.parent.mkdir(mode=0o700)
        self.path.write_text("")
        os.chmod(self.path, 0o400)
        if os.geteuid() == 0:
            self.skipTest("root writes anyway")
        with self.assertRaises(InboxButlerError):
            self.client.request("GET", P + "/labels")
        self.assertEqual(self.transport.calls, [])

    def test_log_that_is_a_directory_refuses_before_sending(self):
        self.path.mkdir(parents=True)
        with self.assertRaises(InboxButlerError):
            self.client.request("GET", P + "/labels")
        self.assertEqual(self.transport.calls, [])

    def test_symlink_refused(self):
        self.path.parent.mkdir(mode=0o700)
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep")
        os.chmod(victim, 0o644)
        self.path.symlink_to(victim)
        with self.assertRaises(InboxButlerError):
            self.client.request("GET", P + "/labels")
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o644)

    def test_done_line_failure_does_not_turn_success_into_failure(self):
        import io
        from unittest import mock
        self.transport.queue.append(json_response(200, {"id": "r1"}))
        real = A.AuditLog.write

        def failing_done(log, event):
            if event.get("phase") == "done":
                raise InboxButlerError("disk full")
            return real(log, event)
        err = io.StringIO()
        with mock.patch.object(A.AuditLog, "write", failing_done), mock.patch("sys.stderr", err):
            self.assertEqual(self.client.request("POST", P + "/drafts", body={"message": {"raw": "x"}}), {"id": "r1"})
        self.assertIn("audit", err.getvalue())

    def test_every_sent_line_has_a_done_line(self):
        def boom():
            raise RuntimeError("credentials exploded")
        self.client.credentials.access_token = boom
        with self.assertRaises(RuntimeError):
            self.client.request("GET", P + "/labels")
        sent, done = self.lines()
        self.assertEqual((done["phase"], done["outcome"], done["id"]), ("done", "aborted", sent["id"]))

    def test_new_parents_are_private(self):
        deep = Path(self.tmp.name) / "a" / "b" / "audit.jsonl"
        A.AuditLog(deep).write({"phase": "done"})
        self.assertEqual(stat.S_IMODE((Path(self.tmp.name) / "a").stat().st_mode), 0o700)

    def test_rotation_keeps_one_old_file(self):
        small = A.AuditLog(self.path, max_bytes=300)
        for i in range(20):
            small.write({"phase": "done", "n": i})
        self.assertTrue(self.path.with_name("audit.jsonl.1").exists())
        self.assertLess(self.path.stat().st_size, 600)

    def test_existing_world_readable_file_is_tightened(self):
        self.path.parent.mkdir(mode=0o700)
        self.path.write_text("")
        os.chmod(self.path, 0o644)
        self.log.write({"phase": "done"})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


class Counter(unittest.TestCase):
    def test_waits_before_going_over_the_per_minute_budget(self):
        now = [1000.0]
        slept = []

        def sleep(s):
            slept.append(s)
            now[0] += s

        q = A.QuotaCounter(per_minute=100, clock=lambda: now[0], sleep=sleep)
        q.take(60)  # t=1000
        now[0] += 5
        q.take(30)  # t=1005
        self.assertEqual(slept, [])
        now[0] += 5
        q.take(20)  # t=1010: 110 > 100 within the minute, wait until the first 60 units are 60 s old (t=1060)
        self.assertEqual(slept, [50.0])
        self.assertEqual(q.used_last_minute(), 50)

    def test_cost_larger_than_budget_is_refused(self):
        q = A.QuotaCounter(per_minute=10, clock=lambda: 0.0, sleep=lambda s: None)
        with self.assertRaises(InboxButlerError):
            q.take(11)

    def test_client_takes_units_before_sending(self):
        taken = []

        class Spy:
            def take(self, n):
                taken.append(n)

        t = FakeTransport(json_response(200, {}))
        GmailClient(FakeCredentials(), transport=t, sleep=lambda s: None, quota=Spy()).request(
            "GET", P + "/messages/m1", params={"format": "full"})
        self.assertEqual(taken, [60])


class Summary(unittest.TestCase):
    def test_bad_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "audit.jsonl"
            p.write_text("\n".join([
                json.dumps({"phase": "done", "units": "abc", "ts": A.now_iso(), "rule": "x"}),
                json.dumps({"phase": "done", "units": 3, "ts": "2026-12-18T10:00:00", "rule": "x"}),
                "{not json", json.dumps([1, 2]),
                json.dumps({"phase": "done", "units": 5, "ts": A.now_iso(), "rule": "messages.list"})]) + "\n")
            self.assertEqual(A.summary(p)["last_24h"]["units"], 5)

    def test_summary_from_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = A.AuditLog(Path(d) / "audit.jsonl")
            for rule, units, outcome in (("messages.list", 5, "ok"), ("messages.get", 20, "ok"),
                                         ("messages.get", 20, "ok"), ("messages.send", 0, "refused")):
                log.write({"phase": "done", "rule": rule, "units": units, "outcome": outcome, "ts": A.now_iso()})
            s = A.summary(Path(d) / "audit.jsonl")
            self.assertEqual(s["last_24h"]["units"], 45)
            self.assertEqual(s["last_24h"]["by_rule"]["messages.get"], {"requests": 2, "units": 40})
            self.assertEqual(s["last_24h"]["refused"], 1)


if __name__ == "__main__":
    unittest.main()
