"""Home background replies belong to their starting account and profile."""
from concurrent.futures import Future, ThreadPoolExecutor
from copy import copy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_addon_uploads import HeldTasks


class HomeRequests(HeldTasks):
    def setUp(self):
        super().setUp()
        self.home.clear_account()
        self.api.language = "en"
        self.addon.failed = Mock()

    def hold_result(self):
        work, done = self.tasks.pop(0)
        future = Future()
        future.set_result(work())
        return lambda: done(future)

    def test_network_jobs_use_their_captured_client(self):
        reached = SimpleNamespace(mode="backlog", goal_done=True, reached=False)
        there = SimpleNamespace(base="https://main.test", devices=Mock())
        with patch.object(self.home, "Client", return_value=there), patch.object(
            self.home.goal_ui, "goal_dialog", return_value=("cards", 50)
        ):
            self.home.load_capabilities(self.api)
            self.home.move_to_main_address(self.api, there.base)
            self.home.report_reached(self.api, reached, 20000)
            self.home.restart_plan(self.api, SimpleNamespace(value=7), 20000)
            self.home.open_goal_dialog()
            self.home.sync_goal()
        jobs = ("capabilities", "move", "report", "restart", "save", "sync")
        self.assertEqual(len(jobs), len(self.tasks))

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(self.home, "mw", object()), patch.object(
            self.addon, "client", side_effect=AssertionError("worker requested the current add-on configuration")
        ):
            for name, (work, _) in zip(jobs, self.tasks):
                with self.subTest(job=name):
                    pool.submit(work).result()
        self.api.server_info.assert_called_once_with()
        there.devices.assert_called_once_with()
        self.assertEqual(4, self.api._request.call_count)

    def test_a_delayed_capability_check_cannot_replace_the_new_accounts_request(self):
        new_api = copy(self.api)
        new_api.token = "new-token"
        self.addon.client = lambda: new_api
        self.home.load_capabilities(new_api)
        self.home.load_capabilities(self.api)
        self.assertEqual(1, len(self.tasks))
        self.finish()
        self.assertEqual((new_api.base, frozenset()), self.home.local["capabilities"])

    def test_queued_requests_skip_a_replaced_profile_before_sending(self):
        self.home.load_capabilities(self.api)
        self.home.sync_goal()
        self.mw.pm.profile = {}
        self.finish()
        self.finish()
        self.api.server_info.assert_not_called()
        self.api._request.assert_not_called()

    def test_goal_save_skips_a_changed_token_before_sending(self):
        with patch.object(self.home.goal_ui, "goal_dialog", return_value=("cards", 50)):
            self.home.open_goal_dialog()
        self.api.token = "replacement"
        self.finish()
        self.api._request.assert_not_called()

    def test_moving_server_retires_the_old_addresses_pending_goal(self):
        there = SimpleNamespace(base="https://main.test", devices=Mock())
        with patch.object(self.home, "Client", return_value=there):
            self.home.move_to_main_address(self.api, there.base)
        self.home.sync_goal()
        self.finish()
        self.assertEqual(there.base, self.settings["url"])
        self.finish()
        self.api._request.assert_not_called()

    def test_goal_migration_rechecks_ownership_after_the_read(self):
        self.settings["goal_cards"] = 80
        self.settings["goal_mode"] = "cards"

        def signed_out(_api):
            self.home.clear_account()
            return {"chosen": False}

        with patch.object(self.home.goals, "fetch", side_effect=signed_out), patch.object(self.home.goals, "put") as put:
            self.home.sync_goal()
            self.finish()
        put.assert_not_called()
        self.assertEqual(80, self.settings["goal_cards"])

    def test_capabilities_cannot_arrive_in_another_profile(self):
        self.home.load_capabilities(self.api)
        done = self.hold_result()
        self.mw.pm.profile = {}
        done()
        self.assertIsNone(self.home.local["capabilities"])

    def test_a_new_profile_can_load_while_the_old_one_waits(self):
        self.home.load_capabilities(self.api)
        self.mw.pm.profile = {}
        self.home.load_capabilities(self.api)
        self.assertEqual(2, len(self.tasks))
        self.finish()
        self.home.load_capabilities(self.api)
        self.assertEqual(1, len(self.tasks))

    def test_a_late_goal_report_never_marks_another_profile(self):
        status = SimpleNamespace(mode="backlog", goal_done=True, reached=False)
        self.home.report_reached(self.api, status, 20000)
        done = self.hold_result()
        self.mw.pm.profile = {}
        done()
        self.assertNotIn(self.home.REACHED_KEY, self.mw.pm.profile)

    def test_a_late_address_check_cannot_change_another_profile(self):
        there = SimpleNamespace(base="https://main.test", devices=Mock())
        with patch.object(self.home, "Client", return_value=there):
            self.home.move_to_main_address(self.api, there.base)
        done = self.hold_result()
        self.mw.pm.profile = {}
        before = dict(self.settings)
        done()
        self.assertEqual(before, self.settings)

    def test_a_late_address_check_cannot_move_another_account(self):
        there = SimpleNamespace(base="https://main.test", devices=Mock())
        with patch.object(self.home, "Client", return_value=there):
            self.home.move_to_main_address(self.api, there.base)
        done = self.hold_result()
        self.addon.client = lambda: SimpleNamespace(base=self.api.base, user="bo", token="other")
        before = (dict(self.settings), repr(self.mw.pm.profile))
        done()
        self.assertEqual(before, (dict(self.settings), repr(self.mw.pm.profile)))

    def test_a_late_restart_never_updates_another_profiles_goal(self):
        with patch.object(self.home.goals, "put", return_value={}), patch.object(self.home, "remember_plan") as remember:
            self.home.restart_plan(self.api, SimpleNamespace(value=7), 20000)
            done = self.hold_result()
            self.mw.pm.profile = {}
            done()
        remember.assert_not_called()

    def test_goal_dialog_cannot_save_after_its_profile_changes(self):
        def answer(*_args):
            self.mw.pm.profile = {}
            return "cards", 50

        with patch.object(self.home.goal_ui, "goal_dialog", side_effect=answer):
            self.home.open_goal_dialog()
        self.assertEqual([], self.tasks)

    def test_an_old_goal_save_failure_stays_quiet(self):
        with patch.object(self.home.goal_ui, "goal_dialog", return_value=("cards", 50)):
            self.home.open_goal_dialog()
        self.home.clear_account()
        self.finish(fail=True)
        self.addon.failed.assert_not_called()


