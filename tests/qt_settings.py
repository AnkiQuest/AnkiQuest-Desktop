"""Real Qt checks of the settings dialog, run by test_qt_windows.py."""

from copy import deepcopy
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from aqt.qt import QCheckBox, QComboBox, QDialog, QGroupBox, QLabel, QLineEdit, QPushButton, QScrollArea, QTextDocument, QTimer

from addon_loader import load_in_package
from qt_support import app, complete, finish, queue, run_now, stand_in


ui = load_in_package("settings_qt", "ui")
preferences = load_in_package("settings_qt", "preferences")
_weekday = preferences._weekday
ui.tr = preferences.tr = lambda text: text


class Settings(unittest.TestCase):
    def setUp(self):
        self.config = {"url": "https://example.test", "user": "sam", "token": "token"}
        self.decks = {"nudges": True, "celebrations": False, "global_leaderboard": True, "decks": []}
        self.posts = []
        self.reminders = dict.fromkeys(preferences._REMINDERS, False)
        self.reminders.update(reminder_hour=20, quiet_start=22, quiet_end=9, daily_limit=2)
        self.api = SimpleNamespace(
            configured=True, user="sam", _request=self.request,
            deck_settings=lambda: deepcopy(self.decks), companion=lambda: "ankilope",
            set_companion=lambda value: self.posts.append(("companion", value)),
        )
        self.mw = stand_in(run_now)

    def request(self, path, body=None):
        if body is not None:
            self.posts.append((path, body))
            return {}
        if "/streak-freezes/" in path:
            return {"enabled": True, "rest_days": [6]}
        if "/community/reminders/" in path:
            return deepcopy(self.reminders)
        if "/deck-subscriptions/" in path:
            return {"enabled": True, "senders": [], "unsubscribed_senders": []}
        if "/decks/" in path:
            return deepcopy(self.decks)
        raise AssertionError(path)

    def button(self, dialog, text):
        return next(widget for widget in dialog.findChildren(QPushButton) if widget.text() == text)

    def group(self, dialog, title):
        return next(widget for widget in dialog.findChildren(QGroupBox) if widget.title() == title)

    def checkbox(self, dialog, text):
        return next(widget for widget in dialog.findChildren(QCheckBox) if widget.text() == text)

    def open(self, action, on_account=None, on_companion=None, on_two_factor=None, **options):
        errors = []

        def interact():
            dialog = app.activeModalWidget()
            try:
                self.assertIsInstance(dialog, QDialog)
                action(dialog)
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, interact)
        values = ui.settings_dialog(
            None, self.config, Mock(), Mock(), on_account=on_account, on_two_factor=on_two_factor,
            extra=lambda dialog, groups: preferences.section(dialog, groups, self.mw, self.api, on_companion=on_companion),
            **options,
        )
        if errors:
            raise errors[0]
        return values

    def test_four_groups_scroll_with_save_outside_the_scroll_area(self):
        def inspect(dialog):
            self.assertEqual(
                ["Account", "Notify me about", "Sharing", "App and privacy"],
                [group.title() for group in dialog.findChildren(QGroupBox)],
            )
            scroll = dialog.findChild(QScrollArea, "ankiquest_settings_scroll")
            self.assertIsNotNone(scroll)
            self.assertLess(dialog.height(), dialog.screen().availableGeometry().height())
            self.assertLess(dialog.width(), dialog.screen().availableGeometry().width())
            self.assertFalse(scroll.isAncestorOf(self.button(dialog, "Save")))
            dialog.reject()

        self.assertIsNone(self.open(inspect))
        self.assertEqual([], self.posts)

    def test_donation_controls_are_visible_but_cannot_enroll(self):
        def inspect(dialog):
            self.button(dialog, "Data").click()
            for recipient in ("server", "campaign"):
                box = dialog.findChild(QCheckBox, "ankiquest_donation_" + recipient)
                self.assertIsNotNone(box)
                self.assertTrue(box.isVisible())
                self.assertFalse(box.isChecked())
                self.assertFalse(box.isEnabled())
                box.click()
                self.assertFalse(box.isChecked())
            dialog.reject()

        self.assertIsNone(self.open(inspect))
        self.assertEqual([], self.posts)

    def test_read_only_lookup_in_the_data_section(self):
        donation = load_in_package("settings_qt", "donation")
        collection = Mock()
        collection.get_config.return_value = "7e914fb3-d4da-4a56-a549-c61c502d707f"
        self.api.donation = Mock(return_value={
            "id": collection.get_config.return_value,
            "consent": {"server": {"kind": "enrolled", "disclosure": 1}, "campaign": {"kind": "opted_out"}},
        })
        choices = donation.Choices(collection, self.api, lambda: True)
        tasks = []

        def inspect(dialog):
            self.button(dialog, "Data").click()
            check = dialog.findChild(QPushButton, "ankiquest_donation_check")
            server = dialog.findChild(QCheckBox, "ankiquest_donation_server")
            campaign = dialog.findChild(QCheckBox, "ankiquest_donation_campaign")
            self.assertTrue(check.isVisible())
            self.assertEqual([], tasks)
            check.click()
            self.assertFalse(check.isEnabled())
            finish(tasks)
            self.assertTrue(server.isChecked())
            self.assertFalse(campaign.isChecked())
            self.assertFalse(server.isEnabled())
            self.assertFalse(campaign.isEnabled())
            check.click()
            self.assertFalse(server.isChecked())
            finish(tasks, error=OSError("offline"))
            self.assertFalse(server.isChecked())
            self.assertTrue(check.isEnabled())
            check.click()
            dialog.reject()

        self.assertIsNone(self.open(inspect, donation_choices=choices, donation_run=queue(tasks)))
        finish(tasks)
        self.assertFalse(choices.verified())
        self.assertEqual([], self.posts)

    def test_no_field_shows_the_token_and_saving_keeps_it(self):
        def edit(dialog):
            fields = dialog.findChildren(QLineEdit)
            self.assertNotIn("token", [field.text() for field in fields])
            self.assertNotIn(QLineEdit.EchoMode.Password, [field.echoMode() for field in fields])
            self.button(dialog, "Save").click()

        self.assertEqual("token", self.open(edit)["token"])

    def test_signing_out_clears_the_token(self):
        values = self.open(lambda dialog: self.button(dialog, "Sign out").click())
        self.assertEqual(("", "", ""), (values["url"], values["user"], values["token"]))

    def test_up_to_two_rest_days_are_saved(self):
        def edit(dialog):
            boxes = [self.checkbox(dialog, _weekday(day)) for day in range(1, 8)]
            self.assertEqual([6], [day for day, box in enumerate(boxes, 1) if box.isChecked()])
            boxes[6].click()
            self.assertFalse(boxes[0].isEnabled())
            self.assertTrue(boxes[5].isEnabled())
            dialog.accept()

        self.open(edit)
        self.assertIn(("/api/streak-freezes/sam", {"rest_days": [6, 7]}), self.posts)

    def test_freeze_warning_precedes_saving_an_opt_out(self):
        def edit(dialog):
            freeze = self.checkbox(dialog, "Streak protection")
            self.assertIn("whole history", freeze.toolTip())
            note = next(label for label in dialog.findChildren(QLabel) if "three daily quests" in label.text())
            original = note.text()
            freeze.click()
            self.assertIn("whole history", note.text())
            self.assertIn("restores them", note.text())
            freeze.click()
            self.assertEqual(original, note.text())
            dialog.reject()

        self.open(edit)
        self.assertEqual([], self.posts)

    def test_reminder_hours_follow_language_and_keep_numeric_values(self):
        for code, clock in (("en_US", "8:00"), ("de_DE", "20:00")):
            def inspect(dialog):
                box = dialog.findChild(QComboBox, "ankiquest_reminder_hour")
                self.assertIn(clock, box.currentText())
                self.assertEqual(20, box.currentData())
                if code == "en_US":
                    self.assertIn("PM", box.currentText())
                dialog.reject()

            with self.subTest(language=code), patch("anki.lang.current_lang", code):
                self.open(inspect)
        self.assertEqual([], self.posts)

    def test_builds_without_updates_show_no_update_settings(self):
        self.config["update_channel"] = "nightly"

        def inspect(dialog):
            labels = [widget.text() for widget in dialog.findChildren(QLabel)]
            self.assertIn("Version: addon-11", labels)
            self.assertIn("Updates: none", labels)
            self.assertNotIn("Update channel", labels)
            self.assertIsNone(dialog.findChild(QComboBox, "ankiquest_update_channel"))
            dialog.accept()

        with patch.object(ui.updates, "installed", return_value={"release": 11, "nightly": 0, "commit": "abc"}), \
                patch.object(ui.updates, "SOURCE", ui.updates.UpdateSource.NONE):
            values = self.open(inspect)
        self.assertEqual("nightly", values["update_channel"])

    def test_github_builds_offer_the_update_channel(self):
        self.config["update_channel"] = "nightly"

        def inspect(dialog):
            labels = [widget.text() for widget in dialog.findChildren(QLabel)]
            self.assertIn("Updates: github", labels)
            self.assertIn("Update channel", labels)
            channel = dialog.findChild(QComboBox, "ankiquest_update_channel")
            self.assertEqual("nightly", channel.currentData())
            channel.setCurrentIndex(0)
            dialog.accept()

        with patch.object(ui.updates, "SOURCE", ui.updates.UpdateSource.GITHUB):
            values = self.open(inspect)
        self.assertEqual("stable", values["update_channel"])

    def test_credits_shigeyuki_for_anki_tan(self):
        def inspect(dialog):
            credit = dialog.findChild(QLabel, "ankiquest_anki_tan_credit")
            self.assertIs(credit.parent(), self.group(dialog, "App and privacy"))
            document = QTextDocument()
            document.setHtml(credit.text())
            self.assertEqual("Anki-tan by Shigeyuki, CC BY-SA 4.0.", document.toPlainText())
            links = re.findall(r'href="([^"]+)"', credit.text())
            self.assertEqual([
                "https://shigeyukey.github.io/shige-addons-wiki/Anki-tan.html",
                "https://www.patreon.com/Shigeyuki",
                "https://creativecommons.org/licenses/by-sa/4.0/",
            ], links)
            self.assertTrue(credit.openExternalLinks())
            dialog.reject()

        self.open(inspect)

    def test_reads_server_choices_and_saves_only_changed_fields(self):
        def edit(dialog):
            self.assertTrue(self.checkbox(dialog, "Show me on the global leaderboard").isChecked())
            self.assertTrue(self.checkbox(dialog, "Nudge me when a place, my best day or the next level is within reach").isChecked())
            self.assertFalse(self.checkbox(dialog, "Celebrate achievements, streak milestones and personal bests").isChecked())
            self.checkbox(dialog, "Show me on the global leaderboard").setChecked(False)
            self.button(dialog, "Save").click()

        self.assertEqual(self.config["user"], self.open(edit)["user"])
        self.assertEqual([("/api/decks/sam", {"global_leaderboard": False})], self.posts)

    def test_an_older_server_hides_the_global_switch_and_gets_no_new_field(self):
        self.decks.pop("global_leaderboard")

        def edit(dialog):
            global_choice = self.checkbox(dialog, "Show me on the global leaderboard")
            self.assertFalse(global_choice.isVisible())
            self.checkbox(dialog, "Celebrate achievements, streak milestones and personal bests").setChecked(True)
            self.button(dialog, "Save").click()

        self.open(edit)
        self.assertEqual([("/api/decks/sam", {"celebrations": True})], self.posts)

    def test_companion_button_opens_the_picker_and_settings_save_no_companion(self):
        opened = []

        def edit(dialog):
            self.assertIsNone(dialog.findChild(QComboBox, "ankiquest_companion"))
            dialog.findChild(QPushButton, "ankiquest_companion").click()
            self.button(dialog, "Save").click()

        self.open(edit, on_companion=lambda: opened.append(True))
        self.assertEqual([True], opened)
        self.assertEqual([], self.posts)

    def test_account_switch_does_not_save_old_server_choices(self):
        account = {"url": "https://another.test", "user": "other", "token": "new-token"}

        def edit(dialog):
            self.checkbox(dialog, "Show me on the global leaderboard").setChecked(False)
            self.button(dialog, "Switch account…").click()
            self.assertFalse(self.checkbox(dialog, "Show me on the global leaderboard").isEnabled())
            self.assertFalse(self.button(dialog, "Upload everything again").isEnabled())
            self.button(dialog, "Save").click()

        values = self.open(edit, on_account=lambda _url: account)
        self.assertEqual(account, {key: values[key] for key in account})
        self.assertEqual([], self.posts)

    def test_two_factor_opens_the_website(self):
        opened = []

        def press(dialog):
            self.button(dialog, "Two-factor authentication…").click()
            self.assertIn("Set it up or turn it off on the website.", [label.text() for label in dialog.findChildren(QLabel)])
            dialog.reject()

        self.open(press, on_two_factor=opened.append)
        self.assertEqual(["https://example.test"], opened)

    def test_sign_in_asks_for_the_code_when_the_server_wants_one(self):
        sent, errors = [], []

        def submit(values, finish):
            sent.append(dict(values))
            if len(sent) == 1:
                finish(None, "Enter the code from your authenticator app.", ui.Ask.CODE)
            else:
                finish({"url": values["url"], "user": values["user"], "token": "device-token"}, None)

        def interact():
            dialog = app.activeModalWidget()
            try:
                fields = dialog.findChildren(QLineEdit)
                code = dialog.findChild(QLineEdit, "ankiquest_sign_in_code")
                self.assertFalse(code.isVisibleTo(dialog), "hidden until asked")
                fields[1].setText("ana")
                fields[2].setText("right password")
                self.button(dialog, "Sign in").click()
                self.assertTrue(code.isVisibleTo(dialog))
                self.assertIn("Enter the code from your authenticator app.", [label.text() for label in dialog.findChildren(QLabel)])
                code.setText(" 123456 ")
                self.button(dialog, "Sign in").click()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, interact)
        answer = ui.account_dialog(None, "https://example.test", submit)
        if errors:
            raise errors[0]
        self.assertEqual("device-token", answer["token"])
        self.assertEqual(["", "123456"], [values["code"] for values in sent])

    def test_editing_the_credentials_drops_the_asked_code(self):
        sent, errors = [], []

        def submit(values, finish):
            sent.append(dict(values))
            finish(None, "Enter the code from your authenticator app.", ui.Ask.CODE)

        def interact():
            dialog = app.activeModalWidget()
            try:
                fields = dialog.findChildren(QLineEdit)
                code = dialog.findChild(QLineEdit, "ankiquest_sign_in_code")
                fields[1].setText("ana")
                fields[2].setText("right password")

                # Each edit asks again with a fresh code field: server, username, create-account mode.
                edits = (
                    lambda: fields[0].setText("https://other.test"),
                    lambda: fields[1].setText("bea"),
                    lambda: self.checkbox(dialog, "Create a new account").setChecked(True),
                )
                for edit in edits:
                    self.button(dialog, "Create account" if sent and sent[-1]["new"] else "Sign in").click()
                    code.setText("123456")
                    edit()
                    self.assertFalse(code.isVisibleTo(dialog), "hidden after the edit")
                    self.assertEqual("", code.text())
                self.button(dialog, "Create account").click()
                dialog.reject()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, interact)
        ui.account_dialog(None, "https://example.test", submit)
        if errors:
            raise errors[0]
        self.assertEqual(["", "", "", ""], [values["code"] for values in sent])

    def test_creating_an_account_asks_for_a_public_profile_unticked(self):
        sent, errors = [], []

        def submit(values, finish):
            sent.append(dict(values))
            finish({"url": values["url"], "user": values["user"], "token": "device-token"}, None)

        def interact():
            dialog = app.activeModalWidget()
            try:
                public = dialog.findChild(QCheckBox, "ankiquest_sign_in_public")
                self.assertFalse(public.isVisibleTo(dialog), "hidden while signing in")
                self.checkbox(dialog, "Create a new account").setChecked(True)
                self.assertTrue(public.isVisibleTo(dialog), "shown while creating")
                self.assertFalse(public.isChecked(), "unticked by default")
                self.assertIn(
                    "Anyone can open your profile and you are listed on the global leaderboard.",
                    [label.text() for label in dialog.findChildren(QLabel)],
                )
                public.setChecked(True)
                fields = dialog.findChildren(QLineEdit)
                fields[1].setText("ana")
                fields[2].setText("long enough pw")
                self.button(dialog, "Create account").click()

                # A refused submit keeps the dialog open; fail now instead of waiting on it.
                self.assertFalse(dialog.isVisible(), "submit did not close the dialog")
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, interact)
        ui.account_dialog(None, "https://example.test", submit)
        if errors:
            raise errors[0]
        self.assertTrue(sent[0]["new"])
        self.assertIs(ui.Profile.PUBLIC, sent[0]["profile"], "the ticked answer is sent")

    def test_the_unsaved_profile_choice_offers_a_retry(self):
        texts, errors = [], []

        def interact(button):
            box = app.activeModalWidget()
            try:
                texts.append(box.text())
                self.button(box, button).click()
            except Exception as error:
                errors.append(error)
                box.reject()

        answers = []
        for button in ("Try again", "Later"):
            QTimer.singleShot(0, lambda button=button: interact(button))
            answers.append(ui.ask_profile_retry(None, ui.Profile.PRIVATE))
        for button in ("Make public", "Later"):
            QTimer.singleShot(0, lambda button=button: interact(button))
            answers.append(ui.ask_profile_retry(None, ui.Profile.PUBLIC))
        if errors:
            raise errors[0]
        self.assertIn("did not save your Public profile choice", texts[0])
        self.assertIn("Make public", texts[2])
        self.assertEqual([True, False, True, False], answers)

    def test_sync_switch_is_on_by_default_and_saved_for_this_device(self):
        def turn_off(dialog):
            box = self.checkbox(dialog, "Sync settings")
            self.assertTrue(box.isChecked())
            self.assertIs(box.parent(), self.group(dialog, "App and privacy"))
            box.setChecked(False)
            self.button(dialog, "Save").click()

        self.assertIs(False, self.open(turn_off)["sync_settings"])
        self.config["sync_settings"] = False

        def keep(dialog):
            self.assertFalse(self.checkbox(dialog, "Sync settings").isChecked())
            self.button(dialog, "Save").click()

        self.assertIs(False, self.open(keep)["sync_settings"])

    def test_reduce_motion_is_off_by_default_and_stays_on_this_device(self):
        def turn_on(dialog):
            box = self.checkbox(dialog, "Reduce motion")
            self.assertFalse(box.isChecked())
            self.assertIs(box.parent(), self.group(dialog, "App and privacy"))
            box.setChecked(True)
            self.button(dialog, "Save").click()

        self.assertIs(True, self.open(turn_on)["reduce_motion"])
        self.config["reduce_motion"] = True

        def keep(dialog):
            self.assertTrue(self.checkbox(dialog, "Reduce motion").isChecked())
            self.button(dialog, "Save").click()

        self.assertIs(True, self.open(keep)["reduce_motion"])

    def test_reminders_off_disables_local_warning_and_every_server_kind(self):
        self.reminders.update(gentle_daily=True, urgent_streak=True)

        def edit(dialog):
            self.checkbox(dialog, "Reminders").setChecked(False)
            self.button(dialog, "Save").click()

        values = self.open(edit)
        self.assertEqual(0, values["streak_hours"])
        saved = self.posts[0][1]
        self.assertFalse(any(saved[key] for key in preferences._REMINDERS))
        self.assertEqual(20, saved["reminder_hour"])

    def test_reminders_on_enables_both_and_timing_preserves_remote_changes(self):
        self.config["streak_hours"] = 0

        def edit(dialog):
            self.checkbox(dialog, "Reminders").setChecked(True)
            dialog.findChild(QComboBox, "ankiquest_reminder_hour").setCurrentIndex(19)
            self.reminders["daily_limit"] = 4
            self.button(dialog, "Save").click()

        self.assertEqual(2, self.open(edit)["streak_hours"])
        saved = self.posts[0][1]
        self.assertTrue(all(saved[key] for key in preferences._REMINDERS))
        self.assertEqual((19, 4), (saved["reminder_hour"], saved["daily_limit"]))

    def test_timing_only_preserves_other_reminder_toggles(self):
        def edit(dialog):
            dialog.findChild(QComboBox, "ankiquest_quiet_end").setCurrentIndex(8)
            self.reminders["weekly_recap"] = True
            self.button(dialog, "Save").click()

        self.open(edit)
        saved = self.posts[0][1]
        self.assertTrue(saved["weekly_recap"])
        self.assertFalse(saved["gentle_daily"])
        self.assertEqual(8, saved["quiet_end"])

    def test_account_switch_drops_reminder_edits(self):
        def edit(dialog):
            self.checkbox(dialog, "Reminders").setChecked(False)
            dialog.findChild(QComboBox, "ankiquest_reminder_hour").setCurrentIndex(10)
            self.button(dialog, "Switch account…").click()
            self.assertFalse(dialog.findChild(QComboBox, "ankiquest_reminder_hour").isEnabled())
            self.button(dialog, "Save").click()

        self.open(edit, on_account=lambda _: {"url": "https://example.test", "user": "other", "token": "new"})
        self.assertEqual([], self.posts)

    def test_late_reminder_read_does_not_enable_the_staged_accounts_controls(self):
        pending = []
        self.mw.taskman.run_in_background = queue(pending)

        def edit(dialog):
            self.button(dialog, "Switch account…").click()
            for work, done in pending:
                run_now(work, done)
            self.assertFalse(dialog.findChild(QComboBox, "ankiquest_reminder_hour").isEnabled())
            self.button(dialog, "Save").click()

        self.open(edit, on_account=lambda _: {"url": "https://example.test", "user": "other", "token": "new"})
        self.assertEqual([], self.posts)

    def test_cancel_does_not_save_server_changes(self):
        def edit(dialog):
            self.checkbox(dialog, "Show me on the global leaderboard").setChecked(False)
            dialog.reject()

        self.assertIsNone(self.open(edit))
        self.assertEqual([], self.posts)

    def test_save_before_choices_arrive_keeps_the_server_values(self):
        pending = []
        self.mw.taskman.run_in_background = queue(pending)
        self.open(lambda dialog: self.button(dialog, "Save").click())
        self.assertEqual(2, len(pending), "Only the two reads may be scheduled")
        for work, done in pending:
            run_now(work, done)
        self.assertEqual([], self.posts)

    def test_deck_picker_only_selects_decks_and_people(self):
        errors = []

        def inspect():
            dialog = app.activeModalWidget()
            try:
                labels = [box.text() for box in dialog.findChildren(QCheckBox)]
                self.assertFalse(any("Nudge" in label or "Celebrate" in label for label in labels))
                dialog.accept()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, inspect)
        values = ui.deck_dialog(None, self.decks)
        if errors:
            raise errors[0]
        self.assertEqual(([], [], [], None, None), values)


