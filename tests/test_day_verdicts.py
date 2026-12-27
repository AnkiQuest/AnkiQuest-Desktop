"""The add-on's verdict on today agrees with the server's golden cases, through the shared rules
library (needs package-addon rules)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from addon_loader import load_in_package

day_verdict = load_in_package("aq_day_verdict", "day_verdict")
native_rules = load_in_package("aq_day_verdict", "native_rules")

# Shared rules, including observed study, from AnkiQuest-Server master.
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "day_verdicts.json"


class DayVerdicts(unittest.TestCase):
    def test_every_server_case(self):
        cases = json.loads(FIXTURE.read_text("utf-8"))["cases"]
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case=case["name"]):
                found = day_verdict.verdict(case["server"], case["pending"], case["now_ms"])
                expected = case["expected"]
                if expected is None:
                    self.assertIsNone(found)
                    continue
                waiting = found.pop("waiting")
                found_label = found.pop("label")
                self.assertEqual(found_label, day_verdict.label(dict(found, label=found_label)))
                # Copies from before the server pinned the day's words have no label.
                if "label" in expected:
                    expected = dict(expected)
                    self.assertEqual(expected.pop("label"), found_label)
                self.assertEqual(expected, found)
                # Waiting: today counts, but the server says so only once the unsent reviews arrive.
                self.assertEqual(expected["met"] and expected["streak_state"] != case["server"]["streak_state"], waiting)

    def test_the_cases_include_observed_answers(self):
        # Pending observed answers (AnkiQuest Lite) have no time_ms; their day is unverified.
        cases = json.loads(FIXTURE.read_text("utf-8"))["cases"]
        self.assertTrue(any("time_ms" not in review for case in cases for review in case["pending"]))
        self.assertIn("unverified", {(case["expected"] or {}).get("label") for case in cases})

    def test_a_profile_without_day_bounds_has_no_verdict(self):
        # Servers older than the add-on leave out today's starts_at and time_ms.
        server = {
            "streak": 3, "streak_state": "pending", "day_ends_at": 2_000, "last_review_id": 100,
            "today": {"reviews": 1, "minutes": 4, "streak_minutes": 5, "starts_at": 0, "time_ms": 240_000},
        }
        self.assertIsNotNone(day_verdict.verdict(server, [], 1_000))
        for missing in ("starts_at", "time_ms"):
            today = {key: value for key, value in server["today"].items() if key != missing}
            self.assertIsNone(day_verdict.verdict(dict(server, today=today), [], 1_000), missing)

    def test_a_review_on_a_protected_day_is_not_protected(self):
        # The freeze kept yesterday; with a review today the day reads short, not unstudied.
        server = {
            "streak": 4, "streak_state": "protected", "day_ends_at": 2_000, "last_review_id": 10,
            "today": {"starts_at": 100, "reviews": 1, "time_ms": 180_000, "minutes": 3, "streak_minutes": 10},
        }
        shown = day_verdict._for_display(server, day_verdict.verdict(server, [], 1_000))
        self.assertEqual("pending", shown["_day_status"])
        self.assertEqual("short", day_verdict.label(day_verdict.verdict(server, [], 1_000)))
        untouched = dict(server, today=dict(server["today"], reviews=0, time_ms=0, minutes=0))
        self.assertEqual("protected", day_verdict._for_display(untouched, day_verdict.verdict(untouched, [], 1_000))["_day_status"])

    def test_no_profile_says_nothing(self):
        self.assertIsNone(day_verdict.verdict(None, [], 1_000))

    def test_unsent_reads_what_the_uploader_sends(self):
        seen = []

        class Db:
            def all(self, sql, *args):
                seen.append((sql, args))
                return [(7, 1200), (8, None)]

        class Col:
            db = Db()

        self.assertEqual([{"id": 7, "time_ms": 1200}, {"id": 8, "time_ms": 0}], day_verdict.unsent(Col(), {"last_review_id": 5}))
        self.assertIn("ease > 0 and type < 4", seen[0][0])
        self.assertEqual((5,), seen[0][1])
        self.assertEqual([], day_verdict.unsent(Col(), {}))


class Library(unittest.TestCase):
    def test_this_platform_has_a_library(self):
        # The tests run on a platform the release builds for; a missing library is a failure.
        self.assertIsNotNone(native_rules.load())

    def test_the_addon_folder_can_be_replaced_while_the_library_is_loaded(self):
        # Anki updates an add-on by deleting its folder; Windows keeps a loaded library's file.
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "rules"
            name = native_rules.platform_folder()
            shutil.copytree(native_rules.FOLDER / name, folder / name)
            with patch.object(native_rules, "FOLDER", folder), patch.object(native_rules, "_cache", {}):
                rules = native_rules.load()
            shutil.rmtree(folder)
            self.assertTrue(rules.is_answer(1, 3))

    def test_windows_loads_a_copy_checked_against_the_addons_files(self):
        with tempfile.TemporaryDirectory() as temp:
            folder, copies = Path(temp) / "windows-x86_64", Path(temp) / "copies"
            folder.mkdir()
            (folder / "ankiquest_rules.dll").write_bytes(b"library")
            (folder / native_rules.BINDINGS).write_bytes(b"bindings")
            (folder / "__pycache__").mkdir()
            self.assertEqual(folder, native_rules._unlocked(folder, "linux", copies))
            self.assertFalse(copies.exists())

            copy = native_rules._unlocked(folder, "windows", copies)
            self.assertEqual({"ankiquest_rules.dll": b"library", native_rules.BINDINGS: b"bindings"},
                             {path.name: path.read_bytes() for path in copy.iterdir()})
            # A changed copy is written again; the next start uses the same folder.
            (copy / "ankiquest_rules.dll").write_bytes(b"changed")
            self.assertEqual(copy, native_rules._unlocked(folder, "windows", copies))
            self.assertEqual(b"library", (copy / "ankiquest_rules.dll").read_bytes())
            # Another release gets its own folder, as the old copy may still be loaded.
            (folder / "ankiquest_rules.dll").write_bytes(b"newer")
            self.assertNotEqual(copy, native_rules._unlocked(folder, "windows", copies))

    def test_windows_temp_path_braces_are_literal_in_the_dll_name(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "rules"
            platform = folder / "windows-x86_64"
            platform.mkdir(parents=True)
            copies = Path(temp) / "{profile}"
            # UniFFI formats the whole path on Windows, including the temp folder.
            (platform / native_rules.BINDINGS).write_text(
                "import os\n"
                "dll = os.path.join(os.path.dirname(__file__), '{}.dll').format('ankiquest_rules')\n",
                encoding="utf-8",
            )
            with patch.object(native_rules, "FOLDER", folder), patch.object(native_rules, "_cache", {}), \
                    patch.object(native_rules, "platform_folder", return_value=platform.name), \
                    patch.object(native_rules, "_system", return_value="windows"), \
                    patch.object(tempfile, "gettempdir", return_value=str(copies)):
                rules = native_rules.load()
            self.assertIsNotNone(rules)
            self.assertEqual(Path(rules.__file__).with_suffix(".dll"), Path(rules.dll))
            self.assertTrue(Path(rules.__file__).is_file())

    def test_platform_folders(self):
        self.assertEqual("linux-x86_64", native_rules.platform_folder("linux", "x86_64"))
        self.assertEqual("linux-aarch64", native_rules.platform_folder("linux", "aarch64"))
        self.assertEqual("windows-x86_64", native_rules.platform_folder("win32", "AMD64"))
        self.assertEqual("macos-arm64", native_rules.platform_folder("darwin", "arm64"))
        self.assertEqual("macos-x86_64", native_rules.platform_folder("darwin", "x86_64"))
        self.assertIsNone(native_rules.platform_folder("win32", "ARM64"))
        self.assertIsNone(native_rules.platform_folder("freebsd14", "amd64"))

    def test_an_unknown_streak_state_has_no_verdict(self):
        server = {
            "streak": 3, "streak_state": "dormant", "day_ends_at": 2_000, "last_review_id": 100,
            "today": {"reviews": 1, "minutes": 4, "streak_minutes": 5, "starts_at": 0, "time_ms": 240_000},
        }
        self.assertIsNone(day_verdict.verdict(server, [], 1_000))


if __name__ == "__main__":
    unittest.main()
