from __future__ import annotations

import base64
import csv
import io
import hmac
import json
import os
import re
import threading
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles


server = MCPServer("Trip Expense Splitter")
DATA_FILE = Path(os.environ.get("EXPENSE_SPLITTER_DATA", Path.home() / ".trip-expense-splitter" / "data.json"))
_lock = threading.RLock()
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
_MAX_RECEIPT_BYTES = 5 * 1024 * 1024
_WEB_DIR = Path(__file__).resolve().parent / "web"
_CATEGORIES = {"accommodation", "food", "transport", "activities", "shopping", "groceries", "other"}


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


def _load() -> dict[str, Any]:
    if not DATA_FILE.exists():
        return {"trips": {}}
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read expense data: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("trips"), dict):
        raise ValueError("Expense data file has an invalid format")
    # Upgrade files written by the first local-only starter version in memory.
    for trip in data["trips"].values():
        trip.setdefault("currency", "USD")
        trip.setdefault("budget", {"total_minor": None, "categories_minor": {}})
        trip.setdefault("payments", [])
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


def _save(data: dict[str, Any]) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = DATA_FILE.with_suffix(DATA_FILE.suffix + ".tmp")
    temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temp_file.replace(DATA_FILE)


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


def _amount_to_minor_units(amount: str | int | float) -> int:
    value = _decimal(amount, "Amount")
    if value <= 0:
        raise ValueError("Amount must be greater than zero")
    minor = value * 100
    if minor != minor.to_integral_value():
        raise ValueError("Amount can have at most two decimal places")
    return int(minor)


def _money(minor_units: int, currency: str) -> str:
    return f"{currency} {minor_units // 100}.{minor_units % 100:02d}"


