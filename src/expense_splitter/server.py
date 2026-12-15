from __future__ import annotations

import base64
import asyncio
import atexit
import copy
import csv
import io
import hmac
import hashlib
import json
import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
import uuid
import smtplib
import tempfile
import time
import subprocess
import shutil
from urllib.parse import parse_qsl, unquote, urlsplit
import urllib.parse
import urllib.error
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles


server = MCPServer("Trip Expense Splitter")
_legacy_env = os.environ.get("EXPENSE_SPLITTER_DATA")
LEGACY_DATA_FILE = Path(_legacy_env) if _legacy_env else Path.home() / ".trip-expense-splitter" / "data.json"
DATABASE_FILE = Path(os.environ.get("EXPENSE_SPLITTER_DB", str(LEGACY_DATA_FILE.with_suffix(".sqlite3"))))
DATABASE_URL = os.environ.get("EXPENSE_SPLITTER_DATABASE_URL", "").strip()
try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
except ImportError:
    psycopg = None
    dict_row = None
    ConnectionPool = None
_postgres_pool = None
_postgres_pool_url = ""
_postgres_pool_lock = threading.Lock()
DatabaseIntegrityErrors = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())
try:
    import redis.asyncio as redis_async
except ImportError:
    redis_async = None
_lock = threading.RLock()
_db_init_lock = threading.Lock()
_db_initialized = False
_auth_attempts: dict[str, list[float]] = {}
_auth_attempts_lock = threading.Lock()
_auth_last_sweep = 0.0
_operational_queue: queue.Queue[tuple[str, str, int]] = queue.Queue(maxsize=200)
_operational_worker_lock = threading.Lock()
_operational_worker_started = False
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
_MAX_RECEIPT_BYTES = 5 * 1024 * 1024
_WEB_DIR = Path(__file__).resolve().parent / "web"
_SESSION_COOKIE = "budget_split_session"
_CATEGORIES = {"accommodation", "food", "transport", "activities", "shopping", "groceries", "other"}

# Monetary values are stored in ten-thousandths of a currency unit. Currency
# precision is enforced at input and rounding boundaries using ISO 4217 digits.
_MONEY_SCALE = 10000
_ZERO_DIGIT_CURRENCIES = set("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF".split())
_THREE_DIGIT_CURRENCIES = set("BHD IQD JOD KWD LYD OMR TND".split())
_FOUR_DIGIT_CURRENCIES = {"CLF", "UYW"}
_MONEY_COLUMNS = {
    "trips": ("budget_total_minor",), "category_budgets": ("amount_minor",),
    "expenses": ("amount_minor", "trip_amount_minor"),
    "expense_shares": ("amount_minor", "trip_amount_minor"),
    "settlements": ("amount_minor",), "person_budgets": ("amount_minor",),
    "recurring_expenses": ("amount_minor",),
}


def _currency_digits(currency: str) -> int:
    if currency in _ZERO_DIGIT_CURRENCIES:
        return 0
    if currency in _THREE_DIGIT_CURRENCIES:
        return 3
    if currency in _FOUR_DIGIT_CURRENCIES:
        return 4
    return 2


def _currency_quantum(currency: str) -> int:
    return 10 ** (4 - _currency_digits(currency))


def _upgrade_money_values(connection: Any) -> None:
    """Convert the old hundredths representation once, within the DB transaction."""
    if DATABASE_URL:
        connection.execute("SELECT pg_advisory_xact_lock(742938105)")
    elif not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    connection.execute("CREATE TABLE IF NOT EXISTS app_migrations (name TEXT PRIMARY KEY)")
    if connection.execute("SELECT name FROM app_migrations WHERE name=?", ("money_scale_10000",)).fetchone():
        return
    for table, columns in _MONEY_COLUMNS.items():
        assignments = ",".join(f"{column}={column}*100" for column in columns)
        connection.execute(f"UPDATE {table} SET {assignments}")
    connection.execute("INSERT INTO app_migrations(name) VALUES(?)", ("money_scale_10000",))

_MIGRATION_TABLES = (
    "trips", "participants", "category_budgets", "users", "expenses", "expense_shares",
    "settlements", "auth_sessions", "trip_members", "trip_invites", "trip_comments",
    "notifications", "audit_log", "itinerary_items", "person_budgets", "recurring_expenses",
    "expense_approvals", "trip_settings", "expense_request_keys", "participant_contacts",
    "account_email_verifications", "account_action_tokens",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso_date(value: str | None) -> str:
    if value is None or not value.strip():
        return date.today().isoformat()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValueError("Date must use YYYY-MM-DD format") from exc


def _category(value: str) -> str:
    category = value.strip().lower()
    if category not in _CATEGORIES:
        raise ValueError(f"Category must be one of: {', '.join(sorted(_CATEGORIES))}")
    return category


@contextmanager
def _database_connection():
    if DATABASE_URL:
        if psycopg is None or ConnectionPool is None:
            raise RuntimeError("PostgreSQL support requires the psycopg package; install the project dependencies.")
        with _postgres_connection_pool().connection() as raw:
            yield _PostgresConnection(raw)
        return
    DATABASE_FILE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_FILE, timeout=20)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 20000")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _postgres_connection_pool():
    global _postgres_pool, _postgres_pool_url
    with _postgres_pool_lock:
        if _postgres_pool is None or _postgres_pool_url != DATABASE_URL:
            if _postgres_pool is not None:
                _postgres_pool.close()
            _postgres_pool = ConnectionPool(
                conninfo=DATABASE_URL, min_size=0, max_size=8, max_idle=45,
                timeout=20, max_waiting=64, check=ConnectionPool.check_connection,
                kwargs={"row_factory": dict_row, "connect_timeout": 20, "prepare_threshold": None},
                open=True,
            )
            _postgres_pool_url = DATABASE_URL
        return _postgres_pool


def _close_postgres_pool() -> None:
    if _postgres_pool is not None:
        _postgres_pool.close()


atexit.register(_close_postgres_pool)


class _HybridRow(dict):
    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _PostgresCursor:
    def __init__(self, cursor: Any) -> None:
        self.cursor = cursor

    def fetchone(self) -> Any:
        row = self.cursor.fetchone()
        return _HybridRow(row) if row is not None else None

    def fetchall(self) -> list[Any]:
        return [_HybridRow(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        for row in self.cursor:
            yield _HybridRow(row)


class _PostgresConnection:
    def __init__(self, connection: Any) -> None:
        self.connection = connection

    @staticmethod
    def _sql(sql: str) -> str:
        statement = sql.replace("INSERT OR IGNORE INTO", "INSERT INTO")
        if statement != sql:
            statement = statement.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        statement = re.sub(r"\bemail\s*=\s*\?\s+COLLATE\s+NOCASE", "LOWER(email)=LOWER(?)", statement, flags=re.I)
        statement = statement.replace("BEGIN IMMEDIATE", "BEGIN")
        statement = re.sub(r"\b(?:t\.)?rowid\b", "created_at", statement, flags=re.I)
        return statement.replace("?", "%s")

    def execute(self, sql: str, params: Any = ()) -> _PostgresCursor:
        if sql.lstrip().upper().startswith("PRAGMA"):
            return _PostgresCursor(self.connection.execute("SELECT 1"))
        return _PostgresCursor(self.connection.execute(self._sql(sql), params))

    def executemany(self, sql: str, params: Any) -> _PostgresCursor:
        cursor = self.connection.cursor()
        cursor.executemany(self._sql(sql), params)
        return _PostgresCursor(cursor)

    def executescript(self, script: str) -> None:
        script = script.replace("COLLATE NOCASE", "")
        script = script.replace("budget_total_minor INTEGER", "budget_total_minor BIGINT")
        script = script.replace("amount_minor INTEGER", "amount_minor BIGINT")
        script = script.replace("trip_amount_minor INTEGER", "trip_amount_minor BIGINT")
        for statement in script.split(";"):
            if statement.strip():
                self.connection.execute(statement)

    def close(self) -> None:
        self.connection.close()


def _upgrade_trip_data(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("trips"), dict):
        raise ValueError("Legacy expense data file has an invalid format")
    for trip in data["trips"].values():
        trip.setdefault("currency", "USD")
        trip.setdefault("budget", {"total_minor": None, "categories_minor": {}})
        trip.setdefault("payments", [])
        trip.setdefault("created_at", _now())
        for expense in trip.get("expenses", []):
            expense.setdefault("currency", trip["currency"])
            expense.setdefault("trip_amount_minor", expense["amount_minor"])
            expense.setdefault("exchange_rate_to_trip", "1")
            expense.setdefault("trip_shares_minor", expense["shares_minor"].copy())
            expense.setdefault("receipt", None)
            expense.setdefault("category", "other")
            expense.setdefault("spent_on", date.today().isoformat())
            expense.setdefault("created_at", _now())
            expense.setdefault("updated_at", expense["created_at"])
        for payment in trip["payments"]:
            payment.setdefault("created_at", _now())
    return data


def _upgrade_v1_backup(trip: dict[str, Any], person_budgets: list[dict], recurring: list[dict]) -> None:
    """Convert a version 1 backup from hundredths without changing its value."""
    budget = trip.get("budget", {})
    if budget.get("total_minor") is not None:
        budget["total_minor"] *= 100
    for category in budget.get("categories_minor", {}):
        budget["categories_minor"][category] *= 100
    for expense in trip.get("expenses", []):
        expense["amount_minor"] *= 100
        expense["trip_amount_minor"] *= 100
        for key in ("shares_minor", "trip_shares_minor"):
            for person in expense[key]:
                expense[key][person] *= 100
    for payment in trip.get("payments", []):
        payment["amount_minor"] *= 100
    for row in person_budgets + recurring:
        row["amount_minor"] = int(row["amount_minor"]) * 100


def _write_trip(connection: sqlite3.Connection, trip: dict[str, Any]) -> None:
    budget = trip.get("budget", {"total_minor": None, "categories_minor": {}})
    connection.execute(
        """INSERT INTO trips(id,name,currency,budget_total_minor,created_at) VALUES(?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name,currency=excluded.currency,
           budget_total_minor=excluded.budget_total_minor,created_at=excluded.created_at""",
        (trip["id"], trip["name"], trip["currency"], budget.get("total_minor"), trip.get("created_at", _now())),
    )
    for table in ("participants", "settlements", "category_budgets"):
        connection.execute(f"DELETE FROM {table} WHERE trip_id = ?", (trip["id"],))
    retained_expense_ids = {expense["id"] for expense in trip["expenses"]}
    existing_expenses = connection.execute("SELECT id FROM expenses WHERE trip_id=?", (trip["id"],)).fetchall()
    for row in existing_expenses:
        if row["id"] not in retained_expense_ids:
            connection.execute("DELETE FROM expenses WHERE id=? AND trip_id=?", (row["id"], trip["id"]))
    connection.executemany(
        "INSERT INTO participants(trip_id,name,position) VALUES(?,?,?)",
        [(trip["id"], name, index) for index, name in enumerate(trip["participants"])],
    )
    connection.executemany(
        "INSERT INTO category_budgets(trip_id,category,amount_minor) VALUES(?,?,?)",
        [(trip["id"], category, value) for category, value in budget.get("categories_minor", {}).items()],
    )
    for index, expense in enumerate(trip["expenses"]):
        receipt = expense.get("receipt")
        connection.execute(
            """INSERT INTO expenses(id,trip_id,position,description,amount_minor,currency,
               trip_amount_minor,exchange_rate_to_trip,paid_by,category,spent_on,receipt_mime_type,
               receipt_data_base64,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET position=excluded.position,description=excluded.description,
               amount_minor=excluded.amount_minor,currency=excluded.currency,
               trip_amount_minor=excluded.trip_amount_minor,exchange_rate_to_trip=excluded.exchange_rate_to_trip,
               paid_by=excluded.paid_by,category=excluded.category,spent_on=excluded.spent_on,
               receipt_mime_type=excluded.receipt_mime_type,receipt_data_base64=excluded.receipt_data_base64,
               created_at=excluded.created_at,updated_at=excluded.updated_at""",
            (expense["id"], trip["id"], index, expense["description"], expense["amount_minor"],
             expense["currency"], expense["trip_amount_minor"], expense["exchange_rate_to_trip"],
             expense["paid_by"], expense.get("category", "other"), expense.get("spent_on"),
             receipt.get("mime_type") if receipt else None, receipt.get("data_base64") if receipt else None,
             expense.get("created_at", _now()), expense.get("updated_at", _now())),
        )
        connection.execute("DELETE FROM expense_shares WHERE expense_id=?", (expense["id"],))
        connection.executemany(
            "INSERT INTO expense_shares(expense_id,participant_name,amount_minor,trip_amount_minor) VALUES(?,?,?,?)",
            [(expense["id"], person, value, expense.get("trip_shares_minor", {}).get(person, value))
             for person, value in expense["shares_minor"].items()],
        )
    connection.executemany(
        """INSERT INTO settlements(id,trip_id,position,paid_by,paid_to,amount_minor,note,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        [(payment["id"], trip["id"], index, payment["paid_by"], payment["paid_to"],
          payment["amount_minor"], payment.get("note", ""), payment.get("created_at", _now()))
         for index, payment in enumerate(trip.get("payments", []))],
    )


def _initialize_database() -> None:
    if _db_initialized:
        return
    with _db_init_lock:
        if not _db_initialized:
            _initialize_database_once()


def _initialize_database_once() -> None:
    global _db_initialized
    if _db_initialized:
        return
    with _database_connection() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS trips (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, currency TEXT NOT NULL,
                budget_total_minor INTEGER, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS participants (
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                name TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(trip_id,name)
            );
            CREATE TABLE IF NOT EXISTS category_budgets (
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                category TEXT NOT NULL, amount_minor INTEGER NOT NULL, PRIMARY KEY(trip_id,category)
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, description TEXT NOT NULL, amount_minor INTEGER NOT NULL,
                currency TEXT NOT NULL, trip_amount_minor INTEGER NOT NULL, exchange_rate_to_trip TEXT NOT NULL,
                paid_by TEXT NOT NULL, category TEXT NOT NULL, spent_on TEXT NOT NULL,
                receipt_mime_type TEXT, receipt_data_base64 TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS expenses_trip_date ON expenses(trip_id,spent_on);
            CREATE TABLE IF NOT EXISTS expense_shares (
                expense_id TEXT NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
                participant_name TEXT NOT NULL, amount_minor INTEGER NOT NULL,
                trip_amount_minor INTEGER NOT NULL, PRIMARY KEY(expense_id,participant_name)
            );
            CREATE TABLE IF NOT EXISTS settlements (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, paid_by TEXT NOT NULL, paid_to TEXT NOT NULL,
                amount_minor INTEGER NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS users_email_casefold_unique ON users(lower(email));
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS account_email_verifications (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, verified_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS account_action_tokens (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL CHECK(purpose IN ('verify','reset')), expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trip_members (
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                participant_name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
                joined_at TEXT NOT NULL, PRIMARY KEY(trip_id,user_id),
                UNIQUE(trip_id,participant_name)
            );
            CREATE TABLE IF NOT EXISTS trip_invites (
                token_hash TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                participant_name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('editor','viewer')),
                invited_email TEXT, invited_by TEXT NOT NULL, expires_at TEXT NOT NULL,
                accepted_at TEXT, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trip_comments (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, author_name TEXT NOT NULL,
                expense_id TEXT, body TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS trip_comments_order ON trip_comments(trip_id,created_at);
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                message TEXT NOT NULL, read_at TEXT, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_log (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                user_id TEXT, actor_name TEXT NOT NULL, action TEXT NOT NULL,
                target_id TEXT, details_json TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS itinerary_items (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                title TEXT NOT NULL, starts_at TEXT, location TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '', booking_reference TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS person_budgets (
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                participant_name TEXT NOT NULL, amount_minor INTEGER NOT NULL,
                PRIMARY KEY(trip_id,participant_name)
            );
            CREATE TABLE IF NOT EXISTS recurring_expenses (
                id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                description TEXT NOT NULL, amount_minor INTEGER NOT NULL, currency TEXT NOT NULL,
                exchange_rate_to_trip TEXT NOT NULL DEFAULT '1', paid_by TEXT NOT NULL,
                category TEXT NOT NULL, interval_days INTEGER NOT NULL,
                next_date TEXT NOT NULL, split_json TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS expense_approvals (
                expense_id TEXT NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK(status IN ('pending','approved','flagged')),
                note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
                PRIMARY KEY(expense_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS trip_settings (
                trip_id TEXT PRIMARY KEY REFERENCES trips(id) ON DELETE CASCADE,
                approval_required INTEGER NOT NULL DEFAULT 0, approval_since TEXT
            );
            CREATE TABLE IF NOT EXISTS participant_contacts (
                trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                participant_name TEXT NOT NULL, email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL, PRIMARY KEY(trip_id,participant_name)
            );
            CREATE TABLE IF NOT EXISTS expense_request_keys (
                request_id TEXT PRIMARY KEY, trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                expense_id TEXT NOT NULL REFERENCES expenses(id) ON DELETE CASCADE, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operational_errors (
                request_id TEXT PRIMARY KEY, area TEXT NOT NULL, status INTEGER NOT NULL, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS operational_errors_date ON operational_errors(created_at);
        """)
        trip_count = connection.execute("SELECT COUNT(*) FROM trips").fetchone()[0]
        if not DATABASE_URL and trip_count == 0 and LEGACY_DATA_FILE.exists():
            try:
                legacy = _upgrade_trip_data(json.loads(LEGACY_DATA_FILE.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"Could not import legacy expense data: {exc}") from exc
            for trip in legacy["trips"].values():
                _write_trip(connection, trip)
        _upgrade_money_values(connection)
    _db_initialized = True


def migrate_sqlite_to_postgres(source_path: str) -> dict[str, int]:
    """Import an existing SQLite database into an initialized, empty PostgreSQL database."""
    if not DATABASE_URL or psycopg is None:
        raise RuntimeError("Set EXPENSE_SPLITTER_DATABASE_URL and install the PostgreSQL dependencies first.")
    source_file = Path(source_path)
    if not source_file.is_file():
        raise FileNotFoundError(f"SQLite database not found: {source_file}")
    _initialize_database()
    source = sqlite3.connect(f"file:{source_file.resolve().as_posix()}?mode=ro", uri=True, timeout=30)
    source.row_factory = sqlite3.Row
    counts: dict[str, int] = {}
    try:
        with _database_connection() as target:
            occupied = [table for table in _MIGRATION_TABLES
                        if target.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]]
            if occupied:
                raise ValueError("The PostgreSQL database must be empty before importing. Non-empty tables: " + ", ".join(occupied))
            existing = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            scaled = "app_migrations" in existing and source.execute(
                "SELECT 1 FROM app_migrations WHERE name='money_scale_10000'").fetchone() is not None
            for table in _MIGRATION_TABLES:
                if table not in existing:
                    continue
                cursor = source.execute(f'SELECT * FROM "{table}"')
                columns = [item[0] for item in cursor.description]
                rows = cursor.fetchall()
                if rows:
                    names = ",".join(f'"{name}"' for name in columns)
                    placeholders = ",".join("?" for _ in columns)
                    money_columns = _MONEY_COLUMNS.get(table, ()) if not scaled else ()
                    target.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})',
                                       [tuple(row[name] * 100 if name in money_columns and row[name] is not None
                                              else row[name] for name in columns) for row in rows])
                counts[table] = len(rows)
    finally:
        source.close()
    return counts


