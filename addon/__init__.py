import html
import platform
import ssl
import sys
import tempfile
import time
from datetime import datetime
from dataclasses import dataclass
from enum import Enum, IntEnum, auto
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import anki.lang

from aqt import gui_hooks, mw
from aqt.qt import QAction, QApplication, QKeySequence, QMenu, QTimer
from aqt.utils import openLink, tooltip

if TYPE_CHECKING:
    from aqt.qt import QMessageBox

from . import address, board, delivery, heatmap_ui, home, notify, ui, updates, web
from . import companion_ui, greeting, inbox_ui, moments, moments_ui, moods, reveal_ui, share, sharing
from . import credential, password_prompt, password_ui, profile_choice, provider_sign_in, reports_ui, visibility
from .inbox import CHALLENGE_ROUTE
from .language import plural, tr
from .client import (
    COUNT_SQL,
    DEFAULT_SERVER,
    MAX_PENDING,
    PENDING_SQL,
    UNDO_WINDOW_MS,
    WINDOW_SQL,
    InsecureServer,
    SecondFactor,
    ServerError,
    Client,
    check_deletes,
    late_stamped,
    offset_west_min,
    reconcile,
    rows_to_reviews,
    second_factor_text,
    sign_in,
    sign_up,
)
from .deck_completion import deck_snapshots, study_day
from . import copies_ui, countdowns, countdowns_ui, deck_names, donation, ease_resend, help_ui, mood_debug_ui, optimize_reminder_ui, preferences, preview, review_offsets, rwkv_stats, scheduler_info, settings_sync

MARK_KEY = "ankiquestUploadedThrough"
RECENT_KEY = "ankiquestRecentUploads"
BASELINE_KEY = "ankiquestBaselineAccount"
RESYNC_DAY_KEY = "ankiquestResyncedDays"
SHARED_KEY = "ankiquestSharedDecks"
UPLOADS_KEY = "ankiquestUploadsByAccount"
ORDER_KEY = "ankiquestLastOrder"
ORDER_WEEK_KEY = "ankiquestLastOrderWeek"
INBOX_KEY = "ankiquestInboxCursor"
STREAK_DAY_KEY = "ankiquestStreakDay"
UPDATE_CHECK_KEY = "ankiquestUpdateCheckedAt"
SIGN_IN_OFFER_KEY = "ankiquestSignInOffered"
ADDON_DIR = Path(__file__).resolve().parent
RESYNC_WINDOW_MS = 7 * 86_400_000
POLL_MS = 5 * 60 * 1000
# A poll syncs settings at most this often, so a sync just started elsewhere is not repeated.
SETTINGS_POLL_GAP_S = 60
RETRY_START_MS = 5_000
# How often a waiting greeting or sign-in offer checks whether Anki's dialog has closed.
WELCOME_RETRY_MS = 1_000
RETRY_MAX_STEPS = 6
WEBSITE_SHORTCUT = "Ctrl+Shift+K"


class UploadMode(IntEnum):
    PENDING = 0
    PROFILE_OPEN = 1
    RESYNC = 2
    HISTORY = 3


@dataclass(frozen=True)
class Refresh:
    """Keep the widest requested upload and any XP feedback while a batch runs."""

    show_feedback: bool
    mode: UploadMode

    def merged(self, other):
        if other is None:
            return self
        return Refresh(self.show_feedback or other.show_feedback, max(self.mode, other.mode))


@dataclass(frozen=True)
class UploadTarget:
    collection: object
    prefs: dict
    account: tuple

    def current(self, api):
        return (
            mw.col is self.collection and mw.pm.profile is self.prefs
            and self.account == (api.base, api.user, api.token)
        )


@dataclass
class Uploading:
    """An upload runs; `queued` is every refresh asked for meanwhile, merged into one.

        idle (None) ──refresh──▶ Uploading ──done──▶ idle, then the queued refresh
                                  │    ▲
                                  └────┘ refresh: queue it
    """

    target: UploadTarget
    request: Refresh
    attempts: int
    queued: Refresh = None


@dataclass
class _Waiting:
    target: UploadTarget
    request: Refresh
    attempts: int
    message: str


@dataclass(frozen=True)
class _NeedsSignIn:
    target: UploadTarget
    message: str


@dataclass(frozen=True)
class _Failed:
    target: UploadTarget
    message: str


@dataclass(frozen=True)
class _PollFailure:
    retry_at: float


@dataclass(frozen=True, eq=False)
class _AskingUpdate:
    box: "QMessageBox"


@dataclass(eq=False)
class _CheckingUpdate:
    profile: dict
    channel: str
    quiet: bool


@dataclass(frozen=True, eq=False)
class _DownloadingUpdate:
    folder: tempfile.TemporaryDirectory


@dataclass(eq=False)
class _WelcomeWait:
    """One profile open owns the pending timers, dialogs and pause in moments."""
    profile: dict
    dialog: object = None
    held: bool = False
    sign_in: bool = False
    reminder: bool = False


class _SettingsSync(Enum):
    IDLE = auto()
    RUNNING = auto()
    # Something changed while a sync ran; sync again when it finishes.
    AGAIN = auto()


class _CountdownOffer(Enum):
    """The offer to add countdowns made while signed out to the account just signed into."""
    NONE = auto()
    # Signed in; ask once the account's list has synced, so adding to it keeps the server's.
    AFTER_SYNC = auto()


class _Retry(Enum):
    """What happens when the kept "Public profile" answer fails again."""
    # The player asked to retry: ask again.
    ASK = auto()
    # A poll sent it: keep it for the next poll.
    QUIET = auto()


state = {
    # Idle, uploading, waiting for a retry, or holding the last failure.
    "upload": None,
    # Idle (None), checking, asking the player, or downloading the accepted update.
    "update_offer": None,
    # A poll belongs to one open profile and credential.
    "polling": None,
    "poll_failure": None,
    "reauth": None,
    "timer": None,
    "place": None,
    "profile": None,
    "companion": "aki",
    "companion_account": None,
    "inbox": [],
    "activity": None,
    "settings_sync": _SettingsSync.IDLE,
    "countdown_offer": _CountdownOffer.NONE,
    # None, or a _WelcomeWait for the open profile; a callback that holds another one is stale.
    "welcome": None,
    "settings_synced_at": 0.0,
    # The [base, user, token] the password card is offered to, or None (password_prompt).
    "password_prompt": None,
    # How often the player answered the card (Not now or a saved password). A poll that started
    # before the latest answer is stale for the card and leaves it as the answer set it.
    "password_answers": 0,
    # Visibility writes, one at a time per account (the kept sign-up answer and Friends).
    "visibility": visibility.Writes(lambda work, done: mw.taskman.run_in_background(work, done)),
}

mw.addonManager.setWebExports(__name__, r"art/(aki|ankilope|anki_tan|bluma)_[a-z0-9_]+\.png")


def config():
    """The settings, with the token from its own file (credential). A token still in the
    configuration, as earlier versions kept it, moves there first."""
    stored = mw.addonManager.getConfig(__name__) or {}
    if "token" in stored:
        _write_config(stored)
        stored = mw.addonManager.getConfig(__name__) or {}
    return dict(stored, token=credential.read())


def _write_config(values):
    """Writes `values`, with any token in its own file and not in the configuration."""
    values = dict(values)
    if "token" in values:
        credential.write(values.pop("token") or "")
    mw.addonManager.writeConfig(__name__, values)


def save_config(values):
    """Writes `values`. Changed synced settings get this moment as their change time and go
    to the server."""
    current = config()
    changed = settings_sync.stamped(current, values, int(time.time() * 1000))
    wanted = changed is not None or settings_sync.turned_on(current, values)
    current.update(values)
    if changed is not None:
        current[settings_sync.CHANGED_KEY] = changed
    _write_config(current)
    if wanted:
        sync_settings()