def _split_shares(trip: dict[str, Any], amount_minor: int, split_among: list[str] | None,
                  shares: dict[str, str | int | float] | None) -> dict[str, int]:
    if shares is not None:
        normalized: dict[str, int] = {}
        for name, amount in shares.items():
            person = _participant(trip, name)
            if person in normalized:
                raise ValueError("A participant can only appear once in shares")
            normalized[person] = _amount_to_minor_units(amount)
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
    base, remainder = divmod(amount_minor, len(people))
    return {person: base + (1 if index < remainder else 0) for index, person in enumerate(people)}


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
    amount_minor = _amount_to_minor_units(amount)
    rate = _decimal(exchange_rate_to_trip if exchange_rate_to_trip is not None else "1", "Exchange rate")
    if rate <= 0:
        raise ValueError("Exchange rate must be greater than zero")
    if expense_currency == trip["currency"] and rate != 1:
        raise ValueError("Exchange rate must be 1 when expense currency matches the trip currency")
    converted_minor = int((Decimal(amount_minor) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if converted_minor <= 0:
        raise ValueError("Converted amount rounds to zero in the trip currency")

    shares_minor = _split_shares(trip, amount_minor, split_among, shares)
    if expense_currency == trip["currency"]:
        trip_shares_minor = shares_minor.copy()
    else:
        # Convert each participant's share and distribute rounding residue deterministically.
        trip_shares_minor = {
            person: int((Decimal(value) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            for person, value in shares_minor.items()
        }
        residue = converted_minor - sum(trip_shares_minor.values())
        first_person = next(iter(trip_shares_minor))
        trip_shares_minor[first_person] += residue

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
def create_trip(name: str, participants: list[str], currency: str = "USD") -> dict[str, Any]:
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
        data = _load()
        trip_id = str(uuid.uuid4())
        trip = {"id": trip_id, "name": trip_name, "currency": currency_code,
                "participants": people, "expenses": [], "payments": [],
                "budget": {"total_minor": None, "categories_minor": {}},
                "created_at": _now()}
        data["trips"][trip_id] = trip
        _save(data)
    return {"trip_id": trip_id, "name": trip_name, "currency": currency_code,
            "participants": people}


@server.tool()
def add_participant(trip_id: str, name: str) -> dict[str, Any]:
    """Add a participant to a trip. Existing expenses are not retroactively split with them."""
    participant = name.strip()
    if not participant:
        raise ValueError("Participant name cannot be empty")
    with _lock:
        data = _load()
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
        data = _load()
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
    amount_minor = None if amount is None else _amount_to_minor_units(amount)
    with _lock:
        data = _load()
        trip = _trip(data, trip_id)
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
                category: str = "other", spent_on: str | None = None) -> dict[str, Any]:
    """Add an expense with equal or custom shares, optional foreign currency, and optional base64 receipt image."""
    if not description.strip():
        raise ValueError("Expense description cannot be empty")
    receipt = _receipt_fields(receipt_base64, receipt_mime_type)
    with _lock:
        data = _load()
        trip = _trip(data, trip_id)
        expense = _build_expense(trip, description, amount, paid_by, split_among, shares,
                                 currency, exchange_rate_to_trip, receipt, category, spent_on)
        trip["expenses"].append(expense)
        _save(data)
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
        data = _load()
        trip = _trip(data, trip_id)
        old = _expense(trip, expense_id)
        new_description = (description if description is not None else old["description"]).strip()
        if not new_description:
            raise ValueError("Expense description cannot be empty")
        new_amount = amount if amount is not None else str(Decimal(old["amount_minor"]) / 100)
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
            target_total = _amount_to_minor_units(new_amount)
            if target_total == old_total:
                new_shares = {p: str(Decimal(v) / 100) for p, v in old["shares_minor"].items()}
            else:
                raise ValueError("When changing amount, supply shares or split_among so the split is explicit")
        else:
            new_shares = {p: str(Decimal(v) / 100) for p, v in old["shares_minor"].items()}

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
    return _expense_view(new_expense, trip)


@server.tool()
def delete_expense(trip_id: str, expense_id: str) -> dict[str, str]:
    """Permanently delete an expense and its attached receipt."""
    with _lock:
        data = _load()
        trip = _trip(data, trip_id)
        expense = _expense(trip, expense_id)
        trip["expenses"].remove(expense)
        _save(data)
    return {"deleted_expense_id": expense_id, "status": "deleted"}


@server.tool()
def get_receipt(trip_id: str, expense_id: str) -> dict[str, str]:
    """Retrieve the base64 receipt image and its MIME type for an expense."""
    with _lock:
        trip = _trip(_load(), trip_id)
        expense = _expense(trip, expense_id)
        receipt = expense.get("receipt")
        if receipt is None:
            raise ValueError("This expense has no receipt image")
        return receipt


@server.tool()
def list_trips() -> list[dict[str, Any]]:
    """List saved trips, participants, reporting currency, and expense counts."""
    with _lock:
        data = _load()
        return [{"trip_id": trip["id"], "name": trip["name"], "currency": trip["currency"],
                 "participants": trip["participants"], "expense_count": len(trip["expenses"])}
                for trip in data["trips"].values()]


@server.tool()
def list_expenses(trip_id: str) -> list[dict[str, Any]]:
    """List a trip's expenses, splits, currencies, conversion rates, and receipt availability."""
    with _lock:
        trip = _trip(_load(), trip_id)
        return [_expense_view(expense, trip) for expense in trip["expenses"]]


@server.tool()
def get_budget_summary(trip_id: str) -> dict[str, Any]:
    """Compare trip and category budgets with current spending in the trip's reporting currency."""
    with _lock:
        trip = _trip(_load(), trip_id)
        budget = trip.get("budget", {"total_minor": None, "categories_minor": {}})
        by_category: dict[str, int] = {}
        total_spent = 0
        for expense in trip["expenses"]:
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
        trip = _trip(_load(), trip_id)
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
                         "amount": f'{Decimal(expense["amount_minor"]) / 100:.2f}',
                         "currency": expense["currency"],
                         "amount_in_reporting_currency": f'{Decimal(expense["trip_amount_minor"]) / 100:.2f}',
                         "reporting_currency": reporting_currency,
                         "exchange_rate_to_trip": expense["exchange_rate_to_trip"],
                         "shares": json.dumps({person: f"{Decimal(value) / 100:.2f} {expense['currency']}"
                                               for person, value in expense["shares_minor"].items()},
                                              ensure_ascii=False)})
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "-", trip_name).strip("-") or "trip"
    return {"trip_name": trip_name, "filename": f"{safe_name}.csv",
            "expense_count": len(expenses), "csv": output.getvalue()}


