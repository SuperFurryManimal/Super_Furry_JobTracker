"""The password store wrapper, against an in-memory keyring (never the real one)."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"  # never touch the real password store
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import keyring  # noqa: E402
from keyring.backend import KeyringBackend  # noqa: E402
from keyring.backends import fail  # noqa: E402

from tracker import keychain  # noqa: E402


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.items = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        del self.items[(service, username)]


class KeychainTest(unittest.TestCase):
    def setUp(self):
        self.before = keyring.get_keyring()
        self.store = MemoryKeyring()
        keyring.set_keyring(self.store)

    def tearDown(self):
        keyring.set_keyring(self.before)

    def test_save_load_delete(self):
        self.assertTrue(keychain.available())
        keychain.save("me@example.com", "abcd efgh")
        self.assertEqual(keychain.load("me@example.com"), "abcd efgh")
        keychain.save("reed", "k1", service="Job Tracker (job search)")
        self.assertEqual(keychain.load("reed", service="Job Tracker (job search)", env_var=None), "k1")
        keychain.delete("me@example.com")
        keychain.delete("me@example.com")  # deleting twice is fine
        self.assertIsNone(keychain.load("me@example.com"))

    def test_environment_variable_wins(self):
        keychain.save("me@example.com", "stored")
        with mock.patch.dict(os.environ, {"JOBTRACKER_MAIL_PASSWORD": "from-env"}):
            self.assertEqual(keychain.load("me@example.com"), "from-env")

    def test_no_password_store(self):
        keyring.set_keyring(fail.Keyring())
        self.assertFalse(keychain.available())
        self.assertIsNone(keychain.load("me@example.com"))
        with self.assertRaises(RuntimeError):
            keychain.save("me@example.com", "x")


if __name__ == "__main__":
    unittest.main()
