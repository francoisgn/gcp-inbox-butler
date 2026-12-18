"""Drafts: create and update, replies, attachments. There is no send: the operator sends from Gmail.

The guard refuses ``drafts.send`` and ``messages.send`` whatever a caller tries; this module has no such method.
Messages are built with :mod:`email` (policy ``default``), and every header value is checked for CR/LF first.
Attachments: Gmail accepts up to 25 MB per message (https://support.google.com/mail/answer/6584); the cap below
applies to the encoded message, so a draft that Gmail would refuse is refused here, before any request.
"""

from __future__ import annotations

import base64
import mimetypes
from email.message import EmailMessage
from email.policy import default as POLICY
from pathlib import Path

from .client import GmailClient
from .errors import InboxButlerError
from .guard import API_PREFIX
from .mailbox import _check_id, _header

MAX_MESSAGE_BYTES = 25 * 1024 * 1024


def _clean(value: str, what: str) -> str:
    if "\r" in value or "\n" in value:
        raise InboxButlerError(f"{what} must be on one line (no CR or LF)")
    return value


def build_message(to=(), cc=(), bcc=(), subject: str = "", body: str = "", attachments=(),
                  in_reply_to: str = "", references: str = "", max_bytes: int = MAX_MESSAGE_BYTES) -> EmailMessage:
    msg = EmailMessage(policy=POLICY)
    for name, values in (("To", to), ("Cc", cc), ("Bcc", bcc)):
        vals = [_clean(v, name) for v in values or [] if v]
        if vals:
            msg[name] = ", ".join(vals)
    msg["Subject"] = _clean(subject or "", "Subject")
    if in_reply_to:
        msg["In-Reply-To"] = _clean(in_reply_to, "In-Reply-To")
    if references:
        msg["References"] = _clean(references, "References")
    msg.set_content(body or "")
    total = 0
    for path in attachments or []:
        path = Path(path)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise InboxButlerError(f"attachment unreadable: {path}: {e.strerror or e}") from None
        total += len(data)
        if total * 4 // 3 > max_bytes:  # base64 grows the data by a third
            raise InboxButlerError(f"attachments too large for one message (limit {max_bytes // (1024 * 1024)} MB "
                                   "encoded): nothing created")
        ctype, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=_clean(path.name, "file name"))
    return msg


def _raw(msg: EmailMessage) -> str:
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


class Drafts:
    def __init__(self, client: GmailClient):
        self.client = client

    def _reply_context(self, message_id: str) -> dict:
        orig = self.client.request(
            "GET", f"{API_PREFIX}/messages/{_check_id(message_id, 'message id')}",
            params={"format": "metadata",
                    "metadataHeaders": ["From", "Reply-To", "Subject", "Message-ID", "References"]})
        h = (orig.get("payload") or {}).get("headers")
        mid = _header(h, "Message-ID")
        refs = " ".join(x for x in (_header(h, "References"), mid) if x)
        subject = _header(h, "Subject")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}".strip()
        return {"threadId": orig.get("threadId"), "in_reply_to": mid, "references": refs, "subject": subject,
                "to": _header(h, "Reply-To") or _header(h, "From")}

    def _message(self, to, cc, bcc, subject, body, attachments, reply_to) -> dict:
        ctx = self._reply_context(reply_to) if reply_to else {}
        to = list(to or []) or ([ctx["to"]] if ctx.get("to") else [])
        if not to and not cc and not bcc:
            raise InboxButlerError("a draft needs at least one recipient (--to, or --reply-to a message)")
        msg = build_message(to=to, cc=cc, bcc=bcc, subject=subject if subject is not None else ctx.get("subject", ""),
                            body=body, attachments=attachments, in_reply_to=ctx.get("in_reply_to", ""),
                            references=ctx.get("references", ""))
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
        message = self._message(to, cc, bcc, subject, body, attachments, reply_to)
        return self.client.request("PUT", f"{API_PREFIX}/drafts/{did}", body={"id": did, "message": message})

    def list(self, max_results: int = 20) -> list[dict]:
        return self.client.request("GET", f"{API_PREFIX}/drafts",
                                   params={"maxResults": max_results}).get("drafts") or []
