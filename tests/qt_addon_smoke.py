"""Load the whole add-on with Anki's real managers, collection, hooks and Qt window."""
from contextlib import ExitStack
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_api_usage import addon_trees, members

import anki.lang
from anki.collection import Collection

anki.lang.set_lang("en")

import aqt
from aqt.addons import AddonManager, InstallOk
from aqt.deckbrowser import DeckBrowser, DeckBrowserContent
from aqt.forms.main import Ui_MainWindow
from aqt.main import AnkiQt
from aqt.profiles import ProfileManager
from aqt.progress import ProgressManager
from aqt.qt import QApplication, QMainWindow, QMessageBox, QTimer, Qt
from aqt.reviewer import Reviewer
from aqt.taskman import TaskManager
from qt_support import finish, queue

ROOT = Path(__file__).resolve().parents[1]
PACKAGER = ROOT / "tools/package-addon/Cargo.toml"
app = QApplication.instance() or QApplication([])


def setUpModule():
    # Compile the packager once, before the tests that install its archives.
    subprocess.run(["cargo", "build", "--quiet", "--locked", "--manifest-path", str(PACKAGER)], cwd=ROOT, check=True)


def package(archive, *flags):
    """Builds the release 13 archive with the repository's packager (tools/package-addon)."""
    command = ["cargo", "run", "--quiet", "--locked", "--manifest-path", str(PACKAGER), "--",
               "--ref", "refs/tags/addon-13", "--output", str(archive), *flags]
    subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)


