"""The website in a window inside Anki, signed in with the add-on's token like the phone app."""

import html
import json
import urllib.parse
from dataclasses import dataclass
from http.cookies import SimpleCookie

COOKIE = "ankiquest_session"
ROUTES = (
    "", "hour", "day", "week", "month", "year", "all", "records", "community",
    "today", "history", "settings", "friends", "privacy",
)


class _Closed:
    """No window, and no sign-in under way."""


@dataclass(frozen=True, eq=False)
class _SigningIn:
    """The newest open request. Its identity tells it from the ones it superseded."""
    profile: dict


@dataclass(frozen=True, eq=False)
class _Open:
    """A window, shown or hidden, and whose it is."""
    window: object
    account: tuple
    profile: dict


_state = _Closed()


def clear_account():
    """Forgets any sign-in under way and disposes of the window."""
    global _state
    previous, _state = _state, _Closed()
    if not isinstance(previous, _Open):
        return

    # An ordinary close only hides the dialog. Stop and dispose of the view
    # (which owns the page) before deleting the dialog and its browser profile.
    window = previous.window
    window.view.loadFinished.disconnect()
    window.view.stop()
    window.close()
    window.view.deleteLater()
    window.deleteLater()


def page_url(base, path):
    return base.rstrip("/") + path


def origin(parts):
    """Use the browser's origin spelling, omitting HTTP(S) default ports."""
    host = parts.hostname or ""
    if ":" in host:
        host = "[" + host + "]"
    port = parts.port
    if port is not None and port != {"http": 80, "https": 443}.get(parts.scheme):
        host += ":" + str(port)
    return parts.scheme + "://" + host


def allowed(base, url):
    """Only ankiquest's own pages ever receive the token."""
    expected = urllib.parse.urlsplit(base.rstrip("/") + "/")
    actual = urllib.parse.urlsplit(url)
    if expected.username or expected.password or actual.username or actual.password:
        return False
    if origin(actual) != origin(expected):
        return False
    if actual.path in {expected.path + route for route in ROUTES}:
        return True
    rest = actual.path[len(expected.path):] if actual.path.startswith(expected.path) else ""
    parts = rest.split("/")
    return _conquered(parts) or _invite(parts)


def _conquered(parts):
    """A conquered card's page: /conquered/<user>/<review id>."""
    return len(parts) == 3 and parts[0] == "conquered" and parts[1] != "" and parts[2].isdigit()


def _invite(parts):
    """A friend invite: /join/<code>."""
    return len(parts) == 2 and parts[0] == "join" and parts[1] != ""


def session_script(base, user, token, language="en"):
    expected_origin = origin(urllib.parse.urlsplit(base))
    session = json.dumps({"user": user, "token": token}) if token else "null"
    return (
        "(() => { if (location.origin !== %s) return;"
        " window.ankiquestSession = %s;"
        " window.ankiquestLanguage = %s;"
        " window.dispatchEvent(new CustomEvent('ankiquest-auth')); })();"
        % (json.dumps(expected_origin), session, json.dumps(language))
    )


def session_cookie(base, token):
    """Trades the token for the site's HttpOnly session."""
    from .client import open_url

    with open_url(base.rstrip("/") + "/auth/session", b"", {"Authorization": "Bearer " + token}, "POST") as response:
        headers = response.headers.get_all("Set-Cookie") or []
    for header in headers:
        jar = SimpleCookie()
        jar.load(header)
        if COOKIE in jar:
            return jar[COOKIE].value
    raise ValueError("The AnkiQuest server did not return a session")


def _build(parent, base, user, token, cookie, open_link, language="en"):
    # Both supported Anki versions use Qt 6 but do not re-export this cookie type.
    from PyQt6.QtNetwork import QNetworkCookie
    from aqt.qt import (
        QByteArray,
        QDialog,
        QUrl,
        QVBoxLayout,
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineView,
    )

    class Page(QWebEnginePage):
        def acceptNavigationRequest(self, url, kind, main_frame):
            if not main_frame or allowed(base, url.toString()):
                return True
            open_link(url.toString())
            return False

    dialog = QDialog(parent)
    dialog.setWindowTitle("AnkiQuest")
    dialog.resize(1000, 760)
    view = QWebEngineView(dialog)
    profile = QWebEngineProfile(dialog)
    if cookie:
        jar = QNetworkCookie(QByteArray(COOKIE.encode()), QByteArray(cookie.encode()))
        jar.setPath("/")
        jar.setHttpOnly(True)
        jar.setSecure(base.startswith("https:"))
        profile.cookieStore().setCookie(jar, QUrl(base))
    page = Page(profile, view)
    view.setPage(page)

    def signed_in(ok):
        if ok and allowed(base, view.url().toString()):
            page.runJavaScript(session_script(base, user, token, language))

    view.loadFinished.connect(signed_in)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(view)
    dialog.view = view
    return dialog


def open_page(mw, api, path, open_link, say):
    """Shows `path` in the ankiquest window, signing in first when the account changed."""
    global _state
    language = getattr(api, "language", "en")
    account = (api.base, api.name, api.token, language)
    profile = mw.pm.profile
    if profile is None:
        return

    if isinstance(_state, _Open) and _state.account == account and _state.profile is profile:
        _show(_state.window, api.base, path)
        return

    # Supersede an older sign-in, and do not keep another account's page alive
    # while its replacement signs in.
    clear_account()
    request = _state = _SigningIn(profile)

    def current():
        return _state is request and mw.pm.profile is profile

    def work():
        if not current():
            return None
        return session_cookie(api.base, api.token) if api.token else None

    def done(future):
        global _state
        if not current():
            return
        _state = _Closed()
        try:
            cookie = future.result()
        except Exception as error:
            from .language import tr
            say(tr("AnkiQuest: could not sign in to the website (%s)", language) % html.escape(str(error)))
            return
        window = _build(mw, api.base, api.name, api.token, cookie, open_link, language)
        _state = _Open(window, account, profile)
        _show(window, api.base, path)

    mw.taskman.run_in_background(work, done)


def _show(window, base, path):
    from aqt.qt import QUrl

    window.view.setUrl(QUrl(page_url(base, path)))
    window.show()
    window.raise_()
    window.activateWindow()