def sync_settings():
    """Applies newer synced settings from the server and sends newer ones from here, unless
    this computer's Sync settings switch is off."""
    if state["settings_sync"] is not _SettingsSync.IDLE:
        state["settings_sync"] = _SettingsSync.AGAIN
        return
    snapshot = config()
    api = client()
    if not api.configured:
        return

    # With the switch off this computer's list is the account's, so the offer needs no sync.
    if not settings_sync.enabled(snapshot):
        _offer_countdowns()
        return
    state["settings_sync"] = _SettingsSync.RUNNING
    state["settings_synced_at"] = time.time()
    account = (api.base, api.user, api.token)

    def done(future):
        again = state["settings_sync"] is _SettingsSync.AGAIN
        state["settings_sync"] = _SettingsSync.IDLE
        try:
            result = future.result()
        except Exception as e:
            print("ankiquest settings sync:", e)
            if again:
                sync_settings()
            return
        _apply_synced(snapshot, account, *result)
        current_api = client()
        if (current_api.base, current_api.user, current_api.token) == account:
            _offer_countdowns()
        if again:
            sync_settings()

    mw.taskman.run_in_background(lambda: settings_sync.run(api, snapshot), done)


def _poll_settings():
    """Syncs settings on the regular poll, so changes from other devices arrive without a
    restart. A sync in flight or just started is left alone."""
    if state["settings_sync"] is not _SettingsSync.IDLE:
        return
    if time.time() - state["settings_synced_at"] < SETTINGS_POLL_GAP_S:
        return
    sync_settings()


def _apply_synced(snapshot, account, updates, changed):
    # A reply for another account, or after the switch went off, changes nothing.
    current = config()
    api = client()
    if (api.base, api.user, api.token) != account or not settings_sync.enabled(current):
        return
    settled, applied = settings_sync.settle(snapshot, current, updates, changed)
    _write_config(settled)
    if applied:
        redraw()


def _offer_countdowns():
    """Asks once per sign-in whether to add the countdowns made while signed out to the account.
    Declined, they stay on this computer and show whenever no one is signed in."""
    if state["countdown_offer"] is not _CountdownOffer.AFTER_SYNC:
        return
    api = client()
    if not api.configured:
        return
    identity = (api.base, api.user, api.token)
    state["countdown_offer"] = _CountdownOffer.NONE
    current = config()
    account = countdowns.events(current.get(countdowns.CONFIG_KEY))
    device = countdowns.events(settings_sync.signed_out(current, "countdowns"))
    found = countdowns.imported(account, device)
    added = len(found.account) - len(account)
    if added == 0:
        return
    offered = added + len(found.left)
    if not countdowns_ui.ask_import(mw, countdowns.import_question(offered, api.user, plural)):
        return

    # The modal runs the event loop: an account, either list or other settings may change.
    current_api = client()
    if (current_api.base, current_api.user, current_api.token) != identity:
        return
    latest = config()
    if (countdowns.events(latest.get(countdowns.CONFIG_KEY)) != account
            or countdowns.events(settings_sync.signed_out(latest, "countdowns")) != device):
        state["countdown_offer"] = _CountdownOffer.AFTER_SYNC
        return

    # What was added leaves this computer's list; what did not fit stays on it.
    _write_config(settings_sync.keep_signed_out(latest, "countdowns", countdowns.stored(found.left)))
    save_config({countdowns.CONFIG_KEY: countdowns.stored(found.account)})
    if found.left:
        tooltip(countdowns.left_text(len(found.left), plural))
    redraw()


def client():
    settings = config()
    return Client(settings.get("url", ""), settings.get("user", ""), settings.get("token", ""), anki.lang.current_lang)


def refresh(show_feedback, resync=False):
    _request_upload(Refresh(show_feedback, UploadMode.RESYNC if resync else UploadMode.PENDING))


def _upload_prefs(api):
    prefs = mw.pm.profile
    accounts = prefs.setdefault(UPLOADS_KEY, {})

    # Move the old single cursor to its recorded account. Builds before account
    # tracking used the profile's configured account. Deck sharing is refetched.
    keys = {MARK_KEY: "through", RECENT_KEY: "recent", preferences.LAST_UPLOAD_KEY: "last_upload"}
    if any(key in prefs for key in keys):
        baseline = prefs.pop(BASELINE_KEY, None)
        base, user = baseline or (api.base, api.user)
        record = accounts.setdefault(base, {}).setdefault(user, {})
        for key, field in keys.items():
            if key in prefs:
                value = prefs.pop(key)
                if key != MARK_KEY or value or baseline:
                    record.setdefault(field, value)
    for base, user, day in prefs.pop(RESYNC_DAY_KEY, []):
        accounts.setdefault(base, {}).setdefault(user, {}).setdefault("resynced_day", day)
    prefs.pop(SHARED_KEY, None)
    return accounts.setdefault(api.base, {}).setdefault(api.user, {})


def _current_upload(api):
    upload = state["upload"]
    return upload if upload is not None and upload.target.current(api) else None


def _upload_status(api):
    at = _upload_prefs(api).get("last_upload") if api.configured else None
    last = preferences.last_upload_text(at)
    upload = _current_upload(api)
    return f"{last} · {upload.message}" if isinstance(upload, (_Waiting, _NeedsSignIn, _Failed)) else last


def _retry_upload(waiting):
    if waiting is not _current_upload(client()):
        return
    state["upload"] = None
    _request_upload(waiting.request, attempts=waiting.attempts)


# OpenSSL X509_V_ERR codes in SSLCertVerificationError.verify_code, to the upload status line.
_CERT_EXPIRED, _CERT_SELF_SIGNED, _CERT_SELF_SIGNED_CHAIN, _CERT_WRONG_HOST = 10, 18, 19, 62
_CERTIFICATE_LINES = {
    _CERT_EXPIRED: "The server's certificate has expired, will retry",
    _CERT_SELF_SIGNED: "The server's certificate is self-signed, will retry",
    _CERT_SELF_SIGNED_CHAIN: "The server's certificate is self-signed, will retry",
    _CERT_WRONG_HOST: "The server's certificate is for another address, will retry",
}
_CERTIFICATE_UNVERIFIED = "The server's certificate could not be verified, will retry"


def _certificate_line(error):
    """The status line for a certificate urllib could not verify (wrapped in a URLError), or
    None for any other error. That is a server or address problem, not being offline."""
    reason = getattr(error, "reason", error)
    if not isinstance(reason, ssl.SSLCertVerificationError):
        return None
    return _CERTIFICATE_LINES.get(getattr(reason, "verify_code", None), _CERTIFICATE_UNVERIFIED)


def _upload_failed(upload, error):
    # Recover from transient failures without re-sending on every answer.
    print("ankiquest:", error)
    if isinstance(error, ServerError) and error.status == HTTPStatus.UNAUTHORIZED:
        message = tr("Sign in to AnkiQuest again to resume uploads.")
        state["upload"] = _NeedsSignIn(upload.target, message)
        redraw()
        tooltip(message)
        return
    elif isinstance(error, ServerError) and (error.status == HTTPStatus.TOO_MANY_REQUESTS or error.status >= HTTPStatus.INTERNAL_SERVER_ERROR):
        message = tr("Last upload failed (%s), will retry") % error
    elif (line := _certificate_line(error)) is not None:
        message = tr(line)
    elif isinstance(error, OSError):
        message = tr("Offline, will retry")
    else:
        state["upload"] = _Failed(upload.target, tr("Last upload failed (%s)") % error)
        redraw()
        if upload.request.mode == UploadMode.HISTORY:
            failed(tr("Could not upload review history (%s)."), error)
        if upload.queued is not None:
            _request_upload(upload.queued)
        return

    request = upload.request.merged(upload.queued)
    # Give a refresh already queued during the first batch one immediate attempt.
    # This keeps its live review feedback timely, then backoff takes over.
    if upload.queued is not None and upload.attempts == 0 and upload.request.mode != UploadMode.HISTORY:
        _request_upload(request, attempts=1)
        return

    waiting = _Waiting(upload.target, request, upload.attempts + 1, message)
    state["upload"] = waiting
    delay = RETRY_START_MS * 2 ** min(upload.attempts, RETRY_MAX_STEPS)
    mw.progress.timer(delay, lambda: _retry_upload(waiting), False)
    redraw()
    if request.mode == UploadMode.HISTORY:
        tooltip(html.escape(message))


