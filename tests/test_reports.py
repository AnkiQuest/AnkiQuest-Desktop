"""Reports accept only one source, a fixed reason and a reporter-only receipt."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from addon_loader import FakeApi, load_in_package

reports = load_in_package("aq_reports", "reports")
RECEIPT = "a" * 64
PATH = "/api/reports/member%20name"


class Reports(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi({PATH: {"receipt": RECEIPT}, PATH + "/" + RECEIPT: None})
        self.api.user = "member%20name"
        self.api.name = "member name"
        self.api.configured = True
        self.entry = dict(kind="message", id=12, sender="other", body="private", reply_to={"body": "original"})
        self.source = reports.notification(self.api, self.entry)
        self.reason = reports.Reason.HARASSMENT

    def test_release_refuses_even_an_advertising_server(self):
        package = __import__("aq_reports")
        home = SimpleNamespace(known_features=lambda api: {"reports"})
        with patch.object(package, "home", home, create=True):
            self.assertFalse(reports.available(self.api))
            with self.assertRaises(ValueError):
                reports.history(self.api)
            with self.assertRaises(ValueError):
                reports.send(self.api, self.source, self.reason)
            with self.assertRaises(ValueError):
                reports.withdraw(self.api, RECEIPT)
            with patch.object(reports, "_ENABLED", True):
                self.assertTrue(reports.available(self.api))
                home.known_features = lambda api: None
                self.assertFalse(reports.available(self.api))
                home.known_features = lambda api: {"messages"}
                self.assertFalse(reports.available(self.api))
        self.assertEqual(self.api.sent, [])

    def test_history_keeps_only_submitted_times_and_private_receipts(self):
        item = {"receipt": RECEIPT, "submitted": 1780000000000, "source": "private"}
        self.api.answers[PATH] = {"reports": [item]}
        with patch.object(reports, "available", return_value=True):
            row, = reports.history(self.api)
            self.assertEqual(self.api.sent, [(PATH, None, None)])
            self.assertEqual(row.receipt, RECEIPT)
            self.assertEqual(row.submitted, item["submitted"])
            self.assertNotIn(RECEIPT, repr(row))
            self.assertFalse(hasattr(row, "source"))
            self.api.answers[PATH] = {"reports": []}
            self.assertEqual(reports.history(self.api), [])

    def test_untrusted_or_duplicate_choices_do_not_reach_withdrawal(self):
        item = {"receipt": RECEIPT, "submitted": 1780000000000}
        with patch.object(reports, "available", return_value=True):
            for rows in (None, {}, [None], [item, item], [dict(item, receipt="../")],
                         [dict(item, submitted=False)], [dict(item, submitted=-1)],
                         [dict(item, submitted="1")], [dict(item, submitted=2**63)]):
                self.api.answers[PATH] = {"reports": rows}
                with self.assertRaises(ValueError):
                    reports.history(self.api)
        self.assertTrue(all(call == (PATH, None, None) for call in self.api.sent))

    def test_source_excludes_self_and_expired_invitations(self):
        self.assertIsNone(reports.profile(self.api, self.api.name))
        self.assertIsNone(reports.group({"id": 8, "owner": True}))
        for invalid in (dict(sender=""), dict(sender=self.api.name), dict(id=True), dict(id=-1),
                        dict(kind="completion"), dict(kind="group_invite", action_required=True),
                        dict(kind="group_invite", action_required=False, group=9)):
            self.assertIsNone(reports.notification(self.api, dict(self.entry, **invalid)))
        for kind in ("message", "reply", "group_invite"):
            item = dict(self.entry, kind=kind, action_required=True, group=9)
            self.assertEqual(reports.notification(self.api, item), self.source)

    def test_send_only_a_reference_and_reason_then_withdraw(self):
        choices = [(self.source, {"notification": 12}), (reports.profile(self.api, "other"), {"profile": "other"}),
                   (reports.group({"id": 8, "owner": False, "name": "private"}), {"group": 8})]
        with patch.object(reports, "available", return_value=True):
            for source, expected in choices:
                with self.subTest(source=expected):
                    receipt = reports.send(self.api, source, self.reason)
                    self.assertEqual(receipt, RECEIPT)
                    self.assertEqual(self.api.sent[-1], (PATH, {"source": expected, "reason": "harassment"}, None))
                    reports.withdraw(self.api, receipt)
                    self.assertEqual(self.api.sent[-1], (PATH + "/" + RECEIPT, None, "DELETE"))

    def test_reject_unknown_reason_and_malformed_receipts(self):
        with patch.object(reports, "available", return_value=True):
            with self.assertRaises(ValueError):
                reports.send(self.api, self.source, "custom")
            self.assertEqual(self.api.sent, [])
            for receipt in ("", None, True, "../", "a" * 63, "a" * 65, "G" * 64, "a" * 63 + "/"):
                self.api.answers[PATH] = {"receipt": receipt}
                with self.assertRaises(ValueError):
                    reports.send(self.api, self.source, self.reason)
                with self.assertRaises(ValueError):
                    reports.withdraw(self.api, receipt)
            self.assertTrue(all(path == PATH for path, _, _ in self.api.sent))
