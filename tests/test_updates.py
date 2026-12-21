"""Desktop add-on self-update decisions; run with python -m unittest discover -s tests."""

import hashlib
import json
import tempfile
from concurrent.futures import Future
from http import HTTPStatus
import unittest
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

from addon_loader import ANKI_VERSION, load_in_package
import test_deck_completion as fixture

updates = load_in_package("ankiquest_updates", "updates")
client = load_in_package("ankiquest_updates", "client")

ANKI_23_10 = 231000
ANKI_24_11 = 241100
LEGACY = "ankiquest.ankiaddon"
CURRENT = "ankiquest-24.11.ankiaddon"
NIGHTLY = "https://github.com/AnkiQuest/AnkiQuest-Desktop/releases/download/addon-nightly/"


def release(tag, prerelease=False, draft=False, package=True, names=(LEGACY,)):
    names = names if package else ()
    assets = [{"name": name, "browser_download_url": "https://example.test/%s/%s" % (tag, name)} for name in names]
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft, "assets": assets}


def answers(pages):
    """A fetch stand-in that answers by URL; a missing URL is a 404, as GitHub answers a missing asset."""
    asked = []

    def get(url, timeout=20):
        asked.append(url)
        if url not in pages:
            raise client.ServerError(HTTPStatus.NOT_FOUND, "")
        return pages[url]

    get.asked = asked
    return get