def _calculate_balances(trip: dict[str, Any]) -> dict[str, int]:
    balances = {person: 0 for person in trip["participants"]}
    for expense in trip["expenses"]:
        balances[expense["paid_by"]] += expense["trip_amount_minor"]
        for person, share in expense["trip_shares_minor"].items():
            balances[person] -= share
    for payment in trip.get("payments", []):
        balances[payment["paid_by"]] += payment["amount_minor"]
        balances[payment["paid_to"]] -= payment["amount_minor"]
    return balances


@server.tool()
def record_settlement(trip_id: str, paid_by: str, paid_to: str,
                      amount: str | int | float, note: str = "") -> dict[str, Any]:
    """Record a repayment in the trip currency between a current debtor and creditor."""
    amount_minor = _amount_to_minor_units(amount)
    with _lock:
        data = _load()
        trip = _trip(data, trip_id)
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
        trip = _trip(_load(), trip_id)
        return [{"settlement_id": payment["id"], "paid_by": payment["paid_by"],
                 "paid_to": payment["paid_to"], "amount": _money(payment["amount_minor"], trip["currency"]),
                 "note": payment.get("note", ""), "created_at": payment.get("created_at")}
                for payment in trip.get("payments", [])]


@server.tool()
def get_balances(trip_id: str) -> dict[str, Any]:
    """Calculate net balances in the trip's reporting currency and suggest repayments."""
    with _lock:
        trip = _trip(_load(), trip_id)
        balances = _calculate_balances(trip)

    debtors = [[person, -value] for person, value in balances.items() if value < 0]
    creditors = [[person, value] for person, value in balances.items() if value > 0]
    settlements = []
    debtor_index = creditor_index = 0
    while debtor_index < len(debtors) and creditor_index < len(creditors):
        debtor, owed = debtors[debtor_index]
        creditor, due = creditors[creditor_index]
        transfer = min(owed, due)
        settlements.append({"from": debtor, "to": creditor,
                            "amount": _money(transfer, trip["currency"])})
        debtors[debtor_index][1] -= transfer
        creditors[creditor_index][1] -= transfer
        if debtors[debtor_index][1] == 0:
            debtor_index += 1
        if creditors[creditor_index][1] == 0:
            creditor_index += 1
    return {"trip_id": trip_id, "trip_name": trip["name"], "reporting_currency": trip["currency"],
            "balances": {person: _money(value, trip["currency"]) for person, value in balances.items()},
            "settlements": settlements}


