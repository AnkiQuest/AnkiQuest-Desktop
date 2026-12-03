"""Connects the Today panel, deck list badges, the daily goal and session recaps to Anki."""

import time
import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import Enum, auto
from http import HTTPStatus
from html import escape

from aqt import gui_hooks, mw

from . import address, countdowns, day_verdict, deck_moments, deck_names, goal_ui, goals, heatmap_ui, mood_debug, moods, today
from .board import _day_label
from .client import Client, offset_west_min
from .deck_completion import deck_snapshots, study_day
from .language import plural, tr
from . import board_data, board_pictures, progress_ui

GOAL_KEY = "ankiquestDayGoal"
PLAN_KEY = "ankiquestServerGoal"
REACHED_KEY = "ankiquestGoalReported"
SETUP_SHOWN = "goal_setup_shown"
STREAK_MINUTES_KEY = "ankiquestStreakMinutes"
CELEBRATED_KEY = "ankiquestGoalCelebrated"
FREEZE_PICTURE_KEY = "ankiquestFreezePictureShown"
SESSION_KEY = "ankiquestLastStudySession"
BOARD_MS = 5 * 60 * 1000
BOARD_RETRY_MS = 30_000
BOARD_RETRY_CAP_MS = BOARD_MS
CACHE_MS = 2000
_RECAP_MS = 7 * 86_400_000


class _Visit(Enum):
    CLOSED = auto()
    OPEN = auto()


@dataclass(frozen=True)
class _FreezeVisit:
    owner: str
    end: int


local = {
    "addon": None,
    "board": None,
    "board_account": None,
    "board_request": None,
    "board_retry": None,
    "session": None,
    "timer": None,
    "days": None,
    "restarted": None,
    "requests": {},
    "goal_request": None,
    "goal_offer": None,
    "capabilities": None,
    "progress": None,
    "browser_buttons": set(),
    "board_window": None,
    "friends_window": None,
    "pictures": None,
    "today_visit": _Visit.CLOSED,
}


def now_ms():
    return int(time.time() * 1000)


def addon():
    return local["addon"]


def account(api):
    return [api.base, api.user, api.token]


@dataclass
class _Request:
    who: list
    manager: object
    profile: dict = field(init=False)

    def __post_init__(self):
        self.profile = self.manager.profile

    def active(self, api):
        # ProfileManager holds an ordinary Python reference. Workers only compare its
        # identity. They never enter the Anki window or read the profile's contents.
        return self.profile is not None and self.profile is self.manager.profile and self.who == account(api)

    def owns(self, api):
        return self.manager is mw.pm and self.active(api)


class _Job(Enum):
    REPORT = auto()
    CAPABILITIES = auto()
    MOVE = auto()
    RESTART = auto()
    SAVE_GOAL = auto()


def _begin_request(job, api):
    # Each slot belongs to one profile/account; old replies cannot release a new slot.
    request = _Request(account(api), mw.pm)
    pending = local["requests"].get(job)
    if not request.owns(addon().client()) or (pending is not None and pending.owns(api)):
        return None
    local["requests"][job] = request
    return request


def _run_request(job, request, api, work, done):
    # Account changes and profile close clear the slot before a queued worker can send.
    def run():
        if local["requests"].get(job) is request and request.active(api):
            return work()

    mw.taskman.run_in_background(run, done)


def _finish_request(job, request):
    if local["requests"].get(job) is not request:
        return False
    local["requests"].pop(job)
    return request.owns(addon().client())


class _OpenGoalOffer(Enum):
    CLOSE = auto()
    KEEP_ON_MOVE = auto()


def _clear_requests(offer=_OpenGoalOffer.CLOSE, *, previous=None, current=None):
    editing = local["requests"].get(_Job.SAVE_GOAL)
    local.update(requests={}, goal_request=None, restarted=None)
    if (offer is _OpenGoalOffer.KEEP_ON_MOVE and local["goal_offer"] is not None
            and editing is not None and editing.owns(previous)):
        # The open form's save callback holds this request. Keep its identity so it can
        # save the player's edits at the verified address. Queued work at the old address expires.
        editing.who = account(current)
        local["requests"][_Job.SAVE_GOAL] = editing
        return
    _close_goal_offer()


def _close_goal_offer():
    window, local["goal_offer"] = local["goal_offer"], None
    if window is not None:
        window.close()


class _GoalMode(Enum):
    SILENT = auto()
    OFFER_SETUP = auto()


class _GoalDialogMode(Enum):
    MANUAL = auto()
    FIRST_RUN = auto()


@dataclass
class _GoalRequest(_Request):
    mode: _GoalMode


@dataclass
class _BoardRetry:
    request: _Request
    at: int
    delay: int


@dataclass
class _BoardRequest(_Request):
    query: board_data._Query

    def owns(self, api):
        return super().owns(api) and self.query == board_data._chosen(self.profile, api)


class _BoardFetch(Enum):
    AUTOMATIC = auto()
    MANUAL = auto()


def companion():
    state, api = addon().state, addon().client()
    return state["companion"] if state["companion_account"] == account(api) else "aki"


