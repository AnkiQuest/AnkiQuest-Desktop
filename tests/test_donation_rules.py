"""Exercise the packaged UniFFI bindings with the server's shared collection cases."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from addon_loader import load_in_package


donation = load_in_package("donation_rules_test", "donation")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "donation_prompt.json"
ID = "7e914fb3-d4da-4a56-a549-c61c502d707f"


class CollectionRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = donation.native_rules.load()
        if cls.rules is None or not hasattr(cls.rules, "RecipientConsent"):
            raise AssertionError("Package the collection consent bindings and matching library before testing")
        cls.fixture = json.loads(FIXTURE.read_text("utf-8"))

    def cases(self, name):
        cases = self.fixture[name]
        self.assertTrue(cases)
        return cases

    def prompt(self, raw):
        if raw["kind"] == "ask_later":
            return self.rules.DonationPrompt.ASK_LATER(until_ms=raw["until_ms"])
        if raw["kind"] == "never_ask":
            return self.rules.DonationPrompt.NEVER_ASK()
        self.assertEqual("unasked", raw["kind"])
        return self.rules.DonationPrompt.UNASKED()

    def step(self, raw):
        return self.rules.DonationStep(
            prompt=self.prompt(raw["prompt"]), consent=donation._consent(self.rules, raw["consent"])
        )

    def test_verdicts(self):
        for case in self.cases("cases"):
            with self.subTest(case["name"]):
                inputs = self.rules.DonationInputs(
                    now_ms=case["now_ms"],
                    export=self.rules.DonationExport[case["export"].upper()],
                    disclosure=case["disclosure"],
                    prompt=self.prompt(case["prompt"]),
                    consent=donation._consent(self.rules, case["consent"]),
                )
                self.assertEqual(case["expected"], self.rules.donation_verdict(inputs).name.lower())

    def test_requested_changes(self):
        events = self.rules.DonationEvent
        self.assertCountEqual(self.fixture["collection_events"]["allowed"], (event.name.lower() for event in events))
        for case in self.cases("transitions"):
            with self.subTest(case["name"]):
                found = self.rules.donation_next(
                    self.step(case), events[case["event"].upper()], case["now_ms"], case["disclosure"],
                    self.rules.DonationExport[case["export"].upper()],
                )
                self.assertEqual(self.step(case["expected"]), found)

    def test_uploads(self):
        # Also pass the deliberately invalid zero disclosure to the library.
        for case in self.cases("uploads"):
            with self.subTest(case["name"]):
                found = donation._uploads(
                    case["consent"], donation.Recipient(case["recipient"]), case["disclosure"], donation.Export(case["export"])
                )
                self.assertEqual(case["expected"], found)

    def test_fresh_collection_states(self):
        collection = Mock()
        collection.get_config.return_value = ID
        api = Mock(configured=True)
        choices = donation.Choices(collection, api, lambda: True)
        for case in self.cases("server_collection_states"):
            api.donation.return_value = {"id": ID, "consent": case["consent"]}
            for recipient in donation.Recipient:
                with self.subTest(case["name"], recipient=recipient):
                    enrolled = case["consent"][recipient.value]["kind"] == "enrolled"
                    fetch = choices.begin()
                    reply = fetch()
                    self.assertEqual(enrolled, choices.uploads(reply, recipient, 1, donation.Export.AVAILABLE))
                    self.assertFalse(choices.uploads(reply, recipient, 1, donation.Export.AVAILABLE))