class MainAddress(HeldTasks):
    """Add-on 14 and 15 left this profile at an older address of its server. It moves to the
    server's `public_url` once its token works there, with the records kept per address."""

    MAIN = "https://anki.example.test"

    def setUp(self):
        super().setUp()
        self.home.clear_account()
        self.api.language = "en"
        self.addon._upload_prefs(self.api)["through"] = 1234
        self.addon.delivery._record(self.mw.pm.profile, self.api)["cursor"] = 56
        self.answers = [OSError("offline"), (frozenset({"wins"}), self.MAIN)]
        self.api.server_info = Mock(side_effect=lambda: self.next_answer())
        self.there = SimpleNamespace(base=self.MAIN, devices=Mock(return_value={"devices": []}))
        client = patch.object(self.home, "Client", return_value=self.there, create=True)
        client.start()
        self.addCleanup(client.stop)

    def next_answer(self):
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def open_profile(self):
        """Opens the profile and runs what it starts, as Anki would. The board and the goal have
        tests of their own."""
        with patch("builtins.print"), patch.object(self.home, "refresh_board"), patch.object(self.home, "sync_goal"):
            self.home.on_profile_open()
            while self.tasks:
                self.finish()

    def uploads(self):
        return self.mw.pm.profile[self.addon.UPLOADS_KEY]

    def inboxes(self):
        """Each account's inbox cursor."""
        return [(record["account"], record["cursor"]) for record in self.mw.pm.profile[self.addon.delivery._KEY]]

    def test_an_offline_open_keeps_the_address_and_the_next_open_moves_with_the_cursor(self):
        self.open_profile()
        self.assertEqual(self.api.base, self.settings["url"])
        self.assertEqual(1234, self.uploads()[self.api.base]["hill"]["through"])
        self.there.devices.assert_not_called()

        self.open_profile()
        self.there.devices.assert_called_once_with()
        self.assertEqual(self.MAIN, self.settings["url"])
        self.assertEqual(1234, self.uploads()[self.MAIN]["hill"]["through"])
        self.assertNotIn(self.api.base, self.uploads())
        self.assertEqual([([self.MAIN, "hill"], 56)], self.inboxes())

    def test_an_unsent_private_profile_answer_moves_with_the_account(self):
        choice, api = self.addon.profile_choice, SimpleNamespace(base=self.api.base, name="hill", user="hill", configured=True)
        self.settings[choice.KEY] = [choice.record(api, choice.Profile.PRIVATE)]
        self.settings[self.addon.settings_sync.ACCOUNTS_KEY] = {self.api.base: {"bo": {}}}
        self.answers = [(frozenset({"wins"}), self.MAIN)]
        self.open_profile()
        api.base = self.MAIN
        self.assertIs(choice.Profile.PRIVATE, choice.pending(self.settings[choice.KEY], api))
        self.assertEqual({self.MAIN: {"bo": {}}}, self.settings[self.addon.settings_sync.ACCOUNTS_KEY])

    def test_a_token_refused_at_the_main_address_keeps_everything(self):
        self.answers = [(frozenset({"wins"}), self.MAIN)]
        self.there.devices.side_effect = self.addon.ServerError(401, "Sign in again.")
        self.open_profile()
        self.there.devices.assert_called_once_with()
        self.assertEqual(self.api.base, self.settings["url"])
        self.assertEqual({"hill"}, set(self.uploads()[self.api.base]))
        self.assertEqual(1234, self.uploads()[self.api.base]["hill"]["through"])
        self.assertNotIn(self.MAIN, self.uploads())
        self.assertEqual([([self.api.base, "hill"], 56)], self.inboxes())