def art_url(chosen_companion, mood):
    return _pose_url(moods.art(chosen_companion, mood))


def _pose_url(name):
    if name is None:
        return None
    return "/_addons/%s/art/%s.png" % (mw.addonManager.addonFromModule(__name__), name)


def _served_goal(profile):
    """Today's goal by the server's word: only a profile that still describes today says it is reached."""
    served = ((moods.current(profile, now_ms()) or {}).get("goal") or {}).get("reached")
    return moods.Goal.REACHED if served is True else moods.Goal.OPEN


def _debug():
    """The debug override and thresholds of this add-on's config (mood_debug): a local choice
    the server never sees."""
    config = addon().config()
    return (*mood_debug.Override.read(config), mood_debug.thresholds(config))


def today_mood():
    """Today's streak mood and streak, by the one rule (moods.today_mood). The goal is the
    server's word; the Today panel also counts reviews it has not uploaded yet. The hidden
    debug menu (mood_debug) can force the mood."""
    profile = addon().state["profile"]
    view = _profile_for_display(profile)
    kind, value, limits = _debug()
    shown = mood_debug.mood(moods.today_mood(view, _served_goal(profile), limits, now_ms=now_ms()), kind, value)
    return shown, int((view or {}).get("streak") or 0)


def mood_marker():
    """The line marking the debug override on the surfaces it changes; None without one."""
    return mood_debug.marker(_debug()[0])


def pose_url(chosen_companion):
    """The companion's pose for today's streak."""
    kind, value, _limits = _debug()
    return _pose_url(mood_debug.pose(chosen_companion, *today_mood(), kind, value))


def streak_flame(view):
    """The flame beside the streak length of a displayed profile, with the server's goal, for
    when the collection cannot be read; the Today panel's comes with today_view."""
    kind, value, limits = _debug()
    shown = mood_debug.mood(
        moods.today_mood(view, _served_goal(addon().state["profile"]), limits, now_ms=now_ms()), kind, value,
    )
    return moods.flame(shown)


def days_for(deck_browser=None):
    """The deck tree and each deck's daily state, read once per deck list render."""
    tree = getattr(deck_browser, "_dueTree", None) if deck_browser is not None else None
    cached = local["days"]
    if cached and tree is not None and cached[0] is tree and now_ms() - cached[1] < CACHE_MS:
        return tree, cached[2]
    col = mw.col
    tree = tree or col.sched.deck_due_tree()
    moment = now_ms()
    rollover = int(col.get_config("rollover", 4))
    snapshots = deck_snapshots(col, moment, offset_west_min(), rollover, tree=tree)
    days = today.load_days(col, moment, tree, snapshots)
    local["days"] = (tree, moment, days)
    return tree, days


def server_day():
    """Today as the server counts Anki days: days since the epoch, starting at the rollover hour."""
    rollover = int(mw.col.get_config("rollover", 4)) if mw.col is not None else 4
    return study_day(now_ms(), offset_west_min(), rollover)


def owner(api):
    return [api.base, api.user]


def current_plan(day):
    """The server's goal: from the latest profile, else as last remembered for this account."""
    api = addon().client()
    view = (moods.current(addon().state["profile"], now_ms()) or {}).get("goal")
    found, record = goals.remembered_plan(view, mw.pm.profile.get(PLAN_KEY), owner(api), day)
    if record is not None:
        mw.pm.profile[PLAN_KEY] = record
    return found


def remember_plan(answer):
    """Keeps a `/api/goal` answer, and puts it in the profile so the panel shows it before the next poll."""
    api = addon().client()
    found, record = goals.remembered_plan(answer, mw.pm.profile.get(PLAN_KEY), owner(api), server_day())
    if record is None:
        return found
    mw.pm.profile[PLAN_KEY] = record
    profile = addon().state["profile"]
    if isinstance(profile, dict):
        profile["goal"] = {"mode": found.mode, "value": found.value, "since": found.since, "progress": None, "reached": False}
    return found


def goal_status(tree=None):
    """Today's goal status; the first reading each day fixes the goal."""
    api = addon().client()
    minutes, kept = goals.remembered_streak_minutes(
        addon().state["profile"], mw.pm.profile.get(STREAK_MINUTES_KEY), owner(api),
    )
    mw.pm.profile[STREAK_MINUTES_KEY] = kept
    day = server_day()
    found = current_plan(day)
    load = goals.load(mw.col, tree)
    moment = now_ms()
    profile = moods.current(addon().state["profile"], moment)
    verdict = day_verdict.verdict(profile, day_verdict.unsent(mw.col, profile), moment) if profile else None
    status, record, restart = goals.status(
        load, found, day, mw.pm.profile.get(GOAL_KEY), minutes, profile, verdict,
    )
    mw.pm.profile[GOAL_KEY] = record
    if restart:
        restart_plan(api, found, day)
    report_reached(api, status, day)
    return status


