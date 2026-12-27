"""The settings view reflects an authenticated collection. It cannot change consent."""

from copy import deepcopy
from http import HTTPStatus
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
        self.client = load_in_package("donation_test", "client")
        self.api = self.client.Client("https://quest.example", "first", "secret")
        request = patch.object(self.client, "request_json")
        self.request = request.start()
        self.addCleanup(request.stop)
        self.collection = Mock()
        self.collection.get_config.return_value = ID
        self.current = True

    def choices(self):
        return self.donation.Choices(self.collection, self.api, lambda: self.current)

    def reply(self, choices, answer):
        self.request.return_value = answer
        fetch = choices.begin()
        return fetch()

    def test_device_record_does_not_count_as_verified_consent(self):
        old = {"kind": "enrolled", "disclosure": 1, "epoch": 2}
        profile = {OLD_KEY: {self.api.base: {self.api.user: record(old, old)["consent"]}}}
        before = deepcopy(profile)
        choices = self.donation.Choices(profile, self.api, lambda: self.current)
        for recipient in self.recipient:
            self.assertFalse(choices.enrolled(recipient))
        self.assertEqual(before, profile)
        self.request.assert_not_called()

    def test_only_the_collection_id_is_read_from_sync(self):
        choice = self.choices()
        self.collection.get_config.assert_called_once_with("donationCampaignCollectionId", None)
        self.request.assert_not_called()
        self.assertFalse(choice.enrolled(self.recipient.SERVER))
        self.request.return_value = record()
        fetch = choice.begin()
        choice.accept(fetch())
        self.request.assert_called_once()
        url, body, headers = self.request.call_args.args
        self.assertEqual(self.api.base + "/api/donations/first/" + ID, url)
        self.assertIsNone(body)
        self.assertEqual("Bearer " + self.api.token, headers["Authorization"])
        self.assertTrue(choice.enrolled(self.recipient.SERVER))
        self.assertTrue(choice.enrolled(self.recipient.CAMPAIGN))
        self.collection.set_config.assert_not_called()

    def test_missing_signed_out_or_malformed_id_never_requests(self):
        for value in (None, 42, False, "", ID + "/enrollment", ID.upper(), "0" * 36):
            self.collection.get_config.return_value = value
            self.assertIsNone(self.choices().begin())
        self.collection.get_config.return_value = ID
        self.api.token = ""
        self.assertIsNone(self.choices().begin())
        self.request.assert_not_called()

    def test_a_retraction_affects_only_the_recipient_in_the_response(self):
        choices = self.choices()
        for server, campaign in ((ENROLLED, OUT), (OUT, ENROLLED), (OUT, OUT), (UNDECIDED, UNDECIDED)):
            choices.accept(self.reply(choices, record(server, campaign)))
            self.assertEqual(server == ENROLLED, choices.enrolled(self.recipient.SERVER))
            self.assertEqual(campaign == ENROLLED, choices.enrolled(self.recipient.CAMPAIGN))
        self.assertEqual(4, self.request.call_count)
        for call in self.request.call_args_list:
            self.assertIsNone(call.args[1])
            self.assertIsNone(call.kwargs["method"])

    def test_failed_or_wrong_lookup_discards_preceding_success(self):
        choices = self.choices()
        for invalid in (
            None, {}, [], record()["consent"], dict(record(), id=OTHER), dict(record(), extra=1),
            {"id": ID, "consent": {"server": ENROLLED}}, record(None), record("bad"),
            record(UNDECIDED, ENROLLED), record(ENROLLED, UNDECIDED),
            record(dict(ENROLLED, epoch=1)), record(ENROLLED, dict(OUT, epoch=1)),
            record(dict(ENROLLED, disclosure=True)), record(dict(ENROLLED, disclosure="1")),
            record(dict(ENROLLED, disclosure=0)), record(dict(ENROLLED, disclosure=2**32)),
        ):
            with self.subTest(invalid=invalid):
                choices.accept(self.reply(choices, record()))
                self.assertTrue(choices.enrolled(self.recipient.SERVER))
                choices.accept(self.reply(choices, invalid))
                for recipient in self.recipient:
                    self.assertFalse(choices.enrolled(recipient))

    def test_lost_session(self):
        choices = self.choices()
        choices.accept(self.reply(choices, record()))
        self.current = False
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        self.current = True
        self.assertIsNone(choices.begin())

        choices = self.choices()
        pending = self.reply(choices, record())
        self.current = False
        choices.accept(pending)
        self.current = True
        self.assertFalse(choices.enrolled(self.recipient.SERVER))

    def test_conflicting_sync_ids(self):
        losing = self.choices()
        losing.accept(self.reply(losing, record()))
        self.assertTrue(losing.enrolled(self.recipient.SERVER))
        pending = self.reply(losing, record())

        # Sync selected another device's ID. Only a new view can read its choices.
        self.collection.get_config.return_value = OTHER
        losing.accept(pending)
        self.assertFalse(losing.enrolled(self.recipient.CAMPAIGN))
        winner = self.choices()
        winner.accept(self.reply(winner, dict(record(OUT, ENROLLED), id=OTHER)))
        self.assertFalse(winner.enrolled(self.recipient.SERVER))
        self.assertTrue(winner.enrolled(self.recipient.CAMPAIGN))

        self.collection.get_config.return_value = ID
        self.assertFalse(winner.enrolled(self.recipient.CAMPAIGN))
        losing.accept(pending)
        self.assertFalse(losing.enrolled(self.recipient.SERVER))
        self.assertIsNone(losing.begin())
        self.collection.set_config.assert_not_called()
        self.assertEqual(3, self.request.call_count)

    def test_retraction_during_sync(self):
        first, second = self.choices(), self.choices()
        for device in first, second:
            device.accept(self.reply(device, record(UNDECIDED, UNDECIDED)))
            self.assertFalse(device.enrolled(self.recipient.SERVER))
            device.accept(self.reply(device, record()))
            self.assertTrue(device.enrolled(self.recipient.SERVER))
            self.assertTrue(device.enrolled(self.recipient.CAMPAIGN))

        # Device one withdraws. Device two's earlier GET reaches it after the refresh.
        stale = self.reply(second, record())
        self.assertFalse(second.enrolled(self.recipient.SERVER))
        for device in first, second:
            device.accept(self.reply(device, record(OUT, ENROLLED)))
        second.accept(stale)
        self.assertFalse(second.enrolled(self.recipient.SERVER))
        self.assertTrue(second.enrolled(self.recipient.CAMPAIGN))

        for device in first, second:
            latest = self.reply(device, record(OUT, OUT))
            device.accept(latest)
            device.accept(stale)
            for recipient in self.recipient:
                self.assertFalse(device.enrolled(recipient))

    def test_failed_refresh(self):
        choices = self.choices()
        for error in (OSError("offline"), ValueError("invalid JSON"), self.client.ServerError(HTTPStatus.NOT_FOUND, "")):
            choices.accept(self.reply(choices, record()))
            self.assertTrue(choices.enrolled(self.recipient.SERVER))
            self.request.side_effect = error
            fetch = choices.begin()
            failed = fetch()
            self.request.side_effect = None
            self.assertIsNone(failed.answer)
            choices.accept(failed)
            for recipient in self.recipient:
                self.assertFalse(choices.enrolled(recipient))

    def test_one_reply_per_check(self):
        choices = self.choices()
        server = self.recipient.SERVER
        export = self.donation.Export.AVAILABLE
        shown = self.reply(choices, record())
        choices.accept(shown)
        self.assertTrue(choices.enrolled(server))
        stale = self.reply(choices, record())
        current = self.reply(choices, record(UNDECIDED, ENROLLED))
        with patch.object(self.donation.native_rules, "load") as load:
            for reply in shown, stale:
                self.assertFalse(choices.uploads(reply, server, 1, export))
            self.assertFalse(choices.uploads(current, server, 1, export))
            self.assertFalse(choices.uploads(self.reply(choices, None), server, 1, export))
            self.assertFalse(choices.uploads(self.reply(choices, record()), server, True, export))
            load.assert_not_called()

            # An absent, older or broken library never grants permission.
            broken = Mock(DonationRecipient=self.recipient, DonationExport=self.donation.Export)
            broken.donation_uploads.side_effect = RuntimeError("unavailable")
            for module in (None, SimpleNamespace(), broken):
                load.return_value = module
                self.assertFalse(choices.uploads(self.reply(choices, record()), server, 1, export))
            self.assertEqual(3, load.call_count)
            broken.donation_uploads.assert_called_once()

    def test_config_error_leaves_consent_unknown(self):
        choices = self.choices()
        choices.accept(self.reply(choices, record()))
        self.collection.get_config.side_effect = RuntimeError("closing")
        self.assertFalse(choices.enrolled(self.recipient.SERVER))
        self.assertIsNone(self.choices().begin())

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
            for label in (*ui.LABELS.values(), ui.SUMMARY, ui.UNAVAILABLE, ui.CHECK, ui.UNKNOWN):
                self.assertTrue(strings[label])
            self.assertIn("Jonathan Schoreels", strings[ui.SUMMARY])

    def test_check_status_is_explicit_read_only_and_bound_to_the_dialog(self):
        fake_anki(self, SimpleNamespace())
        donation = load_in_package("lookup_test", "donation")
        ui = load_in_package("lookup_test", "donation_ui")
        api = SimpleNamespace(configured=True, donation=Mock(return_value=record(ENROLLED, OUT)))
        collection = Mock()
        collection.get_config.return_value = ID
        choices = donation.Choices(collection, api, lambda: True)
        run, button, server, campaign = Mock(), Mock(), Mock(), Mock()
        with patch.object(ui, "QCheckBox", side_effect=[server, campaign]), patch.object(ui, "QPushButton", return_value=button):
            controls = ui.Controls(Mock(), choices, run)
        controls.current(True)
        run.assert_not_called()
        click = button.clicked.connect.call_args.args[0]
        click()
        button.setEnabled.assert_called_with(False)
        fetch, done = run.call_args.args
        api.donation.assert_not_called()
        done(Mock(result=fetch))
        server.setChecked.assert_called_with(True)
        campaign.setChecked.assert_called_with(False)
        button.setEnabled.assert_called_with(True)
        click()
        server.setChecked.assert_called_with(False)
        fetch, done = run.call_args.args
        controls.current(False)
        controls.current(True)
        done(Mock(result=fetch))
        server.setChecked.assert_called_with(False)
        click()
        fetch, done = run.call_args.args
        controls.close()
        server.reset_mock()
        done(Mock(result=fetch))
        server.setChecked.assert_not_called()
        collection.set_config.assert_not_called()

    def test_missing_id_or_server_support_never_offers_a_lookup(self):
        fake_anki(self, SimpleNamespace())
        donation = load_in_package("unavailable_test", "donation")
        ui = load_in_package("unavailable_test", "donation_ui")
        api = SimpleNamespace(configured=True, donation=Mock())
        collection = Mock()
        for value, run in ((None, Mock()), (ID, None)):
            collection.get_config.return_value = value
            choices = donation.Choices(collection, api, lambda: True)
            with patch.object(ui, "QPushButton") as button:
                ui.Controls(Mock(), choices, run).current(True)
                button.assert_not_called()
        api.donation.assert_not_called()

    def test_staged_connection_hides_choices_and_controls_never_write(self):
        fake_anki(self, SimpleNamespace())
        donation = load_in_package("donation_ui_test", "donation")
        ui = load_in_package("donation_ui_test", "donation_ui")
        api = SimpleNamespace(configured=True, donation=Mock())
        collection = Mock()
        collection.get_config.return_value = ID
        choices = donation.Choices(collection, api, lambda: True)
        api.donation.return_value = record(ENROLLED, OUT)
        fetch = choices.begin()
        choices.accept(fetch())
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
        api.donation.assert_called_once_with(ID)
        collection.set_config.assert_not_called()
