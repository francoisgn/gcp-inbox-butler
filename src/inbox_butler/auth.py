"""OAuth 2.0 for an installed (desktop) app, with PKCE, on the operator's own Google Cloud client.

Reference: Google, "OAuth 2.0 for iOS & Desktop Apps"
(https://developers.google.com/identity/protocols/oauth2/native-app): loopback redirect ``http://127.0.0.1:<port>``,
PKCE with S256, ``state`` checked, refresh with ``grant_type=refresh_token``. The out-of-band "copy this code"
page is gone (https://developers.google.com/identity/protocols/oauth2/resources/oob-migration): on a headless host,
the operator opens the URL on any machine and pastes the address the browser lands on, which carries the code.

The token file is created ``0600``, outside any git work tree; nothing here prints or logs a token.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import socket
import stat
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .errors import AuthError, ConfigError

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
_G = "https://www.googleapis.com/auth/"
SCOPES: tuple[str, ...] = (
    _G + "gmail.readonly",
    _G + "gmail.compose",  # drafts (never sent: the guard refuses drafts.send and messages.send)
    _G + "gmail.modify",  # labels on messages and threads (never TRASH or SPAM: the guard)
    _G + "gmail.labels",
    _G + "gmail.settings.basic",  # filters
)
# Full access, including permanent deletion: never asked, refused if ever granted.
FORBIDDEN_SCOPES = frozenset({"https://mail.google.com/"})
RERUN = "run `inbox-butler auth` again"

Now = Callable[[], float]


@dataclass(frozen=True)
class ClientConfig:
    client_id: str
    client_secret: str
    auth_uri: str = AUTH_URI
    token_uri: str = TOKEN_URI

    def __repr__(self) -> str:  # never show the secret
        return f"ClientConfig(client_id={self.client_id!r})"


@dataclass(frozen=True)
class Token:
    access_token: str
    refresh_token: str
    expiry: float  # epoch seconds
    scope: str = ""
    token_type: str = "Bearer"

    def __repr__(self) -> str:
        return f"Token(expiry={self.expiry!r}, scope={self.scope!r})"

    def to_dict(self) -> dict:
        return {"access_token": self.access_token, "refresh_token": self.refresh_token, "expiry": self.expiry,
                "scope": self.scope, "token_type": self.token_type}

    @classmethod
    def from_dict(cls, d: dict) -> Token:
        # Tolerant decoding: unknown fields ignored, missing optional fields defaulted.
        return cls(str(d.get("access_token") or ""), str(d.get("refresh_token") or ""),
                   float(d.get("expiry") or 0.0), str(d.get("scope") or ""), str(d.get("token_type") or "Bearer"))


def load_client(path: Path) -> ClientConfig:
    """Read the OAuth client JSON downloaded from Google Cloud (type "Desktop app")."""
    try:
        data = json.loads(Path(path).read_text())
    except FileNotFoundError:
        raise ConfigError(f"OAuth client file not found: {path} (Google Cloud console → Credentials → "
                          "Create OAuth client ID → Desktop app → Download JSON)") from None
    except (OSError, ValueError) as e:
        raise ConfigError(f"OAuth client file unreadable: {path}: {e.__class__.__name__}") from None
    inst = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(inst, dict):
        raise ConfigError(f"{path} is not a Desktop app OAuth client (expected an \"installed\" section)")
    cid, sec = inst.get("client_id"), inst.get("client_secret")
    if not cid or not sec:
        raise ConfigError(f"{path}: client_id or client_secret missing")
    return ClientConfig(cid, sec, inst.get("auth_uri") or AUTH_URI, inst.get("token_uri") or TOKEN_URI)


def check_granted_scopes(granted: str) -> None:
    got = set(granted.split())
    bad = got & FORBIDDEN_SCOPES
    if bad:
        raise AuthError(f"refused: full mailbox access was granted ({', '.join(sorted(bad))}); "
                        f"revoke it in your Google account and {RERUN}")
    missing = [s for s in SCOPES if s not in got]
    if missing:
        names = ", ".join(s.removeprefix(_G) for s in missing)
        raise AuthError(f"scopes not granted: {names}; tick every box on the consent screen and {RERUN}")


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorization_url(client: ClientConfig, redirect_uri: str, state: str, challenge: str) -> str:
    q = {
        "client_id": client.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",  # a refresh token
        "prompt": "consent",  # ask again, so a refresh token is always returned
    }
    return client.auth_uri + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


def parse_redirect(text: str, expected_state: str) -> str:
    """Return the authorization code from a redirect URL or its query string (pasted or received)."""
    text = text.strip()
    query = urllib.parse.urlsplit(text).query if "://" in text else text.lstrip("/?")
    params = dict(urllib.parse.parse_qsl(query))
    if not secrets.compare_digest(params.get("state", ""), expected_state):
        raise AuthError(f"the redirect does not belong to this authorisation (state mismatch); {RERUN}")
    if "error" in params:
        raise AuthError(f"authorisation refused: {params['error']}")
    code = params.get("code")
    if not code:
        raise AuthError("no authorization code in the redirect address")
    return code


def _token_request(client: ClientConfig, form: dict, transport, what: str) -> dict:
    body = urllib.parse.urlencode(form).encode()
    resp = transport("POST", client.token_uri, {"Content-Type": "application/x-www-form-urlencoded"}, body)
    try:
        data = json.loads(resp.body or b"{}")
    except ValueError:
        data = {}
    if resp.status != 200:
        err = data.get("error", f"HTTP {resp.status}") if isinstance(data, dict) else f"HTTP {resp.status}"
        if err == "invalid_grant":
            raise AuthError(f"{what}: the authorisation expired or was revoked; {RERUN}")
        raise AuthError(f"{what} failed: {err}")
    if not isinstance(data, dict) or not data.get("access_token"):
        raise AuthError(f"{what}: no access token in the answer")
    return data


def exchange_code(client: ClientConfig, code: str, verifier: str, redirect_uri: str, transport,
                  now: Now = time.time) -> Token:
    data = _token_request(client, {"code": code, "client_id": client.client_id,
                                   "client_secret": client.client_secret, "redirect_uri": redirect_uri,
                                   "grant_type": "authorization_code", "code_verifier": verifier},
                          transport, "code exchange")
    check_granted_scopes(data.get("scope", ""))
    if not data.get("refresh_token"):
        raise AuthError(f"Google returned no refresh token; {RERUN}")
    return Token(data["access_token"], data["refresh_token"], now() + float(data.get("expires_in", 0)),
                 data.get("scope", ""), data.get("token_type", "Bearer"))


def refresh(client: ClientConfig, token: Token, transport, now: Now = time.time) -> Token:
    """One refresh request, never retried: an expired or revoked grant needs the operator."""
    if not token.refresh_token:
        raise AuthError(f"no refresh token stored; {RERUN}")
    data = _token_request(client, {"client_id": client.client_id, "client_secret": client.client_secret,
                                   "refresh_token": token.refresh_token, "grant_type": "refresh_token"},
                          transport, "token refresh")
    scope = data.get("scope") or token.scope
    check_granted_scopes(scope)
    return Token(data["access_token"], data.get("refresh_token") or token.refresh_token,
                 now() + float(data.get("expires_in", 0)), scope, data.get("token_type", "Bearer"))


def _inside_git_work_tree(path: Path) -> bool:
    for parent in path.resolve().parents:
        if (parent / ".git").exists():
            return True
    return False


class TokenStore:
    """The token file: ``0600``, written atomically, never inside a git work tree."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def save(self, token: Token) -> None:
        if _inside_git_work_tree(self.path):
            raise ConfigError(f"refused: {self.path} is inside a git work tree; keep the token outside any repository")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(prefix=".token-", dir=self.path.parent)  # created 0600
        try:
            with os.fdopen(fd, "w") as f:
                os.fchmod(f.fileno(), 0o600)
                json.dump(token.to_dict(), f)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def load(self) -> Token:
        try:
            f = open(self.path, encoding="utf-8")  # noqa: SIM115 (closed by the with below)
        except FileNotFoundError:
            raise AuthError(f"no token at {self.path}: {RERUN.replace('again', 'once')}") from None
        with f:
            mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)  # the file actually read, no stat-then-open window
            if mode & 0o077:
                raise ConfigError(f"refused: {self.path} is readable by others (mode {mode:o}); chmod 600 it")
            try:
                data = json.load(f)
                if not isinstance(data, dict):
                    raise TypeError("not an object")
                return Token.from_dict(data)
            except (OSError, ValueError, TypeError):
                raise ConfigError(f"token file unreadable: {self.path}; {RERUN}") from None