def restart_plan(api, found, day):
    """The backlog plan ran out: it starts again from today, once."""
    previous = local["restarted"]
    if not api.configured or (previous is not None and previous[0].owns(api) and previous[1] == day):
        return
    request = _begin_request(_Job.RESTART, api)
    if request is None:
        return
    local["restarted"] = (request, day)

    def done(future):
        if not _finish_request(_Job.RESTART, request):
            return
        try:
            answer = future.result()
        except Exception as e:
            print("ankiquest goal restart:", e)
            return
        remember_plan(answer)

    _run_request(_Job.RESTART, request, api, lambda: goals.put(api, goals.BACKLOG, found.value, restart=True), done)


def report_reached(api, status, day):
    """Tells the server, once a day, that a backlog goal is reached; it judges the other goals itself."""
    if not api.configured or mw.pm.profile is None:
        return
    if not goals.to_report(status, owner(api), day, mw.pm.profile.get(REACHED_KEY)):
        return
    request = _begin_request(_Job.REPORT, api)
    if request is None:
        return

    def done(future):
        if not _finish_request(_Job.REPORT, request):
            return
        try:
            future.result()
        except Exception as e:
            if getattr(e, "status", None) != HTTPStatus.CONFLICT:
                print("ankiquest goal reached:", e)
                return
        mw.pm.profile[REACHED_KEY] = {"account": owner(api), "day": day}

    _run_request(_Job.REPORT, request, api, lambda: goals.report_reached(api, day), done)


def sync_goal(prompt=False):
    """Reads the server's goal, moves an older add-on's local goal there if none was chosen yet,
    and with `prompt` asks for a goal once per account while none is chosen."""
    api = addon().client()
    if not api.configured or mw.pm.profile is None:
        return
    # An explicit setup joins a silent read for the same profile.
    mode = _GoalMode.OFFER_SETUP if prompt else _GoalMode.SILENT
    pending = local["goal_request"]
    if pending is not None and pending.owns(api):
        if mode is _GoalMode.OFFER_SETUP:
            pending.mode = mode
        return
    request = _GoalRequest(account(api), mw.pm, mode)
    local["goal_request"] = request
    legacy = goals.legacy_goal(addon().config())

    def active():
        return local["goal_request"] is request and request.active(api)

    def work():
        if not active():
            return None
        answer = goals.fetch(api)
        if legacy and not answer.get("chosen") and active():
            answer = goals.put(api, legacy["mode"], legacy.get("value"))
        return answer

    def done(future):
        if local["goal_request"] is not request:
            return
        local["goal_request"] = None
        if not request.owns(addon().client()):
            return
        try:
            answer = future.result()
        except Exception as e:
            print("ankiquest goal:", e)
            return
        if answer is None:
            return
        addon().drop_config(goals.LEGACY_KEYS)
        remember_plan(answer)
        addon().redraw()
        if request.mode is _GoalMode.OFFER_SETUP:
            setup_prompt(api, answer)

    mw.taskman.run_in_background(work, done)


def setup_prompt(api, answer):
    """Opens the goal dialog once per account while the player has not chosen a goal.
    Closing it without saving counts as shown."""
    if not isinstance(answer, dict) or answer.get("chosen"):
        return
    key = "%s %s" % (api.base, api.name)
    shown = list(addon().config().get(SETUP_SHOWN) or [])
    if key in shown:
        return
    addon().save_config({SETUP_SHOWN: shown + [key]})
    open_goal_dialog(_GoalDialogMode.FIRST_RUN)


def collection_forecast():
    if mw.col is None:
        return None
    try:
        return goals.forecast(mw.col)
    except Exception as e:
        print("ankiquest goal forecast:", e)
        return None


def open_goal_dialog(mode=_GoalDialogMode.MANUAL):
    """The daily goal dialog, saved to the server."""
    api = addon().client()
    if not api.configured:
        addon().tooltip(tr("Set the server, player and token in AnkiQuest settings first."))
        return
    pending = local["requests"].get(_Job.SAVE_GOAL)
    window = local["goal_offer"]
    if window is not None and pending is not None and pending.owns(api):
        if mode is _GoalDialogMode.MANUAL:
            window.show()
            window.raise_()
            window.activateWindow()
        return
    request = _begin_request(_Job.SAVE_GOAL, api)
    if request is None:
        return

    _close_goal_offer()
    window = None

    def answered(answer):
        if local["goal_offer"] is window:
            local["goal_offer"] = None
        target = addon().client()
        if answer is None or local["requests"].get(_Job.SAVE_GOAL) is not request or not request.owns(target):
            _finish_request(_Job.SAVE_GOAL, request)
            return
        chosen_mode, value = answer
        _run_request(_Job.SAVE_GOAL, request, target, lambda: goals.put(target, chosen_mode, value), done)

    def done(future):
        if not _finish_request(_Job.SAVE_GOAL, request):
            return
        try:
            saved = future.result()
        except Exception as e:
            addon().failed(tr("Could not save your daily goal (%s)."), e)
            return
        remember_plan(saved)
        addon().redraw()
        addon().tooltip(tr("Daily goal saved."))

    chosen, forecast = current_plan(server_day()), collection_forecast()
    if mode is _GoalDialogMode.FIRST_RUN:
        window = local["goal_offer"] = goal_ui.goal_offer(mw, chosen, forecast, answered)
        window.show()
    else:
        answered(goal_ui.goal_dialog(mw, chosen, forecast))


