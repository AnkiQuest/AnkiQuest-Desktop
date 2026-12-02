"""The UTC offset each review answered on this computer was made on.

An upload's `clock` says where the player is when it is sent. A review answered after a
time-zone change but uploaded later (Anki was offline, or a daylight-saving change fell
in between) would otherwise be read on the old clock. The server takes an optional
`offset_west_min` on each review row for that ("review_offsets" in /api/capabilities;
older servers ignore it), so the add-on remembers the offset of every answer it sees,
keyed by revlog id, and stamps only those rows. Rows that reached the collection through
AnkiWeb from another device are never in the journal and go up unstamped.

The answer hook only notes the card, the time and the offset (`answered`). Its revlog row is
looked up on a background thread (`find`) and entered in the journal on the main thread
(`settle`); until then the answer stays noted, so closing Anki in between loses nothing.

The journal lives in the Anki profile (not the collection, so it never syncs), and an
entry is dropped once an upload has sent its review, or after KEEP_MS in any case. An
offset found after its review went up without one (the lookup failed, or ran during that
upload) goes up with that review on the next upload."""

from datetime import datetime
from typing import NamedTuple

JOURNAL_KEY = "ankiquestReviewOffsets"
# The answers whose revlog row is not looked up yet, each a plain list of Answer's fields.
PENDING_KEY = "ankiquestPendingAnswers"
KEEP_MS = 30 * 86_400_000
# The revlog row of an answer is written just before the reviewer hook runs; anything
# older than this is not the answer the hook is about.
ANSWER_WINDOW_MS = 10 * 60_000
ROW_SQL = "select max(id) from revlog where cid = ? and id between ? and ?"


class Answer(NamedTuple):
    """An answer the hook saw. Its revlog row is the card's newest from `shown_ms` to `at_ms`."""

    card_id: int
    shown_ms: int
    at_ms: int
    offset: int


def offset_at(at_ms):
    """Minutes west of UTC on this computer at `at_ms`, like the upload's clock."""
    offset = datetime.fromtimestamp(at_ms / 1000).astimezone().utcoffset()
    return -int(offset.total_seconds() // 60) if offset else 0


def journal(profile):
    """The profile's journal as {revlog id: offset_west_min}, ignoring anything malformed."""
    entries = profile.get(JOURNAL_KEY) if profile is not None else None
    if not isinstance(entries, dict):
        return {}
    return {int(k): int(v) for k, v in entries.items() if str(k).isdigit() and isinstance(v, int)}


def record(profile, revlog_id, now_ms, offset):
    """Remembers the offset the answer `revlog_id` was made on. A row that is not a fresh
    answer (none found, or older than ANSWER_WINDOW_MS) is left alone."""
    if profile is None or not revlog_id or not now_ms - ANSWER_WINDOW_MS <= revlog_id <= now_ms + ANSWER_WINDOW_MS:
        return
    entries = journal(profile)
    entries[int(revlog_id)] = offset
    profile[JOURNAL_KEY] = entries


def answered(profile, card_id, shown_s, now_ms):
    """Notes an answer just made on the card shown at `shown_s` (seconds; None when not known)."""
    if profile is None:
        return
    earliest = now_ms - ANSWER_WINDOW_MS
    shown_ms = earliest if shown_s is None else max(earliest, int(shown_s * 1000))
    answer = Answer(card_id, shown_ms, now_ms, offset_at(now_ms))
    _save_pending(profile, [*pending(profile), answer])


def pending(profile):
    """The noted answers whose revlog row is not looked up yet, ignoring anything malformed."""
    entries = profile.get(PENDING_KEY) if profile is not None else None
    if not isinstance(entries, list):
        return []
    size = len(Answer._fields)
    return [
        Answer(*entry) for entry in entries
        if isinstance(entry, (list, tuple)) and len(entry) == size and all(isinstance(v, int) for v in entry)
    ]


def _save_pending(profile, answers):
    # Plain lists: the profile is pickled, and must load without the add-on.
    if answers:
        profile[PENDING_KEY] = [list(answer) for answer in answers]
    else:
        profile.pop(PENDING_KEY, None)


def find(answers, db):
    """{answer: revlog id, or None when it has no row (undone)}. `db` is the collection's
    database. The newest answer goes first and no two share a row, so each gets its own."""
    found, taken = {}, {}
    for answer in reversed(answers):
        latest = min(answer.at_ms, taken.get(answer.card_id, answer.at_ms + 1) - 1)
        row = db.scalar(ROW_SQL, answer.card_id, answer.shown_ms, latest)
        found[answer] = row
        if row:
            taken[answer.card_id] = row
    return found


def settle(profile, found):
    """Moves the answers looked up by `find` to the journal. One settled before is left alone."""
    waiting = pending(profile)
    for answer in waiting:
        if answer in found:
            record(profile, found[answer], answer.at_ms, answer.offset)
    if profile is not None:
        _save_pending(profile, [answer for answer in waiting if answer not in found])


def with_found(entries, found):
    """The journal's `entries` with the rows `find` found."""
    return {**entries, **{row: answer.offset for answer, row in found.items() if row}}


def stamp(reviews, entries):
    """`reviews` (upload rows) with `offset_west_min` on the rows found in `entries`."""
    for review in reviews:
        if review["id"] in entries:
            review["offset_west_min"] = entries[review["id"]]
    return reviews


def prune(profile, covered, now_ms):
    """Drops the entries an upload `covered` (sent, or without a row to send), and any older
    than KEEP_MS. An entry found during that upload stays for the next one."""
    if profile is None:
        return
    entries = journal(profile)
    kept = {k: v for k, v in entries.items() if k not in covered and k > now_ms - KEEP_MS}
    if kept or JOURNAL_KEY in profile:
        profile[JOURNAL_KEY] = kept