class RealAnki(unittest.TestCase):
    def check_update_offer(self, addon, mw):
        candidate = {"release": 99, "nightly": 0, "commit": "", "url": "test-url"}
        tasks = []
        other_work = Mock()
        downloaded = Mock(side_effect=lambda url, target: target)
        with patch.object(mw.taskman, "run_in_background", queue(tasks)), \
             patch.object(addon.updates, "download", downloaded), \
             patch.object(addon, "install_update") as install, \
             patch("aqt.utils.askUser", side_effect=AssertionError("blocking startup prompt")):
            mw.taskman.run_in_background(lambda: None, other_work)
            # The offer must return before even a queued GUI event can run.
            tick = Mock()
            QTimer.singleShot(0, tick)
            addon.offer_update(candidate, 241100)
            tick.assert_not_called()
            box = next(box for box in mw.findChildren(QMessageBox) if box.isVisible())
            self.assertEqual(Qt.WindowModality.NonModal, box.windowModality())
            finish(tasks)
            tick.assert_called_once()
            other_work.assert_called_once()
            self.assertTrue(box.isVisible())
            with self.subTest("manual update check raises the existing offer"), \
                    patch.object(box, "raise_") as raise_box, patch.object(box, "activateWindow") as activate, \
                    patch.object(mw.taskman, "run_in_background") as extra:
                addon.check_updates(quiet=False)
                raise_box.assert_called_once_with()
                activate.assert_called_once_with()
                extra.assert_not_called()
            box.button(QMessageBox.StandardButton.No).click()
            self.assertEqual([], tasks)

            addon.offer_update(candidate, 241100)
            addon.offer_update(candidate, 241100)
            visible = [box for box in mw.findChildren(QMessageBox) if box.isVisible()]
            self.assertEqual(1, len(visible))
            visible[0].button(QMessageBox.StandardButton.Yes).click()
            self.assertEqual(1, len(tasks))
            with self.subTest("manual check reports a pending download"), patch.object(addon, "tooltip") as notice, \
                    patch.object(mw.taskman, "run_in_background") as extra:
                addon.check_updates(quiet=True)
                notice.assert_not_called()
                addon.check_updates(quiet=False)
                notice.assert_called_once_with(addon.tr("Downloading the AnkiQuest update…"))
                extra.assert_not_called()
            finish(tasks)
            downloaded.assert_called_once()
            install.assert_called_once_with(downloaded.call_args.args[1], candidate, 241100)
            self.assertFalse(downloaded.call_args.args[1].parent.exists())

            # Closing the profile first dismisses a question, then discards a late download.
            addon.offer_update(candidate, 241100)
            box = next(box for box in mw.findChildren(QMessageBox) if box.isVisible())
            addon._close_profile_work()
            self.assertFalse(box.isVisible())
            self.assertEqual([], tasks)
            addon.offer_update(candidate, 241100)
            box = next(box for box in mw.findChildren(QMessageBox) if box.isVisible())
            box.button(QMessageBox.StandardButton.Yes).click()
            addon._close_profile_work()
            finish(tasks)
            install.assert_called_once()

    def test_conquest_labels_use_real_front_fields(self):
        from addon_loader import load_in_package
        conquests = load_in_package("aq_label_smoke", "conquests")
        with tempfile.TemporaryDirectory(prefix="ankiquest-label-") as folder:
            col = Collection(str(Path(folder) / "collection.anki2"))
            try:
                notetype = col.models.by_name("Basic")
                notetype["tmpls"][0]["qfmt"] = "{{Front}} Meaning?{{type:Back}}"
                col.models.save(notetype)
                note = col.new_note(notetype)
                note["Front"], note["Back"] = "(B1L01-3-10) 不客氣", "you're welcome"
                col.add_note(note, 1)
                at = 1_793_183_400_000
                col.db.execute(
                    "insert into revlog (id,cid,usn,ease,ivl,lastIvl,factor,time,type) values (?,?,0,3,25,8,2500,7000,1)",
                    at, note.cards()[0].id,
                )
                self.assertEqual(("不客氣", ""), conquests._local(col, at))
            finally:
                col.close()

    def test_optimize_reminder_reads_a_real_collection(self):
        # lastFsrsOptimize, the FSRS switch, RWKV keys synced from Android and the day cutoff,
        # as this Anki stores them; deck options open by deck id.
        from aqt import deckoptions
        from addon_loader import load_in_package
        rule = load_in_package("aq_optimize_smoke", "optimize_reminder")
        self.assertTrue(callable(deckoptions.display_options_for_deck_id))
        with tempfile.TemporaryDirectory(prefix="ankiquest-optimize-") as folder:
            # Ten days old, since Anki reads lastFsrsOptimize 0, the first day, as never.
            path = str(Path(folder) / "collection.anki2")
            col = Collection(path)
            col.db.execute("update col set crt = crt - 10 * 86400")
            col.close()
            col = Collection(path)
            try:
                self.assertEqual(10, col.sched.today)
                found = rule.inputs(col, 5)
                self.assertEqual((5, None, 0, [rule.Scheduler.SM2]), (found.now_ms, found.last_optimized_ms, found.reviews_since, found.presets))
                self.assertEqual(col.decks.get_current_id(), found.deck)

                config = col.decks.all_config()[0]
                config["rwkvReviewEnabled"] = True
                col.decks.update_config(config)
                col.set_config("fsrs", True)
                col.set_config("lastFsrsOptimize", col.sched.today)
                col.db.execute(
                    "insert into revlog (id,cid,usn,ease,ivl,lastIvl,factor,time,type) values (?,1,0,3,1,1,2500,1000,1)",
                    (col.sched.day_cutoff - 1) * 1000,
                )
                # Optimized today: its time is the end of today, so today's answer doesn't count.
                found = rule.inputs(col, 5)
                self.assertEqual(
                    (col.sched.day_cutoff * 1000, 0, [rule.Scheduler.RWKV_CURVE]),
                    (found.last_optimized_ms, found.reviews_since, found.presets),
                )
                col.set_config("lastFsrsOptimize", col.sched.today - 1)
                found = rule.inputs(col, 5)
                self.assertEqual(((col.sched.day_cutoff - 86400) * 1000, 1), (found.last_optimized_ms, found.reviews_since))
            finally:
                col.close()

    def test_optimize_reminder_opens_a_regular_decks_options_from_a_filtered_deck(self):
        # Anki opens a filtered deck's options in FilteredDeckConfigDialog, which has no presets
        # and no Optimize All Presets. Runs Anki's own routing; only the windows are recorded.
        from aqt import deckoptions
        from addon_loader import load_in_package
        ui = load_in_package("aq_optimize_filtered", "optimize_reminder_ui")
        rule = ui.rule
        with tempfile.TemporaryDirectory(prefix="ankiquest-optimize-") as folder:
            col = Collection(str(Path(folder) / "collection.anki2"))
            try:
                spanish = col.decks.id("Spanish")
                col.decks.id("Zoology")
                filtered = col.decks.new_filtered("Filtered Deck 1")
                col.decks.select(filtered)
                opened = []
                remind = rule.Remind(rule.Since.NEVER, rule.Wording.FSRS)
                with ExitStack() as stack:
                    stack.enter_context(patch.object(aqt, "mw", SimpleNamespace(col=col, app=app), create=True))
                    stack.enter_context(patch.object(deckoptions, "DeckOptionsDialog", lambda _, deck: opened.append(("DeckOptionsDialog", deck["id"]))))
                    stack.enter_context(patch.object(aqt.dialogs, "open", lambda name, *_, **kwargs: opened.append((name, kwargs.get("deck_id")))))
                    stack.enter_context(patch.object(ui, "ask", return_value=ui.Choice.OPEN))
                    stack.enter_context(patch.object(rule, "verdict", return_value=remind))
                    ui.offer(SimpleNamespace(col=col), {}, Mock())

                # The first regular deck in the deck list; the player's selection stays.
                self.assertEqual([("DeckOptionsDialog", spanish)], opened)
                self.assertEqual(filtered, col.decks.get_current_id())
            finally:
                col.close()

    def test_deck_copy_exports_and_imports(self):
        # copies.export_deck picks the exporter by Anki version; the package must import with its note.
        from anki.import_export_pb2 import ImportAnkiPackageRequest
        from addon_loader import load_in_package
        copies = load_in_package("aq_copies_smoke", "copies")
        with tempfile.TemporaryDirectory(prefix="ankiquest-copy-") as folder:
            col = Collection(str(Path(folder) / "sender.anki2"))
            try:
                deck_id = col.decks.id("Spanish::Verbs")
                note = col.new_note(col.models.by_name("Basic"))
                note["Front"], note["Back"] = "hablar", "to speak"
                col.add_note(note, deck_id)
                package = str(Path(folder) / "copy.apkg")
                copies.export_deck(col, deck_id, package)
            finally:
                col.close()
            col = Collection(str(Path(folder) / "recipient.anki2"))
            try:
                col.import_anki_package(ImportAnkiPackageRequest(package_path=package))
                self.assertEqual(["hablar"], [col.get_note(nid)["Front"] for nid in col.find_notes("")])
                self.assertIsNotNone(col.decks.by_name("Spanish::Verbs"))
            finally:
                col.close()

    def test_channel_conflicts_and_repeat_updates_preserve_enabled_state(self):
        with tempfile.TemporaryDirectory(prefix="ankiquest-channels-") as folder:
            pm = ProfileManager(Path(folder))
            pm.setupMeta()
            try:
                pm.load(pm.profiles()[0])
                mw = AnkiQt.__new__(AnkiQt)
                QMainWindow.__init__(mw)
                mw.pm = pm
                mw.form = Ui_MainWindow()
                mw.form.setupUi(mw)
                manager = AddonManager(mw)
                archives = {}
                # The flags of the GitHub release and the AnkiWeb upload (addon.yml).
                for flags, name in ((("--updates", "github"), "ankiquest"), (("--ankiweb",), "414948448")):
                    archive = Path(folder) / (name + ".ankiaddon")
                    package(archive, *flags)
                    archives[name] = archive
                # The current profile owns account upload cursors, independent of package name.
                cursors = {"https://quest.example": {"sam": {"through": 123456}}}
                pm.profile["ankiquestUploadsByAccount"] = cursors
                for name, other in (("ankiquest", "414948448"), ("414948448", "ankiquest")):
                    for _ in range(2):
                        installed = manager.install(str(archives[name]))
                        self.assertIsInstance(installed, InstallOk)
                        self.assertTrue(manager.isEnabled(name))
                        if other in manager.allAddons():
                            self.assertFalse(manager.isEnabled(other))
                        self.assertEqual(cursors, pm.profile["ankiquestUploadsByAccount"])
                # Anki preserves disabled copies when updating them. A fresh
                # GitHub installation also disables the numeric AnkiWeb copy.
                installed = manager.install(str(archives["ankiquest"]))
                self.assertIsInstance(installed, InstallOk)
                self.assertFalse(manager.isEnabled("ankiquest"))
                self.assertTrue(manager.isEnabled("414948448"))
                manager.deleteAddon("ankiquest")
                installed = manager.install(str(archives["ankiquest"]))
                self.assertIsInstance(installed, InstallOk)
                self.assertTrue(manager.isEnabled("ankiquest"))
                self.assertFalse(manager.isEnabled("414948448"))
                self.assertEqual(414948448, manager.addon_meta("414948448").ankiweb_id())
                self.assertIsNone(manager.addon_meta("ankiquest").ankiweb_id())
            finally:
                pm.db.close()
                mw.deleteLater()
                app.processEvents()

    def test_load_hooks_and_window_apis(self):
        with ExitStack() as scope:
            folder = scope.enter_context(tempfile.TemporaryDirectory(prefix="ankiquest-smoke-"))
            pm = ProfileManager(Path(folder))
            pm.setupMeta()
            scope.callback(pm.db.close)
            pm.load(pm.profiles()[0])
            mw = AnkiQt.__new__(AnkiQt)
            QMainWindow.__init__(mw)
            mw.app, mw.pm, mw.state = app, pm, "deckBrowser"
            mw.form = Ui_MainWindow()
            mw.form.setupUi(mw)
            mw.col = Collection(str(Path(pm.profileFolder()) / "collection.anki2"))
            scope.callback(mw.col.close)
            mw.backend = mw.col._backend
            mw.taskman, mw.progress = TaskManager(mw), ProgressManager(mw)
            scope.callback(mw.taskman._no_collection_executor.shutdown)
            scope.callback(mw.taskman._collection_executor.shutdown)
            aqt.mw = mw
            # Inspect the real screen APIs without starting Chromium renderer processes.
            mw.deckBrowser = DeckBrowser.__new__(DeckBrowser)
            mw.reviewer = Reviewer.__new__(Reviewer)
            mw.addonManager = AddonManager(mw)
            archive = Path(folder) / "ankiquest.ankiaddon"
            package(archive, "--updates", "github")
            installed = mw.addonManager.install(str(archive), manifest={"package": "ankiquest_smoke"})
            self.assertIsInstance(installed, InstallOk)
            self.assertTrue(installed.compatible)
            metadata = mw.addonManager.addon_meta("ankiquest_smoke")
            self.assertEqual("addon-13", metadata.human_version)
            self.assertEqual("AnkiQuest", metadata.human_name())
            module = importlib.import_module("ankiquest_smoke")
            try:
                paths, hooks = members(addon_trees())
                for name in hooks:
                    self.assertTrue(hasattr(aqt.gui_hooks, name), name)
                for path in paths:
                    value = mw
                    for part in path:
                        self.assertTrue(hasattr(value, part), ".".join(path))
                        value = getattr(value, part)
                self.assertEqual("AnkiQuest", module._tools.title())
                # The installed build.json turns the update check on.
                self.assertIs(module.updates.UpdateSource.GITHUB, module.updates.SOURCE)
                self.check_update_offer(module, mw)
                # Eleven destinations, a separator, then Rate AnkiQuest, AnkiQuest changelog and Report a bug.
                actions = module._tools.actions()
                self.assertEqual(15, len(actions))
                self.assertEqual(1, sum(action.text() == "Preset schedulers" for action in actions))
                today = next(action for action in module._tools.actions() if action.text() == "Today")
                api = Mock(configured=False, base="https://example.test", user="sam")
                with patch.object(module, "client", return_value=api), patch.object(module, "open_account") as sign_in, \
                        patch.object(mw, "moveToState") as move, patch.object(module.web, "open_page") as website:
                    today.trigger()
                    sign_in.assert_called_once_with()
                    move.assert_not_called()
                    api.configured = True
                    today.trigger()
                    move.assert_called_once_with("deckBrowser")
                    sign_in.assert_called_once_with()
                    website.assert_not_called()
                    next(action for action in module._tools.actions() if action.text() == "Website").trigger()
                    website.assert_called_once_with(mw, api, "/#sam", module.openLink, module.tooltip)
                # The countdown search is one Anki accepts, escapes included.
                for deck in ("Default", 'Math "Calc" 1_2*\\b'):
                    mw.col.find_cards(module.countdowns.search(deck, 3))
                self.assertIsNone(module.home.countdown_view())
                content = DeckBrowserContent(tree="", stats="")
                module.on_deck_browser(mw.deckBrowser, content)
                self.assertIn("AnkiQuest", content.stats)
                # Exercise the real scheduler, timebox and timer signatures used by the add-on.
                mw.col.startTimebox()
                preferences = mw.col.get_preferences()
                preferences.scheduling.rollover = 7
                mw.col.set_preferences(preferences)
                self.assertEqual(7, mw.col.get_config("rollover", 4))
                self.assertGreater(mw.col.sched.day_cutoff, 0)
                timer = mw.progress.timer(10000, lambda: None, repeat=True, parent=mw)
                timer.stop()
                self.assertIsNotNone(mw.addonManager.getConfig(module.__name__))
            finally:
                mw.deleteLater()
                app.processEvents()
                sys.modules.pop("ankiquest_smoke", None)


if __name__ == "__main__":
    unittest.main()
