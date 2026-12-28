"""The token this computer signed in with is kept in its own file, not in the configuration."""

import json
import os
import stat

from test_addon_uploads import HeldTasks as _HeldTasks


class KeptToken(_HeldTasks):
    def test_a_token_in_the_configuration_moves_to_its_own_file(self):
        self.settings["token"] = "old-token"

        self.assertEqual("old-token", self.addon.config()["token"])
        self.assertNotIn("old-token", json.dumps(self.settings))
        self.assertEqual("old-token", self.addon.credential.read())

    def test_saving_settings_keeps_the_token_out_of_the_configuration(self):
        self.addon.save_config({"token": "new-token", "notify_rank": False})

        self.assertNotIn("token", self.settings)
        self.assertFalse(self.settings["notify_rank"])
        self.assertEqual("new-token", self.addon.config()["token"])

    def test_signing_out_removes_the_file(self):
        self.addon.save_config({"token": "new-token"})
        self.addon.save_config({"url": "", "user": "", "token": ""})

        self.assertFalse(self.addon.credential.PATH.exists())
        self.assertEqual("", self.addon.config()["token"])

    def test_only_this_account_on_the_computer_reads_the_file(self):
        if os.name != "posix":
            self.skipTest("file modes are POSIX")
        self.addon.save_config({"token": "new-token"})

        self.assertEqual(0o600, stat.S_IMODE(self.addon.credential.PATH.stat().st_mode))

    def test_an_unreadable_file_means_signed_out(self):
        self.addon.config()
        self.addon.credential.PATH.parent.mkdir(parents=True, exist_ok=True)
        self.addon.credential.PATH.write_text("not json", encoding="utf-8")

        self.assertEqual("", self.addon.config()["token"])
