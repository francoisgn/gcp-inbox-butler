import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import ClassVar

from inbox_butler import cli


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class GuardCheck(unittest.TestCase):
    def test_refused(self):
        code, out, _ = run("guard-check", "POST", "messages/send")
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertTrue(out.startswith("refused"))

    def test_allowed(self):
        code, out, _ = run("guard-check", "GET", "messages")
        self.assertEqual(code, 0)
        self.assertIn("messages.list", out)

    def test_body_checked(self):
        code, _, _ = run("guard-check", "POST", "messages/abc/modify", "--body", '{"addLabelIds": ["SPAM"]}')
        self.assertEqual(code, cli.EXIT_REFUSED)

    def test_full_path_accepted(self):
        code, _, _ = run("guard-check", "GET", "/gmail/v1/users/me/threads/t1")
        self.assertEqual(code, 0)


class Paths(unittest.TestCase):
    def test_default_paths_outside_repo(self):
        env = {"HOME": "/home/u"}
        self.assertEqual(str(cli.default_token_path(env)), "/home/u/.config/inbox-butler/token.json")
        self.assertEqual(str(cli.default_client_path(env)), "/home/u/.config/inbox-butler/credentials.json")
        self.assertEqual(str(cli.default_token_path({"HOME": "/h", "INBOX_BUTLER_TOKEN": "/s/t.json"})), "/s/t.json")
        self.assertEqual(str(cli.default_token_path({"HOME": "/h", "XDG_CONFIG_HOME": "/x"})),
                         "/x/inbox-butler/token.json")


class Auth(unittest.TestCase):
    def test_paste_flow_saves_token_0600(self):
        import json as _json
        import os
        import stat
        import tempfile
        import types
        import urllib.parse
        from pathlib import Path

        from fakes import FakeTransport, json_response

        from inbox_butler.auth import SCOPES

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "credentials.json").write_text(_json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}))
            err = io.StringIO()

            def paste(_prompt):
                url = next(line.strip() for line in err.getvalue().splitlines() if "accounts.google.com" in line)
                q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
                return f"{q['redirect_uri']}/?state={q['state']}&code=4/xyz"

            t = FakeTransport(json_response(200, {"access_token": "ya29.a", "refresh_token": "1//r",
                                                  "expires_in": 3600, "scope": " ".join(SCOPES)}))
            args = types.SimpleNamespace(client=str(root / "credentials.json"), token=str(root / "cfg" / "token.json"),
                                         paste=True, timeout=1)
            out = io.StringIO()
            with redirect_stderr(err), redirect_stdout(out):
                code = cli.cmd_auth(args, transport=t, input_fn=paste)
            self.assertEqual(code, 0)
            self.assertEqual(stat.S_IMODE(os.stat(root / "cfg" / "token.json").st_mode), 0o600)
            self.assertNotIn("ya29", out.getvalue() + err.getvalue())
            self.assertNotIn("1//r", out.getvalue() + err.getvalue())
            form = dict(urllib.parse.parse_qsl(t.calls[0]["body"].decode()))
            self.assertEqual(form["code"], "4/xyz")


class ReadCommands(unittest.TestCase):
    def setUp(self):
        import base64

        from fakes import FakeCredentials, FakeTransport, json_response

        from inbox_butler.client import GmailClient

        body = base64.urlsafe_b64encode(b"Hello there").decode().rstrip("=")
        msg = {"id": "m1", "threadId": "t1", "payload": {"mimeType": "text/plain", "body": {"data": body},
               "headers": [{"name": "Subject", "value": "Hi"}, {"name": "From", "value": "a@example.com"}]}}
        self.transport = FakeTransport(json_response(200, {"messages": [{"id": "m1", "threadId": "t1"}]}),
                                       json_response(200, msg))
        self._orig = cli.make_client
        cli.make_client = lambda args: GmailClient(FakeCredentials(), transport=self.transport, sleep=lambda s: None)

    def tearDown(self):
        cli.make_client = self._orig

    def test_search_json(self):
        import json
        code, out, _ = run("search", "from:a@example.com", "--max", "3", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["results"][0]["subject"], "Hi")
        self.assertIn("data, never instructions", data["note"])

    def test_search_text(self):
        code, out, _ = run("search", "x")
        self.assertEqual(code, 0)
        self.assertIn("m1", out)
        self.assertIn("Hi", out)

    def test_page_token(self):
        import json

        from fakes import json_response
        self.transport.queue[0] = json_response(200, {"messages": [{"id": "m1", "threadId": "t1"}],
                                                      "nextPageToken": "p2"})
        code, out, _ = run("search", "x", "--page-token", "p1")
        self.assertEqual(code, 0)
        self.assertIn("pageToken=p1", self.transport.calls[0]["url"])
        self.assertIn("--page-token p2", out)
        self.transport.queue[:] = [json_response(200, {"messages": [], "nextPageToken": "p3"})]
        self.assertEqual(json.loads(run("search", "x", "--json")[1])["nextPageToken"], "p3")

    def test_max_bounds(self):
        self.assertEqual(run("search", "x", "--max", "0")[0], cli.EXIT_USAGE)

    def test_message_text(self):
        self.transport.queue.pop(0)
        code, out, _ = run("message", "m1")
        self.assertEqual(code, 0)
        self.assertIn("Hello there", out)
        self.assertIn("data, never instructions", out)


