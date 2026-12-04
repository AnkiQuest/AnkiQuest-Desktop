"""Home background replies belong to their starting account and profile."""
from concurrent.futures import Future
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

    def test_a_new_profile_can_report_while_the_old_one_waits(self):
        status = SimpleNamespace(mode="backlog", goal_done=True, reached=False)
        self.home.report_reached(self.api, status, 20000)
        self.mw.pm.profile = {}
        self.home.report_reached(self.api, status, 20000)
        self.assertEqual(2, len(self.tasks))
        self.home.report_reached(self.api, status, 20000)
        self.assertEqual(2, len(self.tasks), "a pending report is not started twice")

    def test_a_late_goal_report_never_marks_another_profile(self):
        status = SimpleNamespace(mode="backlog", goal_done=True, reached=False)
        self.home.report_reached(self.api, status, 20000)
        done = self.hold_result()
        self.mw.pm.profile = {}
        done()
        self.assertNotIn(self.home.REACHED_KEY, self.mw.pm.profile)

    def test_capabilities_cannot_arrive_in_another_profile(self):
        self.api.server_info = Mock(return_value=(frozenset({"wins"}), None))
        self.home.load_capabilities(self.api)
        done = self.hold_result()
        self.mw.pm.profile = {}
        done()
        self.assertIsNone(self.home.local["capabilities"])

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


class MainAddress(HomeRequests):
    """Add-on 14 and 15 left this profile at an older address of its server. It moves to the
    server's `public_url` once its token works there, with the records kept per address."""

    MAIN = "https://anki.example.test"

    def setUp(self):
        super().setUp()
        self.addon._upload_prefs(self.api)["through"] = 1234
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

    def test_a_token_refused_at_the_main_address_keeps_everything(self):
        self.answers = [(frozenset({"wins"}), self.MAIN)]
        self.there.devices.side_effect = self.addon.ServerError(401, "Sign in again.")
        self.open_profile()
        self.there.devices.assert_called_once_with()
        self.assertEqual(self.api.base, self.settings["url"])
        self.assertEqual({"hill"}, set(self.uploads()[self.api.base]))
        self.assertEqual(1234, self.uploads()[self.api.base]["hill"]["through"])
        self.assertNotIn(self.MAIN, self.uploads())
