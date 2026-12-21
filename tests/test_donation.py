"""Donation controls in a build without a donation export."""

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from addon_loader import fake_anki, load_in_package


def api(server="https://quest.example", name="first", token="secret"):
    return SimpleNamespace(base=server, user=name, token=token, configured=bool(server and name and token))


class Preferences(unittest.TestCase):
    def setUp(self):
        self.donation = load_in_package("donation_test", "donation")
        self.recipient = self.donation.Recipient
        self.key = self.donation.PROFILE_KEY
        self.profile = {}
        self.account = api()
        self.current = True

    def choices(self, profile=None, account=None):
        return self.donation.Choices(
            self.profile if profile is None else profile,
            self.account if account is None else account,
            lambda: self.current,
        )

    def populate(self, record=None):
        if record is None:
            record = {
                "server": {"kind": "enrolled", "disclosure": 1, "epoch": 4},
                "campaign": {"kind": "enrolled", "disclosure": 1, "epoch": 4},
            }
        self.profile[self.key] = {self.account.base: {self.account.user: record}}
        return record

    def test_no_consent_is_created_without_a_previous_enrollment(self):
        choices = self.choices()
        for recipient in self.recipient:
            self.assertFalse(choices.enrolled(recipient))
            self.assertFalse(choices.stop(recipient))
        self.assertEqual({}, self.profile)

    def test_saved_opt_out_only_changes_selected_recipient(self):
        original = deepcopy(self.populate())
        choices = self.choices()
        self.assertTrue(choices.enrolled(self.recipient.SERVER))
        self.assertTrue(choices.enrolled(self.recipient.CAMPAIGN))
        self.assertTrue(choices.stop(self.recipient.SERVER))

        kept = self.profile[self.key][self.account.base][self.account.user]
        self.assertEqual({"kind": "opted_out"}, kept["server"])
        self.assertEqual(original["campaign"], kept["campaign"])
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        self.assertTrue(choices.enrolled(self.recipient.CAMPAIGN))
        self.assertNotIn(self.account.token, str(self.profile))

    def test_records_are_scoped_by_profile_server_and_username(self):
        self.populate()
        accounts = (
            self.choices({}, self.account),
            self.choices(account=api(server="https://elsewhere.test")),
            self.choices(account=api(name="another")),
            self.choices(account=api(token="")),
        )
        for choice in accounts:
            for recipient in self.recipient:
                self.assertFalse(choice.enrolled(recipient))
                self.assertFalse(choice.stop(recipient))
        self.assertTrue(self.choices().enrolled(self.recipient.SERVER))

    def test_obsolete_or_malformed_records_are_never_enrollment(self):
        for record in (
            {"kind": "enrolled", "disclosure": 1},
            {"server": {"kind": "enrolled", "disclosure": 1}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": True, "epoch": 0}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": 1, "epoch": False}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": 1, "epoch": -1}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": 1, "epoch": 2**63}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": 0, "epoch": 0}, "campaign": {"kind": "undecided"}},
            {"server": {"kind": "enrolled", "disclosure": 1, "epoch": 0, "token": "unknown"}, "campaign": {"kind": "undecided"}},
        ):
            with self.subTest(record=record):
                self.populate(record)
                before = deepcopy(self.profile)
                choices = self.choices()
                self.assertFalse(choices.enrolled(self.recipient.SERVER))
                self.assertFalse(choices.stop(self.recipient.SERVER))
                self.assertEqual(before, self.profile)

    def test_zero_epoch_is_a_valid_saved_choice_but_not_upload_permission(self):
        self.populate({"server": {"kind": "enrolled", "disclosure": 1, "epoch": 0}, "campaign": {"kind": "undecided"}})
        choices = self.choices()
        self.assertTrue(choices.enrolled(self.recipient.SERVER))
        self.assertFalse(choices.enrolled(self.recipient.CAMPAIGN))

    def test_stale_account_or_profile_cannot_change_consent(self):
        self.populate()
        choices = self.choices()
        before = deepcopy(self.profile)
        self.current = False
        self.assertFalse(choices.stop(self.recipient.SERVER))
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        self.assertEqual(before, self.profile)

    def test_consent_is_never_an_ankiquest_synced_setting(self):
        sync = load_in_package("donation_test", "settings_sync")
        self.assertNotIn(self.key, sync.KEYS)
        self.assertIn("donation_prompt", sync.KEYS)


class _Box:
    def __init__(self, title):
        self.title = title
        self.enabled = False
        self.checked = False
        self.action = None
        self.clicked = SimpleNamespace(connect=self.connect)

    def connect(self, callback):
        self.action = callback

    def setObjectName(self, value):
        self.name = value

    def setToolTip(self, value):
        self.tooltip = value

    def setChecked(self, value):
        self.checked = value

    def setEnabled(self, value):
        self.enabled = value

    def click(self, checked):
        self.checked = checked
        self.action(checked)


class Controls(unittest.TestCase):
    def setUp(self):
        fake_anki(self, SimpleNamespace())
        self.donation = load_in_package("donation_ui_test", "donation")
        self.ui = load_in_package("donation_ui_test", "donation_ui")
        self.layout = Mock()
        self.profile = {}
        self.account = api()
        self.current = True
        self.choices = self.donation.Choices(self.profile, self.account, lambda: self.current)

    def controls(self):
        with patch.object(self.ui, "QCheckBox", _Box), patch.object(self.ui, "tr", lambda text: text):
            controller = self.ui.Controls(self.layout, self.choices)
        boxes = {widget.name: widget for (widget,), _ in self.layout.addWidget.call_args_list if isinstance(widget, _Box)}
        return controller, boxes["ankiquest_donation_server"], boxes["ankiquest_donation_campaign"]

    def test_unavailable_switches_cannot_create_consent_even_if_clicked(self):
        controls, server, campaign = self.controls()
        controls.current(True)
        for box in (server, campaign):
            self.assertFalse(box.enabled)
            self.assertFalse(box.checked)
            # Even a direct invocation of a disabled switch's old callback never enrolls.
            box.click(True)
            self.assertFalse(box.checked)
            self.assertFalse(box.enabled)
        self.assertEqual({}, self.profile)

    def test_offline_stop_is_independent_and_staged_accounts_are_disabled(self):
        self.profile[self.donation.PROFILE_KEY] = {
            self.account.base: {self.account.user: {
                "server": {"kind": "enrolled", "disclosure": 1, "epoch": 2},
                "campaign": {"kind": "enrolled", "disclosure": 1, "epoch": 2},
            }}
        }
        controls, server, campaign = self.controls()
        controls.current(True)
        self.assertTrue(server.checked and server.enabled)
        self.assertTrue(campaign.checked and campaign.enabled)

        controls.current(False)
        self.assertFalse(server.checked or server.enabled)
        self.assertFalse(campaign.checked or campaign.enabled)
        server.click(False)
        self.assertTrue(self.choices.enrolled(self.donation.Recipient.SERVER))

        controls.current(True)
        server.click(False)
        self.assertFalse(server.checked or server.enabled)
        self.assertTrue(campaign.checked and campaign.enabled)
        self.current = False
        campaign.click(False)
        self.assertFalse(campaign.checked or campaign.enabled)
        self.assertEqual(
            {"kind": "enrolled", "disclosure": 1, "epoch": 2},
            self.profile[self.donation.PROFILE_KEY][self.account.base][self.account.user]["campaign"],
        )