class _BearerAuthMiddleware:
    """Small shared-token gate for a hosted instance; use only behind HTTPS."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/mcp" or path.startswith("/mcp/")
                                          or path == "/api" or path.startswith("/api/")):
            headers = dict(scope.get("headers", []))
            authorization = headers.get(b"authorization", b"")
            supplied = authorization.removeprefix(b"Bearer ")
            if not authorization.startswith(b"Bearer ") or not hmac.compare_digest(supplied, self.token):
                body = b'{"error":"unauthorized"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _api_error(exc: Exception) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=400)


async def _ui_index(request: Request) -> FileResponse:
    return FileResponse(_WEB_DIR / "index.html")


async def _api_trips(request: Request) -> JSONResponse:
    if request.method == "GET":
        return JSONResponse(list_trips())
    try:
        body = await request.json()
        result = create_trip(body["name"], body["participants"], body.get("currency", "USD"))
        return JSONResponse(result, status_code=201)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_expenses(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            return JSONResponse(list_expenses(trip_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        result = add_expense(trip_id=trip_id, **body)
        return JSONResponse(result, status_code=201)
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_expense(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    expense_id = request.path_params["expense_id"]
    if request.method == "DELETE":
        try:
            return JSONResponse(delete_expense(trip_id, expense_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        return JSONResponse(update_expense(trip_id, expense_id, **body))
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_receipt(request: Request) -> JSONResponse:
    try:
        result = get_receipt(request.path_params["trip_id"], request.path_params["expense_id"])
        return JSONResponse(result)
    except ValueError as exc:
        return _api_error(exc)


async def _api_balances(request: Request) -> JSONResponse:
    try:
        return JSONResponse(get_balances(request.path_params["trip_id"]))
    except ValueError as exc:
        return _api_error(exc)


async def _api_budget(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            return JSONResponse(get_budget_summary(trip_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        return JSONResponse(set_trip_budget(trip_id, body.get("amount"), body.get("category", "total")))
    except (ValueError, KeyError, TypeError) as exc:
        return _api_error(exc)


async def _api_settlements(request: Request) -> JSONResponse:
    trip_id = request.path_params["trip_id"]
    if request.method == "GET":
        try:
            return JSONResponse(list_settlements(trip_id))
        except ValueError as exc:
            return _api_error(exc)
    try:
        body = await request.json()
        return JSONResponse(record_settlement(trip_id, **body), status_code=201)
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


async def _api_export(request: Request) -> JSONResponse:
    try:
        return JSONResponse(export_trip_csv(request.path_params["trip_id"]))
    except ValueError as exc:
        return _api_error(exc)


def _web_routes() -> list[Any]:
    return [
        Route("/", _ui_index),
        Mount("/assets", app=StaticFiles(directory=_WEB_DIR), name="assets"),
        Route("/api/trips", _api_trips, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/expenses", _api_expenses, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/expenses/{expense_id:str}", _api_expense, methods=["PATCH", "DELETE"]),
        Route("/api/trips/{trip_id:str}/expenses/{expense_id:str}/receipt", _api_receipt, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/balances", _api_balances, methods=["GET"]),
        Route("/api/trips/{trip_id:str}/budget", _api_budget, methods=["GET", "PUT"]),
        Route("/api/trips/{trip_id:str}/settlements", _api_settlements, methods=["GET", "POST"]),
        Route("/api/trips/{trip_id:str}/participants", _api_participants, methods=["POST"]),
        Route("/api/trips/{trip_id:str}/participants/{name:str}", _api_participants, methods=["DELETE"]),
        Route("/api/trips/{trip_id:str}/export.csv", _api_export, methods=["GET"]),
    ]


def main() -> None:
    transport = os.environ.get("EXPENSE_SPLITTER_TRANSPORT", "stdio").strip().lower()
    if transport == "stdio":
        server.run()
        return
    if transport != "streamable-http":
        raise SystemExit("EXPENSE_SPLITTER_TRANSPORT must be 'stdio' or 'streamable-http'")
    token = os.environ.get("EXPENSE_SPLITTER_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("Set EXPENSE_SPLITTER_TOKEN to a random secret of at least 32 characters")
    import uvicorn

    host = os.environ.get("EXPENSE_SPLITTER_HOST", "127.0.0.1")
    port = int(os.environ.get("EXPENSE_SPLITTER_PORT", "8000"))
    app = server.streamable_http_app(host=host, stateless_http=True,
                                     max_request_body_size=8 * 1024 * 1024,
                                     custom_starlette_routes=_web_routes())
    app.add_middleware(_BearerAuthMiddleware, token=token)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
