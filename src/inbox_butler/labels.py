"""Labels: list, create, add or remove on a message or a thread (gmail.labels, gmail.modify).

Labels are resolved by id or by name (case-insensitive); an unknown name is an error, never created on the fly.
``TRASH`` and ``SPAM`` resolve like any label and are then refused by the guard: nothing leaves the inbox that way.
"""

from __future__ import annotations

from .client import GmailClient
from .errors import InboxButlerError
from .guard import API_PREFIX, FORBIDDEN_LABELS
from .mailbox import _check_id

TARGETS = {"message": "messages", "thread": "threads"}


class Labels:
    def __init__(self, client: GmailClient):
        self.client = client
        self._cache: list[dict] | None = None

    def list(self) -> list[dict]:
        self._cache = self.client.request("GET", f"{API_PREFIX}/labels").get("labels") or []
        return self._cache

    def create(self, name: str) -> dict:
        if not name.strip() or "\n" in name or "\r" in name:
            raise InboxButlerError("a label name is one non-empty line")
        lab = self.client.request("POST", f"{API_PREFIX}/labels", body={
            "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
        self._cache = None
        return lab

    def resolve(self, ref: str) -> str:
        labels = self._cache if self._cache is not None else self.list()
        if ref.upper() in FORBIDDEN_LABELS:  # system labels: resolved, then refused by the guard
            return ref.upper()
        for lab in labels:
            if lab.get("id") == ref:
                return ref
        matches = [lab["id"] for lab in labels if str(lab.get("name", "")).lower() == ref.lower()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise InboxButlerError(f"unknown label {ref!r} (create it first with `label-create`)")
        raise InboxButlerError(f"label name {ref!r} is ambiguous: use its id ({', '.join(matches)})")

    def modify(self, target: str, item_id: str, add=(), remove=()) -> dict:
        if target not in TARGETS:
            raise ValueError("target is 'message' or 'thread'")
        if not add and not remove:
            raise InboxButlerError("nothing to add or remove")
        iid = _check_id(item_id, f"{target} id")
        body = {}
        if add:
            body["addLabelIds"] = [self.resolve(r) for r in add]
        if remove:
            body["removeLabelIds"] = [self.resolve(r) for r in remove]
        return self.client.request("POST", f"{API_PREFIX}/{TARGETS[target]}/{iid}/modify", body=body)