class ReportHistory(unittest.TestCase):
    def setUp(self):
        from aqt.qt import QVBoxLayout

        self.parent = QDialog()
        self.addCleanup(self.parent.close)
        self.layout = QVBoxLayout(self.parent)
        self.ui = load_in_package("settings_qt", "reports_ui")
        self.tasks, self.current = [], True
        self.api = SimpleNamespace(user="member", configured=True, _request=Mock())
        self.run = queue(self.tasks)

    def history(self):
        gate = patch.object(self.ui.reports, "available", return_value=True)
        gate.start()
        self.addCleanup(gate.stop)
        self.ui.settings(self.parent, self.layout, self.api, lambda: self.current, self.run)
        self.parent.show()
        self.assertEqual([], self.tasks)
        self.parent.findChild(QPushButton).click()
        return self.parent.findChild(QDialog)

    def test_no_button_without_the_gate(self):
        self.ui.settings(self.parent, self.layout, self.api, lambda: True, self.run)
        self.assertEqual([], self.parent.findChildren(QPushButton))

    def test_load_retry_and_withdraw_only_the_selected_report(self):
        dialog = self.history()
        first, second = "a" * 64, "b" * 64
        self.api._request.return_value = {"reports": [
            {"receipt": first, "submitted": 1780000000000},
            {"receipt": second, "submitted": 1779999999000},
        ]}
        finish(self.tasks, error=OSError(first))
        self.assertNotIn(first, " ".join(label.text() for label in dialog.findChildren(QLabel)))
        action = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Refresh")
        action.click()
        finish(self.tasks)
        self.api._request.assert_called_once_with("/api/reports/member")
        choices = dialog.findChild(QComboBox)
        self.assertEqual(choices.count(), 2)
        self.assertNotIn(second, choices.itemText(1))
        self.assertNotEqual(choices.itemText(0), choices.itemText(1))
        self.assertFalse(action.isEnabled())
        choices.setCurrentIndex(1)
        self.assertEqual([], self.tasks)
        self.assertIn("Withdraw this report?", [v.text() for v in dialog.findChildren(QLabel)])
        action.click()
        action.click()
        self.assertEqual(1, len(self.tasks))
        finish(self.tasks)
        self.api._request.assert_called_with("/api/reports/member/" + second, method="DELETE")
        self.assertTrue(action.isHidden())

    def test_switching_accounts_drops_the_queued_request(self):
        dialog = self.history()
        self.current = False
        complete(self.tasks.pop())
        self.api._request.assert_not_called()
        dialog._report._check_owner()
        self.assertFalse(dialog.isVisible())


