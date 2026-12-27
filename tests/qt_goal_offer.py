"""The first daily-goal offer shares the main event loop with startup work."""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aqt.qt import QDialog, QPushButton, QSpinBox

from addon_loader import load_in_package
from qt_support import app, finish, main_window, queue

home = load_in_package("goal_offer_qt", "home")


class GoalUnits(unittest.TestCase):
    def test_singular_and_plural_follow_the_number(self):
        ui = load_in_package("goal_offer_qt", "goal_ui")
        language = load_in_package("goal_offer_qt", "language")
        for code, day, days, card, cards in (
            ("en", "day", "days", "card", "cards"),
            ("de", "Tag", "Tagen", "Karte", "Karten"),
            ("es", "día", "días", "tarjeta", "tarjetas"),
            ("fr", "jour", "jours", "carte", "cartes"),
            ("pt", "dia", "dias", "carta", "cartas"),
        ):
            with self.subTest(code=code), patch.object(language, "_current", return_value=code):
                fields = ui.Fields(ui.goals.Plan(ui.goals.BACKLOG, 1, None, True))
                self.assertEqual("1 " + day, fields.days.text())
                for box, one, many in ((fields.days, day, days), (fields.cards, card, cards)):
                    box.setValue(2)
                    self.assertEqual("2 " + many, box.text())
                    box.stepDown()
                    self.assertEqual("1 " + one, box.text())
                    self.assertEqual(1, box.value())

    def test_unit_can_precede_the_number(self):
        ui = load_in_package("goal_offer_qt", "goal_ui")
        with patch.object(ui, "tr", side_effect=lambda text: "cards %d" if text == "%d cards" else text):
            fields = ui.Fields(ui.goals.Plan(ui.goals.CARDS, 2, None, True))
            self.assertEqual("cards 2", fields.cards.text())
            self.assertEqual((ui.goals.CARDS, 2), fields.chosen())


class FirstGoalOffer(unittest.TestCase):
    def setUp(self):
        self.tasks, self.config = [], {}
        self.window = main_window(queue(self.tasks))
        self.window.col = None
        self.api = SimpleNamespace(base="https://quest.test", user="hill", name="hill", token="token", language="en",
                                   configured=True, _request=Mock(return_value={"mode": "cards", "value": 50, "chosen": False}))
        module = SimpleNamespace(client=lambda: self.api, config=lambda: self.config, save_config=self.config.update,
                                 state={"profile": None}, redraw=Mock(), tooltip=Mock())
        patches = ExitStack()
        self.addCleanup(self.window.close)
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(home, "mw", self.window))
        patches.enter_context(patch.dict(home.local, addon=module, requests={}, goal_request=None, goal_offer=None))
        patches.enter_context(patch.object(QDialog, "exec", side_effect=AssertionError("goal started another event loop")))
        self.addCleanup(home._clear_requests)

    def offer(self):
        later = Mock()
        home.sync_goal(prompt=True)
        self.window.taskman.run_in_background(lambda: "other startup work", later)
        finish(self.tasks)
        dialog = self.window.findChild(QDialog)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        self.assertIsNone(app.activeModalWidget())
        finish(self.tasks)
        self.assertEqual("other startup work", later.call_args.args[0].result())
        self.assertEqual([], self.tasks)
        return dialog

    def test_save_uses_the_goal_shown_when_the_offer_opened(self):
        dialog = self.offer()
        next(button for button in dialog.findChildren(QPushButton) if button.isDefault()).click()
        finish(self.tasks)
        self.api._request.assert_called_with("/api/goal/hill", {"mode": "cards", "value": 50}, method="PUT")

    def test_daily_goal_brings_the_existing_offer_to_the_front(self):
        dialog = self.offer()
        with patch.object(dialog, "raise_") as raise_window, patch.object(dialog, "activateWindow") as activate:
            home.open_goal_dialog()
            raise_window.assert_called_once_with()
            activate.assert_called_once_with()
        self.assertEqual([dialog], self.window.findChildren(QDialog))
        self.assertEqual([], self.tasks)

    def test_verified_address_move_keeps_the_edited_goal_and_uses_the_new_address(self):
        dialog = self.offer()
        spin = next(spin for spin in dialog.findChildren(QSpinBox) if spin.isVisible())
        spin.setValue(73)
        old = self.api
        there = SimpleNamespace(**dict(vars(old), base="https://main.test", devices=Mock(), _request=Mock()))

        def save(values):
            self.config.update(values)
            if values.get("url") == there.base:
                self.api = there

        with patch.object(home, "Client", return_value=there), patch.object(home.addon(), "save_config", side_effect=save):
            home.move_to_main_address(old, there.base)
            finish(self.tasks)
        self.assertEqual([there.base + " hill"], self.config[home.SETUP_SHOWN])
        self.assertIs(home.local["goal_offer"], dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(73, spin.value())
        next(button for button in dialog.findChildren(QPushButton) if button.isDefault()).click()
        finish(self.tasks)
        there._request.assert_called_once_with("/api/goal/hill", {"mode": "cards", "value": 73}, method="PUT")
        self.assertEqual(1, old._request.call_count)

    def test_later_counts_once_and_switching_profiles_dismisses_the_offer(self):
        dialog = self.offer()
        dialog.reject()
        home.sync_goal(prompt=True)
        finish(self.tasks)
        self.assertFalse(any(window.isVisible() for window in self.window.findChildren(QDialog)))
        self.assertEqual([], self.tasks)

        self.config.clear()
        dialog = self.offer()
        home._clear_requests()
        self.assertFalse(dialog.isVisible())
        self.assertEqual([], self.tasks)


if __name__ == "__main__":
    unittest.main()
