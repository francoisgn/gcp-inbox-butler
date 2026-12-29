"""Filters as code. Expected compilations are derived from gmailctl's source (mbrt/gmailctl@d3be5e4,
internal/engine/parser/ast.go, internal/engine/filter/convert.go, internal/engine/export/api/api_export.go,
internal/engine/cfgtest/), not from this port's output."""

import json
import tempfile
import unittest
from pathlib import Path

from fakes import FakeCredentials, FakeTransport, json_response

from inbox_butler import filters as F
from inbox_butler.client import GmailClient
from inbox_butler.errors import ConfigError, InboxButlerError

LABEL_IDS = {"Bills": "Label_1", "Money": "Label_2", "A": "Label_A", "B": "Label_B", "C": "Label_C",
             "Lists": "Label_L", "Org": "Label_O"}


def cfg(rules, tests=None, labels=None):
    c = {"version": "v1alpha3", "rules": rules}
    if tests is not None:
        c["tests"] = tests
    if labels is not None:
        c["labels"] = labels
    return c


def api(config):
    return [F.to_api(f, LABEL_IDS) for f in F.compile_config(F.validate(config)[0])]


def rule(filter_, **actions):
    return {"filter": filter_, "actions": actions or {"star": True}}


MANY = [{"from": f"s{i}@example.com"} for i in range(25)]


class Compile(unittest.TestCase):
    def test_single_from(self):
        self.assertEqual(api(cfg([rule({"from": "a@example.com"}, archive=True, labels=["Bills"])])),
                         [{"criteria": {"from": "a@example.com"},
                           "action": {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]}}])

    def test_or_of_same_function_is_grouped(self):
        out = api(cfg([rule({"or": [{"from": "a@example.com"}, {"from": "b@example.com"}]}, markRead=True)]))
        self.assertEqual(out, [{"criteria": {"from": "{a@example.com b@example.com}"},
                                "action": {"removeLabelIds": ["UNREAD"]}}])

    def test_and_with_quoting(self):
        out = api(cfg([rule({"and": [{"subject": "hello world"}, {"from": "a@example.com"}, {"to": "x+y"}]})]))
        self.assertEqual(out[0]["criteria"], {"from": "a@example.com", "to": '"x+y"', "subject": '"hello world"'})
        self.assertEqual(out[0]["action"], {"addLabelIds": ["STARRED"]})

    def test_not_of_or_inside_and(self):
        f = {"and": [{"list": "dev@lists.example.com"},
                     {"not": {"or": [{"to": "me@example.com"}, {"to": "me2@example.com"}]}}]}
        out = api(cfg([rule(f, archive=True, labels=["Lists"])]))
        self.assertEqual(out[0]["criteria"],
                         {"query": "list:dev@lists.example.com -to:{me@example.com me2@example.com}"})

    def test_root_or_becomes_one_filter_per_branch(self):
        f = {"or": [{"has": "receipt"}, {"subject": "invoice"}, {"from": "a@example.com"}]}
        out = api(cfg([rule(f, labels=["Money"])]))
        self.assertEqual([o["criteria"] for o in out],
                         [{"from": "a@example.com"}, {"subject": "invoice"}, {"query": "receipt"}])
        self.assertTrue(all(o["action"] == {"addLabelIds": ["Label_2"]} for o in out))

    def test_one_filter_per_label(self):
        out = api(cfg([rule({"from": "a@example.com"}, archive=True, markImportant=False, labels=["A", "B", "C"])]))
        self.assertEqual([o["action"] for o in out], [
            {"addLabelIds": ["Label_A"], "removeLabelIds": ["INBOX", "IMPORTANT"]},
            {"addLabelIds": ["Label_B"]}, {"addLabelIds": ["Label_C"]}])

    def test_big_or_is_split_by_20(self):
        out = api(cfg([rule({"or": MANY}, archive=True)]))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["criteria"]["from"], "{" + " ".join(f"s{i}@example.com" for i in range(20)) + "}")
        self.assertEqual(out[1]["criteria"]["from"], "{" + " ".join(f"s{i}@example.com" for i in range(20, 25)) + "}")

    def test_big_or_inside_and_is_split_with_its_siblings(self):
        f = {"and": [{"or": MANY}, {"subject": "promo"}, {"not": {"to": "me@example.com"}}]}
        out = api(cfg([rule(f, markRead=True)]))
        # count = 25 + subject 1 + not node 1 + to 1 + and node 1 = 29; siblings 4, so chunks of 16
        self.assertEqual([len(o["criteria"]["from"].split()) for o in out], [16, 9])
        for o in out:
            self.assertEqual((o["criteria"]["subject"], o["criteria"]["query"]), ("promo", "-to:me@example.com"))

    def test_raw_query_cc_category_never_spam(self):
        f = {"and": [{"subject": "(a OR b)", "isEscaped": True}, {"query": "larger:5M"}, {"cc": "boss@example.com"}]}
        out = api(cfg([rule(f, markSpam=False, category="updates")]))
        self.assertEqual(out, [{"criteria": {"subject": "(a OR b)", "query": "cc:boss@example.com larger:5M"},
                                "action": {"addLabelIds": ["CATEGORY_UPDATES"], "removeLabelIds": ["SPAM"]}}])

    def test_double_not_removed(self):
        self.assertEqual(api(cfg([rule({"not": {"not": {"from": "a@example.com"}}})]))[0]["criteria"],
                         {"from": "a@example.com"})

    def test_or_of_ands(self):
        f = {"or": [{"and": [{"subject": "x"}, {"from": "a@example.com"}]},
                    {"and": [{"not": {"subject": "y"}}, {"from": "b@example.com"}]}]}
        self.assertEqual([o["criteria"] for o in api(cfg([rule(f, markImportant=True)]))],
                         [{"from": "a@example.com", "subject": "x"}, {"from": "b@example.com", "query": "-subject:y"}])

    def test_inner_quotes_refused(self):
        with self.assertRaises(ConfigError):
            api(cfg([rule({"subject": 'a "b" c'})]))
        self.assertEqual(api(cfg([rule({"subject": '"a b"'})]))[0]["criteria"], {"subject": '"a b"'})

    def test_label_must_exist(self):
        with self.assertRaises(ConfigError):
            api(cfg([rule({"from": "a@example.com"}, labels=["Nope"])]))


