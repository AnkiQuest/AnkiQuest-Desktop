"""Run the add-on tests that need only Python, with the same discovery as the full suite."""
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

# These tests open real windows or assert on Qt's localized date and time strings.
# The current Anki job runs them all. Newly added tests run here by default.
REAL_QT = {
    "test_qt_windows.QtWindows",
    "test_addon_password_window.PasswordWindow",
    "test_today_layout.TodayLayout",
    "test_countdowns.Forms",
    "test_addon_copies.Preferences.test_the_last_upload_line",
    "test_addon_inbox.ActionTests.test_times_are_local_and_missing_ones_are_blank",
    "test_desktop_locale.Locale.test_dates_and_clocks_follow_anki_instead_of_a_fixed_format",
    "test_desktop_today.PanelTests.test_a_closing_week_still_counting_shows_its_xp_and_close",
    "test_desktop_today.PanelTests.test_next_week_already_counting_shows_until_the_board_switches",
}


class LogicTests(unittest.TestLoader):
    def __init__(self):
        super().__init__()
        self.unmatched = REAL_QT.copy()

    def getTestCaseNames(self, case):
        group = f"{case.__module__}.{case.__name__}"
        names = super().getTestCaseNames(case)
        self.unmatched.difference_update(f"{group}.{name}" for name in names)
        if names and group in REAL_QT:
            self.unmatched.discard(group)
            return []
        return [name for name in names if f"{group}.{name}" not in REAL_QT]


def load_tests(_loader, _tests, _pattern):
    loader = LogicTests()
    suite = loader.discover(str(Path(__file__).resolve().parent))
    if loader.unmatched:
        raise ValueError(f"No test matched these real Qt exclusions: {', '.join(sorted(loader.unmatched))}")
    return suite


if __name__ == "__main__":
    # Text and plural tests read Anki's selected language. Supply just that setting.
    anki = ModuleType("anki")
    anki.lang = ModuleType("anki.lang")
    anki.lang.current_lang = "en"
    with patch.dict(sys.modules, {"anki": anki, "anki.lang": anki.lang}):
        unittest.main()
