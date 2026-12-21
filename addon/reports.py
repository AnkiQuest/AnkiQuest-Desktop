"""Only a reason and a reference to one visible item go to the server."""

from dataclasses import dataclass
from enum import Enum

# Keep both UI and transport off until the disclosure and operator review.
_ENABLED = False
_RECEIPT_LENGTH = 64


def available(api):
    if not _ENABLED or not api.configured:
        return False

    from . import home

    return "reports" in (home.known_features(api) or ())


class Reason(Enum):
    SPAM = "spam"
    HARASSMENT = "harassment"
    OTHER = "other"


@dataclass(frozen=True)
class _Source:
    key: str
    reference: object


def profile(api, user):
    if isinstance(user, str) and user.strip() and user != api.name:
        return _Source("profile", user)
    return None


def group(row):
    if row and row.get("owner") is False and type(row.get("id")) is int and row["id"] > 0:
        return _Source("group", row["id"])
    return None


def notification(api, entry):
    if not profile(api, entry.get("sender")) or type(entry.get("id")) is not int or entry["id"] <= 0:
        return None
    kind = entry.get("kind")
    pending = (kind == "group_invite" and entry.get("action_required") is True
               and type(entry.get("group")) is int and entry["group"] > 0)
    if kind in ("message", "reply") or pending:
        return _Source("notification", entry["id"])
    return None


def _valid(receipt):
    return (isinstance(receipt, str) and len(receipt) == _RECEIPT_LENGTH
            and all(c in "0123456789abcdef" for c in receipt))


def send(api, source, reason):
    if not available(api) or not isinstance(source, _Source) or not isinstance(reason, Reason):
        raise ValueError
    body = {"source": {source.key: source.reference}, "reason": reason.value}
    answer = api._request("/api/reports/" + api.user, body)
    receipt = answer.get("receipt") if isinstance(answer, dict) else None
    if not _valid(receipt):
        raise ValueError
    return receipt


def withdraw(api, receipt):
    if not available(api) or not _valid(receipt):
        raise ValueError
    api._request("/api/reports/" + api.user + "/" + receipt, method="DELETE")