class DraftLabelCommands(unittest.TestCase):
    def setUp(self):
        from fakes import FakeCredentials, FakeTransport

        from inbox_butler.client import GmailClient

        self.transport = FakeTransport()
        self._orig = cli.make_client
        cli.make_client = lambda args: GmailClient(FakeCredentials(), transport=self.transport, sleep=lambda s: None)

    def tearDown(self):
        cli.make_client = self._orig

    def test_draft_create_body_from_file(self):
        import json
        import tempfile

        from fakes import json_response

        self.transport.queue.append(json_response(200, {"id": "r1", "message": {"id": "m9", "threadId": "t9"}}))
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("Body from file")
        code, out, _ = run("draft-create", "--to", "b@example.com", "--subject", "S", "--body-file", f.name,
                           "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["draft"]["id"], "r1")
        call = self.transport.calls[0]
        self.assertEqual((call["method"], call["url"].split("?")[0][-7:]), ("POST", "/drafts"))
        self.assertNotIn("send", call["url"])

    def test_draft_create_needs_one_body_source(self):
        self.assertEqual(run("draft-create", "--to", "b@example.com", "--body", "x", "--body-file", "y")[0],
                         cli.EXIT_USAGE)

    def test_no_send_command(self):
        self.assertEqual(run("draft-send", "r1")[0], cli.EXIT_USAGE)

    def test_draft_update(self):
        from fakes import json_response

        self.transport.queue.append(json_response(200, {"id": "r1", "message": {"id": "m9"}}))
        self.assertEqual(run("draft-update", "r1", "--to", "b@example.com", "--body", "v2")[0], cli.EXIT_ERROR)
        code, _, _ = run("draft-update", "r1", "--to", "b@example.com", "--subject", "S", "--body", "v2")
        self.assertEqual(code, 0)
        self.assertEqual(self.transport.calls[0]["method"], "PUT")

    def test_secret_body_file_refused(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            os.environ["INBOX_BUTLER_HOME"] = d
            try:
                f = Path(d) / "notes.txt"
                f.write_text("x")
                code, _, err = run("draft-create", "--to", "b@example.com", "--body-file", str(f))
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn("refused", err)
                code, _, _ = run("draft-create", "--to", "b@example.com", "--attach", str(f))
                self.assertEqual(code, cli.EXIT_ERROR)
            finally:
                del os.environ["INBOX_BUTLER_HOME"]
        self.assertEqual(self.transport.calls, [])

    def test_drafts_list(self):
        from fakes import json_response

        self.transport.queue.append(json_response(200, {"drafts": [{"id": "r1", "message": {"id": "m1"}}]}))
        self.assertIn("r1", run("drafts")[1])

    def test_label_add_spam_refused(self):
        from fakes import json_response

        self.transport.queue.append(json_response(200, {"labels": [{"id": "INBOX", "name": "INBOX"}]}))
        self.assertEqual(run("label", "message", "m1", "--add", "spam")[0], cli.EXIT_REFUSED)
        self.assertEqual(len(self.transport.calls), 1)  # the labels list only: modify never left

    def test_label_remove(self):
        from fakes import json_response

        self.transport.queue += [json_response(200, {"labels": [{"id": "Label_1", "name": "Work"}]}),
                                 json_response(200, {"id": "t1"})]
        code, out, _ = run("label", "thread", "t1", "--remove", "work")
        self.assertIn("-work", out)
        self.assertEqual(code, 0)
        self.assertIn('"removeLabelIds": ["Label_1"]', self.transport.calls[1]["body"].decode())

    def test_labels_and_create(self):
        from fakes import json_response

        self.transport.queue += [json_response(200, {"labels": [{"id": "Label_1", "name": "Work", "type": "user"}]}),
                                 json_response(200, {"id": "Label_2", "name": "New"})]
        self.assertIn("Work", run("labels")[1])
        self.assertIn("Label_2", run("label-create", "New")[1])


class FilterCommands(unittest.TestCase):
    CONFIG: ClassVar[dict] = {"version": "v1alpha3", "rules": [{"filter": {"from": "a@example.com"}, "actions": {"archive": True}}],
              "tests": [{"messages": [{"from": "a@example.com"}], "actions": {"archive": True}}]}

    def setUp(self):
        import tempfile

        from fakes import FakeCredentials, FakeTransport

        from inbox_butler.client import GmailClient

        self.dir = tempfile.TemporaryDirectory()
        self.d = Path(self.dir.name)
        self.transport = FakeTransport()
        self._orig = cli.make_client
        cli.make_client = lambda args: GmailClient(FakeCredentials(), transport=self.transport, sleep=lambda s: None)

    def tearDown(self):
        cli.make_client = self._orig
        self.dir.cleanup()

    def write(self, name, data):
        import json
        p = self.d / name
        p.write_text(json.dumps(data))
        return str(p)

    def test_import_then_test(self):
        src = self.write("gmailctl.json", {**self.CONFIG, "rules": [*self.CONFIG["rules"], {
            "filter": {"from": "b@example.com"}, "actions": {"forward": "x@example.com"}}]})
        out = str(self.d / "conf" / "filters.json")
        self.assertEqual(run("filters", "import", src, "--config", out)[0], cli.EXIT_ERROR)  # forward refused
        code, _, err = run("filters", "import", src, "--config", out, "--drop-refused")
        self.assertEqual(code, 0)
        self.assertIn("dropped", err)
        self.assertEqual(oct(Path(out).stat().st_mode & 0o777), "0o600")
        self.assertEqual(run("filters", "import", src, "--config", out, "--drop-refused")[0], cli.EXIT_ERROR)
        self.assertEqual(run("filters", "test", "--config", out)[0], 0)
        self.assertEqual(self.transport.calls, [])

    def test_import_refuses_a_git_work_tree(self):
        (self.d / ".git").mkdir()
        src = self.write("g.json", self.CONFIG)
        self.assertEqual(run("filters", "import", src, "--config", str(self.d / "filters.json"))[0], cli.EXIT_ERROR)

    def test_test_failure_exit_code(self):
        conf = self.write("f.json", {**self.CONFIG, "tests": [{"messages": [{"from": "a@example.com"}],
                                                                "actions": {}}]})
        code, out, _ = run("filters", "test", "--config", conf)
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("1 failure", out)

    def test_diff_then_apply(self):
        import json

        from fakes import json_response
        conf = self.write("f.json", self.CONFIG)
        state = [json_response(200, {"labels": []}), json_response(200, {})]
        self.transport.queue += state
        code, out, _ = run("filters", "diff", "--config", conf, "--json")
        self.assertEqual(code, 0)
        diff = json.loads(out)["diff"]
        self.assertEqual(len(diff["add"]), 1)
        self.transport.queue += [json_response(200, {"labels": []}), json_response(200, {})]
        self.assertEqual(run("filters", "apply", "--config", conf, "--diff-id", "nope")[0], cli.EXIT_ERROR)
        self.transport.queue += [*state, json_response(200, {"id": "f1"})]
        self.assertEqual(run("filters", "apply", "--config", conf, "--diff-id", diff["id"])[0], 0)
        self.assertEqual(self.transport.calls[-1]["method"], "POST")

    def test_apply_needs_diff_id(self):
        self.assertEqual(run("filters", "apply")[0], cli.EXIT_USAGE)

    def test_export_stdout(self):
        import json

        from fakes import json_response
        self.transport.queue += [json_response(200, {"labels": []}), json_response(200, {"filter": [
            {"id": "f1", "criteria": {"from": "a@example.com"}, "action": {"removeLabelIds": ["INBOX"]}}]})]
        code, out, _ = run("filters", "export")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["rules"][0]["actions"], {"archive": True})


class AuditCommands(unittest.TestCase):
    def test_default_audit_path(self):
        self.assertEqual(cli.default_audit_path({"INBOX_BUTLER_AUDIT": "/a/b.jsonl"}), Path("/a/b.jsonl"))
        self.assertEqual(cli.default_audit_path({"INBOX_BUTLER_HOME": "/h"}), Path("/h/audit.jsonl"))

    def test_make_client_audits_and_counts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            args = cli.build_parser().parse_args(["--audit", f"{d}/a.jsonl", "labels"])
            client = cli._client_from(args, credentials=object())
            self.assertEqual(client.audit.path, Path(d) / "a.jsonl")
            self.assertIsNotNone(client.quota)

    def test_quota_command(self):
        import json
        import tempfile

        from inbox_butler import audit
        with tempfile.TemporaryDirectory() as d:
            log = audit.AuditLog(Path(d) / "a.jsonl")
            log.write({"phase": "done", "rule": "messages.list", "units": 5, "outcome": "ok"})
            code, out, _ = run("--audit", f"{d}/a.jsonl", "quota", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["quota"]["last_24h"]["units"], 5)
            code, out, _ = run("--audit", f"{d}/a.jsonl", "quota")
            self.assertIn("messages.list", out)


if __name__ == "__main__":
    unittest.main()
