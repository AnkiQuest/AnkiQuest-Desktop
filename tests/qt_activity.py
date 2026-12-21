"""Real inbox widgets receive replies after close, reload and account changes."""
from concurrent.futures import Future
from copy import deepcopy
import gc
from http import HTTPStatus
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from aqt.qt import QComboBox, QCoreApplication, QDialog, QEvent, QLabel, QLineEdit, QPushButton, Qt
from addon_loader import load_in_package
from qt_support import app, complete, finish, main_window

ui = load_in_package("activity_qt", "inbox_ui")
client = load_in_package("activity_qt", "client")
EXAMPLES = Path(__file__).resolve().parents[1] / "tests/api-examples"


class Activity(unittest.TestCase):
    def setUp(self):
        self.tasks = []
        self.parent = main_window()
        self.api = client.Client("https://quest.test", "hill", "secret")
        self.page = {"items": [{"id": 4, "title": "Friend", "body": "Hello", "sender": "ana"}],
                     "unread_count": 7, "action_count": 2, "latest_id": 4, "next_before": None}
        self.api._request = Mock(side_effect=lambda *_args: deepcopy(self.page))
        self.run = lambda work, done: self.tasks.append((work, done))
        self.dialog = ui._build(self.parent, self.api, "aki", lambda: self.api, self.run, Mock(), Mock())
        self.dialog.show()

    def tearDown(self):
        try:
            self.dialog.close()
        except RuntimeError:
            pass
        self.parent.close()
        app.processEvents()

    def finish(self, index=0, error=None):
        finish(self.tasks, index, error)

    def test_reports_require_confirmation_and_use_the_received_item(self):
        self.page["items"][0]["kind"] = "message"
        self.dialog.reload()
        self.finish()
        self.assertNotIn("Report", [b.text() for b in self.dialog.findChildren(QPushButton)])

        with patch.object(ui.reports, "available", return_value=True):
            self.dialog.reload()
            self.finish()
            row = self.dialog._inbox._rows.itemAt(0).widget()
            report = next(b for b in row.findChildren(QPushButton) if b.text() == "Report")
            self.api._request = Mock(return_value={"receipt": "a" * 64})
            report.click()
            dialog = self.dialog.findChild(QDialog)
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
            self.assertFalse(buttons["Send report"].isEnabled())
            dialog.findChild(QComboBox).setCurrentIndex(1)
            self.assertEqual(self.tasks, [])
            buttons["Send report"].click()
            buttons["Send report"].click()
            self.assertEqual(len(self.tasks), 1)
            self.finish(error=OSError("private"))
            self.assertTrue(buttons["Send report"].isEnabled())
            self.assertNotIn("private", " ".join(label.text() for label in dialog.findChildren(QLabel)))
            buttons["Send report"].click()
            self.finish()
            self.api._request.assert_called_once_with("/api/reports/hill",
                                                      {"source": {"notification": 4}, "reason": "harassment"})
            buttons["Withdraw report"].click()
            self.finish()
            self.api._request.assert_called_with("/api/reports/hill/" + "a" * 64, method="DELETE")
            self.assertTrue(buttons["Withdraw report"].isHidden())

    def test_report_does_not_follow_an_account_switch(self):
        with patch.object(ui.reports, "available", return_value=True):
            self.page["items"][0]["kind"] = "message"
            self.dialog.reload()
            self.finish()
            row = self.dialog._inbox._rows.itemAt(0).widget()
            next(b for b in row.findChildren(QPushButton) if b.text() == "Report").click()
            dialog = self.dialog.findChild(QDialog)
            dialog.findChild(QComboBox).setCurrentIndex(0)
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Send report").click()
            original = self.api
            original._request.reset_mock()
            self.api = client.Client("https://quest.test", "else", "new")
            self.api._request = Mock()
            complete(self.tasks.pop())
            original._request.assert_not_called()
            self.api._request.assert_not_called()

    def test_a_late_load_cannot_touch_a_deleted_dialog(self):
        self.dialog.reload()
        self.dialog.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.finish()

    def test_a_late_read_receipt_cannot_mutate_another_accounts_row(self):
        entry = {"id": 4}
        changed = Mock()
        self.dialog.context.mark_read(entry, changed)
        self.api = client.Client("https://quest.test", "ana", "new")
        self.finish()
        self.assertNotIn("read_at", entry)
        changed.assert_not_called()

    def test_the_same_account_in_a_new_profile_gets_a_new_window(self):
        ui.state["dialog"] = self.dialog
        self.parent.pm.profile = {}
        opened = ui.inbox_dialog(self.parent, self.api, "aki", lambda: self.api, self.run, Mock(), Mock())
        self.assertIsNot(self.dialog, opened)
        opened.close()

    def test_pages_append_without_duplicates_and_keep_global_counts(self):
        self.page["next_before"] = 4
        self.dialog.reload()
        self.finish()
        window = self.dialog._inbox
        self.assertIn("7 unread", window._counts.text())
        window._more.click()
        self.page["items"] = [{"id": 3, "title": "Older"}, deepcopy(self.page["items"][0])]
        self.page["next_before"] = None
        self.finish()
        self.assertEqual([4, 3], [row["id"] for row in window._page.items])
        self.assertFalse(window._more.isVisible())
        self.assertIn("before=4", self.api._request.call_args.args[0])

    def test_a_received_share_displays_its_optional_note_as_plain_text(self):
        share = {"kind": "share", "sender": "ana", "title": "Ana shared a win", "body": "I conquered a card!"}
        note = "  A month of practice!\n<b>At last</b>  "
        self.page["items"] = [
            dict(share, id=5, note=note),
            dict(share, id=4),
            dict(share, id=3, note=" \t\n "),
            dict(share, id=2, note=None),
            dict(share, id=1, note=""),
        ]
        self.dialog.reload()
        self.finish()

        self.api._request.assert_called_once_with("/api/activity/hill?limit=50")
        rows = self.dialog._inbox._rows
        with_note = rows.itemAt(0).widget().findChildren(QLabel)
        notes = [label for label in with_note if label.text() == note]
        self.assertEqual(1, len(notes), "the recipient should see the sender’s note once")
        shown = notes[0]
        self.assertEqual(Qt.TextFormat.PlainText, shown.textFormat())
        self.assertTrue(shown.wordWrap())
        self.assertIn(share["body"], [label.text() for label in with_note])
        original_labels = [label.text() for label in with_note if label is not shown]
        for index, variant in enumerate(("missing", "whitespace", "null", "empty"), start=1):
            with self.subTest(note=variant):
                labels = rows.itemAt(index).widget().findChildren(QLabel)
                self.assertEqual(original_labels, [label.text() for label in labels])

    def test_the_recorded_share_shows_the_senders_note(self):
        # The recipient's activity as the server records it (activity_share_note.json).
        self.page = json.loads((EXAMPLES / "activity_share_note.json").read_text("utf-8"))
        self.dialog.reload()
        self.finish()

        note = self.page["items"][0]["note"]
        labels = [label.text() for label in self.dialog.findChildren(QLabel)]
        self.assertEqual(1, labels.count(note))

    def test_a_received_note_cannot_appear_after_switching_accounts(self):
        self.page["items"] = [{"id": 4, "kind": "share", "sender": "ana", "note": "Just for you"}]
        self.dialog.reload()
        self.api = client.Client("https://quest.test", "other", "other-token")
        self.finish()
        self.assertIsNone(self.dialog._inbox._page)
        self.assertNotIn("Just for you", [label.text() for label in self.dialog.findChildren(QLabel)])

    def test_old_filter_replies_cannot_replace_the_new_filter(self):
        window = self.dialog._inbox
        self.dialog.reload()
        work, done = self.tasks.pop()
        old = Future()
        old.set_result(work())
        window._category.setCurrentIndex(2)
        self.page["items"] = [{"id": 8, "title": "New filter"}]
        self.finish()
        done(old)
        self.assertEqual(8, window._page.items[0]["id"])

    def test_mark_all_uses_the_displayed_latest_id_and_reloads_new_arrivals(self):
        self.dialog.reload()
        self.finish()
        window = self.dialog._inbox
        window._every.click()
        window._every.click()
        self.assertEqual(1, len(self.tasks))
        self.page["latest_id"] = 9
        self.page["items"] = [{"id": 9, "title": "New arrival"}]
        self.finish()
        self.assertEqual({"through": 4}, self.api._request.call_args.args[1])
        self.finish()
        self.assertNotIn("read_at", window._page.items[0])

    def test_a_reply_after_rows_are_replaced_cannot_touch_deleted_controls(self):
        self.dialog.reload()
        self.finish()
        context = self.dialog.context._row_context()
        status, finished = QLabel(), Mock()
        entry = {"id": 4, "sender": "ana"}
        panel = ui._reply_panel(entry, context, status, finished)
        panel.findChild(QLineEdit).setText("Thanks")
        send = next(button for button in panel.findChildren(QPushButton) if button.text() == "Send")
        send.click()
        send.click()
        self.assertEqual(1, len(self.tasks))
        self.dialog._inbox._render()
        panel.deleteLater()
        status.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.finish()
        finished.assert_not_called()
        self.assertNotIn("replied", entry)
        self.assertEqual(1, len(self.tasks), "a successful write refreshes the current rows after an intervening render")

    def test_recap_line_breaks_and_already_cheered_state_survive_rendering(self):
        context = self.dialog.context._row_context()
        recap = ui._row({"id": 4, "kind": "reminder_weekly_recap", "body": "12 reviews.\nThree study days."}, context)
        self.assertIn("12 reviews.\nThree study days.", [label.text() for label in recap.findChildren(QLabel)])
        row = ui._row({"id": 5, "kind": "share", "sender": "ana", "reacted": True}, context)
        cheer = next(button for button in row.findChildren(QPushButton) if "Cheered" in button.text())
        self.assertFalse(cheer.isEnabled())
        recap.close()
        row.close()

    def test_late_images_cannot_repopulate_a_closed_accounts_cache(self):
        ui.state["pictures"] = {}
        with patch.object(ui.share, "download_image", return_value=b"png"):
            label = ui._thumbnail("https://quest.test/share/test.png", self.dialog.context._row_context())
            self.dialog.close()
            self.finish()
        self.assertEqual({}, ui.state["pictures"])
        label.close()

    def test_a_read_receipt_refreshes_server_counts_and_the_deck_list_badge(self):
        self.dialog.reload()
        self.finish()
        changed = self.dialog.context._after_change = Mock()
        context = self.dialog.context._row_context()
        context.mark_read(self.dialog._inbox._page.items[0], Mock())
        self.page["unread_count"] = 6
        self.finish()
        changed.assert_called_once()
        self.finish()
        self.assertIn("6 unread", self.dialog._inbox._counts.text())

    def test_a_refused_read_receipt_keeps_the_row_unread_and_can_retry(self):
        context = self.dialog.context._row_context()
        entry = {"id": 4, "title": "Hello"}
        row = ui._row(entry, context)
        button = next(button for button in row.findChildren(QPushButton) if button.text() == "Mark read")
        button.click()
        button.click()
        self.assertEqual(1, len(self.tasks))
        self.finish(error=client.ServerError(HTTPStatus.FORBIDDEN, "Reading is temporarily unavailable."))
        self.assertNotIn("read_at", entry)
        self.assertTrue(any("Reading is temporarily unavailable." in label.text() for label in row.findChildren(QLabel)))
        button.click()
        self.assertEqual(1, len(self.tasks))
        row.close()


