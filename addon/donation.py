"""Read-only donation status for a single settings view.

The authenticated server holds consent for the collection's synced ID. Only
the prompt setting syncs with the account. Never persist a lookup or use a
displayed choice to authorize an export, enrollment or retraction.
"""

from enum import Enum
from uuid import UUID


COLLECTION_KEY = "donationCampaignCollectionId"
_MAX_DISCLOSURE = 2**32 - 1


class Recipient(Enum):
    SERVER = "server"
    CAMPAIGN = "campaign"


def _collection_id(collection):
    """Read the synced value on the main thread. A closing collection is unverified."""
    if collection is None:
        return None
    try:
        value = collection.get_config(COLLECTION_KEY, None)
    except Exception:
        return None
    if not isinstance(value, str):
        return None
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return value if str(parsed) == value and parsed.version == 4 else None


def _valid(choice):
    """Refuse extra fields, including old device epochs."""
    if not isinstance(choice, dict):
        return False
    if choice.get("kind") in ("undecided", "opted_out"):
        return set(choice) == {"kind"}
    if choice.get("kind") != "enrolled" or set(choice) != {"kind", "disclosure"}:
        return False
    disclosure = choice["disclosure"]
    return type(disclosure) is int and 1 <= disclosure <= _MAX_DISCLOSURE


class Choices:
    """One view's original collection, profile and authenticated session."""

    def __init__(self, collection, api, is_current):
        self._collection = collection
        self._api = api
        self._current = is_current
        self._id = _collection_id(collection) if api.configured and is_current() else None
        self._enrolled = set()

    def fetch(self):
        """Background GET for the captured account. No caller sends it in this build."""
        if self._id is None:
            return None
        return self._api._request(f"/api/donations/{self._api.user}/{self._id}")

    def _matches(self):
        return self._id is not None and self._current() and _collection_id(self._collection) == self._id

    def accept(self, answer):
        """Main-thread completion. Pass None on failure, never an old response."""
        self._enrolled.clear()
        if not self._matches() or not isinstance(answer, dict):
            return
        if set(answer) != {"id", "consent"} or answer["id"] != self._id:
            return
        record = answer["consent"]
        if not isinstance(record, dict) or set(record) != {item.value for item in Recipient}:
            return
        if not all(_valid(choice) for choice in record.values()):
            return
        self._enrolled = {item for item in Recipient if record[item.value]["kind"] == "enrolled"}

    def enrolled(self, recipient):
        """Read-only setting. An account or collection change invalidates this view."""
        if self._enrolled and not self._matches():
            self._enrolled.clear()
        return recipient in self._enrolled
