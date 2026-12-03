"""A new account's answer to "Public profile", kept until the server has it.

Sign-up sends the answer with the `visibility` action once the account exists. It is not a
sign-up field: servers from before private-by-default profiles refuse unknown sign-up fields
and make new profiles public. When that second request fails, the account stays signed in and
the answer waits in the config under KEY, for that account only, until the server takes it.
"""
from enum import Enum

from . import social_data

# Config key: {"url", "user", "profile"} while the server does not have the answer yet.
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
    if not isinstance(saved, dict) or not api.configured:
        return None
    if (saved.get("url"), saved.get("user")) != (api.base, api.name):
        return None
    try:
        return Profile(saved.get("profile"))
    except ValueError:
        return None
