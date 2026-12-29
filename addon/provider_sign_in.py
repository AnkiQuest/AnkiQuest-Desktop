"""Signing in with Google, GitHub or GitLab in the system browser, without a token to paste.

The add-on listens on a loopback port for the browser to come back (RFC 8252, section 7.3) and
proves with its PKCE verifier (RFC 7636) that it opened the sign-in, so only this add-on can trade
the one-time code for a device token. See AnkiQuest-Server's docs/mobile-api.md, "signing in with
a provider"."""

import base64
import hashlib
import http.server
import secrets
import threading
import html
import urllib.parse

from .client import _account, request_json
from .language import tr

FEATURE = "provider_sign_in"
TOKEN_PATH = "/api/app-sign-in"
CALLBACK_PATH = "/callback"

# The names the server lists in `sign_in_providers`, in the order the buttons show them.
NAMES = {"google": "Google", "github": "GitHub", "gitlab": "GitLab"}

# How long the add-on waits for the browser to come back: the server's own sign-in lasts ten minutes.
WAIT_SECONDS = 10 * 60

# How long one connection to the listener may stay idle, so a stalled one can't hold the port.
REQUEST_SECONDS = 5


def _done_page():
    """What the browser shows once it is back; the add-on's dialog says the rest."""
    text = html.escape(tr("You can close this tab and go back to Anki."))
    return ("<!doctype html><meta charset=utf-8><title>AnkiQuest</title>"
            "<p style='font-family:sans-serif'>%s</p>" % text).encode()


def providers(base):
    """The providers `base` signs the add-on in with, or none when it can't."""
    answer = request_json(base.strip().rstrip("/") + "/api/capabilities")
    if not isinstance(answer, dict) or FEATURE not in (answer.get("features") or ()):
        return []
    named = answer.get("sign_in_providers") or ()
    return [name for name in named if name in NAMES]


def _challenge(verifier):
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


class Cancelled(Exception):
    """The sign-in was closed before the browser came back."""


class Refused(Exception):
    """The browser came back with this sign-in's state but without a code."""


class Flow:
    """One sign-in: a loopback listener, the verifier and the state it expects back."""

    def __init__(self, base, provider, device):
        self.base = base.strip().rstrip("/")
        self.provider = provider
        self.device = device
        self.verifier = secrets.token_urlsafe(48)
        self.state = secrets.token_urlsafe(24)
        self._answer = None
        self._came_back = threading.Event()
        self._page = _done_page()
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.redirect = "http://127.0.0.1:%d%s" % (self._server.server_port, CALLBACK_PATH)

    def _handler(self):
        flow = self
        page = self._page

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = REQUEST_SECONDS

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                if url.path != CALLBACK_PATH:
                    self.send_error(404)
                    return
                answer = urllib.parse.parse_qs(url.query)
                state = (answer.get("state") or [""])[0]
                # Anything else on this computer can reach the port: only this sign-in's state
                # ends the wait, and the listener keeps waiting for it after any other request.
                if not secrets.compare_digest(state.encode(), flow.state.encode()):
                    self.send_error(400)
                    return
                if not flow._came_back.is_set():
                    flow._answer = answer
                    flow._came_back.set()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        return Handler

    def address(self):
        """The address to open in the browser."""
        query = urllib.parse.urlencode({
            "redirect_uri": self.redirect,
            "state": self.state,
            "code_challenge": _challenge(self.verifier),
            "code_challenge_method": "S256",
            "device": self.device,
        })
        return "%s/auth/oauth/%s/app?%s" % (self.base, urllib.parse.quote(self.provider, safe=""), query)

    def wait(self, timeout=WAIT_SECONDS):
        """Waits for the browser, then trades its code for `{"user", "display", "token"}`."""
        thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        thread.start()
        try:
            if not self._came_back.wait(timeout) or self._answer is None:
                raise Cancelled()
        finally:
            self._server.shutdown()
            self._server.server_close()
        code = (self._answer.get("code") or [""])[0]
        if not code:
            raise Refused()
        return _account(self.base, TOKEN_PATH, {
            "code": code, "code_verifier": self.verifier, "redirect_uri": self.redirect,
        })

    def cancel(self):
        """Stops waiting; `wait` then raises Cancelled."""
        self._came_back.set()
