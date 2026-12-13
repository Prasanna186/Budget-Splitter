from __future__ import annotations

import base64
import hmac
import json
import os
import re
import threading
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from mcp.server import MCPServer


server = MCPServer("Trip Expense Splitter")
DATA_FILE = Path(os.environ.get("EXPENSE_SPLITTER_DATA", Path.home() / ".trip-expense-splitter" / "data.json"))
_lock = threading.RLock()
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
_MAX_RECEIPT_BYTES = 5 * 1024 * 1024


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
        for expense in trip.get("expenses", []):
            expense.setdefault("currency", trip["currency"])
            expense.setdefault("trip_amount_minor", expense["amount_minor"])
            expense.setdefault("exchange_rate_to_trip", "1")
            expense.setdefault("trip_shares_minor", expense["shares_minor"].copy())
            expense.setdefault("receipt", None)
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
                   receipt: dict[str, str] | None = None) -> dict[str, Any]:
    expense_currency = _currency(currency or trip["currency"])
    amount_minor = _amount_to_minor_units(amount)
    rate = _decimal(exchange_rate_to_trip or "1", "Exchange rate")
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

    return {"id": str(uuid.uuid4()), "description": description.strip(),
            "amount_minor": amount_minor, "currency": expense_currency,
            "trip_amount_minor": converted_minor, "exchange_rate_to_trip": str(rate),
            "paid_by": _participant(trip, paid_by), "shares_minor": shares_minor,
            "trip_shares_minor": trip_shares_minor, "receipt": receipt}


def _expense_view(expense: dict[str, Any], trip: dict[str, Any]) -> dict[str, Any]:
    result = {"expense_id": expense["id"], "description": expense["description"],
              "amount": _money(expense["amount_minor"], expense["currency"]),
              "paid_by": expense["paid_by"],
              "split": {person: _money(value, expense["currency"])
                        for person, value in expense["shares_minor"].items()},
              "amount_in_trip_currency": _money(expense["trip_amount_minor"], trip["currency"]),
              "exchange_rate_to_trip": expense["exchange_rate_to_trip"],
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
                "participants": people, "expenses": []}
        data["trips"][trip_id] = trip
        _save(data)
    return {"trip_id": trip_id, "name": trip_name, "currency": currency_code,
            "participants": people}


@server.tool()
def add_expense(trip_id: str, description: str, amount: str | int | float, paid_by: str,
                split_among: list[str] | None = None,
                shares: dict[str, str | int | float] | None = None,
                currency: str | None = None, exchange_rate_to_trip: str | int | float | None = None,
                receipt_base64: str | None = None, receipt_mime_type: str | None = None) -> dict[str, Any]:
    """Add an expense with equal or custom shares, optional foreign currency, and optional base64 receipt image."""
    if not description.strip():
        raise ValueError("Expense description cannot be empty")
    receipt = _receipt_fields(receipt_base64, receipt_mime_type)
    with _lock:
        data = _load()
        trip = _trip(data, trip_id)
        expense = _build_expense(trip, description, amount, paid_by, split_among, shares,
                                 currency, exchange_rate_to_trip, receipt)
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
                   remove_receipt: bool = False) -> dict[str, Any]:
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
                                     None if remove_receipt else (replacement_receipt or old.get("receipt")))
        new_expense["id"] = expense_id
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
def get_balances(trip_id: str) -> dict[str, Any]:
    """Calculate net balances in the trip's reporting currency and suggest repayments."""
    with _lock:
        trip = _trip(_load(), trip_id)
        balances = {person: 0 for person in trip["participants"]}
        for expense in trip["expenses"]:
            balances[expense["paid_by"]] += expense["trip_amount_minor"]
            for person, share in expense["trip_shares_minor"].items():
                balances[person] -= share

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
        if scope["type"] == "http" and scope.get("path", "").startswith("/mcp"):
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
                                     max_request_body_size=8 * 1024 * 1024)
    app.add_middleware(_BearerAuthMiddleware, token=token)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
