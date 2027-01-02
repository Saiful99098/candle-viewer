import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import license_system as lic


class LicenseStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = lic.LicenseStore(
            db_path=os.path.join(self.tmp.name, "licenses.db"),
            database_url="")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_auth_and_hash_only_storage(self):
        raw, row = self.store.create_key("Trader Rahim", days=30)
        self.assertTrue(raw.startswith("bfp_live_"))
        self.assertNotIn(raw, str(row))  # only the hash is stored
        got, err = self.store.authenticate(raw)
        self.assertIsNone(err)
        self.assertEqual(got["buyer"], "Trader Rahim")
        self.assertEqual(got["requests_today"], 1)
        _, err = self.store.authenticate("bfp_live_wrong")
        self.assertEqual(err["error"], "invalid_api_key")
        _, err = self.store.authenticate("")
        self.assertEqual(err["error"], "api_key_required")

    def test_revoke_reactivate_renew(self):
        raw, row = self.store.create_key("Signal BD", days=7)
        self.store.set_revoked(row["id"], True)
        _, err = self.store.authenticate(raw)
        self.assertEqual(err["error"], "api_key_revoked")
        renewed = self.store.renew(row["id"], 30)  # renew un-revokes
        self.assertEqual(lic.LicenseStore.status_of(renewed), "Active")
        _, err = self.store.authenticate(raw)
        self.assertIsNone(err)

    def test_expired_key_blocked(self):
        raw, row = self.store.create_key("Old Buyer", days=30)
        past = lic._iso(lic._now() - timedelta(days=1))
        self.store._exec(
            "UPDATE api_licenses SET expires_at=? WHERE id=?",
            (past, row["id"]))
        _, err = self.store.authenticate(raw)
        self.assertEqual(err["error"], "api_key_expired")
        # Renewing an expired key extends from today, not the old expiry.
        renewed = self.store.renew(row["id"], 30)
        self.assertEqual(lic.LicenseStore.status_of(renewed), "Active")

    def test_rate_and_daily_limits(self):
        raw, row = self.store.create_key(
            "FX Lab", days=30, rate_per_min=2, daily_limit=100)
        self.assertIsNone(self.store.authenticate(raw)[1])
        self.assertIsNone(self.store.authenticate(raw)[1])
        _, err = self.store.authenticate(raw)
        self.assertEqual(err["error"], "rate_limit_exceeded")

        raw2, _ = self.store.create_key(
            "Demo", days=30, rate_per_min=1000, daily_limit=1)
        self.assertIsNone(self.store.authenticate(raw2)[1])
        _, err = self.store.authenticate(raw2)
        self.assertEqual(err["error"], "daily_limit_exceeded")

    def test_psycopg2_style_connection_without_execute(self):
        # Regression: psycopg2 connections have no .execute() shortcut
        # (sqlite3 does) — production raised AttributeError on every
        # license DB call. Simulate that shape over the same SQLite file.
        db_path = os.path.join(self.tmp.name, "licenses.db")

        class Psycopg2LikeConnection:
            def __init__(self):
                self._conn = sqlite3.connect(db_path)
            # deliberately no execute() method, like psycopg2
            def cursor(self):
                return self._conn.cursor()
            def commit(self):
                self._conn.commit()
            def rollback(self):
                self._conn.rollback()
            def close(self):
                self._conn.close()

        self.assertFalse(hasattr(Psycopg2LikeConnection(), "execute"))
        self.store._connect = Psycopg2LikeConnection
        self.store._init_db()  # CREATE TABLE path
        raw, row = self.store.create_key("PG Buyer", days=30)
        got, err = self.store.authenticate(raw)
        self.assertIsNone(err)
        self.assertEqual(got["buyer"], "PG Buyer")
        self.assertEqual(len(self.store.list_keys()), 1)
        self.store.set_revoked(row["id"], True)
        _, err = self.store.authenticate(raw)
        self.assertEqual(err["error"], "api_key_revoked")

    def test_admin_cookie_and_csrf(self):
        os.environ["LICENSE_ADMIN_PASSWORD"] = "test-admin-pw"
        try:
            cookie = lic.make_admin_cookie()
            self.assertTrue(lic.valid_admin_cookie(cookie))
            self.assertFalse(lic.valid_admin_cookie(cookie + "x"))
            self.assertFalse(lic.valid_admin_cookie(""))
            self.assertEqual(lic.csrf_token(cookie), lic.csrf_token(cookie))
        finally:
            del os.environ["LICENSE_ADMIN_PASSWORD"]


if __name__ == "__main__":
    unittest.main()
