"""Filters as code: gmailctl's ``v1alpha3`` configuration, compiled the way gmailctl compiles it.

The configuration is the JSON form of a gmailctl config (what ``jsonnet config.jsonnet`` prints), so a mailbox
managed by gmailctl shows an empty ``diff`` here. The parser, simplifier, criteria generation, size split, API
mapping and test evaluator are a Python port of gmailctl (https://github.com/mbrt/gmailctl at commit
d3be5e4b01b6784c9110a05df68261a441acae16, ``internal/engine/{parser,filter,export/api,cfgtest}``), MIT licence,
Copyright (c) 2017 Michele Bertasi: see THIRD_PARTY_NOTICES.md.

What this project refuses, on top of gmailctl: ``delete``, ``forward`` and ``markSpam: true`` in a rule (a filter
never moves mail out of the mailbox); a label is never deleted; ``apply`` needs the id of a diff already shown, and
recomputes it. Gmail has no filter update: a change is a create plus a delete, creates first.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .client import GmailClient
from .errors import ApiError, ConfigError, InboxButlerError
from .guard import API_PREFIX

VERSION = "v1alpha3"
SIZE_LIMIT = 20  # gmailctl filter/convert.go defaultSizeLimit
CATEGORIES = {"personal", "social", "updates", "forums", "promotions", "purchases"}
REFUSED_ACTIONS = ("delete", "forward")

# --- configuration --------------------------------------------------------------------------------------------

_FILTER_FUNCS = ("from", "to", "cc", "bcc", "replyto", "deliveredto", "subject", "list", "has", "query")
_FILTER_KEYS = {"and", "or", "not", "isEscaped", *_FILTER_FUNCS}
_ACTION_KEYS = {"archive", "delete", "markRead", "star", "markSpam", "markImportant", "category", "labels",
                "forward"}
_MESSAGE_KEYS = {"from", "to", "cc", "bcc", "replyto", "deliveredto", "lists", "subject", "body"}
_TOP_KEYS = {"version", "author", "labels", "rules", "tests"}


def _strict(obj: Any, keys: set[str], where: str) -> dict:
    if not isinstance(obj, dict):
        raise ConfigError(f"{where}: an object is expected")
    unknown = set(obj) - keys
    if unknown:
        raise ConfigError(f"{where}: unknown field(s) {sorted(unknown)}")
    return obj


def _check_filter(node: Any, where: str) -> None:
    _strict(node, _FILTER_KEYS, where)
    for k in ("and", "or"):
        for i, child in enumerate(node.get(k) or []):
            _check_filter(child, f"{where}.{k}[{i}]")
    if node.get("not") is not None:
        _check_filter(node["not"], f"{where}.not")
    for k in _FILTER_FUNCS:
        if k in node and not isinstance(node[k], str):
            raise ConfigError(f"{where}.{k}: a string is expected")


def _check_actions(actions: Any, where: str) -> list[str]:
    _strict(actions, _ACTION_KEYS, where)
    refused = [k for k in REFUSED_ACTIONS if actions.get(k)]
    if actions.get("markSpam") is True:
        refused.append("markSpam")
    cat = actions.get("category")
    if cat and cat not in CATEGORIES:
        raise ConfigError(f"{where}.category: {cat!r} is not one of {sorted(CATEGORIES)}")
    labels = actions.get("labels") or []
    if not isinstance(labels, list) or not all(isinstance(x, str) and x for x in labels):
        raise ConfigError(f"{where}.labels: a list of label names is expected")
    return refused


def validate(config: Any, drop_refused: bool = False) -> tuple[dict, list[str]]:
    """Check a v1alpha3 config strictly. Returns (config, notes). Refused actions raise, or are dropped on request."""
    _strict(config, _TOP_KEYS, "config")
    if config.get("version") != VERSION:
        raise ConfigError(f"config.version must be {VERSION!r} (gmailctl's format), got {config.get('version')!r}")
    for i, lab in enumerate(config.get("labels") or []):
        _strict(lab, {"name", "color"}, f"labels[{i}]")
        if not isinstance(lab.get("name"), str) or not lab["name"]:
            raise ConfigError(f"labels[{i}].name: a label name is expected")
    rules, notes, kept = config.get("rules"), [], []
    if not isinstance(rules, list):
        raise ConfigError("config.rules: a list is expected")
    for i, rule in enumerate(rules):
        _strict(rule, {"filter", "actions"}, f"rules[{i}]")
        _check_filter(rule.get("filter"), f"rules[{i}].filter")
        refused = _check_actions(rule.get("actions"), f"rules[{i}].actions")
        if refused and not drop_refused:
            raise ConfigError(f"rules[{i}]: action(s) {refused} refused: a filter never forwards, trashes or marks "
                              "as spam (import with --drop-refused to leave these rules out, listed)")
        if refused:
            notes.append(f"rules[{i}] dropped (refused action(s) {refused}): {json.dumps(rule['filter'])}")
            continue
        kept.append(rule)
    for i, test in enumerate(config.get("tests") or []):
        _strict(test, {"name", "messages", "actions"}, f"tests[{i}]")
        for j, msg in enumerate(test.get("messages") or []):
            _strict(msg, _MESSAGE_KEYS, f"tests[{i}].messages[{j}]")
        _check_actions(test.get("actions") or {}, f"tests[{i}].actions")
    out = {**config, "rules": kept}
    return out, notes


def load(path: Path, drop_refused: bool = False) -> tuple[dict, list[str]]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror or e}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path} is not JSON ({e.msg}, line {e.lineno}). A gmailctl config is Jsonnet: evaluate "
                          "it first, e.g. `jsonnet -J ~/.config/gmailctl ~/.config/gmailctl/config.jsonnet > "
                          "gmailctl.json`") from None
    return validate(data, drop_refused=drop_refused)


# --- criteria tree (gmailctl parser/ast.go) -------------------------------------------------------------------

NONE, AND, OR, NOT = 0, 1, 2, 3
_FUNC_ORDER = {name: i + 1 for i, name in enumerate(_FILTER_FUNCS)}  # FunctionFrom = 1 … FunctionQuery = 10


@dataclass
class Node:
    op: int
    children: list


@dataclass
class Leaf:
    func: str
    grouping: int
    args: list[str]
    raw: bool = False


def _parse(node: dict) -> Node | Leaf:
    fields = [k for k in _FILTER_KEYS - {"isEscaped"} if node.get(k) not in (None, "", [])]
    if len(fields) != 1:
        raise ConfigError("empty filter node" if not fields else f"several fields in one filter node: {sorted(fields)}")
    raw = bool(node.get("isEscaped"))
    if raw and fields[0] not in ("from", "to", "subject"):
        raise ConfigError("'isEscaped' can be used only with from, to, subject")
    key = fields[0]
    if key in ("and", "or"):
        return Node(AND if key == "and" else OR, [_parse(c) for c in node[key]])
    if key == "not":
        return Node(NOT, [_parse(node["not"])])
    return Leaf(key, NONE, [node[key]], raw)


def _logical_grouping(tree) -> int:
    if not isinstance(tree, Node):
        return 0
    count = sum(_logical_grouping(c) for c in tree.children)
    if tree.op == NOT:
        return count
    new = []
    for c in tree.children:
        if isinstance(c, Node) and c.op == tree.op:
            new.extend(c.children)
            count += 1
        else:
            new.append(c)
    tree.children = new
    return count


def _functions_grouping(tree) -> int:
    if not isinstance(tree, Node):
        return 0
    count = sum(_functions_grouping(c) for c in tree.children)
    if len(tree.children) <= 1:
        return count
    new, groups = [], {}
    for c in tree.children:
        if not isinstance(c, Leaf) or (len(c.args) > 1 and c.grouping != tree.op):
            new.append(c)
            continue
        groups.setdefault((c.func, c.raw), []).extend(c.args)
    for (func, raw), args in groups.items():
        new.append(Leaf(func, tree.op, args, raw))
        count += 1
    tree.children = new
    return count


def _remove_redundancy(tree):
    if not isinstance(tree, Node):
        return tree, 0
    count, new = 0, []
    for c in tree.children:
        nc, k = _remove_redundancy(c)
        count += k
        new.append(nc)
    tree.children = new
    if tree.op == NOT:
        child = tree.children[0] if len(tree.children) == 1 else None
        if isinstance(child, Node) and child.op == NOT and len(child.children) == 1:
            return child.children[0], count + 1
        return tree, count
    if len(tree.children) != 1:
        return tree, count
    return tree.children[0], count + 1


def _root_op(t) -> int:
    return t.op if isinstance(t, Node) else t.grouping


def _sort(tree) -> None:
    if isinstance(tree, Node):
        for c in tree.children:
            _sort(c)
        # gmailctl sorts leaves first, then by operation, function, raw last. Go's sort.Slice is not stable above
        # 12 items: sibling nodes of the same operation past that count may order differently there (the real
        # diff against the mailbox tells)
        tree.children.sort(key=lambda t: (not isinstance(t, Leaf), _root_op(t),
                                          _FUNC_ORDER.get(t.func, 0) if isinstance(t, Leaf) else 0,
                                          isinstance(t, Leaf) and t.raw))


def simplify(tree):
    changes = 1
    for _ in range(4):  # maxSimplifyPasses
        if not changes:
            break
        changes = _logical_grouping(tree) + _functions_grouping(tree)
        tree, k = _remove_redundancy(tree)
        changes += k
    _sort(tree)
    return tree


# --- compilation to Gmail criteria (gmailctl filter/convert.go) -----------------------------------------------

def _needs_quoting(a: str) -> bool:
    return any(ch in a for ch in " \t{}()") or ("+" in a and "@" not in a)


def _is_quoted(a: str) -> bool:
    return len(a) >= 2 and a.startswith('"') and a.endswith('"') and '"' not in a[1:-1]


def _quote(a: str) -> str:
    if _is_quoted(a):
        return a
    if '"' in a:
        raise ConfigError(f"invalid quotes in {a!r}: Gmail cannot escape quotes; they are allowed only around the "
                          "whole value (or use isEscaped / query)")
    return f'"{a}"' if _needs_quoting(a) else a


def _join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


def _group(query: str, op: int) -> str:
    return {OR: f"{{{query}}}", AND: f"({query})", NOT: f"-{query}"}[op]


def _leaf_query(leaf: Leaf) -> str:
    escape = leaf.func != "query" and not leaf.raw
    q = " ".join(_quote(a) for a in leaf.args) if escape else " ".join(leaf.args)
    return _group(q, leaf.grouping) if len(leaf.args) > 1 else q


@dataclass(frozen=True)
class Criteria:
    from_: str = ""
    to: str = ""
    subject: str = ""
    query: str = ""

    def join(self, o: Criteria) -> Criteria:
        return Criteria(_join(self.from_, o.from_), _join(self.to, o.to), _join(self.subject, o.subject),
                        _join(self.query, o.query))

    def search(self) -> str:
        parts = [f"from:{self.from_}" if self.from_ else "", f"to:{self.to}" if self.to else "",
                 f"subject:{self.subject}" if self.subject else "", self.query]
        return " ".join(p for p in parts if p)


def _as_string(t) -> str:
    if isinstance(t, Leaf):
        q = _leaf_query(t)
        return q if t.func in ("has", "query") else f"{t.func}:{q}"
    q = ""
    for c in t.children:
        q = _join(q, _as_string(c))
    return _group(q, t.op)


def _criteria(t) -> Criteria:
    if isinstance(t, Leaf):
        q = _leaf_query(t)
        if t.func == "from":
            return Criteria(from_=q)
        if t.func == "to":
            return Criteria(to=q)
        if t.func == "subject":
            return Criteria(subject=q)
        if t.func in ("has", "query"):
            return Criteria(query=q)
        return Criteria(query=f"{t.func}:{q}")
    if t.op == OR:
        q = ""
        for c in t.children:
            q = _join(q, _as_string(c))
        return Criteria(query=f"{{{q}}}")
    if t.op == AND:
        res = Criteria()
        for c in t.children:
            res = res.join(_criteria(c))
        return res
    if len(t.children) != 1:
        raise ConfigError(f"after 'not' got {len(t.children)} children, expected 1")
    return Criteria(query=f"-{_as_string(t.children[0])}")


def _count(t) -> int:
    if isinstance(t, Leaf):
        return len(t.args)
    return 1 + sum(_count(c) for c in t.children)


def _split_visit(t, limit: int) -> list:
    if isinstance(t, Node):
        rem, res = t.children, []
        while len(rem) > limit:
            res.append(Node(t.op, rem[:limit]))
            rem = rem[limit:]
        return [*res, Node(t.op, rem)]
    rem, res = t.args, []
    while len(rem) > limit:
        res.append(Leaf(t.func, t.grouping, rem[:limit], t.raw))
        rem = rem[limit:]
    return [*res, Leaf(t.func, t.grouping, rem, t.raw)]


def _clone(t):
    return Node(t.op, [_clone(c) for c in t.children]) if isinstance(t, Node) else Leaf(t.func, t.grouping,
                                                                                         t.args, t.raw)


def _split_nested_and(root, limit: int) -> list:
    if not isinstance(root, Node):
        return [root]
    best, best_id = 0, -1
    for i, c in enumerate(root.children):
        n = _count(c)
        if n > best and _root_op(c) == OR:
            best, best_id = n, i
    if best_id < 0:
        return [root]
    new_limit = max(1, limit - (_count(root) - best))
    siblings = [c for i, c in enumerate(root.children) if i != best_id]
    return [Node(AND, [part, *[_clone(s) for s in siblings]])
            for part in _split_visit(root.children[best_id], new_limit)]


def _split(tree, limit: int) -> list:
    roots = tree.children if isinstance(tree, Node) and tree.op == OR else [tree]
    out = []
    for c in roots:
        if _count(c) < limit:
            out.append(c)
        elif _root_op(c) == OR:
            out.extend(_split_visit(c, limit))
        elif _root_op(c) == AND:
            out.extend(_split_nested_and(c, limit))
        else:
            out.append(c)
    return out


@dataclass(frozen=True)
class Actions:
    archive: bool = False
    delete: bool = False
    mark_important: bool = False
    mark_not_important: bool = False
    mark_read: bool = False
    mark_not_spam: bool = False
    star: bool = False
    category: str = ""
    label: str = ""
    forward: str = ""

    def empty(self) -> bool:
        return self == Actions()


@dataclass(frozen=True)
class Filter:
    criteria: Criteria
    actions: Actions
    id: str = field(default="", compare=False)

    def key(self) -> str:
        return json.dumps([asdict(self.criteria), asdict(self.actions)], sort_keys=True)

    def describe(self) -> str:
        a, flags = self.actions, []
        for name in ("archive", "delete", "mark_important", "mark_not_important", "mark_read", "mark_not_spam",
                     "star"):
            if getattr(a, name):
                flags.append(name.replace("_", " "))
        for name in ("category", "label", "forward"):
            if getattr(a, name):
                flags.append(f"{name} {getattr(a, name)}")
        return f"{self.criteria.search()}  →  {', '.join(flags) or 'no action'}"


def _actions(a: dict) -> list[Actions]:
    """One Gmail filter per label: gmailctl puts every flag on the first, only the label on the others."""
    if a.get("markSpam") is True:
        raise ConfigError("Gmail filters cannot send mail to spam")
    first = Actions(archive=bool(a.get("archive")), delete=bool(a.get("delete")),
                    mark_important=a.get("markImportant") is True, mark_not_important=a.get("markImportant") is False,
                    mark_read=bool(a.get("markRead")), mark_not_spam=a.get("markSpam") is False,
                    star=bool(a.get("star")), category=a.get("category") or "", forward=a.get("forward") or "")
    labels = a.get("labels") or []
    if not labels:
        return [first]
    return [Actions(**{**asdict(first), "label": labels[0]}), *[Actions(label=x) for x in labels[1:]]]


def parse_rules(config: dict) -> list[tuple[Any, dict]]:
    out = []
    for i, rule in enumerate(config["rules"]):
        acts = rule.get("actions") or {}
        if not any(v not in (None, False, "", []) or (k in ("markImportant", "markSpam") and v is False)
                   for k, v in acts.items()):  # gmailctl: a set tri-bool is an action
            raise ConfigError(f"rules[{i}]: empty action")
        try:
            out.append((simplify(_parse(rule["filter"])), rule["actions"]))
        except ConfigError as e:
            raise ConfigError(f"rules[{i}]: {e}") from None
    return out


def compile_config(config: dict, limit: int = SIZE_LIMIT) -> list[Filter]:
    res = []
    for i, (tree, actions) in enumerate(parse_rules(config)):
        try:
            crits = [_criteria(c) for c in _split(tree, limit)]
            res.extend(Filter(c, a) for c in crits for a in _actions(actions))
        except ConfigError as e:
            raise ConfigError(f"rules[{i}]: {e}") from None
    return res


# --- Gmail API mapping (gmailctl export/api) ------------------------------------------------------------------

_CATEGORY_IDS = {c: f"CATEGORY_{c.upper()}" for c in CATEGORIES}


def to_api(f: Filter, name_to_id: dict[str, str]) -> dict:
    a, add, remove = f.actions, [], []
    if a.archive:
        remove.append("INBOX")
    if a.delete:
        add.append("TRASH")  # never reached: refused at load, then by the guard
    if a.mark_important:
        add.append("IMPORTANT")
    if a.mark_not_important:
        remove.append("IMPORTANT")
    if a.mark_read:
        remove.append("UNREAD")
    if a.mark_not_spam:
        remove.append("SPAM")
    if a.star:
        add.append("STARRED")
    if a.category:
        add.append(_CATEGORY_IDS[a.category])
    if a.label:
        if a.label not in name_to_id:
            raise ConfigError(f"label {a.label!r} not found in the mailbox: add it to `labels` to have it created")
        add.append(name_to_id[a.label])
    action = {k: v for k, v in (("addLabelIds", add), ("removeLabelIds", remove), ("forward", a.forward)) if v}
    c = f.criteria
    criteria = {k: v for k, v in (("from", c.from_), ("to", c.to), ("subject", c.subject), ("query", c.query)) if v}
    return {"criteria": criteria, "action": action}


_UNSUPPORTED_CRITERIA = ("excludeChats", "size", "sizeComparison")
_API_ACTION_KEYS = {"addLabelIds", "removeLabelIds", "forward"}


def from_api(g: dict, id_to_name: dict[str, str]) -> Filter:
    """A filter with no action at all is imported with empty `actions` (it does nothing, so the diff may remove it);
    one this format cannot express raises, because it may be doing something useful."""
    crit, act = g.get("criteria") or {}, g.get("action") or {}
    where = f"remote filter {g.get('id')!r} ({json.dumps(crit, sort_keys=True)})"
    bad = [k for k in _UNSUPPORTED_CRITERIA if crit.get(k)]
    if bad:
        raise InboxButlerError(f"{where}: criteria {bad} are not supported (gmailctl neither): edit it in Gmail")
    query = [q for q in (crit.get("query"), f"-{{{crit['negatedQuery']}}}" if crit.get("negatedQuery") else "",
                         "has:attachment" if crit.get("hasAttachment") else "") if q]
    kw: dict[str, Any] = {}
    by_id = {v: k for k, v in _CATEGORY_IDS.items()}
    for lid in act.get("addLabelIds") or []:
        if lid in by_id:
            if kw.get("category"):
                raise InboxButlerError(f"{where}: several categories")
            kw["category"] = by_id[lid]
        elif lid == "TRASH":
            kw["delete"] = True
        elif lid == "IMPORTANT":
            kw["mark_important"] = True
        elif lid == "STARRED":
            kw["star"] = True
        elif lid in id_to_name:
            kw["label"] = id_to_name[lid]
        else:
            raise InboxButlerError(f"{where}: unknown label id {lid!r}")
    flags = {"INBOX": "archive", "UNREAD": "mark_read", "IMPORTANT": "mark_not_important", "SPAM": "mark_not_spam"}
    for lid in act.get("removeLabelIds") or []:
        if lid not in flags:
            raise InboxButlerError(f"{where}: removing label {lid!r} is not supported")
        kw[flags[lid]] = True
    if act.get("forward"):
        kw["forward"] = act["forward"]
    actions = Actions(**kw)
    unknown = sorted(set(act) - _API_ACTION_KEYS)
    if actions.empty() and unknown:
        raise InboxButlerError(f"{where}: unsupported action {unknown}")
    return Filter(Criteria(crit.get("from") or "", crit.get("to") or "", crit.get("subject") or "", " ".join(query)),
                  actions, id=g.get("id") or "")


# --- diff, apply, export --------------------------------------------------------------------------------------

@dataclass
class Diff:
    add: list[Filter]
    remove: list[Filter]
    labels_to_create: list[str]
    id: str
    name_to_id: dict[str, str] = field(default_factory=dict, repr=False)
    skipped: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.add or self.remove or self.labels_to_create)

    def as_dict(self) -> dict:
        return {"id": self.id, "empty": self.empty(), "labels_to_create": self.labels_to_create,
                "left_alone": self.skipped,
                "add": [f.describe() for f in self.add],
                "remove": [{"id": f.id, "filter": f.describe()} for f in self.remove]}

    def text(self) -> str:
        alone = "".join(f"\n  left alone: {n}" for n in self.skipped)
        if self.empty():
            return f"no change (diff {self.id}){alone}"
        lines = [f"+ label  {n}" for n in self.labels_to_create]
        lines += [f"- filter {f.id}  {f.describe()}" for f in self.remove]
        lines += [f"+ filter {f.describe()}" for f in self.add]
        return "\n".join(lines) + alone + f"\n\ndiff {self.id}: apply with `filters apply --diff-id {self.id}`"


class FilterManager:
    def __init__(self, client: GmailClient):
        self.client = client

    def _labels(self) -> list[dict]:
        return self.client.request("GET", f"{API_PREFIX}/labels").get("labels") or []

    def _remote(self) -> list[dict]:
        return self.client.request("GET", f"{API_PREFIX}/settings/filters").get("filter") or []

    @staticmethod
    def _import(remote_raw: list[dict], id_to_name: dict[str, str]) -> tuple[list[Filter], list[str]]:
        """Remote filters this format cannot express are left alone (never deleted), as gmailctl does
        (internal/engine/apply/apply.go FromAPI, export/api/api_import.go Import)."""
        out, skipped = [], []
        for g in remote_raw:
            try:
                out.append(from_api(g, id_to_name))
            except InboxButlerError as e:
                skipped.append(str(e))
        return out, skipped

    def diff(self, config: dict) -> Diff:
        local = compile_config(config)
        labels, remote_raw = self._labels(), self._remote()
        id_to_name = {lab["id"]: lab["name"] for lab in labels}
        names = set(id_to_name.values())
        remote, skipped = self._import(remote_raw, id_to_name)
        declared = [lab["name"] for lab in config.get("labels") or []]
        to_create = [n for n in dict.fromkeys(declared) if n not in names]
        missing = sorted({f.actions.label for f in local if f.actions.label} - names - set(to_create))
        if missing:
            raise ConfigError(f"label(s) {missing} not in the mailbox: add them to `labels` to have them created")
        rkeys, lkeys = {f.key() for f in remote}, {f.key() for f in local}
        add = list({f.key(): f for f in local if f.key() not in rkeys}.values())
        remove = [f for f in remote if f.key() not in lkeys]
        state = {"remote": sorted([g.get("id", ""), json.dumps(g, sort_keys=True)] for g in remote_raw),
                 "labels": sorted(names), "add": [f.key() for f in add], "remove": sorted(f.id for f in remove),
                 "create": to_create}
        digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:12]
        return Diff(add, remove, to_create, digest, {v: k for k, v in id_to_name.items()}, skipped)

    def apply(self, config: dict, diff_id: str) -> dict:
        failures = run_tests(config)
        if failures:
            raise InboxButlerError(f"{len(failures)} config test(s) fail: nothing applied (run `filters test`)")
        d = self.diff(config)
        if d.id != diff_id:
            raise InboxButlerError(f"the diff is now {d.id}, not {diff_id}: the config or the mailbox changed. Run "
                                   "`filters diff` again, read it, then apply its id. Nothing applied")
        done: dict[str, Any] = {"diff": d.id, "labels_created": [], "filters_created": [], "filters_deleted": []}
        try:
            for name in d.labels_to_create:
                self.client.request("POST", f"{API_PREFIX}/labels", body={
                    "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
                done["labels_created"].append(name)
            # ids of the labels just created: one more labels.list, only then
            name_to_id = {lab["name"]: lab["id"] for lab in self._labels()} if d.labels_to_create else d.name_to_id
            for f in d.add:
                done["filters_created"].append(self.client.request(
                    "POST", f"{API_PREFIX}/settings/filters", body=to_api(f, name_to_id)).get("id"))
            for f in d.remove:
                self.client.request("DELETE", f"{API_PREFIX}/settings/filters/{f.id}")
                done["filters_deleted"].append(f.id)
        except InboxButlerError as e:
            note = f"apply stopped: {e}. Already done: {json.dumps(done)}. Run `filters diff` again to see what is left"
            # same class, so the CLI keeps its exit code (auth, quota…)
            raise (type(e)(e.status, e.reason, note) if isinstance(e, ApiError) else type(e)(note)) from None
        return done

    def export(self) -> tuple[dict, list[str]]:
        id_to_name = {lab["id"]: lab["name"] for lab in self._labels()}
        remote, notes = self._import(self._remote(), id_to_name)
        notes = [f"not exported: {n}" for n in notes]
        rules = []
        for f in remote:
            if f.actions.empty():
                notes.append(f"remote filter {f.id} not exported (no action, not expressible here): {f.describe()}")
                continue
            if f.actions.delete or f.actions.forward:
                notes.append(f"remote filter {f.id} not exported (trash or forward, refused here): {f.describe()}")
                continue
            rules.append(_rule_of(f))
        return {"version": VERSION, "rules": rules}, notes


def _rule_of(f: Filter) -> dict:
    """A rule that compiles back to exactly this filter (raw values, so nothing is re-quoted)."""
    c, leaves = f.criteria, []
    for key, val in (("from", c.from_), ("to", c.to), ("subject", c.subject)):
        if val:
            leaves.append({key: val, "isEscaped": True})
    if c.query:
        leaves.append({"query": c.query})
    a, actions = f.actions, {}
    for src, dst in (("archive", "archive"), ("mark_read", "markRead"), ("star", "star")):
        if getattr(a, src):
            actions[dst] = True
    if a.mark_important or a.mark_not_important:
        actions["markImportant"] = a.mark_important
    if a.mark_not_spam:
        actions["markSpam"] = False
    if a.category:
        actions["category"] = a.category
    if a.label:
        actions["labels"] = [a.label]
    return {"filter": leaves[0] if len(leaves) == 1 else {"and": leaves}, "actions": actions}


# --- tests (gmailctl cfgtest) ---------------------------------------------------------------------------------

def _norm(a: str) -> str:
    return a.replace("@", ".").lower()


def _unquote(a: str) -> str:
    return a[1:-1] if _is_quoted(a) else a


def _email_match(field_: str, arg: str):
    exp = _norm(arg)
    if exp.startswith("*"):
        exp = exp[1:]
        return lambda msg: any(_norm(v).endswith(exp) for v in _fields(msg, field_))
    if exp.startswith("."):
        return lambda msg: any(_norm(v).endswith(exp) for v in _fields(msg, field_))
    return lambda msg: any(_word_match(_norm(v), exp) for v in _fields(msg, field_))


def _is_word(ch: str) -> bool:
    """Go's [\\p{L}\\p{M}\\p{N}_] (cfgtest/builder.go): Python's \\w misses combining marks."""
    return ch == "_" or unicodedata.category(ch)[0] in "LMN"


def _word_match(text: str, exp: str) -> bool:
    start = text.find(exp)
    while start >= 0:
        end = start + len(exp)
        if (start == 0 or not _is_word(text[start - 1])) and (end == len(text) or not _is_word(text[end])):
            return True
        start = text.find(exp, start + 1)
    return False


def _text_match(field_: str, arg: str):
    exp = _norm(arg)
    return lambda msg: any(exp in _norm(v) for v in _fields(msg, field_))


def _fields(msg: dict, name: str) -> list[str]:
    v = msg.get(name)
    if v is None:
        return []
    return [v] if isinstance(v, str) else list(v)


def _any(fs):
    return lambda msg: any(f(msg) for f in fs)


def _to(arg):
    return _any([_email_match(k, arg) for k in ("to", "cc", "bcc", "lists")])


def _evaluator(t):
    if isinstance(t, Node):
        kids = [_evaluator(c) for c in t.children]
        if t.op == AND:
            return lambda msg: all(k(msg) for k in kids)
        if t.op == OR:
            return _any(kids)
        return lambda msg: not kids[0](msg)
    if t.raw:
        raise ConfigError(f"tests cannot evaluate a raw (isEscaped) value: {t.args}")
    field_of = {"from": "from", "cc": "cc", "bcc": "bcc", "list": "lists", "replyto": "replyto",
                "deliveredto": "deliveredto"}
    if t.func in field_of:
        rules = [_email_match(field_of[t.func], _unquote(a)) for a in t.args]
    elif t.func == "to":
        rules = [_to(_unquote(a)) for a in t.args]
    elif t.func == "subject":
        rules = [_text_match("subject", _unquote(a)) for a in t.args]
    elif t.func == "has":
        rules = [_any([_to(a), _email_match("from", a), _text_match("subject", a), _text_match("body", a)])
                 for a in map(_unquote, t.args)]
    else:
        raise ConfigError(f"tests cannot evaluate a free query: {t.args}")
    if len(rules) == 1 and t.grouping != NOT:
        return rules[0]
    if t.grouping == AND:
        return lambda msg: all(r(msg) for r in rules)
    if t.grouping == NOT:
        return lambda msg: not rules[0](msg)
    return _any(rules)


def _merge(acc: dict, a: dict) -> dict:
    out = {k: bool(acc.get(k) or a.get(k)) for k in ("archive", "delete", "markRead", "star")}
    for k in ("markSpam", "markImportant", "category", "forward"):
        x, y = acc.get(k), a.get(k)
        if x is not None and x != "" and y is not None and y != "" and x != y:
            raise ConfigError(f"conflicting filters: '{k}' is applied differently ({x} and {y})")
        out[k] = y if x is None or x == "" else x
    out["labels"] = [*(acc.get("labels") or []), *(a.get("labels") or [])]
    return out


def _canon(a: dict) -> dict:
    return {"archive": bool(a.get("archive")), "delete": bool(a.get("delete")), "markRead": bool(a.get("markRead")),
            "star": bool(a.get("star")), "markSpam": a.get("markSpam"), "markImportant": a.get("markImportant"),
            "category": a.get("category") or "", "labels": sorted(a.get("labels") or []),
            "forward": a.get("forward") or ""}


def _test_rules(config: dict) -> tuple[list, list[str]]:
    """Evaluators for the rules that can be evaluated; the others are left out, as gmailctl does
    (cmd/gmailctl/cmd/config.go:51-60, cfgtest.NewFromParserRules)."""
    rules, excluded = [], []
    for i, (tree, actions) in enumerate(parse_rules(config)):
        try:
            rules.append((_evaluator(tree), actions))
        except ConfigError as e:
            excluded.append(f"rules[{i}] excluded from the tests: {e}")
    return rules, excluded


def excluded_from_tests(config: dict) -> list[str]:
    return _test_rules(config)[1] if config.get("tests") else []


def run_tests(config: dict) -> list[str]:
    """Run the config's tests the way `gmailctl test` does. Returns the failures (empty: all pass)."""
    if not config.get("tests"):
        return []
    rules = _test_rules(config)[0]
    failures = []
    for i, test in enumerate(config.get("tests") or []):
        name = test.get("name") or f"#{i}"
        for j, msg in enumerate(test.get("messages") or []):
            try:
                got: dict = {}
                for ev, actions in rules:
                    if ev(msg):
                        got = _merge(got, actions)
            except ConfigError as e:
                failures.append(f"test {name!r}, message #{j}: {e}")
                continue
            if _canon(got) != _canon(test.get("actions") or {}):
                failures.append(f"test {name!r}, message #{j}: expected {_canon(test.get('actions') or {})}, "
                                f"got {_canon(got)}")
    return failures
