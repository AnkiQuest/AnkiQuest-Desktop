"""Queued website sign-ins stay with the account and profile that opened them."""
from concurrent.futures import Future
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from addon_loader import load_in_package

web = load_in_package("web_lifecycle", "web")


class WebLifecycle(unittest.TestCase):
    def setUp(self):
        web.clear_account()
        self.addCleanup(web.clear_account)
        self.tasks = []
        self.mw = SimpleNamespace(
            pm=SimpleNamespace(profile={}),
            taskman=SimpleNamespace(run_in_background=lambda work, done: self.tasks.append((work, done))),
        )
        self.api = SimpleNamespace(base="https://quest.test", name="first", token="first-token")
        self.say = Mock()
        self.cookie = Mock(return_value="session")
        self.build = Mock(side_effect=lambda *_args: Mock())
        self.show = Mock()
        for name, stand_in in (("session_cookie", self.cookie), ("_build", self.build), ("_show", self.show)):
            replace = patch.object(web, name, stand_in)
            replace.start()
            self.addCleanup(replace.stop)

    def open(self, api=None, path="/today"):
        web.open_page(self.mw, api or self.api, path, Mock(), self.say)
        self.assertTrue(self.tasks, "expected a new sign-in task")
        return self.tasks.pop()

    def finish(self, task):
        work, done = task
        future = Future()
        future.set_result(work())
        done(future)

    def test_signing_out_before_the_worker_starts_skips_the_exchange(self):
        task = self.open()
        web.clear_account()
        self.finish(task)
        self.cookie.assert_not_called()
        self.build.assert_not_called()

    def test_late_sign_in_does_not_restore_the_previous_account(self):
        work, done = self.open()
        result = Future()
        result.set_result(work())
        web.clear_account()
        done(result)
        self.build.assert_not_called()
        self.show.assert_not_called()

    def test_late_sign_in_does_not_open_in_the_next_profile(self):
        work, done = self.open()
        result = Future()
        result.set_result(work())
        self.mw.pm.profile = {}
        done(result)
        self.build.assert_not_called()

    def test_an_older_completion_cannot_replace_the_newer_window(self):
        old_work, old_done = self.open()
        old_result = Future()
        old_result.set_result(old_work())
        other = SimpleNamespace(base="https://quest.test", name="second", token="second-token")
        self.finish(self.open(other, "/settings"))
        old_done(old_result)
        self.build.assert_called_once()
        self.assertEqual(self.build.call_args.args[2:4], ("second", "second-token"))
        self.assertEqual(self.show.call_args.args[-1], "/settings")

    def test_current_profile_can_reuse_its_window(self):
        self.finish(self.open())
        web.open_page(self.mw, self.api, "/friends", Mock(), self.say)
        self.assertEqual(self.tasks, [])
        self.build.assert_called_once()
        self.assertEqual(self.show.call_args.args[-1], "/friends")

    def test_cached_window_stays_with_its_profile(self):
        self.finish(self.open())
        self.mw.pm.profile = {}
        self.finish(self.open(path="/friends"))
        self.assertEqual(self.build.call_count, 2)
        self.assertEqual(self.show.call_args.args[-1], "/friends")


if __name__ == "__main__":
    unittest.main()
