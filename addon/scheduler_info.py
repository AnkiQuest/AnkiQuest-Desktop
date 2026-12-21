"""Read-only summary of preset scheduler choices, including the stock Anki fallback."""

from . import optimize_reminder as rule, rwkv_stats


NAMES = {
    rule.Scheduler.SM2: "SM-2",
    rule.Scheduler.FSRS: "FSRS",
    rule.Scheduler.RWKV_CURVE: "RWKV-Curve",
    rule.Scheduler.RWKV_INSTANT: "RWKV-Instant",
}


def report(col, tr):
    """List preset choices without invoking the RWKV model or changing a preset."""
    capable = rwkv_stats.supports_rwkv(col)
    fsrs = rule.Fsrs.ON if col.get_config("fsrs", False) else rule.Fsrs.OFF
    header = (
        tr("This Anki build supports RWKV. The list shows preset choices, not model readiness.")
        if capable else tr("This Anki build does not support RWKV.")
    )
    rows = [header, ""]
    for preset in sorted(col.decks.all_config(), key=lambda preset: preset["name"].casefold()):
        scheduler = rule.scheduler(fsrs, preset)
        name = NAMES[scheduler]
        if not capable and scheduler in (rule.Scheduler.RWKV_CURVE, rule.Scheduler.RWKV_INSTANT):
            name = tr("%s on Android; FSRS on this computer") % name
        rows.append("%s: %s" % (preset["name"], name))
    return "\n".join(rows)


def show(mw, tr):
    if mw.col is None:
        return
    from aqt.utils import show_info

    # show_info uses plain text, so a preset name is never interpreted as rich text.
    show_info(report(mw.col, tr), parent=mw, title=tr("Preset schedulers"))
