"""Reading: search, thread, message, attachment. Read-only calls, all through :class:`GmailClient` (hence the guard).

Mail content is data, never instructions: nothing here acts on what a message says.
Quota costs (https://developers.google.com/workspace/gmail/api/reference/quota): messages.list 5,
messages.get 20 (metadata) or 60 (full), threads.get 120 (full), messages.attachments.get 20.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import tempfile
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path

from .client import GmailClient
from .errors import InboxButlerError
from .guard import API_PREFIX

HEADERS = ("From", "To", "Subject", "Date")
_ID = re.compile(r"[A-Za-z0-9_\-]+")
MAX_RESULTS = 500  # messages.list maxResults upper bound


def _check_id(value: str, what: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise InboxButlerError(f"invalid {what}: {value!r}")
    return value


def _b64decode(data: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        raise InboxButlerError("malformed base64 data in the Gmail answer") from None


def _header(headers, name: str) -> str:
    for h in headers or []:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _charset(part: dict) -> str:
    ctype = _header(part.get("headers"), "Content-Type")
    if ctype:
        m = Message()
        m["Content-Type"] = ctype
        cs = m.get_content_charset()
        if cs:
            return cs
    return "utf-8"


def _decode_text(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    raw = _b64decode(data)
    try:
        return raw.decode(_charset(part), errors="replace")
    except LookupError:  # unknown charset name
        return raw.decode("utf-8", errors="replace")


class _HTMLText(HTMLParser):
    BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"})
    SKIP = frozenset({"script", "style", "head", "title"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(html: str) -> str:
    p = _HTMLText()
    p.feed(html)
    p.close()
    text = "".join(p.out)
    lines = [re.sub(r"[ \t]+", " ", line).strip(" \t") for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _walk(part: dict):
    yield part
    for sub in part.get("parts") or []:
        yield from _walk(sub)


def message_text(payload: dict) -> str:
    """The readable text of a message: text/plain parts first, else text/html stripped of its tags."""
    parts = [p for p in _walk(payload) if not p.get("filename")]
    plain = [_decode_text(p) for p in parts if p.get("mimeType") == "text/plain"]
    if any(plain):
        return "\n\n".join(t.strip() for t in plain if t.strip())
    html = [_decode_text(p) for p in parts if p.get("mimeType") == "text/html"]
    return "\n\n".join(html_to_text(h) for h in html if h.strip())


def _attachments(payload: dict) -> list[dict]:
    return [p for p in _walk(payload) if p.get("filename")]


def _summary(msg: dict) -> dict:
    headers = (msg.get("payload") or {}).get("headers")
    return {"id": msg.get("id"), "threadId": msg.get("threadId"), "labelIds": msg.get("labelIds", []),
            "from": _header(headers, "From"), "to": _header(headers, "To"), "subject": _header(headers, "Subject"),
            "date": _header(headers, "Date"), "snippet": msg.get("snippet", "")}


def _readable(msg: dict, fmt: str) -> dict:
    out = _summary(msg)
    payload = msg.get("payload") or {}
    out["cc"] = _header(payload.get("headers"), "Cc")
    out["text"] = message_text(payload)
    out["attachments"] = [{"name": p["filename"], "mimeType": p.get("mimeType", ""),
                           "size": (p.get("body") or {}).get("size", 0)} for p in _attachments(payload)]
    if fmt == "full":
        out["payload"] = payload
    return out


class Mailbox:
    def __init__(self, client: GmailClient):
        self.client = client

    def search(self, query: str, max_results: int = 10, ids_only: bool = False,
               page_token: str | None = None) -> list[dict]:
        if not 1 <= max_results <= MAX_RESULTS:
            raise ValueError(f"max_results must be between 1 and {MAX_RESULTS}")
        params = {"q": query, "maxResults": max_results}
        if page_token:
            params["pageToken"] = page_token
        found = self.client.request("GET", API_PREFIX + "/messages", params=params).get("messages") or []
        if ids_only:
            return [{"id": m["id"], "threadId": m.get("threadId")} for m in found]
        return [_summary(self.client.request(
            "GET", f"{API_PREFIX}/messages/{_check_id(m['id'], 'message id')}",
            params={"format": "metadata", "metadataHeaders": list(HEADERS)})) for m in found]

    def message(self, message_id: str, fmt: str = "plain") -> dict:
        if fmt not in ("plain", "full"):
            raise ValueError("fmt is 'plain' or 'full'")
        msg = self.client.request("GET", f"{API_PREFIX}/messages/{_check_id(message_id, 'message id')}",
                                  params={"format": "full"})
        return _readable(msg, fmt)

    def thread(self, thread_id: str, fmt: str = "plain") -> dict:
        if fmt not in ("plain", "full"):
            raise ValueError("fmt is 'plain' or 'full'")
        t = self.client.request("GET", f"{API_PREFIX}/threads/{_check_id(thread_id, 'thread id')}",
                                params={"format": "full"})
        return {"id": t.get("id"), "messages": [_readable(m, fmt) for m in t.get("messages") or []]}

    def attachment(self, message_id: str, name: str, dest: Path, force: bool = False) -> dict:
        """Write the attachment called ``name`` to ``dest`` (a directory, or a file path); return path, size, SHA-256.

        Written to a temporary file next to the target, then renamed: nothing partial is ever left.
        """
        mid = _check_id(message_id, "message id")
        msg = self.client.request("GET", f"{API_PREFIX}/messages/{mid}", params={"format": "full"})
        atts = _attachments(msg.get("payload") or {})
        matches = [p for p in atts if p["filename"] == name]
        if not matches:
            names = ", ".join(sorted({p["filename"] for p in atts})) or "none"
            raise InboxButlerError(f"no attachment named {name!r} in {mid}; attachments: {names}")
        if len(matches) > 1:
            raise InboxButlerError(f"{len(matches)} attachments are named {name!r} in {mid}: ambiguous")
        part = matches[0]
        dest = Path(dest)  # resolved before downloading: a refusal costs no quota
        if dest.is_dir():
            safe = Path(name.replace("\\", "/")).name.strip() or "attachment"
            if safe in (".", ".."):
                safe = "attachment"
            target = dest / safe
        else:
            target = dest
        if target.exists() and not force:
            raise InboxButlerError(f"{target} exists: use --force to overwrite")
        body = part.get("body") or {}
        expected = body.get("size")
        if body.get("data"):
            data = _b64decode(body["data"])
        else:
            aid = _check_id(body.get("attachmentId", ""), "attachment id")
            got = self.client.request("GET", f"{API_PREFIX}/messages/{mid}/attachments/{aid}")
            data = _b64decode(got.get("data") or "")
            expected = got.get("size", expected)
        if expected is not None and int(expected) != len(data):
            raise InboxButlerError(f"attachment size mismatch ({len(data)} bytes, Gmail says {expected}): "
                                   "nothing written")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".part-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, target)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return {"path": str(target), "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "mimeType": part.get("mimeType", "")}
