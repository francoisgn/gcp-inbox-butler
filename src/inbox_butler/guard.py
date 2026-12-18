"""Endpoint allowlist for the Gmail API.

Every request the toolkit makes goes through :func:`check`. Anything not
explicitly allowed is refused, so a new or crafted call cannot send, forward,
trash or delete mail. The rules are enforced here, in the library, so they
hold for the CLI, the MCP server and any other caller.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

API_PREFIX = "/gmail/v1/users/me"

# System labels that would move mail out of view or towards deletion.
FORBIDDEN_LABELS = frozenset({"TRASH", "SPAM"})

# Filter actions that would make mail leave the mailbox or disappear.
FORBIDDEN_FILTER_ACTIONS = frozenset({"forward"})


class GuardError(PermissionError):
    """Raised when a request is refused by the allowlist."""


BodyCheck = Callable[[Mapping[str, Any]], None]


def _labels_ok(body: Mapping[str, Any]) -> None:
    added = set(body.get("addLabelIds") or [])
    bad = added & FORBIDDEN_LABELS
    if bad:
        raise GuardError(f"adding label(s) {sorted(bad)} is refused: mail is never trashed or marked as spam")


def _filter_ok(body: Mapping[str, Any]) -> None:
    action = body.get("action") or {}
    for key in FORBIDDEN_FILTER_ACTIONS:
        if action.get(key):
            raise GuardError(f"filter action '{key}' is refused: nothing leaves the mailbox")
    _labels_ok(action)


@dataclass(frozen=True)
class Rule:
    method: str
    pattern: re.Pattern[str]
    body_check: BodyCheck | None = None
    name: str = ""


_ID = r"[A-Za-z0-9_\-]+"


def _r(method: str, path: str, name: str, body_check: BodyCheck | None = None) -> Rule:
    return Rule(method, re.compile(rf"{re.escape(API_PREFIX)}{path}"), body_check, name)


RULES: tuple[Rule, ...] = (
    # Profile and history (read)
    _r("GET", r"/profile", "profile"),
    _r("GET", r"/history", "history.list"),
    # Messages and threads (read)
    _r("GET", r"/messages", "messages.list"),
    _r("GET", rf"/messages/{_ID}", "messages.get"),
    _r("GET", rf"/messages/{_ID}/attachments/{_ID}", "attachments.get"),
    _r("GET", r"/threads", "threads.list"),
    _r("GET", rf"/threads/{_ID}", "threads.get"),
    # Labels on messages and threads (gmail.modify), never TRASH or SPAM
    _r("POST", rf"/messages/{_ID}/modify", "messages.modify", _labels_ok),
    _r("POST", r"/messages/batchModify", "messages.batchModify", _labels_ok),
    _r("POST", rf"/threads/{_ID}/modify", "threads.modify", _labels_ok),
    # Restoring is harmless and undoes a manual mistake
    _r("POST", rf"/messages/{_ID}/untrash", "messages.untrash"),
    _r("POST", rf"/threads/{_ID}/untrash", "threads.untrash"),
    # Drafts: create, read, update; never send
    _r("GET", r"/drafts", "drafts.list"),
    _r("GET", rf"/drafts/{_ID}", "drafts.get"),
    _r("POST", r"/drafts", "drafts.create"),
    _r("PUT", rf"/drafts/{_ID}", "drafts.update"),
    # Label definitions (deleting a label never deletes mail, but stays out of v0)
    _r("GET", r"/labels", "labels.list"),
    _r("GET", rf"/labels/{_ID}", "labels.get"),
    _r("POST", r"/labels", "labels.create"),
    _r("PUT", rf"/labels/{_ID}", "labels.update"),
    _r("PATCH", rf"/labels/{_ID}", "labels.patch"),
    # Filters as code: replace = delete + create; actions are checked
    _r("GET", r"/settings/filters", "filters.list"),
    _r("GET", rf"/settings/filters/{_ID}", "filters.get"),
    _r("POST", r"/settings/filters", "filters.create", _filter_ok),
    _r("DELETE", rf"/settings/filters/{_ID}", "filters.delete"),
)


def normalize(path: str) -> str:
    """The path that is checked, and the only one a client may send: no query string, no trailing slash."""
    return path.split("?", 1)[0].rstrip("/")


def check(method: str, path: str, body: Mapping[str, Any] | None = None) -> Rule:
    """Return the matching rule, or raise :class:`GuardError`.

    ``path`` is the URL path without query string, e.g.
    ``/gmail/v1/users/me/messages/abc``.
    """
    method = method.upper()
    path = normalize(path)
    for rule in RULES:
        if rule.method == method and rule.pattern.fullmatch(path):
            if rule.body_check is not None:
                rule.body_check(body or {})
            return rule
    raise GuardError(f"{method} {path} is not in the allowlist")