def goal_view(status):
    view = {
        "minimum": goals.minimum_text(status, tr), "minimum_meter": None, "daily": None, "backlog": None,
        "action": tr("Set a daily goal") if status.goal is None else tr("Change goal"),
    }
    if status.streak_minutes > 0 and not status.minimum_done:
        view["minimum_meter"] = (status.minimum_minutes, status.streak_minutes)
    if status.goal is None:
        return view
    if status.goal_done:
        view["daily"] = tr("Daily goal reached! 🎉")
    else:
        view["daily"] = tr("Daily goal: %s") % goals.progress_text(status, tr)
    view["daily_meter"] = (status.progress, status.goal.target)
    view["backlog"] = goals.backlog_text(status, tr)
    return view


def focus_view(day):
    if day is None:
        return None
    return {
        "id": day.id, "name": day.name, "review": day.review, "learning": day.learning, "new": day.new,
        "status": day.status, "label": today.label(day, tr), "ready": day.ready_count,
    }


def _day_start_hour():
    # Anki's "next day starts at" hour; 4 is Anki's default.
    hour = mw.col.get_config("rollover", 4)
    return hour if type(hour) is int and 0 <= hour <= 23 else 4


def _cards_left(deck, left):
    """Cards `deck` still has before an event `left` days away, or None without such a deck."""
    if not deck or left < 1 or mw.col.decks.by_name(deck) is None:
        return None
    return len(mw.col.find_cards(countdowns.search(deck, left)))


def countdown_view():
    """The nearest countdown for Today: its line and pace line, or None."""
    items = countdowns.events(addon().config().get(countdowns.CONFIG_KEY))
    today_date = countdowns.anki_today(datetime.now(), _day_start_hour())
    event = countdowns.nearest(items, today_date)
    if event is None:
        return None
    found = countdowns.days(today_date, countdowns.parse_date(event.date))
    pace = countdowns.pace(found.days, _cards_left(event.deck, found.days))
    label = deck_names._name(event.deck) or event.deck if event.deck else None
    return {
        "headline": countdowns.headline(event, found, tr),
        "pace": countdowns.pace_text(pace, label, plural, tr),
    }


def board_view(api, profile=None):
    query = board_data._chosen(mw.pm.profile, api)
    if local["board_account"] != account(api) or local["board"] is not None and local["board"].query != query:
        local["board"] = None
    if local["board"] is None:
        refresh_board()
    if local["board"] is None:
        retry = local["board_retry"]
        return {"retry": True} if retry is not None and retry.request.owns(api) else None
    board = local["board"]
    chosen = board.query.period
    rows = []
    pictures = _pictures()
    moment = now_ms()
    for place, entry, mine in board_data._top(board, api.name):
        entry = dict(entry, counting=board_data._counting(board, entry, moment))
        if mine:
            entry = dict(entry, day=profile or {"_day_status": "unknown"})
            if chosen == "day" and entry["day"].get("_day_status") == "unknown":
                entry["xp"] = None
        entry["avatar"] = pictures._get(entry.get("user"))
        rows.append((place, entry, mine))
    pictures._load([row[1]["user"] for row in rows], addon().redraw)
    return {"period": chosen, "scope": board.query.scope, "scopes": board.scopes, "rows": rows, "locked": board.locked}


def _pictures():
    pictures = local["pictures"]
    if pictures is None or not pictures._owns():
        pictures = local["pictures"] = board_pictures._Pictures(addon())
    return pictures


def _choose_board(query):
    board_data._remember(mw.pm.profile, addon().client(), query)
    refresh_board(_BoardFetch.MANUAL)
    addon().redraw()


def _profile_for_display(profile, now=None):
    moment = now_ms() if now is None else now
    try:
        found = day_verdict.verdict(profile, day_verdict.unsent(mw.col, profile), moment)
    except Exception as error:
        print("ankiquest day verdict:", error)
        found = None
    return day_verdict._for_display(profile, found)


def last_session(api):
    stored = mw.pm.profile.get(SESSION_KEY)
    if not isinstance(stored, dict) or stored.get("account") != [api.base, api.user]:
        return None
    return today.session_text(stored, tr)


def _session_day(summary):
    """The session's day, judged by the server; never infer a past verdict from its minutes."""
    profile = addon().state["profile"] or {}
    starts = (profile.get("today") or {}).get("starts_at")
    ends, finished = profile.get("day_ends_at"), summary.get("finished_at", 0)
    if starts is not None and ends and starts <= finished < ends:
        view = _profile_for_display(profile)
        state = view["_day_status"]
        label = _day_label(view, tr)
        if state == "pending":
            state = "short" if view["today"].get("reviews", 0) else "none"
            label = heatmap_ui._state_label(state, tr)
        return {"state": state, "label": label}
    cell = next((cell for cell in profile.get("heatmap", []) if cell.get("date") == summary.get("day")), {})
    state = cell.get("state", "unknown")
    return {"state": state, "label": heatmap_ui._state_label(state, tr)}