class Validate(unittest.TestCase):
    def test_refused_actions(self):
        for actions in ({"delete": True}, {"forward": "x@example.com"}, {"markSpam": True}):
            with self.assertRaises(ConfigError, msg=actions):
                F.validate(cfg([rule({"from": "a@example.com"}, **actions)]))

    def test_drop_refused_lists_what_was_dropped(self):
        c, notes = F.validate(cfg([rule({"from": "a@example.com"}, delete=True), rule({"from": "b@example.com"})]),
                              drop_refused=True)
        self.assertEqual(len(c["rules"]), 1)
        self.assertEqual(len(notes), 1)
        self.assertIn("a@example.com", notes[0])

    def test_strict_fields_and_version(self):
        for bad in ({"version": "v1alpha2", "rules": []}, {"version": "v1alpha3", "rules": [], "extra": 1},
                    cfg([{"filter": {"frm": "a"}, "actions": {"star": True}}]),
                    cfg([rule({"from": "a@example.com", "to": "b@example.com"})]),
                    cfg([rule({"from": "a@example.com"}, category="nope")]),
                    cfg([rule({"cc": "a@example.com", "isEscaped": True})]),
                    cfg([{"filter": {"from": "a@example.com"}, "actions": {}}])):
            with self.assertRaises(ConfigError, msg=json.dumps(bad)):
                F.compile_config(F.validate(bad)[0])

    def test_jsonnet_file_gives_a_hint(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.jsonnet"
            p.write_text("local me = 'x'; { version: 'v1alpha3' }")
            with self.assertRaises(ConfigError) as cm:
                F.load(p)
            self.assertIn("jsonnet", str(cm.exception))


class Tests(unittest.TestCase):
    def test_pass(self):
        c = cfg([rule({"from": "*@example.org"}, archive=True, labels=["Org"]),
                 rule({"subject": "Invoice"}, labels=["Money"])],
                tests=[{"name": "org invoice", "messages": [{"from": "bob@example.org", "subject": "Your invoice #3"}],
                        "actions": {"archive": True, "labels": ["Money", "Org"]}},
                       {"name": "other", "messages": [{"from": "bob@example.com", "subject": "hello"}],
                        "actions": {}}])
        self.assertEqual(F.run_tests(c), [])

    def test_to_also_matches_cc(self):
        c = cfg([rule({"to": "team@example.com"}, markRead=True)],
                tests=[{"name": "wrong", "messages": [{"from": "x@example.com", "cc": ["team@example.com"]}],
                        "actions": {}}])
        self.assertEqual(len(F.run_tests(c)), 1)

    def test_word_boundary_on_addresses(self):
        c = cfg([rule({"from": "ann@example.com"})],
                tests=[{"name": "no partial", "messages": [{"from": "joann@example.com"}], "actions": {}},
                       {"name": "display name", "messages": [{"from": "Ann <ann@example.com>"}],
                        "actions": {"star": True}}])
        self.assertEqual(F.run_tests(c), [])

    def test_has_and_not(self):
        c = cfg([rule({"and": [{"has": "urgent"}, {"not": {"from": "noreply@example.com"}}]}, markImportant=True)],
                tests=[{"name": "body", "messages": [{"from": "a@example.com", "body": "this is URGENT"}],
                        "actions": {"markImportant": True}},
                       {"name": "noreply", "messages": [{"from": "noreply@example.com", "subject": "urgent"}],
                        "actions": {}}])
        self.assertEqual(F.run_tests(c), [])

    def test_rules_that_cannot_be_evaluated_are_excluded_not_fatal(self):
        # gmailctl cmd/gmailctl/cmd/config.go:51-60: such rules are left out of the tests, with a warning
        c = cfg([rule({"query": "larger:5M"}), rule({"subject": "(a OR b)", "isEscaped": True}),
                 rule({"from": "a@example.com"})],
                tests=[{"messages": [{"from": "a@example.com"}], "actions": {"star": True}}])
        self.assertEqual(F.run_tests(c), [])
        self.assertEqual(len(F.excluded_from_tests(c)), 2)

    def test_no_tests_no_evaluation(self):
        self.assertEqual(F.run_tests(cfg([rule({"query": "larger:5M"})])), [])

    def test_combining_marks_are_word_characters(self):
        # Go: (^|[^\p{L}\p{M}\p{N}_]) around the value (cfgtest/builder.go)
        c = cfg([rule({"from": "ann@example.com"})],
                tests=[{"messages": [{"from": "e\u0301ann@example.com"}], "actions": {}}])
        self.assertEqual(F.run_tests(c), [])

    def test_conflict_reported(self):
        c = cfg([rule({"from": "a@example.com"}, category="updates"), rule({"subject": "x"}, category="social")],
                tests=[{"messages": [{"from": "a@example.com", "subject": "x"}], "actions": {}}])
        self.assertIn("conflicting", F.run_tests(c)[0])


LABELS = {"labels": [{"id": "INBOX", "name": "INBOX", "type": "system"},
                     {"id": "Label_1", "name": "Bills", "type": "user"}]}
REMOTE_SAME = {"id": "f1", "criteria": {"from": "a@example.com"},
               "action": {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]}}
