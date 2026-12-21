"""Only a reason and a reference to one visible item go to the server."""

from dataclasses import dataclass, field
from enum import Enum

# Keep both UI and transport off until the disclosure and operator review.
_ENABLED = False
_RECEIPT_LENGTH = 64
_LAST_MS = 253402300799999  # End of year 9999 in UTC.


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


@dataclass(frozen=True)
class _Report:
    receipt: str = field(repr=False)
    submitted: int


def history(api):
    """Only take the receipt and submission time. Reject malformed or duplicate choices."""
    if not available(api):
        raise ValueError
    answer = api._request("/api/reports/" + api.user)
    rows = answer.get("reports") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        raise ValueError

    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        receipt, submitted = row.get("receipt"), row.get("submitted")
        if not _valid(receipt) or receipt in seen or type(submitted) is not int or not 0 < submitted <= _LAST_MS:
            raise ValueError
        result.append(_Report(receipt, submitted))
        seen.add(receipt)
    return result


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
