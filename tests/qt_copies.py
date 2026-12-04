"""Deck-copy work cannot cross profiles or outlive its dialog."""
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from aqt.qt import QCheckBox, QComboBox, QCoreApplication, QDialog, QEvent, QLabel, QPushButton, Qt
from PyQt6.QtTest import QTest
from addon_loader import load_in_package
from qt_support import app, finish, main_window, queue

ui = load_in_package("copies_qt", "copies_ui")
client = load_in_package("copies_qt", "client")


class Copies(unittest.TestCase):
    def setUp(self):
        self.tasks = []
        self.parent = main_window(queue(self.tasks))
        self.parent.col = object()
        self.api = client.Client("https://quest.test", "hill", "secret")
        self.api._request = Mock(return_value={"offers": []})
        ui.state.update(mw=self.parent, client=lambda: self.api, companion=lambda: "aki", action=None, delivery=None)
        ui.clear_account()
        tip = patch.object(ui, "tooltip")
        self.tip = tip.start()
        self.addCleanup(tip.stop)
        self.dialog = QDialog(self.parent)
        self.status = QLabel(self.dialog)
        self.holder = ui._offer_row(self.api, {"id": 7, "sender": "ana", "deck": "Verbs"}, {}, 1024,
                                    self.dialog, self.status)
        self.holder.setParent(self.dialog)
        self.dialog.show()

    def tearDown(self):
        ui.clear_account()
        try:
            self.dialog.close()
        except RuntimeError:
            pass
        self.parent.close()
        app.processEvents()

    def finish(self, index=0, error=None):
        finish(self.tasks, index, error)

    def button(self, text):
        return next(button for button in self.holder.findChildren(QPushButton) if button.text() == text)

    def test_profile_open_poll_uses_its_captured_account_in_the_worker(self):
        window = SimpleNamespace(col=self.parent.col, pm=self.parent.pm, taskman=self.parent.taskman)
        ui.state["mw"] = window
        ui.poll(quiet=True)
        work, done = self.tasks.pop()
        future = Future()
        current_account = Mock(side_effect=AssertionError("worker read the current account"))
        with patch.dict(vars(window), clear=True), patch.dict(ui.state, {"client": current_account}):
            future.set_result(work())
        done(future)
        self.api._request.assert_called_once()

    def test_profile_close_prevents_a_queued_inbox_request(self):
        ui.poll(quiet=True)
        ui.clear_account()
        self.finish()
        self.api._request.assert_not_called()

    def test_a_queued_poll_cannot_send_with_a_replaced_token(self):
        ui.poll(quiet=True)
        self.api.token = "replacement"
        self.finish()
        self.api._request.assert_not_called()

    def test_a_load_for_the_same_account_in_another_profile_is_discarded(self):
        loaded = Mock()
        ui._load(self.api, loaded)
        self.parent.pm.profile = {}
        self.finish()
        loaded.assert_not_called()

    def test_an_obsolete_load_error_is_quiet(self):
        ui._load(self.api, Mock())
        ui.clear_account()
        self.finish(error=OSError("offline"))
        self.tip.assert_not_called()

    def test_repeated_open_requests_share_one_load(self):
        ui._load(self.api, Mock())
        ui._load(self.api, Mock())
        self.assertEqual(1, len(self.tasks))

    def test_a_queued_send_cannot_export_a_new_collection(self):
        with patch.object(ui.copies, "share") as share:
            ui.send(self.api, (1, "Spanish", ["ana"]), 1024)
            self.parent.col = object()
            self.parent.pm.profile = {}
            self.tip.reset_mock()
            self.finish()
        share.assert_not_called()
        self.tip.assert_not_called()

    def test_late_send_feedback_is_quiet_after_sign_out(self):
        with patch.object(ui.copies, "share"):
            ui.send(self.api, (1, "Spanish", ["ana"]), 1024)
            work, done = self.tasks.pop()
            future = Future()
            future.set_result(work())
            ui.clear_account()
            self.tip.reset_mock()
            done(future)
        self.tip.assert_not_called()

    def test_a_closed_download_never_opens_the_importer_and_removes_its_file(self):
        def download(_api, _id, target, _limit):
            Path(target).write_bytes(b"package")
            return target

        with patch.object(ui.copies, "download", side_effect=download), patch.object(ui, "import_package") as importer:
            self.button("Import").click()
            work, done = self.tasks.pop()
            future = Future()
            target = work()
            self.addCleanup(lambda: Path(target).unlink(missing_ok=True))
            future.set_result(target)
            self.dialog.close()
            done(future)
        importer.assert_not_called()
        self.assertFalse(Path(target).exists())

    def test_a_late_dismiss_cannot_change_a_new_accounts_badge(self):
        with patch.object(ui.copies, "dismiss"):
            self.button("Dismiss").click()
            work, done = self.tasks.pop()
            future = Future()
            future.set_result(work())
            ui.clear_account()
            ui._set_count(5)
            done(future)
        self.assertEqual(5, ui.state["count"])
        self.assertEqual("", self.status.text())

    def test_a_current_failed_dismiss_can_retry(self):
        self.button("Dismiss").click()
        self.finish(error=OSError("offline"))
        self.assertTrue(self.button("Dismiss").isEnabled())
        self.assertIn("offline", self.status.text())
        self.button("Dismiss").click()
        self.assertEqual(1, len(self.tasks))

    def test_destroying_a_window_invalidates_its_pending_error(self):
        self.button("Dismiss").click()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertNotIn(self.dialog, ui.state["dialogs"])
        self.finish(error=OSError("offline"))

    def test_a_new_profiles_poll_does_not_wait_for_the_old_one(self):
        ui.poll(quiet=True)
        self.parent.pm.profile = {}
        ui.poll(quiet=True)
        self.assertEqual(2, len(self.tasks))
        self.finish()
        ui.poll(quiet=True)
        self.assertEqual(1, len(self.tasks), "an old completion cannot release the new request")

    def test_the_current_download_opens_the_importer_once(self):
        def download(_api, _id, target, _limit):
            Path(target).write_bytes(b"package")
            return target

        with patch.object(ui.copies, "download", side_effect=download), patch.object(ui, "import_package") as importer:
            self.button("Import").click()
            self.button("Import").click()
            self.assertEqual(1, len(self.tasks))
            self.finish()
        importer.assert_called_once()
        Path(importer.call_args.args[1]).unlink()

    def form(self, inspect, focus=2):
        def choose(dialog):
            inspect(dialog)
            return dialog.result()
        with patch.object(QDialog, "exec", choose):
            return ui.send_dialog(self.parent, [("Aardvarks", 1), ("Spanish", 2)], [{"user": "ana", "display": "Ana"}], "hill", focus)

    def test_prefilled_copy_choice(self):
        def choose(dialog):
            deck = dialog.findChild(QComboBox)
            send = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Share a deck")
            self.assertEqual("Share a deck", dialog.windowTitle())
            self.assertEqual("Choose a deck", deck.lineEdit().placeholderText())
            self.assertEqual(2, deck.currentData())
            self.assertEqual("Spanish", deck.currentText())
            self.assertFalse(send.isEnabled())
            dialog.findChild(QCheckBox).setChecked(True)
            self.assertTrue(send.isEnabled())
            send.click()
        self.assertEqual((2, "Spanish", ["ana"]), self.form(choose))

    def test_copy_change_keeps_people(self):
        def choose(dialog):
            person = dialog.findChild(QCheckBox)
            person.setChecked(True)
            deck = dialog.findChild(QComboBox)
            self.assertTrue(deck.isEditable())
            deck.setCurrentIndex(0)
            self.assertTrue(person.isChecked())
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Share a deck").click()
        self.assertEqual((1, "Aardvarks", ["ana"]), self.form(choose))

    def test_unknown_copy_deck(self):
        def choose(dialog):
            deck = dialog.findChild(QComboBox)
            send = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Share a deck")
            self.assertEqual(-1, deck.currentIndex())
            dialog.findChild(QCheckBox).setChecked(True)
            self.assertFalse(send.isEnabled())
            deck.setCurrentIndex(1)
            self.assertTrue(send.isEnabled())
            deck.setEditText("A name that is not a deck")
            self.assertFalse(send.isEnabled())
            self.assertEqual(QDialog.DialogCode.Rejected, dialog.result())
        self.assertIsNone(self.form(choose, focus=404))

    def test_copy_self_is_invalid(self):
        def choose(dialog):
            send = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Share a deck")
            box = dialog.findChild(QCheckBox)
            box.setChecked(True)
            self.assertFalse(send.isEnabled())
            return dialog.result()
        with patch.object(QDialog, "exec", choose):
            self.assertIsNone(ui.send_dialog(self.parent, [("Spanish", 2)], [{"user": "hill"}], "hill", 2))

    def test_current_deck_is_passed(self):
        self.parent.col = SimpleNamespace(decks=SimpleNamespace(
            all_names_and_ids=Mock(return_value=[SimpleNamespace(name="Spanish", id=2), SimpleNamespace(name="Aardvarks", id=1)]),
            get_current_id=Mock(return_value=2),
        ))
        self.api._request = Mock(return_value={"friends": [{"user": "ana"}]})
        with patch.object(ui, "send_dialog", return_value=None) as form:
            ui.open_send()
            self.finish()
        self.assertEqual(2, form.call_args.kwargs["focus"])

    def test_empty_friends_open_form(self):
        self.parent.col = SimpleNamespace(decks=SimpleNamespace(
            all_names_and_ids=Mock(return_value=[SimpleNamespace(name="Spanish", id=2)]),
            get_current_id=Mock(return_value=2),
        ))
        self.api._request = Mock(return_value={"friends": []})
        with patch.object(ui, "send_dialog", return_value=None) as form:
            ui.open_send()
            self.finish()
        form.assert_called_once_with(self.parent, [("Spanish", 2)], [], "hill", focus=2)
        self.tip.assert_not_called()

    def test_empty_friends_explained(self):
        def choose(dialog):
            accept = next(b for b in dialog.findChildren(QPushButton) if b.isDefault())
            self.assertFalse(accept.isEnabled())
            self.assertIn("No friends are available on this server yet.",
                          [label.text() for label in dialog.findChildren(QLabel)])
            return dialog.result()
        with patch.object(QDialog, "exec", choose):
            self.assertIsNone(ui.send_dialog(self.parent, [("Spanish", 2)], [], "hill", 2))

    def test_typed_deck_matches_case(self):
        def choose(dialog):
            dialog.findChild(QCheckBox).setChecked(True)
            dialog.findChild(QComboBox).setEditText("spanish")
            accept = next(b for b in dialog.findChildren(QPushButton) if b.isDefault())
            self.assertTrue(accept.isEnabled())
            accept.click()
        self.assertEqual((2, "Spanish", ["ana"]), self.form(choose))

    def test_search_never_adds_deck(self):
        def choose(dialog):
            deck = dialog.findChild(QComboBox)
            dialog.show()
            deck.setEditText("")
            deck.lineEdit().setFocus()
            QTest.keyClicks(deck.lineEdit(), "ani")
            app.processEvents()
            matches = deck.completer().completionModel()
            self.assertEqual(["Spanish"], [matches.index(i, 0).data() for i in range(matches.rowCount())])
            QTest.keyClick(deck.lineEdit(), Qt.Key.Key_Return)
            self.assertEqual(2, deck.count())
            self.assertEqual(["Aardvarks", "Spanish"], [deck.itemText(i) for i in range(deck.count())])
            self.assertEqual(QDialog.DialogCode.Rejected, dialog.result())
        self.assertIsNone(self.form(choose))

    def test_stale_form_cannot_send(self):
        for changed in ("profile", "account", "collection"):
            with self.subTest(changed=changed):
                def choose(dialog):
                    dialog.findChild(QCheckBox).setChecked(True)
                    if changed == "profile":
                        self.parent.pm.profile = {}
                    elif changed == "account":
                        self.api = client.Client("https://quest.test", "other", "other-secret")
                    else:
                        self.parent.col = object()
                    next(b for b in dialog.findChildren(QPushButton) if b.isDefault()).click()
                    self.assertEqual(QDialog.DialogCode.Rejected, dialog.result())
                self.assertIsNone(self.form(choose))


if __name__ == "__main__":
    unittest.main()
