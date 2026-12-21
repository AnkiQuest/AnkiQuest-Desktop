"""Local study for the Today panel: daily deck states, the next deck, the leaderboard and sessions.

Callers hand in the collection; language.py owns display formatting.
"""

import re
from collections import namedtuple
from datetime import datetime, timedelta
from html import escape
from .language import _clock, plural

REVIEW_NOW, LEARNING_LATER, DONE, NOTHING = "review_now", "learning_later", "done", "nothing"
PERIODS = ("hour", "day", "week", "month", "year", "all")
DEFAULT_PERIOD = "week"
MAX_SESSION_MS = 24 * 3_600_000
_GRADED = "ease > 0 and type < 4"

NEXT_LEARNING_SQL = (
    "select case when odid != 0 then odid else did end, count(*), min(due) from cards "
    "where queue = 1 and due > ? and due < ? group by 1"
)
SESSION_SQL = (
    "select count(*), coalesce(sum(time), 0) from revlog "
    "where id > ? and id <= ? and ease > 0 and type < 4"
)


def daily_status(ready, remaining, reviewed, next_at):
    """Daily remaining includes learning beyond Anki's short learn-ahead window."""
    if ready > 0:
        return REVIEW_NOW
    if remaining > 0 and next_at is not None:
        return LEARNING_LATER
    if remaining > 0:
        return REVIEW_NOW
    if reviewed > 0:
        return DONE
    return NOTHING


class DeckDay(namedtuple("DeckDay", "id name new learning review ready remaining reviewed next_at")):
    """One deck's counts and how far today's work on it has come."""

    @property
    def due(self):
        return self.new + self.learning + self.review

    @property
    def status(self):
        return daily_status(self.ready, self.remaining, self.reviewed, self.next_at)

    @property
    def ready_count(self):
        return max(self.ready, self.remaining if self.next_at is None else 0)


def nodes(tree):
    """Every deck below the root, parents before their subdecks, as Anki lists them."""
    found = []

    def visit(node):
        for child in node.children:
            found.append(child)
            visit(child)

    visit(tree)
    return found


def _family(names, name):
    prefix = name + "::"
    return [deck for deck, other in names.items() if other == name or other.startswith(prefix)]


def deck_days(tree, snapshots, learning_rows):
    """Each deck in the tree with its daily state.

    `snapshots` are deck_completion.deck_snapshots rows; `learning_rows` are
    (home deck, count, first due in seconds) for learning due later today.
    """
    by_id = {int(row["id"]): row for row in snapshots}
    names = {deck: row["name"] for deck, row in by_id.items()}
    later = {int(deck): (count, due) for deck, count, due in learning_rows}
    days = []
    for node in nodes(tree):
        due = node.new_count + node.learn_count + node.review_count
        row = by_id.get(node.deck_id)
        if row is None:
            days.append(DeckDay(node.deck_id, node.name, node.new_count, node.learn_count, node.review_count, due, due, 0, None))
            continue
        family = _family(names, row["name"])
        waiting = sum(later.get(deck, (0, 0))[0] for deck in family)
        firsts = [later[deck][1] * 1000 for deck in family if deck in later]
        days.append(DeckDay(
            node.deck_id, row["name"], node.new_count, node.learn_count, node.review_count,
            max(due, row["remaining"] - waiting), row["remaining"], row["reviewed_today"],
            min(firsts) if firsts else None,
        ))
    return days