class UpdateTests(unittest.TestCase):
    def test_stable_is_the_highest_published_addon_release(self):
        listing = json.dumps([
            release("addon-9"), release("addon-10"), release("addon-11", draft=True),
            release("addon-nightly", prerelease=True), release("quest-17"), release("addon-12", package=False),
        ]).encode()
        best = updates.latest_stable(ANKI_23_10, lambda url, timeout=20: listing)
        self.assertEqual((best["release"], best["nightly"]), (10, 0))
        self.assertEqual(best["url"], "https://example.test/addon-10/" + LEGACY)

    def test_stable_reads_only_the_newest_selected_packages_checksum(self):
        older = release("addon-15", names=(CURRENT, "SHA256SUMS"))
        newest = release("addon-16", names=(LEGACY, CURRENT, "SHA256SUMS"))
        sums_url = "https://example.test/addon-16/SHA256SUMS"
        get = answers({
            updates.RELEASES_URL: json.dumps([older, newest]).encode(),
            sums_url: ("%s  %s\n%s  %s\n" % ("a" * 64, LEGACY, "b" * 64, CURRENT)).encode(),
        })
        self.assertEqual("b" * 64, updates.latest_stable(ANKI_24_11, get)["sha256"])
        self.assertEqual([updates.RELEASES_URL, sums_url], get.asked)
        self.assertEqual("a" * 64, updates.latest_stable(ANKI_23_10, get)["sha256"])

    def test_stable_can_verify_an_older_release_with_github_asset_digest(self):
        older = release("addon-15", names=(CURRENT,))
        older["assets"][0]["digest"] = "sha256:" + "a" * 64
        candidate = updates.latest_stable(ANKI_24_11, lambda url, timeout=20: json.dumps([older]).encode())
        self.assertEqual("a" * 64, candidate["sha256"])

    def test_stable_refuses_ambiguous_or_missing_manifest_entries(self):
        newest = release("addon-16", names=(CURRENT, "SHA256SUMS"))
        listing = json.dumps([newest]).encode()
        sums_url = "https://example.test/addon-16/SHA256SUMS"
        line = "%s  %s\n" % ("a" * 64, CURRENT)
        for data in (line + line, "%s  %s\n" % ("a" * 64, LEGACY), "invalid  " + CURRENT, ""):
            with self.subTest(data=data), self.assertRaises(ValueError):
                updates.latest_stable(ANKI_24_11, answers({updates.RELEASES_URL: listing, sums_url: data.encode()}))

    def test_stable_refuses_disagreement_between_manifest_and_github(self):
        newest = release("addon-16", names=(CURRENT, "SHA256SUMS"))
        newest["assets"][0]["digest"] = "sha256:" + "a" * 64
        get = answers({
            updates.RELEASES_URL: json.dumps([newest]).encode(),
            "https://example.test/addon-16/SHA256SUMS": ("%s  %s\n" % ("b" * 64, CURRENT)).encode(),
        })
        with self.assertRaises(ValueError):
            updates.latest_stable(ANKI_24_11, get)

    def test_nightly_metadata_points_at_the_rolling_release(self):
        meta = json.dumps({"release": 10, "nightly": 3, "commit": "1a2b3c4d5e"}).encode()
        nightly = updates.latest_nightly(ANKI_23_10, lambda url, timeout=20: meta)
        self.assertEqual((nightly["release"], nightly["nightly"]), (10, 3))
        self.assertEqual(nightly["url"], NIGHTLY + LEGACY)
        self.assertIsNone(updates.latest_nightly(ANKI_23_10, lambda url, timeout=20: b'{"release": 0, "nightly": 1}'))

    def test_nightly_binds_the_download_to_the_metadata_version(self):
        package = b"PK\x03\x04nightly"
        version = {"release": 15, "nightly": 2, "commit": "c", "sha256": hashlib.sha256(package).hexdigest()}
        get = answers({NIGHTLY + "addon-nightly-24.11.json": json.dumps(version).encode()})
        candidate = updates.latest_nightly(ANKI_24_11, get)
        self.assertEqual(version["sha256"], candidate["sha256"])
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "update.ankiaddon"
            # The rolling asset might have been replaced between checking and downloading.
            with self.assertRaises(ValueError):
                updates.download(candidate, target, lambda url, timeout=20: b"PK\x03\x04later")
            self.assertFalse(target.exists())

    def test_stable_builds_for_anki_24_11_need_anki_24_11(self):
        # From the bridge release on, builds for Anki 24.11 are published only as CURRENT.
        listing = json.dumps([release("addon-15", names=(CURRENT,)), release("addon-14")]).encode()
        older = updates.latest_stable(ANKI_23_10, lambda url, timeout=20: listing)
        self.assertEqual((older["release"], older["url"]), (14, "https://example.test/addon-14/" + LEGACY))
        newer = updates.latest_stable(ANKI_24_11, lambda url, timeout=20: listing)
        self.assertEqual((newer["release"], newer["url"]), (15, "https://example.test/addon-15/" + CURRENT))

    def test_stable_prefers_the_build_for_the_newest_anki_it_runs_on(self):
        listing = json.dumps([release("addon-14", names=(LEGACY, CURRENT))]).encode()
        self.assertTrue(updates.latest_stable(ANKI_24_11, lambda url, timeout=20: listing)["url"].endswith(CURRENT))
        self.assertTrue(updates.latest_stable(ANKI_23_10, lambda url, timeout=20: listing)["url"].endswith(LEGACY))

    def test_nightly_for_anki_24_11_reads_its_own_metadata(self):
        get = answers({
            NIGHTLY + "addon-nightly-24.11.json": b'{"release": 15, "nightly": 2, "commit": "c"}',
            NIGHTLY + "addon-nightly.json": b'{"release": 14, "nightly": 0, "commit": "b"}',
        })
        nightly = updates.latest_nightly(ANKI_24_11, get)
        self.assertEqual((nightly["release"], nightly["nightly"], nightly["url"]), (15, 2, NIGHTLY + CURRENT))
        nightly = updates.latest_nightly(ANKI_23_10, get)
        self.assertEqual((nightly["release"], nightly["url"]), (14, NIGHTLY + LEGACY))

    def test_nightly_falls_back_while_no_24_11_build_is_published(self):
        get = answers({NIGHTLY + "addon-nightly.json": b'{"release": 14, "nightly": 3, "commit": "b"}'})
        nightly = updates.latest_nightly(ANKI_24_11, get)
        self.assertEqual((nightly["release"], nightly["nightly"], nightly["url"]), (14, 3, NIGHTLY + LEGACY))

    def test_anki_23_10_never_asks_for_24_11_builds(self):
        get = answers({NIGHTLY + "addon-nightly.json": b'{"release": 14, "nightly": 3, "commit": "b"}'})
        updates.latest_nightly(ANKI_23_10, get)
        self.assertEqual([NIGHTLY + "addon-nightly.json"], get.asked)

    def test_missing_nightly_metadata_for_every_build_is_reported(self):
        with self.assertRaises(client.ServerError):
            updates.latest_nightly(ANKI_24_11, answers({}))
        self.assertIsNone(updates.latest_nightly(ANKI_23_10 - 1, answers({})))

    def test_nightly_errors_other_than_a_missing_build_are_reported(self):
        def get(url, timeout=20):
            raise client.ServerError(HTTPStatus.SERVICE_UNAVAILABLE, "")

        with self.assertRaises(client.ServerError):
            updates.latest_nightly(ANKI_24_11, get)

    def test_the_manifest_minimum_names_a_published_build(self):
        manifest = json.loads((Path(__file__).resolve().parents[1] / "addon/manifest.json").read_text("utf-8"))
        self.assertIn(manifest["min_point_version"], [build.minimum for build in updates.BUILDS])
        self.assertEqual(sorted(updates.BUILDS, reverse=True), list(updates.BUILDS), "newest minimum first")

    def test_releases_publish_the_build_for_the_manifest_minimum(self):
        # Copies older than the bridge release read only the legacy names; they must never get
        # a build their Anki cannot load, so new builds use the names of their own minimum.
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "addon/manifest.json").read_text("utf-8"))
        build = next(build for build in updates.BUILDS if build.minimum == manifest["min_point_version"])
        workflow = (root / ".github/workflows/addon.yml").read_text("utf-8")
        self.assertIn("--output %s" % build.package, workflow)
        self.assertIn("--metadata %s" % build.metadata, workflow)
        self.assertIn('gh release create "$GITHUB_REF_NAME" %s ' % build.package, workflow)
        self.assertIn('sha256sum -- %s ankiquest-ankiweb.ankiaddon > SHA256SUMS' % build.package, workflow)
        self.assertIn('gh release create "$GITHUB_REF_NAME" %s ankiquest-ankiweb.ankiaddon SHA256SUMS' % build.package, workflow)
        self.assertIn('jq --arg sha256 "$digest"', workflow)
        self.assertIn('(cd legacy && sha256sum -- %s) >> SHA256SUMS' % updates.BUILDS[-1].package, workflow)
        legacy = updates.BUILDS[-1]
        nightly = workflow.split("      - name: Publish nightly\n", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("tag: addon-nightly", nightly)
        files = nightly.split("          files: |\n", 1)[1].splitlines()
        self.assertEqual(
            {build.package, build.metadata, "ankiquest-ankiweb.ankiaddon", "SHA256SUMS",
             "legacy/" + legacy.package, "legacy/" + legacy.metadata},
            {line.strip() for line in files if line.startswith("            ")},
        )

    def test_newer_orders_release_then_nightly_and_never_updates_a_local_copy(self):
        stable10 = {"release": 10, "nightly": 0}
        nightly10 = {"release": 10, "nightly": 2}
        stable11 = {"release": 11, "nightly": 0}
        self.assertTrue(updates.newer(nightly10, stable10))
        self.assertTrue(updates.newer(stable11, nightly10))
        self.assertFalse(updates.newer(stable10, nightly10))
        self.assertFalse(updates.newer(stable10, stable10))
        self.assertFalse(updates.newer(stable11, None))

    def test_installed_reads_the_packaged_version_only(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(updates.installed(folder))
            (Path(folder) / "version.json").write_text('{"release": 10, "nightly": 2, "commit": "abcdef123"}', "utf-8")
            version = updates.installed(folder)
            self.assertEqual(updates.label(version), "addon-10 nightly 2 (abcdef1)")
            (Path(folder) / "version.json").write_text('{"release": "10"}', "utf-8")
            self.assertIsNone(updates.installed(folder))
        self.assertEqual(updates.label({"release": 10, "nightly": 0, "commit": ""}), "addon-10")

    def test_checks_at_most_daily_and_refuses_non_packages(self):
        self.assertTrue(updates.due(0, 5))
        self.assertFalse(updates.due(1_000, 1_000 + updates.DAY_MS - 1))
        self.assertTrue(updates.due(1_000, 1_000 + updates.DAY_MS))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "a.ankiaddon"
            with self.assertRaises(ValueError):
                updates.download({"url": "u", "sha256": hashlib.sha256(b"<html>").hexdigest()}, target,
                                 lambda url, timeout=20: b"<html>")
            package = b"PK\x03\x04data"
            updates.download({"url": "u", "sha256": hashlib.sha256(package).hexdigest()}, target,
                             lambda url, timeout=20: package)
            self.assertEqual(target.read_bytes()[:2], b"PK")

    def test_download_rejects_missing_or_malformed_digest_before_fetch(self):
        package = b"PK\x03\x04data"
        for digest in (None, "", "g" * 64, "a" * 63, 1):
            with self.subTest(digest=digest), tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "update.ankiaddon"
                get = Mock(return_value=package)
                with self.assertRaises(ValueError):
                    updates.download({"url": "u", "sha256": digest}, target, get)
                get.assert_not_called()
                self.assertFalse(target.exists())

    def test_download_does_not_replace_a_file_on_checksum_mismatch(self):
        package = b"PK\x03\x04data"
        candidate = {"url": "u", "sha256": hashlib.sha256(package).hexdigest()}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "update.ankiaddon"
            target.write_bytes(b"old")
            with self.assertRaises(ValueError):
                updates.download(candidate, target, lambda url, timeout=20: b"PK\x03\x04tampered")
            self.assertEqual(b"old", target.read_bytes())


class UpdateSourceTests(unittest.TestCase):
    def test_build_json_names_the_update_source_and_anything_else_is_none(self):
        with tempfile.TemporaryDirectory() as folder:
            build = Path(folder) / "build.json"
            self.assertIs(updates.UpdateSource.NONE, updates.source(folder))
            for text, expected in (
                ('{"updates": "github"}', updates.UpdateSource.GITHUB),
                ('{"updates": "none"}', updates.UpdateSource.NONE),
                ('{"updates": "nightly"}', updates.UpdateSource.NONE),
                ('{"updates": []}', updates.UpdateSource.NONE),
                ("[]", updates.UpdateSource.NONE),
                ("{", updates.UpdateSource.NONE),
            ):
                build.write_text(text, "utf-8")
                self.assertIs(expected, updates.source(folder), text)

    def test_ankiweb_installs_never_update_from_github(self):
        with tempfile.TemporaryDirectory() as folder:
            installed = Path(folder) / "414948448"
            installed.mkdir()
            (installed / "build.json").write_text('{"updates": "github"}', "utf-8")
            self.assertIs(updates.UpdateSource.NONE, updates.source(installed))

    def test_a_source_checkout_does_not_update_itself(self):
        self.assertIs(updates.UpdateSource.NONE, updates.SOURCE)


class UpdateOwnership(unittest.TestCase):
    setUp = fixture.RefreshTests.setUp
    run_task = fixture.RefreshTests.run_task
    read_rows = fixture.RefreshTests.read_rows
    write_config = fixture.RefreshTests.write_config

    def installed(self, folder):
        (Path(folder) / "version.json").write_text(json.dumps({"release": 11, "nightly": 0}), "utf-8")
        self.addon.ADDON_DIR = Path(folder)
        self.addon.updates.available = Mock(return_value={"release": 12, "nightly": 0, "commit": "", "url": "u"})
        self.addon.updates.download = Mock()
        self.addon.offer_update = Mock()

    def test_builds_without_updates_never_check_download_or_install(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.NONE
            self.addon.check_updates(quiet=False)
            self.addon.maybe_check_updates()
            self.addon.updates.available.assert_not_called()
            self.addon.offer_update.assert_not_called()
            self.addon.updates.download.assert_not_called()
            self.addon.tooltip.assert_not_called()
            self.assertNotIn(self.addon.UPDATE_CHECK_KEY, self.mw.pm.profile)

    def test_github_builds_offer_a_newer_release(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.addon.maybe_check_updates()
            self.addon.updates.available.assert_called_once_with("stable", ANKI_23_10)
            self.addon.offer_update.assert_called_once()

    def test_check_finishing_after_a_profile_switch_discards_the_offer(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.mw.taskman.run_in_background = Mock()
            self.addon.maybe_check_updates()
            work, done = self.mw.taskman.run_in_background.call_args.args
            result = Future()
            result.set_result(work())
            self.mw.pm.profile = {}
            done(result)
            self.addon.offer_update.assert_not_called()

    def test_manual_check_joins_the_pending_automatic_check(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.addon.updates.available.return_value = None
            self.mw.taskman.run_in_background = Mock()
            self.addon.maybe_check_updates()
            self.addon.check_updates(quiet=False)
            self.mw.taskman.run_in_background.assert_called_once()
            work, done = self.mw.taskman.run_in_background.call_args.args
            self.run_task(work, done)
            self.assertIn("up to date", self.addon.tooltip.call_args.args[0])
            self.addon.offer_update.assert_not_called()

    def test_closing_profile_invalidates_check_before_profile_is_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.mw.taskman.run_in_background = Mock()
            self.addon.maybe_check_updates()
            old_work, old_done = self.mw.taskman.run_in_background.call_args.args
            self.addon._close_profile_work()
            self.addon.check_updates(quiet=False)
            work, done = self.mw.taskman.run_in_background.call_args.args
            self.run_task(old_work, old_done)
            self.addon.offer_update.assert_not_called()
            self.run_task(work, done)
            self.addon.offer_update.assert_called_once()

    def test_channel_change_supersedes_a_pending_check(self):
        with tempfile.TemporaryDirectory() as folder:
            self.installed(folder)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.mw.taskman.run_in_background = Mock()
            self.addon.maybe_check_updates()
            old_work, old_done = self.mw.taskman.run_in_background.call_args.args
            self.settings["update_channel"] = "nightly"
            self.addon.check_updates(quiet=False)
            self.assertEqual(self.mw.taskman.run_in_background.call_count, 2)
            work, done = self.mw.taskman.run_in_background.call_args.args
            self.run_task(old_work, old_done)
            self.addon.offer_update.assert_not_called()
            self.run_task(work, done)
            self.addon.updates.available.assert_called_with("nightly", ANKI_23_10)
            self.addon.offer_update.assert_called_once()

    def test_accepted_update_rejects_tampered_package_before_install(self):
        candidate = {"url": "u", "release": 12, "nightly": 0, "commit": "",
                     "sha256": hashlib.sha256(b"PK\x03\x04expected").hexdigest()}
        fetch = Mock(return_value=b"PK\x03\x04tampered")
        self.addon.updates.download = Mock(side_effect=lambda candidate, target: updates.download(candidate, target, fetch))
        self.addon.install_update = Mock()
        self.addon._download_update(candidate, ANKI_23_10, self.mw.pm.profile)
        self.addon.install_update.assert_not_called()
        self.addon.tooltip.assert_called_once()
        self.assertIn("checksum", self.addon.tooltip.call_args.args[0])


class RefusedUpdates(unittest.TestCase):
    """A build found incompatible is remembered: not downloaded and not offered again."""

    def test_an_incompatible_build_is_remembered_until_another_appears(self):
        profile = {}
        refused = {"release": 16, "nightly": 0, "commit": "abc"}
        updates.remember_refused(profile, refused, ANKI_23_10)
        self.assertTrue(updates.refused(profile, refused, ANKI_23_10))
        # Another candidate is still offered: only the build that failed is remembered.
        self.assertFalse(updates.refused(profile, {"release": 17, "nightly": 0, "commit": "abc"}, ANKI_23_10))
        self.assertFalse(updates.refused(profile, {"release": 16, "nightly": 1, "commit": "abc"}, ANKI_23_10))
        updates.remember_refused(profile, {"release": 17, "nightly": 0, "commit": "abc"}, ANKI_23_10)
        self.assertFalse(updates.refused(profile, refused, ANKI_23_10))

    def test_upgrading_anki_offers_the_refused_build_again(self):
        profile = {}
        refused = {"release": 16, "nightly": 0, "commit": ""}
        updates.remember_refused(profile, refused, ANKI_23_10)
        self.assertTrue(updates.refused(profile, refused, ANKI_23_10))
        # The refusal outlived its reason: Anki 24.11 can run it, so it is offered again.
        self.assertFalse(updates.refused(profile, refused, ANKI_24_11))

    def test_without_a_remembered_build_nothing_is_refused(self):
        self.assertFalse(updates.refused({}, {"release": 16, "nightly": 0, "commit": ""}, ANKI_23_10))
        self.assertFalse(updates.refused({"ankiquestUpdateRefused": (16, 1, "abc")}, {"release": 16, "nightly": 0, "commit": ""}, ANKI_23_10))
        self.assertFalse(updates.refused({}, None, ANKI_23_10))


class RefusedOffering(unittest.TestCase):
    setUp = fixture.RefreshTests.setUp
    run_task = fixture.RefreshTests.run_task
    read_rows = fixture.RefreshTests.read_rows
    write_config = fixture.RefreshTests.write_config

    def installed(self, folder, tag):
        (Path(folder) / "version.json").write_text(json.dumps({"release": 11, "nightly": 0}), "utf-8")
        self.addon.ADDON_DIR = Path(folder)
        candidate = {"release": tag, "nightly": 0, "commit": "abc", "url": "u"}
        self.addon.updates.available = Mock(return_value=candidate)
        self.addon.updates.download = Mock()
        self.addon.offer_update = Mock()
        return candidate

    def confirm_incompatible(self, candidate):
        # Anki's installer would find the package needs a newer Anki: the shipped guard reads
        # the manifest out of a real package, shows its tooltip and keeps the installed add-on.
        self.addon.mw.addonManager.readManifestFile = Mock(return_value={
            "package": "ankiquest",
            "min_point_version": ANKI_24_11,
        })
        self.addon.mw.addonManager.install = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "update.ankiaddon"
            with ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", "{}")
            self.addon.install_update(str(path), candidate, ANKI_23_10)
        self.addon.tooltip.assert_called_once()
        self.addon.mw.addonManager.install.assert_not_called()

    def check(self, quiet):
        self.addon.check_updates(quiet=quiet)

    def test_an_incompatible_build_is_downloaded_and_complained_about_once(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self.installed(folder, 16)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.addon.maybe_check_updates()
            self.addon.offer_update.assert_called_once()
            self.confirm_incompatible(candidate)

            # The next day's check finds the same candidate and skips it entirely.
            self.addon.mw.pm.profile[self.addon.UPDATE_CHECK_KEY] = 0
            self.addon.offer_update.reset_mock()
            self.addon.tooltip.reset_mock()
            self.addon.maybe_check_updates()
            self.addon.offer_update.assert_not_called()
            self.assertTrue(updates.refused(self.addon.mw.pm.profile, candidate, ANKI_23_10))

            # A newer build is offered again.
            self.addon.mw.pm.profile[self.addon.UPDATE_CHECK_KEY] = 0
            newer = dict(candidate, release=17)
            self.addon.updates.available = Mock(return_value=newer)
            self.addon.maybe_check_updates()
            self.addon.offer_update.assert_called_once()

    def test_a_manual_check_on_a_refused_build_says_why(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self.installed(folder, 16)
            self.addon.updates.SOURCE = self.addon.updates.UpdateSource.GITHUB
            self.addon.maybe_check_updates()
            self.addon.offer_update.assert_called_once()
            self.confirm_incompatible(candidate)

            # A quiet check stays silent.
            self.addon.offer_update.reset_mock()
            self.addon.tooltip.reset_mock()
            self.check(quiet=True)
            self.addon.offer_update.assert_not_called()
            self.addon.tooltip.assert_not_called()

            # A manual check never claims to be up to date: the newer build still exists.
            self.check(quiet=False)
            self.addon.offer_update.assert_not_called()
            self.assertIn("incompatible", self.addon.tooltip.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