def _streak_title(summary):
    counted = _session_day(summary)["state"] in ("met", day_verdict.UNVERIFIED)
    return tr("Streak secured! 🔥") if counted else tr("Streak minimum reached — syncing")


def today_view(deck_browser, chosen_companion):
    """What board.html needs for the Today panel, or None when the collection cannot be read."""
    try:
        tree, days = days_for(deck_browser)
        focus = today.focus(days, mw.col.decks.get_current_id())
        status = goal_status(tree)
    except Exception as e:
        print("ankiquest today:", e)
        return None
    api = addon().client()
    profile = day_verdict._for_display(addon().state["profile"], status.verdict)
    goal = moods.Goal.REACHED if status.goal_done else moods.Goal.OPEN
    streak = int((profile or {}).get("streak") or 0)

    # One streak mood picks the pose and, before the decks do, the line (as Android's Home card).
    # The hidden debug menu (mood_debug) can force it; the marker says so on the panel.
    kind, value, limits = _debug()
    now = now_ms()
    streak_mood = mood_debug.mood(moods.today_mood(profile, goal, limits, now_ms=now), kind, value)
    pose = mood_debug.pose(chosen_companion, streak_mood, streak, kind, value)
    if kind is mood_debug.Override.AUTO:
        pose = _opening_picture(api, profile, chosen_companion, now) or pose
    mood = moods.mood(streak_mood, [day.due for day in days], focus.due if focus else 0, profile, now)
    line, values = moods.message(chosen_companion, mood, streak)
    session = last_session(api)
    return {
        "profile": profile,
        "art": _pose_url(pose),
        # The flame follows the shown mood, so a forced mood carries its flame with it.
        "flame": moods.flame(streak_mood),
        "mood": (tr(line) % values if line and chosen_companion != "none" else None),
        "winner": art_url(chosen_companion, moods.WINNER),
        "focus": focus_view(focus),
        "goal": goal_view(status),
        "board": board_view(api, profile),
        "session": session,
        "session_day": _session_day(mw.pm.profile[SESSION_KEY]) if session else None,
        "moments": addon()._moments._count(),
        "weekly": _weekly_recap(),
        "countdown": _countdown_or_none(),
        "password": addon().state.get("password_prompt") == account(api),
    }


def _opening_picture(api, profile, companion, now):
    """The picture already selected for this visit. Rendering cannot record a visit."""
    visit = local["today_visit"]
    day = moods.current(profile, now)
    end = (day or {}).get("day_ends_at") or 0
    if end <= now or visit != _FreezeVisit(json.dumps(owner(api)), end):
        return None
    return moods.forced_pose(companion, moods.FREEZE_USED)


def update_today_visit():
    """Select the first picture at entry or when the profile arrives during an open visit."""
    visit = local["today_visit"]
    prefs = mw.pm.profile
    if visit is _Visit.CLOSED or prefs is None:
        return
    api = addon().client()
    state = addon().state
    now = now_ms()
    day = moods.current(state["profile"], now)
    end = (day or {}).get("day_ends_at") or 0
    chosen = companion()
    if (not api.configured or state["reauth"] == account(api) or end <= now
            or chosen == moods.NONE or _debug()[0] is not mood_debug.Override.AUTO):
        return
    key = json.dumps(owner(api))
    opening = _FreezeVisit(key, end)
    if visit == opening:
        return
    local["today_visit"] = _Visit.OPEN
    shown = prefs.get(FREEZE_PICTURE_KEY, {})
    if moods.freeze_picture(chosen, moods.frozen_run(day.get("heatmap")), end, shown.get(key, 0)):
        prefs[FREEZE_PICTURE_KEY] = {**shown, key: end}
        local["today_visit"] = opening


def _close_today_visit():
    local["today_visit"] = _Visit.CLOSED


def _open_today_visit():
    local["today_visit"] = _Visit.OPEN
    update_today_visit()


def _on_visit_change(new_state, old_state):
    # The deck browser renders during the transition, before state_did_change.
    if new_state != "deckBrowser":
        _close_today_visit()
    elif old_state != "deckBrowser":
        _open_today_visit()


def _countdown_or_none():
    # A broken countdown never hides the rest of Today.
    try:
        return countdown_view()
    except Exception as e:
        print("ankiquest countdown:", e)
        return None


def _weekly_recap():
    # A recap stays on Today until the next weekly recap is due.
    now = now_ms()
    entries = [entry for entry in addon().state["inbox"]
               if entry.get("kind") == "reminder_weekly_recap" and not entry.get("sender")
               and 0 <= now - int(entry.get("created_at", 0)) * 1000 < _RECAP_MS]
    return max(entries, key=lambda entry: entry["created_at"], default=None)


