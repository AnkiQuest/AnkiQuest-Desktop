"""Exercise the settings UI with real Qt, isolated from the other tests' Anki stand-ins."""

import unittest
from unittest.mock import Mock, patch

from addon_loader import load_in_package, load_module
import test_deck_completion as addon_fixture


class SettingsMenu(unittest.TestCase):
    setUp = addon_fixture.RefreshTests.setUp
    read_rows = addon_fixture.RefreshTests.read_rows
    write_config = addon_fixture.RefreshTests.write_config
    run_task = addon_fixture.RefreshTests.run_task

    def test_one_tools_submenu_holds_every_destination(self):
        menu = self.addon._tools
        self.mw.form.menuTools.addAction.assert_called_once_with(menu.menuAction())

        # Ten destinations, then the help entries: Rate AnkiQuest's submenu, the changelog and
        # Report a bug (help_ui, tested in qt_help.py). A build without updates has no update check.
        self.assertEqual(13, menu.addAction.call_count)
        menu.addSeparator.assert_called_once_with()
        self.assertEqual(
            ["Today", "Inbox", "Friends", "Countdowns", "Study companion", "Website", "Settings", "Preset schedulers"],
            [call.args[0] for call in self.addon.QAction.call_args_list],
        )
        self.assertEqual(
            ["Send a deck", "Decks offered to me"],
            [call.args[0] for call in self.addon.copies_ui.QAction.call_args_list],
        )

    def test_github_builds_add_the_update_check(self):
        # The menu is built on import, so load a second copy whose build updates from GitHub.
        updates = load_in_package("ankiquest_github_build", "updates")
        updates.SOURCE = updates.UpdateSource.GITHUB
        addon = load_module("ankiquest_github_build", "__init__.py", package=True)
        self.assertEqual("Check for updates", addon.QAction.call_args_list[-1].args[0])

    def saved_callback(self):
        with patch.object(self.addon.preferences, "section", return_value=None) as section, \
                patch.object(self.addon.sharing, "section", return_value=None):
            self.addon.settings_sections(Mock(), {"sharing": Mock(), "account": Mock()})
            return section.call_args.kwargs["on_saved"]

    def test_donation_lookup_requires_support_on_the_saved_server(self):
        for cached, offered in (
            (None, False),
            (("https://other.test", {"donations"}), False),
            ((self.api.base, set()), False),
            ((self.api.base, {"donations"}), True),
        ):
            with self.subTest(cached=cached), patch.dict(self.addon.home.local, capabilities=cached):
                self.addon.open_settings()
                run = self.addon.ui.settings_dialog.call_args.kwargs["donation_run"]
                self.assertEqual(self.mw.taskman.run_in_background if offered else None, run)

    def test_display_name_needs_current_server(self):
        editor = self.addon.ui.display_name_section = Mock()
        for cached in (None, ("https://other.test", {"display_name"}), (self.api.base, set())):
            with self.subTest(cached=cached), patch.dict(self.addon.home.local, capabilities=cached):
                self.saved_callback()
                editor.assert_not_called()

        with patch.dict(self.addon.home.local, capabilities=(self.api.base, {"display_name"})):
            self.saved_callback()
            editor.assert_called_once()

    def test_friends_menu_opens_the_native_window(self):
        connections = self.addon.QAction.return_value.triggered.connect.call_args_list
        self.assertIn(self.addon.home._open_friends, [call.args[0] for call in connections])

    def test_preset_schedulers_menu_opens_the_report(self):
        connections = self.addon.QAction.return_value.triggered.connect.call_args_list
        with patch.object(self.addon.scheduler_info, "show") as show:
            connections[-1].args[0]()
        show.assert_called_once_with(self.mw, self.addon.tr)

    def test_saved_choices_refresh_after_invalidating_an_older_poll(self):
        saved = self.saved_callback()
        self.addon.state["polling"] = object()
        self.addon.poll = Mock()
        saved()
        self.assertIsNone(self.addon.state["polling"])
        self.addon.poll.assert_called_once_with(quiet=True)

    def test_late_saved_choices_do_not_refresh_another_account(self):
        saved = self.saved_callback()
        self.api.token = "another-token"
        self.addon.poll = Mock()
        saved()
        self.addon.poll.assert_not_called()


if __name__ == "__main__":
    unittest.main()