def _load(trip_id: str | None = None, *, include_receipts: bool = True) -> dict[str, Any]:
    _initialize_database()
    trip_filter = " WHERE id = ?" if trip_id is not None else ""
    child_filter = " WHERE trip_id = ?" if trip_id is not None else ""
    params = (trip_id,) if trip_id is not None else ()
    with _database_connection() as connection:
        trips: dict[str, Any] = {}
        rows = connection.execute(f"SELECT * FROM trips{trip_filter} ORDER BY rowid", params).fetchall()
        for row in rows:
            trips[row["id"]] = {
                "id": row["id"], "name": row["name"], "currency": row["currency"],
                "participants": [], "expenses": [], "payments": [],
                "budget": {"total_minor": row["budget_total_minor"], "categories_minor": {}},
                "created_at": row["created_at"], "_approval_required": False, "_approval_since": None, "_expense_approvals": {},
            }
        if trips:
            settings_rows = connection.execute("SELECT trip_id,approval_required,approval_since FROM trip_settings" + (" WHERE trip_id=?" if trip_id is not None else ""), params).fetchall()
            for row in settings_rows:
                if row["trip_id"] in trips:
                    trips[row["trip_id"]]["_approval_required"] = bool(row["approval_required"])
                    trips[row["trip_id"]]["_approval_since"] = row["approval_since"]
            approvals_query = "SELECT e.trip_id,a.expense_id,a.user_id,a.status,a.note FROM expense_approvals a JOIN expenses e ON e.id=a.expense_id" + (" WHERE e.trip_id=?" if trip_id is not None else "")
            for row in connection.execute(approvals_query, params):
                trips[row["trip_id"]]["_expense_approvals"].setdefault(row["expense_id"], {})[row["user_id"]] = {"status": row["status"], "note": row["note"]}
        for row in connection.execute(f"SELECT trip_id,name FROM participants{child_filter} ORDER BY trip_id,position", params):
            trips[row["trip_id"]]["participants"].append(row["name"])
        for row in connection.execute(f"SELECT trip_id,category,amount_minor FROM category_budgets{child_filter}", params):
            trips[row["trip_id"]]["budget"]["categories_minor"][row["category"]] = row["amount_minor"]
        shares_by_expense: dict[str, dict[str, int]] = {}
        trip_shares_by_expense: dict[str, dict[str, int]] = {}
        if trip_id is not None:
            share_query = "SELECT s.* FROM expense_shares s JOIN expenses e ON e.id=s.expense_id WHERE e.trip_id=?"
        else:
            share_query = "SELECT * FROM expense_shares"
        for row in connection.execute(share_query, params):
            shares_by_expense.setdefault(row["expense_id"], {})[row["participant_name"]] = row["amount_minor"]
            trip_shares_by_expense.setdefault(row["expense_id"], {})[row["participant_name"]] = row["trip_amount_minor"]
        expense_columns = "*" if include_receipts else (
            "id,trip_id,description,amount_minor,currency,trip_amount_minor,exchange_rate_to_trip,"
            "paid_by,category,spent_on,created_at,updated_at,receipt_mime_type,"
            "CASE WHEN receipt_data_base64 IS NOT NULL AND receipt_data_base64 <> '' THEN 'present' ELSE NULL END AS receipt_data_base64")
        for row in connection.execute(f"SELECT {expense_columns} FROM expenses{child_filter} ORDER BY trip_id,position", params):
            receipt = None
            if row["receipt_mime_type"] and row["receipt_data_base64"]:
                receipt = {"mime_type": row["receipt_mime_type"], "data_base64": row["receipt_data_base64"]}
            trips[row["trip_id"]]["expenses"].append({
                "id": row["id"], "description": row["description"], "amount_minor": row["amount_minor"],
                "currency": row["currency"], "trip_amount_minor": row["trip_amount_minor"],
                "exchange_rate_to_trip": row["exchange_rate_to_trip"], "paid_by": row["paid_by"],
                "shares_minor": shares_by_expense.get(row["id"], {}),
                "trip_shares_minor": trip_shares_by_expense.get(row["id"], {}),
                "receipt": receipt, "category": row["category"], "spent_on": row["spent_on"],
                "created_at": row["created_at"], "updated_at": row["updated_at"],
            })
        for row in connection.execute(f"SELECT * FROM settlements{child_filter} ORDER BY trip_id,position", params):
            trips[row["trip_id"]]["payments"].append({
                "id": row["id"], "paid_by": row["paid_by"], "paid_to": row["paid_to"],
                "amount_minor": row["amount_minor"], "note": row["note"], "created_at": row["created_at"],
            })
    return {"trips": trips, "_baseline_trips": copy.deepcopy(trips)}


class _DuplicateExpense(ValueError):
    def __init__(self, expense_id: str) -> None:
        super().__init__("This expense request was already recorded.")
        self.expense_id = expense_id


def _save(data: dict[str, Any], new_expense: tuple[str, str, str | None] | None = None) -> None:
    _initialize_database()
    baseline = data.pop("_baseline_trips", {})
    current = data["trips"]
    changed = [trip for trip_id, trip in current.items() if baseline.get(trip_id) != trip]
    removed = set(baseline) - set(current)
    if not changed and not removed:
        return
    with _database_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        # Serialize writers for each existing trip across server processes.
        # Reject stale snapshots before replacing any child records.
        for trip_id in sorted(removed | {trip["id"] for trip in changed if trip["id"] in baseline}):
            if DATABASE_URL:
                connection.execute("SELECT id FROM trips WHERE id=? FOR UPDATE", (trip_id,)).fetchone()
            if new_expense and new_expense[0] == trip_id and new_expense[2]:
                prior = connection.execute("SELECT trip_id,expense_id FROM expense_request_keys WHERE request_id=?",
                                           (new_expense[2],)).fetchone()
                if prior:
                    if prior["trip_id"] != trip_id:
                        raise ValueError("This request identifier is already in use.")
                    raise _DuplicateExpense(prior["expense_id"])
            latest = _load(trip_id)["trips"].get(trip_id)
            if latest != baseline.get(trip_id):
                raise ValueError("This trip changed elsewhere. Refresh and try again.")
        for trip_id in removed:
            connection.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
        for trip in changed:
            _write_trip(connection, trip)
        if new_expense:
            trip_id, expense_id, request_id = new_expense
            setting = connection.execute("SELECT approval_required FROM trip_settings WHERE trip_id=?", (trip_id,)).fetchone()
            if setting and setting["approval_required"]:
                members = connection.execute("SELECT user_id FROM trip_members WHERE trip_id=?", (trip_id,)).fetchall()
                connection.executemany("INSERT OR IGNORE INTO expense_approvals(expense_id,user_id,status,note,updated_at) VALUES(?,?,?,?,?)",
                                       [(expense_id, row["user_id"], "pending", "", _now()) for row in members])
            if request_id:
                connection.execute("INSERT INTO expense_request_keys(request_id,trip_id,expense_id,created_at) VALUES(?,?,?,?)",
                                   (request_id, trip_id, expense_id, _now()))


def _trip(data: dict[str, Any], trip_id: str) -> dict[str, Any]:
    trip = data["trips"].get(trip_id)
    if trip is None:
        raise ValueError(f"Trip '{trip_id}' was not found")
    return trip


def _expense(trip: dict[str, Any], expense_id: str) -> dict[str, Any]:
    for expense in trip["expenses"]:
        if expense["id"] == expense_id:
            return expense
    raise ValueError(f"Expense '{expense_id}' was not found")


def _participant(trip: dict[str, Any], name: str) -> str:
    for participant in trip["participants"]:
        if participant.casefold() == name.casefold():
            return participant
    raise ValueError(f"'{name}' is not a participant in this trip")


def _currency(value: str) -> str:
    code = value.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError("Currency must be a three-letter code, such as USD or INR")
    return code


