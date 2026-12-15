"""Moving to the server's main address, the `public_url` it names at /api/capabilities.

A player who saved an older address of the same server (one that proxies to it) moves to the
main one once their token is known to work there. Everything the add-on keeps per address moves
with them, so nothing is uploaded again and no celebration repeats."""

import json
import urllib.parse


def main_address(answer):
    """The server's main address from a capabilities answer: an https address without a
    trailing slash, or None."""
    url = answer.get("public_url") if isinstance(answer, dict) else None
    if not isinstance(url, str):
        return None
    url = url.strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
        return None
    return url


def should_move(base, main):
    """Whether a player saved at `base` should try the main address `main`."""
    return bool(base and main) and base.strip().rstrip("/") != main


def _renamed(text, old, new):
    """`text`, an address or an account key that starts with one, at address `new`. Account keys
    are "address player" or a JSON list [address, player]."""
    if text == old:
        return new
    for start, moved in ((old + " ", new + " "), (_json_start(old), _json_start(new))):
        if text.startswith(start):
            return moved + text[len(start):]
    return text


def _json_start(base):
    return json.dumps([base])[:-1] + ","


def _moved(value, old, new):
    if isinstance(value, list):
        return [_renamed(item, old, new) if isinstance(item, str) else _moved(item, old, new) for item in value]
    if not isinstance(value, dict):
        return value

    kept, moving = {}, {}
    for key, item in value.items():
        there = _renamed(key, old, new) if isinstance(key, str) else key
        item = new if key == "url" and item == old else _moved(item, old, new)
        (kept if there == key else moving)[there] = item

    # Where the new address already has a record, the old address's win, as they belong to the
    # account that moves.
    for key, here in moving.items():
        there = kept.get(key)
        kept[key] = {**there, **here} if isinstance(here, dict) and isinstance(there, dict) else here
    return kept


def move_profile(profile, old, new):
    """Rewrites the add-on's per-account records in the Anki profile from address `old` to `new`.
    Accounts are lists that start with the address, also inside records, or account keys."""
    for key in [key for key in profile if isinstance(key, str) and key.startswith("ankiquest")]:
        profile[key] = _moved(profile[key], old, new)


def move_config(config, keys, old, new):
    """The config values to save for the move: the address, and the per-account records under
    `keys`. A record of one account names its address as `url`."""
    values = {key: _moved(config[key], old, new) for key in keys if config.get(key)}
    return dict(values, url=new)


def rename(value, base, old, new):
    """The per-account records in `value` with the player `old` at `base` under their `new` username."""
    if isinstance(value, str):
        names = {"%s %s" % (base, old): "%s %s" % (base, new)}
        names[_account_json(base, old)] = _account_json(base, new)
        return names.get(value, value)
    if isinstance(value, list):
        if value[:2] == [base, old]:
            return [base, new, *value[2:]]
        return [rename(item, base, old, new) for item in value]
    if not isinstance(value, dict):
        return value
    if (value.get("url"), value.get("user")) == (base, old):
        return dict(value, user=new)
    return {
        rename(key, base, old, new): (
            {new if user == old else user: kept for user, kept in item.items()}
            if key == base and isinstance(item, dict) else rename(item, base, old, new)
        )
        for key, item in value.items()
    }


def _account_json(base, user):
    return json.dumps([base, user], separators=(",", ":"))


def rename_profile(profile, base, old, new):
    """Keeps the add-on's records in the Anki profile with the player when their username changes."""
    for key in [key for key in profile if isinstance(key, str) and key.startswith("ankiquest")]:
        profile[key] = rename(profile[key], base, old, new)
