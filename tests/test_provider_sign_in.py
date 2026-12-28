"""Signing in with a provider: the browser comes back to a loopback port with a one-time code,
which only this add-on's verifier trades for a token."""

import base64
import hashlib
import json
import socket
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from unittest.mock import Mock

from addon_loader import fake_anki, load_in_package

provider_sign_in = load_in_package("provider_sign_in_test", "provider_sign_in")


class Server(BaseHTTPRequestHandler):
    """The parts of AnkiQuest-Server this flow talks to."""

    features = ["provider_sign_in"]
    providers = ["google", "github", "mastodon"]
    traded = []

    def do_GET(self):
        self.answer(200, {"version": 1, "features": self.features, "sign_in_providers": self.providers})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Server.traded.append(body)
        self.answer(200, {"user": "ana", "display": "Ana", "token": "new-token"})

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ProviderSignIn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Server)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        fake_anki(self, Mock())
        Server.traded.clear()

    def test_buttons_show_the_providers_the_server_names_and_this_add_on_knows(self):
        self.assertEqual(["google", "github"], provider_sign_in.providers(self.base))
        Server.features = ["devices"]
        self.addCleanup(setattr, Server, "features", ["provider_sign_in"])
        self.assertEqual([], provider_sign_in.providers(self.base))

    def test_the_browser_starts_at_the_server_with_a_challenge_for_a_loopback_address(self):
        flow = provider_sign_in.Flow(self.base, "github", "Anki desktop (Linux)")
        self.addCleanup(flow.cancel)
        address = urllib.parse.urlsplit(flow.address())
        self.assertEqual("/auth/oauth/github/app", address.path)
        query = dict(urllib.parse.parse_qsl(address.query))
        self.assertRegex(query["redirect_uri"], r"^http://127\.0\.0\.1:\d+/callback$")
        expected = base64.urlsafe_b64encode(hashlib.sha256(flow.verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(expected, query["code_challenge"])
        self.assertEqual("S256", query["code_challenge_method"])
        self.assertEqual(flow.state, query["state"])
        self.assertEqual("Anki desktop (Linux)", query["device"])
        self.assertLessEqual(43, len(flow.verifier))

    def come_back(self, flow, query):
        """The browser returns to the add-on's loopback address."""
        def browser():
            url = flow.redirect + "?" + urllib.parse.urlencode(query)
            with urllib.request.urlopen(url, timeout=10) as page:
                self.assertIn(b"go back to Anki", page.read())

        thread = threading.Thread(target=browser)
        thread.start()
        self.addCleanup(thread.join)

    def test_the_code_the_browser_brings_back_is_traded_with_the_verifier(self):
        flow = provider_sign_in.Flow(self.base, "google", "Anki desktop (Linux)")
        self.come_back(flow, {"code": "one-time", "state": flow.state})
        answer = flow.wait(timeout=10)
        self.assertEqual("new-token", answer["token"])
        self.assertEqual(
            [{"code": "one-time", "code_verifier": flow.verifier, "redirect_uri": flow.redirect}],
            Server.traded,
        )

    def test_another_state_first_is_refused_and_the_real_answer_still_signs_in(self):
        flow = provider_sign_in.Flow(self.base, "google", "Anki desktop (Linux)")
        waited = {}
        thread = threading.Thread(target=lambda: waited.update(answer=flow.wait(timeout=10)))
        thread.start()
        self.addCleanup(thread.join)
        # A stalled connection does not hold the port for the browser.
        idle = socket.create_connection(("127.0.0.1", flow._server.server_port))
        self.addCleanup(idle.close)
        for query in ({"code": "forged", "state": "someone-else"}, {"code": "forged"}):
            url = flow.redirect + "?" + urllib.parse.urlencode(query)
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(url, timeout=10)
            refused.exception.close()
            self.assertEqual(400, refused.exception.code)
        self.come_back(flow, {"code": "one-time", "state": flow.state})
        thread.join(timeout=10)
        self.assertEqual("new-token", waited["answer"]["token"])
        self.assertEqual(["one-time"], [traded["code"] for traded in Server.traded])

    def test_this_sign_ins_state_without_a_code_is_refused_without_asking_the_server(self):
        flow = provider_sign_in.Flow(self.base, "google", "Anki desktop (Linux)")
        self.come_back(flow, {"state": flow.state})
        with self.assertRaises(provider_sign_in.Refused):
            flow.wait(timeout=10)
        self.assertEqual([], Server.traded)

    def test_closing_the_dialog_stops_waiting(self):
        flow = provider_sign_in.Flow(self.base, "google", "Anki desktop (Linux)")
        flow.cancel()
        with self.assertRaises(provider_sign_in.Cancelled):
            flow.wait(timeout=10)
        self.assertEqual([], Server.traded)


if __name__ == "__main__":
    unittest.main()