def _toolbar_values():
    if mw.col is None or not addon().client().configured:
        return "AnkiQuest", tr("Sign in to AnkiQuest")
    profile = _profile_for_display(addon().state["profile"]) or {}
    status = profile.get("_day_status", "unknown")
    # An unverified day counts too; the Today panel says its time is not known.
    label = tr({"met": "Secured", day_verdict.UNVERIFIED: "Secured", "syncing": "Syncing", "protected": "Protected",
                "pending": "Not yet"}.get(status, "Streak unknown"))
    streak = profile.get("streak")
    return "AnkiQuest · " + ("%d · " % streak if streak is not None else "") + label, tr("Open Today")


def _open_today():
    if not addon().client().configured:
        addon().open_account()
    elif mw.col is not None:
        mw.moveToState("deckBrowser")
        for name in ("show", "raise_", "activateWindow"):
            action = getattr(mw, name, None)
            if action is not None:
                action()


def _toolbar_links(links, toolbar):
    label, tip = _toolbar_values()
    links.append(toolbar.create_link("ankiquest-today", escape(label, quote=True), _open_today,
                                     tip=escape(tip, quote=True), id="ankiquest-today"))


def _refresh_toolbar(toolbar=None):
    toolbar = toolbar or getattr(mw, "toolbar", None)
    if toolbar is None and not local["browser_buttons"]:
        return
    label, tip = _toolbar_values()
    for button in local["browser_buttons"]:
        button.setText(label)
        button.setToolTip(tip)
    if toolbar is None:
        return
    toolbar.web.eval("(function(){var aq=document.getElementById('ankiquest-today');if(aq){aq.textContent=%s;aq.title=%s;aq.setAttribute('aria-label',%s);}})();" % (
        json.dumps(label), json.dumps(tip), json.dumps(label),
    ))


def _browser_entry(browser):
    from aqt.qt import QToolButton, Qt

    grid = getattr(browser.form, "gridLayout", None)
    if grid is None:
        return
    button = QToolButton(browser)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
    button.clicked.connect(_open_today)
    local["browser_buttons"].add(button)
    button.destroyed.connect(lambda: local["browser_buttons"].discard(button))
    grid.addWidget(button, 0, grid.columnCount())
    _refresh_toolbar()


def on_deck_browser(deck_browser, content):
    """Marks decks done today, learning later today, or ready now."""
    if not addon().config().get("deck_status", True) or mw.col is None:
        return
    try:
        _, days = days_for(deck_browser)
        # The badges' inks come with them, so the pair never splits across settings.
        content.tree = today.BADGE_INKS + today.decorate(content.tree, days, tr)
    except Exception as e:
        print("ankiquest deck status:", e)


def refresh_board(mode=_BoardFetch.AUTOMATIC):
    api = addon().client()
    if not api.configured or mw.pm.profile is None or mw.col is None:
        return
    # Only the same account and profile share a flight or its retry delay.
    pending = local["board_request"]
    if pending is not None and pending.owns(api):
        return
    retry = local["board_retry"]
    delay = BOARD_RETRY_MS
    if retry is not None and retry.request.owns(api):
        if mode is _BoardFetch.AUTOMATIC and time.monotonic() * 1000 < retry.at:
            return
        delay = min(retry.delay * 2, BOARD_RETRY_CAP_MS)
    request = _BoardRequest(account(api), mw.pm, board_data._chosen(mw.pm.profile, api))
    local["board_request"] = request

    def done(future):
        if local["board_request"] is not request:
            return
        local["board_request"] = None
        if not request.owns(addon().client()):
            return
        try:
            board = future.result()
        except Exception as e:
            local["board_retry"] = _BoardRetry(request, int(time.monotonic() * 1000) + delay, delay)
            print("ankiquest leaderboard:", e)
            if local["board"] is None or local["board_account"] != request.who:
                addon().redraw()
            return
        local["board_retry"] = None
        board_data._remember(mw.pm.profile, api, board.query)
        local["board"], local["board_account"] = board, request.who
        addon().redraw()

    mw.taskman.run_in_background(lambda: board_data._fetch(api, request.query), done)


def open_deck(deck_id):
    if mw.col is None or mw.col.decks.get(deck_id, default=False) is None:
        return
    mw.col.decks.select(deck_id)
    mw.onOverview()


def on_js_message(handled, message, context):
    if context is not mw.deckBrowser:
        return handled
    if message == "ankiquest:moments":
        addon()._moments._open()
        return (True, None)
    if message.startswith("ankiquest:study:"):
        deck = message.rsplit(":", 1)[1]
        if deck.isdigit():
            open_deck(int(deck))
        return (True, None)
    if message == "ankiquest:goal":
        open_goal_dialog()
        return (True, None)
    if message == "ankiquest:countdowns":
        addon().open_countdowns()
        return (True, None)
    if message == "ankiquest:retry-board":
        refresh_board(_BoardFetch.MANUAL)
        return (True, None)
    if message.startswith("ankiquest:period:"):
        _choose_board(replace(board_data._chosen(mw.pm.profile, addon().client()), period=today.period(message.rsplit(":", 1)[1])))
        return (True, None)
    if message.startswith("ankiquest:scope:"):
        scope = message.split(":", 2)[2]
        board = local["board"]
        if board is not None and scope in dict(board.scopes):
            _choose_board(replace(board.query, scope=scope))
        return (True, None)
    return handled