def _decimal(value: str | int | float, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a valid number") from exc
    if not result.is_finite():
        raise ValueError(f"{label} must be a finite number")
    return result


def _amount_to_minor_units(amount: str | int | float, currency: str, *, allow_zero: bool = False) -> int:
    value = _decimal(amount, "Amount")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError("Amount must be greater than zero")
    if value > Decimal("100000000000"):
        raise ValueError("Amount is too large")
    minor = value * _MONEY_SCALE
    quantum = _currency_quantum(currency)
    if minor % quantum:
        raise ValueError(f"{currency} supports at most {_currency_digits(currency)} decimal places")
    if minor != minor.to_integral_value():
        raise ValueError("Invalid amount precision")
    return int(minor)


def _money(minor_units: int, currency: str) -> str:
    return f"{currency} {_decimal_money(minor_units, currency)}"


def _decimal_money(units: int, currency: str) -> str:
    digits = _currency_digits(currency)
    # Preserve historical fractional amounts even for currencies now restricted to whole units.
    if units % _currency_quantum(currency):
        digits = max(digits, len(f"{abs(units) % _MONEY_SCALE:04d}".rstrip("0")))
    return f"{Decimal(units) / _MONEY_SCALE:.{digits}f}"


def _round_currency(units: Decimal, currency: str) -> int:
    quantum = _currency_quantum(currency)
    return int((units / quantum).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * quantum


def _split_shares(trip: dict[str, Any], amount_minor: int, split_among: list[str] | None,
                  shares: dict[str, str | int | float] | None, currency: str) -> dict[str, int]:
    if shares is not None:
        normalized: dict[str, int] = {}
        for name, amount in shares.items():
            person = _participant(trip, name)
            if person in normalized:
                raise ValueError("A participant can only appear once in shares")
            normalized[person] = _amount_to_minor_units(amount, currency, allow_zero=True)
        if not normalized:
            raise ValueError("Provide at least one participant share")
        if sum(normalized.values()) != amount_minor:
            raise ValueError("Custom shares must add up exactly to the expense amount")
        return normalized

    people = trip["participants"] if split_among is None else [
        _participant(trip, person) for person in split_among
    ]
    if not people:
        raise ValueError("Choose at least one participant to split the expense")
    if len({person.casefold() for person in people}) != len(people):
        raise ValueError("A participant can only appear once in split_among")
    quantum = _currency_quantum(currency)
    base, remainder = divmod(amount_minor // quantum, len(people))
    return {person: (base + (1 if index < remainder else 0)) * quantum for index, person in enumerate(people)}


def _receipt_fields(receipt_base64: str | None, receipt_mime_type: str | None) -> dict[str, str] | None:
    if receipt_base64 is None:
        if receipt_mime_type is not None:
            raise ValueError("receipt_mime_type requires receipt_base64")
        return None
    if receipt_mime_type not in _IMAGE_TYPES:
        raise ValueError("Receipt must be a JPEG, PNG, or WebP image")
    try:
        raw = base64.b64decode(receipt_base64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("Receipt must be valid base64 data") from exc
    if not raw or len(raw) > _MAX_RECEIPT_BYTES:
        raise ValueError("Receipt image must be between 1 byte and 5 MiB")
    # Check the declared image type against its file signature before storing it.
    signatures = {
        "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
        "image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/webp": len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
    }
    if not signatures[receipt_mime_type]:
        raise ValueError("Receipt content does not match receipt_mime_type")
    return {"mime_type": receipt_mime_type, "data_base64": receipt_base64}


def _build_expense(trip: dict[str, Any], description: str, amount: str | int | float, paid_by: str,
                   split_among: list[str] | None, shares: dict[str, str | int | float] | None,
                   currency: str | None, exchange_rate_to_trip: str | int | float | None,
                   receipt: dict[str, str] | None = None, category: str = "other",
                   spent_on: str | None = None) -> dict[str, Any]:
    expense_currency = _currency(currency or trip["currency"])
    amount_minor = _amount_to_minor_units(amount, expense_currency)
    rate = _decimal(exchange_rate_to_trip if exchange_rate_to_trip is not None else "1", "Exchange rate")
    if rate <= 0:
        raise ValueError("Exchange rate must be greater than zero")
    if expense_currency == trip["currency"] and rate != 1:
        raise ValueError("Exchange rate must be 1 when expense currency matches the trip currency")
    converted_minor = _round_currency(Decimal(amount_minor) * rate, trip["currency"])
    if converted_minor <= 0:
        raise ValueError("Converted amount rounds to zero in the trip currency")

    shares_minor = _split_shares(trip, amount_minor, split_among, shares, expense_currency)
    if expense_currency == trip["currency"]:
        trip_shares_minor = shares_minor.copy()
    else:
        # Allocate the rounded total using the largest fractional remainders.
        quantum = _currency_quantum(trip["currency"])
        exact_shares = {person: Decimal(value) * rate / quantum for person, value in shares_minor.items()}
        trip_shares_minor = {person: int(value) for person, value in exact_shares.items()}
        residue = converted_minor // quantum - sum(trip_shares_minor.values())
        ranked = sorted(exact_shares, key=lambda person: exact_shares[person] - trip_shares_minor[person], reverse=True)
        for person in ranked[:residue]:
            trip_shares_minor[person] += 1
        trip_shares_minor = {person: value * quantum for person, value in trip_shares_minor.items()}

    timestamp = _now()
    return {"id": str(uuid.uuid4()), "description": description.strip(),
            "amount_minor": amount_minor, "currency": expense_currency,
            "trip_amount_minor": converted_minor, "exchange_rate_to_trip": str(rate),
            "paid_by": _participant(trip, paid_by), "shares_minor": shares_minor,
            "trip_shares_minor": trip_shares_minor, "receipt": receipt,
            "category": _category(category), "spent_on": _iso_date(spent_on),
            "created_at": timestamp, "updated_at": timestamp}


def _expense_view(expense: dict[str, Any], trip: dict[str, Any]) -> dict[str, Any]:
    result = {"expense_id": expense["id"], "description": expense["description"],
              "amount": _money(expense["amount_minor"], expense["currency"]),
              "paid_by": expense["paid_by"],
              "split": {person: _money(value, expense["currency"])
                        for person, value in expense["shares_minor"].items()},
              "amount_in_trip_currency": _money(expense["trip_amount_minor"], trip["currency"]),
              "exchange_rate_to_trip": expense["exchange_rate_to_trip"],
              "category": expense.get("category", "other"),
              "spent_on": expense.get("spent_on"),
              "created_at": expense.get("created_at"),
              "updated_at": expense.get("updated_at"),
              "has_receipt": expense.get("receipt") is not None}
    return result


@server.tool()
def create_trip(name: str, participants: list[str], currency: str = "USD",
                owner_user_id: str | None = None) -> dict[str, Any]:
    """Create a trip with participants and a reporting currency (three-letter code)."""
    trip_name = name.strip()
    people = [person.strip() for person in participants]
    currency_code = _currency(currency)
    if not trip_name:
        raise ValueError("Trip name cannot be empty")
    if not people or any(not person for person in people):
        raise ValueError("Add at least one participant; names cannot be empty")
    if len({person.casefold() for person in people}) != len(people):
        raise ValueError("Participant names must be unique")
    with _lock:
        trip_id = str(uuid.uuid4())
        trip = {"id": trip_id, "name": trip_name, "currency": currency_code,
                "participants": people, "expenses": [], "payments": [],
                "budget": {"total_minor": None, "categories_minor": {}},
                "created_at": _now()}
        data = {"trips": {trip_id: trip}, "_baseline_trips": {}}
        _save(data)
        if owner_user_id:
            with _database_connection() as connection:
                connection.execute(
                    "INSERT INTO trip_members(trip_id,user_id,participant_name,role,joined_at) VALUES(?,?,?,?,?)",
                    (trip_id, owner_user_id, people[0], "owner", _now()),
                )
    return {"trip_id": trip_id, "name": trip_name, "currency": currency_code,
            "participants": people}


@server.tool()
def add_participant(trip_id: str, name: str) -> dict[str, Any]:
    """Add a participant to a trip. Existing expenses are not retroactively split with them."""
    participant = name.strip()
    if not participant:
        raise ValueError("Participant name cannot be empty")
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        if any(person.casefold() == participant.casefold() for person in trip["participants"]):
            raise ValueError(f"'{participant}' is already a participant")
        trip["participants"].append(participant)
        _save(data)
    return {"trip_id": trip_id, "participant": participant, "participants": trip["participants"]}


@server.tool()
def remove_participant(trip_id: str, name: str) -> dict[str, str]:
    """Remove a participant only when no expense or settlement refers to them."""
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        participant = _participant(trip, name)
        referenced = any(expense["paid_by"] == participant or participant in expense["shares_minor"]
                         for expense in trip["expenses"])
        referenced = referenced or any(payment["paid_by"] == participant or payment["paid_to"] == participant
                                       for payment in trip["payments"])
        if referenced:
            raise ValueError("Participant has recorded expenses or settlements; edit those entries first")
        trip["participants"].remove(participant)
        _save(data)
    return {"trip_id": trip_id, "removed_participant": participant, "status": "removed"}


@server.tool()
def set_trip_budget(trip_id: str, amount: str | int | float | None,
                    category: str = "total") -> dict[str, Any]:
    """Set or clear a total or category budget in the trip's reporting currency."""
    budget_category = category.strip().lower()
    if budget_category != "total":
        budget_category = _category(budget_category)
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        amount_minor = None if amount is None else _amount_to_minor_units(amount, trip["currency"])
        budget = trip.setdefault("budget", {"total_minor": None, "categories_minor": {}})
        if budget_category == "total":
            budget["total_minor"] = amount_minor
        elif amount_minor is None:
            budget["categories_minor"].pop(budget_category, None)
        else:
            budget["categories_minor"][budget_category] = amount_minor
        _save(data)
    return {"trip_id": trip_id, "category": budget_category,
            "budget": None if amount_minor is None else _money(amount_minor, trip["currency"])}


@server.tool()
def add_expense(trip_id: str, description: str, amount: str | int | float, paid_by: str,
                split_among: list[str] | None = None,
                shares: dict[str, str | int | float] | None = None,
                currency: str | None = None, exchange_rate_to_trip: str | int | float | None = None,
                receipt_base64: str | None = None, receipt_mime_type: str | None = None,
                category: str = "other", spent_on: str | None = None,
                client_request_id: str | None = None) -> dict[str, Any]:
    """Add an expense with equal or custom shares, optional foreign currency, and optional base64 receipt image."""
    if not description.strip():
        raise ValueError("Expense description cannot be empty")
    if client_request_id is not None and not 1 <= len(client_request_id) <= 100:
        raise ValueError("Invalid expense request identifier.")
    receipt = _receipt_fields(receipt_base64, receipt_mime_type)
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        expense = _build_expense(trip, description, amount, paid_by, split_among, shares,
                                 currency, exchange_rate_to_trip, receipt, category, spent_on)
        trip["expenses"].append(expense)
        _save(data, (trip_id, expense["id"], client_request_id))
    return _expense_view(expense, trip)


@server.tool()
def update_expense(trip_id: str, expense_id: str, description: str | None = None,
                   amount: str | int | float | None = None, paid_by: str | None = None,
                   split_among: list[str] | None = None,
                   shares: dict[str, str | int | float] | None = None,
                   currency: str | None = None, exchange_rate_to_trip: str | int | float | None = None,
                   receipt_base64: str | None = None, receipt_mime_type: str | None = None,
                   remove_receipt: bool = False, category: str | None = None,
                   spent_on: str | None = None) -> dict[str, Any]:
    """Update expense details and/or receipt. Supply amount and shares together when changing the split."""
    if remove_receipt and receipt_base64 is not None:
        raise ValueError("Use either remove_receipt or receipt_base64, not both")
    replacement_receipt = _receipt_fields(receipt_base64, receipt_mime_type)
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        old = _expense(trip, expense_id)
        new_description = (description if description is not None else old["description"]).strip()
        if not new_description:
            raise ValueError("Expense description cannot be empty")
        new_amount = amount if amount is not None else str(Decimal(old["amount_minor"]) / _MONEY_SCALE)
        new_currency = currency if currency is not None else old["currency"]
        new_rate = exchange_rate_to_trip if exchange_rate_to_trip is not None else old["exchange_rate_to_trip"]
        new_payer = paid_by if paid_by is not None else old["paid_by"]
        new_category = category if category is not None else old.get("category", "other")
        new_spent_on = spent_on if spent_on is not None else old.get("spent_on")
        changing_amount = amount is not None or currency is not None or exchange_rate_to_trip is not None
        if shares is not None and split_among is not None:
            raise ValueError("Use either shares or split_among, not both")
        if shares is not None:
            new_shares = shares
        elif split_among is not None:
            new_shares = None
        elif changing_amount:
            # Preserve custom amounts proportionally when the amount changes; otherwise keep same people.
            old_total = old["amount_minor"]
            target_total = _amount_to_minor_units(new_amount, _currency(new_currency))
            if target_total == old_total:
                new_shares = {p: str(Decimal(v) / _MONEY_SCALE) for p, v in old["shares_minor"].items()}
            else:
                raise ValueError("When changing amount, supply shares or split_among so the split is explicit")
        else:
            new_shares = {p: str(Decimal(v) / _MONEY_SCALE) for p, v in old["shares_minor"].items()}

        new_expense = _build_expense(trip, new_description, new_amount, new_payer, split_among,
                                     new_shares, new_currency, new_rate,
                                     None if remove_receipt else (replacement_receipt or old.get("receipt")),
                                     new_category, new_spent_on)
        new_expense["id"] = expense_id
        new_expense["created_at"] = old.get("created_at", new_expense["created_at"])
        new_expense["updated_at"] = _now()
        index = trip["expenses"].index(old)
        trip["expenses"][index] = new_expense
        _save(data)
        with _database_connection() as connection:
            connection.execute("UPDATE expense_approvals SET status='pending',note='',updated_at=? WHERE expense_id=?", (_now(), expense_id))
    return _expense_view(new_expense, trip)


@server.tool()
def delete_expense(trip_id: str, expense_id: str) -> dict[str, str]:
    """Permanently delete an expense and its attached receipt."""
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        expense = _expense(trip, expense_id)
        trip["expenses"].remove(expense)
        _save(data)
    return {"deleted_expense_id": expense_id, "status": "deleted"}


@server.tool()
def get_receipt(trip_id: str, expense_id: str) -> dict[str, str]:
    """Retrieve the base64 receipt image and its MIME type for an expense."""
    with _lock:
        _initialize_database()
        with _database_connection() as connection:
            row = connection.execute(
                "SELECT receipt_mime_type,receipt_data_base64 FROM expenses WHERE trip_id=? AND id=?",
                (trip_id, expense_id),
            ).fetchone()
        if row is None:
            raise ValueError(f"Expense '{expense_id}' was not found")
        if not row["receipt_mime_type"] or not row["receipt_data_base64"]:
            raise ValueError("This expense has no receipt image")
        return {"mime_type": row["receipt_mime_type"], "data_base64": row["receipt_data_base64"]}


@server.tool()
def list_trips(user_id: str | None = None) -> list[dict[str, Any]]:
    """List saved trips, participants, reporting currency, and expense counts."""
    with _lock:
        _initialize_database()
        with _database_connection() as connection:
            visibility = "JOIN trip_members mine ON mine.trip_id=t.id AND mine.user_id=?" if user_id else ""
            params = (user_id,) if user_id else ()
            trips = connection.execute(
                f"""SELECT t.id,t.name,t.currency,t.created_at,COUNT(DISTINCT e.id) AS expense_count
                   FROM trips t {visibility} LEFT JOIN expenses e ON e.trip_id=t.id
                   GROUP BY t.id,t.created_at ORDER BY t.created_at""", params
            ).fetchall()
            people_filter = " WHERE trip_id IN (SELECT trip_id FROM trip_members WHERE user_id=?)" if user_id else ""
            people = connection.execute("SELECT trip_id,name FROM participants" + people_filter +
                                        " ORDER BY trip_id,position", params).fetchall()
        participants: dict[str, list[str]] = {}
        for person in people:
            participants.setdefault(person["trip_id"], []).append(person["name"])
        return [{"trip_id": trip["id"], "name": trip["name"], "currency": trip["currency"],
                 "participants": participants.get(trip["id"], []), "expense_count": trip["expense_count"]}
                for trip in trips]


@server.tool()
def list_expenses(trip_id: str) -> list[dict[str, Any]]:
    """List a trip's expenses, splits, currencies, conversion rates, and receipt availability."""
    with _lock:
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        return [_expense_view(expense, trip) for expense in trip["expenses"]]


@server.tool()
def get_budget_summary(trip_id: str) -> dict[str, Any]:
    """Compare trip and category budgets with current spending in the trip's reporting currency."""
    with _lock:
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        return _budget_summary(trip_id, trip)


def _budget_summary(trip_id: str, trip: dict[str, Any]) -> dict[str, Any]:
    budget = trip.get("budget", {"total_minor": None, "categories_minor": {}})
    by_category: dict[str, int] = {}
    total_spent = 0
    for expense in trip["expenses"]:
        if not _is_expense_approved(trip, expense):
            continue
        amount_minor = expense["trip_amount_minor"]
        total_spent += amount_minor
        category = expense.get("category", "other")
        by_category[category] = by_category.get(category, 0) + amount_minor

    def budget_line(limit: int | None, spent: int) -> dict[str, Any]:
        return {"budget": None if limit is None else _money(limit, trip["currency"]),
                "spent": _money(spent, trip["currency"]),
                "remaining": None if limit is None else _money(limit - spent, trip["currency"]),
                "over_budget": limit is not None and spent > limit}

    category_names = sorted(set(by_category) | set(budget.get("categories_minor", {})))
    return {"trip_id": trip_id, "currency": trip["currency"],
            "total": budget_line(budget.get("total_minor"), total_spent),
            "categories": {category: budget_line(budget.get("categories_minor", {}).get(category),
                                                   by_category.get(category, 0))
                           for category in category_names}}


@server.tool()
def export_trip_csv(trip_id: str) -> dict[str, str | int]:
    """Export expenses as CSV text with original and converted amounts and split details."""
    with _lock:
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        expenses = list(trip["expenses"])
        trip_name = trip["name"]
        reporting_currency = trip["currency"]
    output = io.StringIO(newline="")
    fields = ["date", "description", "category", "paid_by", "amount", "currency",
              "amount_in_reporting_currency", "reporting_currency", "exchange_rate_to_trip", "shares"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for expense in expenses:
        writer.writerow({"date": expense.get("spent_on", ""), "description": expense["description"],
                         "category": expense.get("category", "other"), "paid_by": expense["paid_by"],
                         "amount": _decimal_money(expense["amount_minor"], expense["currency"]),
                         "currency": expense["currency"],
                         "amount_in_reporting_currency": _decimal_money(expense["trip_amount_minor"], reporting_currency),
                         "reporting_currency": reporting_currency,
                         "exchange_rate_to_trip": expense["exchange_rate_to_trip"],
                         "shares": json.dumps({person: f"{_decimal_money(value, expense['currency'])} {expense['currency']}"
                                               for person, value in expense["shares_minor"].items()},
                                              ensure_ascii=False)})
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "-", trip_name).strip("-") or "trip"
    return {"trip_name": trip_name, "filename": f"{safe_name}.csv",
            "expense_count": len(expenses), "csv": output.getvalue()}


def _calculate_balances(trip: dict[str, Any]) -> dict[str, int]:
    balances = {person: 0 for person in trip["participants"]}
    for expense in trip["expenses"]:
        if not _is_expense_approved(trip, expense):
            continue
        balances[expense["paid_by"]] += expense["trip_amount_minor"]
        for person, share in expense["trip_shares_minor"].items():
            balances[person] -= share
    for payment in trip.get("payments", []):
        balances[payment["paid_by"]] += payment["amount_minor"]
        balances[payment["paid_to"]] -= payment["amount_minor"]
    return balances


def _is_expense_approved(trip: dict[str, Any], expense: dict[str, Any]) -> bool:
    if not trip.get("_approval_required") or expense.get("created_at", "") < (trip.get("_approval_since") or ""):
        return True
    approvals = trip.get("_expense_approvals", {}).get(expense["id"], {})
    return bool(approvals) and all(item["status"] == "approved" for item in approvals.values())


@server.tool()
def record_settlement(trip_id: str, paid_by: str, paid_to: str,
                      amount: str | int | float, note: str = "") -> dict[str, Any]:
    """Record a repayment in the trip currency between a current debtor and creditor."""
    with _lock:
        data = _load(trip_id)
        trip = _trip(data, trip_id)
        amount_minor = _amount_to_minor_units(amount, trip["currency"])
        sender = _participant(trip, paid_by)
        recipient = _participant(trip, paid_to)
        if sender == recipient:
            raise ValueError("A participant cannot settle a balance with themselves")
        balances = _calculate_balances(trip)
        if balances[sender] >= 0:
            raise ValueError(f"{sender} does not currently owe money")
        if balances[recipient] <= 0:
            raise ValueError(f"{recipient} is not currently owed money")
        if amount_minor > min(-balances[sender], balances[recipient]):
            raise ValueError("Settlement exceeds the amount currently owed between these balances")
        payment = {"id": str(uuid.uuid4()), "paid_by": sender, "paid_to": recipient,
                   "amount_minor": amount_minor, "note": note.strip(), "created_at": _now()}
        trip.setdefault("payments", []).append(payment)
        _save(data)
    return {"settlement_id": payment["id"], "paid_by": sender, "paid_to": recipient,
            "amount": _money(amount_minor, trip["currency"]), "status": "recorded"}


@server.tool()
def list_settlements(trip_id: str) -> list[dict[str, Any]]:
    """List recorded reimbursements for a trip."""
    with _lock:
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        return [{"settlement_id": payment["id"], "paid_by": payment["paid_by"],
                 "paid_to": payment["paid_to"], "amount": _money(payment["amount_minor"], trip["currency"]),
                 "note": payment.get("note", ""), "created_at": payment.get("created_at")}
                for payment in trip.get("payments", [])]


@server.tool()
def get_balances(trip_id: str) -> dict[str, Any]:
    """Calculate net balances in the trip's reporting currency and suggest repayments."""
    with _lock:
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        return _balance_summary(trip_id, trip)


def _balance_summary(trip_id: str, trip: dict[str, Any]) -> dict[str, Any]:
    balances = _calculate_balances(trip)

    settlements = _suggested_settlements(balances, trip["currency"])
    return {"trip_id": trip_id, "trip_name": trip["name"], "reporting_currency": trip["currency"],
            "balances": {person: _money(value, trip["currency"]) for person, value in balances.items()},
            "settlements": settlements}


def _suggested_settlements(balances: dict[str, int], currency: str) -> list[dict[str, Any]]:
    debtors = [[person, -value] for person, value in balances.items() if value < 0]
    creditors = [[person, value] for person, value in balances.items() if value > 0]
    settlements = []
    debtor_index = creditor_index = 0
    while debtor_index < len(debtors) and creditor_index < len(creditors):
        debtor, owed = debtors[debtor_index]
        creditor, due = creditors[creditor_index]
        transfer = min(owed, due)
        settlements.append({"from": debtor, "to": creditor,
                            "amount": _money(transfer, currency)})
        debtors[debtor_index][1] -= transfer
        creditors[creditor_index][1] -= transfer
        if debtors[debtor_index][1] == 0:
            debtor_index += 1
        if creditors[creditor_index][1] == 0:
            creditor_index += 1
    return settlements


def _dashboard_summary(user_id: str | None) -> dict[str, Any]:
    """Calculate dashboard totals without loading receipt images or fetching each trip separately."""
    with _lock:
        trips = list_trips(user_id)
        balances = {trip["trip_id"]: dict.fromkeys(trip["participants"], 0) for trip in trips}
        spent = dict.fromkeys(balances, 0)
        if not trips:
            return {"trips": trips, "summaries": {}, "settlement_count": 0}
        visibility = " WHERE id IN (SELECT trip_id FROM trip_members WHERE user_id=?)" if user_id else ""
        params = (user_id,) if user_id else ()
        visible = f"WITH visible AS (SELECT id FROM trips{visibility}) "
        with _database_connection() as connection:
            approvals: dict[str, list[str]] = {}
            for row in connection.execute(visible + """SELECT a.expense_id,a.status FROM expense_approvals a
                    JOIN expenses e ON e.id=a.expense_id JOIN visible v ON v.id=e.trip_id""", params):
                approvals.setdefault(row["expense_id"], []).append(row["status"])
            approved: dict[str, str] = {}
            for row in connection.execute(visible + """SELECT e.id,e.trip_id,e.paid_by,e.trip_amount_minor,e.created_at,
                    s.approval_required,s.approval_since FROM expenses e JOIN visible v ON v.id=e.trip_id
                    LEFT JOIN trip_settings s ON s.trip_id=e.trip_id""", params):
                trip_id = row["trip_id"]
                if trip_id not in balances:
                    continue
                statuses = approvals.get(row["id"], [])
                if row["approval_required"] and row["created_at"] >= (row["approval_since"] or "") and not (
                        statuses and all(status == "approved" for status in statuses)):
                    continue
                approved[row["id"]] = trip_id
                spent[trip_id] += row["trip_amount_minor"]
                balances[trip_id][row["paid_by"]] += row["trip_amount_minor"]
            for row in connection.execute(visible + """SELECT s.expense_id,s.participant_name,s.trip_amount_minor
                    FROM expense_shares s JOIN expenses e ON e.id=s.expense_id JOIN visible v ON v.id=e.trip_id""", params):
                trip_id = approved.get(row["expense_id"])
                if trip_id:
                    balances[trip_id][row["participant_name"]] -= row["trip_amount_minor"]
            for row in connection.execute(visible + """SELECT p.trip_id,p.paid_by,p.paid_to,p.amount_minor
                    FROM settlements p JOIN visible v ON v.id=p.trip_id""", params):
                if row["trip_id"] in balances:
                    balances[row["trip_id"]][row["paid_by"]] += row["amount_minor"]
                    balances[row["trip_id"]][row["paid_to"]] -= row["amount_minor"]
        summaries = {trip["trip_id"]: {"total": {"spent": _money(spent[trip["trip_id"]], trip["currency"])}}
                     for trip in trips}
        count = sum(len(_suggested_settlements(balances[trip["trip_id"]], trip["currency"])) for trip in trips)
        return {"trips": trips, "summaries": summaries, "settlement_count": count}


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        kind, salt, expected = encoded.split("$", 2)
        return kind == "pbkdf2_sha256" and hmac.compare_digest(
            _password_hash(password, bytes.fromhex(salt)).split("$")[-1], expected)
    except (ValueError, TypeError):
        return False


def _verification_required() -> bool:
    return os.environ.get("EXPENSE_SPLITTER_REQUIRE_EMAIL_VERIFICATION") == "1"


def _email_delivery_configured() -> bool:
    return bool(os.environ.get("EXPENSE_SPLITTER_EMAIL_FROM") and (
        os.environ.get("EXPENSE_SPLITTER_BREVO_API_KEY") or os.environ.get("EXPENSE_SPLITTER_SMTP_HOST")))


async def _account_json(request: Request) -> dict[str, Any]:
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 16 * 1024:
            raise ValueError("Account request is too large.")
    body = json.loads(data)
    if not isinstance(body, dict):
        raise ValueError("Invalid account request.")
    return body


def _account_public_url(request: Request) -> str:
    return (os.environ.get("EXPENSE_SPLITTER_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")
            or str(request.base_url)).rstrip("/")


def _send_account_action(request: Request, user_id: str, email: str, purpose: str) -> None:
    token = secrets.token_urlsafe(40)
    digest = hashlib.sha256(token.encode()).hexdigest()
    expires = datetime.now(timezone.utc) + (timedelta(hours=24) if purpose == "verify" else timedelta(minutes=30))
    with _database_connection() as connection:
        connection.execute("DELETE FROM account_action_tokens WHERE user_id=? AND purpose=?", (user_id, purpose))
        connection.execute("INSERT INTO account_action_tokens(token_hash,user_id,purpose,expires_at) VALUES(?,?,?,?)",
                           (digest, user_id, purpose, expires.isoformat(timespec="seconds")))
    link = f"{_account_public_url(request)}/account/{purpose}#account-action={purpose}&token={token}"
    subject = "Verify your Budget Splitter email" if purpose == "verify" else "Reset your Budget Splitter password"
    try:
        _deliver_email(email, subject, f"{subject}\n\nOpen this link to continue:\n{link}\n\nIf you did not request this, you can ignore this email.")
    except Exception as exc:
        status = exc.code if isinstance(exc, urllib.error.HTTPError) else None
        logging.getLogger("uvicorn.error").error(
            "Account email delivery failed purpose=%s error_type=%s http_status=%s",
            purpose, type(exc).__name__, status or "unavailable")
        with _database_connection() as connection:
            connection.execute("DELETE FROM account_action_tokens WHERE token_hash=?", (digest,))
        raise
    logging.getLogger("uvicorn.error").info("Account email accepted by provider purpose=%s", purpose)


def _send_reset_safely(request: Request, user_id: str, email: str) -> None:
    try:
        _send_account_action(request, user_id, email, "reset")
    except Exception as exc:
        logging.getLogger("uvicorn.error").error("Password reset failed error_type=%s", type(exc).__name__)


def _consume_account_action(token: str, purpose: str, password: str = "") -> None:
    if not token or len(token) > 200:
        raise ValueError("This link is invalid or expired.")
    if purpose == "reset" and not 10 <= len(password) <= 1024:
        raise ValueError("Use a password between 10 and 1024 characters.")
    if purpose == "verify" and not 1 <= len(password) <= 1024:
        raise ValueError("Enter the password you used to create your account.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _database_connection() as connection:
        row = connection.execute(
            "DELETE FROM account_action_tokens WHERE token_hash=? AND purpose=? AND expires_at>? RETURNING user_id",
            (digest, purpose, _now())).fetchone()
        if not row:
            raise ValueError("This link is invalid or expired.")
        user_id = row["user_id"]
        if purpose == "verify":
            user = connection.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
            if not user or not _password_matches(password, user["password_hash"]):
                raise ValueError("The password is incorrect.")
        connection.execute("INSERT INTO account_email_verifications(user_id,verified_at) VALUES(?,?) "
                           "ON CONFLICT(user_id) DO NOTHING", (user_id, _now()))
        if purpose == "reset":
            connection.execute("UPDATE users SET password_hash=? WHERE id=?", (_password_hash(password), user_id))
            connection.execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
            connection.execute("DELETE FROM account_action_tokens WHERE user_id=?", (user_id,))


def _issue_session(user_id: str) -> tuple[str, str]:
    token = secrets.token_urlsafe(40)
    created = datetime.now(timezone.utc)
    expires = (created + timedelta(days=30)).isoformat(timespec="seconds")
    with _database_connection() as connection:
        connection.execute("INSERT INTO auth_sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
                           (hashlib.sha256(token.encode()).hexdigest(), user_id, expires,
                            created.isoformat(timespec="seconds")))
    return token, expires


def _session_user(token: str) -> str | None:
    if not token:
        return None
    _initialize_database()
    with _database_connection() as connection:
        row = connection.execute("SELECT user_id,expires_at FROM auth_sessions WHERE token_hash=?"
                                 + (" AND EXISTS(SELECT 1 FROM account_email_verifications v WHERE v.user_id=auth_sessions.user_id)"
                                    if _verification_required() else ""),
                                 (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    if not row or row["expires_at"] <= _now():
        return None
    return row["user_id"]


class _BearerAuthMiddleware:
    """Shared workspace token plus per-user sessions and trip-role checks."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")
        redis_url = os.environ.get("EXPENSE_SPLITTER_REDIS_URL", "").strip()
        if redis_url and redis_async is None:
            raise RuntimeError("Shared rate limiting requires the redis package.")
        self.rate_limit_redis = redis_async.from_url(redis_url, decode_responses=True) if redis_url else None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        global _auth_last_sweep
        path = scope.get("path", "")
        protected = scope["type"] == "http" and (path == "/mcp" or path.startswith("/mcp/")
                                                    or path == "/api" or path.startswith("/api/"))
        if not protected:
            await self.app(scope, receive, send)
            return
        public_auth_paths = {"/api/auth/register", "/api/auth/login", "/api/auth/forgot", "/api/auth/reset", "/api/auth/verify"}
        if path in public_auth_paths or path == "/api/account/delete" or (
            path.endswith("/ownership") and scope.get("method") == "POST"
        ):
            client = scope.get("client") or ("unknown", 0)
            if os.environ.get("EXPENSE_SPLITTER_TRUST_PROXY_HEADERS") == "1":
                header_name = os.environ.get("EXPENSE_SPLITTER_CLIENT_IP_HEADER", "x-forwarded-for").lower().encode("ascii", "ignore")
                forwarded_for = dict(scope.get("headers", [])).get(header_name, b"").decode("ascii", "ignore")
                if forwarded_for:
                    candidate = forwarded_for.split(",", 1)[0].strip()
                    try:
                        import ipaddress
                        client = (str(ipaddress.ip_address(candidate)), 0)
                    except ValueError:
                        pass
            now = time.monotonic()
            key = f"{client[0]}:{path}"
            if self.rate_limit_redis:
                try:
                    attempts = await self.rate_limit_redis.incr("expense-splitter:auth:" + key)
                    if attempts == 1:
                        await self.rate_limit_redis.expire("expense-splitter:auth:" + key, 300)
                    limited = attempts > 12
                except Exception:
                    await self._reject(send, 503, "Shared authentication rate limiting is unavailable. Try again shortly.")
                    return
            else:
                with _auth_attempts_lock:
                    if now - _auth_last_sweep >= 60 or len(_auth_attempts) >= 10000 and now - _auth_last_sweep >= 5:
                        expired = [entry for entry, stamps in _auth_attempts.items()
                                   if not stamps or now - stamps[-1] >= 300]
                        for entry in expired:
                            del _auth_attempts[entry]
                        _auth_last_sweep = now
                    if key not in _auth_attempts and len(_auth_attempts) >= 10000:
                        limited = True
                    else:
                        recent = [stamp for stamp in _auth_attempts.get(key, []) if now - stamp < 300]
                        limited = len(recent) >= 12
                        if not limited:
                            recent.append(now)
                            _auth_attempts[key] = recent
            if limited:
                await self._reject(send, 429, "Too many authentication attempts. Try again in a few minutes.")
                return
            if path in public_auth_paths:
                await self.app(scope, receive, send)
                return
        headers = dict(scope.get("headers", []))
        authorization = headers.get(b"authorization", b"")
        supplied = authorization.removeprefix(b"Bearer ").decode("utf-8", "ignore") if authorization.startswith(b"Bearer ") else ""
        if not authorization and path.startswith("/api/"):
            request = Request(scope)
            supplied = request.cookies.get(_SESSION_COOKIE, "")
            if supplied and scope.get("method") not in {"GET", "HEAD", "OPTIONS"}:
                expected = urlsplit(_account_public_url(request))
                origin = headers.get(b"origin", b"").decode("ascii", "ignore")
                if origin != f"{expected.scheme}://{expected.netloc}":
                    await self._reject(send, 403, "A same-origin request is required.")
                    return
        is_admin = bool(supplied) and hmac.compare_digest(supplied.encode(), self.token)
        user_id = None if is_admin else await run_in_threadpool(_session_user, supplied)
        if not is_admin and not user_id:
            await self._reject(send, 401, "Sign in to continue.")
            return
        expected_user = headers.get(b"x-account-id", b"").decode("utf-8", "ignore")
        if expected_user and expected_user != user_id:
            await self._reject(send, 403, "The signed-in account has changed.")
            return
        if path.startswith("/mcp") and not is_admin:
            await self._reject(send, 403, "Account sessions are for the trip interface; use the workspace token for MCP.")
            return
        if path.startswith("/api/admin/") and not is_admin:
            await self._reject(send, 403, "Workspace administrator access is required.")
            return
        scope.setdefault("state", {})["user_id"] = user_id
        scope["state"]["is_workspace_admin"] = is_admin
        is_claim = path.endswith("/claim")
        match = None if path == "/api/trips/restore" or is_claim else re.match(r"^/api/trips/([^/]+)", path)
        if user_id and match:
            trip_id = match.group(1)
            def find_membership():
                _initialize_database()
                with _database_connection() as connection:
                    return connection.execute("SELECT role FROM trip_members WHERE trip_id=? AND user_id=?",
                                              (trip_id, user_id)).fetchone()
            membership = await run_in_threadpool(find_membership)
            if not membership:
                await self._reject(send, 403, "You do not have access to this trip.")
                return
            role = membership["role"]
            scope["state"]["trip_role"] = role
            method = scope.get("method", "GET").upper()
            if path.endswith(("/contacts", "/invites", "/backup", "/ownership")) and role != "owner":
                await self._reject(send, 403, "Only the trip owner can access contacts, invitations, and backups.")
                return
            owner_only = path.endswith("/invites") or "/members/" in path or path.endswith("/backup") or path.endswith("/settings") or path.endswith("/contacts") or path.endswith("/final-settlement")
            if owner_only and method not in {"GET", "HEAD"} and role != "owner":
                await self._reject(send, 403, "Only the trip owner can manage this setting.")
                return
            if method not in {"GET", "HEAD", "OPTIONS"} and role == "viewer":
                await self._reject(send, 403, "Your trip role only allows viewing.")
                return
        elif user_id and path == "/api/trips" and scope.get("method", "GET").upper() != "GET":
            pass
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(send: Any, status: int, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def _store_operational_error(request_id: str, area: str, status: int) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    with _lock:
        _initialize_database()
        with _database_connection() as connection:
            connection.execute("DELETE FROM operational_errors WHERE created_at < ?", (cutoff,))
            connection.execute("INSERT INTO operational_errors(request_id,area,status,created_at) VALUES(?,?,?,?)",
                               (request_id, area, status, _now()))


def _queue_operational_error(request_id: str, area: str, status: int) -> None:
    global _operational_worker_started
    with _operational_worker_lock:
        if not _operational_worker_started:
            def worker():
                while True:
                    item = _operational_queue.get()
                    try:
                        _store_operational_error(*item)
                    except Exception:
                        logging.getLogger("uvicorn.error").error("Could not store operational error")
                    finally:
                        _operational_queue.task_done()
            threading.Thread(target=worker, name="operational-errors", daemon=True).start()
            _operational_worker_started = True
    try:
        _operational_queue.put_nowait((request_id, area, status))
    except queue.Full:
        logging.getLogger("uvicorn.error").error("Operational error queue is full")


class _RequestLogMiddleware:
    """Log operational failures without query strings, credentials or request bodies."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.logger = logging.getLogger("uvicorn.error")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex
        started = time.monotonic()
        status = 500
        response_started = False

        async def send_with_id(message: dict[str, Any]) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                message["headers"] = list(message.get("headers", [])) + [(b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            self.logger.error("request_error %s", json.dumps({"id": request_id, "type": type(exc).__name__}))
            if not response_started:
                await JSONResponse({"error": "An internal error occurred.", "request_id": request_id}, status_code=500)(scope, receive, send_with_id)
        finally:
            if status >= 500 or os.environ.get("EXPENSE_SPLITTER_REQUEST_LOGS") == "1":
                parts = scope.get("path", "").strip("/").split("/")
                area = "/".join(parts[:2]) if parts[0] == "api" and len(parts) > 1 else parts[0]
                if area not in {"api/auth", "api/account", "api/trips", "api/admin", "api/invites",
                                "api/notifications", "api/claimable-trips", "api/about", "healthz", "assets", "mcp"}:
                    area = "other"
                if status >= 500 and scope.get("path") not in {"/healthz", "/statusz"}:
                    _queue_operational_error(request_id, area, status)
                self.logger.log(logging.ERROR if status >= 500 else logging.INFO, "request %s",
                                json.dumps({"id": request_id, "method": scope.get("method"), "area": area,
                                            "status": status, "duration_ms": round((time.monotonic() - started) * 1000)}))


class _SecurityHeadersMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {key.lower() for key, _ in headers}
                for key, value in ((b"x-content-type-options", b"nosniff"),
                                   (b"referrer-policy", b"strict-origin-when-cross-origin"),
                                   (b"x-frame-options", b"DENY"),
                                   (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")):
                    if key not in existing:
                        headers.append((key, value))
                message["headers"] = headers
            await send(message)
        await self.app(scope, receive, send_with_headers)


def _api_error(exc: Exception) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=400)


def _request_user_id(request: Request) -> str | None:
    return request.scope.get("state", {}).get("user_id")


def _record_audit(trip_id: str, user_id: str | None, action: str,
                  target_id: str | None = None, details: dict[str, Any] | None = None) -> None:
    actor = "Workspace admin"
    with _database_connection() as connection:
        if user_id:
            row = connection.execute("SELECT participant_name FROM trip_members WHERE trip_id=? AND user_id=?", (trip_id, user_id)).fetchone()
            if row:
                actor = row["participant_name"]
        connection.execute("INSERT INTO audit_log(id,trip_id,user_id,actor_name,action,target_id,details_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                           (str(uuid.uuid4()), trip_id, user_id, actor, action, target_id,
                            json.dumps(details or {}, ensure_ascii=False), _now()))


def _notify_trip(trip_id: str, user_id: str | None, message: str) -> None:
    if not user_id:
        return
    with _database_connection() as connection:
        people = connection.execute("SELECT user_id FROM trip_members WHERE trip_id=? AND user_id<>?", (trip_id, user_id)).fetchall()
        connection.executemany("INSERT INTO notifications(id,user_id,trip_id,message,created_at) VALUES(?,?,?,?,?)",
                               [(str(uuid.uuid4()), item["user_id"], trip_id, message, _now()) for item in people])


async def _api_auth(request: Request) -> JSONResponse:
    operation = request.path_params["operation"]
    if operation not in {"me", "logout", "register", "login", "forgot", "reset", "verify"}:
        return JSONResponse({"error": "Unknown account operation."}, status_code=404)
    if request.method != ("GET" if operation == "me" else "POST"):
        return JSONResponse({"error": "Method not allowed."}, status_code=405)
    _initialize_database()
    if operation == "me":
        user_id = _request_user_id(request)
        if not user_id:
            return JSONResponse({"workspace_admin": True})
        with _database_connection() as connection:
            user = connection.execute("SELECT id,email,display_name FROM users WHERE id=?", (user_id,)).fetchone()
        return JSONResponse(dict(user) if user else {"error": "Account not found"}, status_code=200 if user else 404)
    if operation == "logout":
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ") or request.cookies.get(_SESSION_COOKIE, "")
        with _database_connection() as connection:
            connection.execute("DELETE FROM auth_sessions WHERE token_hash=?",
                               (hashlib.sha256(supplied.encode()).hexdigest(),))
        response = JSONResponse({"status": "signed out"})
        response.delete_cookie(_SESSION_COOKIE, path="/", httponly=True, samesite="lax")
        return response
    try:
        body = await _account_json(request)
        if operation == "verify":
            _consume_account_action(str(body.get("token", "")), "verify", str(body.get("password", "")))
            return JSONResponse({"status": "Email verified. You can now sign in."})
        if operation == "reset":
            _consume_account_action(str(body.get("token", "")), "reset", str(body.get("password", "")))
            return JSONResponse({"status": "Password updated. You can now sign in."})
        email = str(body.get("email", "")).strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise ValueError("Enter a valid email address")
        if operation == "forgot":
            if not _email_delivery_configured():
                return JSONResponse({"error": "Email delivery is not configured."}, status_code=503)
            with _database_connection() as connection:
                user = connection.execute("SELECT id FROM users WHERE email=? COLLATE NOCASE", (email,)).fetchone()
            if not user:
                logging.getLogger("uvicorn.error").info("Password reset requested for an unknown account")
            background = BackgroundTask(_send_reset_safely, request, user["id"], email) if user else None
            return JSONResponse({"status": "If an account exists, a password reset link has been sent."}, background=background)
        password = str(body.get("password", ""))
        if len(password) > 1024:
            raise ValueError("Password is too long.")
        if operation == "register":
            registration_code = os.environ.get("EXPENSE_SPLITTER_REGISTRATION_CODE", "").strip()
            if registration_code and not hmac.compare_digest(
                str(body.get("registration_code", "")).encode(), registration_code.encode()
            ):
                raise ValueError("A valid registration access code is required.")
            display_name = str(body.get("display_name", "")).strip()
            if len(display_name) < 2:
                raise ValueError("Enter your name")
            if len(password) < 10:
                raise ValueError("Use a password with at least 10 characters")
            user_id = str(uuid.uuid4())
            try:
                with _database_connection() as connection:
                    connection.execute("INSERT INTO users(id,email,display_name,password_hash,created_at) VALUES(?,?,?,?,?)",
                                       (user_id, email, display_name[:80], _password_hash(password), _now()))
            except DatabaseIntegrityErrors as exc:
                raise ValueError("An account already uses that email") from exc
        else:
            with _database_connection() as connection:
                user = connection.execute("SELECT id,password_hash FROM users WHERE email=? COLLATE NOCASE", (email,)).fetchone()
            if not user or not _password_matches(password, user["password_hash"]):
                raise ValueError("Email or password is incorrect")
            user_id = user["id"]
        if _verification_required():
            with _database_connection() as connection:
                verified = connection.execute("SELECT user_id FROM account_email_verifications WHERE user_id=?", (user_id,)).fetchone()
            if not verified:
                try:
                    await asyncio.to_thread(_send_account_action, request, user_id, email, "verify")
                except Exception:
                    return JSONResponse({"error": "Could not send the verification email. Try signing in again later."}, status_code=503)
                return JSONResponse({"verification_required": True, "status": "Check your email to verify your account."}, status_code=202)
        token, expires_at = _issue_session(user_id)
        with _database_connection() as connection:
            user = connection.execute("SELECT id,email,display_name FROM users WHERE id=?", (user_id,)).fetchone()
        response = JSONResponse({"token": token, "expires_at": expires_at, "user": dict(user)}, status_code=201 if operation == "register" else 200)
        response.set_cookie(_SESSION_COOKIE, token, max_age=30 * 24 * 60 * 60, path="/",
                            secure=urlsplit(_account_public_url(request)).scheme == "https",
                            httponly=True, samesite="lax")
        response.headers["Cache-Control"] = "no-store"
        return response
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_delete_account(request: Request) -> JSONResponse:
    user_id = _request_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Sign in to delete your account."}, status_code=403)
    try:
        body = await _account_json(request)
        password = str(body.get("password", ""))
        if body.get("confirmation") != "DELETE MY ACCOUNT" or not 1 <= len(password) <= 1024:
            raise ValueError("Enter your password and the required confirmation.")
        with _database_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            query = "SELECT id,email,password_hash FROM users WHERE id=?" + (" FOR UPDATE" if DATABASE_URL else "")
            user = connection.execute(query, (user_id,)).fetchone()
            if not user or not _password_matches(password, user["password_hash"]):
                raise ValueError("Your password is incorrect.")
            owned = connection.execute("SELECT trip_id FROM trip_members WHERE user_id=? AND role='owner'", (user_id,)).fetchall()
            if owned and body.get("delete_owned_trips") is not True:
                return JSONResponse({"error": "You own trips. Explicitly confirm deletion of all owned trips to continue."}, status_code=409)
            for trip in owned:
                connection.execute("DELETE FROM trips WHERE id=?", (trip["trip_id"],))
            connection.execute("DELETE FROM trip_invites WHERE invited_by=? OR LOWER(invited_email)=LOWER(?)",
                               (user_id, user["email"]))
            connection.execute("UPDATE audit_log SET user_id=NULL,actor_name='Deleted account' WHERE user_id=?", (user_id,))
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))
        return JSONResponse({"status": "Account deleted."})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return _api_error(exc)


async def _api_invites(request: Request) -> JSONResponse:
    trip_id = request.path_params.get("trip_id")
    try:
        if request.method == "POST":
            body = await request.json()
            participant = str(body.get("participant_name", "")).strip()
            role = str(body.get("role", "editor")).lower()
            email = str(body.get("email", "")).strip().lower() or None
            if role not in {"editor", "viewer"}:
                raise ValueError("Invite role must be editor or viewer")
            trip = _trip(_load(trip_id), trip_id)
            participant = _participant(trip, participant)
            raw_token = secrets.token_urlsafe(32)
            expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")
            user_id = _request_user_id(request)
            with _database_connection() as connection:
                connection.execute("INSERT INTO trip_invites(token_hash,trip_id,participant_name,role,invited_email,invited_by,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                                   (hashlib.sha256(raw_token.encode()).hexdigest(), trip_id, participant, role, email, user_id, expires, _now()))
            public_url = (os.environ.get("EXPENSE_SPLITTER_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")
                          or str(request.base_url)).rstrip("/")
            return JSONResponse({"invite_url": f"{public_url}/#invite={raw_token}",
                                 "participant_name": participant, "role": role, "expires_at": expires}, status_code=201)
        with _database_connection() as connection:
            rows = connection.execute("SELECT participant_name,role,invited_email,expires_at,accepted_at,created_at FROM trip_invites WHERE trip_id=? ORDER BY created_at DESC", (trip_id,)).fetchall()
        return JSONResponse([dict(row) for row in rows])
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


def _api_membership(request: Request) -> JSONResponse:
    user_id = _request_user_id(request)
    if not user_id:
        return JSONResponse({"role": "workspace_admin"})
    with _database_connection() as connection:
        row = connection.execute("SELECT participant_name,role FROM trip_members WHERE trip_id=? AND user_id=?",
                                 (request.path_params["trip_id"], user_id)).fetchone()
    return JSONResponse(dict(row) if row else {"error": "Not a trip member"}, status_code=200 if row else 404)


async def _api_ownership(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    user_id = _request_user_id(request)
    if not user_id:
        return JSONResponse({"error": "Sign in as the trip owner."}, status_code=403)
    try:
        if request.method == "GET":
            with _database_connection() as connection:
                rows = connection.execute("SELECT user_id,participant_name,role FROM trip_members WHERE trip_id=? AND user_id<>? AND role<>'owner' ORDER BY participant_name",
                                          (trip_id, user_id)).fetchall()
            return JSONResponse([dict(row) for row in rows])
        body = await _account_json(request)
        target = str(body.get("user_id", ""))
        password = str(body.get("password", ""))
        if body.get("confirmation") != "TRANSFER OWNERSHIP" or not target or target == user_id or not 1 <= len(password) <= 1024:
            raise ValueError("Select a member and confirm the transfer.")
        with _database_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if DATABASE_URL:
                for member_id in sorted((user_id, target)):
                    connection.execute("SELECT id FROM users WHERE id=? FOR UPDATE", (member_id,)).fetchone()
                connection.execute("SELECT id FROM trips WHERE id=? FOR UPDATE", (trip_id,)).fetchone()
            user = connection.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
            if not user or not _password_matches(password, user["password_hash"]):
                raise ValueError("Your password is incorrect.")
            owner = connection.execute("SELECT role FROM trip_members WHERE trip_id=? AND user_id=?", (trip_id, user_id)).fetchone()
            member = connection.execute("SELECT role FROM trip_members WHERE trip_id=? AND user_id=?", (trip_id, target)).fetchone()
            if not owner or owner["role"] != "owner" or not member or member["role"] == "owner":
                raise ValueError("The selected member cannot receive ownership.")
            connection.execute("UPDATE trip_members SET role='editor' WHERE trip_id=? AND user_id=?", (trip_id, user_id))
            connection.execute("UPDATE trip_members SET role='owner' WHERE trip_id=? AND user_id=?", (trip_id, target))
        _record_audit(trip_id, user_id, "transferred trip ownership", target)
        return JSONResponse({"status": "Trip ownership transferred."})
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_claim_trip(request: Request) -> JSONResponse:
    try:
        workspace_token = request.headers.get("x-workspace-token", "")
        configured_token = os.environ.get("EXPENSE_SPLITTER_TOKEN", "").encode("utf-8")
        if not workspace_token or not hmac.compare_digest(workspace_token.encode("utf-8"), configured_token):
            raise ValueError("The workspace admin token was not accepted")
        user_id = _request_user_id(request)
        if not user_id:
            raise ValueError("Sign in with your account before linking a trip")
        trip_id = request.path_params["trip_id"]
        body = await request.json()
        trip = _trip(_load(trip_id), trip_id)
        participant = _participant(trip, str(body.get("participant_name", "")))
        with _database_connection() as connection:
            members = connection.execute("SELECT COUNT(*) FROM trip_members WHERE trip_id=?", (trip_id,)).fetchone()[0]
            if members:
                raise ValueError("This trip is already linked to an account")
            connection.execute("INSERT INTO trip_members(trip_id,user_id,participant_name,role,joined_at) VALUES(?,?,?,?,?)",
                               (trip_id, user_id, participant, "owner", _now()))
        _record_audit(trip_id, user_id, "linked existing trip to account")
        return JSONResponse({"trip_id": trip_id, "participant_name": participant, "role": "owner"})
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


def _api_claimable_trips(request: Request) -> JSONResponse:
    if not request.scope.get("state", {}).get("is_workspace_admin"):
        return JSONResponse({"error": "Workspace admin token required"}, status_code=403)
    with _database_connection() as connection:
        rows = connection.execute("SELECT t.id,t.name,t.currency FROM trips t WHERE NOT EXISTS(SELECT 1 FROM trip_members m WHERE m.trip_id=t.id) ORDER BY t.rowid").fetchall()
        people = connection.execute("SELECT trip_id,name FROM participants ORDER BY trip_id,position").fetchall()
    participants: dict[str, list[str]] = {}
    for row in people:
        participants.setdefault(row["trip_id"], []).append(row["name"])
    return JSONResponse([{"trip_id": row["id"], "name": row["name"], "currency": row["currency"],
                          "participants": participants.get(row["id"], [])} for row in rows])


async def _api_accept_invite(request: Request) -> JSONResponse:
    try:
        token = str((await request.json()).get("token", ""))
        user_id = _request_user_id(request)
        if not token or not user_id:
            raise ValueError("Sign in and provide a valid invitation")
        with _database_connection() as connection:
            invite = connection.execute("SELECT * FROM trip_invites WHERE token_hash=?",
                                        (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
            user = connection.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
            if not invite or invite["accepted_at"] or invite["expires_at"] <= _now():
                raise ValueError("This invitation is invalid, expired, or already used")
            if invite["invited_email"] and invite["invited_email"].casefold() != user["email"].casefold():
                raise ValueError("Sign in with the email address this invitation was sent to")
            connection.execute("INSERT INTO trip_members(trip_id,user_id,participant_name,role,joined_at) VALUES(?,?,?,?,?)",
                               (invite["trip_id"], user_id, invite["participant_name"], invite["role"], _now()))
            connection.execute("UPDATE trip_invites SET accepted_at=? WHERE token_hash=?", (_now(), hashlib.sha256(token.encode()).hexdigest()))
            connection.execute("INSERT INTO notifications(id,user_id,trip_id,message,created_at) VALUES(?,?,?,?,?)",
                               (str(uuid.uuid4()), invite["invited_by"], invite["trip_id"], f"{user['email']} joined as {invite['participant_name']}.", _now()))
        return JSONResponse({"trip_id": invite["trip_id"], "participant_name": invite["participant_name"], "role": invite["role"]})
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


async def _api_comments(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "POST":
            body = await request.json()
            message = str(body.get("body", "")).strip()
            if not message or len(message) > 2000:
                raise ValueError("Comment must contain 1 to 2000 characters")
            user_id = _request_user_id(request)
            expense_id = body.get("expense_id")
            with _database_connection() as connection:
                member = connection.execute("SELECT participant_name FROM trip_members WHERE trip_id=? AND user_id=?", (trip_id, user_id)).fetchone()
                if expense_id and not connection.execute("SELECT 1 FROM expenses WHERE id=? AND trip_id=?", (expense_id, trip_id)).fetchone():
                    raise ValueError("Expense was not found in this trip")
                comment_id = str(uuid.uuid4())
                connection.execute("INSERT INTO trip_comments(id,trip_id,user_id,author_name,expense_id,body,created_at) VALUES(?,?,?,?,?,?,?)",
                                   (comment_id, trip_id, user_id, member["participant_name"], expense_id, message, _now()))
                notify = connection.execute("SELECT user_id FROM trip_members WHERE trip_id=? AND user_id<>?", (trip_id, user_id)).fetchall()
                connection.executemany("INSERT INTO notifications(id,user_id,trip_id,message,created_at) VALUES(?,?,?,?,?)",
                                       [(str(uuid.uuid4()), row["user_id"], trip_id,
                                         f"{member['participant_name']} commented in the trip.", _now()) for row in notify])
            return JSONResponse({"comment_id": comment_id, "author": member["participant_name"], "body": message, "created_at": _now()}, status_code=201)
        with _database_connection() as connection:
            rows = connection.execute("SELECT id AS comment_id,author_name AS author,expense_id,body,created_at FROM trip_comments WHERE trip_id=? ORDER BY created_at", (trip_id,)).fetchall()
        return JSONResponse([dict(row) for row in rows])
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


def _api_notifications(request: Request) -> JSONResponse:
    user_id = _request_user_id(request)
    if not user_id:
        return JSONResponse([])
    with _database_connection() as connection:
        if request.method == "GET":
            rows = connection.execute("SELECT id,trip_id,message,read_at,created_at FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 100", (user_id,)).fetchall()
            return JSONResponse([dict(row) for row in rows])
        notification_id = request.path_params.get("notification_id")
        connection.execute("UPDATE notifications SET read_at=? WHERE id=? AND user_id=?", (_now(), notification_id, user_id))
    return JSONResponse({"status": "read"})


async def _api_itinerary(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "POST":
            body = await request.json()
            title = str(body.get("title", "")).strip()
            if not title:
                raise ValueError("Itinerary item needs a title")
            item_id = str(uuid.uuid4())
            with _database_connection() as connection:
                connection.execute("INSERT INTO itinerary_items(id,trip_id,title,starts_at,location,notes,booking_reference,created_at) VALUES(?,?,?,?,?,?,?,?)",
                                   (item_id, trip_id, title[:120], body.get("starts_at"), str(body.get("location", ""))[:200],
                                    str(body.get("notes", ""))[:2000], str(body.get("booking_reference", ""))[:100], _now()))
            _record_audit(trip_id, _request_user_id(request), "added itinerary item", item_id, {"title": title})
            return JSONResponse({"item_id": item_id, "title": title}, status_code=201)
        if request.method == "DELETE":
            with _database_connection() as connection:
                connection.execute("DELETE FROM itinerary_items WHERE id=? AND trip_id=?", (request.path_params["item_id"], trip_id))
            _record_audit(trip_id, _request_user_id(request), "removed itinerary item", request.path_params["item_id"])
            return JSONResponse({"status": "deleted"})
        with _database_connection() as connection:
            rows = connection.execute("SELECT id AS item_id,title,starts_at,location,notes,booking_reference FROM itinerary_items WHERE trip_id=? ORDER BY starts_at,created_at", (trip_id,)).fetchall()
        return JSONResponse([dict(row) for row in rows])
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_person_budgets(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "PUT":
            body = await request.json()
            person = str(body.get("participant_name", "")).strip()
            trip = _trip(_load(trip_id), trip_id)
            person = _participant(trip, person)
            amount = _amount_to_minor_units(body["amount"], trip["currency"])
            with _database_connection() as connection:
                connection.execute("INSERT INTO person_budgets(trip_id,participant_name,amount_minor) VALUES(?,?,?) ON CONFLICT(trip_id,participant_name) DO UPDATE SET amount_minor=excluded.amount_minor", (trip_id, person, amount))
            _record_audit(trip_id, _request_user_id(request), "updated personal budget", details={"participant": person})
        trip = _trip(_load(trip_id, include_receipts=False), trip_id)
        spent = {person: 0 for person in trip["participants"]}
        for expense in trip["expenses"]:
            if not _is_expense_approved(trip, expense):
                continue
            for person, amount in expense["trip_shares_minor"].items():
                spent[person] += amount
        with _database_connection() as connection:
            limits = {row["participant_name"]: row["amount_minor"] for row in connection.execute("SELECT participant_name,amount_minor FROM person_budgets WHERE trip_id=?", (trip_id,))}
        return JSONResponse({person: {"budget": _money(limits[person], trip["currency"]) if person in limits else None,
                                      "spent": _money(spent[person], trip["currency"]),
                                      "over_budget": person in limits and spent[person] > limits[person]}
                             for person in trip["participants"]})
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_recurring(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "POST":
            body = await request.json()
            description = str(body.get("description", "")).strip()
            if not description:
                raise ValueError("Recurring expense needs a description")
            interval = int(body.get("interval_days", 30))
            if not 1 <= interval <= 365:
                raise ValueError("Repeat interval must be from 1 to 365 days")
            trip = _trip(_load(trip_id), trip_id)
            payer = _participant(trip, str(body.get("paid_by", "")))
            currency = _currency(body.get("currency", trip["currency"]))
            amount_minor = _amount_to_minor_units(body["amount"], currency)
            rate = _decimal(body.get("exchange_rate_to_trip", "1"), "Exchange rate")
            if rate <= 0 or (currency == trip["currency"] and rate != 1):
                raise ValueError("Enter a positive exchange rate (use 1 for the trip currency)")
            participants = body.get("split_among", trip["participants"])
            split_among = [_participant(trip, person) for person in participants]
            if not split_among:
                raise ValueError("Choose at least one participant")
            next_date = _iso_date(body.get("next_date"))
            recurring_id = str(uuid.uuid4())
            with _database_connection() as connection:
                connection.execute("INSERT INTO recurring_expenses(id,trip_id,description,amount_minor,currency,exchange_rate_to_trip,paid_by,category,interval_days,next_date,split_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (recurring_id, trip_id, description, amount_minor, currency, str(rate), payer,
                                    _category(body.get("category", "other")), interval, next_date,
                                    json.dumps(split_among), _now()))
            _record_audit(trip_id, _request_user_id(request), "scheduled recurring expense", recurring_id, {"description": description})
        elif request.method == "DELETE":
            with _database_connection() as connection:
                connection.execute("DELETE FROM recurring_expenses WHERE id=? AND trip_id=?", (request.path_params["recurring_id"], trip_id))
            return JSONResponse({"status": "deleted"})
        else:
            # Materialize due entries while holding the process lock so concurrent viewers cannot duplicate a run.
            today = date.today().isoformat()
            with _lock:
                with _database_connection() as connection:
                    due = connection.execute("SELECT * FROM recurring_expenses WHERE trip_id=? AND next_date<=? ORDER BY next_date", (trip_id, today)).fetchall()
                for item in due:
                    run_count = 0
                    next_date = date.fromisoformat(item["next_date"])
                    while next_date.isoformat() <= today and run_count < 12:
                        add_expense(trip_id, item["description"], str(Decimal(item["amount_minor"]) / _MONEY_SCALE),
                                    item["paid_by"], json.loads(item["split_json"]), None,
                                    item["currency"], item["exchange_rate_to_trip"],
                                    category=item["category"], spent_on=next_date.isoformat())
                        next_date += timedelta(days=item["interval_days"])
                        run_count += 1
                    with _database_connection() as connection:
                        connection.execute("UPDATE recurring_expenses SET next_date=? WHERE id=?", (next_date.isoformat(), item["id"]))
        with _database_connection() as connection:
            rows = connection.execute("SELECT id AS recurring_id,description,amount_minor,currency,exchange_rate_to_trip,paid_by,category,interval_days,next_date,split_json FROM recurring_expenses WHERE trip_id=? ORDER BY next_date", (trip_id,)).fetchall()
        return JSONResponse([{**dict(row), "amount": _money(row["amount_minor"], row["currency"]),
                              "split_among": json.loads(row["split_json"])} for row in rows])
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


async def _api_audit(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    with _database_connection() as connection:
        rows = connection.execute("SELECT actor_name,action,target_id,details_json,created_at FROM audit_log WHERE trip_id=? ORDER BY created_at DESC LIMIT 200", (trip_id,)).fetchall()
    return JSONResponse([{**dict(row), "details": json.loads(row["details_json"])} for row in rows])


async def _api_backup(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    trip = copy.deepcopy(_trip(_load(trip_id), trip_id))
    with _database_connection() as connection:
        itinerary = [dict(row) for row in connection.execute("SELECT title,starts_at,location,notes,booking_reference FROM itinerary_items WHERE trip_id=? ORDER BY starts_at", (trip_id,))]
        person_budgets = [dict(row) for row in connection.execute("SELECT participant_name,amount_minor FROM person_budgets WHERE trip_id=?", (trip_id,))]
        recurring = [dict(row) for row in connection.execute("SELECT description,amount_minor,currency,exchange_rate_to_trip,paid_by,category,interval_days,next_date,split_json FROM recurring_expenses WHERE trip_id=?", (trip_id,))]
    return JSONResponse({"backup_version": 2, "exported_at": _now(), "trip": trip,
                         "itinerary": itinerary, "person_budgets": person_budgets, "recurring": recurring})


async def _api_restore_backup(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        if body.get("backup_version") not in (1, 2) or not isinstance(body.get("trip"), dict):
            raise ValueError("Choose a valid Budget Splitter backup file")
        backup_trip = copy.deepcopy(body["trip"])
        source_id = str(backup_trip.get("id", "import"))
        upgraded = _upgrade_trip_data({"trips": {source_id: backup_trip}})["trips"][source_id]
        if body["backup_version"] == 1:
            _upgrade_v1_backup(upgraded, body.get("person_budgets", []), body.get("recurring", []))
        user_id = _request_user_id(request)
        if user_id:
            with _database_connection() as connection:
                user = connection.execute("SELECT display_name FROM users WHERE id=?", (user_id,)).fetchone()
            if not any(name.casefold() == user["display_name"].casefold() for name in upgraded["participants"]):
                upgraded["participants"].insert(0, user["display_name"])
        new_id = str(uuid.uuid4())
        upgraded["id"] = new_id
        upgraded["name"] = f"{upgraded['name']} (restored)"[:80]
        upgraded["created_at"] = _now()
        for expense in upgraded["expenses"]:
            expense["id"] = str(uuid.uuid4())
        for payment in upgraded["payments"]:
            payment["id"] = str(uuid.uuid4())
        data = {"trips": {new_id: upgraded}, "_baseline_trips": {}}
        with _lock:
            _save(data)
            if user_id:
                with _database_connection() as connection:
                    connection.execute("INSERT INTO trip_members(trip_id,user_id,participant_name,role,joined_at) VALUES(?,?,?,?,?)",
                                       (new_id, user_id, upgraded["participants"][0], "owner", _now()))
                    for row in body.get("itinerary", []):
                        connection.execute("INSERT INTO itinerary_items(id,trip_id,title,starts_at,location,notes,booking_reference,created_at) VALUES(?,?,?,?,?,?,?,?)",
                                           (str(uuid.uuid4()), new_id, str(row.get("title", ""))[:120], row.get("starts_at"), str(row.get("location", ""))[:200], str(row.get("notes", ""))[:2000], str(row.get("booking_reference", ""))[:100], _now()))
                    for row in body.get("person_budgets", []):
                        connection.execute("INSERT INTO person_budgets(trip_id,participant_name,amount_minor) VALUES(?,?,?)", (new_id, row["participant_name"], int(row["amount_minor"])))
                    for row in body.get("recurring", []):
                        connection.execute("INSERT INTO recurring_expenses(id,trip_id,description,amount_minor,currency,exchange_rate_to_trip,paid_by,category,interval_days,next_date,split_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                           (str(uuid.uuid4()), new_id, row["description"], int(row["amount_minor"]), row["currency"], row.get("exchange_rate_to_trip", "1"), row["paid_by"], row["category"], int(row["interval_days"]), row["next_date"], row["split_json"], _now()))
        _record_audit(new_id, user_id, "restored trip backup", details={"source_trip": backup_trip.get("name")})
        return JSONResponse({"trip_id": new_id, "name": upgraded["name"], "currency": upgraded["currency"], "participants": upgraded["participants"]}, status_code=201)
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


async def _ui_index(request: Request) -> FileResponse:
    return FileResponse(_WEB_DIR / "index.html")


async def _asset_links(request: Request) -> FileResponse:
    return FileResponse(_WEB_DIR / "assetlinks.json", media_type="application/json")


async def _ui_manifest(request: Request) -> FileResponse:
    return FileResponse(_WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")


async def _ui_service_worker(request: Request) -> FileResponse:
    return FileResponse(_WEB_DIR / "sw.js", media_type="application/javascript")


def _healthz(request: Request) -> JSONResponse:
    try:
        _initialize_database()
        with _database_connection() as connection:
            connection.execute("SELECT 1").fetchone()
        return JSONResponse({"status": "ok", "database": "ok", "time": _now()})
    except Exception:
        return JSONResponse({"status": "unavailable", "database": "unavailable"}, status_code=503)


def _statusz(request: Request) -> JSONResponse:
    """Public aggregate health for external monitoring, with no request details."""
    try:
        _initialize_database()
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat(timespec="seconds")
        with _database_connection() as connection:
            expired = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
            connection.execute("DELETE FROM operational_errors WHERE created_at < ?", (expired,))
            failures = connection.execute(
                "SELECT COUNT(*) FROM operational_errors WHERE created_at >= ?", (cutoff,)
            ).fetchone()[0]
        if failures >= 5:
            return JSONResponse({"status": "degraded"}, status_code=503)
        return JSONResponse({"status": "ok"})
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)


async def _api_admin_backup(request: Request) -> FileResponse:
    _initialize_database()
    descriptor, filename = tempfile.mkstemp(prefix="trip-expense-backup-", suffix=".sqlite3")
    os.close(descriptor)
    try:
        if DATABASE_URL:
            parts = urlsplit(DATABASE_URL)
            pg_dump = shutil.which("pg_dump")
            if not pg_dump:
                raise RuntimeError("PostgreSQL backups require pg_dump to be installed on the app host.")
            env = os.environ.copy()
            env.update({"PGHOST": parts.hostname or "", "PGPORT": str(parts.port or 5432),
                        "PGUSER": unquote(parts.username or ""), "PGPASSWORD": unquote(parts.password or ""),
                        "PGDATABASE": unquote(parts.path.lstrip("/"))})
            for key, value in parse_qsl(parts.query):
                if key.lower() == "sslmode":
                    env["PGSSLMODE"] = value
            subprocess.run([pg_dump, "--format=custom", "--file", filename], env=env,
                           capture_output=True, text=True, timeout=180, check=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            return FileResponse(filename, media_type="application/octet-stream", filename=f"trip-expense-backup-{stamp}.dump",
                                background=BackgroundTask(os.unlink, filename))
        source = sqlite3.connect(f"file:{DATABASE_FILE.resolve().as_posix()}?mode=ro", uri=True, timeout=20)
        destination = sqlite3.connect(filename, timeout=20)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return FileResponse(filename, media_type="application/vnd.sqlite3", filename=f"trip-expense-backup-{stamp}.sqlite3",
                            background=BackgroundTask(os.unlink, filename))
    except Exception:
        if os.path.exists(filename):
            os.unlink(filename)
        raise


def _validated_contact(email_value: Any, phone_value: Any, *, require_one: bool = False) -> tuple[str, str]:
    email = str(email_value or "").strip()
    phone = str(phone_value or "").strip()
    if email and (len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
        raise ValueError("Enter a valid email address")
    if phone:
        # Accept common human formatting while storing a normalized international
        # number. A leading 00 is the international dialing prefix in many countries.
        if not re.fullmatch(r"(?:\+|00)?[0-9\s().-]+", phone):
            raise ValueError("Enter an international phone number using its country calling code")
        compact = re.sub(r"[\s().-]", "", phone)
        if compact.startswith("00"):
            compact = "+" + compact[2:]
        elif not compact.startswith("+"):
            raise ValueError("Start the phone number with + and its country calling code (or use the international 00 prefix)")
        if not re.fullmatch(r"\+[1-9]\d{6,14}", compact):
            raise ValueError("Enter a valid international phone number with its country calling code (7–15 digits)")
        phone = compact
    if require_one and not email and not phone:
        raise ValueError("Provide an email address or phone number for every trip member")
    return email, phone


async def _api_trips(request: Request) -> JSONResponse:
    if request.method == "GET":
        if request.query_params.get("summary") == "1":
            return JSONResponse(await run_in_threadpool(_dashboard_summary, _request_user_id(request)))
        return JSONResponse(await run_in_threadpool(list_trips, _request_user_id(request)))
    try:
        body = await request.json()
        participants = body["participants"]
        user_id = _request_user_id(request)
        if user_id:
            with _database_connection() as connection:
                user = connection.execute("SELECT display_name FROM users WHERE id=?", (user_id,)).fetchone()
            owner_name = user["display_name"]
            participants = [str(name).strip() for name in participants if str(name).strip().casefold() != owner_name.casefold()]
            participants.insert(0, owner_name)
        contacts = body.get("contacts")
        prepared_contacts: list[tuple[str, str, str]] = []
        if contacts is not None:
            if not isinstance(contacts, list):
                raise ValueError("Trip contacts must be a list")
            participant_names = {str(name).strip().casefold(): str(name).strip() for name in participants if str(name).strip()}
            contact_map: dict[str, tuple[str, str, str]] = {}
            for contact in contacts:
                if not isinstance(contact, dict):
                    raise ValueError("Each member contact must be an object")
                input_name = str(contact.get("participant_name", "")).strip()
                participant = participant_names.get(input_name.casefold())
                if not participant:
                    raise ValueError(f"Contact does not match a trip member: {input_name or '(blank name)'}")
                email, phone = _validated_contact(contact.get("email"), contact.get("phone"), require_one=True)
                if participant.casefold() in contact_map:
                    raise ValueError(f"Contact was entered more than once for {participant}")
                contact_map[participant.casefold()] = (participant, email, phone)
            missing = [name for key, name in participant_names.items() if key not in contact_map]
            if missing:
                raise ValueError("Add an email or mobile number for every member: " + ", ".join(missing))
            prepared_contacts = list(contact_map.values())
        result = create_trip(body["name"], participants, body.get("currency", "USD"), owner_user_id=user_id)
        if prepared_contacts:
            with _database_connection() as connection:
                connection.executemany("INSERT INTO participant_contacts(trip_id,participant_name,email,phone,updated_at) VALUES(?,?,?,?,?)",
                                       [(result["trip_id"], name, email, phone, _now()) for name, email, phone in prepared_contacts])
        _record_audit(result["trip_id"], user_id, "created trip", details={"name": result["name"]})
        return JSONResponse(result, status_code=201)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


def _expense_list_with_approvals(trip_id: str, trip: dict[str, Any]) -> list[dict[str, Any]]:
    expenses = [_expense_view(expense, trip) for expense in trip["expenses"]]
    approvals_by_expense: dict[str, list[dict[str, Any]]] = {}
    with _database_connection() as connection:
        for row in connection.execute("""SELECT a.expense_id,u.display_name AS author,a.status,a.note
                FROM expense_approvals a JOIN users u ON u.id=a.user_id
                JOIN expenses e ON e.id=a.expense_id WHERE e.trip_id=?""", (trip_id,)):
            approvals_by_expense.setdefault(row["expense_id"], []).append(
                {"author": row["author"], "status": row["status"], "note": row["note"]})
    for expense in expenses:
        approvals = approvals_by_expense.get(expense["expense_id"], [])
        expense["approval_required"] = trip.get("_approval_required", False)
        expense["approvals"] = approvals
        expense["pending_approvals"] = sum(row["status"] == "pending" for row in approvals)
        expense["flagged_approvals"] = sum(row["status"] == "flagged" for row in approvals)
    return expenses


async def _api_trip_workspace(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]

    def load_workspace():
        with _lock:
            trip = _trip(_load(trip_id, include_receipts=False), trip_id)
            return {
                "role": request.scope.get("state", {}).get("trip_role", "workspace_admin"),
                "expenses": _expense_list_with_approvals(trip_id, trip),
                "balances": _balance_summary(trip_id, trip),
                "budget": _budget_summary(trip_id, trip),
            }

    try:
        return JSONResponse(await run_in_threadpool(load_workspace))
    except ValueError as exc:
        return _api_error(exc)


async def _api_expenses(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            def load_expenses():
                with _lock:
                    trip = _trip(_load(trip_id, include_receipts=False), trip_id)
                    return _expense_list_with_approvals(trip_id, trip)
            return JSONResponse(await run_in_threadpool(load_expenses))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        request_id = body.pop("client_request_id", None)
        if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 100):
            raise ValueError("Invalid expense request identifier.")
        if request_id:
            with _database_connection() as connection:
                prior = connection.execute("SELECT expense_id FROM expense_request_keys WHERE request_id=? AND trip_id=?", (request_id, trip_id)).fetchone()
            if prior:
                existing = next((item for item in list_expenses(trip_id) if item["expense_id"] == prior["expense_id"]), None)
                if existing:
                    return JSONResponse(existing, status_code=200)
        result = await run_in_threadpool(add_expense, trip_id=trip_id, client_request_id=request_id, **body)
        with _database_connection() as connection:
            setting = connection.execute("SELECT approval_required FROM trip_settings WHERE trip_id=?", (trip_id,)).fetchone()
            if setting and setting["approval_required"]:
                connection.execute("UPDATE expense_approvals SET status='approved',updated_at=? WHERE expense_id=? AND user_id=?",
                                   (_now(), result["expense_id"], _request_user_id(request)))
        _record_audit(trip_id, _request_user_id(request), "added expense", result.get("expense_id"), {"description": result.get("description")})
        _notify_trip(trip_id, _request_user_id(request), f"A new expense was added: {result.get('description')}.")
        return JSONResponse(result, status_code=201)
    except _DuplicateExpense as exc:
        existing = next((item for item in list_expenses(trip_id) if item["expense_id"] == exc.expense_id), None)
        return JSONResponse(existing or {"error": "The original expense was removed."}, status_code=200 if existing else 409)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_expense(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    expense_id = request.path_params["expense_id"]
    if request.method == "DELETE":
        try:
            result = delete_expense(trip_id, expense_id)
            _record_audit(trip_id, _request_user_id(request), "deleted expense", expense_id)
            _notify_trip(trip_id, _request_user_id(request), "An expense was deleted.")
            return JSONResponse(result)
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        result = update_expense(trip_id, expense_id, **body)
        with _database_connection() as connection:
            connection.execute("UPDATE expense_approvals SET status='approved',updated_at=? WHERE expense_id=? AND user_id=?",
                               (_now(), expense_id, _request_user_id(request)))
        _record_audit(trip_id, _request_user_id(request), "updated expense", expense_id, {"description": result.get("description")})
        _notify_trip(trip_id, _request_user_id(request), f"An expense was updated: {result.get('description')}.")
        return JSONResponse(result)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_expense_approval(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        status = str(body.get("status", "")).lower()
        if status not in {"approved", "flagged"}:
            raise ValueError("Choose approved or flagged")
        trip_id, expense_id, user_id = request.path_params["trip_id"], request.path_params["expense_id"], _request_user_id(request)
        with _database_connection() as connection:
            membership = connection.execute("SELECT participant_name FROM trip_members WHERE trip_id=? AND user_id=?", (trip_id, user_id)).fetchone()
            if not membership:
                raise ValueError("You must join this trip to review expenses")
            if not connection.execute("SELECT 1 FROM expenses WHERE id=? AND trip_id=?", (expense_id, trip_id)).fetchone():
                raise ValueError("Expense was not found in this trip")
            connection.execute("INSERT INTO expense_approvals(expense_id,user_id,status,note,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(expense_id,user_id) DO UPDATE SET status=excluded.status,note=excluded.note,updated_at=excluded.updated_at",
                               (expense_id, user_id, status, str(body.get("note", ""))[:500], _now()))
        _record_audit(trip_id, user_id, f"{status} expense", expense_id)
        _notify_trip(trip_id, user_id, f"{membership['participant_name']} {status} an expense.")
        return JSONResponse({"expense_id": expense_id, "status": status})
    except (ValueError, KeyError, TypeError, *DatabaseIntegrityErrors) as exc:
        return _api_error(exc)


async def _api_trip_settings(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        with _database_connection() as connection:
            setting = connection.execute("SELECT approval_required,approval_since FROM trip_settings WHERE trip_id=?", (trip_id,)).fetchone()
        return JSONResponse({"approval_required": bool(setting["approval_required"]), "approval_since": setting["approval_since"]} if setting else {"approval_required": False, "approval_since": None})
    try:
        enabled = bool((await request.json()).get("approval_required"))
        with _database_connection() as connection:
            connection.execute("INSERT INTO trip_settings(trip_id,approval_required,approval_since) VALUES(?,?,?) ON CONFLICT(trip_id) DO UPDATE SET approval_required=excluded.approval_required,approval_since=excluded.approval_since",
                               (trip_id, int(enabled), _now() if enabled else None))
        _record_audit(trip_id, _request_user_id(request), "changed expense approval setting", details={"enabled": enabled})
        return JSONResponse({"approval_required": enabled})
    except (ValueError, TypeError) as exc:
        return _api_error(exc)


async def _api_receipt(request: Request) -> JSONResponse:
    try:
        result = get_receipt(request.path_params["trip_id"], request.path_params["expense_id"])
        return JSONResponse(result)
    except ValueError as exc:
        return _api_error(exc)


def _api_balances(request: Request) -> JSONResponse:
    try:
        return JSONResponse(get_balances(request.path_params["trip_id"]))
    except ValueError as exc:
        return _api_error(exc)


async def _api_budget(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            return JSONResponse(await run_in_threadpool(get_budget_summary, trip_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        result = await run_in_threadpool(set_trip_budget, trip_id, body.get("amount"), body.get("category", "total"))
        _record_audit(trip_id, _request_user_id(request), "updated budget", details={"category": body.get("category", "total")})
        return JSONResponse(result)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_settlements(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            return JSONResponse(await run_in_threadpool(list_settlements, trip_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        result = await run_in_threadpool(record_settlement, trip_id, **body)
        _record_audit(trip_id, _request_user_id(request), "recorded repayment", result.get("settlement_id"), {"amount": result.get("amount")})
        _notify_trip(trip_id, _request_user_id(request), f"A repayment was recorded: {result.get('amount')}.")
        return JSONResponse(result, status_code=201)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_participants(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "POST":
            body = await request.json()
            return JSONResponse(add_participant(trip_id, body["name"]), status_code=201)
        return JSONResponse(remove_participant(trip_id, request.path_params["name"]))
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


def _deliver_email(recipient: str, subject: str, body: str) -> None:
    host = os.environ.get("EXPENSE_SPLITTER_SMTP_HOST", "")
    sender = os.environ.get("EXPENSE_SPLITTER_EMAIL_FROM", "")
    brevo_key = os.environ.get("EXPENSE_SPLITTER_BREVO_API_KEY", "").strip()
    if brevo_key and sender:
        from email.utils import parseaddr
        name, address = parseaddr(sender)
        payload = json.dumps({"sender": {"name": name or "Budget Splitter", "email": address},
                              "to": [{"email": recipient}], "subject": subject,
                              "textContent": body}).encode("utf-8")
        request = urllib.request.Request("https://api.brevo.com/v3/smtp/email", data=payload,
                                         headers={"api-key": brevo_key, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status >= 300:
                raise RuntimeError(f"Email provider returned HTTP {response.status}.")
        return
    if not host or not sender:
        raise RuntimeError("Email delivery requires a sender and either Brevo or SMTP configuration.")
    from email.message import EmailMessage
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, recipient, subject
    message.set_content(body)
    port = int(os.environ.get("EXPENSE_SPLITTER_SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=20) as client:
        client.starttls()
        user = os.environ.get("EXPENSE_SPLITTER_SMTP_USER", "")
        password = os.environ.get("EXPENSE_SPLITTER_SMTP_PASSWORD", "")
        if user:
            client.login(user, password)
        client.send_message(message)


def _deliver_sms(recipient: str, body: str) -> None:
    sid = os.environ.get("EXPENSE_SPLITTER_TWILIO_ACCOUNT_SID", "")
    token = os.environ.get("EXPENSE_SPLITTER_TWILIO_AUTH_TOKEN", "")
    sender = os.environ.get("EXPENSE_SPLITTER_TWILIO_FROM", "")
    if not sid or not token or not sender:
        raise RuntimeError("SMS delivery is not configured (Twilio SID, token, and sender are required).")
    payload = urllib.parse.urlencode({"To": recipient, "From": sender, "Body": body}).encode()
    request = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", data=payload)
    request.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status >= 300:
            raise RuntimeError(f"SMS provider returned HTTP {response.status}.")


async def _api_trip_contacts(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        if request.method == "PUT":
            trip = _trip(await run_in_threadpool(_load, trip_id, include_receipts=False), trip_id)
            body = await request.json()
            person = _participant(trip, str(body.get("participant_name", "")))
            email, phone = _validated_contact(body.get("email"), body.get("phone"))
            with _database_connection() as connection:
                connection.execute("INSERT INTO participant_contacts(trip_id,participant_name,email,phone,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(trip_id,participant_name) DO UPDATE SET email=excluded.email,phone=excluded.phone,updated_at=excluded.updated_at",
                                   (trip_id, person, email, phone, _now()))
            _record_audit(trip_id, _request_user_id(request), "updated settlement contact", details={"participant": person})
        with _database_connection() as connection:
            rows = connection.execute("SELECT p.name,COALESCE(c.email,'') email,COALESCE(c.phone,'') phone FROM participants p LEFT JOIN participant_contacts c ON c.trip_id=p.trip_id AND c.participant_name=p.name WHERE p.trip_id=? ORDER BY p.position", (trip_id,)).fetchall()
        return JSONResponse([dict(row) for row in rows])
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_final_settlement(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    try:
        body = await request.json()
        requested_member = str(body.get("participant_name") or "").strip()
        trip = _trip(_load(trip_id), trip_id)
        with _database_connection() as connection:
            contacts = connection.execute("SELECT p.name,COALESCE(c.email,'') email,COALESCE(c.phone,'') phone FROM participants p LEFT JOIN participant_contacts c ON c.trip_id=p.trip_id AND c.participant_name=p.name WHERE p.trip_id=? ORDER BY p.position", (trip_id,)).fetchall()
        if requested_member:
            contacts = [contact for contact in contacts if contact["name"].casefold() == requested_member.casefold()]
            if not contacts:
                raise ValueError("That person is not a member of this trip.")
        missing = [row["name"] for row in contacts if not row["email"] and not row["phone"]]
        if missing:
            if requested_member:
                raise ValueError(f"Add an email address or phone number for {missing[0]} first.")
            raise ValueError("Add an email address or phone number for every member first: " + ", ".join(missing))
        balances = get_balances(trip_id)
        results = []
        suggested = balances["settlements"]
        for contact in contacts:
            name = contact["name"]
            transfers = [item for item in suggested if item["from"] == name or item["to"] == name]
            transfer_text = "\n".join(f"{item['from']} pays {item['to']}: {item['amount']}" for item in transfers) or "Everyone is settled up."
            personal = [f"{item['from']} pays you {item['amount']}" if item["to"] == name else f"You pay {item['to']} {item['amount']}" for item in transfers]
            detail = "\n".join(personal) or "You have no amount to pay or receive."
            message = f"Final settlement for {trip['name']}\n\nHi {name},\n\nYour settlement summary:\n{detail}\n\nAll suggested transfers ({trip['currency']}):\n{transfer_text}"
            channels = []
            errors = []
            if contact["email"]:
                try:
                    _deliver_email(contact["email"], f"Final trip settlement: {trip['name']}", message)
                    channels.append("email")
                except Exception as exc:
                    errors.append(f"email: {exc}")
            if contact["phone"]:
                try:
                    _deliver_sms(contact["phone"], message)
                    channels.append("sms")
                except Exception as exc:
                    errors.append(f"sms: {exc}")
            results.append({"participant": name, "sent_via": channels, "errors": errors})
        sent = sum(bool(item["sent_via"]) for item in results)
        _record_audit(trip_id, _request_user_id(request), "sent final settlement summary", details={"members": len(results), "delivered": sent, "participant": requested_member or None})
        return JSONResponse({"members": results, "delivered": sent, "total": len(results), "complete": sent == len(results)})
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_delivery_status(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    trip = _trip(_load(trip_id), trip_id)
    return JSONResponse({"trip_id": trip_id, "email_configured": bool(
        (os.environ.get("EXPENSE_SPLITTER_BREVO_API_KEY") or os.environ.get("EXPENSE_SPLITTER_SMTP_HOST"))
        and os.environ.get("EXPENSE_SPLITTER_EMAIL_FROM")),
        "sms_configured": bool(os.environ.get("EXPENSE_SPLITTER_TWILIO_ACCOUNT_SID") and
                                os.environ.get("EXPENSE_SPLITTER_TWILIO_AUTH_TOKEN") and
                                os.environ.get("EXPENSE_SPLITTER_TWILIO_FROM"))})


async def _api_about(request: Request) -> JSONResponse:
    try:
        profile = json.loads((_WEB_DIR / "founder-profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        profile = {}
    if not isinstance(profile, dict):
        profile = {}

    def founder_setting(key: str, field: str) -> str:
        return str(os.environ.get(f"EXPENSE_SPLITTER_FOUNDER_{key}", profile.get(field, "")) or "").strip()

    photo = next((name for name in ("founder-photo.jpg", "founder-photo.jpeg", "founder-photo.png", "founder-photo.webp")
                  if (_WEB_DIR / name).is_file()), "")
    return JSONResponse({
        "app_name": "Budget Splitter",
        "tagline": "Good trips, clear tabs.",
        "description": "A calmer way to plan trips, track shared costs, and settle up together.",
        "founder_name": founder_setting("NAME", "name"),
        "founder_title": founder_setting("TITLE", "title"),
        "founder_bio": os.environ.get("EXPENSE_SPLITTER_FOUNDER_BIO", "").strip(),
        "founder_photo_url": f"/assets/{photo}" if photo else "",
        "founder_story": profile.get("story", []) if isinstance(profile.get("story"), list) else [],
        "github_url": founder_setting("GITHUB", "github"),
        "linkedin_url": founder_setting("LINKEDIN", "linkedin"),
        "contact_email": founder_setting("EMAIL", "email"),
    })


async def _api_export(request: Request) -> JSONResponse:
    try:
        return JSONResponse(export_trip_csv(request.path_params["trip_id"]))
    except ValueError as exc:
        return _api_error(exc)


def _web_routes() -> list[Any]:
    return [
        Route("/", _ui_index),
        Route("/account/reset", _ui_index),
        Route("/account/verify", _ui_index),
        Route("/.well-known/assetlinks.json", _asset_links),
        Route("/healthz", _healthz, methods=["GET"]),
        Route("/statusz", _statusz, methods=["GET"]),
        Route("/api/admin/database-backup", _api_admin_backup, methods=["GET"]),
        Route("/manifest.webmanifest", _ui_manifest),
        Route("/sw.js", _ui_service_worker),
        Mount("/assets", app=StaticFiles(directory=_WEB_DIR), name="assets"),
        Route("/api/auth/{operation:str}", _api_auth, methods=["GET", "POST"]),
        Route("/api/account/delete", _api_delete_account, methods=["POST"]),
        Route("/api/invites/accept", _api_accept_invite, methods=["POST"]),
        Route("/api/notifications", _api_notifications, methods=["GET"]),
        Route("/api/notifications/{notification_id:str}", _api_notifications, methods=["PATCH"]),
        Route("/api/claimable-trips", _api_claimable_trips, methods=["GET"]),
        Route("/api/trips", _api_trips, methods=["GET", "POST"]),
        Route("/api/trips/restore", _api_restore_backup, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/invites", _api_invites, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/membership", _api_membership, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/workspace", _api_trip_workspace, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/ownership", _api_ownership, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/claim", _api_claim_trip, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/comments", _api_comments, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/itinerary", _api_itinerary, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/itinerary/{item_id:str}", _api_itinerary, methods=["DELETE"]),
        Route("/api/trips/{trip_id:str}/person-budgets", _api_person_budgets, methods=["GET", "PUT"]),
        Route("/api/trips/{trip_id:str}/recurring", _api_recurring, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/recurring/{recurring_id:str}", _api_recurring, methods=["DELETE"]),
        Route("/api/trips/{trip_id:str}/activity", _api_audit, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/backup", _api_backup, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/expenses", _api_expenses, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/expenses/{expense_id:str}/approval", _api_expense_approval, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/expenses/{expense_id:str}", _api_expense, methods=["PATCH", "DELETE"]),
        Route("/api/trips/{trip_id:str}/settings", _api_trip_settings, methods=["GET", "PUT"]),
        Route("/api/trips/{trip_id:str}/expenses/{expense_id:str}/receipt", _api_receipt, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/balances", _api_balances, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/budget", _api_budget, methods=["GET", "PUT"]),
        Route("/api/trips/{trip_id:str}/settlements", _api_settlements, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/participants", _api_participants, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/participants/{name:str}", _api_participants, methods=["DELETE"]),
        Route("/api/trips/{trip_id:str}/contacts", _api_trip_contacts, methods=["GET", "PUT"]),
        Route("/api/trips/{trip_id:str}/final-settlement", _api_final_settlement, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/delivery-status", _api_delivery_status, methods=["GET"]),
        Route("/api/about", _api_about, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/export.csv", _api_export, methods=["GET"]),
    ]


def main() -> None:
    transport = os.environ.get("EXPENSE_SPLITTER_TRANSPORT", "stdio").strip().lower()
    if transport == "stdio":
        server.run()
        return
    if transport != "streamable-http":
        raise SystemExit("EXPENSE_SPLITTER_TRANSPORT must be 'stdio' or 'streamable-http'")
    if os.environ.get("EXPENSE_SPLITTER_REQUIRE_POSTGRES") == "1" and (
        not DATABASE_URL or urlsplit(DATABASE_URL).scheme not in {"postgres", "postgresql"} or psycopg is None
    ):
        raise SystemExit("Set a PostgreSQL EXPENSE_SPLITTER_DATABASE_URL for hosted deployments.")
    if _verification_required():
        public_url = os.environ.get("EXPENSE_SPLITTER_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")
        if urlsplit(public_url).scheme != "https" or not urlsplit(public_url).netloc or not _email_delivery_configured():
            raise SystemExit("Email verification requires an HTTPS public URL and configured email delivery.")
    token = os.environ.get("EXPENSE_SPLITTER_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("Set EXPENSE_SPLITTER_TOKEN to a random secret of at least 32 characters")
    import uvicorn

    host = os.environ.get("EXPENSE_SPLITTER_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT") or os.environ.get("EXPENSE_SPLITTER_PORT", "8000"))
    mcp_app = server.streamable_http_app(host=host, stateless_http=True,
                                         max_request_body_size=8 * 1024 * 1024)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = Starlette(routes=_web_routes() + [Mount("/", app=mcp_app)], lifespan=lifespan)
    app.add_middleware(_BearerAuthMiddleware, token=token)
    app.add_middleware(_SecurityHeadersMiddleware)
    app.add_middleware(_RequestLogMiddleware)
    uvicorn.run(app, host=host, port=port, access_log=False)


if __name__ == "__main__":
    main()
