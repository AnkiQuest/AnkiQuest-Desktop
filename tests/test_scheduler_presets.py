"""Preset schedulers distinguish configured RWKV from the stock desktop fallback."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from addon_loader import fake_anki, load_in_package


rule = load_in_package("aq_scheduler_presets", "optimize_reminder")


class Presets(unittest.TestCase):
    def test_namespace_that_stock_anki_preserves(self):
        for key, expected in (
            ("rwkv_review_enabled", rule.Scheduler.RWKV_CURVE),
            ("rwkv_review_instant_order_enabled", rule.Scheduler.RWKV_INSTANT),
        ):
            with self.subTest(key=key):
                self.assertIs(expected, rule.scheduler(rule.Fsrs.ON, {"jschoreels.rwkv": {key: True}}))

    def test_new_namespace_overrides_legacy_fields(self):
        preset = {
            "rwkvReviewEnabled": True,
            "rwkvReviewInstantOrderEnabled": True,
            "jschoreels.fsrs": {"rwkv_review_instant_order_enabled": False},
            "jschoreels.rwkv": {"rwkv_review_enabled": False},
        }
        self.assertIs(rule.Scheduler.FSRS, rule.scheduler(rule.Fsrs.ON, preset))

    def test_legacy_config_and_fsrs_disabled(self):
        preset = {"rwkvReviewEnabled": True, "jschoreels.rwkv": "invalid"}
        self.assertIs(rule.Scheduler.RWKV_CURVE, rule.scheduler(rule.Fsrs.ON, preset))
        self.assertIs(rule.Scheduler.SM2, rule.scheduler(rule.Fsrs.OFF, preset))
        self.assertIs(rule.Scheduler.FSRS, rule.scheduler(rule.Fsrs.ON, {"jschoreels.rwkv": {"rwkv_review_enabled": "true"}}))


def collection(fsrs=True, backend=None):
    return SimpleNamespace(
        _backend=backend,
        get_config=lambda key, default: fsrs,
        decks=SimpleNamespace(all_config=lambda: [
            {"name": "Three", "jschoreels.rwkv": {"rwkv_review_instant_order_enabled": True}},
            {"name": "One"},
            {"name": "Two <b>literal</b>", "jschoreels.rwkv": {"rwkv_review_enabled": True}},
        ]),
    )


class SchedulerReport(unittest.TestCase):
    def info(self):
        return load_in_package("aq_scheduler_presets", "scheduler_info")

    def test_stock_build_reports_the_fsrs_fallback(self):
        report = self.info().report(collection(), str)
        self.assertEqual([
            "This Anki build does not support RWKV.",
            "",
            "One: FSRS",
            "Three: RWKV-Instant chosen; FSRS on this computer",
            "Two <b>literal</b>: RWKV-Curve chosen; FSRS on this computer",
        ], report.splitlines())

    def test_stock_fallback_translates_the_choice_not_android_usage(self):
        language = load_in_package("aq_scheduler_presets", "language")
        for code, wording in (
            ("es", "%s seleccionado; FSRS en este ordenador"),
            ("de", "%s gewählt; FSRS auf diesem Computer"),
            ("fr", "%s choisi ; FSRS sur cet ordinateur"),
            ("pt", "%s escolhido; FSRS neste computador"),
        ):
            with self.subTest(language=code):
                report = self.info().report(collection(), lambda text: language.tr(text, code))
                self.assertEqual("Three: " + wording % "RWKV-Instant", report.splitlines()[3])
                self.assertEqual("Two <b>literal</b>: " + wording % "RWKV-Curve", report.splitlines()[4])

    def test_capable_build_reports_the_configured_scheduler_without_running_model(self):
        forecast = Mock(side_effect=RuntimeError("no model loaded"))
        col = collection(backend=SimpleNamespace(rwkv_offline_forecast=forecast))
        report = self.info().report(col, str)
        self.assertEqual([
            "This Anki build supports RWKV. The list shows preset choices, not model readiness.",
            "",
            "One: FSRS",
            "Three: RWKV-Instant",
            "Two <b>literal</b>: RWKV-Curve",
        ], report.splitlines())
        forecast.assert_not_called()

    def test_non_callable_capability_and_fsrs_off(self):
        report = self.info().report(collection(fsrs=False, backend=SimpleNamespace(rwkv_offline_forecast=True)), str)
        self.assertEqual("This Anki build does not support RWKV.", report.splitlines()[0])
        self.assertTrue(all(line.endswith(": SM-2") for line in report.splitlines()[2:]))

    def test_dialog_uses_plain_text_and_requires_an_open_profile(self):
        mw = SimpleNamespace(col=None)
        fake_anki(self, mw)
        from aqt.utils import show_info

        info = self.info()
        info.show(mw, str)
        show_info.assert_not_called()
        mw.col = collection()
        info.show(mw, str)
        show_info.assert_called_once_with(info.report(mw.col, str), parent=mw, title="Preset schedulers")


if __name__ == "__main__":
    unittest.main()
