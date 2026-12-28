"""Signing out drops account data without losing the upload checkpoint."""

import time
from unittest.mock import Mock, patch

from test_addon_uploads import HeldTasks as _HeldTasks


class SignOut(_HeldTasks):
    def setUp(self):
        super().setUp()
        self.addon.client = self.current_client
        self.addon.refresh_shared_decks = Mock()
        self.addon.poll = Mock()
        self.home.sync_goal = Mock()
        self.now = int(time.time() * 1000)
        self.profile = self.mw.pm.profile
        self.checkpoint = self.addon._upload_prefs(self.api)
        self.checkpoint.update(through=self.now - 1000, shared={5: ["friend"]})

    def current_client(self):
        if not self.addon.config()["token"]:
            return self.addon.Client("", "", "")
        self.api.token = self.addon.config()["token"]
        return self.api

    def sign_out(self):
        self.addon.ui.settings_dialog = Mock(return_value={"url": "", "user": "", "token": ""})
        self.addon.open_settings()

    def test_sign_out_clears_the_inbox_and_display_caches(self):
        self.addon.state["inbox"] = [{"id": 4, "body": "Private message"}]
        self.profile[self.addon.INBOX_KEY] = 4
        self.profile[self.home.PLAN_KEY] = {"target": 42}
        self.home.local["board"] = [{"user": "hill"}]
        for key in ("board_request", "board_retry", "goal_request"):
            self.home.local[key] = object()

        self.sign_out()

        self.assertEqual("", self.addon.config()["token"])
        self.assertEqual("", self.settings["user"])
        self.assertEqual([], self.addon.state["inbox"])
        self.assertNotIn(self.addon.INBOX_KEY, self.profile)
        self.assertNotIn(self.home.PLAN_KEY, self.profile)
        self.assertIsNone(self.home.local["board"])
        for key in ("board_request", "board_retry", "goal_request"):
            self.assertIsNone(self.home.local[key])
        self.assertNotIn("shared", self.checkpoint)
        self.assertEqual(self.now - 1000, self.checkpoint["through"])

    def test_returning_to_the_same_account_uploads_only_new_reviews(self):
        old_review, new_review = self.now - 2000, self.now
        self.checkpoint["recent"] = [old_review]
        self.db.executemany(
            "insert into revlog values (?, 1, 3, 1, 5000, 1, 3)",
            [(old_review,), (new_review,)],
        )
        self.sign_out()
        self.addon.sync_settings = Mock()

        self.addon._finish_sign_in({"url": self.api.base, "user": self.api.name, "token": "new-token"})
        self.finish()

        uploaded = self.api.upload.call_args.args[0]
        self.assertEqual([new_review], [review["id"] for review in uploaded])

    def test_sign_out_invalidates_an_upload_that_has_not_started(self):
        self.db.execute("insert into revlog values (?, 1, 3, 1, 5000, 1, 3)", (self.now,))
        self.addon.refresh(False)
        self.assertEqual(1, len(self.tasks))

        self.sign_out()
        self.finish()

        self.api.upload.assert_not_called()


class PrivateCountdowns(_HeldTasks):
    """Countdowns belong to the account they were saved on, not to the computer."""

    EXAM = [{"name": "Spanish exam", "date": "2026-12-01", "deck": None}]

    def setUp(self):
        super().setUp()
        self.addon.refresh_shared_decks = Mock()
        self.addon.poll = Mock()
        self.home.sync_goal = Mock()
        self.addon.client = lambda: self.addon.Client(
            self.settings.get("url", ""), self.settings.get("user", ""), self.addon.config()["token"]
        )
        self.synced = []
        self.addon.sync_settings = lambda: self.synced.append(dict(self.settings))
        self.settings["countdowns"] = self.EXAM
        self.settings[self.addon.settings_sync.CHANGED_KEY] = {"countdowns": 7}

    def switch(self, user, token):
        self.addon._save_account_config({"url": "https://example.test" if user else "", "user": user, "token": token})

    def countdowns(self):
        return self.settings["countdowns"], self.settings[self.addon.settings_sync.CHANGED_KEY]["countdowns"]

    def test_another_account_starts_without_the_first_accounts_countdowns(self):
        self.switch("second", "second-token")

        # The sync for the new account sees no list, so it sends nothing of the first's.
        self.assertEqual(([], 0), self.countdowns())
        self.assertEqual([], self.synced[-1]["countdowns"])

    def test_returning_brings_each_accounts_countdowns_back(self):
        self.switch("second", "second-token")
        driving = [{"name": "Driving test", "date": "2027-01-10", "deck": None}]
        self.settings["countdowns"] = driving
        self.settings[self.addon.settings_sync.CHANGED_KEY]["countdowns"] = 9

        self.switch("hill", "secret")
        self.assertEqual((self.EXAM, 7), self.countdowns())
        self.switch("second", "second-token")
        self.assertEqual((driving, 9), self.countdowns())

    def test_signing_out_and_back_in_keeps_the_countdowns(self):
        self.switch("", "")
        self.assertEqual(([], 0), self.countdowns())

        self.switch("hill", "new-token")
        self.assertEqual((self.EXAM, 7), self.countdowns())

    def test_a_new_token_for_the_same_account_keeps_its_countdowns(self):
        self.switch("hill", "new-token")
        self.assertEqual((self.EXAM, 7), self.countdowns())

    def test_signed_out_countdowns_stay_on_this_device(self):
        # Made while signed out, they are not the new account's; signing out shows them again.
        self.switch("", "")
        driving = [{"name": "Driving test", "date": "2027-01-10", "deck": None}]
        self.settings["countdowns"] = driving
        self.settings[self.addon.settings_sync.CHANGED_KEY]["countdowns"] = 12

        self.switch("first-login", "new-token")
        self.assertEqual(([], 0), self.countdowns())
        self.switch("", "")
        self.assertEqual((driving, 12), self.countdowns())

    def test_signing_in_offers_them_once_settings_have_synced(self):
        self.switch("", "")
        self.assertIs(self.addon._CountdownOffer.NONE, self.addon.state["countdown_offer"])

        self.switch("first-login", "new-token")
        self.assertIs(self.addon._CountdownOffer.AFTER_SYNC, self.addon.state["countdown_offer"])


