"""Moving a desktop player from an older address of their server to its main address."""

import unittest

from addon_loader import load_module

address = load_module("aq_address", "address.py")

OLD = "https://old.example.test"
MAIN = "https://anki.example.test"


class MainAddressTests(unittest.TestCase):
    def test_only_an_https_address_is_a_main_address(self):
        self.assertEqual(address.main_address({"public_url": " https://anki.example.test/ "}), MAIN)
        for url in (None, 3, "", "http://anki.example.test", "anki.example.test", "https://", "https://a.test/?x=1"):
            self.assertIsNone(address.main_address({"public_url": url}), url)
        self.assertIsNone(address.main_address(None))

    def test_a_player_already_at_the_main_address_stays(self):
        self.assertFalse(address.should_move(MAIN, MAIN))
        self.assertFalse(address.should_move(MAIN + "/", MAIN))
        self.assertFalse(address.should_move(OLD, None))
        self.assertFalse(address.should_move("", MAIN))
        self.assertTrue(address.should_move(OLD, MAIN))

    def test_records_for_the_account_move_with_it(self):
        profile = {
            "ankiquestBaselineAccount": [OLD, "ana"],
            "ankiquestServerGoal": {"account": [OLD, "ana"], "day": 3},
            "ankiquestLastStudySession": {"account": [OLD, "ana"], "minutes": 5},
            "ankiquestUploadedThrough": 1234,
            "ankiquestReviewOffsets": [[1, 60], [2, 0]],
            "ankiquestOther": [["https://elsewhere.test", "bo"]],
            "notOurs": [OLD, "ana"],
        }
        address.move_profile(profile, OLD, MAIN)
        self.assertEqual(profile["ankiquestBaselineAccount"], [MAIN, "ana"])
        self.assertEqual(profile["ankiquestServerGoal"], {"account": [MAIN, "ana"], "day": 3})
        self.assertEqual(profile["ankiquestLastStudySession"]["account"], [MAIN, "ana"])
        self.assertEqual(profile["ankiquestUploadedThrough"], 1234)
        self.assertEqual(profile["ankiquestReviewOffsets"], [[1, 60], [2, 0]])
        self.assertEqual(profile["ankiquestOther"], [["https://elsewhere.test", "bo"]])
        self.assertEqual(profile["notOurs"], [OLD, "ana"])

    def test_records_keyed_by_the_address_move_with_it(self):
        profile = {
            "ankiquestUploadsByAccount": {
                OLD: {"ana": {"through": 1234, "ease_resend": "done"}, "bo": {"through": 5}},
                MAIN: {"cy": {"through": 9}, "ana": {"through": 1}},
                "https://elsewhere.test": {"ana": {"through": 7}},
            },
            "ankiquestDeckMomentPrompts": {OLD: {"ana": {"20000": True}}},
            "notOurs": {OLD: 1},
        }
        address.move_profile(profile, OLD, MAIN)
        self.assertEqual(profile["ankiquestUploadsByAccount"], {
            MAIN: {"ana": {"through": 1234, "ease_resend": "done"}, "bo": {"through": 5}, "cy": {"through": 9}},
            "https://elsewhere.test": {"ana": {"through": 7}},
        })
        self.assertEqual(profile["ankiquestDeckMomentPrompts"], {MAIN: {"ana": {"20000": True}}})
        self.assertEqual(profile["notOurs"], {OLD: 1})

    def test_records_with_the_address_in_their_key_move_with_it(self):
        recent = '["%s","%s"]'
        profile = {
            "ankiquestRecentShares": {recent % (OLD, "ana"): ["cerro"], recent % (OLD + ".more", "ana"): ["bo"]},
            "ankiquestPasswordPromptSnoozed": {OLD + " ana": 20, MAIN + " ana": 10, "https://elsewhere.test ana": 5},
        }
        address.move_profile(profile, OLD, MAIN)
        self.assertEqual(profile["ankiquestRecentShares"], {
            recent % (MAIN, "ana"): ["cerro"], recent % (OLD + ".more", "ana"): ["bo"],
        })
        self.assertEqual(profile["ankiquestPasswordPromptSnoozed"], {MAIN + " ana": 20, "https://elsewhere.test ana": 5})

    def test_config_records_move_with_the_address(self):
        config = {
            "url": OLD, "user": "ana",
            "shown": [OLD + " ana", "https://elsewhere.test bo"],
            "choices": [{"url": OLD, "user": "ana", "profile": "private"}, {"url": "https://elsewhere.test", "user": "bo"}],
            "accounts": {OLD: {"bo": {"countdowns": {"value": [], "changed_at": 3}}}},
            "empty": None,
        }
        self.assertEqual(address.move_config(config, ("shown", "choices", "accounts", "empty", "missing"), OLD, MAIN), {
            "url": MAIN,
            "shown": [MAIN + " ana", "https://elsewhere.test bo"],
            "choices": [{"url": MAIN, "user": "ana", "profile": "private"}, {"url": "https://elsewhere.test", "user": "bo"}],
            "accounts": {MAIN: {"bo": {"countdowns": {"value": [], "changed_at": 3}}}},
        })

    def test_records_follow_a_changed_username(self):
        recent = '["%s","%s"]'
        profile = {
            "ankiquestUploadsByAccount": {MAIN: {"ana": {"through": 9}, "bo": {"through": 5}}, OLD: {"ana": {"through": 1}}},
            "ankiquestAnnouncements": [{"account": [MAIN, "ana"], "cursor": 7}, {"account": [MAIN, "ana2"], "cursor": 2}],
            "ankiquestRecentShares": {recent % (MAIN, "ana"): ["cerro"]},
            "ankiquestPasswordPromptSnoozed": {MAIN + " ana": 20, MAIN + " ana2": 10},
            "ankiquestUploadedThrough": 1234,
            "notOurs": [MAIN, "ana"],
        }
        address.rename_profile(profile, MAIN, "ana", "zoe")
        self.assertEqual(profile, {
            "ankiquestUploadsByAccount": {MAIN: {"zoe": {"through": 9}, "bo": {"through": 5}}, OLD: {"ana": {"through": 1}}},
            "ankiquestAnnouncements": [{"account": [MAIN, "zoe"], "cursor": 7}, {"account": [MAIN, "ana2"], "cursor": 2}],
            "ankiquestRecentShares": {recent % (MAIN, "zoe"): ["cerro"]},
            "ankiquestPasswordPromptSnoozed": {MAIN + " zoe": 20, MAIN + " ana2": 10},
            "ankiquestUploadedThrough": 1234,
            "notOurs": [MAIN, "ana"],
        })
        choices = [{"url": MAIN, "user": "ana", "profile": "private"}, {"url": MAIN, "user": "bo"}]
        self.assertEqual(address.rename(choices, MAIN, "ana", "zoe"), [dict(choices[0], user="zoe"), choices[1]])


if __name__ == "__main__":
    unittest.main()
