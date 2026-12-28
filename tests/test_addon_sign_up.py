"""A new account's "Public profile" answer, sent after sign-up and kept until the server has it."""

import threading
from unittest.mock import Mock

import test_desktop_today as today
from test_addon_accounts import Server
from test_addon_uploads import HeldTasks as _HeldTasks
from http.server import HTTPServer


class SignUp(_HeldTasks):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Server)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        super().setUp()
        Server.received.clear()
        Server.headers.clear()
        self.addCleanup(setattr, Server, "social", Server.Social.ANSWER)
        self.settings = {"url": "", "user": "", "token": ""}
        self.addon.client = lambda: self.addon.Client(self.settings.get("url", ""), self.settings.get("user", ""), self.addon.config()["token"])
        self.addon.refresh_shared_decks = Mock()
        self.addon.refresh = Mock()
        self.addon.poll = Mock()
        self.addon.sync_settings = Mock()
        self.home.sync_goal = Mock()
        self.addon.ui.ask_profile_retry = Mock(return_value=False)
        self.private = self.addon.profile_choice.Profile.PRIVATE
        self.public = self.addon.profile_choice.Profile.PUBLIC

    def create(self, profile):
        """Submits the account dialog in create mode and returns what it hands back."""
        finished = []
        values = {
            "url": self.base, "user": "ana", "password": "long enough pw", "display": "",
            "new": True, "code": "", "profile": profile,
        }
        self.addon.submit_account(values, lambda account, error, ask=None: finished.append((account, error)))
        self.finish()
        account, error = finished[0]
        self.assertIsNone(error)
        return account

    def visibility(self):
        return [body for path, body in Server.received if path == "/api/social/ana"]

    def kept(self, user):
        """The answer kept for `user` on the test server, or None."""
        api = self.addon.Client(self.base, user, "any-token")
        return self.addon.profile_choice.pending(self.settings.get(self.addon.profile_choice.KEY), api)

    def keep_public(self):
        """Ana signs up with a public profile whose answer the server did not take."""
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.public))
        Server.social = Server.Social.ANSWER
        self.assertIs(self.public, self.kept("ana"))

    def choose(self, profile):
        """Ticks or clears "Public profile" under Friends for the signed-in account."""
        api = self.addon.client()
        self.addon.change_visibility(api, lambda: self.addon.profile_choice.send(api, profile), Mock())

    def start(self):
        """Runs the oldest task's request now; the returned call hands its answer back later."""
        work, done = self.tasks.pop(0)
        future = today.Future()
        try:
            future.set_result(work())
        except Exception as error:
            future.set_exception(error)
        return lambda: done(future)

    def test_the_private_answer_follows_the_sign_up_with_the_new_token(self):
        account = self.create(self.private)
        self.addon._finish_sign_in(account)

        self.assertEqual("/api/accounts", Server.received[0][0])
        self.assertNotIn("public", Server.received[0][1], "older servers refuse unknown sign-up fields")
        self.assertEqual([{"action": "visibility", "public": False}], self.visibility())
        self.assertEqual("Bearer first-token", Server.headers[1]["Authorization"])
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))
        self.addon.ui.ask_profile_retry.assert_not_called()

    def test_an_interrupted_answer_keeps_the_token_and_the_choice_and_asks_to_retry(self):
        Server.social = Server.Social.DROP
        account = self.create(self.private)
        self.assertEqual("first-token", account["token"], "the account exists; it stays signed in")

        # The player is told and retries; the answer goes again with the same token, no new account.
        Server.social = Server.Social.ANSWER
        self.addon.ui.ask_profile_retry.return_value = True
        self.addon._finish_sign_in(account)
        self.addon.ui.ask_profile_retry.assert_called_once()
        self.assertEqual("first-token", self.addon.config()["token"])
        self.finish()

        self.assertEqual(1, [path for path, _ in Server.received].count("/api/accounts"))
        self.assertEqual([{"action": "visibility", "public": False}] * 2, self.visibility())
        self.assertEqual("Bearer first-token", Server.headers[-1]["Authorization"])
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

    def test_a_declined_retry_keeps_the_choice_until_a_later_poll_sends_it(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        self.assertEqual(
            [{"url": self.base, "user": "ana", "profile": "private"}],
            self.settings[self.addon.profile_choice.KEY],
        )

        # Still failing: kept, and nobody is asked again from the background.
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.finish()
        self.assertIs(self.private, self.kept("ana"))
        self.addon.ui.ask_profile_retry.assert_called_once()

        Server.social = Server.Social.ANSWER
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.finish()
        self.assertEqual({"action": "visibility", "public": False}, self.visibility()[-1])
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

    def test_a_poll_cannot_reopen_a_profile_made_private_on_another_device(self):
        self.keep_public()
        sent = len(self.visibility())
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.assertEqual([], self.tasks)
        self.assertIs(self.public, self.kept("ana"))
        self.assertEqual(sent, len(self.visibility()))

        self.addon._send_profile_choice(self.addon._Retry.ASK)
        self.finish()
        self.assertEqual([{"action": "visibility", "public": True}], self.visibility()[sent:])
        self.assertIsNone(self.kept("ana"))

    def test_an_open_prompt_cannot_publish_another_accounts_profile(self):
        self.keep_public()

        def switch_account(parent, profile):
            self.assertIs(self.public, profile)
            self.settings.update(user="bo", token="other-token")
            return True

        self.addon.ui.ask_profile_retry.side_effect = switch_account
        self.addon._ask_profile_retry(self.addon.client())
        self.assertEqual([], self.tasks)
        self.assertIs(self.public, self.kept("ana"))

    def test_a_kept_choice_waits_for_its_account_while_another_is_signed_in(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        Server.social = Server.Social.ANSWER

        # Bo signs in on the same server: nothing is sent for bo, not even by a poll.
        self.addon._finish_sign_in({"url": self.base, "user": "bo", "token": "other-token"})
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.assertEqual([], self.tasks, "nothing is sent for bo")
        self.assertEqual([], [path for path, _ in Server.received if path == "/api/social/bo"])
        self.assertIs(self.private, self.kept("ana"))

        # Back on ana: the kept answer is offered again and sent with ana's token.
        self.addon.ui.ask_profile_retry.return_value = True
        self.addon._finish_sign_in({"url": self.base, "user": "ana", "token": "first-token"})
        self.assertEqual(2, self.addon.ui.ask_profile_retry.call_count)
        self.finish()
        self.assertEqual({"action": "visibility", "public": False}, self.visibility()[-1])
        self.assertEqual("Bearer first-token", Server.headers[-1]["Authorization"])
        self.assertIsNone(self.kept("ana"))

    def test_choosing_again_under_friends_drops_a_kept_choice(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        Server.social = Server.Social.ANSWER
        self.choose(self.public)
        self.assertIsNone(self.kept("ana"))
        self.finish()
        self.assertEqual({"action": "visibility", "public": True}, self.visibility()[-1])

    def test_a_retry_not_yet_sent_gives_way_to_a_choice_under_friends(self):
        self.keep_public()
        self.addon._send_profile_choice(self.addon._Retry.ASK)

        # The player chooses private before the retry's request goes out: only private is sent.
        self.choose(self.private)
        sent = len(self.visibility())
        self.finish()
        self.assertEqual(sent, len(self.visibility()), "the replaced retry sends nothing")
        self.finish()
        self.assertEqual([{"action": "visibility", "public": False}], self.visibility()[sent:])
        self.assertIsNone(self.kept("ana"))
        self.addon.ui.ask_profile_retry.assert_called_once()

    def test_a_retry_already_sent_is_followed_by_the_choice_under_friends(self):
        self.keep_public()
        self.addon._send_profile_choice(self.addon._Retry.ASK)
        sent = len(self.visibility())
        retry = self.start()

        # The player chooses private while the retry's request is on its way: private goes after it.
        self.choose(self.private)
        self.assertEqual([], self.tasks, "the choice waits for the retry")
        retry()
        self.finish()
        self.assertEqual([True, False], [body["public"] for body in self.visibility()[sent:]])
        self.assertIsNone(self.kept("ana"))

    def test_another_accounts_choice_neither_waits_for_nor_drops_a_retry(self):
        self.keep_public()
        self.addon._send_profile_choice(self.addon._Retry.ASK)

        # Bo signs in and chooses under Friends while ana's retry is in flight.
        self.addon._finish_sign_in({"url": self.base, "user": "bo", "token": "other-token"})
        self.choose(self.private)
        self.assertEqual(2, len(self.tasks), "bo's choice does not wait for ana's retry")
        self.assertIs(self.public, self.kept("ana"))

        self.finish()
        self.finish()
        self.assertEqual({"action": "visibility", "public": True}, self.visibility()[-1])
        self.assertIsNone(self.kept("ana"))
        self.assertEqual([{"action": "visibility", "public": False}],
                         [body for path, body in Server.received if path == "/api/social/bo"])

    def test_a_failed_retry_only_asks_the_account_that_started_it(self):
        self.keep_public()
        Server.social = Server.Social.DROP
        self.addon._send_profile_choice(self.addon._Retry.ASK)
        complete = self.start()

        self.addon._finish_sign_in({"url": self.base, "user": "bo", "token": "other-token"})
        self.addon.ui.ask_profile_retry.reset_mock()
        self.addon.ui.ask_profile_retry.return_value = True
        complete()

        self.addon.ui.ask_profile_retry.assert_not_called()
        self.assertEqual([], self.tasks)
        self.assertIs(self.public, self.kept("ana"))
        self.assertIsNone(self.kept("bo"))

    def test_a_saved_choice_finishes_without_notifying_a_different_anki_profile(self):
        self.keep_public()
        self.addon._send_profile_choice(self.addon._Retry.ASK)
        complete = self.start()

        self.mw.pm.profile = {}
        self.addon.tooltip.reset_mock()
        complete()

        self.assertIsNone(self.kept("ana"))
        self.addon.tooltip.assert_not_called()

    def test_a_ticked_box_answers_public(self):
        self.create(self.addon.profile_choice.Profile.PUBLIC)
        self.assertEqual([{"action": "visibility", "public": True}], self.visibility())

    def test_signing_in_sends_no_answer(self):
        finished = []
        values = {"url": self.base, "user": "ana", "password": "right password", "display": "", "new": False, "code": ""}
        self.addon.submit_account(values, lambda account, error, ask=None: finished.append(account))
        self.finish()
        self.assertEqual("device-token", finished[0]["token"])
        self.assertNotIn(self.addon.profile_choice.KEY, finished[0], "a kept answer for this account stays")
        self.assertEqual([], self.visibility())