class DisplayName(unittest.TestCase):
    def setUp(self):
        from aqt.qt import QVBoxLayout

        self.parent = QDialog()
        self.addCleanup(self.parent.close)
        self.layout = QVBoxLayout(self.parent)
        self.api = SimpleNamespace(display_name=Mock(return_value="Sam"), set_display_name=Mock(return_value="Sam Lee"))
        self.current = True
        self.saved = []

    def section(self, run=run_now):
        ui.display_name_section(
            self.parent, self.layout, stand_in(run).taskman, self.api, lambda: self.current, self.saved.append,
        )
        self.parent.show()
        return self.parent.findChild(QPushButton, "ankiquest_display_edit")

    def editor(self, run=run_now):
        self.section(run).click()
        dialog = self.parent.findChild(QDialog)
        save = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Save")
        return dialog, dialog.findChild(QLineEdit), save

    def test_username_requires_password_and_uses_server_answer(self):
        self.api.name = "sam"
        self.api.sign_in_methods = Mock(return_value={"account": True, "password": True})
        self.api.set_username = Mock(return_value="sam_2")
        ui.username_section(
            self.parent, self.layout, stand_in(run_now).taskman, self.api,
            lambda: self.current, self.saved.append, Mock(),
        )
        self.parent.show()
        self.parent.findChild(QPushButton, "ankiquest_username_edit").click()
        dialog = self.parent.findChild(QDialog)
        field, password = dialog.findChildren(QLineEdit)
        self.assertEqual("sam", field.text())
        self.assertEqual(QLineEdit.EchoMode.Password, password.echoMode())
        field.setText(" Sam_2 ")
        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Save")
        button.click()
        self.api.set_username.assert_not_called()
        password.setText("example password")
        button.click()
        self.api.set_username.assert_called_once_with("sam_2", "example password")
        self.assertEqual(self.saved, ["sam_2"])

    def test_refusal_keeps_text_and_the_next_save_uses_the_confirmed_value(self):
        dialog, field, save = self.editor()
        self.assertEqual(field.text(), "Sam")
        field.setText("😀" * 41)
        save.click()
        self.api.set_display_name.assert_not_called()
        field.setText("  Sam Lee  ")
        self.api.set_display_name.side_effect = ValueError("<server refusal>")
        save.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(field.text(), "  Sam Lee  ")
        self.assertTrue(any("<server refusal>" in label.text() for label in dialog.findChildren(QLabel)))
        self.api.set_display_name.side_effect = None
        save.click()
        self.api.set_display_name.assert_called_with("Sam Lee")
        self.assertEqual(self.saved, ["Sam Lee"])
        self.assertFalse(dialog.isVisible())

    def test_clear_restores_username(self):
        dialog, field, save = self.editor()
        self.api.set_display_name.return_value = "sam"
        field.clear()
        save.click()
        self.api.set_display_name.assert_called_once_with("")
        self.assertEqual(self.saved, ["sam"])

    def test_a_late_reply_is_ignored_after_switching_profiles(self):
        pending = []
        edit = self.section(queue(pending))
        finish(pending)
        edit.click()
        dialog = self.parent.findChild(QDialog)
        dialog.findChild(QLineEdit).setText("New")
        save = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Save")
        save.click()
        self.assertFalse(save.isEnabled())
        self.current = False
        finish(pending)
        self.assertEqual(self.saved, [])

    def test_configuration_only_player_has_no_editor(self):
        self.api.display_name.return_value = None
        self.assertFalse(self.section().isVisible())


