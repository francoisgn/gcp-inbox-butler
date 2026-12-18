import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from fakes import FakeTransport, json_response

from inbox_butler import auth
from inbox_butler.auth import SCOPES, ClientConfig, Credentials, LoopbackReceiver, Token, TokenStore
from inbox_butler.errors import AuthError, ConfigError

CLIENT = ClientConfig(client_id="123.apps.googleusercontent.com", client_secret="not-a-secret")
GRANTED = " ".join(SCOPES)


def tmpdir():
    d = tempfile.TemporaryDirectory()
    return d, Path(d.name)


class Scopes(unittest.TestCase):
    def test_exact_scopes(self):
        self.assertEqual(set(SCOPES), {
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.labels",
            "https://www.googleapis.com/auth/gmail.settings.basic",
        })
        self.assertNotIn("https://mail.google.com/", SCOPES)

    def test_full_access_scope_refused(self):
        with self.assertRaises(AuthError):
            auth.check_granted_scopes(GRANTED + " https://mail.google.com/")

    def test_missing_scope_refused(self):
        with self.assertRaises(AuthError) as ctx:
            auth.check_granted_scopes(" ".join(SCOPES[:-1]))
        self.assertIn("gmail.settings.basic", str(ctx.exception))


class Client(unittest.TestCase):
    def test_load_installed_client(self):
        d, root = tmpdir()
        with d:
            p = root / "credentials.json"
            p.write_text(json.dumps({"installed": {"client_id": "abc", "client_secret": "s",
                                                   "token_uri": "https://oauth2.googleapis.com/token"}}))
            c = auth.load_client(p)
            self.assertEqual((c.client_id, c.client_secret), ("abc", "s"))

    def test_web_client_refused(self):
        d, root = tmpdir()
        with d:
            p = root / "credentials.json"
            p.write_text(json.dumps({"web": {"client_id": "abc", "client_secret": "s"}}))
            with self.assertRaises(ConfigError) as ctx:
                auth.load_client(p)
            self.assertIn("Desktop app", str(ctx.exception))

    def test_missing_client_file(self):
        with self.assertRaises(ConfigError):
            auth.load_client(Path("/nonexistent/credentials.json"))