REMOTE_EMPTY = {"id": "f0", "criteria": {"from": "dead@example.com"}, "action": {}}
REMOTE_OLD = {"id": "f2", "criteria": {"from": "old@example.com"}, "action": {"addLabelIds": ["STARRED"]}}


def mk(*responses):
    t = FakeTransport(*responses)
    return F.FilterManager(GmailClient(FakeCredentials(), transport=t, sleep=lambda s: None)), t


def state(*remote):
    return [json_response(200, LABELS), json_response(200, {"filter": list(remote)})]


CONFIG = cfg([rule({"from": "a@example.com"}, archive=True, labels=["Bills"]),
              rule({"from": "new@example.com"}, labels=["Receipts"])], labels=[{"name": "Bills"}, {"name": "Receipts"}])


class DiffApply(unittest.TestCase):
    def test_empty_diff(self):
        m, t = mk(*state(REMOTE_SAME))
        d = m.diff(cfg([rule({"from": "a@example.com"}, archive=True, labels=["Bills"])]))
        self.assertTrue(d.empty())
        self.assertEqual([c["method"] for c in t.calls], ["GET", "GET"])

    def test_diff_content_and_stable_id(self):
        m, _ = mk(*state(REMOTE_SAME, REMOTE_OLD), *state(REMOTE_SAME, REMOTE_OLD), *state(REMOTE_SAME))
        d1, d2, d3 = m.diff(CONFIG), m.diff(CONFIG), m.diff(CONFIG)
        self.assertEqual(d1.labels_to_create, ["Receipts"])
        self.assertEqual([f.id for f in d1.remove], ["f2"])
        self.assertEqual([f.criteria.from_ for f in d1.add], ["new@example.com"])
        self.assertEqual(d1.id, d2.id)
        self.assertNotEqual(d1.id, d3.id)  # the mailbox changed: another diff
        self.assertIn(d1.id, d1.text())

    def test_apply_with_shown_id(self):
        m, t = mk(*state(REMOTE_SAME, REMOTE_OLD))
        diff_id = m.diff(CONFIG).id
        t.queue += [*state(REMOTE_SAME, REMOTE_OLD), json_response(200, {"id": "Label_9", "name": "Receipts"}),
                    json_response(200, {"labels": [*LABELS["labels"], {"id": "Label_9", "name": "Receipts"}]}),
                    json_response(200, {"id": "f9"}), json_response(204, {})]
        out = m.apply(CONFIG, diff_id)
        self.assertEqual(out["filters_created"], ["f9"])
        self.assertEqual(out["filters_deleted"], ["f2"])
        writes = [(c["method"], c["url"].rsplit("/users/me", 1)[1]) for c in t.calls if c["method"] != "GET"]
        self.assertEqual(writes, [("POST", "/labels"), ("POST", "/settings/filters"),
                                  ("DELETE", "/settings/filters/f2")])  # creates before deletes
        body = json.loads(t.calls[-2]["body"])
        self.assertEqual(body, {"criteria": {"from": "new@example.com"}, "action": {"addLabelIds": ["Label_9"]}})

    def test_apply_refuses_another_id(self):
        m, t = mk(*state(REMOTE_SAME, REMOTE_OLD))
        with self.assertRaises(InboxButlerError):
            m.apply(CONFIG, "000000000000")
        self.assertTrue(all(c["method"] == "GET" for c in t.calls))

    def test_apply_refuses_failing_tests(self):
        c = {**CONFIG, "tests": [{"messages": [{"from": "a@example.com"}], "actions": {}}]}
        m, t = mk()
        with self.assertRaises(InboxButlerError):
            m.apply(c, "whatever")
        self.assertEqual(t.calls, [])

    def test_unknown_label_is_an_error(self):
        m, _ = mk(*state())
        with self.assertRaises(ConfigError):
            m.diff(cfg([rule({"from": "a@example.com"}, labels=["Nope"])]))

    def test_remote_unsupported_filters_are_left_alone(self):
        # gmailctl apply.go FromAPI: invalid upstream filters are ignored and the rest carries on
        odd = [{"id": "f3", "criteria": {"size": 100, "sizeComparison": "larger"},
                "action": {"addLabelIds": ["STARRED"]}},
               {"id": "f8", "criteria": {"from": "x@example.com"}, "action": {"addLabelIds": ["Label_unknown"]}},
               {"id": "f9", "criteria": {"from": "y@example.com"}, "action": {"removeLabelIds": ["STARRED"]}}]
        m, _ = mk(*state(REMOTE_SAME, *odd), *state(REMOTE_SAME, *odd))
        d = m.diff(cfg([rule({"from": "a@example.com"}, archive=True, labels=["Bills"])]))
        self.assertTrue(d.empty())
        self.assertEqual(sorted(n.split()[2].strip("'") for n in d.skipped), ["f3", "f8", "f9"])
        self.assertIn("f3", d.text())
        exported, notes = m.export()
        self.assertEqual(len(exported["rules"]), 1)
        self.assertEqual(len(notes), 3)

    def test_remote_filter_without_action_is_removed(self):
        same = cfg([rule({"from": "a@example.com"}, archive=True, labels=["Bills"])])
        base, _ = mk(*state(REMOTE_SAME))
        base_id = base.diff(same).id
        no_key = {k: v for k, v in REMOTE_EMPTY.items() if k != "action"}
        forms = [no_key, *({**REMOTE_EMPTY, "action": a} for a in (
            None, {}, {"addLabelIds": []}, {"addLabelIds": [], "removeLabelIds": []}, {"removeLabelIds": None},
            {"forward": ""}))]
        for g in forms:
            with self.subTest(action=g.get("action", "missing")):
                m, _ = mk(*state(REMOTE_SAME, g))
                d = m.diff(same)
                self.assertEqual([f.id for f in d.remove], ["f0"])
                self.assertEqual((d.add, d.skipped, d.empty()), ([], [], False))
                self.assertNotEqual(d.id, base_id)
                self.assertIn("- filter f0  from:dead@example.com  →  no action", d.text())
                self.assertIn("no action", d.as_dict()["remove"][0]["filter"])

    def test_apply_deletes_a_filter_without_action(self):
        m, t = mk(*state(REMOTE_EMPTY))
        diff_id = m.diff(cfg([])).id
        t.queue += [*state(REMOTE_EMPTY), json_response(204, {})]
        self.assertEqual(m.apply(cfg([]), diff_id)["filters_deleted"], ["f0"])
        self.assertEqual([(c["method"], c["url"].rsplit("/users/me", 1)[1]) for c in t.calls if c["method"] != "GET"],
                         [("DELETE", "/settings/filters/f0")])

    def test_apply_refuses_when_the_empty_filter_gained_an_action(self):
        m, t = mk(*state(REMOTE_EMPTY))
        d = m.diff(cfg([]))
        self.assertEqual([f.id for f in d.remove], ["f0"])
        t.queue += state({**REMOTE_EMPTY, "action": {"addLabelIds": ["STARRED"]}})
        with self.assertRaises(InboxButlerError):
            m.apply(cfg([]), d.id)
        self.assertTrue(all(c["method"] == "GET" for c in t.calls))

    def test_only_a_truly_empty_action_is_removed(self):
        # not understood is not empty: such a filter may be doing something useful
        crit = {"from": "x@example.com"}
        odd = [{"id": "g1", "criteria": crit, "action": {"newAction": "x"}},
               {"id": "g2", "criteria": crit, "action": {"addLabelIds": [], "newAction": False}},
               {"id": "g3", "criteria": crit, "action": {"addLabelIds": ["Label_unknown"]}},
               {"id": "g4", "criteria": crit, "action": {"removeLabelIds": ["STARRED"]}},
               {"id": "g5", "criteria": {"size": 100, "sizeComparison": "larger"}, "action": {}}]
        m, _ = mk(*state(REMOTE_EMPTY, *odd))
        d = m.diff(cfg([]))
        self.assertEqual([f.id for f in d.remove], ["f0"])
        self.assertEqual([n.split()[2].strip("'") for n in d.skipped], ["g1", "g2", "g3", "g4", "g5"])
        self.assertIn("unsupported action ['newAction']", d.skipped[0])

    def test_filter_without_action_is_not_exported_but_listed(self):
        m, _ = mk(*state(REMOTE_SAME, REMOTE_EMPTY))
        exported, notes = m.export()
        self.assertEqual(len(exported["rules"]), 1)
        self.assertEqual(len(notes), 1)
        self.assertIn("f0 not exported (no action", notes[0])
        F.validate(exported)

    def test_exported_config_applies(self):
        remote = [REMOTE_SAME, {"id": "f6", "criteria": {"subject": "x y", "query": "larger:5M"},
                                "action": {"addLabelIds": ["STARRED"]}}]
        m, t = mk(*state(*remote), *state(*remote))
        exported, _ = m.export()
        d = m.diff(F.validate(exported)[0])
        self.assertTrue(d.empty())
        t.queue += state(*remote)
        self.assertEqual(m.apply(F.validate(exported)[0], d.id)["filters_created"], [])

    def test_partial_apply_failure_says_what_was_done(self):
        m, t = mk(*state(REMOTE_OLD))
        c = cfg([rule({"from": "n1@example.com"}), rule({"from": "n2@example.com"})])
        diff_id = m.diff(c).id
        t.queue += [*state(REMOTE_OLD), json_response(200, {"id": "fA"}), json_response(500, {})]
        with self.assertRaises(InboxButlerError) as cm:
            m.apply(c, diff_id)
        self.assertIn("fA", str(cm.exception))
        self.assertIn("filters diff", str(cm.exception))

    def test_remote_forward_and_trash_shown_as_removed_never_exported(self):
        fwd = {"id": "f4", "criteria": {"from": "x@example.com"}, "action": {"forward": "y@example.com"}}
        trash = {"id": "f5", "criteria": {"from": "z@example.com"}, "action": {"addLabelIds": ["TRASH"]}}
        m, _ = mk(*state(fwd, trash), *state(fwd, trash))
        self.assertEqual(sorted(f.id for f in m.diff(cfg([])).remove), ["f4", "f5"])
        exported, notes = m.export()
        self.assertEqual(exported["rules"], [])
        self.assertEqual(len(notes), 2)


class Export(unittest.TestCase):
    def test_round_trip(self):
        remote = [REMOTE_SAME, REMOTE_OLD,
                  {"id": "f6", "criteria": {"from": "{a@example.com b@example.com}", "subject": "hello world",
                                            "query": "list:x", "negatedQuery": "foo", "hasAttachment": True},
                   "action": {"addLabelIds": ["IMPORTANT", "CATEGORY_SOCIAL"], "removeLabelIds": ["SPAM", "UNREAD"]}},
                  {"id": "f7", "criteria": {"to": "me@example.com"}, "action": {"removeLabelIds": ["IMPORTANT"]}}]
        m, _ = mk(*state(*remote), *state(*remote))
        exported, notes = m.export()
        self.assertEqual(notes, [])
        self.assertTrue(m.diff(F.validate(exported)[0]).empty())


if __name__ == "__main__":
    unittest.main()
