"""A new account's "Public profile" answer, sent after sign-up and kept until the server has it."""

import threading
from unittest.mock import Mock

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
        self.addon.client = lambda: self.addon.Client(self.settings.get("url", ""), self.settings.get("user", ""), self.settings.get("token", ""))
        self.addon.refresh_shared_decks = Mock()
        self.addon.refresh = Mock()
        self.addon.poll = Mock()
        self.addon.sync_settings = Mock()
        self.home.sync_goal = Mock()
        self.addon.ui.ask_profile_retry = Mock(return_value=False)
        self.private = self.addon.profile_choice.Profile.PRIVATE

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
        self.assertEqual("first-token", self.settings["token"])
        self.finish()

        self.assertEqual(1, [path for path, _ in Server.received].count("/api/accounts"))
        self.assertEqual([{"action": "visibility", "public": False}] * 2, self.visibility())
        self.assertEqual("Bearer first-token", Server.headers[-1]["Authorization"])
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

    def test_a_declined_retry_keeps_the_choice_until_a_later_poll_sends_it(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        self.assertEqual(
            {"url": self.base, "user": "ana", "profile": "private"},
            self.settings[self.addon.profile_choice.KEY],
        )

        # Still failing: kept, and nobody is asked again from the background.
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.finish()
        self.assertEqual("private", self.settings[self.addon.profile_choice.KEY]["profile"])
        self.addon.ui.ask_profile_retry.assert_called_once()

        Server.social = Server.Social.ANSWER
        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.finish()
        self.assertEqual({"action": "visibility", "public": False}, self.visibility()[-1])
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

    def test_signing_in_to_another_account_drops_a_kept_choice(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        self.addon._finish_sign_in({"url": self.base, "user": "bo", "token": "other-token"})
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

        self.addon._send_profile_choice(self.addon._Retry.QUIET)
        self.assertEqual([], self.tasks, "nothing is sent for bo")

    def test_choosing_again_under_friends_drops_a_kept_choice(self):
        Server.social = Server.Social.DROP
        self.addon._finish_sign_in(self.create(self.private))
        self.addon.drop_profile_choice()
        self.assertIsNone(self.settings.get(self.addon.profile_choice.KEY))

    def test_a_ticked_box_answers_public(self):
        self.create(self.addon.profile_choice.Profile.PUBLIC)
        self.assertEqual([{"action": "visibility", "public": True}], self.visibility())

    def test_signing_in_sends_no_answer(self):
        finished = []
        values = {"url": self.base, "user": "ana", "password": "right password", "display": "", "new": False, "code": ""}
        self.addon.submit_account(values, lambda account, error, ask=None: finished.append(account))
        self.finish()
        self.assertEqual("device-token", finished[0]["token"])
        self.assertEqual([], self.visibility())
