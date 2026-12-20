"""A new account's answer to "Public profile", kept until the server has it.

Sign-up sends the answer with the `visibility` action once the account exists. It is not a
sign-up field: servers from before private-by-default profiles refuse unknown sign-up fields
and make new profiles public. When that second request fails, the account stays signed in and
the answer waits in the config under KEY, with its account, until the server takes it or the
player chooses again for that account. Signing in to another account leaves it waiting.
A poll retries only private choices. A public retry needs a fresh confirmation.
"""
from enum import Enum

from . import social_data

# Config key: a list of {"url", "user", "profile"}, one per account whose answer the server
# does not have yet.
KEY = "profile_choice"


class Profile(Enum):
    """Who may open the profile, as the sign-up form's "Public profile" box answers it."""

    PRIVATE = "private"
    PUBLIC = "public"


def send(api, profile):
    """Sets the profile's visibility on the server; raises when it does not answer."""
    return social_data._change(api, social_data._Social.VISIBILITY, public=profile is Profile.PUBLIC)


def record(api, profile):
    """The config value that keeps `profile` for `api`'s account."""
    return {"url": api.base, "user": api.name, "profile": profile.value}


def pending(saved, api):
    """The answer still to send for `api`'s account, or None."""
    if not api.configured:
        return None
    for saved_record in _records(saved):
        if _account(saved_record) == (api.base, api.name):
            try:
                return Profile(saved_record.get("profile"))
            except ValueError:
                return None
    return None


def replace(saved, api, kept):
    """`saved` with `api`'s account's answer replaced by the record `kept`, or dropped if None."""
    others = [saved_record for saved_record in _records(saved) if _account(saved_record) != (api.base, api.name)]
    records = others + [kept] if kept is not None else others
    return records or None


def _records(saved):
    return [saved_record for saved_record in saved if isinstance(saved_record, dict)] if isinstance(saved, list) else []


def _account(saved_record):
    return saved_record.get("url"), saved_record.get("user")