def remaining_cards():
    try:
        return sum(mw.col.sched.counts())
    except Exception:
        return 0


def on_state_change(new_state, old_state):
    _refresh_toolbar()
    if new_state == "review" and old_state != "review":
        api = addon().client()
        local["session"] = {"account": account(api), "started": now_ms(), "deck": deck_moments._capture(mw.col)} if api.configured else None
        return
    if old_state == "review" and new_state in ("overview", "deckBrowser"):
        finish_session()


def finish_session():
    started, local["session"] = local["session"], None
    api = addon().client()
    if not started or mw.col is None or started["account"] != account(api):
        return
    try:
        summary = today.session(mw.col, started["started"], now_ms(), remaining_cards())
    except Exception as e:
        print("ankiquest session:", e)
        return
    if summary is None:
        return
    summary["day"] = (date(1970, 1, 1) + timedelta(days=server_day())).isoformat()
    if started.get("deck"):
        summary["deck"] = started["deck"]
    mw.pm.profile[SESSION_KEY] = dict(summary, account=[api.base, api.user])
    local["board"] = None
    refresh_board()
    # Deck sharing has its own preference and daily prompt, even with recaps off.
    addon()._moments._offer(api, [], summary)
    if not celebrate(summary):
        recap(summary)


def load_capabilities(api):
    """Learns, in the background, which features the player's server has."""
    if not api.configured:
        return
    request = _begin_request(_Job.CAPABILITIES, api)
    if request is None:
        return

    def done(future):
        if not _finish_request(_Job.CAPABILITIES, request):
            return
        try:
            features, public_url = future.result()
        except Exception as e:
            print("ankiquest capabilities:", e)
            return
        local["capabilities"] = (api.base, features)
        move_to_main_address(api, address.main_address({"public_url": public_url}))

    _run_request(_Job.CAPABILITIES, request, api, api.server_info, done)


def move_to_main_address(api, main):
    """Moves a player saved at an older address of their server to its main address `main`,
    once one signed-in request with their token works there (the device list, which needs it). Keeps the saved address when it
    does not, and says nothing either way."""
    if not address.should_move(api.base, main):
        return
    request = _begin_request(_Job.MOVE, api)
    if request is None:
        return
    there = Client(main, api.name, api.token, api.language)

    def done(future):
        if not _finish_request(_Job.MOVE, request):
            return
        try:
            future.result()
        except Exception as e:
            print("ankiquest main address:", e)
            return
        address.move_profile(mw.pm.profile, api.base, there.base)
        values = {"url": there.base}
        shown = addon().config().get(SETUP_SHOWN)
        if shown:
            values[SETUP_SHOWN] = address.move_shown(shown, api.base, there.base)
        addon().save_config(values)
        _clear_requests(_OpenGoalOffer.KEEP_ON_MOVE, previous=api, current=there)
        local["capabilities"] = (there.base, local["capabilities"][1]) if local["capabilities"] else None
        local["board_account"] = None
        if addon().state.get("companion_account") == account(api):
            addon().state["companion_account"] = account(there)

    _run_request(_Job.MOVE, request, api, there.devices, done)


def known_features(api):
    """The features of the player's server from the cached /api/capabilities answer; None until it
    is in. Reads the slot once, so the base and the features are from the same answer: uploads
    call this off the main thread, where the slot can change between two reads."""
    known = local["capabilities"]
    return known[1] if known is not None and known[0] == api.base else None


def server_has(api, feature):
    """Whether the player's server is known to name `feature` at /api/capabilities. False until
    the answer, loaded when the profile opens, is in."""
    return feature in (known_features(api) or ())


def server_celebrates_goal(api):
    """Whether the server turns a reached daily goal into a win with its own celebration.

    Only a server known to lack wins leaves the goal to the add-on. Until the answer is in,
    the server is trusted: it celebrates once the reviews arrive.
    """
    features = known_features(api)
    if features is None:
        load_capabilities(api)
        return True
    return "wins" in features


def celebrate(summary):
    """Shows the once-a-day streak or goal celebration, with the session in it. True when shown."""
    if not addon().config().get("goal_celebrations", True):
        return False
    try:
        status = goal_status()
    except Exception as e:
        print("ankiquest goal:", e)
        return False
    earned, record = goals.claim(
        status, mw.pm.profile.get(CELEBRATED_KEY), server_celebrates_goal(addon().client()),
    )
    if earned is None:
        return False
    mw.pm.profile[CELEBRATED_KEY] = record
    topics = ["secured", "goal"] if earned == goals.BOTH else ["secured" if earned == goals.MINIMUM else "goal"]
    items = [{
        "key": "%s:%d" % (topic, status.day), "topic": topic,
        "title": _streak_title(summary) if topic == "secured" else goals.celebration_title(goals.GOAL, tr),
        "body": goals.celebration_text(goals.MINIMUM if topic == "secured" else goals.GOAL, status, tr),
        "at": summary["finished_at"], "local": True, "summary": summary,
        "streak": (status.verdict or {}).get("streak"),
    } for topic in topics]
    addon()._moments._offer(addon().client(), items, summary)
    return True