def _request_upload(request, *, attempts=0):
    if mw.col is None:
        return
    api = client()
    history = request.mode == UploadMode.HISTORY
    if not api.configured:
        if history:
            tooltip(tr("Sign in to AnkiQuest first."))
        else:
            preview.refresh(mw, api, request.show_feedback, tooltip)
        return

    active = _current_upload(api)
    if isinstance(active, Uploading):
        if history and active.request.mode == UploadMode.HISTORY:
            tooltip(tr("Uploading your whole review history…"))
            return
        active.queued = request.merged(active.queued)
        if history:
            tooltip(tr("Full history upload is queued."))
        return
    if isinstance(active, _NeedsSignIn):
        if history:
            tooltip(active.message)
        return
    if isinstance(active, _Waiting):
        if not history or active.request.mode == UploadMode.HISTORY:
            active.request = request.merged(active.request)
            if history:
                tooltip(html.escape(active.message))
            return
        request = request.merged(active.request)
        attempts = active.attempts

    # Capture the collection and profile before scheduling any work.
    col, prefs = mw.col, mw.pm.profile
    manager, taskman = mw.pm, mw.taskman
    target = UploadTarget(col, prefs, (api.base, api.user, api.token))
    upload = state["upload"] = Uploading(target, request, attempts)
    saved = _upload_prefs(api)
    mark = int(saved.get("through", 0))
    initial_sync = "through" not in saved

    # The one resend of the history with the button (ease_resend) is checked on the uploads that
    # already reach back (profile open, resync, history, first sync), not after each answer, unless
    # it waits for the server's features.
    resend = ease_resend.load(saved)
    reaches_back = initial_sync or request.mode >= UploadMode.PROFILE_OPEN
    resend_due = ease_resend.due(resend, ease_resend.Reach.BACK if reaches_back else ease_resend.Reach.NEW)
    resending = ease_resend.start(resend)
    if resend_due:
        ease_resend.save(saved, resending)
    rollover = int(col.get_config("rollover", 4))
    now_ms = int(time.time() * 1000)
    day = study_day(now_ms, offset_west_min(), rollover)
    resync = request.mode >= UploadMode.RESYNC or request.mode == UploadMode.PROFILE_OPEN and saved.get("resynced_day") != day
    start = 0 if history else max(0, mark - RESYNC_WINDOW_MS) if resync else mark
    window_start = now_ms - UNDO_WINDOW_MS
    recent = {i for i in saved.get("recent", []) if i > window_start}
    shared = set(saved.get("shared", [])) if not history else set()
    known_decks = dict(deck_names._state(prefs, api).get("conquests", {}))

    def progress(sent, total):
        if state["upload"] is upload and target.current(client()):
            tooltip(tr("%s of %s reviews uploaded") % (sent, total))

    def check_target():
        if state["upload"] is not upload or manager.profile is not prefs:
            raise RuntimeError("AnkiQuest connection changed during upload")

    def remember_decks(records):
        if target.current(client()):
            deck_names._remember(prefs, api, records)

    def find_answers():
        # Answers whose lookup has not run or failed are looked up here, before the rows are stamped.
        try:
            return review_offsets.find(review_offsets.pending(prefs), col.db)
        except Exception as error:
            print("ankiquest review offset:", error)
            return {}

    def work():
        check_target()
        answers = find_answers()
        stamps = review_offsets.with_found(review_offsets.journal(prefs), answers)
        window = col.db.all(WINDOW_SQL, window_start)
        present, candidates, restored = reconcile(window, recent, start, mark)
        restored += late_stamped(col.db, stamps, start, restored)
        deleted = check_deletes(col.db, present, candidates)
        total = col.db.scalar(COUNT_SQL, start) if history else 0
        known = start
        first = True
        next_restore = sent_count = 0
        conquest_decks = {}

        # Restored rows and new rows share the same upload limit.
        while True:
            extra = restored[next_restore:next_restore + MAX_PENDING]
            room = MAX_PENDING - len(extra)
            rows = col.db.all(PENDING_SQL, known)[:room] if room else []
            if rows:
                known = rows[-1][0]
            sent = extra + rows
            full = len(sent) == MAX_PENDING
            decks = None
            clock_offset = offset_west_min()
            if not full and shared:
                try:
                    now_ms = int(time.time() * 1000)
                    decks = deck_snapshots(col, now_ms, clock_offset, rollover, only=shared)
                    # Do not send mixed-day counts if a rollover occurred while
                    # reading them. The next refresh will collect the new day.
                    if study_day(int(time.time() * 1000), clock_offset, rollover) != study_day(
                        now_ms, clock_offset, rollover
                    ):
                        decks = None
                except Exception as e:
                    print("ankiquest deck progress:", e)
            check_target()
            profile = api.upload(
                review_offsets.stamp(rows_to_reviews(sent), stamps), rollover, history or initial_sync or full, deleted if first else (),
                decks=decks, clock_offset=clock_offset,
            )
            found = deck_names._capture(col, profile.get("conquests", []), known_decks | conquest_decks)
            conquest_decks.update(found)
            if found:
                # Keep what this successful batch noticed even if a later batch fails.
                taskman.run_on_main(lambda records=dict(found): remember_decks(records))
            first = False
            next_restore += len(extra)
            sent_count += len(sent)
            if history and sent:
                taskman.run_on_main(lambda count=sent_count: progress(count, max(count, total)))
            if not full:
                check = resend_history(start, stamps) if resend_due else None
                through = max(known, mark)
                # Only the offsets this upload saw are done; the answer's lookup may add more meanwhile.
                covered = {row for row in stamps if row <= through}
                return through, sorted(present), profile, sent_count, conquest_decks, check, answers, covered

    def resend_history(start, stamps):
        # A failed resend must not undo the upload before it; it is tried on a later upload.
        try:
            return resend_rows(start, stamps)
        except Exception as error:
            print("ankiquest ease resend:", error)
            return ease_resend.Check.FAILED

    def resend_rows(start, stamps):
        # An older server drops the button, so the resend waits until it names the feature.
        # Reads the features cached at profile open; makes no request. On a miss it starts that
        # load on the main thread, and UNKNOWN has the next upload check again.
        check_target()
        features = home.known_features(api)
        if features is None:
            taskman.run_on_main(lambda: home.load_capabilities(api) if target.current(client()) else None)
            return ease_resend.Check.UNKNOWN
        if ease_resend.FEATURE not in features:
            return ease_resend.Check.UNSUPPORTED

        # An upload from the first review already sent everything with the button.
        if start == 0:
            return ease_resend.Check.COVERED

        def send(rows):
            check_target()
            api.upload(review_offsets.stamp(rows_to_reviews(rows), stamps), rollover, True)

        ease_resend.send_history(lambda after: col.db.all(PENDING_SQL, after), send)
        return ease_resend.Check.RESENT

    def done(future):
        if state["upload"] is not upload:
            return
        state["upload"] = None
        if not target.current(client()):
            return
        try:
            result = future.result()
        except Exception as error:
            if resend_due:
                ease_resend.save(saved, ease_resend.fail(resending))
            _upload_failed(upload, error)
            return
        try:
            uploaded(result)
        finally:
            if upload.queued is not None:
                _request_upload(upload.queued)

    def uploaded(result):
        # Advance the mark only after the whole upload was accepted.
        through, present, profile, sent, conquest_decks, check, answers, covered = result
        if resend_due:
            ease_resend.save(saved, ease_resend.finish(resending, check))
        uploaded_at = int(time.time() * 1000)
        saved["through"], saved["recent"] = through, present
        saved["last_upload"] = uploaded_at
        deck_names._remember(prefs, api, conquest_decks)
        if resync:
            saved["resynced_day"] = day
        review_offsets.settle(prefs, answers)
        review_offsets.prune(prefs, covered, uploaded_at)
        keep_goal(profile)
        redraw()
        if history:
            tooltip(tr("Uploaded %s reviews.") % sent)
            return
        # Wins arrive through the moment queue. Deck delivery confirmations and XP stay here.
        feedback = dict(profile.get("feedback") or {})
        feedback["headlines"] = [line for line in feedback.get("headlines", []) if line.startswith("📣")]
        message = notify.feedback({"feedback": feedback}, request.show_feedback)
        if message:
            tooltip(message[0], period=3500 if message[1] else 1800)
        if not initial_sync:
            _moments._offer(api, [moments._conquest(item, tr) for item in profile.get("conquests", [])
                                  if mark < item["at"] <= through])

    if history:
        tooltip(tr("Uploading your whole review history…"))
    mw.taskman.run_in_background(work, done, uses_collection=True)


# What an upload's answer says about today, kept over the last poll's: the goal's progress and
# the day's verdict, so reviews it just took in are not counted again as unsent.
FRESH_KEYS = ("goal", "today", "streak", "streak_state", "day_ends_at", "last_review_id", "at_risk", "streak_warning")


