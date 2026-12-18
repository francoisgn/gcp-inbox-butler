"""Audit log (JSONL) and quota counter.

Every request leaves two lines: ``sent`` before it leaves the process (if that line cannot be written, the request is
refused: nothing unaudited reaches Gmail), ``done`` with its outcome. A guard refusal leaves one line. A line holds
the time, method, path (ids only: the query string is never logged), guard rule, outcome, status, attempts and quota
units, never a body, a search query or a token. The file is ``0600`` in a ``0700`` directory, rotated once.

Quota units per method: https://developers.google.com/workspace/gmail/api/reference/quota (read 2026-12-18):
``messages.get``, ``drafts.get`` 20, or 60 with format full, raw or html; ``threads.get`` 40, or 120 with format full;
Gmail's default format is full. Limit: 6,000 units per minute per user. ``labels.patch`` is not in Google's table:
counted like ``labels.update`` (5). Every attempt counts (a retry after 429 or 401 too): an upper estimate.

The counter is per process: the CLI and the MCP server do not share it, and Gmail's per-user limit also counts the
operator's other apps. It may hold a request for up to 60 s. OAuth token requests (to Google's token endpoint, not
Gmail) are not in this log.
"""

from __future__ import annotations

import collections
import contextlib
import fcntl
import itertools
import json
import os
import stat
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import InboxButlerError

PER_MINUTE_PER_USER = 6000
COSTS = {"profile": 1, "history.list": 2, "messages.list": 5, "messages.get": 20, "attachments.get": 20,
         "threads.list": 10, "threads.get": 40, "messages.untrash": 5, "threads.untrash": 10,
         "messages.modify": 5, "messages.batchModify": 50, "threads.modify": 10, "drafts.list": 5,
         "drafts.get": 20, "drafts.create": 10, "drafts.update": 15, "labels.list": 1, "labels.get": 1,
         "labels.create": 5, "labels.update": 5, "labels.patch": 5, "filters.list": 1, "filters.get": 1,
         "filters.create": 5, "filters.delete": 5}
_FULL = {"messages.get": ("full", "raw", "html"), "drafts.get": ("full", "raw", "html"), "threads.get": ("full",)}


def units(rule: str | None, params: Mapping[str, Any] | None) -> int:
    if rule is None:
        return 0
    cost = COSTS.get(rule, 5)
    if rule in _FULL and ((params or {}).get("format") or "full") in _FULL[rule]:
        cost *= 3
    return cost


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class AuditLog:
    def __init__(self, path: Path, max_bytes: int = 5 * 1024 * 1024):
        self.path, self.max_bytes = Path(path), max_bytes
        self._ids = itertools.count(1)
        self._prefix = f"{os.getpid()}-{int(time.time())}"

    def next_id(self) -> str:
        return f"{self._prefix}-{next(self._ids)}"

    def _mkdirs(self) -> None:
        missing = [p for p in (self.path.parent, *self.path.parent.parents) if not p.exists()]
        for p in reversed(missing):  # every directory created here is private, not only the last one
            with contextlib.suppress(FileExistsError):
                p.mkdir(mode=0o700)

    def write(self, event: Mapping[str, Any]) -> None:
        line = json.dumps({"ts": now_iso(), **event}, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            self._mkdirs()
            # one lock for rotation and append: the CLI and the MCP server may write at the same time
            lock = os.open(self.path.with_name(self.path.name + ".lock"),
                           os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with contextlib.suppress(FileNotFoundError):
                    st = os.lstat(self.path)
                    if stat.S_ISREG(st.st_mode) and st.st_size + len(line) > self.max_bytes:
                        os.replace(self.path, self.path.with_name(self.path.name + ".1"))
                # O_NOFOLLOW: a symlink at the path is refused, never written through
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise OSError("not a regular file")
                    os.fchmod(fd, 0o600)
                    os.write(fd, line.encode())
                finally:
                    os.close(fd)
            finally:
                os.close(lock)
        except OSError as e:
            raise InboxButlerError(f"audit log {self.path} not writable ({e.strerror or e}): request refused, "
                                   "nothing sent") from None


class QuotaCounter:
    """Per-minute budget, in process: waits instead of letting Gmail answer 429 (per-user limit)."""

    def __init__(self, per_minute: int = PER_MINUTE_PER_USER, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.per_minute, self.clock, self.sleep = per_minute, clock, sleep
        self._spent: collections.deque[tuple[float, int]] = collections.deque()

    def _trim(self, now: float) -> None:
        while self._spent and self._spent[0][0] <= now - 60:
            self._spent.popleft()

    def used_last_minute(self) -> int:
        self._trim(self.clock())
        return sum(n for _, n in self._spent)

    def take(self, n: int) -> None:
        if n > self.per_minute:
            raise InboxButlerError(f"one request costs {n} units, over the {self.per_minute} per-minute budget")
        while True:
            now = self.clock()
            self._trim(now)
            if sum(u for _, u in self._spent) + n <= self.per_minute:
                self._spent.append((now, n))
                return
            # wait until enough of the oldest spending is a minute old
            excess, freed = sum(u for _, u in self._spent) + n - self.per_minute, 0
            for ts, u in self._spent:
                freed += u
                if freed >= excess:
                    self.sleep(max(0.0, ts + 60 - now))
                    break


def summary(path: Path, now: datetime | None = None) -> dict:
    """Units and requests per guard rule over the last minute and the last 24 hours, from the audit log."""
    now = now or datetime.now(UTC)
    windows = {"last_minute": now - timedelta(minutes=1), "last_24h": now - timedelta(hours=24)}
    out = {k: {"units": 0, "requests": 0, "refused": 0, "by_rule": {}} for k in windows}
    files = [p for p in (Path(str(path) + ".1"), Path(path)) if p.is_file()]
    for p in files:
        with open(p, encoding="utf-8", errors="replace") as fh:
            for raw in fh:  # streamed: a full log is never held in memory
                try:
                    e = json.loads(raw)
                    ts = datetime.fromisoformat(e["ts"])
                    if ts.tzinfo is None or (e.get("phase") != "done" and e.get("outcome") != "refused"):
                        continue
                    n = int(e.get("units") or 0)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # one bad line never stops the count
                for name, since in windows.items():
                    if ts < since:
                        continue
                    w = out[name]
                    if e.get("outcome") == "refused":
                        w["refused"] += 1
                        continue
                    w["units"] += n
                    w["requests"] += 1
                    r = w["by_rule"].setdefault(str(e.get("rule") or "?"), {"requests": 0, "units": 0})
                    r["requests"] += 1
                    r["units"] += n
    out["limit_per_minute"] = PER_MINUTE_PER_USER
    return out
