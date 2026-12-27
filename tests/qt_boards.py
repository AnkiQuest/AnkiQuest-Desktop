"""Native global boards use real controls and deliberately reordered asynchronous replies."""
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import Mock, patch

from addon_loader import load_in_package
from qt_support import app, finish, main_window, queue

ui = load_in_package("boards_qt", "board_ui")
client = load_in_package("boards_qt", "client")
ui.tr = lambda text: text
EXAMPLES = Path(__file__).resolve().parents[1] / "tests/api-examples"


class Boards(unittest.TestCase):
    def setUp(self):
        self.tasks, self.calls, self.hidden = [], [], []
        self.mw = main_window(queue(self.tasks))
        self.api = client.Client("https://quest.test", "hill", "secret")
        self.api._request = self.request
        self.addon = SimpleNamespace(mw=self.mw, client=lambda: self.api)
        self.pictures = SimpleNamespace(_get=Mock(return_value=None), _load=Mock())
        self.choose = Mock()
        ui.board_data._remember(self.mw.pm.profile, self.api, ui.board_data._Query("day", "global"))
        self.window = ui._Window(self.addon, self.pictures, self.choose)
        self.window._dialog.show()
        app.processEvents()

    def tearDown(self):
        self.window._close()
        self.mw.close()
        app.processEvents()

    def request(self, path, body=None):
        self.calls.append((path, body))
        route, query = urlsplit(path).path, parse_qs(urlsplit(path).query)
        if route.startswith("/api/social/"):
            return {"groups": [{"id": 3, "name": "Study <together>"}]}
        if route.startswith("/api/leaderboard/hidden/"):
            if body:
                self.hidden = [{"user": "ana", "display": "Ana"}] if body["action"] == "hide" else []
            return self.hidden
        if route == "/api/records":
            return [{"window": "day", "unit": "xp", "holders": [{"user": "hill", "display": "hill", "value": 107}]}]
        if route == "/api/leaderboard":
            name = "leaderboard_global_hidden" if self.api.name == "ana" else "leaderboard_global"
            rows = json.loads((EXAMPLES / (name + ".json")).read_text(encoding="utf-8"))
            if query.get("period") == ["month"]:
                rows[0]["xp"] = 999
            return [row for row in rows if row["user"] not in {item["user"] for item in self.hidden}]
        raise AssertionError(path)

    def finish(self, index=0, error=None):
        finish(self.tasks, index, error)

    def test_summary_rows_use_server_values_and_records_use_the_scope(self):
        self.finish()
        table = self.window._tables["board"]
        self.assertEqual("20", table.topLevelItem(1).text(2))
        self.assertEqual("Ana", table.topLevelItem(1).text(1))
        self.assertIn(("/api/leaderboard?period=day&scope=global", None), self.calls)
        self.window._tabs.setCurrentIndex(1)
        self.finish()
        self.assertIn(("/api/records?scope=global", None), self.calls)
        self.assertEqual("107 XP", self.window._tables["records"].topLevelItem(0).text(2))

    def test_hidden_own_rows_are_labeled_and_cannot_be_hidden(self):
        self.window._close()
        self.tasks.clear()
        self.api.name = self.api.user = "ana"
        ui.board_data._remember(self.mw.pm.profile, self.api, ui.board_data._Query("week", "global"))
        self.window = ui._Window(self.addon, self.pictures, self.choose)
        self.finish()
        table = self.window._tables["board"]
        table.setCurrentItem(table.topLevelItem(2))
        self.assertIn("you, not shown to others", table.topLevelItem(2).text(1))
        self.assertFalse(self.window._hide.isEnabled())

    def test_hidden_row_translation_can_place_the_note_before_the_name(self):
        self.window._close()
        self.tasks.clear()
        self.api.name = self.api.user = "ana"
        ui.board_data._remember(self.mw.pm.profile, self.api, ui.board_data._Query("week", "global"))
        self.window = ui._Window(self.addon, self.pictures, self.choose)
        labels = {"%s · you, not shown to others": "Only you see this · %s"}
        with patch.object(ui, "tr", side_effect=lambda text: labels.get(text, text)):
            self.finish()
        table = self.window._tables["board"]
        self.assertTrue(table.topLevelItem(2).text(1).startswith("Only you see this · Ana"))
        self.assertNotIn("Only you see this", table.topLevelItem(0).text(1))

    def test_weekly_rows_show_xp_counting_for_next_week(self):
        self.window._close()
        self.tasks.clear()
        ui.board_data._remember(self.mw.pm.profile, self.api, ui.board_data._Query("week", "friends"))
        plain = self.request
        week = {"ends_at": 4_102_444_800_000, "starts_at": 4_101_840_000_000, "timezone": "UTC"}

        def request(path, body=None):
            if path == "/api/week":
                self.calls.append((path, body))
                return week
            found = plain(path, body)
            if urlsplit(path).path == "/api/leaderboard":
                found[1]["next_xp"] = 40
            return found

        self.api._request = request
        self.window = ui._Window(self.addon, self.pictures, self.choose)
        self.finish()
        table = self.window._tables["board"]
        self.assertIn("Ana · 40 XP already counting for next week", table.topLevelItem(1).text(1))
        self.assertIn(("/api/week", None), self.calls)

    def test_newer_period_wins_and_group_queries_are_sent_to_the_server(self):
        self.finish()
        periods = self.window._periods
        periods.setCurrentIndex(periods.findData("week"))
        periods.setCurrentIndex(periods.findData("month"))
        self.finish(1)
        self.finish(0)
        self.assertEqual("999", self.window._tables["board"].topLevelItem(0).text(2))
        self.window._scopes.setCurrentIndex(self.window._scopes.findData("group:3"))
        self.finish()
        self.assertIn(("/api/leaderboard?period=month&scope=group%3A3", None), self.calls)
        self.assertFalse(self.window._hide.isEnabled())

    def test_report_follows_the_selected_board_row(self):
        self.assertIsNone(self.window._report, "the release gate is off")
        with patch.object(ui.reports, "available", return_value=True):
            window = ui._Window(self.addon, self.pictures, self.choose)
            self.addCleanup(window._close)
            # This window's reads are queued after the first one's.
            self.finish(len(self.tasks) - 1)
            table = window._tables["board"]
            for index, reported in ((0, None), (1, "ana")):
                table.setCurrentItem(table.topLevelItem(index))
                self.assertEqual(window._report.isHidden(), reported is None)
                self.assertEqual(window._report_source(), ui.reports.profile(self.api, reported))
            window._tabs.setCurrentIndex(2)
            self.assertTrue(window._report.isHidden())
            self.assertIsNone(window._report_source())

    def test_hide_is_single_flight_private_and_reversible(self):
        self.finish()
        table = self.window._tables["board"]
        table.setCurrentItem(table.topLevelItem(0))
        self.assertFalse(self.window._hide.isEnabled())
        table.setCurrentItem(table.topLevelItem(1))
        self.assertTrue(self.window._hide.isEnabled())
        self.window._hide.click()
        self.window._hide.click()
        self.assertEqual(1, len(self.tasks))
        self.finish()
        self.finish()
        self.assertEqual(1, table.topLevelItemCount())
        self.window._tabs.setCurrentIndex(2)
        self.finish()
        hidden = self.window._tables["hidden"]
        hidden.setCurrentItem(hidden.topLevelItem(0))
        self.window._hide.click()
        self.finish()
        self.finish()
        self.finish()
        self.assertEqual(0, hidden.topLevelItemCount())
        writes = [call for call in self.calls if call[1] is not None]
        self.assertEqual([
            ("/api/leaderboard/hidden/hill", {"action": "hide", "user": "ana"}),
            ("/api/leaderboard/hidden/hill", {"action": "unhide", "user": "ana"}),
        ], writes)

    def test_a_failed_hide_keeps_the_row_and_can_be_retried(self):
        self.finish()
        table = self.window._tables["board"]
        table.setCurrentItem(table.topLevelItem(1))
        self.window._hide.click()
        self.finish(error=OSError("offline"))
        self.assertEqual(2, table.topLevelItemCount())
        self.assertTrue(self.window._hide.isEnabled())
        self.assertIn("Could not save", self.window._status.text())

    def test_late_reads_cannot_touch_a_closed_or_switched_profile(self):
        self.mw.pm.profile = {}
        self.finish()
        self.assertEqual(0, self.window._tables["board"].topLevelItemCount())
        self.window._close()
        self.window._load()
        self.assertEqual([], self.tasks)

    def test_an_offline_board_retries(self):
        self.finish(error=OSError("offline"))
        self.assertTrue(self.window._refresh.isEnabled())
        self.assertIn("offline", self.window._status.text())
        self.window._refresh.click()
        self.finish()
        self.assertEqual("global", self.window._scopes.currentData())
        self.assertTrue(self.window._tabs.isTabVisible(2))


if __name__ == "__main__":
    unittest.main()