class Credentials:
    """Access tokens for the client: refreshed a minute before expiry, saved back to the store."""

    MARGIN = 60.0

    def __init__(self, client: ClientConfig, store: TokenStore, transport, now: Now = time.time):
        self.client, self.store, self.transport, self.now = client, store, transport, now
        self._token: Token | None = None

    def access_token(self) -> str:
        tok = self._token or self.store.load()
        if not tok.access_token or tok.expiry - self.MARGIN <= self.now():
            tok = self._refresh(tok)
        self._token = tok
        return tok.access_token

    def force_refresh(self) -> str:
        self._token = self._refresh(self._token or self.store.load())
        return self._token.access_token

    def _refresh(self, tok: Token) -> Token:
        new = refresh(self.client, tok, self.transport, self.now)
        self.store.save(new)
        return new


class LoopbackReceiver:
    """A one-shot listener on 127.0.0.1 for the OAuth redirect, alive only during ``inbox-butler auth``."""

    def __init__(self, port: int = 0):
        self._query: str | None = None
        self._got = threading.Event()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                # Only the first request carrying OAuth parameters counts; the favicon and anything later get a 404.
                query = urllib.parse.urlsplit(self.path).query
                params = urllib.parse.parse_qs(query)
                if outer._got.is_set() or not ({"code", "state", "error"} & params.keys()):
                    self.send_error(404)
                    return
                outer._query = query
                outer._got.set()
                body = b"inbox-butler: authorisation received, you can close this tab.\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # the query holds the code: never logged
                pass

        self._server = http.server.HTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def wait(self, timeout: float) -> str | None:
        return self._query if self._got.wait(timeout) else None


def free_loopback_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