class DeckAlerts(unittest.TestCase):
    finish = Activity.finish

    def setUp(self):
        Activity.setUp(self)
        self.rows = []
        self.choices = {"enabled": True, "senders": [{"user": "ana"}], "sharing_senders": ["ana"],
                        "unsubscribed_senders": ["other"]}
        self.calls = []
        self.api._request = self.request

    def request(self, path, body=None):
        self.calls.append((path, deepcopy(body)))
        if body is not None:
            self.choices.update(body)
        return deepcopy(self.choices)

    def tearDown(self):
        for row in self.rows:
            row.close()
        Activity.tearDown(self)

    def row(self, **changes):
        entry = dict({"id": 9, "kind": "completion", "sender": "ana", "read_at": 1}, **changes)
        row = ui._row(entry, self.dialog.context._row_context())
        self.rows.append(row)
        return row

    def stop(self, row):
        return next(button for button in row.findChildren(QPushButton) if button.text() == "Stop deck alerts from ana")

    def undo(self, row):
        return next(button for button in row.findChildren(QPushButton) if button.text() == "Undo")

    def test_stop_then_undo(self):
        row = self.row(replied=True)
        button = self.stop(row)
        button.click()
        button.click()
        self.assertEqual(1, len(self.tasks))
        self.assertFalse(button.isEnabled())
        self.assertNotIn("Undo", [b.text() for b in row.findChildren(QPushButton)])
        self.finish()
        self.assertEqual(["ana", "other"], self.calls[-1][1]["unsubscribed_senders"])
        self.assertIn("You won't get deck alerts from ana.", [label.text() for label in row.findChildren(QLabel)])
        self.choices.update(enabled=False)
        self.choices["unsubscribed_senders"].append("remote")
        self.undo(row).click()
        self.finish()
        self.assertEqual({"enabled": False, "unsubscribed_senders": ["other", "remote"]}, self.calls[-1][1])
        self.assertTrue(self.stop(row).isEnabled())
        self.assertIn("You'll get deck alerts from ana again.", [label.text() for label in row.findChildren(QLabel)])

    def test_action_names_the_sender(self):
        row = self.row()
        self.assertIn("Stop deck alerts from ana", [b.text() for b in row.findChildren(QPushButton)])

    def test_missing_sender_is_explained(self):
        row = self.row()
        self.choices["sharing_senders"] = []
        self.stop(row).click()
        self.finish()
        self.assertIn("ana no longer shares deck alerts.", [label.text() for label in row.findChildren(QLabel)])
        self.assertNotIn("Undo", [b.text() for b in row.findChildren(QPushButton)])
        self.assertEqual(1, len(self.calls))
        self.assertTrue(self.stop(row).isHidden())

    def test_failed_stop_retries(self):
        row = self.row()
        self.stop(row).click()
        self.finish(error=OSError("offline"))
        self.assertNotIn("Undo", [b.text() for b in row.findChildren(QPushButton)])
        self.stop(row).click()
        self.finish()
        self.assertTrue(self.undo(row).isEnabled())

    def test_failed_undo_retries(self):
        row = self.row()
        self.stop(row).click()
        self.finish()
        self.undo(row).click()
        self.finish(error=OSError("offline"))
        self.undo(row).click()
        self.finish()
        self.assertTrue(self.stop(row).isEnabled())

    def test_already_off_has_no_undo(self):
        row = self.row()
        self.choices["unsubscribed_senders"].append("ana")
        self.stop(row).click()
        self.finish()
        self.assertEqual(1, len(self.calls))
        self.assertNotIn("Undo", [b.text() for b in row.findChildren(QPushButton)])
        self.assertTrue(self.stop(row).isHidden())

    def test_old_queue_cannot_write(self):
        row = self.row()
        self.stop(row).click()
        old_api = self.api
        self.api = client.Client("https://quest.test", "hill", "replacement")
        self.finish()
        self.assertEqual([], self.calls)
        self.assertNotIn("Undo", [b.text() for b in row.findChildren(QPushButton)])
        self.api = old_api

    def test_same_object_new_token(self):
        row = self.row()
        self.stop(row).click()
        self.api.token = "replacement"
        self.finish()
        self.assertEqual([], self.calls)

    def test_new_profile_blocks_undo(self):
        row = self.row()
        self.stop(row).click()
        self.finish()
        self.calls.clear()
        self.parent.pm.profile = {}
        self.undo(row).click()
        self.assertEqual([], self.tasks)
        self.assertEqual([], self.calls)

    def test_closed_window_no_write(self):
        row = self.row()
        self.stop(row).click()
        self.dialog.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.finish()
        self.assertEqual([], self.calls)

    def test_new_rows_block_old_work(self):
        row = self.row()
        self.stop(row).click()
        self.dialog._inbox._render()
        self.finish()
        self.assertEqual([], self.calls)
        newer = self.row()
        self.stop(newer).click()
        self.finish()
        self.assertTrue(self.undo(newer).isEnabled())

    def test_late_reply_cannot_touch(self):
        row = self.row()
        self.stop(row).click()
        work, done = self.tasks.pop()
        result = Future()
        result.set_result(work())
        self.dialog._inbox._render()
        row.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        done(result)
        self.rows.remove(row)

    def test_one_subscription_write(self):
        first, second = self.row(), self.row(id=10)
        self.stop(first).click()
        self.stop(second).click()
        self.assertEqual(1, len(self.tasks))
        self.finish()
        self.stop(second).click()
        self.finish()
        self.assertEqual(1, len([body for _, body in self.calls if body is not None]))
        self.assertNotIn("Undo", [b.text() for b in second.findChildren(QPushButton)])

    def test_pending_write_disables_other_rows(self):
        first, second = self.row(), self.row(id=10)
        self.stop(first).click()
        self.assertFalse(self.stop(second).isEnabled())
        during = self.row(id=11)
        self.assertFalse(self.stop(during).isEnabled())
        self.finish(error=OSError("offline"))
        self.assertTrue(self.stop(second).isEnabled())
        self.assertTrue(self.stop(during).isEnabled())

    def test_stale_result_explains_account_change(self):
        row = self.row()
        with patch.object(ui.preferences, "change_alert", return_value=ui.preferences.AlertResult.STALE):
            self.stop(row).click()
            self.finish()
        self.assertIn(
            "This inbox belongs to an AnkiQuest account that is no longer signed in.",
            [label.text() for label in row.findChildren(QLabel)],
        )

    def test_only_received_decks(self):
        for changes in ({"sender": "hill"}, {"sender": ""}, {"kind": "reply"}, {"kind": "share"}):
            with self.subTest(changes=changes):
                row = self.row(**changes)
                self.assertFalse(any(b.text().startswith("Stop deck alerts from ") for b in row.findChildren(QPushButton)))

    def test_live_inbox_keeps_action(self):
        self.page["items"][0]["kind"] = "completion"
        self.api._request = lambda path, body=None: deepcopy(self.page) if "/activity/" in path else self.request(path, body)
        self.dialog.reload()
        self.finish()
        gc.collect()
        button = next(b for b in self.dialog.findChildren(QPushButton) if b.text() == "Stop deck alerts from ana")
        button.click()
        self.assertEqual(1, len(self.tasks))
        self.finish()
        self.assertEqual(["ana", "other"], self.calls[-1][1]["unsubscribed_senders"])
        self.assertIn("Undo", [b.text() for b in self.dialog.findChildren(QPushButton)])


if __name__ == "__main__":
    unittest.main()
