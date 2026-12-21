"""The settings view reflects an authenticated collection. It cannot change consent."""

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from addon_loader import fake_anki, load_in_package


ID = "7e914fb3-d4da-4a56-a549-c61c502d707f"
OTHER = "e01dc7cf-d13d-4578-8ba2-a064a97b6e4a"
ENROLLED = {"kind": "enrolled", "disclosure": 1}
OUT = {"kind": "opted_out"}
UNDECIDED = {"kind": "undecided"}
OLD_KEY = "ankiquest_donation_consent"


def record(server=ENROLLED, campaign=ENROLLED):
    return {"id": ID, "consent": {"server": server, "campaign": campaign}}


class CollectionConsent(unittest.TestCase):
    def setUp(self):
        self.donation = load_in_package("donation_test", "donation")
        self.recipient = self.donation.Recipient
        self.api = SimpleNamespace(base="https://quest.example", user="first", token="secret", configured=True, _request=Mock())
        self.collection = Mock()
        self.collection.get_config.return_value = ID
        self.current = True

    def choices(self):
        return self.donation.Choices(self.collection, self.api, lambda: self.current)

    def test_device_record_does_not_count_as_verified_consent(self):
        old = {"kind": "enrolled", "disclosure": 1, "epoch": 2}
        profile = {OLD_KEY: {self.api.base: {self.api.user: record(old, old)["consent"]}}}
        before = deepcopy(profile)
        choices = self.donation.Choices(profile, self.api, lambda: self.current)
        for recipient in self.recipient:
            self.assertFalse(choices.enrolled(recipient))
        self.assertEqual(before, profile)
        self.api._request.assert_not_called()

    def test_only_the_collection_id_is_read_from_sync(self):
        choice = self.choices()
        self.collection.get_config.assert_called_once_with("donationCampaignCollectionId", None)
        self.api._request.assert_not_called()
        self.assertFalse(choice.enrolled(self.recipient.SERVER))
        self.api._request.return_value = record()
        choice.accept(choice.fetch())
        self.api._request.assert_called_once_with("/api/donations/first/" + ID)
        self.assertTrue(choice.enrolled(self.recipient.SERVER))
        self.assertTrue(choice.enrolled(self.recipient.CAMPAIGN))
        self.collection.set_config.assert_not_called()

    def test_missing_signed_out_or_malformed_id_never_requests(self):
        for value in (None, 42, False, "", ID + "/enrollment", ID.upper(), "0" * 36):
            self.collection.get_config.return_value = value
            self.assertIsNone(self.choices().fetch())
        self.collection.get_config.return_value = ID
        self.api.configured = False
        self.assertIsNone(self.choices().fetch())
        self.api._request.assert_not_called()

    def test_a_retraction_affects_only_the_recipient_in_the_response(self):
        choices = self.choices()
        for server, campaign in ((ENROLLED, OUT), (OUT, ENROLLED), (OUT, OUT), (UNDECIDED, UNDECIDED)):
            choices.accept(record(server, campaign))
            self.assertEqual(server == ENROLLED, choices.enrolled(self.recipient.SERVER))
            self.assertEqual(campaign == ENROLLED, choices.enrolled(self.recipient.CAMPAIGN))
        self.api._request.assert_not_called()

    def test_failed_or_wrong_lookup_discards_preceding_success(self):
        choices = self.choices()
        for invalid in (
            None, {}, [], record()["consent"], dict(record(), id=OTHER), dict(record(), extra=1),
            {"id": ID, "consent": {"server": ENROLLED}}, record(None), record("bad"),
            record(dict(ENROLLED, epoch=1)), record(ENROLLED, dict(OUT, epoch=1)),
            record(dict(ENROLLED, disclosure=True)), record(dict(ENROLLED, disclosure="1")),
            record(dict(ENROLLED, disclosure=0)), record(dict(ENROLLED, disclosure=2**32)),
        ):
            with self.subTest(invalid=invalid):
                choices.accept(record())
                self.assertTrue(choices.enrolled(self.recipient.SERVER))
                choices.accept(invalid)
                for recipient in self.recipient:
                    self.assertFalse(choices.enrolled(recipient))

    def test_account_profile_or_id_change_invalidates_pending_and_visible_choices(self):
        choices = self.choices()
        choices.accept(record())
        self.current = False
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        choices.accept(record())
        self.current = True
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        choices.accept(record())
        self.collection.get_config.return_value = OTHER
        self.assertFalse(choices.enrolled(self.recipient.CAMPAIGN))
        choices.accept(record())
        self.collection.get_config.return_value = ID
        self.assertFalse(choices.enrolled(self.recipient.CAMPAIGN))

    def test_config_error_leaves_consent_unknown(self):
        choices = self.choices()
        choices.accept(record())
        self.collection.get_config.side_effect = RuntimeError("closing")
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        self.assertIsNone(self.choices().fetch())

    def test_consent_is_never_an_ankiquest_synced_setting(self):
        sync = load_in_package("donation_test", "settings_sync")
        self.assertNotIn(OLD_KEY, sync.KEYS)
        self.assertNotIn("donationCampaignCollectionId", sync.KEYS)
        self.assertIn("donation_prompt", sync.KEYS)


class Controls(unittest.TestCase):
    def test_summary_and_recipient_names_have_localized_text(self):
        fake_anki(self, SimpleNamespace())
        ui = load_in_package("donation_label_test", "donation_ui")
        language = load_in_package("donation_label_test", "language")
        for strings in (language.GERMAN, language.SPANISH, language.FRENCH, language.PORTUGUESE):
            for label in (*ui.LABELS.values(), ui.SUMMARY, ui.UNAVAILABLE):
                self.assertTrue(strings[label])
            self.assertIn("Jonathan Schoreels", strings[ui.SUMMARY])

    def test_staged_connection_hides_choices_and_controls_never_write(self):
        fake_anki(self, SimpleNamespace())
        donation = load_in_package("donation_ui_test", "donation")
        ui = load_in_package("donation_ui_test", "donation_ui")
        api = SimpleNamespace(configured=True, user="first", _request=Mock())
        collection = Mock()
        collection.get_config.return_value = ID
        choices = donation.Choices(collection, api, lambda: True)
        choices.accept(record(ENROLLED, OUT))
        server, campaign = Mock(), Mock()
        with patch.object(ui, "QCheckBox", side_effect=[server, campaign]), patch.object(ui, "tr", lambda text: text):
            controls = ui.Controls(Mock(), choices)
        controls.current(True)
        server.setChecked.assert_called_with(True)
        campaign.setChecked.assert_called_with(False)
        controls.current(False)
        for box in (server, campaign):
            box.setChecked.assert_called_with(False)
            box.setEnabled.assert_called_with(False)
            box.clicked.connect.assert_not_called()
        api._request.assert_not_called()
        collection.set_config.assert_not_called()