def load_days(col, now_ms, tree, snapshots):
    """Reads learning due later today and combines it with the tree and deck snapshots."""
    rows = col.db.all(NEXT_LEARNING_SQL, now_ms // 1000, col.sched.day_cutoff)
    return deck_days(tree, snapshots, rows)


def focus(days, selected):
    """The next deck: the selected one while it has work, else the first that does."""
    for pick in (
        lambda day: day.id == selected and day.status == REVIEW_NOW,
        lambda day: day.status == REVIEW_NOW,
        lambda day: day.id == selected,
    ):
        for day in days:
            if pick(day):
                return day
    return days[0] if days else None


def clock(ms):
    return _clock(ms)


def label(day, translate=lambda value: value, show_time=clock):
    """The phone app's daily line for a deck."""
    if day.status == REVIEW_NOW:
        count = day.ready_count
        return plural("%d card ready", "%d cards ready", count, translate) % count
    if day.status == LEARNING_LATER:
        return translate("Learning later today · next at %s") % show_time(day.next_at)
    if day.status == DONE:
        return translate("Done today")
    return translate("Nothing scheduled today")


BADGE_STYLE = {
    DONE: ("✓", "#46a302"),
    LEARNING_LATER: ("⏱", "#ff9600"),
    REVIEW_NOW: ("●", "#1cb0f6"),
}


def badge(day, translate=lambda value: value, show_time=clock):
    """A small mark for a deck row; empty when nothing is scheduled. The badge's colour tints
    its background; the text is the badge colour's own ink, set by `BADGE_INKS` (added to the
    tree with the badges), so it reads in day and night mode alike (WCAG AA, 4.5:1)."""
    if day.status not in BADGE_STYLE:
        return ""
    icon, color = BADGE_STYLE[day.status]
    if day.status == LEARNING_LATER:
        text = translate("later · %s") % show_time(day.next_at)
    elif day.status == DONE:
        text = translate("done today")
    else:
        text = translate("ready")
    return (
        "<span class='ankiquest-day ankiquest-%s' title='%s' style='margin-left:.5em;font-size:11px;font-weight:800;"
        "background:%s22;border-radius:999px;padding:1px 8px;white-space:nowrap'>%s %s</span>"
        % (day.status.replace("_", "-"), escape(label(day, translate, show_time), True), color, icon, escape(text))
    )


DECK_LINK = re.compile(r"(<a\b[^>]*?pycmd\('open:(\d+)'\)[^>]*>.*?</a>)", re.S)


# The deck-row day badges' inks: the badge colours tint the row; the text is the same colour's
# own ink, dark in day mode and lighter at night, as the palette inks are (WCAG AA, 4.5:1).
# Done matches Android's aq_deck_green and later matches its aq_deck_amber, one step darker
# so the shared amber clears 4.5:1 on this tint (Android's was 4.43:1); the brighter blues
# keep the palette's inks.
_BADGE_INK = {
    DONE: ("#247743", "#8cd79e"),
    LEARNING_LATER: ("#855b00", "#f0bc57"),
    REVIEW_NOW: ("#0e5a87", "#6ab7e8"),
}
_NIGHT_PREFIXES = (".nightMode ", ".night-mode ", ".night_mode ")


def _badge_inks():
    """One day rule and one night rule per status, so a status of `BADGE_STYLE` can never
    ship without its ink: the colours come from `_BADGE_INK`."""
    day_rules = []
    night_rules = []
    for status, (day, night) in _BADGE_INK.items():
        state = status.replace("_", "-")
        day_rules.append(".ankiquest-day.ankiquest-%s{color:%s}" % (state, day))
        selectors = ", ".join("%s.ankiquest-day.ankiquest-%s" % (prefix, state) for prefix in _NIGHT_PREFIXES)
        night_rules.append("%s{color:%s}" % (selectors, night))
    return "<style>%s%s</style>" % ("".join(day_rules), "".join(night_rules))


BADGE_INKS = _badge_inks()


def decorate(tree_html, days, translate=lambda value: value, show_time=clock):
    """Adds each deck's badge after its name in Anki's deck list markup."""
    by_id = {day.id: day for day in days}

    def mark(match):
        day = by_id.get(int(match.group(2)))
        return match.group(1) + (badge(day, translate, show_time) if day else "")

    return DECK_LINK.sub(mark, tree_html)


def period(value):
    return value if value in PERIODS else DEFAULT_PERIOD


def valid_session(started_ms, now_ms):
    return bool(started_ms) and 0 < now_ms - started_ms <= MAX_SESSION_MS


def session(col, started_ms, now_ms, remaining):
    """A finished session's summary, or None when nothing was reviewed. Review counts come from the log."""
    if not valid_session(started_ms, now_ms):
        return None
    reviews, time_ms = col.db.first(SESSION_SQL, started_ms, now_ms) or (0, 0)
    if not reviews:
        return None
    return {"reviews": int(reviews), "minutes": int(time_ms or 0) // 60_000,
            "remaining": int(remaining) if remaining is not None else None, "finished_at": now_ms}


def duration(minutes, translate=lambda value: value):
    if minutes <= 0:
        return translate("less than a minute")
    return plural("%d minute", "%d minutes", minutes, translate) % minutes


def session_text(summary, translate=lambda value: value):
    if summary.get("remaining") is None:
        return translate("%d reviews · %s") % (summary["reviews"], duration(summary["minutes"], translate))
    return translate("%d reviews · %s · %d ready at session end") % (
        summary["reviews"], duration(summary["minutes"], translate), summary["remaining"],
    )


def session_body(summary, translate=lambda value: value):
    if summary.get("remaining") is None:
        return session_text(summary, translate)
    return translate("%d reviews · %s\n%d cards still available in this deck.") % (
        summary["reviews"], duration(summary["minutes"], translate), summary["remaining"],
    )


def _rollover_ms(when, hour):
    """The start of this study day, using the offset on the date of the local rollover."""
    boundary = when.replace(hour=hour, minute=0, second=0, microsecond=0, fold=0)
    while boundary.timestamp() > when.timestamp():
        boundary -= timedelta(days=1)
    return int(boundary.timestamp() * 1000)


def first_reviews(col, now, rollover_hour, days):
    """First graded answers on the last studied days before today, in local time, oldest first."""
    before = _rollover_ms(now, rollover_hour)
    first_times = []
    for _ in range(days):
        # Revlog IDs are indexed timestamps. Jump directly to a studied day across long gaps.
        latest = col.db.scalar(f"select max(id) from revlog where id < ? and {_GRADED}", before)
        if latest is None:
            break
        last_answer = datetime.fromtimestamp(latest / 1000, now.tzinfo)
        before = _rollover_ms(last_answer, rollover_hour)
        first = col.db.scalar(f"select min(id) from revlog where id between ? and ? and {_GRADED}", before, latest)
        first_times.append(datetime.fromtimestamp(first / 1000, now.tzinfo).strftime("%H:%M"))
    return tuple(reversed(first_times))
