"""One resend of the whole review history with the answer button (`ease`), so a server that
counts a lapse by the button corrects the reviews it stored without one.

The resend goes only to a server that names FEATURE at /api/capabilities: an older server
drops the button, and resending to it would use up the one resend. The state is kept per
server account with the upload cursor."""

from enum import Enum

from .client import MAX_PENDING

# The capability of a server that stores the button of each review.
FEATURE = "review_ease"
# Where the state is kept in an account's upload record.
KEY = "ease_resend"


class Resend(Enum):
    """Where this account stands with the resend."""

    # Every review this server has from here came with the button.
    NOT_NEEDED = "not_needed"
    # Owed: earlier uploads left the button out, or the server could not store it yet.
    PENDING = "pending"
    # An upload that resends the history is running.
    SENDING = "sending"
    # Owed, and the features were not loaded yet: the next upload of any kind checks again, so a
    # late load needs no resync or profile open.
    WAITING = "waiting"
    # An upload that checks a waiting resend again is running.
    RETRYING = "retrying"
    # The whole history was resent with the button.
    DONE = "done"


class Reach(Enum):
    """How far back an upload goes."""

    # The reviews since the last upload: after an answer.
    NEW = "new"
    # Further: a profile open, resync, history or first upload.
    BACK = "back"


class Check(Enum):
    """What an upload that owed the resend found."""

    # The server's features are not loaded yet.
    UNKNOWN = "unknown"
    # The server does not store the button yet.
    UNSUPPORTED = "unsupported"
    # The upload itself sent the whole history with the button.
    COVERED = "covered"
    # The upload resent the whole history.
    RESENT = "resent"
    # Asking the server or resending failed; the reviews themselves were uploaded.
    FAILED = "failed"


def load(saved):
    """The stored state; a missing or unknown one is owed, and an interrupted one is owed again."""
    try:
        resend = Resend(saved.get(KEY))
    except ValueError:
        return Resend.PENDING
    return fail(resend)


def due(resend, reach):
    """Whether an upload checks the resend. A waiting one goes with any upload."""
    if resend is Resend.WAITING:
        return True
    return resend is Resend.PENDING and reach is Reach.BACK


def save(saved, resend):
    saved[KEY] = resend.value


def start(resend):
    """An upload that may resend begins."""
    if resend is Resend.PENDING:
        return Resend.SENDING
    if resend is Resend.WAITING:
        return Resend.RETRYING
    return resend


def finish(resend, check):
    """The upload that began with `start` was accepted."""
    if resend not in (Resend.SENDING, Resend.RETRYING):
        return resend
    if check is Check.RESENT:
        return Resend.DONE
    if check is Check.COVERED:
        return Resend.NOT_NEEDED
    if check is Check.UNKNOWN:
        return Resend.WAITING
    return Resend.PENDING


def fail(resend):
    """The upload that began with `start` failed or was cut short."""
    if resend is Resend.SENDING:
        return Resend.PENDING
    if resend is Resend.RETRYING:
        return Resend.WAITING
    return resend


def send_history(read, send):
    """Sends every row `read` returns, oldest first, in batches of at most MAX_PENDING rows (the
    server's limit per upload). `read(after)` returns the rows after id `after`, at most one
    batch. Returns how many rows went."""
    after = count = 0
    while True:
        rows = read(after)
        if not rows:
            return count
        send(rows)
        count += len(rows)
        after = rows[-1][0]
        if len(rows) < MAX_PENDING:
            return count
