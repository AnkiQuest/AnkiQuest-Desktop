"""Real social controls with server fixtures and manually ordered replies."""
from concurrent.futures import Future
from copy import deepcopy
from http import HTTPStatus
import json
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from aqt.qt import QLabel, QMessageBox, QPushButton, Qt, QTimer
from addon_loader import load_in_package
from qt_support import app, finish, main_window, queue

ui = load_in_package("social_qt", "social_ui")
client = load_in_package("social_qt", "client")
EXAMPLES = Path(__file__).resolve().parents[1] / "tests/api-examples"
UPLOAD_FIRST = "Study and sync once to see how others are doing."


class Social(unittest.TestCase):
    def setUp(self):
        self.tasks, self.calls = [], []
        self.people = json.loads((EXAMPLES / "social.json").read_text(encoding="utf-8"))
        self.goals = json.loads((EXAMPLES / "challenges.json").read_text(encoding="utf-8"))
        future = int(time.time() * 1000) + 86_400_000
        for goal in self.goals["challenges"]:
            goal["end_at"] = future
        self.goals["weekly_suggestion"]["expires_at"] = future
        self.mw = main_window(queue(self.tasks))
        self.api = client.Client("https://quest.test", "hill", "secret")
        self.api._request = self.request
        self.changed = Mock()
        self.addon = SimpleNamespace(mw=self.mw, client=lambda: self.api, change_visibility=Mock(
            side_effect=lambda api, work, done: self.mw.taskman.run_in_background(work, done)))
        self.window = ui._Window(self.addon, self.changed)
        self.window._dialog.show()

    def tearDown(self):
        self.window._close()
        self.mw.close()
        app.processEvents()

    def request(self, path, body=None):
        self.calls.append((path, deepcopy(body)))
        if path.startswith("/api/invites/"):
            return {"name": path.rsplit("/", 1)[1], "members": 4}
        if path.startswith("/api/social/"):
            if body and body["action"] == "visibility":
                self.people["public"] = body["public"]
            if body and body["action"] == "befriend":
                self.people["incoming"] = []
                self.people["friends"].append({"user": body["user"], "display": "Ana"})
            return deepcopy(self.people)
        return deepcopy(self.goals)

    def finish(self, index=0, error=None):
        finish(self.tasks, index, error)

    def loaded(self):
        self.finish()
        self.finish()

    def test_blocking_is_optional_confirmed_and_reversible(self):
        self.loaded()
        tree = self.window._people_tree
        tree.setCurrentItem(tree.topLevelItem(1).child(0))
        button = self.window._person_buttons[2]
        self.assertTrue(button.isHidden())
        with patch.object(ui.home, "known_features", return_value={"block"}):
            self.window._person_selected()
            self.assertFalse(button.isHidden())
            self.assertEqual("Block", button.text())
            with patch.object(self.window, "_confirm_block", return_value=False):
                button.click()
            self.assertFalse(self.tasks)
            with patch.object(self.window, "_confirm_block", return_value=True):
                button.click()
                button.click()
            self.assertEqual(1, len(self.tasks))
            self.people["blocked"] = self.people.pop("incoming")
            self.finish()
            self.assertIn(("/api/social/hill", {"action": "block", "user": "ana"}), self.calls)
            self.finish()
            tree.setCurrentItem(tree.topLevelItem(4).child(0))
            undo = self.window._person_buttons[0]
            self.assertEqual("Unblock", undo.text())
            undo.click()
            self.people["blocked"] = []
            self.finish()
            self.assertIn(("/api/social/hill", {"action": "unblock", "user": "ana"}), self.calls)
            self.assertEqual(4, tree.topLevelItemCount())

    def test_block_controls_fit_and_the_real_question_defaults_to_cancel(self):
        with patch.object(ui.home, "known_features", return_value={"block"}):
            self.loaded()
            tree = self.window._people_tree
            tree.setCurrentItem(tree.topLevelItem(1).child(0))
            app.processEvents()
            buttons = self.window._person_buttons
            self.assertEqual(["Accept request", "Decline request", "Block"], [b.text() for b in buttons])
            for index, button in enumerate(buttons):
                self.assertTrue(button.isVisible())
                self.assertGreaterEqual(button.width(), button.minimumSizeHint().width())
                self.assertTrue(button.parentWidget().rect().contains(button.geometry()))
                for other in buttons[:index]:
                    self.assertFalse(button.geometry().intersects(other.geometry()))

            seen = []

            def answer():
                question = app.activeModalWidget()
                if not isinstance(question, QMessageBox):
                    if question is not None:
                        question.close()
                    return
                cancel = question.button(QMessageBox.StandardButton.Cancel)
                seen.append((question.text(), question.textFormat(), question.defaultButton() == cancel))
                if len(seen) == 1:
                    cancel.click()
                else:
                    block = next((b for b in question.buttons() if b.text() == "Block"), None)
                    (block or cancel).click()

            for allowed in (False, True):
                QTimer.singleShot(0, answer)
                self.assertEqual(allowed, self.window._confirm_block("ana"))
            self.assertEqual(2, len(seen))
            for text, form, safe_default in seen:
                self.assertIn("Block ana?", text)
                self.assertIn("friendship", text)
                self.assertEqual(Qt.TextFormat.PlainText, form)
                self.assertTrue(safe_default)
            self.assertFalse(self.tasks)

    def test_translated_block_controls_fit_and_allow_keyboard_focus(self):
        translate = ui.tr
        with patch.object(ui.home, "known_features", return_value={"block"}):
            self.loaded()
            self.window._dialog.resize(640, 580)
            tree = self.window._people_tree
            tree.setCurrentItem(tree.topLevelItem(1).child(0))
            buttons = self.window._person_buttons
            labels = ["Accept request", "Decline request", "Block"]
            for language in ("en", "es", "de", "fr", "pt"):
                with self.subTest(language=language), patch("anki.lang.current_lang", language):
                    self.window._person_selected()
                    app.processEvents()
                    self.assertEqual([translate(key, language) for key in labels], [b.text() for b in buttons])
                    if language != "en":
                        self.assertNotEqual("Block", buttons[-1].text())
                    for index, button in enumerate(buttons):
                        self.assertTrue(button.isVisible() and button.isEnabled())
                        self.assertTrue(button.focusPolicy() & Qt.FocusPolicy.TabFocus)
                        self.assertGreaterEqual(button.width(), button.minimumSizeHint().width())
                        self.assertTrue(button.parentWidget().rect().contains(button.geometry()))
                        for other in buttons[:index]:
                            self.assertFalse(button.geometry().intersects(other.geometry()))
            self.assertFalse(self.tasks)

    def test_group_block_rechecks_the_player_and_session_after_confirmation(self):
        with patch.object(ui.home, "known_features", return_value={"block"}):
            self.loaded()
            window = self.window
            window._groups.setCurrentIndex(window._groups.findData(1))
            window._members.setCurrentItem(window._members.topLevelItem(1))
            self.assertTrue(window._member_block.isHidden())
            window._members.setCurrentItem(window._members.topLevelItem(0))
            self.assertFalse(window._member_block.isHidden())
            self.assertEqual("Block", window._member_block.text())

            def switch(_user):
                self.api = client.Client("https://quest.test", "other", "different")
                return True

            with patch.object(window, "_confirm_block", side_effect=switch):
                window._member_block.click()
            self.assertFalse(self.tasks)
            self.assertFalse([body for _, body in self.calls if body])

    def test_incoming_request_accepts_once_and_redraws_from_the_answer(self):
        self.loaded()
        tree = self.window._people_tree
        tree.setCurrentItem(tree.topLevelItem(1).child(0))
        self.assertEqual("Accept request", self.window._person_buttons[0].text())
        self.window._person_buttons[0].click()
        self.window._person_buttons[0].click()
        self.assertEqual(1, len(self.tasks))
        self.finish()
        self.assertEqual(0, tree.topLevelItem(1).childCount())
        self.assertEqual(2, tree.topLevelItem(0).childCount())
        writes = [body for _, body in self.calls if body]
        self.assertEqual([{"action": "befriend", "user": "ana"}], writes)
        self.changed.assert_called_once_with()

    def test_visibility_failure_keeps_the_servers_choice_and_its_error(self):
        self.loaded()
        self.window._public.click()
        self.assertIs(self.api, self.addon.change_visibility.call_args.args[0], "after this account's earlier writes")
        self.assertEqual(1, len(self.tasks))
        self.finish(error=client.ServerError(HTTPStatus.FORBIDDEN, "This profile cannot change now."))
        self.assertTrue(self.window._public.isChecked())
        self.assertIn("This profile cannot change now.", self.window._status.text())

    def test_report_follows_the_selected_person_and_group(self):
        self.assertIsNone(self.window._profile_report, "the release gate is off")
        self.assertIsNone(self.window._group_report, "the release gate is off")
        with patch.object(ui.reports, "available", return_value=True):
            self.window._close()
            self.tasks.clear()
            self.window = window = ui._Window(self.addon, self.changed)
            self.loaded()
            tree = window._people_tree
            self.assertTrue(window._profile_report.isHidden())
            tree.setCurrentItem(tree.topLevelItem(0).child(0))
            self.assertFalse(window._profile_report.isHidden())
            self.assertEqual(ui.reports.profile(self.api, "friend"), window._profile_source())

            # Only someone else's group can be reported.
            for group, hidden in ((2, False), (1, True)):
                window._groups.setCurrentIndex(window._groups.findData(group))
                self.assertEqual(hidden, window._group_report.isHidden())

    def test_group_owner_controls_do_not_offer_removing_yourself(self):
        self.loaded()
        self.window._groups.setCurrentIndex(self.window._groups.findData(2))
        self.assertFalse(self.window._rename.isEnabled())
        self.assertFalse(self.window._new_invite.isEnabled())
        self.window._groups.setCurrentIndex(self.window._groups.findData(1))
        self.assertTrue(self.window._rename.isEnabled())
        self.window._members.setCurrentItem(self.window._members.topLevelItem(1))
        self.assertFalse(self.window._remove.isEnabled())
        self.window._members.setCurrentItem(self.window._members.topLevelItem(0))
        self.window._remove.click()
        self.finish()
        self.assertIn(("/api/social/hill", {"action": "remove", "group": 1, "member": "ana"}), self.calls)

    def test_invite_preview_must_match_the_current_input_before_joining(self):
        self.loaded()
        self.window._invite_field.setText("first-code")
        self.window._preview_invite()
        self.window._invite_field.setText("second-code")
        self.window._preview_invite()
        self.finish(1)
        self.finish(0)
        self.assertIn("second-code", self.window._invite_status.text())
        self.window._join.click()
        self.finish()
        self.assertIn(("/api/social/hill", {"action": "join", "invite": "second-code"}), self.calls)

    def test_late_reads_after_close_or_account_switch_do_not_render(self):
        self.api = client.Client("https://quest.test", "ana", "different")
        self.finish()
        self.assertEqual(0, self.window._people_tree.topLevelItemCount())
        self.window._close()
        self.finish()
        self.assertEqual(0, self.window._goals._table.topLevelItemCount())

    def test_locked_goals_say_to_study_and_sync_first(self):
        self.goals["locked"] = "upload_first"
        self.loaded()
        self.assertEqual([UPLOAD_FIRST], self.goal_notes())

        # The first answer after an upload leaves `locked` out and hides the line.
        del self.goals["locked"]
        self.window._goals._load()
        self.finish()
        self.assertEqual([], self.goal_notes())

    def goal_notes(self):
        # The friend goals view's shown lines that say why progress shows 0.
        page = self.window._goals._page
        return [label.text() for label in page.findChildren(QLabel)
                if not label.isHidden() and label.text() == UPLOAD_FIRST]

    def test_goal_invitation_actions_and_weekly_dismiss_use_server_routes(self):
        self.loaded()
        goals = self.window._goals
        goals._table.setCurrentItem(goals._table.topLevelItem(0))
        self.assertEqual("Accept invitation", goals._buttons[0].text())
        goals._buttons[0].click()
        self.finish()
        self.assertIn(("/api/community/challenges/hill/4", {"action": "accept"}), self.calls)
        goals._weekly_buttons[1].click()
        self.finish()
        self.assertIn(("/api/community/challenges/hill/weekly", {"action": "dismiss", "week_start": self.goals["weekly_suggestion"]["week_start"]}), self.calls)

    def test_creator_retries_the_same_payload_with_the_same_request_id(self):
        self.loaded()
        goals = self.window._goals
        goals._new()
        creator = goals._creator
        creator._recipients.item(0).setCheckState(Qt.CheckState.Checked)
        creator._save.click()
        work, done = self.tasks.pop()
        work()
        failed = Future()
        failed.set_exception(OSError("response lost"))
        done(failed)
        creator._save.click()
        self.finish()
        writes = [body for path, body in self.calls if body and path == "/api/community/challenges/hill"]
        self.assertEqual(2, len(writes))
        self.assertEqual(writes[0], writes[1])
        self.assertTrue(writes[0]["start_when_ready"])
        self.assertFalse(creator._dialog.isVisible())

    def test_reopening_a_goal_during_a_write_cannot_replace_its_request(self):
        self.loaded()
        goals = self.window._goals
        goals._table.setCurrentItem(goals._table.topLevelItem(0))
        goals._buttons[0].click()
        goals._load()
        self.assertEqual(1, len(self.tasks))
        self.assertTrue(self.window._busy())
        self.finish()
        self.assertFalse(self.window._busy())
        self.assertTrue(self.window._tabs.isEnabled())

    def test_a_late_get_does_not_overwrite_a_social_change(self):
        self.finish(1)
        old_work, old_done = self.tasks.pop()
        old_answer = Future()
        old_answer.set_result(old_work())
        self.window._username.setText("new-friend")
        self.window._add.click()
        self.finish()
        old_done(old_answer)
        friends = self.window._people["friends"]
        self.assertIn("new-friend", [row["user"] for row in friends])

    def test_closed_or_replaced_profiles_ignore_pending_changes(self):
        self.loaded()
        self.window._public.click()
        self.mw.pm.profile = {}
        self.finish()
        self.changed.assert_not_called()
        self.window._close()
        self.assertFalse(self.window._dialog.isVisible())

    def test_closing_the_window_closes_a_creator_with_a_pending_save(self):
        self.loaded()
        goals = self.window._goals
        goals._new()
        creator = goals._creator
        creator._recipients.item(0).setCheckState(Qt.CheckState.Checked)
        creator._save.click()
        self.window._close()
        self.finish()
        self.assertFalse(creator._dialog.isVisible())
        self.assertEqual({}, self.window._jobs)

    def test_challenge_inbox_button_uses_native_route_and_checks_account(self):
        inbox_ui = load_in_package("social_qt", "inbox_ui")
        route, read = Mock(), Mock()
        context = inbox_ui.Context(self.window._dialog, self.api, "aki", lambda: self.api,
                                   Mock(), route, Mock())
        context.mark_read = read
        entry = {"id": 7, "sender": "ana", "challenge_id": 4, "title": "Invitation"}
        row = inbox_ui._row(entry, context)
        button = next(button for button in row.findChildren(QPushButton) if button.text() == "View friend goal")
        button.click()
        route.assert_called_once_with("/community#challenge-4")
        read.assert_called_once()
        self.api = client.Client("https://quest.test", "other", "new")
        button.click()
        route.assert_called_once()
        row.close()


if __name__ == "__main__":
    unittest.main()
