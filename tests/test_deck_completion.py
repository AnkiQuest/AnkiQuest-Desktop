"""Desktop deck progress checks; run with python -m unittest discover -s tests."""

import sqlite3
import time
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

from addon_loader import fake_anki, load_in_package, load_module

progress = load_module("ankiquest_progress", "deck_completion.py")
client = load_module("ankiquest_client", "client.py")
completions = load_in_package("deck_moment_test", "deck_moments")


def node(deck_id, new=0, review=0, learn=0, intraday=0, children=()):
    return SimpleNamespace(
        deck_id=deck_id, new_count=new, review_count=review, learn_count=learn,
        intraday_learning=intraday, children=children,
    )


class DeckSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(
            "create table cards (id integer, did integer, odid integer, queue integer, due integer);"
            "create table revlog (id integer, cid integer, ease integer, type integer);"
        )
        self.day = 20_000
        self.start = self.day * progress.DAY_MS + 2 * 3_600_000
        self.end = self.start + progress.DAY_MS
        self.now = self.start + 3_600_000
        self.decks = Mock()
        self.decks.all_names_and_ids.return_value = [
            SimpleNamespace(id=1, name="Spanish"),
            SimpleNamespace(id=2, name="Spanish::Verbs"),
            SimpleNamespace(id=3, name="Geography"),
        ]
        self.scheduler = SimpleNamespace(
            deck_due_tree=Mock(return_value=node(0, children=[
                node(1, children=[node(2)]), node(3), node(9),
            ])),
            today=100,
            day_cutoff=self.end // 1000,
        )
        self.col = SimpleNamespace(
            decks=self.decks, sched=self.scheduler,
            db=SimpleNamespace(all=lambda sql, *args: self.db.execute(sql, args).fetchall()),
        )

    def card(self, cid, did, queue=2, due=101, odid=0):
        self.db.execute("insert into cards values (?, ?, ?, ?, ?)", (cid, did, odid, queue, due))

    def review(self, cid, timestamp=None, ease=3, kind=1):
        self.db.execute("insert into revlog values (?, ?, ?, ?)", (
            self.now if timestamp is None else timestamp, cid, ease, kind,
        ))

    def snapshots(self):
        return {d["id"]: d for d in progress.deck_snapshots(self.col, self.now, -120, 4)}

    def test_manual_completion_requires_today_and_all_learning(self):
        self.col.get_config = lambda *_args: 4
        record = {"id": "1", "path": "Spanish"}
        self.card(10, 1)
        with patch.object(completions.time, "time", return_value=self.now / 1000):
            self.assertIsNone(completions._finished(self.col, record, self.now))
            self.review(10)
            self.assertEqual(record, completions._finished(self.col, record, self.now))
            self.assertIsNone(completions._finished(self.col, record, self.start - 1))
            self.card(11, 1, queue=1, due=self.now // 1000 + 3600)
            self.assertIsNone(completions._finished(self.col, record, self.now))

    def test_manual_completion_keeps_selected_deck_and_skips_filtered(self):
        self.decks.current.return_value = {"id": 1, "name": "Spanish", "dyn": 0}
        kept = completions._capture(self.col)
        self.decks.current.return_value = {"id": 3, "name": "Geography", "dyn": 0}
        self.assertEqual({"id": "1", "path": "Spanish"}, kept)
        self.decks.current.return_value = {"id": 9, "name": "Cram", "dyn": 1}
        self.assertIsNone(completions._capture(self.col))

    def test_only_limits_reported_decks_but_keeps_subdeck_totals(self):
        decks = progress.deck_snapshots(self.col, self.now, -120, 4, only={"1"})
        self.assertEqual([d["id"] for d in decks], ["1"])

    def test_complete_decks_are_independent_and_parents_include_descendants(self):
        self.card(10, 2)
        self.review(10)
        self.scheduler.deck_due_tree.return_value.children[1] = node(3, review=4)
        snapshots = self.snapshots()
        self.assertEqual(snapshots["1"]["reviewed_today"], 1)
        self.assertEqual(snapshots["2"]["reviewed_today"], 1)
        self.assertEqual(snapshots["1"]["remaining"], 0)
        self.assertEqual(snapshots["3"]["remaining"], 4)
        self.assertEqual(snapshots["3"]["reviewed_today"], 0)
        self.assertEqual(snapshots["2"]["name"], "Spanish::Verbs")
        self.assertEqual(snapshots["1"]["day"], self.day)
        self.decks.all_names_and_ids.assert_called_once_with(include_filtered=False)
        self.assertNotIn("9", snapshots)

    def test_daily_limit_counts_are_not_replaced_with_raw_due_card_counts(self):
        self.card(10, 1, due=99)
        self.card(11, 1, queue=0, due=0)
        self.review(10)
        self.assertEqual(self.snapshots()["1"]["remaining"], 0)

    def test_learning_due_later_today_prevents_premature_completion(self):
        self.card(10, 2, queue=1, due=self.now // 1000 + 3600)
        self.review(10)
        snapshots = self.snapshots()
        self.assertEqual(snapshots["1"]["remaining"], 1)
        self.assertEqual(snapshots["2"]["remaining"], 1)

    def test_learning_steps_already_in_tree_are_not_counted_twice(self):
        self.card(10, 2, queue=1, due=self.now // 1000)
        self.card(11, 2, queue=1, due=self.now // 1000 + 3600)
        self.scheduler.deck_due_tree.return_value.children[0] = node(
            1, learn=2, children=[node(2, learn=2, intraday=1)]
        )
        snapshots = self.snapshots()
        # One intraday card already counted, one later today, one interday.
        self.assertEqual(snapshots["1"]["remaining"], 3)
        self.assertEqual(snapshots["2"]["remaining"], 3)

    def test_future_days_and_suspended_learning_do_not_block_completion(self):
        self.card(10, 1, queue=1, due=self.end // 1000)
        self.card(11, 1, queue=-1, due=self.now // 1000)
        self.card(12, 1, queue=-2, due=self.now // 1000)
        self.assertEqual(self.snapshots()["1"]["remaining"], 0)

    def test_learning_lookahead_past_rollover_does_not_block_today(self):
        self.card(10, 1, queue=1, due=self.end // 1000)
        self.scheduler.deck_due_tree.return_value.children[0] = node(1, learn=1, intraday=1)
        self.assertEqual(self.snapshots()["1"]["remaining"], 0)

    def test_filtered_reviews_and_outstanding_cards_use_original_deck(self):
        self.card(10, 9, odid=2, due=99)
        self.card(11, 9, odid=2, queue=1, due=self.now // 1000 + 3600)
        self.card(12, 9, odid=3, due=101)
        self.review(10, kind=3)
        snapshots = self.snapshots()
        self.assertEqual(snapshots["1"]["reviewed_today"], 1)
        self.assertEqual(snapshots["2"]["reviewed_today"], 1)
        self.assertEqual(snapshots["1"]["remaining"], 2)
        self.assertEqual(snapshots["2"]["remaining"], 2)
        self.assertEqual(snapshots["3"]["remaining"], 0)

    def test_only_real_reviews_in_current_study_day_are_counted(self):
        self.card(10, 1)
        for timestamp in (self.start - 1, self.start, self.end - 1, self.end):
            self.review(10, timestamp)
        self.review(10, ease=0)
        self.review(10, kind=4)
        self.review(99)  # deleted card
        self.assertEqual(self.snapshots()["1"]["reviewed_today"], 2)

    def test_the_study_day_window_is_ankis_own(self):
        cutoff = self.end - 3_600_000
        self.scheduler.day_cutoff = cutoff // 1000
        self.card(10, 1)
        self.card(11, 1, queue=1, due=cutoff // 1000 + 60)
        self.review(10, cutoff + 60_000)
        snapshot = self.snapshots()["1"]
        self.assertEqual(snapshot["reviewed_today"], 0)
        self.assertEqual(snapshot["remaining"], 0)
        self.assertEqual(snapshot["day"], self.day)

    def test_missing_counts_never_imply_completion(self):
        self.scheduler.deck_due_tree.return_value.children = []
        self.card(10, 1)
        self.review(10)
        self.assertGreater(self.snapshots()["1"]["remaining"], 0)
        self.scheduler.deck_due_tree.return_value = None
        with self.assertRaises(ValueError):
            self.snapshots()

    def test_study_day_changes_at_local_rollover(self):
        self.assertEqual(progress.study_day(self.start - 1, -120, 4), self.day - 1)
        self.assertEqual(progress.study_day(self.start, -120, 4), self.day)
        self.assertEqual(progress.study_day(self.end, -120, 4), self.day + 1)


class UploadTests(unittest.TestCase):
    def test_celebrations_are_saved_only_when_chosen(self):
        api = client.Client("https://example.test", "cerro", "token")
        api._request = Mock()
        api.save_deck_settings([], [], [], True)
        self.assertNotIn("celebrations", api._request.call_args.args[1])
        api.save_deck_settings([], [], [], True, False)
        self.assertIs(api._request.call_args.args[1]["celebrations"], False)

    def test_optional_decks_keep_existing_upload_shape(self):
        api = client.Client("https://example.test", "cerro", "token")
        api._request = Mock()
        api.upload([], 4, False)
        self.assertNotIn("decks", api._request.call_args.args[1])
        decks = [{"id": "1", "name": "Spanish", "remaining": 0, "reviewed_today": 4, "day": 20000}]
        api.upload([], 4, False, decks=decks, clock_offset=-120)
        body = api._request.call_args.args[1]
        self.assertEqual(body["decks"], decks)
        self.assertEqual(body["clock"], {"offset_west_min": -120, "rollover_hour": 4})


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(
            configured=True, base="https://example.test", user="cerro", token="secret", upload=Mock(return_value={})
        )
        self.pending = [[(101, 1, 1, 3, 1000, 1, 3)]]
        self.settings = {"url": "https://example.test", "user": "cerro", "token": "secret"}
        self.mw = SimpleNamespace(
            col=SimpleNamespace(get_config=lambda *args: 4, db=SimpleNamespace(all=self.read_rows)),
            pm=SimpleNamespace(profile={"ankiquestUploadedThrough": 100}),
            taskman=SimpleNamespace(run_in_background=self.run_task),
            form=SimpleNamespace(menuTools=SimpleNamespace(addAction=Mock())),
            addonManager=SimpleNamespace(
                getConfig=lambda _: dict(self.settings), writeConfig=self.write_config,
                setWebExports=Mock(), addonFromModule=Mock(return_value="ankiquest"),
            ),
            progress=SimpleNamespace(timer=Mock()),
            deckBrowser=SimpleNamespace(refresh=Mock()),
            state="deckBrowser",
        )
        fake_anki(self, self.mw)
        self.addon = load_module("ankiquest_test_addon", "__init__.py", package=True)
        self.addon.ui = SimpleNamespace(settings_dialog=Mock(return_value=None), deck_dialog=Mock())
        self.addon.web = SimpleNamespace(open_page=Mock())
        self.addon.client = lambda: self.api
        self.mw.pm.profile[self.addon.UPLOADS_KEY] = {self.api.base: {self.api.user: {"shared": ["1"]}}}
        self.addon.offset_west_min = lambda: -120
        self.decks = [{"id": "1", "name": "Spanish", "remaining": 0, "reviewed_today": 1, "day": 20000}]
        self.addon.deck_snapshots = Mock(return_value=self.decks)

    def read_rows(self, sql, since):
        # First read reconciles the recent undo window; others paginate uploads.
        if since > 1000:
            return []
        return self.pending.pop(0) if self.pending else []

    def write_config(self, _, values):
        self.settings = values

    def with_board(self):
        self.standings = [
            {"user": "cerro", "display": "Cerro", "level": 3, "streak": 2, "periods": {"week": 90}},
        ]
        self.inbox = [
            {"id": 4, "title": "Deck complete", "body": "hill finished Spanish.",
             "created_at": int(time.time()), "sender": "hill", "replied": False},
        ]
        self.api.name = "cerro"
        self.api.rank = Mock(return_value={"order": [row["user"] for row in self.standings], "change": None})
        self.api.profile = Mock(return_value={"level": 3, "xp_into_level": 1, "xp_for_next": 2})
        self.api.notifications = Mock(return_value=self.inbox)
        self.api._request = Mock(side_effect=lambda path, *_args: {
            "items": self.inbox, "unread_count": sum(not row.get("read_at") for row in self.inbox),
            "action_count": sum(bool(row.get("action_required")) for row in self.inbox),
        })

    def run_task(self, work, done, uses_collection=False):
        future = Future()
        try:
            future.set_result(work())
        except Exception as error:
            future.set_exception(error)
        done(future)

    def test_no_shared_decks_skips_deck_progress(self):
        self.addon._upload_prefs(self.api)["shared"] = []
        self.addon.refresh(False)
        self.addon.deck_snapshots.assert_not_called()
        self.assertIsNone(self.api.upload.call_args.kwargs["decks"])

    def test_only_shared_decks_are_reported(self):
        self.addon.refresh(False)
        self.assertEqual(self.addon.deck_snapshots.call_args.kwargs, {"only": {"1"}})

    def test_every_new_conquest_joins_the_queue_without_replaying_old_ones(self):
        self.pending = [[(101, 1, 1, 21, 1000, 1, 3), (102, 2, 1, 21, 1000, 1, 3)]]
        self.api.upload.return_value = {
            "conquests": [{"at": 90}, {"at": 101}, {"at": 102}],
            "feedback": {"headlines": ["🏆 Card conquered after 4 lapses"]},
        }
        self.api.deck_settings = Mock(return_value={"celebrations": True})
        self.mw.state = "review"
        self.addon.refresh(False)
        items = self.addon.moments._pending(self.mw.pm.profile, (self.api.base, self.api.user))
        self.assertEqual(["conquered:102", "conquered:101"], [item["key"] for item in items])
        self.addon.tooltip.assert_not_called()
        self.addon.web.open_page.assert_not_called()
        self.addon.refresh(False)
        self.assertEqual(2, self.addon._moments._count())

    def test_deck_notifications_menu_sends_full_catalog_and_saves_the_choice(self):
        self.api.shared_decks = Mock(return_value=["1", "3"])
        self.api.deck_settings = Mock(return_value={"decks": [], "recipients": []})
        self.api.save_deck_settings = Mock()
        self.addon.ui.deck_dialog.return_value = (["1", "3"], ["2"], ["hill"], True, False)
        self.addon.open_deck_notifications()
        self.assertEqual(self.addon.deck_snapshots.call_args.kwargs, {})
        self.assertTrue(self.api.upload.call_args.kwargs["catalog"])
        self.assertTrue(self.api.upload.call_args.args[2], "a catalog upload never announces")
        self.api.save_deck_settings.assert_called_once_with(["1", "3"], ["2"], ["hill"], True, False)
        self.assertEqual(self.addon._upload_prefs(self.api)["shared"], ["1", "3"])

    def test_sharing_without_anyone_to_tell_is_refused(self):
        self.api.deck_settings = Mock(return_value={"decks": [], "recipients": []})
        self.api.save_deck_settings = Mock()
        self.addon.ui.deck_dialog.return_value = (["1"], [], [], False, True)
        self.addon.open_deck_notifications()
        self.api.save_deck_settings.assert_not_called()

    def test_what_the_server_says_about_an_upload_is_shown(self):
        told = {"headlines": ["\U0001f4e3 Spanish \u2014 told 2 friends"], "status": "+5 XP"}
        self.api.upload = Mock(return_value={"feedback": told})
        self.addon.refresh(False)
        message = self.addon.tooltip.call_args.args[0]
        self.assertIn("told 2 friends", message)
        self.assertIn("+5 XP", message)

    def test_a_quiet_upload_says_nothing(self):
        self.addon.refresh(False)
        self.addon.tooltip.assert_not_called()

    def test_the_deck_list_shows_the_summary_below_the_stats(self):
        self.with_board()
        self.addon.poll(quiet=True)
        content = SimpleNamespace(stats="<div>heatmap</div>")
        self.addon.on_deck_browser(None, content)
        self.assertLess(content.stats.index("heatmap"), content.stats.index("Leaderboard"))
        self.assertIn("#1 this week", content.stats)
        self.assertIn("ankiquest:web:inbox", content.stats)
        self.assertIn('/_addons/ankiquest/art/aki_face.png', content.stats)
        self.mw.addonManager.setWebExports.assert_called_once_with(
            "ankiquest_test_addon", r"art/(aki|ankilope|anki_tan|bluma)_[a-z0-9_]+\.png"
        )

    def test_a_quiet_poll_remembers_messages_without_showing_them(self):
        self.with_board()
        self.addon.poll(quiet=True)
        self.addon.tooltip.assert_not_called()
        self.assertEqual(self.mw.pm.profile["ankiquestInboxCursor"], 4)
        self.assertEqual(self.mw.pm.profile["ankiquestLastOrder"], ["cerro"])

    def test_the_server_worded_rank_change_is_shown_once_polled_loudly(self):
        self.with_board()
        self.api.deck_settings = Mock(return_value={"celebrations": True})
        self.mw.pm.profile["ankiquestLastOrder"] = ["hill", "cerro"]
        self.api.rank.return_value = {
            "order": ["cerro", "hill"],
            "change": {"title": "\U0001f451 You took the crown", "body": "You passed hill."},
        }
        self.addon.poll()
        self.api.rank.assert_called_once_with(["hill", "cerro"], None)
        items = self.addon.moments._pending(self.mw.pm.profile, (self.api.base, self.api.user))
        self.assertEqual("\U0001f451 You took the crown", items[0]["title"])
        self.assertEqual("You passed hill.", items[0]["body"])
        self.assertFalse(any("crown" in call.args[0] for call in self.addon.tooltip.call_args_list))
        self.assertEqual(self.mw.pm.profile["ankiquestLastOrder"], ["cerro", "hill"])

    def test_a_new_message_is_announced_once(self):
        self.with_board()
        self.addon.poll(quiet=True)
        self.addon.poll()
        self.assertIn("hill finished Spanish", self.addon.tooltip.call_args.args[0])
        self.addon.tooltip.reset_mock()
        self.addon.poll()
        self.addon.tooltip.assert_not_called()
        self.inbox.append({"id": 5, "title": "\U0001f4ac hill", "body": "Good job!",
                           "created_at": int(time.time()), "sender": "hill", "replied": False})
        self.addon.poll()
        self.assertIn("Good job!", self.addon.tooltip.call_args.args[0])
        self.assertIn("to reply", self.addon.tooltip.call_args.args[0])

    def test_challenge_rows_count_as_unread_and_actions_but_not_replies(self):
        self.with_board()
        self.addon.poll()
        self.inbox.append({"id": 5, "title": "⚔️ hill", "body": "hill challenged you.",
                           "created_at": int(time.time()), "sender": "hill", "replied": False,
                           "route": "/community#challenge-3", "action_required": True})
        self.addon.poll()
        self.assertIn("hill challenged you.", self.addon.tooltip.call_args.args[0])
        self.assertNotIn("to reply", self.addon.tooltip.call_args.args[0])
        content = SimpleNamespace(stats="")
        self.addon.on_deck_browser(None, content)
        self.assertIn("📬 2 new", content.stats)
        self.assertIn("1 awaiting action", content.stats)

    def test_deck_list_links_open_the_website_inside_anki(self):
        self.assertEqual((True, None), self.addon.on_js_message(False, "ankiquest:web:inbox", None))
        self.assertEqual("/community#activity", self.addon.web.open_page.call_args.args[2])
        self.assertEqual((True, None), self.addon.on_js_message(False, "ankiquest:web:https://evil", None))
        self.assertEqual(1, self.addon.web.open_page.call_count)
        self.assertEqual(False, self.addon.on_js_message(False, "something:else", None))

    def test_the_website_opens_on_my_profile(self):
        self.addon.open_website()
        self.assertEqual("/#cerro", self.addon.web.open_page.call_args.args[2])

    def test_friend_goals_and_challenge_inbox_routes_open_natively(self):
        with patch.object(self.addon.home, "_open_friends") as opened:
            self.addon.on_js_message(False, "ankiquest:web:challenges", None)
            opened.assert_called_once_with()
            self.addon._open_inbox_path("/community#challenge-8")
            self.assertEqual((8,), opened.call_args.args)
            self.addon.web.open_page.assert_not_called()
            self.addon._open_inbox_path("/community#activity")
            self.assertEqual("/community#activity", self.addon.web.open_page.call_args.args[2])

    def test_snapshot_uses_same_clock_as_upload(self):
        self.addon.refresh(False)
        self.assertEqual(self.api.upload.call_args.kwargs, {"decks": self.decks, "clock_offset": -120})
        self.assertEqual(self.addon.deck_snapshots.call_args.args[2:], (-120, 4))

    def test_full_silent_chunks_do_not_consume_completion(self):
        self.addon.MAX_PENDING = 1
        self.addon.refresh(False)
        calls = self.api.upload.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].args[2])
        self.assertIsNone(calls[0].kwargs["decks"])
        self.assertFalse(calls[1].args[2])
        self.assertEqual(calls[1].kwargs["decks"], self.decks)

    def test_initial_history_import_is_silent(self):
        self.mw.pm.profile["ankiquestUploadedThrough"] = 0
        self.addon.refresh(False, resync=True)
        self.assertTrue(self.api.upload.call_args.args[2])

    def test_first_review_after_successful_empty_baseline_can_notify(self):
        self.mw.pm.profile["ankiquestUploadedThrough"] = 0
        self.pending = []
        self.addon.refresh(False, resync=True)
        self.assertTrue(self.api.upload.call_args.args[2])
        self.assertEqual(self.addon._upload_prefs(self.api)["through"], 0)
        self.pending = [[(101, 1, 1, 3, 1000, 1, 3)]]
        self.addon.refresh(False)
        self.assertFalse(self.api.upload.call_args.args[2])

    def test_successful_empty_baseline_is_scoped_to_account(self):
        self.mw.pm.profile["ankiquestUploadedThrough"] = 0
        self.pending = []
        self.addon.refresh(False, resync=True)
        self.api.user = "other-player"
        self.pending = [[(101, 1, 1, 3, 1000, 1, 3)]]
        self.addon.refresh(False)
        self.assertTrue(self.api.upload.call_args.args[2])

    def test_unavailable_counts_do_not_stop_review_uploads_or_report_completion(self):
        self.addon.deck_snapshots.side_effect = RuntimeError("unavailable")
        with patch("builtins.print"):
            self.addon.refresh(False)
        self.assertIsNone(self.api.upload.call_args.kwargs["decks"])
        self.assertEqual(self.addon._upload_prefs(self.api)["through"], 101)

    def test_rollover_during_snapshot_omits_inconsistent_progress(self):
        start = 20000 * progress.DAY_MS + 2 * 3_600_000
        before, after = start / 1000 - 1, start / 1000
        with patch.object(self.addon.time, "time", side_effect=[before, before, after, after]):
            self.addon.refresh(False)
        self.assertIsNone(self.api.upload.call_args.kwargs["decks"])


    def test_only_reviews_answered_here_carry_their_offset(self):
        # 101 was answered on this computer an hour east of UTC; 102 came in through AnkiWeb.
        self.mw.pm.profile["ankiquestReviewOffsets"] = {101: -60}
        self.pending = [[(101, 1, 1, 3, 1000, 1, 3), (102, 2, 1, 3, 1000, 1, 3)]]
        self.addon.refresh(False)
        stamped, synced = self.api.upload.call_args.args[0]
        self.assertEqual(stamped["offset_west_min"], -60)
        self.assertNotIn("offset_west_min", synced)
        self.assertEqual(self.mw.pm.profile["ankiquestReviewOffsets"], {}, "uploaded entries are dropped")

    def test_a_failed_upload_keeps_the_offsets(self):
        self.mw.pm.profile["ankiquestReviewOffsets"] = {101: -60}
        self.api.upload.side_effect = OSError("offline")
        with patch("builtins.print"):
            self.addon.refresh(False)
        self.assertEqual(self.mw.pm.profile["ankiquestReviewOffsets"], {101: -60})

    def use_revlog(self):
        """A real revlog, tasks that wait, and the clock at `self.now` ms."""
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("create table revlog (id integer primary key, cid integer, lastIvl integer, ivl integer, "
                        "time integer, type integer, ease integer)")
        self.mw.col.db = SimpleNamespace(
            all=lambda sql, *args: self.db.execute(sql, args).fetchall(),
            scalar=Mock(side_effect=lambda sql, *args: (self.db.execute(sql, args).fetchone() or [None])[0]),
        )
        self.queued = []
        self.mw.taskman.run_in_background = lambda work, done=None, uses_collection=False: self.queued.append((work, done))
        self.now = int(time.time() * 1000)
        clock = patch.object(self.addon.time, "time", side_effect=lambda: self.now / 1000)
        clock.start()
        self.addCleanup(clock.stop)

        # The tests about offsets leave the rest of an upload alone.
        self.addon._upload_prefs(self.api).update(through=self.now - 1, shared=[])
        resend = patch.object(self.addon.ease_resend, "load", return_value=self.addon.ease_resend.Resend.DONE)
        resend.start()
        self.addCleanup(resend.stop)

    def answer(self, card_id=7, shown_s=1):
        """Answers a card shown `shown_s` seconds ago: Anki writes the row just before the hook."""
        shown = self.now / 1000
        self.now += shown_s * 1000
        row = self.now
        self.db.execute("insert into revlog values (?, ?, 1, 3, 1000, 1, 3)", (row, card_id))
        self.now += 20
        self.addon.on_answer(None, SimpleNamespace(id=card_id, timer_started=shown), 3)
        return row

    def run_queued(self):
        while self.queued:
            self.run_task(*self.queued.pop(0))

    def journal(self):
        return self.addon.review_offsets.journal(self.mw.pm.profile)

    def test_answering_reads_the_revlog_off_the_main_thread(self):
        self.use_revlog()
        self.api.upload.side_effect = OSError("offline")
        row = self.answer()
        self.mw.col.db.scalar.assert_not_called()
        with patch("builtins.print"):
            self.run_queued()
        self.assertEqual({row: self.addon.review_offsets.offset_at(row)}, self.journal(),
                         "kept until a later upload sends it")
        self.api.upload.assert_called_once()

    def test_the_upload_after_an_answer_carries_its_offset(self):
        self.use_revlog()
        with patch.object(self.addon.review_offsets, "offset_at", return_value=-60):
            self.answer()
        self.run_queued()
        stamped = self.api.upload.call_args.args[0][0]
        self.assertEqual(-60, stamped["offset_west_min"])
        self.assertEqual({}, self.journal(), "uploaded entries are dropped")

    def test_an_answer_made_signed_out_keeps_its_offset_for_the_later_upload(self):
        self.use_revlog()
        self.api.configured = False
        self.addon.preview = Mock()
        with patch.object(self.addon.review_offsets, "offset_at", return_value=-60):
            row = self.answer()
            self.run_queued()
        self.assertEqual({row: -60}, self.journal())
        self.api.upload.assert_not_called()

        self.api.configured = True
        self.addon.refresh(False)
        self.run_queued()
        self.assertEqual([-60], [r["offset_west_min"] for r in self.api.upload.call_args.args[0]])

    def test_an_answer_made_when_sign_in_is_needed_keeps_its_offset(self):
        self.use_revlog()
        target = self.addon.UploadTarget(self.mw.col, self.mw.pm.profile, (self.api.base, self.api.user, self.api.token))
        self.addon.state["upload"] = self.addon._NeedsSignIn(target, "Sign in again")
        row = self.answer()
        self.run_queued()
        self.assertIn(row, self.journal())
        self.api.upload.assert_not_called()

    def test_two_queued_answers_on_one_card_stamp_their_own_reviews(self):
        self.use_revlog()
        offsets = self.addon.review_offsets
        with patch.object(offsets, "offset_at", return_value=-60):
            self.answer()
        with patch.object(offsets, "offset_at", return_value=180):
            self.answer()
        self.run_queued()
        sent = {r["id"]: r["offset_west_min"] for call in self.api.upload.call_args_list for r in call.args[0]}
        self.assertEqual([-60, 180], [sent[k] for k in sorted(sent)])

    def test_a_timezone_change_before_the_lookup_keeps_the_answers_offset(self):
        self.use_revlog()
        offsets = self.addon.review_offsets
        with patch.object(offsets, "offset_at", return_value=-60):
            self.answer()
        with patch.object(offsets, "offset_at", return_value=180):
            self.run_queued()
        self.assertEqual([-60], [r["offset_west_min"] for r in self.api.upload.call_args.args[0]])

    def test_an_undone_answer_does_not_stamp_the_cards_previous_review(self):
        # The previous review came in through AnkiWeb minutes ago; it isn't this computer's.
        self.use_revlog()
        self.db.execute("insert into revlog values (?, 7, 1, 3, 1000, 1, 3)", (self.now - 60_000,))
        row = self.answer()
        self.db.execute("delete from revlog where id = ?", (row,))
        self.run_queued()
        self.assertEqual({}, self.journal())

    def test_answers_left_at_close_are_stamped_by_the_next_upload(self):
        # Anki closed before the lookup ran: what the hook noted is in the profile.
        self.use_revlog()
        with patch.object(self.addon.review_offsets, "offset_at", return_value=-60):
            self.answer()
        self.queued.clear()
        self.addon.state["upload"] = None
        self.addon.refresh(False)
        self.run_queued()
        self.assertEqual([-60], [r["offset_west_min"] for r in self.api.upload.call_args.args[0]])
        self.assertEqual({}, self.journal())

    def test_a_failed_lookup_is_tried_again_and_does_not_stop_the_upload(self):
        self.use_revlog()
        read = self.mw.col.db.scalar.side_effect
        self.mw.col.db.scalar.side_effect = OSError("locked")
        self.api.upload.side_effect = OSError("offline")
        with patch("builtins.print"):
            row = self.answer()
            self.run_queued()
        self.api.upload.assert_called_once()
        self.assertEqual({}, self.journal())

        self.mw.col.db.scalar.side_effect = read
        self.addon.state["upload"] = None
        self.api.upload.side_effect = None
        self.addon.refresh(False)
        self.run_queued()
        sent = self.api.upload.call_args.args[0]
        self.assertEqual([row], [r["id"] for r in sent if "offset_west_min" in r])

    def test_an_offset_found_after_its_review_was_uploaded_is_sent_once(self):
        # The lookup fails, so the upload sends the review without its offset and moves past it.
        self.use_revlog()
        read = self.mw.col.db.scalar.side_effect
        self.mw.col.db.scalar.side_effect = OSError("locked")
        with patch.object(self.addon.review_offsets, "offset_at", return_value=-60), patch("builtins.print"):
            row = self.answer()
            self.run_queued()
        self.assertEqual([None], [r.get("offset_west_min") for r in self.api.upload.call_args.args[0]])
        self.assertEqual(row, self.addon._upload_prefs(self.api)["through"])

        # The lookup works again after the undo window: the next upload resends that review once.
        self.mw.col.db.scalar.side_effect = read
        self.now += self.addon.UNDO_WINDOW_MS + 1_000
        self.addon.refresh(False)
        self.run_queued()
        sent = self.api.upload.call_args.args[0]
        self.assertEqual([(row, -60)], [(r["id"], r.get("offset_west_min")) for r in sent])
        self.assertEqual(row, self.addon._upload_prefs(self.api)["through"])
        self.addon.refresh(False)
        self.run_queued()
        self.assertEqual([], self.api.upload.call_args.args[0])
        self.assertEqual({}, self.journal())
        self.assertEqual([], self.addon.review_offsets.pending(self.mw.pm.profile))

    def test_an_offset_found_while_an_upload_runs_is_kept(self):
        # The upload's own lookup fails; the answer's lookup finds the row before the upload ends.
        self.use_revlog()
        read = self.mw.col.db.scalar.side_effect
        self.mw.col.db.scalar.side_effect = [OSError("locked")]
        with patch.object(self.addon.review_offsets, "offset_at", return_value=-60):
            row = self.answer()
        (lookup, settled), (upload, uploaded) = self.queued
        self.queued.clear()
        result = Future()
        with patch("builtins.print"):
            result.set_result(upload())
        self.mw.col.db.scalar.side_effect = read
        self.run_task(lookup, settled)
        uploaded(result)
        self.assertEqual([None], [r.get("offset_west_min") for r in self.api.upload.call_args.args[0]])

        # The next upload sends the offset the answer's lookup found.
        self.addon.refresh(False)
        self.run_queued()
        sent = self.api.upload.call_args.args[0]
        self.assertEqual([(row, -60)], [(r["id"], r.get("offset_west_min")) for r in sent])
        self.assertEqual({}, self.journal())


if __name__ == "__main__":
    unittest.main()
