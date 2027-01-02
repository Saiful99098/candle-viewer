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

    def test_login_page_always_has_admin_option_and_glass(self):
        # Logged out: admin password form is on the login page.
        page = lic.login_html()
        self.assertIn('action="/admin/login"', page)
        self.assertIn("Admin Login", page)
        self.assertIn('href="/admin"', page)
        # Already admin: option becomes Open Admin Panel + Logout,
        # it never disappears.
        page = lic.login_html(is_admin=True)
        self.assertIn("Open Admin Panel", page)
        self.assertIn('href="/admin/logout"', page)
        # Candle-viewer dark glass theme markers.
        for marker in ("backdrop-filter:blur(14px)", "#0a0a0c",
                       "#10b981", "radial-gradient"):
            self.assertIn(marker, page)

    def test_admin_page_buttons_are_real_forms_and_nav(self):
        raw, row = self.store.create_key("Glass Buyer", days=30)
        page = lic.admin_html(self.store, "csrf-test", new_key=raw)
        # Every action is a plain form post (works without JS/prompt).
        for action in ("renew", "revoke", "limits"):
            self.assertIn(
                f'action="/admin/keys/{row["id"]}/{action}"', page)
        self.assertIn('name="csrf" value="csrf-test"', page)
        self.assertIn('id="copyKey"', page)
        self.assertIn('id="clearSearch"', page)
        # Nav goes to real places/sections, no dead duplicate links.
        for href in ('href="/"', 'href="#keys"', 'href="#create"',
                     'href="#usage"', 'href="#secure"',
                     'href="/admin/logout"'):
            self.assertIn(href, page)
        self.assertNotIn("onclick=\"act(", page)
        self.assertNotIn(">Licenses</a>", page)
        # Dark glass like the candle viewer.
        self.assertIn("backdrop-filter:blur(14px)", page)
        self.assertIn("rgba(255,255,255,.045)", page)
        # Revoked key offers Reactivate instead of Revoke.
        self.store.set_revoked(row["id"], True)
        page = lic.admin_html(self.store, "csrf-test")
        self.assertIn(
            f'action="/admin/keys/{row["id"]}/reactivate"', page)

    def test_viewer_header_admin_link_when_license_on(self):
        import view_candles as vc
        os.environ["LICENSE_ADMIN_PASSWORD"] = "test-admin-pw"
        try:
            page = vc.page_html("BTCUSD_otc", "2027-01-02",
                                ["BTCUSD_otc"], [])
            self.assertIn('href="/admin"', page)
            self.assertIn(">Admin</a>", page)
        finally:
            del os.environ["LICENSE_ADMIN_PASSWORD"]
        page = vc.page_html("BTCUSD_otc", "2027-01-02",
                            ["BTCUSD_otc"], [])
        self.assertNotIn(">Admin</a>", page)

    def test_private_key_one_ip_only_public_many_ip(self):
        raw, row = self.store.create_key("Private Buyer", key_type="private")
        self.assertEqual(row["key_type"], "private")
        # First IP binds, same IP keeps working, other IP refused —
        # also on count_request=False (viewer login / license check).
        self.assertIsNone(self.store.authenticate(
            raw, client_ip="1.2.3.4")[1])
        self.assertIsNone(self.store.authenticate(
            raw, client_ip="1.2.3.4")[1])
        _, err = self.store.authenticate(raw, client_ip="5.6.7.8")
        self.assertEqual(err["error"], "api_key_ip_mismatch")
        _, err = self.store.authenticate(
            raw, count_request=False, client_ip="5.6.7.8")
        self.assertEqual(err["error"], "api_key_ip_mismatch")
        self.assertEqual(self.store.get(row["id"])["bound_ip"], "1.2.3.4")
        # Admin reset: next IP binds instead.
        self.store.reset_bound_ip(row["id"])
        self.assertIsNone(self.store.authenticate(
            raw, client_ip="5.6.7.8")[1])
        _, err = self.store.authenticate(raw, client_ip="1.2.3.4")
        self.assertEqual(err["error"], "api_key_ip_mismatch")
        # Admin switches to public: many IPs, binding cleared.
        self.store.set_key_type(row["id"], "public")
        self.assertEqual(self.store.get(row["id"])["bound_ip"], "")
        self.assertIsNone(self.store.authenticate(
            raw, client_ip="1.2.3.4")[1])
        self.assertIsNone(self.store.authenticate(
            raw, client_ip="9.9.9.9")[1])
        # Public by default; bogus type falls back to public.
        raw2, row2 = self.store.create_key("Public Buyer")
        self.assertEqual(row2["key_type"], "public")
        self.assertIsNone(self.store.authenticate(
            raw2, client_ip="1.1.1.1")[1])
        self.assertIsNone(self.store.authenticate(
            raw2, client_ip="2.2.2.2")[1])
        _, row3 = self.store.create_key("Bogus", key_type="whatever")
        self.assertEqual(row3["key_type"], "public")

    def test_old_table_migrates_to_public(self):
        # Table as created before key types existed.
        db_path = os.path.join(self.tmp.name, "old.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE api_licenses (id INTEGER PRIMARY KEY "
            "AUTOINCREMENT, buyer TEXT NOT NULL, key_hash TEXT NOT NULL "
            "UNIQUE, key_prefix TEXT NOT NULL, plan_days INTEGER NOT NULL "
            "DEFAULT 30, created_at TEXT NOT NULL, expires_at TEXT NOT "
            "NULL, revoked INTEGER NOT NULL DEFAULT 0, rate_per_min "
            "INTEGER NOT NULL DEFAULT 60, daily_limit INTEGER NOT NULL "
            "DEFAULT 10000, requests_today INTEGER NOT NULL DEFAULT 0, "
            "requests_day TEXT NOT NULL DEFAULT '', total_requests "
            "INTEGER NOT NULL DEFAULT 0, last_used_at TEXT)")
        conn.commit()
        conn.close()
        store = lic.LicenseStore(db_path=db_path, database_url="")
        raw, row = store.create_key("Migrated", key_type="private")
        self.assertEqual(row["key_type"], "private")
        self.assertIsNone(store.authenticate(raw, client_ip="1.2.3.4")[1])

    def test_admin_chooses_key_type_in_ui(self):
        raw, row = self.store.create_key("Type Buyer", key_type="private")
        self.store.authenticate(raw, client_ip="1.2.3.4")
        page = lic.admin_html(self.store, "csrf-test")
        self.assertIn('name="key_type"', page)
        self.assertIn("Private (1 IP only)", page)
        self.assertIn("Public (many IP)", page)
        self.assertIn("Private · 1 IP", page)
        self.assertIn("1.2.3.4", page)
        self.assertIn(f'action="/admin/keys/{row["id"]}/type"', page)
        self.assertIn(f'action="/admin/keys/{row["id"]}/reset_ip"', page)
        self.assertIn("Save Type", page)
        self.assertIn("Reset IP", page)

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

    def test_usage_graph_expiry_alert_copy_and_tidy_actions(self):
        raw, row = self.store.create_key("Soon Buyer", days=3)
        raw2, row2 = self.store.create_key("Safe Buyer", days=90)
        for _ in range(3):
            self.assertIsNone(self.store.authenticate(raw)[1])
        series = self.store.usage_series(14)
        self.assertEqual(len(series), 14)
        self.assertEqual(series[-1]["requests"], 3)
        alerts = self.store.expiry_alerts(7)
        self.assertEqual([a["buyer"] for a in alerts], ["Soon Buyer"])
        page = lic.admin_html(self.store, "csrf-test", new_key=raw2)
        for marker in ("Usage Graph", "Expiry Alert", "Soon Buyer",
                       'class="graph"', 'class="bar today"',
                       'data-copy="' + raw2 + '"', "Copy Key",
                       'class="key-cell"', 'class="used-bar',
                       'class="row-main"', "d left", "toast"):
            self.assertIn(marker, page)
        # Expired keys alert too; revoked keys do not.
        past = lic._iso(lic._now() - timedelta(days=1))
        self.store._exec(
            "UPDATE api_licenses SET expires_at=? WHERE id=?",
            (past, row2["id"]))
        self.assertEqual(
            {a["buyer"] for a in self.store.expiry_alerts(7)},
            {"Soon Buyer", "Safe Buyer"})
        self.store.set_revoked(row2["id"], True)
        self.assertEqual(
            [a["buyer"] for a in self.store.expiry_alerts(7)],
            ["Soon Buyer"])

    def test_favicon_logo_and_table_fit(self):
        self.store.create_key("Fit Buyer", days=30)
        for page in (lic.admin_html(self.store, "csrf-test"),
                     lic.login_html()):
            self.assertIn('rel="icon"', page)
            self.assertIn("BF", lic.FAVICON_SVG)
        page = lic.admin_html(self.store, "csrf-test")
        # Stacked cells + compact grid actions: table fits the panel,
        # Actions boxes are not cut in half at the right edge.
        for marker in ("TYPE / STATUS", "PLAN / EXPIRY",
                       'class="stack"', 'class="grid2"',
                       'class="type-form"', "table{min-width:0}",
                       ".actions{min-width:248px;width:248px}"):
            self.assertIn(marker, page)
        self.assertNotIn("min-width:330px", page)
        import view_candles as vc
        self.assertIn("/favicon.ico", open(vc.__file__).read())
        # Viewer: only the Little Matrix header sticks; the asset
        # search bar and asset head scroll away with the page.
        self.assertIn(".hero{position:sticky", vc.CSS)
        self.assertIn(".controls{position:relative;top:auto", vc.CSS)
        self.assertIn(".asset-head{position:relative;top:auto}", vc.CSS)
        self.assertNotIn(".controls{position:sticky", vc.CSS)

    def test_viewer_premium_polish_css(self):
        import view_candles as vc
        for marker in ("premium polish", "prefers-reduced-motion",
                       "focus-visible", ".stat:hover"):
            self.assertIn(marker, vc.CSS)


if __name__ == "__main__":
    unittest.main()
