"""Drafts: create and update, replies, attachments. There is no send: the operator sends from Gmail.

The guard refuses ``drafts.send`` and ``messages.send`` whatever a caller tries; this module has no such method.
Messages are built with :mod:`email` (policy ``default``). Every header value is checked first for anything that
could break a line (CR, LF and the other separators ``str.splitlines`` knows, NUL), and every address is parsed:
one value, one address. Attachments: Gmail accepts up to 25 MB per message
(https://support.google.com/mail/answer/6584); the cap is checked on file sizes before anything is read (the host
is small), then on the encoded message itself, so a draft that Gmail would refuse is refused here, before any
request. OAuth token and client files are never attached.
"""

from __future__ import annotations

import base64
import fnmatch
import mimetypes
import stat
from email.message import EmailMessage
from email.policy import default as POLICY
from email.utils import getaddresses
from pathlib import Path

from .client import GmailClient
from .errors import InboxButlerError
from .guard import API_PREFIX
from .mailbox import _check_id, _header

MAX_MESSAGE_BYTES = 25 * 1024 * 1024


_BREAKS = frozenset("\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\x00")
SECRET_NAMES = ("token*.json", "credentials*.json", "client_secret*.json")


def _clean(value: str, what: str) -> str:
    if any(ch in _BREAKS for ch in value):
        raise InboxButlerError(f"{what} must be on one line (no line break or NUL)")
    return value


def _address(value: str, what: str) -> str:
    value = _clean(value, what).strip()
    pairs = getaddresses([value])
    if len(pairs) != 1 or not pairs[0][1] or "@" not in pairs[0][1] or ";" in value:
        raise InboxButlerError(f"{what}: one valid address per value, got {value!r}")
    return value


def refused_path(path: Path, refuse_under) -> bool:
    if any(fnmatch.fnmatch(path.name.lower(), pat) for pat in SECRET_NAMES):
        return True
    real = path.resolve()
    return any(real.is_relative_to(Path(d).resolve()) for d in refuse_under or [])


def build_message(to=(), cc=(), bcc=(), subject: str = "", body: str = "", attachments=(),
                  in_reply_to: str = "", references: str = "", max_bytes: int = MAX_MESSAGE_BYTES,
                  refuse_under=()) -> EmailMessage:
    msg = EmailMessage(policy=POLICY)
    for name, values in (("To", to), ("Cc", cc), ("Bcc", bcc)):
        vals = [_address(v, name) for v in values or []]
        if vals:
            msg[name] = ", ".join(vals)
    msg["Subject"] = _clean(subject or "", "Subject")
    if in_reply_to:
        msg["In-Reply-To"] = _clean(in_reply_to, "In-Reply-To")
    if references:
        msg["References"] = _clean(references, "References")
    msg.set_content(body or "")
    files = [Path(a) for a in attachments or []]
    total = 0
    for path in files:  # sizes first: nothing is read if the message cannot fit
        _clean(path.name, "attachment file name")
        if refused_path(path, refuse_under):
            raise InboxButlerError(f"refused: {path.name} is an OAuth token or client file, or in the config "
                                   "directory; it is never attached")
        try:
            st = path.stat()
        except OSError as e:
            raise InboxButlerError(f"attachment unreadable: {path}: {e.strerror or e}") from None
        if not stat.S_ISREG(st.st_mode):
            raise InboxButlerError(f"attachment is not a regular file: {path}")
        total += st.st_size
        if total * 4 // 3 > max_bytes:
            raise InboxButlerError(_too_big(max_bytes))
    for path in files:
        try:
            data = path.read_bytes()
        except OSError as e:
            raise InboxButlerError(f"attachment unreadable: {path}: {e.strerror or e}") from None
        ctype, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
    if files and len(msg.as_bytes()) > max_bytes:  # exact: base64 line breaks, headers, body
        raise InboxButlerError(_too_big(max_bytes))
    return msg


def _too_big(max_bytes: int) -> str:
    return f"message too large (limit {max_bytes // (1024 * 1024)} MB encoded, Gmail's): nothing created"


def _raw(msg: EmailMessage) -> str:
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


class Drafts:
    def _reply_context(self, message_id: str) -> dict:
        orig = self.client.request(
            "GET", f"{API_PREFIX}/messages/{_check_id(message_id, 'message id')}",
            params={"format": "metadata",
                    "metadataHeaders": ["From", "Reply-To", "Subject", "Message-ID", "References", "In-Reply-To"]})
        h = (orig.get("payload") or {}).get("headers")
        mid = _header(h, "Message-ID")
        # RFC 5322 §3.6.4: parent's References, else its In-Reply-To, then its Message-ID
        refs = " ".join(x for x in (_header(h, "References") or _header(h, "In-Reply-To"), mid) if x)
        # untrusted data: reply to the first address only, never to a list the sender chose
        sender = getaddresses([_header(h, "Reply-To") or _header(h, "From")])
        to = next((f"{n} <{a}>" if n else a for n, a in sender if a), "")
        subject = _header(h, "Subject")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}".strip()
        return {"threadId": orig.get("threadId"), "in_reply_to": mid, "references": refs, "subject": subject,
                "to": to}

    def __init__(self, client: GmailClient, refuse_under=()):
        self.client = client
        self.refuse_under = list(refuse_under)

    def _message(self, to, cc, bcc, subject, body, attachments, reply_to) -> dict:
        ctx = self._reply_context(reply_to) if reply_to else {}
        to = list(to or []) or ([ctx["to"]] if ctx.get("to") else [])
        if not to and not cc and not bcc:
            raise InboxButlerError("a draft needs at least one recipient (--to, or --reply-to a message)")
        msg = build_message(to=to, cc=cc, bcc=bcc, subject=subject if subject is not None else ctx.get("subject", ""),
                            body=body, attachments=attachments, in_reply_to=ctx.get("in_reply_to", ""),
                            references=ctx.get("references", ""), refuse_under=self.refuse_under)
        out = {"raw": _raw(msg)}
        if ctx.get("threadId"):
            out["threadId"] = ctx["threadId"]
        return out

    def create(self, to=(), cc=(), bcc=(), subject: str | None = None, body: str = "", attachments=(),
               reply_to: str | None = None) -> dict:
        message = self._message(to, cc, bcc, subject, body, attachments, reply_to)
        return self.client.request("POST", f"{API_PREFIX}/drafts", body={"message": message})

    def update(self, draft_id: str, to=(), cc=(), bcc=(), subject: str | None = None, body: str = "",
               attachments=(), reply_to: str | None = None) -> dict:
        did = _check_id(draft_id, "draft id")
        if subject is None and not reply_to:  # an update replaces the whole draft: never blank a subject silently
            raise InboxButlerError("draft-update replaces the whole draft: give --subject (or --reply-to)")
        message = self._message(to, cc, bcc, subject, body, attachments, reply_to)
        return self.client.request("PUT", f"{API_PREFIX}/drafts/{did}", body={"id": did, "message": message})

    def list(self, max_results: int = 20) -> list[dict]:
        return self.client.request("GET", f"{API_PREFIX}/drafts",
                                   params={"maxResults": max_results}).get("drafts") or []