def keep_goal(answer):
    """An upload answers with the profile; its goal progress and today are fresher than the last poll's."""
    if not isinstance(answer, dict):
        return
    fresh = answer.get("profile") if isinstance(answer.get("profile"), dict) else answer
    if not isinstance(state["profile"], dict) or state["profile"].get("user") != fresh.get("user"):
        return
    for key in FRESH_KEYS:
        if key == "goal" and not isinstance(fresh.get(key), dict):
            continue
        if key in fresh:
            state["profile"][key] = fresh[key]


def refresh_shared_decks():
    api = client()
    if not api.configured:
        return
    target = UploadTarget(mw.col, mw.pm.profile, (api.base, api.user, api.token))

    def done(future):
        if not target.current(client()):
            return
        try:
            decks = future.result()
            _upload_prefs(api)["shared"] = decks
        except Exception as e:
            print("ankiquest shared decks:", e)

    mw.taskman.run_in_background(api.shared_decks, done)


def poll(quiet=False):
    """Keeps the deck list board, the inbox and the streak warning up to date."""
    # Queue offers first; the activity poll refreshes quiet hours before delivery.
    copies_ui.poll(quiet=True)
    _poll_settings()
    _send_profile_choice(_Retry.QUIET)
    api = client()
    account = [api.base, api.user, api.token]
    prefs = mw.pm.profile
    if not api.configured or prefs is None:
        return
    active = state["polling"]
    if active is not None and active[0] is prefs and active[1] == account:
        return
    request = (prefs, account)
    state["polling"] = request

    previous = prefs.get(ORDER_KEY) or []
    week = prefs.get(ORDER_WEEK_KEY)
    # Within the days Not now hides the card, the server is not even asked.
    ask_sign_in = not password_prompt._snoozed(prefs, account, int(time.time() * 1000))
    answers = state["password_answers"]
    announcements = delivery._record(prefs, api)
    cursor = announcements["cursor"]

    def work():
        try:
            rank, profile = api.rank(previous, week), api.profile()
        except ServerError as error:
            if error.status == HTTPStatus.UNAUTHORIZED:
                try:
                    owner = api.current_username()
                except Exception:
                    owner = None
                if owner and owner != api.name:
                    return owner
            raise
        notifications, arrivals = delivery._fetch(api, cursor)
        reminders = preferences._load_reminders(api)
        try:
            companion = api.companion()
        except Exception:
            companion = state["companion"] if state["companion_account"] == [api.base, api.user, api.token] else "aki"
        return rank, profile, notifications, companion, arrivals, reminders, _sign_in(api) if ask_sign_in else None

    def done(future):
        if state["polling"] is not request:
            return
        state["polling"] = None
        current = client()
        if mw.pm.profile is not prefs or [current.base, current.user, current.token] != account:
            return
        try:
            result = future.result()
            if isinstance(result, str):
                _adopt_username(api, result)
                return
            rank, profile, inbox, companion, arrivals, reminders, sign_in = result
        except Exception as e:
            # Keep a direct sign-in link on the deck list for a revoked credential.
            if isinstance(e, ServerError) and e.status == HTTPStatus.UNAUTHORIZED:
                state.update(reauth=account, profile=None, place=None, inbox=[], activity=None)
                redraw()
                return
            print("ankiquest poll:", e)
            state["poll_failure"] = _PollFailure(time.monotonic() + RETRY_START_MS / 1000)
            redraw()
            return
        state["reauth"] = None
        state["poll_failure"] = None
        order = rank.get("order") or []
        state["place"] = order.index(api.name) + 1 if api.name in order else None
        state["profile"], state["activity"], state["inbox"] = profile, inbox, inbox.items
        state["companion"], state["companion_account"] = companion, account
        if state["password_answers"] == answers:
            state["password_prompt"] = account if sign_in is password_prompt._SignIn.TOKEN_ONLY else None
        if reminders is not None:
            announcements["reminders"] = reminders
        _delivery._see_hour(profile)
        announce(rank, profile, arrivals, quiet)
        redraw()

    mw.taskman.run_in_background(work, done)


def _sign_in(api):
    """How the player signs in; None when the server does not say or cannot be asked, which
    must never stop the rest of the poll."""
    try:
        return password_prompt._sign_in(api.sign_in_methods())
    except Exception as e:
        print("ankiquest sign-in methods:", e)
        return None


def set_password():
    """The form for a token-only player's first password, saved with the token alone."""
    api = client()
    account = [api.base, api.user, api.token]

    def submit(password, finish):
        def done(future):
            try:
                future.result()
            except ServerError as e:
                finish(e.message or tr("Could not save your password (%s).") % e)
                return
            except Exception as e:
                finish(tr("Could not save your password (%s).") % e)
                return
            finish(None)

        mw.taskman.run_in_background(lambda: api.set_password(password), done)

    if not password_ui.password_dialog(mw, submit):
        return
    state["password_answers"] += 1
    if state["password_prompt"] == account:
        state["password_prompt"] = None
    tooltip(tr("Password saved."))
    redraw()


def password_later():
    """Not now: the card stays hidden on this computer for password_prompt.SNOOZE_MS."""
    api = client()
    account = [api.base, api.user, api.token]
    if mw.pm.profile is not None:
        password_prompt._snooze(mw.pm.profile, account, int(time.time() * 1000))
    state["password_answers"] += 1
    state["password_prompt"] = None
    redraw()


