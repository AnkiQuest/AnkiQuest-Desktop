"""Read-only donation status for a single settings view.

The authenticated server holds consent for the collection's synced ID. Only
the prompt setting syncs with the account. Never persist a lookup or use a
displayed choice to authorize an export, enrollment or retraction.
"""

from enum import Enum
from typing import NamedTuple
from uuid import UUID

from . import native_rules

COLLECTION_KEY = "donationCampaignCollectionId"
_MAX_DISCLOSURE = 2**32 - 1


class Export(Enum):
    AVAILABLE = "available"
    MISSING = "missing"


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


def _record(answer, collection_id):
    """Only a successful lookup for an unregistered ID can return two undecided choices."""
    if not isinstance(answer, dict) or set(answer) != {"id", "consent"} or answer["id"] != collection_id:
        return None
    record = answer["consent"]
    if not isinstance(record, dict) or set(record) != {item.value for item in Recipient}:
        return None
    if not all(_valid(choice) for choice in record.values()):
        return None
    if sum(choice["kind"] == "undecided" for choice in record.values()) == 1:
        return None
    return record


def _choice(rules, choice):
    if choice["kind"] == "enrolled":
        return rules.RecipientConsent.ENROLLED(disclosure=choice["disclosure"])
    if choice["kind"] == "opted_out":
        return rules.RecipientConsent.OPTED_OUT()
    if choice["kind"] == "undecided":
        return rules.RecipientConsent.UNDECIDED()
    raise ValueError(choice["kind"])


def _consent(rules, record):
    if record is None:
        return None
    return rules.DonationConsent(server=_choice(rules, record["server"]), campaign=_choice(rules, record["campaign"]))


def _uploads(record, recipient, disclosure, export):
    """Only for a fresh reply from _record. The fixture also tests missing and invalid states."""
    rules = native_rules.load()
    if rules is None or not hasattr(rules, "RecipientConsent"):
        return False
    try:
        allowed = rules.donation_uploads(
            _consent(rules, record), rules.DonationRecipient[recipient.name], disclosure, rules.DonationExport[export.name]
        )
        return allowed is True
    except Exception:
        # A missing or incompatible library cannot authorize a transfer.
        return False


class _Reply(NamedTuple):
    lookup: object
    answer: object


class Choices:
    """One view's original collection, profile and authenticated session."""

    def __init__(self, collection, api, is_current):
        self._collection = collection
        self._api = api
        self._current = is_current
        self._id = _collection_id(collection) if api.configured and is_current() else None
        # Unknown, the one pending GET, or the recipients in its verified reply.
        self._state = None

    def _matches(self):
        if self._id is not None and self._current() and _collection_id(self._collection) == self._id:
            return True

        # A conflicting sync permanently invalidates the view, even if the old ID returns.
        self._id = self._state = None
        return False

    def available(self):
        return self._matches()

    def verified(self):
        return self._matches() and isinstance(self._state, frozenset)

    def clear(self):
        """Discard the displayed status and reject any reply still in flight."""
        self._state = None

    def begin(self):
        """Main thread. Return the background GET for the original collection."""
        if not self._matches():
            return None
        lookup = self._state = object()
        get, collection_id = self._api.donation, self._id

        # The background work captures the original request, never the live collection.
        return lambda: _Reply(lookup, get(collection_id))

    def _take(self, reply):
        """Main thread. Only the newest request may complete, and only once."""
        if self._state is None or not isinstance(reply, _Reply) or reply.lookup is not self._state or not self._matches():
            return None
        self._state = None
        return _record(reply.answer, self._id)

    def accept(self, reply):
        record = self._take(reply)
        if record is not None:
            self._state = frozenset(item for item in Recipient if record[item.value]["kind"] == "enrolled")

    def uploads(self, reply, recipient, disclosure, export):
        """Consume a separate fresh GET for each check. No transfer runs in this build."""
        record = self._take(reply)
        if record is None or type(disclosure) is not int or not 1 <= disclosure <= _MAX_DISCLOSURE:
            return False
        return _uploads(record, recipient, disclosure, export)

    def enrolled(self, recipient):
        """A read-only setting. A transfer would need its own fresh lookup."""
        return self.verified() and recipient in self._state