class Countdowns(unittest.TestCase):
    """The countdown list saves every change at once, in the stored order, and shows it by date."""

    def setUp(self):
        self.countdowns = load_in_package("settings_qt", "countdowns")
        self.dialog_ui = load_in_package("settings_qt", "countdowns_ui")
        self.dialog_ui.tr = lambda text: text
        self.saved = []
        today = self.countdowns.parse_date("2026-11-19")
        items = [
            self.countdowns.Event("Driving theory", "2026-12-01", None),
            self.countdowns.Event("Spanish exam", "2026-11-25", "Spanish::A1"),
        ]
        self.dialog = self.dialog_ui.CountdownsDialog(None, items, ["Spanish::A1"], today, self.saved.append)
        self.list = self.dialog.findChild(self.dialog_ui.QListWidget, "ankiquest_countdowns")

    def tearDown(self):
        self.dialog.deleteLater()

    def rows(self):
        return [self.list.item(row).text() for row in range(self.list.count())]

    def test_rows_are_in_date_order(self):
        self.assertEqual(
            ["2026-11-25 · Spanish exam in 6 days · Spanish::A1", "2026-12-01 · Driving theory in 12 days"],
            self.rows(),
        )

    def test_add_edit_and_delete_save_the_whole_list(self):
        new = self.countdowns.Event("Biology test", "2026-11-20", None)
        with patch.object(self.dialog_ui, "_event_dialog", return_value=new):
            self.dialog._new()
        self.assertEqual("2026-11-20 · Biology test tomorrow", self.rows()[0])

        # The first row is the Biology test; editing keeps its place in the stored list.
        self.list.setCurrentRow(0)
        renamed = self.countdowns.Event("Biology exam", "2026-11-20", None)
        with patch.object(self.dialog_ui, "_event_dialog", return_value=renamed):
            self.dialog._edit()
        self.list.setCurrentRow(1)
        self.dialog._remove()
        self.assertEqual(
            [
                [
                    {"name": "Driving theory", "date": "2026-12-01", "deck": None},
                    {"name": "Spanish exam", "date": "2026-11-25", "deck": "Spanish::A1"},
                    {"name": "Biology test", "date": "2026-11-20", "deck": None},
                ],
                [
                    {"name": "Driving theory", "date": "2026-12-01", "deck": None},
                    {"name": "Spanish exam", "date": "2026-11-25", "deck": "Spanish::A1"},
                    {"name": "Biology exam", "date": "2026-11-20", "deck": None},
                ],
                [
                    {"name": "Driving theory", "date": "2026-12-01", "deck": None},
                    {"name": "Biology exam", "date": "2026-11-20", "deck": None},
                ],
            ],
            self.saved,
        )

    def test_a_cancelled_form_saves_nothing(self):
        with patch.object(self.dialog_ui, "_event_dialog", return_value=None):
            self.dialog._new()
        self.assertEqual([], self.saved)

    def test_a_full_list_offers_no_new_form(self):
        self.dialog._items = [self.countdowns.Event("Exam %d" % n, "2026-12-01", None) for n in range(self.countdowns.MAX_EVENTS)]
        with patch.object(self.dialog_ui, "_tell") as tell, patch.object(self.dialog_ui, "_event_dialog") as form:
            self.dialog._new()
        form.assert_not_called()
        tell.assert_called_once()
        self.assertEqual([], self.saved)


if __name__ == "__main__":
    unittest.main()