def announce(rank, profile, inbox, quiet):
    settings = config()
    now_ms = int(time.time() * 1000)
    previous = mw.pm.profile.get(ORDER_KEY) or []
    mw.pm.profile[ORDER_KEY] = rank.get("order") or []
    mw.pm.profile[ORDER_WEEK_KEY] = rank.get("week")
    previous_cursor = mw.pm.profile.get(INBOX_KEY, 0)
    _, cursor = notify.fresh_messages(inbox, previous_cursor, now_ms // 1000)
    wins = [item for entry in inbox if (item := moments._notice(entry)) is not None
            and (moments._held(item) or entry["id"] > previous_cursor
                 and entry.get("created_at", 0) >= now_ms // 1000 - notify.FRESH_SECONDS)]
    _delivery._receive(inbox, delivery._Mode.QUIET if quiet else delivery._Mode.ANNOUNCE)
    mw.pm.profile[INBOX_KEY] = cursor
    if quiet:
        return
    if settings.get("notify_rank", True) and rank.get("change"):
        place = share.climbed_to(previous, rank.get("order"), client().name)
        if place:
            wins.append(moments._rank(rank["change"], place, rank.get("week"), now_ms))
    _moments._offer(client(), wins)


def failed(template, error):
    """Errors can quote the server, so they are escaped before the rich-text tooltip."""
    tooltip(template % html.escape(str(error)))


def redraw():
    if mw.state == "deckBrowser":
        home.update_today_visit()
        mw.deckBrowser.refresh()


def on_deck_browser(deck_browser, content):
    api = client()
    if not api.configured:
        content.stats += board.welcome(tr)
        return
    if state["reauth"] == [api.base, api.user, api.token]:
        content.stats += board.welcome(tr, text=tr("Sign in to AnkiQuest again"))
        return
    failure = state["poll_failure"]
    if state["profile"] is None and not state["polling"] and (failure is None or time.monotonic() >= failure.retry_at):
        poll(quiet=True)
    page = state["activity"]
    waiting, actions = (page.unread, page.actions) if page is not None else (0, 0)
    companion = state["companion"] if state["companion_account"] == [api.base, api.user, api.token] else "aki"
    face = moods.face(companion)
    mascot = None if face is None else "/_addons/%s/art/%s.png" % (mw.addonManager.addonFromModule(__name__), face)
    today = home.today_view(deck_browser, companion)
    profile = today["profile"] if today is not None else home._profile_for_display(state["profile"])
    flame = today["flame"] if today is not None else home.streak_flame(profile)
    content.stats += board.html(profile, state["place"], waiting, tr, mascot, today, actions=actions, flame=flame)
    content.stats += board._connection_note(state["profile"], state["poll_failure"], tr)
    content.stats += '<p style="text-align:center;font-size:12px">%s</p>' % html.escape(_upload_status(api))
    content.stats += _rwkv_block(tr)


# One cached forecast for the current collection and revision. While it loads, it draws nothing.
@dataclass
class _RwkvBlock:
    collection: object
    revision: int
    html: str = ""


_RWKV_BLOCK = None


def _rwkv_block(tr):
    global _RWKV_BLOCK
    from .language import percent, plural

    collection = mw.col
    if not rwkv_stats.supports_rwkv(collection):
        _RWKV_BLOCK = None
        return ""
    revision = collection.mod
    if _RWKV_BLOCK is not None and _RWKV_BLOCK.collection is collection and _RWKV_BLOCK.revision == revision:
        return _RWKV_BLOCK.html

    request = _RwkvBlock(collection, revision)
    _RWKV_BLOCK = request

    def work():
        if mw.col is not collection:
            return ""
        return rwkv_stats.block(collection, tr, plural, percent)

    def done(future):
        if _RWKV_BLOCK is not request or mw.col is not collection or collection.mod != revision:
            return
        try:
            request.html = future.result()
        except Exception as e:
            print("ankiquest rwkv stats:", e)
        if request.html:
            mw.deckBrowser.refresh()

    mw.taskman.run_in_background(work, done, uses_collection=True)
    return ""


def on_js_message(handled, message, context):
    if message == "ankiquest:retry-connection" and context is mw.deckBrowser:
        poll(quiet=True)
        return (True, None)
    if message == board.COMPANION_COMMAND:
        open_companion()
        return (True, None)
    if message == "ankiquest:account":
        open_account()
        return (True, None)
    if message == board.PASSWORD_COMMAND:
        set_password()
        return (True, None)
    if message == board.PASSWORD_LATER_COMMAND:
        password_later()
        return (True, None)
    if message.startswith("ankiquest:web:"):
        page = message.split(":", 2)[2]
        if page == "history":
            home.open_progress()
            return (True, None)
        if page == "board":
            home._open_board()
            return (True, None)
        if page == "challenges":
            home._open_friends()
            return (True, None)
        if page in board.PAGES:
            open_page(board.PAGES[page])
        return (True, None)
    return handled


def open_page(path):
    api = client()
    if not api.base:
        tooltip(tr("Set the server in AnkiQuest settings first."))
        return
    web.open_page(mw, api, path.replace("{user}", api.user), openLink, tooltip)


def on_state_change(new_state, old_state):
    _moments._transition(new_state, old_state)
    _delivery._flush()

    # A greeting or sign-in offer that waited for the review resumes when it ends.
    if old_state == "review" and state["welcome"] is not None:
        _try_welcome(state["welcome"])


def open_inbox():
    mw.pm.profile[INBOX_KEY] = max(
        [entry["id"] for entry in state["inbox"]] + [mw.pm.profile.get(INBOX_KEY, 0)]
    )
    _delivery._acknowledge({entry["id"] for entry in state["inbox"]})
    open_native_inbox()
    redraw()


def account_error(error):
    if isinstance(error, InsecureServer):
        return tr("Use HTTPS to send a password outside your local network.")
    if isinstance(error, ServerError):
        if second_factor_text(error):
            return tr(second_factor_text(error))
        if error.status == 401:
            return tr("Username or password not recognized.")
        if error.status == 403:
            return tr("This server does not take new accounts. Ask whoever runs it for one.")
        if error.status == 409:
            return tr("That username is taken. Pick another one.")
        if error.status == 429:
            return tr("Too many attempts. Try again later.")
        if error.status == 400 and error.message:
            return error.message
        return tr("The server could not sign you in (%s).") % (error.message or error.status)
    return tr("Could not reach the server (%s).") % error


def submit_account(values, finish):
    device = _device()

    def work():
        if not values["new"]:
            return sign_in(values["url"], values["user"], values["password"], device, values.get("code")), None
        answer = sign_up(values["url"], values["user"], values["password"], values["display"], device)

        # The account exists. Its "Public profile" answer goes with its new token; if that fails,
        # the answer is kept with the account and sent again (_send_profile_choice).
        api = Client(values["url"], answer["user"], answer["token"])
        try:
            profile_choice.send(api, values["profile"])
        except Exception as error:
            print("ankiquest public profile:", error)
            return answer, profile_choice.record(api, values["profile"])
        return answer, None

    def done(future):
        try:
            answer, unsent = future.result()
        except Exception as e:
            # A right password for an account with two-factor: ask for the code next.
            asks = isinstance(e, ServerError) and e.second_factor is not SecondFactor.NONE
            finish(None, account_error(e), ui.Ask.CODE if asks else ui.Ask.NOTHING)
            return
        account = {"url": values["url"], "user": answer["user"], "token": answer["token"]}
        if values["new"]:
            account[profile_choice.KEY] = unsent
        finish(account, None)

    mw.taskman.run_in_background(work, done)


def _device():
    return "Anki desktop (%s)" % (platform.system() or "computer")


class _Providers:
    """Signing in with a provider in the system browser, for the account dialog."""

    @staticmethod
    def load(url, show):
        def done(future):
            try:
                offered = future.result()
            except Exception as error:
                # Older servers and unreachable ones offer no provider; the form still works.
                print("ankiquest sign-in providers:", error)
                offered = []
            show(url, [(key, provider_sign_in.NAMES[key]) for key in offered])

        mw.taskman.run_in_background(lambda: provider_sign_in.providers(url), done)

    @staticmethod
    def start(url, key, finish):
        try:
            flow = provider_sign_in.Flow(url, key, _device())
        except OSError as error:
            finish(None, account_error(error))
            return None
        openLink(flow.address())

        def done(future):
            try:
                answer = future.result()
            except provider_sign_in.Cancelled:
                finish(None, tr("Sign-in was cancelled."))
                return
            except provider_sign_in.Refused:
                finish(None, tr("Sign-in failed. Try again."))
                return
            except Exception as error:
                finish(None, account_error(error))
                return
            finish({"url": url, "user": answer["user"], "token": answer["token"]}, None)

        mw.taskman.run_in_background(flow.wait, done)
        return flow.cancel


def ask_account(url, dismiss=None, on_done=None):
    return ui.account_dialog(
        mw, url, submit_account, state["companion"], dismiss=dismiss, on_done=on_done, providers=_Providers,
    )


def open_account():
    answer = ask_account(config().get("url", ""))
    if answer:
        _finish_sign_in(answer)


def _finish_sign_in(answer):
    account = {key: value for key, value in answer.items() if key != profile_choice.KEY}
    _save_account_config(account)

    # A sign-up hands back its unsent "Public profile" answer, or None once the server has it.
    # Other accounts' kept answers wait until the player signs in to them again.
    if profile_choice.KEY in answer:
        _keep_profile_choice(client(), answer[profile_choice.KEY])
    _ask_profile_retry(client())
    state["profile"] = None
    state["place"] = None
    state["companion"], state["companion_account"] = "aki", None
    refresh_shared_decks()
    refresh(False)
    poll(quiet=True)
    tooltip(tr("Signed in as %s.") % html.escape(answer["user"]))
    home.sync_goal(prompt=True)


def _profile_choice(api):
    """The "Public profile" answer the server does not have yet for `api`'s account, or None."""
    return profile_choice.pending(config().get(profile_choice.KEY), api)


def _keep_profile_choice(api, kept):
    """Replaces `api`'s account's kept answer with the record `kept`, or forgets it if None."""
    save_config({profile_choice.KEY: profile_choice.replace(config().get(profile_choice.KEY), api, kept)})


def _ask_profile_retry(api):
    """Confirm the same choice for the same session, even if the dialog outlives it."""
    profile = _profile_choice(api)
    if profile is not None and ui.ask_profile_retry(mw, profile):
        if home.account(client()) == home.account(api) and _profile_choice(api) is profile:
            _send_profile_choice(_Retry.ASK)


def _send_profile_choice(retry):
    """Sends the kept "Public profile" answer and forgets it once the server has it."""
    api = client()
    profile = _profile_choice(api)
    # A later choice on another device may have made this profile private.
    if profile is profile_choice.Profile.PUBLIC and retry is not _Retry.ASK:
        return
    account = _account_id(api)
    if profile is None or state["visibility"].waiting(account, visibility.Kind.AUTOMATIC):
        return
    prefs = mw.pm.profile

    def done(future):
        show_result = (
            retry is _Retry.ASK and prefs is not None and mw.pm.profile is prefs
            and home.account(client()) == home.account(api)
        )
        try:
            future.result()
        except visibility.Replaced:
            # The player chose again under Friends before this was sent.
            return
        except Exception as error:
            print("ankiquest public profile:", error)
            if show_result and _profile_choice(api) is profile:
                _ask_profile_retry(api)
            return

        # Forget it only if it is still this account's answer.
        if _profile_choice(api) is profile:
            _keep_profile_choice(api, None)
        if show_result:
            tooltip(tr("Profile choice saved."))

    state["visibility"].add(account, visibility.Kind.AUTOMATIC, lambda: profile_choice.send(api, profile), done)


def change_visibility(api, work, done):
    """Runs the player's visibility change from Friends after `api`'s account's earlier writes.

    The choice replaces that account's kept sign-up answer, which is then not sent again.
    """
    if _profile_choice(api) is not None:
        _keep_profile_choice(api, None)
    state["visibility"].add(_account_id(api), visibility.Kind.MANUAL, work, done)


def _account_id(api):
    """The (server address, username) of a configured client, else None."""
    return (api.base, api.user) if api.configured else None


def _adopt_username(api, name):
    """Same token, new owner path. Preserve the review cursor and private settings."""
    current = client()
    if (api.base, api.user, api.token) != (current.base, current.user, current.token) or name == api.name:
        return
    kept = config()
    values = {key: address.rename(kept[key], api.base, api.name, name) for key in home.ACCOUNT_CONFIG if kept.get(key)}
    _save_account_config(dict(values, user=name), renamed=True)
    refresh_shared_decks()
    poll(quiet=True)
    redraw()


def _save_account_config(values, *, renamed=False):
    """Keep upload progress with its account; discard data shown for the old connection."""
    old = client()
    settings = dict(config(), **values)
    new = Client(settings.get("url", ""), settings.get("user", ""), settings.get("token", ""))
    changed = (old.base, old.user, old.token) != (new.base, new.user, new.token)
    profile = mw.pm.profile
    checkpoint = _upload_prefs(old) if changed and old.configured and profile is not None else None
    if changed and old.configured and profile is not None:
        delivery._record(profile, old)
    save_config(values)
    if not changed:
        return

    # Private synced settings stay with their account; a new token for the same one keeps them.
    # Signing in offers what was made while signed out once the account's settings synced.
    if renamed and profile is not None:
        address.rename_profile(profile, old.base, old.user, new.user)
    if not renamed and (old.base, old.user) != (new.base, new.user):
        _write_config(settings_sync.switch_account(config(), _account_id(old), _account_id(new)))
    offer = _CountdownOffer.AFTER_SYNC if new.configured else _CountdownOffer.NONE

    # Retain the review watermark and undo history for a return to this account.
    if checkpoint is not None:
        checkpoint.pop("shared", None)
        checkpoint.pop("last_upload", None)
    if profile is not None:
        for key in (ORDER_KEY, ORDER_WEEK_KEY, INBOX_KEY, STREAK_DAY_KEY, copies_ui.SEEN_KEY):
            profile.pop(key, None)
    state.update(
        upload=None, polling=None, poll_failure=None, reauth=None, profile=None, place=None, inbox=[], activity=None,
        companion="aki", companion_account=None, countdown_offer=offer,
    )
    _moments._clear()
    _delivery._clear()
    home.clear_account()
    preview.clear_account()
    copies_ui.clear_account()
    inbox_ui.clear_account()
    web.clear_account()
    sync_settings()


def _welcome():
    """Profile open: Aki's greeting once per computer, else one sign-in offer for this profile
    and the optimize reminder, once no dialog of Anki's or review is in front."""
    profile = mw.pm.profile
    if profile is None:
        return
    current = state["welcome"]
    if current is not None and current.profile is profile:
        return
    _end_welcome()
    waiting = _WelcomeWait(profile)
    state["welcome"] = waiting
    QTimer.singleShot(0, lambda: _try_welcome(waiting))


def _try_welcome(waiting):
    # A closed or replaced profile, or an offer already made, ends the wait.
    if state["welcome"] is not waiting or mw.pm.profile is not waiting.profile:
        return

    if waiting.dialog is not None:
        return

    # A review resumes it from on_state_change when it ends; Anki's dialogs have no
    # closing hook, so check again shortly.
    if mw.state == "review":
        return
    if QApplication.activeModalWidget() is not None:
        QTimer.singleShot(WELCOME_RETRY_MS, lambda: _try_welcome(waiting))
        return

    # Resume only on a fresh turn of the event loop, after Qt retires the previous modal.
    def resume():
        waiting.dialog = None
        QTimer.singleShot(0, lambda: _try_welcome(waiting))

    def greeted(choice):
        if state["welcome"] is not waiting:
            return
        if choice is greeting.Choice.SIGN_IN and mw.pm.profile is waiting.profile:
            waiting.sign_in = True
            resume()
        else:
            waiting.dialog = None
            _end_welcome()

    def signed_in(answer):
        if state["welcome"] is not waiting:
            return
        waiting.dialog = None
        try:
            if answer and mw.pm.profile is waiting.profile:
                _finish_sign_in(answer)
        finally:
            if state["welcome"] is waiting:
                if waiting.held:
                    _end_welcome()
                else:
                    waiting.reminder = True
                    resume()

    profile = waiting.profile
    settings = config()
    if waiting.sign_in:
        if client().configured:
            _end_welcome()
        else:
            waiting.dialog = ask_account(settings.get("url", ""), on_done=signed_in)
    elif greeting.state(mw.pm.meta) is greeting.State.PENDING:
        # Remember before showing, even if the player switches profiles with Aki open.
        greeting.remember(mw.pm.meta, greeting.State.SHOWN)
        account = greeting.Account.SIGNED_IN if client().configured else greeting.Account.SIGNED_OUT
        if account is greeting.Account.SIGNED_OUT:
            profile[SIGN_IN_OFFER_KEY] = True
        _moments._hold()
        waiting.held = True
        waiting.dialog = greeting.ask(mw, account, greeted)
    elif not waiting.reminder and not profile.get(SIGN_IN_OFFER_KEY) and not settings.get("user"):
        profile[SIGN_IN_OFFER_KEY] = True
        waiting.dialog = ask_account(settings.get("url", ""), dismiss=tr("Not now"), on_done=signed_in)
    else:
        _end_welcome()
        optimize_reminder_ui.offer(mw, settings, save_config)


def _end_welcome():
    """Invalidate callbacks before rejecting a dialog, which emits finished immediately."""
    waiting = state["welcome"]
    state["welcome"] = None
    if waiting is not None:
        if waiting.dialog is not None:
            waiting.dialog.reject()
        if waiting.held:
            _moments._release()


def save_mood_debug(values):
    """Writes the debug override and its day limits into this add-on's config only
    (mood_debug): nothing of it is synced or sent to the server."""
    save_config(values)


def open_mood_debug():
    """The hidden debug menu for today's mood and pose (mood_debug_ui), opened from the
    version label. Saving redraws so the Today panel, its flame and the companion follow."""
    if mood_debug_ui.dialog(mw, config(), save_mood_debug) is not None:
        state["profile"] = None
        refresh(False)
        poll(quiet=True)
        redraw()


def open_settings():
    original = client()
    target = UploadTarget(mw.col, mw.pm.profile, (original.base, original.user, original.token))
    values = ui.settings_dialog(
        mw, config(), test_connection, upload_everything, state["companion"], ask_account,
        extra=settings_sections, on_manage=_manage_account,
        on_decks=open_deck_notifications, on_privacy=_open_privacy, on_countdowns=open_countdowns,
        on_two_factor=_open_two_factor,
        on_debug=open_mood_debug,
        donation_choices=donation.Choices(target.collection, original, lambda: target.current(client())),
        donation_run=mw.taskman.run_in_background if "donations" in (home.known_features(original) or ()) else None,
    )
    if values is None:
        return
    current = client()
    if (original.base, original.user, original.token) != (current.base, current.user, current.token):
        return  # A rename on another device invalidated this form.
    if values.get("update_channel") != config().get("update_channel", "stable"):
        mw.pm.profile[UPDATE_CHECK_KEY] = 0
    _save_account_config(values)
    state["profile"] = None
    state["place"] = None
    state["companion"], state["companion_account"] = "aki", None
    refresh_shared_decks()
    poll(quiet=True)
    home.sync_goal()
    redraw()
    tooltip(tr("AnkiQuest settings saved."))


def open_countdowns():
    """The countdown list. Each change is saved at once and synced like the other settings."""
    if mw.col is None:
        return
    items = countdowns.events(config().get(countdowns.CONFIG_KEY))
    names = sorted(deck.name for deck in mw.col.decks.all_names_and_ids(include_filtered=False))
    today = countdowns.anki_today(datetime.now(), home._day_start_hour())

    def save(value):
        save_config({countdowns.CONFIG_KEY: value})
        redraw()

    countdowns_ui.CountdownsDialog(mw, items, names, today, save).exec()


def _manage_account(base=None):
    if base is None:
        api = client()
        if not api.configured:
            return
        base = api.base
    _open_site_page(base, "/settings")


def _open_two_factor(base):
    """Two-factor authentication is set up on the website, in its own Settings card."""
    _open_site_page(base, "/settings#two-factor")


def _open_privacy():
    _open_site_page(client().base or DEFAULT_SERVER, "/privacy")


def _open_site_page(base, path):
    try:
        server = urlsplit(base)
    except ValueError:
        return
    if server.scheme in ("https", "http") and server.hostname and server.username is None and not (server.query or server.fragment):
        openLink(web.page_url(base, path))


def settings_sections(dialog, groups):
    """Load account choices into their groups and return their Save callbacks."""
    api = client()
    target = UploadTarget(mw.col, mw.pm.profile, (api.base, api.user, api.token))

    def changed():
        # A poll started before Save must not overwrite the newly saved companion.
        if not target.current(client()):
            return
        state["polling"] = None
        poll(quiet=True)

    reports_ui.settings(dialog, groups["account"], api, lambda: target.current(client()), mw.taskman.run_in_background)

    if api.configured and "username_change" in (home.known_features(api) or ()):
        def changed_username(name):
            if target.current(client()):
                _adopt_username(api, name)
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

        ui.username_section(dialog, groups["account"], mw.taskman, api, lambda: target.current(client()), changed_username, openLink)

    if api.configured and "display_name" in (home.known_features(api) or ()):
        def renamed(display):
            if not target.current(client()):
                return
            profile = state["profile"]
            if isinstance(profile, dict) and profile.get("user") == api.name:
                profile["display"] = display
            changed()
            redraw()

        ui.display_name_section(dialog, groups["account"], mw.taskman, api, lambda: target.current(client()), renamed)

    finishes = [found for found in (
        preferences.section(
            dialog, groups, mw, api, upload_status=_upload_status(api), on_saved=changed,
            on_companion=lambda: open_companion(dialog),
        ),
        sharing.section(groups["sharing"], mw, api),
    ) if found]
    if not finishes:
        return None
    return lambda: [finish() for finish in finishes]


def test_connection(values):
    api = Client(values["url"], values["user"], values["token"], anki.lang.current_lang)
    if not api.configured:
        tooltip(tr("Sign in first."))
        return

    def done(future):
        try:
            profile = future.result()
        except Exception as e:
            failed("AnkiQuest: %s", e)
            return
        tooltip(tr("Connected as %s, level %d.") % (values["user"], profile.get("level", 1)))

    mw.taskman.run_in_background(api.profile, done)


def upload_everything():
    _request_upload(Refresh(False, UploadMode.HISTORY))


def open_deck_notifications():
    api = client()
    if mw.col is None or not api.configured:
        tooltip(tr("Sign in to AnkiQuest first."))
        return
    col = mw.col
    target = UploadTarget(col, mw.pm.profile, (api.base, api.user, api.token))
    rollover = int(col.get_config("rollover", 4))

    def work():
        clock_offset = offset_west_min()
        catalog = deck_snapshots(col, int(time.time() * 1000), clock_offset, rollover)
        api.upload([], rollover, True, decks=catalog, clock_offset=clock_offset, catalog=True)
        return api.deck_settings()

    def done(future):
        if not target.current(client()):
            return
        try:
            settings = future.result()
        except Exception as e:
            failed(tr("AnkiQuest: could not load your decks (%s)"), e)
            return
        choice = ui.deck_dialog(mw, settings, state["companion"])
        if choice is None or not target.current(client()):
            return
        shared, unshared, recipients, nudges, celebrations = choice
        if shared and not recipients:
            tooltip(tr("Pick at least one person to notify, or share no decks."))
            return
        save_deck_choice(api, shared, unshared, recipients, nudges, celebrations)

    mw.taskman.run_in_background(work, done, uses_collection=True)


def save_deck_choice(api, shared, unshared, recipients, nudges, celebrations=None):
    target = UploadTarget(mw.col, mw.pm.profile, (api.base, api.user, api.token))
    if not target.current(client()):
        return

    def work():
        api.save_deck_settings(shared, unshared, recipients, nudges, celebrations)
        return api.shared_decks()

    def done(future):
        if not target.current(client()):
            return
        try:
            decks = future.result()
            _upload_prefs(api)["shared"] = decks
        except Exception as e:
            failed(tr("AnkiQuest: could not save your decks (%s)"), e)
            return
        tooltip(plural("%d deck shared.", "%d decks shared.", len(shared)) % len(shared))

    mw.taskman.run_in_background(work, done)


def open_website():
    open_page(board.PAGES["profile"])


def on_operation(changes, handler):
    if handler is mw.reviewer:
        return
    if getattr(getattr(changes, "changes", changes), "study_queues", False):
        refresh(mw.state == "review")


def on_profile_open():
    state["poll_failure"] = None
    if state["timer"] is None:
        state["timer"] = mw.progress.timer(POLL_MS, poll, repeat=True, parent=mw)
    refresh_shared_decks()
    _request_upload(Refresh(False, UploadMode.PROFILE_OPEN))
    sync_settings()
    poll()
    maybe_check_updates()
    _welcome()
    _moments._transition(mw.state, None)


def _update_pending(quiet, channel, profile):
    offer = state["update_offer"]
    if offer is None:
        return False
    if isinstance(offer, _CheckingUpdate):
        # A manual check joins the same request, but needs to hear its result.
        if offer.profile is not profile or offer.channel != channel:
            return False
        if not quiet:
            offer.quiet = False
        return True
    if not quiet:
        if isinstance(offer, _AskingUpdate):
            offer.box.show()
            offer.box.raise_()
            offer.box.activateWindow()
        else:
            tooltip(tr("Downloading the AnkiQuest update…"))
    return True


def check_updates(quiet=True):
    # Builds without --updates github (AnkiWeb, local copies) never look for updates.
    if updates.SOURCE is not updates.UpdateSource.GITHUB:
        return
    channel = config().get("update_channel", "stable")
    profile = mw.pm.profile
    if profile is None:
        return
    # A manual check joins a lookup, brings an open offer forward or reports the download.
    if _update_pending(quiet, channel, profile):
        return
    # The packager writes version.json next to build.json, so a GitHub build always has one.
    current = updates.installed(ADDON_DIR)
    if current is None:
        return

    from anki.utils import int_version

    point = int_version()
    checking = state["update_offer"] = _CheckingUpdate(profile, channel, quiet)

    def done(future):
        if state["update_offer"] is not checking:
            return
        state["update_offer"] = None
        if mw.pm.profile is not profile or config().get("update_channel", "stable") != channel:
            return
        try:
            candidate = future.result()
        except Exception as e:
            if not checking.quiet:
                failed(tr("AnkiQuest: could not check for updates (%s)"), e)
            return
        if not updates.newer(candidate, current):
            if not checking.quiet:
                tooltip(tr("AnkiQuest is up to date (%s).") % updates.label(current))
            return
        if updates.refused(profile, candidate, point):
            # A remembered refusal keeps quiet checks silent, but a manual check says
            # why nothing is offered instead of claiming to be up to date.
            if not checking.quiet:
                tooltip(tr("AnkiQuest: this update is incompatible with your Anki version. Your installed add-on was kept."))
            return
        offer_update(candidate, point)

    mw.taskman.run_in_background(lambda: updates.available(channel, point), done)


def maybe_check_updates():
    if updates.SOURCE is not updates.UpdateSource.GITHUB:
        return
    now_ms = int(time.time() * 1000)
    if not updates.due(mw.pm.profile.get(UPDATE_CHECK_KEY, 0), now_ms):
        return
    mw.pm.profile[UPDATE_CHECK_KEY] = now_ms
    check_updates(quiet=True)


def offer_update(candidate, point):
    from aqt.qt import QMessageBox, Qt

    profile = mw.pm.profile
    if profile is None or state["update_offer"] is not None:
        return
    buttons = QMessageBox.StandardButton
    message = tr("%s is available. Install it now? Anki needs a restart afterwards.") % updates.label(candidate)
    box = QMessageBox(QMessageBox.Icon.Question, "AnkiQuest", message, buttons.Yes | buttons.No, mw)
    box.setWindowModality(Qt.WindowModality.NonModal)
    box.setDefaultButton(buttons.Yes)
    asking = state["update_offer"] = _AskingUpdate(box)

    def finished(choice):
        box.deleteLater()
        if state["update_offer"] is asking:
            state["update_offer"] = None
            if choice == buttons.Yes and mw.pm.profile is profile:
                _download_update(candidate, point, profile)

    # A modeless question returns to Anki's existing event loop while profile work finishes.
    box.finished.connect(finished)
    box.show()


def _download_update(candidate, point, profile):
    download = state["update_offer"] = _DownloadingUpdate(tempfile.TemporaryDirectory(prefix="ankiquest-update-"))
    target = Path(download.folder.name) / "update.ankiaddon"

    def done(future):
        try:
            if state["update_offer"] is not download or mw.pm.profile is not profile:
                return
            path = future.result()
        except Exception as e:
            failed(tr("AnkiQuest: could not download the update (%s)"), e)
        else:
            install_update(path, candidate, point)
        finally:
            if state["update_offer"] is download:
                state["update_offer"] = None
            download.folder.cleanup()

    mw.taskman.run_in_background(lambda: updates.download(candidate, target), done)


def _close_profile_work():
    # Invalidate queued work before Anki closes or replaces its collection.
    state["upload"] = None
    offer, state["update_offer"] = state["update_offer"], None
    if isinstance(offer, _AskingUpdate):
        offer.box.reject()


def install_update(path, candidate, point):
    from aqt.addons import AddonMeta, InstallError
    from aqt.utils import show_info
    from zipfile import BadZipFile, ZipFile

    # Anki's installer replaces the files before reporting incompatibility.
    # Check its validated manifest first, while the working version is intact.
    try:
        with ZipFile(path) as archive:
            manifest = mw.addonManager.readManifestFile(archive)
    except (BadZipFile, OSError):
        manifest = {}
    if manifest and not AddonMeta.from_json_meta(manifest["package"], manifest).compatible():
        # Remember it, so the check stops offering this build until a newer one appears.
        updates.remember_refused(mw.pm.profile, candidate, point)
        tooltip(tr("AnkiQuest: this update is incompatible with your Anki version. Your installed add-on was kept."))
        return

    result = mw.addonManager.install(str(path))
    if isinstance(result, InstallError):
        tooltip(tr("AnkiQuest: the update could not be installed (%s)") % result.errmsg)
        return
    show_info(tr("AnkiQuest was updated. Restart Anki to use the new version."), parent=mw)


def on_answer(_reviewer, card, _ease):
    """Remembers the time zone the answer was made in, then uploads it."""
    try:
        _journal_answer(card)
    except Exception as e:
        print("ankiquest review offset:", e)
    refresh(True)


def _journal_answer(card):
    """Notes the answer in the profile at once, and finds its revlog row in the background:
    whether or not anything can upload, as a later upload stamps it."""
    prefs, col = mw.pm.profile, mw.col
    review_offsets.answered(prefs, card.id, getattr(card, "timer_started", None), int(time.time() * 1000))

    def done(future):
        try:
            review_offsets.settle(prefs, future.result())
        except Exception as e:
            print("ankiquest review offset:", e)

    # Only its done callback writes the profile, so the main thread stays the profile's only writer.
    mw.taskman.run_in_background(
        lambda: review_offsets.find(review_offsets.pending(prefs), col.db), done, uses_collection=True
    )


def on_sync():
    refresh_shared_decks()
    refresh(False, resync=True)
    poll()


def add_action(title, handler, shortcut=None):
    action = QAction(title, mw)
    action.triggered.connect(handler)
    if shortcut:
        action.setShortcut(QKeySequence(shortcut))
    _tools.addAction(action)
    return action


def _open_today():
    if not client().configured:
        open_account()
    elif mw.col is not None:
        mw.moveToState("deckBrowser")


# Keep one Tools entry; deck-copy counts update their action inside the same submenu.
_tools = QMenu("AnkiQuest", mw)
mw.form.menuTools.addAction(_tools.menuAction())
add_action(tr("Today"), _open_today)
add_action(tr("Inbox"), open_inbox, inbox_ui.SHORTCUT)
add_action(tr("Friends"), home._open_friends)
add_action(tr("Countdowns"), open_countdowns)
add_action(tr("Study companion"), lambda: open_companion())
copies_ui.setup(mw, lambda: client(), lambda: state["companion"], _tools)
add_action(tr("Website"), open_website, WEBSITE_SHORTCUT)
add_action(tr("Settings"), open_settings)
add_action(tr("Preset schedulers"), lambda: scheduler_info.show(mw, tr))
if updates.SOURCE is updates.UpdateSource.GITHUB:
    add_action(tr("Check for updates"), lambda: check_updates(quiet=False))
help_ui.setup(mw, _tools)


gui_hooks.reviewer_did_answer_card.append(on_answer)
gui_hooks.operation_did_execute.append(on_operation)
gui_hooks.state_did_change.append(on_state_change)
gui_hooks.sync_did_finish.append(on_sync)
gui_hooks.profile_did_open.append(on_profile_open)
gui_hooks.deck_browser_will_render_content.append(on_deck_browser)
gui_hooks.webview_did_receive_js_message.append(on_js_message)
gui_hooks.profile_will_close.append(inbox_ui.clear_account)
gui_hooks.profile_will_close.append(copies_ui.clear_account)
gui_hooks.profile_will_close.append(preview.clear_account)
gui_hooks.profile_will_close.append(web.clear_account)
gui_hooks.profile_will_close.append(lambda: _delivery._clear())
gui_hooks.profile_will_close.append(_end_welcome)
gui_hooks.profile_will_close.append(_close_profile_work)


def current_companion():
    api = client()
    return state["companion"] if state["companion_account"] == [api.base, api.user, api.token] else "aki"


def open_companion(parent=None):
    """The companion picker for the signed-in account."""
    api = client()
    if not api.configured:
        tooltip(tr("Sign in to AnkiQuest first."))
        return None
    account = [api.base, api.user, api.token]

    def saved(companion):
        _companion_saved(account, companion)

    motion = reveal_ui.motion(config())
    return companion_ui.open_picker(parent or mw, mw, api, client, current_companion(), saved, home.today_mood(), motion, home.mood_marker())


def choose_companion(api, companion, run):
    """Saves `companion` as `api`'s account's, as the unlock reveal's "Choose" asks. `run(work, done)`
    runs the save in the background only while that account and profile are still open."""
    if not api.configured:
        return
    account = [api.base, api.user, api.token]

    def done(future):
        try:
            future.result()
        except Exception as error:
            tooltip(tr("Could not save your study companion (%s).") % error)
            return
        _companion_saved(account, companion)

    run(lambda: api.set_companion(companion), done)


def _companion_saved(account, companion):
    # A save that finishes after an account change must not set the new account's companion.
    if [client().base, client().user, client().token] != account:
        return
    state["companion"], state["companion_account"] = companion, account
    state["polling"] = None
    poll(quiet=True)
    redraw()
    tooltip(tr("Study companion saved."))


def open_native_inbox():
    api = client()
    if not api.configured:
        tooltip(tr("Sign in to AnkiQuest first."))
        return
    dialog = inbox_ui.inbox_dialog(mw, api, current_companion(), client, mw.taskman.run_in_background, _open_inbox_path, on_replied)
    dialog.context._after_change = lambda: poll(quiet=True)


def _open_inbox_path(path):
    target = CHALLENGE_ROUTE.fullmatch(path)
    if target:
        home._open_friends(int(target.group(1)))
        return
    open_page(path)


def on_replied(notification):
    for entry in state["inbox"]:
        if entry.get("id") == notification:
            entry["replied"] = True
    redraw()


_moments = moments_ui._Presenter(sys.modules[__name__])
_delivery = delivery._Delivery(sys.modules[__name__])
copies_ui.state["delivery"] = _delivery
heatmap_ui.install(sys.modules[__name__])
home.install(sys.modules[__name__])
