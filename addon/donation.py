"""Local donation choices; no export or upload exists in this build.

Only the account's prompt state is an AnkiQuest synced setting. An individual device and Anki
profile keep independent recipient choices, scoped to the signed-in server and username. The
recipient record follows AnkiQuest-Server#270. A saved enrollment is only a displayed preference,
not permission to transfer: the future export path must use the shared native rule with a fresh
authenticated epoch.
"""

from enum import Enum

PROFILE_KEY = "ankiquest_donation_consent"


class Recipient(Enum):
    SERVER = "server"
    CAMPAIGN = "campaign"


_MAX_DISCLOSURE = 2**32 - 1
_MAX_EPOCH = 2**63 - 1


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _valid(choice):
    """The exact per-recipient form; a missing or malformed epoch is never enrollment."""
    if not isinstance(choice, dict):
        return False
    kind = choice.get("kind")
    if kind in ("undecided", "opted_out"):
        return set(choice) == {"kind"}
    if kind != "enrolled" or set(choice) != {"kind", "disclosure", "epoch"}:
        return False
    return _integer(choice["disclosure"], 1, _MAX_DISCLOSURE) and _integer(choice["epoch"], 0, _MAX_EPOCH)


def _mapping(value):
    return value if isinstance(value, dict) else {}


class Choices:
    """A settings view's captured profile and account. Only local opt-out is possible."""

    def __init__(self, profile, api, is_current):
        self._profile = profile
        self._scope = (api.base, api.user) if api is not None and api.configured else None
        self._is_current = is_current

    def current(self):
        return self._profile is not None and self._scope is not None and self._is_current()

    def _record(self):
        base, user = self._scope
        accounts = _mapping(self._profile.get(PROFILE_KEY))
        record = _mapping(_mapping(accounts.get(base)).get(user))
        # Never interpret an older flat record or an invalid recipient record as consent.
        if set(record) != {recipient.value for recipient in Recipient} or not all(_valid(choice) for choice in record.values()):
            return {}
        return record

    def enrolled(self, recipient):
        """The saved choice for display only, never permission to upload."""
        return self.current() and self._record().get(recipient.value, {}).get("kind") == "enrolled"

    def stop(self, recipient):
        """Record an explicit, local opt-out for that recipient even when offline.

        Reject a stale profile, session or an absent enrollment. Nothing prompts, enrolls or
        transfers data here. Only the opted-out recipient's choice changes.
        """
        if not self.enrolled(recipient):
            return False
        base, user = self._scope
        accounts = dict(_mapping(self._profile.get(PROFILE_KEY)))
        users = dict(_mapping(accounts.get(base)))
        users[user] = dict(self._record(), **{recipient.value: {"kind": "opted_out"}})
        accounts[base] = users
        self._profile[PROFILE_KEY] = accounts
        return True
