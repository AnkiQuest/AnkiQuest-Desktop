"""Signing in and creating accounts from the desktop add-on, against a stand-in server."""

import ast
import json
import threading
import unittest
from enum import Enum
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from addon_loader import ADDON, load_in_package


def load(name):
    return load_in_package("aq_accounts", name)


class Server(BaseHTTPRequestHandler):
    received = []
    headers = []
    owner_reads = []
    owner = "zoe"

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Server.received.append((self.path, body))
        Server.headers.append(dict(self.headers))
        if self.path == "/api/accounts/tokens" and body["user"] == "two" and body["password"] == "right password":
            self.second_factor(body.get("code"))
        elif self.path == "/api/accounts/tokens" and body["password"] == "right password":
            self.answer(200, {"user": body["user"], "display": "Ana", "token": "device-token"})
        elif self.path == "/api/accounts/tokens":
            self.answer(401, {"error": "Username or password not recognized."})
        elif self.path == "/api/accounts" and body["user"] == "taken":
            self.answer(409, {"error": "That username is taken."})
        elif self.path == "/api/accounts":
            self.answer(201, {"user": body["user"], "display": body.get("display", body["user"]), "token": "first-token"})
        elif self.path == "/api/username/ana":
            if body.get("user") == "taken":
                self.answer(409, {"error": "That username is taken."})
            elif body.get("user") == "stale":
                self.answer(401, {"error": "Sign in first."})
            elif body.get("user") == "drop":
                self.close_connection = True
            elif body.get("user") == "malformed":
                self.answer(200, {"display": "Ana"})
            elif body.get("user") == "broken":
                self.answer(500, {"error": "Internal server error"})
            else:
                self.answer(200, {"user": "zoe", "display": "Ana"})
        elif self.path == "/api/sign-in/ana":
            self.answer(200, {"url": "//other.example/confirm"})
        elif self.path == "/api/display-name/ana":
            if body["display"] == "reserved":
                self.answer(400, {"error": "Choose a different name."})
            else:
                self.answer(200, {"display": body["display"].strip() or "ana"})
        elif self.path.startswith("/api/social/") and Server.social is Server.Social.DROP:
            self.close_connection = True
        elif self.path.startswith("/api/social/"):
            self.answer(200, {"public": bool(body.get("public"))})
        else:
            self.answer(404, None)

    def second_factor(self, code):
        """An account with two-factor authentication on, as docs/mobile-api.md describes it."""
        if code == "123456":
            self.answer(200, {"user": "two", "display": "Two", "token": "device-token"})
        elif code == "locked":
            self.answer(429, {"error": "Too many wrong codes. Try again in 15 minutes.", "second_factor": True})
        elif code is None:
            self.answer(401, {"error": "Enter the code from your authenticator app.", "second_factor": True})
        else:
            self.answer(401, {"error": "That code is not right.", "second_factor": True})

    old_server = False

    class Social(Enum):
        """How the social endpoint answers the visibility action."""

        ANSWER = "answer"
        # The connection drops before an answer: an interrupted update.
        DROP = "drop"

    social = Social.ANSWER

    def do_GET(self):
        if self.path == "/api/accounts/ana":
            self.answer(200, {"user": "ana", "display": "Ana"})
        elif self.path == "/auth/status":
            Server.owner_reads.append(self.headers.get("Authorization"))
            self.answer(200, {"member": {"user": Server.owner}})
        elif self.path == "/api/capabilities" and not Server.old_server:
            self.answer(200, {"version": 1, "features": ["share_cards", "wins", 3], "public_url": "https://anki.example.test"})
        else:
            self.answer(404, None)

    def answer(self, status, body):
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


class AccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = load("client")
        cls.server = HTTPServer(("127.0.0.1", 0), Server)
        cls.base = "http://127.0.0.1:%d/" % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Server.received.clear()
        Server.owner_reads.clear()
        Server.owner = "zoe"

    def test_rename_and_recover_with_the_same_token(self):
        api = self.client.Client(self.base, "ana", "device-token")
        self.assertEqual(api.set_username("zoe", "long password"), "zoe")
        self.assertEqual(Server.received[-1], ("/api/username/ana", {"user": "zoe", "password": "long password"}))
        self.assertEqual(Server.headers[-1]["Authorization"], "Bearer device-token")
        self.assertEqual(api.set_username("zoe", None), "zoe")
        self.assertEqual(Server.received[-1][1], {"user": "zoe"})
        self.assertEqual(api.current_username(), "zoe")
        with self.assertRaisesRegex(self.client.ServerError, "taken"):
            api.set_username("taken", "long password")
        with self.assertRaises(ValueError):
            api.confirm_username("provider")

    def test_ambiguous_rename_recovers_owner_without_replaying_the_write(self):
        api = self.client.Client(self.base, "ana", "device-token")
        for value in ("stale", "drop", "malformed", "broken"):
            with self.subTest(value=value):
                Server.received.clear()
                Server.owner_reads.clear()
                self.assertEqual(api.set_username(value, "long password"), "zoe")
                self.assertEqual(Server.received, [("/api/username/ana", {"user": value, "password": "long password"})])
                self.assertEqual(Server.owner_reads, ["Bearer device-token"])
                self.assertEqual((api.user, api.token), ("ana", "device-token"))

    def test_failed_rename_does_not_invent_an_owner_or_hide_a_refusal(self):
        api = self.client.Client(self.base, "ana", "device-token")
        for owner in ("ana", "", "invalid/name"):
            with self.subTest(owner=owner):
                Server.owner = owner
                with self.assertRaisesRegex(self.client.ServerError, "Sign in first."):
                    api.set_username("stale", "long password")
        self.assertEqual(Server.owner_reads, ["Bearer device-token"] * 3)
        Server.owner_reads.clear()
        Server.owner = "zoe"
        with self.assertRaisesRegex(self.client.ServerError, "taken"):
            api.set_username("taken", "long password")
        self.assertEqual(Server.owner_reads, [])

    def test_display_name_uses_the_signed_in_account_and_keeps_its_identity(self):
        api = self.client.Client(self.base, "ana", "device-token", "es")
        self.assertEqual(api.display_name(), "Ana")
        self.assertEqual(api.set_display_name("Ana María"), "Ana María")
        self.assertEqual(Server.received, [("/api/display-name/ana", {"display": "Ana María"})])
        self.assertEqual(Server.headers[-1]["Authorization"], "Bearer device-token")
        self.assertEqual(api.set_display_name(""), "ana")
        with self.assertRaises(self.client.ServerError) as refused:
            api.set_display_name("reserved")
        self.assertEqual(refused.exception.message, "Choose a different name.")
        self.assertEqual((api.user, api.token), ("ana", "device-token"))
        self.assertIsNone(self.client.Client(self.base, "configured", "token").display_name())

    def test_signing_in_trades_the_password_for_a_device_token(self):
        answer = self.client.sign_in(self.base, "ana", "right password", "Anki desktop (Linux)")
        self.assertEqual(answer["token"], "device-token")
        self.assertEqual(Server.received, [("/api/accounts/tokens", {"user": "ana", "password": "right password", "device": "Anki desktop (Linux)"})])

    def test_a_second_factor_is_asked_for_and_sent_only_then(self):
        with self.assertRaises(self.client.ServerError) as asked:
            self.client.sign_in(self.base, "two", "right password", "Anki desktop")
        self.assertEqual(asked.exception.second_factor, self.client.SecondFactor.ASKED)
        self.assertNotIn("code", Server.received[-1][1], "older servers refuse unknown fields")
        with self.assertRaises(self.client.ServerError) as wrong:
            self.client.sign_in(self.base, "two", "right password", "Anki desktop", code="000000")
        self.assertEqual(wrong.exception.second_factor, self.client.SecondFactor.REFUSED)
        with self.assertRaises(self.client.ServerError) as locked:
            self.client.sign_in(self.base, "two", "right password", "Anki desktop", code="locked")
        self.assertEqual(locked.exception.second_factor, self.client.SecondFactor.LOCKED)
        answer = self.client.sign_in(self.base, "two", "right password", "Anki desktop", code=" 123456 ")
        self.assertEqual(answer["token"], "device-token")
        self.assertEqual(Server.received[-1][1]["code"], "123456")

        # Each refusal has the same words as the website and the app.
        self.assertEqual(
            [self.client.second_factor_text(error.exception) for error in (asked, wrong, locked)],
            ["Enter the code from your authenticator app.", "That code is not right.", "Too many wrong codes. Try again in 15 minutes."],
        )

    def test_other_refusals_say_nothing_about_a_second_factor(self):
        with self.assertRaises(self.client.ServerError) as refused:
            self.client.sign_in(self.base, "two", "wrong", "Anki desktop")
        self.assertEqual(refused.exception.second_factor, self.client.SecondFactor.NONE)
        self.assertIsNone(self.client.second_factor_text(refused.exception))

    def test_refusals_carry_the_status_and_the_servers_message(self):
        with self.assertRaises(self.client.ServerError) as refused:
            self.client.sign_in(self.base, "ana", "wrong", "Anki desktop")
        self.assertEqual((refused.exception.status, refused.exception.message), (401, "Username or password not recognized."))
        with self.assertRaises(self.client.ServerError) as taken:
            self.client.sign_up(self.base, "taken", "long enough pw", "", "Anki desktop")
        self.assertEqual(taken.exception.status, 409)

    def test_player_requests_carry_the_token_language_and_the_servers_refusal(self):
        api = self.client.Client(self.base, "ana", "device-token", "es")
        with self.assertRaises(self.client.ServerError) as refused:
            api._request("/api/accounts/tokens", {"user": "ana", "password": "wrong"})
        self.assertEqual((refused.exception.status, str(refused.exception)), (401, "Username or password not recognized."))
        headers = Server.headers[-1]
        self.assertEqual((headers["Authorization"], headers["Accept-Language"]), ("Bearer device-token", "es"))

    def test_capabilities_are_read_and_an_older_server_refuses(self):
        api = self.client.Client(self.base, "ana", "device-token")
        self.assertEqual((frozenset({"share_cards", "wins"}), "https://anki.example.test"), api.server_info())
        Server.old_server = True
        try:
            with self.assertRaises(self.client.ServerError):
                api.server_info()
        finally:
            Server.old_server = False

    def test_a_refusal_without_words_still_names_its_status(self):
        with self.assertRaises(self.client.ServerError) as missing:
            self.client.request_json(self.base + "nowhere", {})
        self.assertEqual((missing.exception.status, missing.exception.message, str(missing.exception)), (404, "", "HTTP Error 404"))

    def test_signing_up_sends_the_display_name_only_when_given(self):
        self.client.sign_up(self.base, "ana", "long enough pw", "", "Anki desktop")
        self.client.sign_up(self.base, "bo", "long enough pw", "Bo", "Anki desktop")
        self.assertNotIn("display", Server.received[0][1])
        self.assertEqual(Server.received[1][1]["display"], "Bo")

    def test_account_passwords_never_leave_over_public_http(self):
        for base in (
            "http://anki.example.test",
            "http://home.local.example.test",
            "http://localhost@anki.example.test",
            "http://172.32.0.1",
            "http://[2606:4700::1111]",
        ):
            with self.subTest(base=base), patch.object(self.client, "request_json") as request:
                with self.assertRaises(ValueError):
                    self.client.sign_in(base, "ana", "password", "Anki desktop")
                with self.assertRaises(ValueError):
                    self.client.sign_up(base, "ana", "password", "", "Anki desktop")
                request.assert_not_called()

    def test_account_passwords_can_use_https_or_local_addresses(self):
        for base in (
            "https://anki.example.test/ankiquest",
            "http://localhost.:8080",
            "http://anki.local:8080",
            "http://127.3.2.1",
            "http://10.0.2.2",
            "http://172.16.0.2",
            "http://192.168.0.2",
            "http://[::1]",
            "http://[fd00::2]",
        ):
            with self.subTest(base=base), patch.object(self.client, "request_json") as request:
                self.client.sign_in(base, "ana", "password", "Anki desktop")
                request.assert_called_once_with(
                    base + "/api/accounts/tokens",
                    {"user": "ana", "password": "password", "device": "Anki desktop"},
                )

    def test_the_deck_list_invites_unconnected_players_to_sign_in(self):
        board = load("board")
        self.assertIn("pycmd('ankiquest:account')", board.welcome())
        self.assertIn("Inicia sesión", board.welcome(lambda text: load("language").tr(text, "es")))


class SpanishCoverage(unittest.TestCase):
    def test_every_desktop_label_has_a_spanish_translation(self):
        spanish = load("language").SPANISH
        labels = {
            node.args[0].value
            for path in ADDON.glob("*.py")
            for node in ast.walk(ast.parse(path.read_text("utf-8")))
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", None) in ("tr", "translate")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        }
        missing = sorted(labels - set(spanish))
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
