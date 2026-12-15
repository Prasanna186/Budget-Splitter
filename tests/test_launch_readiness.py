"""Launch checks using a disposable SQLite database and a mock mail provider."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import re
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from starlette.applications import Starlette
from expense_splitter import server as appcode


class LaunchChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        database_url = ""
        test_postgres = os.environ.get("TEST_POSTGRES_URL", "")
        if test_postgres:
            # This must point to a disposable test database, never production.
            import psycopg
            from psycopg import sql
            from psycopg.conninfo import make_conninfo
            schema = "launch_test_" + uuid.uuid4().hex
            with psycopg.connect(test_postgres, autocommit=True) as connection:
                connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

            def remove_schema():
                with psycopg.connect(test_postgres, autocommit=True) as connection:
                    connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

            self.addCleanup(remove_schema)
            database_url = make_conninfo(test_postgres, options="-c search_path=" + schema)
        for context in (
            patch.dict(os.environ, {
                "EXPENSE_SPLITTER_REQUIRE_EMAIL_VERIFICATION": "1",
                "EXPENSE_SPLITTER_EMAIL_FROM": "Budget Splitter <sender@example.com>",
                "EXPENSE_SPLITTER_BREVO_API_KEY": "mock",
                "EXPENSE_SPLITTER_PUBLIC_URL": "https://example.com",
            }, clear=True),
            patch.object(appcode, "DATABASE_URL", database_url),
            patch.object(appcode, "DATABASE_FILE", Path(self.temp.name) / "test.sqlite3"),
            patch.object(appcode, "_db_initialized", False),
            patch.object(appcode, "_auth_attempts", {}),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.messages = []
        mail = patch.object(appcode, "_deliver_email", side_effect=lambda *args: self.messages.append(args))
        mail.start()
        self.addCleanup(mail.stop)
        self.app = Starlette(routes=appcode._web_routes())
        self.app.add_middleware(appcode._BearerAuthMiddleware, token="test-admin-token")

    async def request(self, method, path, body=None, token=None, extra_headers=()):
        parsed = urlsplit(path)
        path = parsed.path
        data = json.dumps(body or {}).encode()
        headers = [(b"host", b"example.com"), (b"content-type", b"application/json")]
        if token:
            headers.append((b"authorization", ("Bearer " + token).encode()))
        headers.extend(extra_headers)
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                 "method": method, "scheme": "https", "path": path, "raw_path": path.encode(),
                 "query_string": parsed.query.encode(), "headers": headers, "client": ("127.0.0.1", 1234),
                 "server": ("example.com", 443)}
        sent = False
        messages = []

        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": data, "more_body": False}

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        self.last_headers = dict(next(m["headers"] for m in messages if m["type"] == "http.response.start"))
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
        return status, json.loads(payload) if payload else {}

    def mail_token(self, purpose):
        return re.search(r"token=([A-Za-z0-9_-]+)", self.messages[-1][2]).group(1)

    async def account(self, name):
        email = name.lower() + "@example.com"
        password = "strong-test-password"
        status, body = await self.request("POST", "/api/auth/register",
                                          {"display_name": name, "email": email, "password": password})
        self.assertEqual(status, 202, body)
        self.assertTrue(body["verification_required"])
        token = self.mail_token("verify")
        status, body = await self.request("POST", "/api/auth/verify", {"token": token, "password": password})
        self.assertEqual(status, 200, body)
        status, body = await self.request("POST", "/api/auth/login", {"email": email, "password": password})
        self.assertEqual(status, 200, body)
        return body["token"]

    async def test_open_signup_still_requires_email_verification(self):
        os.environ["EXPENSE_SPLITTER_REGISTRATION_CODE"] = "legacy-code"
        status, body = await self.request("POST", "/api/auth/register", {
            "display_name": "New User", "email": "new@example.com", "password": "strong-test-password"
        })
        self.assertEqual(status, 202, body)
        self.assertTrue(body["verification_required"])
        self.assertNotIn("token", body)
        self.assertEqual(len(self.messages), 1)

    async def test_account_recovery_and_deletion(self):
        session = await self.account("Owner")
        status, _ = await self.request("POST", "/api/auth/forgot", {"email": "owner@example.com"})
        self.assertEqual(status, 200)
        token = self.mail_token("reset")
        status, _ = await self.request("POST", "/api/auth/reset", {"token": token, "password": "new-strong-password"})
        self.assertEqual(status, 200)
        status, _ = await self.request("POST", "/api/auth/reset", {"token": token, "password": "new-strong-password"})
        self.assertEqual(status, 400)
        status, _ = await self.request("GET", "/api/trips", token=session)
        self.assertEqual(status, 401)
        status, body = await self.request("POST", "/api/auth/login", {"email": "owner@example.com", "password": "new-strong-password"})
        self.assertEqual(status, 200)
        status, _ = await self.request("POST", "/api/account/delete",
                                       {"password": "new-strong-password", "confirmation": "DELETE MY ACCOUNT"}, body["token"])
        self.assertEqual(status, 200)
        status, _ = await self.request("GET", "/api/trips", token=body["token"])
        self.assertEqual(status, 401)

    async def test_roles_expenses_and_settlement(self):
        owner, editor, viewer, outsider = [await self.account(n) for n in ("Owner", "Editor", "Viewer", "Outsider")]
        status, body = await self.request("POST", "/api/trips",
                                           {"name": "Test trip", "participants": ["Owner", "Editor", "Viewer"], "currency": "USD"}, owner)
        self.assertEqual(status, 201, body)
        base = "/api/trips/" + body["trip_id"]
        for name, role, session in (("Editor", "editor", editor), ("Viewer", "viewer", viewer)):
            status, invite = await self.request("POST", base + "/invites",
                                                 {"participant_name": name, "role": role, "email": name.lower() + "@example.com"}, owner)
            self.assertEqual(status, 201, invite)
            token = urlsplit(invite["invite_url"]).fragment.removeprefix("invite=")
            status, body = await self.request("POST", "/api/invites/accept", {"token": token}, session)
            self.assertEqual(status, 200, body)
        expense = {"description": "Lunch", "amount": "10.00", "paid_by": "Owner",
                   "client_request_id": "unique-test-expense"}
        self.assertEqual((await self.request("GET", base + "/expenses", token=outsider))[0], 403)
        self.assertEqual((await self.request("GET", base + "/expenses", token=viewer))[0], 200)
        self.assertEqual((await self.request("POST", base + "/expenses", expense, viewer))[0], 403)
        self.assertEqual((await self.request("GET", base + "/contacts", token=editor))[0], 403)
        self.assertEqual((await self.request("POST", base + "/invites", {}, editor))[0], 403)
        status, first = await self.request("POST", base + "/expenses", expense, editor)
        self.assertEqual(status, 201, first)
        status, retry = await self.request("POST", base + "/expenses", expense, editor)
        self.assertEqual(status, 200, retry)
        self.assertEqual(first["expense_id"], retry["expense_id"])
        status, balances = await self.request("GET", base + "/balances", token=owner)
        self.assertEqual(status, 200, balances)
        self.assertEqual(balances["balances"], {"Owner": "USD 6.66", "Editor": "USD -3.33", "Viewer": "USD -3.33"})
        status, _ = await self.request("POST", base + "/settlements",
                                       {"paid_by": "Editor", "paid_to": "Owner", "amount": "3.33"}, editor)
        self.assertIn(status, (200, 201))
        self.assertEqual((await self.request("POST", base + "/settlements",
                                              {"paid_by": "Editor", "paid_to": "Owner", "amount": "3.34"}, editor))[0], 400)
        status, dashboard = await self.request("GET", "/api/trips?summary=1", token=owner)
        self.assertEqual(status, 200, dashboard)
        trip_id = base.rsplit("/", 1)[1]
        self.assertEqual(dashboard["summaries"][trip_id]["total"]["spent"],
                         appcode.get_budget_summary(trip_id)["total"]["spent"])
        self.assertEqual(dashboard["settlement_count"], len(appcode.get_balances(trip_id)["settlements"]))
        status, workspace = await self.request("GET", base + "/workspace", token=viewer)
        self.assertEqual(status, 200, workspace)
        self.assertEqual(workspace["role"], "viewer")
        self.assertEqual(workspace["expenses"], (await self.request("GET", base + "/expenses", token=viewer))[1])
        self.assertEqual(workspace["budget"], appcode.get_budget_summary(trip_id))
        self.assertEqual(workspace["balances"], appcode.get_balances(trip_id))
        self.assertEqual((await self.request("GET", base + "/workspace", token=outsider))[0], 403)
        status, outsider_dashboard = await self.request("GET", "/api/trips?summary=1", token=outsider)
        self.assertEqual(status, 200)
        self.assertEqual(outsider_dashboard, {"trips": [], "summaries": {}, "settlement_count": 0})

    async def test_link_existing_trip_and_invitation(self):
        owner = await self.account("Owner")
        friend = await self.account("Friend")
        trip = appcode.create_trip("Legacy", ["Owner", "Friend"], "USD")["trip_id"]
        with patch.dict(os.environ, {"EXPENSE_SPLITTER_TOKEN": "test-admin-token"}):
            status, available = await self.request("GET", "/api/claimable-trips", token="test-admin-token")
            self.assertEqual(status, 200, available)
            self.assertIn(trip, [item["trip_id"] for item in available])
            status, linked = await self.request("POST", f"/api/trips/{trip}/claim",
                {"participant_name": "Owner"}, owner, [(b"x-workspace-token", b"test-admin-token")])
            self.assertEqual(status, 200, linked)
            self.assertEqual(linked["trip_id"], trip)
            self.assertEqual((await self.request("POST", f"/api/trips/{trip}/claim",
                {"participant_name": "Friend"}, friend, [(b"x-workspace-token", b"test-admin-token")]))[0], 400)
        status, invite = await self.request("POST", f"/api/trips/{trip}/invites",
                                           {"participant_name": "Friend", "role": "editor"}, owner)
        self.assertEqual(status, 201, invite)
        token = urlsplit(invite["invite_url"]).fragment.removeprefix("invite=")
        status, joined = await self.request("POST", "/api/invites/accept", {"token": token}, friend)
        self.assertEqual(status, 200, joined)
        self.assertEqual(joined["trip_id"], trip)
        self.assertEqual((await self.request("GET", f"/api/trips/{trip}/workspace", token=friend))[0], 200)

    async def test_stale_write_and_currency_rounding(self):
        trip = appcode.create_trip("Rounding", ["A", "B", "C"], "USD")["trip_id"]
        first = appcode._load(trip)
        stale = appcode._load(trip)
        first["trips"][trip]["name"] = "Updated"
        appcode._save(first)
        stale["trips"][trip]["name"] = "Stale"
        with self.assertRaisesRegex(ValueError, "changed elsewhere"):
            appcode._save(stale)
        appcode.add_expense(trip, "Foreign", "10.01", "A", currency="EUR", exchange_rate_to_trip="1.123")
        loaded = appcode._load(trip)["trips"][trip]
        expense = loaded["expenses"][0]
        self.assertEqual(sum(expense["trip_shares_minor"].values()), expense["trip_amount_minor"])
        self.assertEqual(sum(appcode._calculate_balances(loaded).values()), 0)

    async def test_currency_precision_and_cross_currency_allocation(self):
        trip = appcode.create_trip("Yen trip", ["A", "B", "C"], "JPY")["trip_id"]
        appcode.add_expense(trip, "Train", "5", "A")
        appcode.add_expense(trip, "Coffee", "1.235", "B", currency="KWD", exchange_rate_to_trip="100")
        loaded = appcode._load(trip)["trips"][trip]
        yen, dinar = loaded["expenses"]
        self.assertEqual(appcode._money(yen["amount_minor"], "JPY"), "JPY 5")
        self.assertEqual(sorted(yen["shares_minor"].values()), [10000, 20000, 20000])
        self.assertEqual(appcode._money(dinar["amount_minor"], "KWD"), "KWD 1.235")
        self.assertEqual(appcode._money(dinar["trip_amount_minor"], "JPY"), "JPY 124")
        self.assertEqual(sum(dinar["trip_shares_minor"].values()), dinar["trip_amount_minor"])
        self.assertEqual(sum(appcode._calculate_balances(loaded).values()), 0)
        with self.assertRaises(ValueError):
            appcode.add_expense(trip, "Invalid", "1.1", "A")
        with self.assertRaises(ValueError):
            appcode.add_expense(trip, "Invalid", "1.2345", "A", currency="KWD")
        self.assertEqual(appcode._money(appcode._amount_to_minor_units("1.2345", "CLF"), "CLF"), "CLF 1.2345")

    async def test_persistent_cookie_and_csrf(self):
        os.environ["EXPENSE_SPLITTER_REQUIRE_EMAIL_VERIFICATION"] = "0"
        status, body = await self.request("POST", "/api/auth/register", {
            "display_name": "Alice", "email": "alice@example.com", "password": "strong-test-password"
        })
        self.assertEqual(status, 201, body)
        cookie = self.last_headers[b"set-cookie"].decode()
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("Max-Age=", cookie)
        cookie_header = (b"cookie", cookie.split(";", 1)[0].encode())
        status, me = await self.request("GET", "/api/auth/me", extra_headers=[cookie_header])
        self.assertEqual(status, 200)
        self.assertEqual(me["email"], "alice@example.com")
        self.assertEqual((await self.request("GET", "/api/auth/me", extra_headers=[
            cookie_header, (b"x-account-id", b"another-account")]))[0], 403)
        self.assertEqual((await self.request("POST", "/api/auth/logout", extra_headers=[cookie_header]))[0], 403)
        self.assertEqual((await self.request("POST", "/api/auth/logout", extra_headers=[
            cookie_header, (b"origin", b"https://evil.example")]))[0], 403)
        self.assertEqual((await self.request("POST", "/api/auth/logout", extra_headers=[
            cookie_header, (b"origin", b"https://example.com")]))[0], 200)
        self.assertEqual((await self.request("GET", "/api/auth/me", extra_headers=[cookie_header]))[0], 401)

    async def test_money_migration_is_idempotent(self):
        trip = appcode.create_trip("Old", ["A", "B"], "USD")["trip_id"]
        appcode.add_expense(trip, "Lunch", "12.34", "A")
        with appcode._database_connection() as connection:
            connection.execute("DELETE FROM app_migrations WHERE name=?", ("money_scale_10000",))
            connection.execute("UPDATE expenses SET amount_minor=1234,trip_amount_minor=1234 WHERE trip_id=?", (trip,))
            connection.execute("UPDATE expense_shares SET amount_minor=617,trip_amount_minor=617 WHERE expense_id IN (SELECT id FROM expenses WHERE trip_id=?)", (trip,))
        with appcode._database_connection() as connection:
            appcode._upgrade_money_values(connection)
        with appcode._database_connection() as connection:
            appcode._upgrade_money_values(connection)
        expense = appcode._load(trip)["trips"][trip]["expenses"][0]
        self.assertEqual(appcode._money(expense["amount_minor"], "USD"), "USD 12.34")
        self.assertEqual(sum(expense["shares_minor"].values()), expense["amount_minor"])

    async def test_old_backup_upgrade_and_android_links(self):
        trip = {"budget": {"total_minor": 1200, "categories_minor": {"food": 500}},
                "expenses": [{"amount_minor": 100, "trip_amount_minor": 200,
                              "shares_minor": {"A": 100}, "trip_shares_minor": {"A": 200}}],
                "payments": [{"amount_minor": 50}]}
        people, recurring = [{"amount_minor": 500}], [{"amount_minor": 300}]
        appcode._upgrade_v1_backup(trip, people, recurring)
        self.assertEqual(trip["budget"]["total_minor"], 120000)
        self.assertEqual(trip["expenses"][0]["trip_shares_minor"]["A"], 20000)
        self.assertEqual(people[0]["amount_minor"], 50000)
        self.assertEqual(recurring[0]["amount_minor"], 30000)
        status, links = await self.request("GET", "/.well-known/assetlinks.json")
        self.assertEqual(status, 200)
        self.assertEqual(links[0]["target"]["package_name"], "app.budgetsplitter.mobile")

    async def test_operational_status(self):
        self.assertEqual((await self.request("GET", "/statusz"))[0], 200)
        for index in range(5):
            appcode._store_operational_error(f"test-{index}", "api/trips", 500)
        status, body = await self.request("GET", "/statusz")
        self.assertEqual(status, 503)
        self.assertEqual(body, {"status": "degraded"})

    async def test_simultaneous_writes_reject_stale_snapshot(self):
        trip = appcode.create_trip("Concurrent", ["A", "B"], "USD")["trip_id"]
        snapshots = [appcode._load(trip), appcode._load(trip)]
        barrier = threading.Barrier(2)

        def write(index):
            snapshots[index]["trips"][trip]["name"] = f"Writer {index}"
            barrier.wait(timeout=10)
            try:
                appcode._save(snapshots[index])
                return "saved"
            except ValueError as exc:
                self.assertIn("changed elsewhere", str(exc))
                return "stale"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, range(2)))
        self.assertCountEqual(results, ["saved", "stale"])

    async def test_authentication_throttling(self):
        for _ in range(12):
            status, _ = await self.request("POST", "/api/auth/login",
                                           {"email": "unknown@example.com", "password": "wrong-password"})
            self.assertEqual(status, 400)
        self.assertEqual((await self.request("POST", "/api/auth/login",
                                              {"email": "unknown@example.com", "password": "wrong-password"}))[0], 429)


if __name__ == "__main__":
    unittest.main()