class Flow(unittest.TestCase):
    def test_pkce_s256(self):
        verifier, challenge = auth.make_pkce()
        self.assertGreaterEqual(len(verifier), 43)
        import base64
        import hashlib
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(challenge, expected)

    def test_authorization_url(self):
        url = auth.authorization_url(CLIENT, "http://127.0.0.1:8765", state="st", challenge="ch")
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.assertEqual(f"{u.scheme}://{u.netloc}{u.path}", "https://accounts.google.com/o/oauth2/v2/auth")
        self.assertEqual(q["client_id"], CLIENT.client_id)
        self.assertEqual(q["redirect_uri"], "http://127.0.0.1:8765")
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["scope"].split(), list(SCOPES))
        self.assertEqual((q["code_challenge"], q["code_challenge_method"]), ("ch", "S256"))
        self.assertEqual((q["state"], q["access_type"]), ("st", "offline"))

    def test_parse_pasted_redirect(self):
        self.assertEqual(auth.parse_redirect("http://127.0.0.1:8765/?state=st&code=4/abc&scope=x", "st"), "4/abc")
        self.assertEqual(auth.parse_redirect("  ?code=4/abc&state=st \n", "st"), "4/abc")

    def test_parse_redirect_wrong_state(self):
        with self.assertRaises(AuthError):
            auth.parse_redirect("http://127.0.0.1:8765/?state=other&code=4/abc", "st")

    def test_parse_redirect_denied(self):
        with self.assertRaises(AuthError) as ctx:
            auth.parse_redirect("http://127.0.0.1:8765/?error=access_denied&state=st", "st")
        self.assertIn("access_denied", str(ctx.exception))

    def test_exchange_code(self):
        t = FakeTransport(json_response(200, {"access_token": "ya29.a", "refresh_token": "1//r",
                                              "expires_in": 3599, "scope": GRANTED, "token_type": "Bearer"}))
        tok = auth.exchange_code(CLIENT, "4/abc", "verifier", "http://127.0.0.1:8765", t, now=lambda: 1000.0)
        self.assertEqual((tok.access_token, tok.refresh_token, tok.expiry), ("ya29.a", "1//r", 4599.0))
        call = t.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", "https://oauth2.googleapis.com/token"))
        form = dict(urllib.parse.parse_qsl(call["body"].decode()))
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["code_verifier"], "verifier")
        self.assertEqual(form["redirect_uri"], "http://127.0.0.1:8765")

    def test_exchange_without_refresh_token_refused(self):
        t = FakeTransport(json_response(200, {"access_token": "ya29.a", "expires_in": 3599, "scope": GRANTED}))
        with self.assertRaises(AuthError):
            auth.exchange_code(CLIENT, "4/abc", "v", "http://127.0.0.1:1", t)

    def test_exchange_with_full_access_refused(self):
        t = FakeTransport(json_response(200, {"access_token": "ya29.a", "refresh_token": "1//r", "expires_in": 1,
                                              "scope": GRANTED + " https://mail.google.com/"}))
        with self.assertRaises(AuthError):
            auth.exchange_code(CLIENT, "4/abc", "v", "http://127.0.0.1:1", t)

    def test_loopback_receiver(self):
        r = LoopbackReceiver()
        with r:
            self.assertTrue(r.redirect_uri.startswith("http://127.0.0.1:"))
            th = threading.Thread(target=lambda: urllib.request.urlopen(r.redirect_uri + "/?code=4/x&state=s",
                                                                       timeout=5).read())
            th.start()
            query = r.wait(timeout=5)
            th.join()
        self.assertEqual(auth.parse_redirect(query, "s"), "4/x")

    def test_loopback_ignores_later_requests(self):
        with LoopbackReceiver() as r:
            urllib.request.urlopen(r.redirect_uri + "/?code=4/x&state=s", timeout=5).read()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(r.redirect_uri + "/favicon.ico", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            self.assertEqual(auth.parse_redirect(r.wait(timeout=1), "s"), "4/x")

    def test_loopback_ignores_request_without_oauth_params(self):
        with LoopbackReceiver() as r:
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(r.redirect_uri + "/favicon.ico", timeout=5)
            self.assertIsNone(r.wait(timeout=0.2))

    def test_loopback_timeout(self):
        with LoopbackReceiver() as r:
            self.assertIsNone(r.wait(timeout=0.2))


class Refresh(unittest.TestCase):
    def test_refresh_keeps_refresh_token(self):
        t = FakeTransport(json_response(200, {"access_token": "ya29.b", "expires_in": 100, "scope": GRANTED}))
        old = Token("ya29.a", "1//r", 0.0, GRANTED)
        new = auth.refresh(CLIENT, old, t, now=lambda: 50.0)
        self.assertEqual((new.access_token, new.refresh_token, new.expiry), ("ya29.b", "1//r", 150.0))
        form = dict(urllib.parse.parse_qsl(t.calls[0]["body"].decode()))
        self.assertEqual((form["grant_type"], form["refresh_token"]), ("refresh_token", "1//r"))

    def test_revoked_token_clear_error_no_retry(self):
        t = FakeTransport(json_response(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
        with self.assertRaises(AuthError) as ctx:
            auth.refresh(CLIENT, Token("ya29.a", "1//secret-refresh", 0.0, GRANTED), t)
        self.assertEqual(len(t.calls), 1)
        msg = str(ctx.exception)
        self.assertIn("inbox-butler auth", msg)
        self.assertNotIn("1//secret-refresh", msg)


class Store(unittest.TestCase):
    def test_save_0600_and_load(self):
        d, root = tmpdir()
        with d:
            s = TokenStore(root / "cfg" / "token.json")
            s.save(Token("ya29.a", "1//r", 10.0, GRANTED))
            mode = stat.S_IMODE(os.stat(s.path).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(s.load().refresh_token, "1//r")

    def test_loose_permissions_refused(self):
        d, root = tmpdir()
        with d:
            s = TokenStore(root / "token.json")
            s.save(Token("ya29.a", "1//r", 10.0, GRANTED))
            os.chmod(s.path, 0o644)
            with self.assertRaises(ConfigError):
                s.load()

    def test_inside_git_work_tree_refused(self):
        d, root = tmpdir()
        with d:
            (root / "repo" / ".git").mkdir(parents=True)
            with self.assertRaises(ConfigError):
                TokenStore(root / "repo" / "sub" / "token.json").save(Token("a", "r", 0.0, GRANTED))
            self.assertFalse((root / "repo" / "sub" / "token.json").exists())

    def test_missing_token_says_run_auth(self):
        d, root = tmpdir()
        with d:
            with self.assertRaises(AuthError) as ctx:
                TokenStore(root / "token.json").load()
            self.assertIn("inbox-butler auth", str(ctx.exception))

    def test_corrupt_token_file_is_config_error(self):
        d, root = tmpdir()
        with d:
            for content in ('{"access_token": "a", "refresh_token": "r", "expiry": "abc"}', "[1, 2]", "not json"):
                p = root / "token.json"
                p.write_text(content)
                os.chmod(p, 0o600)
                with self.assertRaises((ConfigError, AuthError), msg=content):
                    TokenStore(p).load()

    def test_tolerant_decoding(self):
        d, root = tmpdir()
        with d:
            p = root / "token.json"
            p.write_text(json.dumps({"access_token": "a", "refresh_token": "r", "future_field": 1}))
            os.chmod(p, 0o600)
            tok = TokenStore(p).load()
            self.assertEqual((tok.refresh_token, tok.expiry), ("r", 0.0))


class Creds(unittest.TestCase):
    def test_refreshes_when_expired_and_saves(self):
        d, root = tmpdir()
        with d:
            store = TokenStore(root / "token.json")
            store.save(Token("ya29.old", "1//r", 100.0, GRANTED))
            t = FakeTransport(json_response(200, {"access_token": "ya29.new", "expires_in": 3600, "scope": GRANTED}))
            c = Credentials(CLIENT, store, t, now=lambda: 90.0)
            self.assertEqual(c.access_token(), "ya29.new")
            self.assertEqual(store.load().access_token, "ya29.new")

    def test_valid_token_not_refreshed(self):
        d, root = tmpdir()
        with d:
            store = TokenStore(root / "token.json")
            store.save(Token("ya29.ok", "1//r", 10_000.0, GRANTED))
            c = Credentials(CLIENT, store, FakeTransport(), now=lambda: 0.0)
            self.assertEqual(c.access_token(), "ya29.ok")


if __name__ == "__main__":
    unittest.main()