class PrivateOptimizeReminder(_HeldTasks):
    """The optimize reminder's snooze or dismissal and its change time belong to the account they
    were chosen on: the next account's sync sends neither."""

    NOW_MS = 1793183400000
    STATES = (
        {"kind": "dismissed", "optimized_ms": 1786334400000},
        {"kind": "snoozed", "until_ms": 1793788200000},
    )

    def setUp(self):
        super().setUp()
        self.addon.refresh_shared_decks = Mock()
        self.addon.poll = Mock()
        self.addon.redraw = Mock()
        self.home.sync_goal = Mock()
        self.stored = {}
        self.sent = {}
        self.addon.client = self.account
        self.first = self.settings["user"]
        self.settings_url = self.settings["url"]

    def account(self):
        """A real client for the signed-in user, talking to that user's settings on a fake server."""
        user = self.settings.get("user", "")
        api = self.addon.Client(self.settings.get("url", ""), user, self.addon.config()["token"])
        if not api.configured:
            return api
        stored = self.stored.setdefault(user, {})
        sent = self.sent.setdefault(user, [])

        def request(path, body=None, method=None):
            sent.append((path, body, method))
            for key, entry in (body or {}).get("settings", {}).items():
                old = stored.get(key)
                if old is None or entry["updated_at"] > old["updated_at"]:
                    stored[key] = entry
            return {"settings": dict(stored)}

        api.capabilities = lambda: {self.addon.settings_sync.FEATURE}
        api._request = request
        return api

    def settle(self):
        while self.tasks:
            self.finish()

    def switch(self, user):
        values = {"url": self.settings_url, "user": user, "token": user + "-token"} if user else {"url": "", "user": "", "token": ""}
        self.addon._save_account_config(values)
        self.settle()

    def choose(self, stored):
        with patch.object(self.addon.time, "time", return_value=self.NOW_MS / 1000):
            self.addon.save_config({self.addon.optimize_reminder_ui.rule.CONFIG_KEY: stored})
        self.settle()

    def reminder(self):
        sync = self.addon.settings_sync
        key = self.addon.optimize_reminder_ui.rule.CONFIG_KEY
        return self.settings.get(key), self.settings[sync.CHANGED_KEY].get(key, 0)

    def puts(self, user):
        return [body["settings"] for _, body, method in self.sent.get(user, []) if method == "PUT"]

    def test_the_next_account_sends_neither_the_state_nor_its_time(self):
        for stored in self.STATES:
            with self.subTest(kind=stored["kind"]):
                self.setUp()
                self.choose(stored)
                self.assertEqual([{"optimize_reminder": {"value": stored, "updated_at": self.NOW_MS}}], self.puts(self.first))

                self.switch("second")
                self.assertEqual([], [put for put in self.puts("second") if "optimize_reminder" in put])
                self.assertEqual((self.addon.optimize_reminder_ui.rule.DEFAULT, 0), self.reminder())

    def test_returning_brings_the_accounts_choice_back(self):
        for stored in self.STATES:
            with self.subTest(kind=stored["kind"]):
                self.setUp()
                self.choose(stored)
                self.switch("second")
                self.switch(self.first)
                self.assertEqual((stored, self.NOW_MS), self.reminder())

    def test_signing_out_does_not_keep_the_accounts_choice(self):
        self.choose(self.STATES[0])
        self.switch("")
        self.assertEqual((self.addon.optimize_reminder_ui.rule.DEFAULT, 0), self.reminder())
