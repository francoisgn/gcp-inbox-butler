import unittest

from inbox_butler.guard import API_PREFIX, GuardError, check

P = API_PREFIX


class Refused(unittest.TestCase):
    """Every way to send, forward, trash or delete mail is refused."""

    def assertRefused(self, method, path, body=None):
        with self.assertRaises(GuardError):
            check(method, P + path, body)

    def test_send_message(self):
        self.assertRefused("POST", "/messages/send")

    def test_send_draft(self):
        self.assertRefused("POST", "/drafts/send")

    def test_import_and_insert(self):
        self.assertRefused("POST", "/messages/import")
        self.assertRefused("POST", "/messages")

    def test_trash(self):
        self.assertRefused("POST", "/messages/abc/trash")
        self.assertRefused("POST", "/threads/abc/trash")

    def test_delete(self):
        self.assertRefused("DELETE", "/messages/abc")
        self.assertRefused("DELETE", "/threads/abc")
        self.assertRefused("POST", "/messages/batchDelete")
        self.assertRefused("DELETE", "/drafts/abc")

    def test_trash_or_spam_label(self):
        for label in ("TRASH", "SPAM"):
            self.assertRefused("POST", "/messages/abc/modify", {"addLabelIds": [label]})
            self.assertRefused("POST", "/threads/abc/modify", {"addLabelIds": ["X", label]})
            self.assertRefused("POST", "/messages/batchModify", {"ids": ["a"], "addLabelIds": [label]})

    def test_forwarding_settings(self):
        self.assertRefused("POST", "/settings/forwardingAddresses")
        self.assertRefused("PUT", "/settings/autoForwarding")
        self.assertRefused("POST", "/settings/sendAs")
        self.assertRefused("POST", "/settings/delegates")

    def test_filter_forward_or_trash(self):
        self.assertRefused("POST", "/settings/filters",
                           {"criteria": {"from": "x"}, "action": {"forward": "a@b.c"}})
        self.assertRefused("POST", "/settings/filters",
                           {"criteria": {"from": "x"}, "action": {"addLabelIds": ["TRASH"]}})

    def test_label_delete_not_in_v0(self):
        self.assertRefused("DELETE", "/labels/Label_1")

    def test_other_user_or_unknown_path(self):
        with self.assertRaises(GuardError):
            check("GET", "/gmail/v1/users/someone@example.com/messages")
        self.assertRefused("GET", "/messages/abc/../../settings")

    def test_control_characters(self):
        self.assertRefused("GET", "/messages/abc\n")
        self.assertRefused("GET", "/messages/abc\r\nX-Injected: 1")

    def test_normalize(self):
        from inbox_butler.guard import normalize
        self.assertEqual(normalize(P + "/drafts/?x=1"), P + "/drafts")


class Allowed(unittest.TestCase):
    def test_reads(self):
        for path in ("/messages", "/messages/abc", "/messages/abc/attachments/x_1",
                     "/threads", "/threads/abc", "/labels", "/settings/filters", "/profile"):
            check("GET", P + path)

    def test_query_string_ignored(self):
        check("GET", P + "/messages?q=from:foo&maxResults=5")

    def test_drafts(self):
        check("POST", P + "/drafts", {"message": {"raw": "..."}})
        check("PUT", P + "/drafts/r123", {"message": {"raw": "..."}})

    def test_labels_and_archive(self):
        check("POST", P + "/messages/abc/modify", {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]})
        check("POST", P + "/threads/abc/modify", {"removeLabelIds": ["UNREAD"]})

    def test_filters(self):
        check("POST", P + "/settings/filters",
              {"criteria": {"from": "x"}, "action": {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]}})
        check("DELETE", P + "/settings/filters/f1")


if __name__ == "__main__":
    unittest.main()
