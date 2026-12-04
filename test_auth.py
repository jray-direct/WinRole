import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as appmod
import db


class LocalIdentityTests(unittest.TestCase):
    def test_blank_name_is_the_existing_local_owner(self):
        with patch.dict(os.environ, {"JOBSCRAPER_LOCAL_EMAIL": ""}, clear=False):
            os.environ.pop("JOBSCRAPER_LOCAL_EMAIL", None)
            identity = appmod.local_identity("   ")
        self.assertEqual(identity["sub"], db.LOCAL_EXTERNAL_ID)
        self.assertEqual(identity["name"], "Local")
        self.assertIsNone(identity["email"])

    def test_blank_name_keeps_an_optional_email(self):
        with patch.dict(os.environ, {"JOBSCRAPER_LOCAL_EMAIL": "me@example.com"}):
            identity = appmod.local_identity("")
        self.assertEqual(identity["sub"], db.LOCAL_EXTERNAL_ID)
        self.assertEqual(identity["email"], "me@example.com")
        self.assertEqual(identity["name"], "me@example.com")

    def test_named_profile_is_separate_from_the_owner(self):
        identity = appmod.local_identity("Alex")
        self.assertEqual(identity["sub"], "local:alex")
        self.assertEqual(identity["name"], "Alex")
        self.assertIsNone(identity["email"])
        self.assertEqual(appmod.local_identity("  Alex  ")["sub"], "local:alex")

    def test_name_without_ascii_still_gets_its_own_id(self):
        identity = appmod.local_identity("日本語")
        self.assertTrue(identity["sub"].startswith("local:"))
        self.assertNotEqual(identity["sub"], db.LOCAL_EXTERNAL_ID)


class LocalAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "auth.db"
        self.db_patch = patch.object(db, "DB_PATH", self.path)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        appmod.app.config["TESTING"] = True
        self.client = appmod.app.test_client()

    def test_local_mode_is_opt_in(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOBSCRAPER_AUTH", None)
            self.assertFalse(appmod.local_mode())
        with patch.dict(os.environ, {"JOBSCRAPER_AUTH": " local "}):
            self.assertTrue(appmod.local_mode())
        with patch.dict(os.environ, {"JOBSCRAPER_AUTH": "cognito"}):
            self.assertFalse(appmod.local_mode())

    def test_without_the_flag_a_posted_name_does_not_sign_in(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JOBSCRAPER_AUTH", None)
            with patch.object(appmod, "_client_secret", return_value=""):
                response = self.client.post("/login", data={"name": "Alex"})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Cognito", response.data)
        self.assertNotIn(b"Sign in on this computer", response.data)
        with self.client.session_transaction() as sess:
            self.assertNotIn("user", sess)

    def test_blank_name_reopens_the_saved_profile(self):
        with patch.dict(os.environ, {"JOBSCRAPER_AUTH": "local", "JOBSCRAPER_LOCAL_EMAIL": ""}):
            os.environ.pop("JOBSCRAPER_LOCAL_EMAIL", None)
            page = self.client.get("/login")
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"Sign in on this computer", page.data)

            blocked = self.client.get("/profile")
            self.assertEqual(blocked.status_code, 302)
            self.assertIn("/login", blocked.headers["Location"])

            signed_in = self.client.post("/login", data={"name": ""})
            self.assertEqual(signed_in.status_code, 302)
            with self.client.session_transaction() as sess:
                self.assertEqual(sess["user"]["sub"], db.LOCAL_EXTERNAL_ID)

            saved = self.client.post(
                "/profile",
                data={"years": "4", "clearance": "none", "remote_pref": "any"},
                follow_redirects=True,
            )
            self.assertEqual(saved.status_code, 200)
            self.assertIn(b'value="4"', saved.data)
            self.assertIn(b"Sign out", saved.data)

            self.client.get("/logout")
            with self.client.session_transaction() as sess:
                self.assertNotIn("user", sess)

            self.client.post("/login", data={"name": "Alex"})
            other = self.client.get("/profile")
            self.assertEqual(other.status_code, 200)
            self.assertNotIn(b'value="4"', other.data)
            self.assertIn(b"Alex", other.data)

            self.client.get("/logout")
            self.client.post("/login", data={"name": "  "})
            again = self.client.get("/profile")
            self.assertIn(b'value="4"', again.data)

    def test_callback_in_local_mode_returns_to_the_name_page(self):
        with patch.dict(os.environ, {"JOBSCRAPER_AUTH": "local"}):
            response = self.client.get("/auth/callback")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
