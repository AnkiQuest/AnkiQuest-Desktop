"""The token this computer signed in with.

It is kept in the add-on's user_files folder rather than in its configuration, which Anki shows
in its add-on config editor. Anki keeps user_files when the add-on updates. Only the player's
own account on this computer can read the file."""

import json
import os
from pathlib import Path

PATH = Path(__file__).parent / "user_files" / "credential.json"


def read():
    """The saved token, or "" when there is none or the file cannot be read."""
    try:
        token = json.loads(PATH.read_text(encoding="utf-8")).get("token", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return token if isinstance(token, str) else ""


def write(token):
    """Saves `token`; an empty one removes the file. The new file replaces the old one whole."""
    if not token:
        PATH.unlink(missing_ok=True)
        return
    PATH.parent.mkdir(parents=True, exist_ok=True)
    partial = PATH.with_name(PATH.name + ".partial")
    partial.unlink(missing_ok=True)
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump({"token": token}, file)
    os.replace(partial, PATH)
