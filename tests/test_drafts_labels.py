import base64
import email
import email.policy
import json
import tempfile
import unittest
from pathlib import Path

from fakes import FakeCredentials, FakeTransport, NoNetwork, json_response

from inbox_butler.client import GmailClient
from inbox_butler.drafts import Drafts, build_message
from inbox_butler.errors import InboxButlerError
from inbox_butler.guard import API_PREFIX, GuardError
from inbox_butler.labels import Labels

P = API_PREFIX


def mk(*responses):
    t = FakeTransport(*responses)
    return GmailClient(FakeCredentials(), transport=t, sleep=lambda s: None), t


def raw_of(call):
    body = json.loads(call["body"])
    raw = body["message"]["raw"]
    return body, email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                                          policy=email.policy.default)


ORIGINAL = {"id": "m1", "threadId": "t9", "payload": {"headers": [
    {"name": "From", "value": "Alice <alice@example.com>"}, {"name": "Subject", "value": "Invoice"},
    {"name": "Message-ID", "value": "<orig@example.com>"}, {"name": "References", "value": "<older@example.com>"}]}}


class Build(unittest.TestCase):
    def test_simple(self):
        msg = build_message(to=["a@example.com"], cc=["b@example.com"], subject="Hello", body="Line 1\nLine 2")
        self.assertEqual(msg["To"], "a@example.com")
        self.assertEqual(msg["Cc"], "b@example.com")
        self.assertEqual(msg.get_content().replace("\r\n", "\n").strip(), "Line 1\nLine 2")
        self.assertIsNone(msg["From"])

    def test_header_injection_refused(self):
        for kw in ({"subject": "a\r\nBcc: x@example.com"}, {"to": ["a@example.com\nBcc: x@example.com"]}):
            args = {"to": ["a@example.com"], "subject": "s", "body": "b", **kw}
            with self.assertRaises(InboxButlerError, msg=kw):
                build_message(**args)

    def test_attachment(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "note.pdf"
            f.write_bytes(b"%PDF fake")
            msg = build_message(to=["a@example.com"], subject="s", body="b", attachments=[f])
            atts = list(msg.iter_attachments())
            self.assertEqual(atts[0].get_filename(), "note.pdf")
            self.assertEqual(atts[0].get_content_type(), "application/pdf")
            self.assertEqual(atts[0].get_content(), b"%PDF fake")

    def test_attachment_missing(self):
        with self.assertRaises(InboxButlerError):
            build_message(to=["a@example.com"], subject="s", body="b", attachments=[Path("/nonexistent/x.pdf")])

    def test_attachment_too_big(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "big.bin"
            f.write_bytes(b"0" * 1024)
            with self.assertRaises(InboxButlerError):
                build_message(to=["a@example.com"], subject="s", body="b", attachments=[f], max_bytes=100)

    def test_other_line_breaks_refused_cleanly(self):
        for bad in ("a\x0bb", "a\x0cb", "a\x85b", "a\u2028b", "a\x00b", "a\x1cb"):
            with self.assertRaises(InboxButlerError, msg=repr(bad)):
                build_message(to=["a@example.com"], subject=bad, body="b")

    def test_attachment_name_with_newline_refused(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a\nb.pdf"
            f.write_bytes(b"x")
            with self.assertRaises(InboxButlerError):
                build_message(to=["a@example.com"], subject="s", body="b", attachments=[f])

    def test_too_big_checked_before_reading(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "big.bin"
            f.write_bytes(b"0" * 1024)
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read before size check")), \
                    self.assertRaises(InboxButlerError):
                build_message(to=["a@example.com"], subject="s", body="b", attachments=[f], max_bytes=100)

    def test_cap_measured_on_encoded_message(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.bin"
            f.write_bytes(bytes(range(256)) * 400)  # 102,400 bytes: 4/3 says 136,533, MIME says more
            with self.assertRaises(InboxButlerError):
                build_message(to=["a@example.com"], subject="s", body="b", attachments=[f], max_bytes=137_000)

    def test_not_a_regular_file(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(InboxButlerError):
            build_message(to=["a@example.com"], subject="s", body="b", attachments=[Path(d)])

    def test_secret_files_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("token.json", "token-work.json", "credentials.json", "client_secret_123.json"):
                f = Path(d) / name
                f.write_text("{}")
                with self.assertRaises(InboxButlerError, msg=name):
                    build_message(to=["a@example.com"], subject="s", body="b", attachments=[f])
            other = Path(d) / "notes.txt"
            other.write_text("x")
            with self.assertRaises(InboxButlerError):
                build_message(to=["a@example.com"], subject="s", body="b", attachments=[other], refuse_under=[Path(d)])

    def test_invalid_addresses_refused(self):
        for bad in ("bad address", "a@example.com;e@example.com", "", "Bob <b@example.com>, evil@example.com"):
            with self.assertRaises(InboxButlerError, msg=bad):
                build_message(to=[bad], subject="s", body="b")
        self.assertEqual(build_message(to=["Bob <b@example.com>"], subject="s", body="b")["To"], "Bob <b@example.com>")


class DraftsTest(unittest.TestCase):
    def test_create(self):
        c, t = mk(json_response(200, {"id": "r1", "message": {"id": "m9", "threadId": "t1"}}))
        out = Drafts(c).create(to=["a@example.com"], subject="Hi", body="Text")
        self.assertEqual(out["id"], "r1")
        self.assertEqual((t.calls[0]["method"], t.calls[0]["url"]), ("POST", "https://gmail.googleapis.com" + P + "/drafts"))
        _, msg = raw_of(t.calls[0])
        self.assertEqual(msg["Subject"], "Hi")

    def test_reply_threads_and_defaults(self):
        c, t = mk(json_response(200, ORIGINAL), json_response(200, {"id": "r2", "message": {"id": "m2"}}))
        Drafts(c).create(body="Thanks", reply_to="m1")
        self.assertIn("format=metadata", t.calls[0]["url"])
        body, msg = raw_of(t.calls[1])
        self.assertEqual(body["message"]["threadId"], "t9")
        self.assertEqual(msg["In-Reply-To"], "<orig@example.com>")
        self.assertEqual(msg["References"], "<older@example.com> <orig@example.com>")
        self.assertEqual(msg["Subject"], "Re: Invoice")
        self.assertEqual(msg["To"], "Alice <alice@example.com>")

    def test_reply_keeps_existing_re(self):
        orig = json.loads(json.dumps(ORIGINAL))
        orig["payload"]["headers"][1]["value"] = "RE: Invoice"
        c, t = mk(json_response(200, orig), json_response(200, {"id": "r2"}))
        Drafts(c).create(body="x", reply_to="m1")
        self.assertEqual(raw_of(t.calls[1])[1]["Subject"], "RE: Invoice")

    def test_update(self):
        c, t = mk(json_response(200, {"id": "r1"}))
        Drafts(c).update("r1", to=["a@example.com"], subject="v2", body="new")
        self.assertEqual((t.calls[0]["method"], t.calls[0]["url"]), ("PUT", "https://gmail.googleapis.com" + P + "/drafts/r1"))
        self.assertEqual(json.loads(t.calls[0]["body"])["id"], "r1")

    def test_reply_references_fallback_to_in_reply_to(self):
        orig = {"id": "m1", "threadId": "t9", "payload": {"headers": [
            {"name": "From", "value": "a@example.com"}, {"name": "Subject", "value": "S"},
            {"name": "Message-ID", "value": "<orig@example.com>"}, {"name": "In-Reply-To", "value": "<prev@example.com>"}]}}
        c, t = mk(json_response(200, orig), json_response(200, {"id": "r2"}))
        Drafts(c).create(body="x", reply_to="m1")
        self.assertIn("metadataHeaders=In-Reply-To", t.calls[0]["url"])
        self.assertEqual(raw_of(t.calls[1])[1]["References"], "<prev@example.com> <orig@example.com>")

    def test_reply_to_first_address_only(self):
        orig = json.loads(json.dumps(ORIGINAL))
        orig["payload"]["headers"].append({"name": "Reply-To", "value": "x@example.com, y@example.com"})
        c, t = mk(json_response(200, orig), json_response(200, {"id": "r2"}))
        Drafts(c).create(body="x", reply_to="m1")
        self.assertEqual(raw_of(t.calls[1])[1]["To"], "x@example.com")

    def test_update_requires_subject(self):
        c, t = mk()
        with self.assertRaises(InboxButlerError):
            Drafts(c).update("r1", to=["a@example.com"], body="new")
        self.assertEqual(t.calls, [])

    def test_update_reply_keeps_thread(self):
        c, t = mk(json_response(200, ORIGINAL), json_response(200, {"id": "r1"}))
        Drafts(c).update("r1", body="v2", reply_to="m1")
        body = json.loads(t.calls[1]["body"])
        self.assertEqual((body["id"], body["message"]["threadId"]), ("r1", "t9"))

    def test_bcc_kept_in_draft(self):
        c, t = mk(json_response(200, {"id": "r1"}))
        Drafts(c).create(to=["a@example.com"], bcc=["b@example.com"], subject="s", body="b")
        self.assertEqual(raw_of(t.calls[0])[1]["Bcc"], "b@example.com")

    def test_no_recipient_refused(self):
        c, _ = mk()
        with self.assertRaises(InboxButlerError):
            Drafts(c).create(subject="s", body="b")

    def test_no_send_method(self):
        self.assertFalse(hasattr(Drafts, "send"))
        c = GmailClient(FakeCredentials(), transport=NoNetwork())
        with self.assertRaises(GuardError):
            c.request("POST", P + "/drafts/send", body={"id": "r1"})


LABELS = {"labels": [{"id": "INBOX", "name": "INBOX", "type": "system"},
                     {"id": "Label_7", "name": "Bills/2026", "type": "user"},
                     {"id": "TRASH", "name": "TRASH", "type": "system"}]}


class LabelsTest(unittest.TestCase):
    def test_list(self):
        c, _ = mk(json_response(200, LABELS))
        self.assertEqual([lab["name"] for lab in Labels(c).list()], ["INBOX", "Bills/2026", "TRASH"])

    def test_create(self):
        c, t = mk(json_response(200, {"id": "Label_8", "name": "Condo"}))
        Labels(c).create("Condo")
        self.assertEqual(json.loads(t.calls[0]["body"])["name"], "Condo")

    def test_add_remove_by_name_on_message(self):
        c, t = mk(json_response(200, LABELS), json_response(200, {"id": "m1"}))
        Labels(c).modify("message", "m1", add=["bills/2026"], remove=["INBOX"])
        self.assertTrue(t.calls[1]["url"].endswith(P + "/messages/m1/modify"))
        self.assertEqual(json.loads(t.calls[1]["body"]), {"addLabelIds": ["Label_7"], "removeLabelIds": ["INBOX"]})

    def test_thread_target(self):
        c, t = mk(json_response(200, LABELS), json_response(200, {"id": "t1"}))
        Labels(c).modify("thread", "t1", remove=["INBOX"])
        self.assertTrue(t.calls[1]["url"].endswith(P + "/threads/t1/modify"))

    def test_unknown_label_not_created(self):
        c, t = mk(json_response(200, LABELS))
        with self.assertRaises(InboxButlerError):
            Labels(c).modify("message", "m1", add=["Nope"])
        self.assertEqual(len(t.calls), 1)

    def test_trash_and_spam_refused(self):
        for lab in ("TRASH", "trash", "SPAM"):
            c, t = mk(json_response(200, LABELS))
            with self.assertRaises(GuardError, msg=lab):
                Labels(c).modify("message", "m1", add=[lab])
            self.assertEqual(len(t.calls), 1, lab)

    def test_resolution_rules(self):
        labs = {"labels": [{"id": "INBOX", "name": "INBOX"}, {"id": "Label_1", "name": "Label_2"},
                           {"id": "Label_2", "name": "Work"}, {"id": "Label_3", "name": "dup"},
                           {"id": "Label_4", "name": "DUP"}]}
        c, _ = mk(json_response(200, labs))
        lab = Labels(c)
        self.assertEqual(lab.resolve("inbox"), "INBOX")
        self.assertEqual(lab.resolve("Label_2"), "Label_2")  # an id wins over a name
        with self.assertRaises(InboxButlerError):
            lab.resolve("dup")

    def test_bad_target(self):
        c, _ = mk()
        with self.assertRaises(ValueError):
            Labels(c).modify("draft", "r1", add=["INBOX"])


if __name__ == "__main__":
    unittest.main()