def recap(summary):
    if not addon().config().get("session_summary", True):
        return
    addon()._moments._offer(addon().client(), [{
        "key": "session:%d" % summary["finished_at"], "topic": "session",
        "title": tr("Your study session"), "body": today.session_body(summary, tr),
        "at": summary["finished_at"], "local": True, "summary": summary,
    }], summary)


def continue_studying():
    if mw.col is None:
        return
    try:
        mw.col.startTimebox()
    except Exception:
        pass
    mw.moveToState("review")


def open_progress():
    # Study time needs no account; Study history and Records say they need one.
    opened = local["progress"]
    if opened is not None and opened.current():
        opened._dialog.raise_()
        opened._dialog.activateWindow()
        return
    _close_progress()
    opened = local["progress"] = progress_ui._Progress(addon())
    opened._dialog.finished.connect(lambda _result: local.update(progress=None) if local["progress"] is opened else None)
    opened._dialog.show()


def _close_progress():
    opened, local["progress"] = local["progress"], None
    if opened is not None:
        opened._close()


def _open_board():
    from . import board_ui

    if not addon().client().configured:
        addon().open_account()
        return
    opened = local["board_window"]
    if opened is not None and opened._owns():
        opened._dialog.raise_()
        opened._dialog.activateWindow()
        return
    _close_board()
    opened = local["board_window"] = board_ui._Window(addon(), _pictures(), _choose_board)
    opened._dialog.finished.connect(lambda _result: local.update(board_window=None) if local["board_window"] is opened else None)
    opened._dialog.show()


def _close_board():
    opened, local["board_window"] = local["board_window"], None
    if opened is not None:
        opened._close()


def _clear_boards():
    _close_board()
    if local["pictures"] is not None:
        local["pictures"]._close()
    local.update(board=None, board_account=None, board_request=None, board_retry=None, pictures=None)


def _open_friends(goal=None):
    from . import social_ui

    if not addon().client().configured:
        addon().open_account()
        return
    opened = local["friends_window"]
    if opened is not None and opened._owns():
        if goal is not None:
            opened._goals._wanted = goal
            opened._tabs.setCurrentIndex(2)
            opened._goals._load()
        opened._dialog.raise_()
        opened._dialog.activateWindow()
        return
    _close_friends()
    opened = local["friends_window"] = social_ui._Window(addon(), refresh_board, goal)
    opened._dialog.finished.connect(lambda _result: local.update(friends_window=None) if local["friends_window"] is opened else None)
    opened._dialog.show()


def _close_friends():
    opened, local["friends_window"] = local["friends_window"], None
    if opened is not None:
        opened._close()


def clear_account():
    """Drop the previous account's Home data while keeping the periodic refresh."""
    _close_progress()
    _clear_boards()
    _close_friends()
    _clear_requests(_OpenGoalOffer.CLOSE)
    local.update(
        goal_request=None, days=None, session=None, capabilities=None, restarted=None,
    )
    profile = mw.pm.profile
    if profile is not None:
        for key in (GOAL_KEY, PLAN_KEY, REACHED_KEY, STREAK_MINUTES_KEY, CELEBRATED_KEY, SESSION_KEY):
            profile.pop(key, None)


def on_profile_open():
    if mw.state == "deckBrowser" and local["today_visit"] is _Visit.CLOSED:
        _open_today_visit()
    _close_progress()
    _clear_boards()
    _close_friends()
    _clear_requests(_OpenGoalOffer.CLOSE)
    local["days"], local["session"] = None, None
    if local["timer"] is None:
        local["timer"] = mw.progress.timer(BOARD_MS, refresh_board, repeat=True, parent=mw)
    refresh_board()
    sync_goal(prompt=True)
    load_capabilities(addon().client())


def install(module):
    """Hooks the Today features into Anki; `module` is the add-on package, for its config and client."""
    local["addon"] = module
    gui_hooks.deck_browser_will_render_content.append(on_deck_browser)
    gui_hooks.webview_did_receive_js_message.append(on_js_message)
    gui_hooks.state_will_change.append(_on_visit_change)
    gui_hooks.state_did_change.append(on_state_change)
    gui_hooks.profile_did_open.append(on_profile_open)
    gui_hooks.sync_did_finish.append(refresh_board)
    gui_hooks.top_toolbar_did_init_links.append(_toolbar_links)
    gui_hooks.top_toolbar_did_redraw.append(_refresh_toolbar)
    gui_hooks.profile_will_close.append(_close_progress)
    gui_hooks.profile_will_close.append(_close_today_visit)
    gui_hooks.profile_will_close.append(_clear_boards)
    gui_hooks.profile_will_close.append(_close_friends)
    gui_hooks.profile_will_close.append(_clear_requests)
    gui_hooks.browser_will_show.append(_browser_entry)
