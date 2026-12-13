# Trip Expense Splitter MCP

An MCP server for tracking shared trip expenses. It supports local stdio use or a shared Streamable HTTP endpoint for friends connecting to the same hosted instance.

## Features

- Create trips with participants and a reporting currency.
- Add, edit, and delete expenses.
- Split evenly, among a selected group, or by custom amounts.
- Record an expense in a currency different from the trip currency and save its exchange rate.
- Attach, replace, retrieve, or remove JPEG, PNG, and WebP receipt images (up to 5 MiB each).
- Calculate net balances and suggested reimbursements in the trip's reporting currency.
- Track spending by category and set total or category budgets.
- Record repayments so outstanding balances update after people settle up.
- Add or remove trip participants safely; participants with ledger history must first have that history resolved.
- Export expense history as CSV.
- Keep expense dates and creation/update timestamps for reporting and audit context.
- Keep all trip data and receipt images in one JSON data file, so a shared hosted instance gives connected clients the same data.

All amounts are stored as integer minor units. Every foreign-currency expense records a conversion rate to the trip currency, so later exchange-rate changes do not rewrite old balances. Set that rate as `1 <expense currency> = N <trip currency>`.

## Install and run locally

Requires Python 3.11+ and `uv`.

```powershell
uv sync
uv run python -m expense_splitter.server
```

The default transport is stdio. The data file defaults to `~/.trip-expense-splitter/data.json`; set `EXPENSE_SPLITTER_DATA` to choose another path.

Example local MCP client configuration (adjust the project path):

```json
{
  "mcpServers": {
    "trip-expense-splitter": {
      "command": "uv",
      "args": ["--directory", "C:/path/to/Expense Splitter for trips", "run", "python", "-m", "expense_splitter.server"]
    }
  }
}
```

## Browser interface

The project includes a responsive browser interface served by the same HTTP server as the MCP endpoint. Start the server in HTTP mode:

```powershell
$env:EXPENSE_SPLITTER_TRANSPORT = "streamable-http"
$env:EXPENSE_SPLITTER_HOST = "127.0.0.1"
$env:EXPENSE_SPLITTER_PORT = "8000"
$env:EXPENSE_SPLITTER_TOKEN = "<random secret of at least 32 characters>"
uv run python -m expense_splitter.server
```

Open `http://127.0.0.1:8000` and enter the server URL and shared token. The interface includes trip dashboards, expense entry and editing, equal/custom splits, receipt uploads, category and total budgets, balances, repayment history, participant management, and CSV export. The token is kept in the browser tab's session storage and sent only to the configured server. Browser API requests and MCP calls share the same JSON data file.

The root page and static assets are public; every `/api/*` request and the MCP `/mcp` endpoint require the bearer token. Keep remote deployments behind HTTPS as described below.

## Share one data store across devices

Run the same MCP server on a machine or hosting service reachable by all participants. Configure a persistent `EXPENSE_SPLITTER_DATA` path on that server, then set:

```powershell
$env:EXPENSE_SPLITTER_TRANSPORT = "streamable-http"
$env:EXPENSE_SPLITTER_HOST = "127.0.0.1"
$env:EXPENSE_SPLITTER_PORT = "8000"
$env:EXPENSE_SPLITTER_TOKEN = "<random secret of at least 32 characters>"
uv run python -m expense_splitter.server
```

The MCP endpoint is `/mcp`. It requires `Authorization: Bearer <token>`. Keep the loopback host when an HTTPS reverse proxy runs on the same machine. If your hosting platform requires the app to bind to all container interfaces, set `EXPENSE_SPLITTER_HOST` to `0.0.0.0` and restrict access at the platform ingress; expose it only through HTTPS. Share the token only with trip members. Anyone with this shared token can read and change every trip on that server; this starter does not yet have separate user accounts or per-trip permissions. Run one server process against the data file and back it up, since it contains receipt images as well as expenses.

Each participant's MCP client connects to the same `https://your-host.example/mcp` endpoint using the bearer token. Do not run independent local copies if you want their changes to appear in one shared dataset.

## MCP tools

| Tool | Purpose |
| --- | --- |
| `create_trip` | Create a trip and choose its reporting currency. |
| `add_expense` | Add an expense with equal or custom shares, category/date, optional currency/rate, and optional base64 receipt image. |
| `update_expense` | Change expense fields or replace/remove its receipt. If changing the amount, provide `shares` or `split_among` explicitly. |
| `delete_expense` | Delete an expense and its receipt. |
| `get_receipt` | Retrieve the stored base64 image and MIME type. |
| `add_participant` / `remove_participant` | Manage trip participants while protecting existing ledger history. |
| `set_trip_budget` | Set or clear the total trip budget or a category budget. |
| `get_budget_summary` | Compare spending with total and category budgets. |
| `record_settlement` / `list_settlements` | Record repayments and review the settlement history. |
| `export_trip_csv` | Export expenses, categories, currencies, conversions, and shares as CSV text. |
| `list_trips` | List trips and expense counts. |
| `list_expenses` | List expense amounts, splits, rates, and receipt availability. |
| `get_balances` | Calculate balances and suggested reimbursements in the trip currency. |

### Custom split example

`add_expense` accepts `shares` as a map from participant names to amounts in the expense currency, for example `{"Alice": "40.00", "Ben": "60.00"}`. The shares must sum exactly to the expense total. Unequal shares also work with foreign-currency expenses. Use `split_among` for an equal split across only selected participants.

### Currency example

For a trip reporting in USD, a €90 expense converted at `exchange_rate_to_trip="1.08"` is recorded as EUR 90.00 / USD 97.20. Balances and settlement suggestions use USD.

### Budget and settlement example

Set a total budget with `set_trip_budget(trip_id, amount="50000", category="total")`, then set a food-only limit with `set_trip_budget(trip_id, amount="12000", category="food")`. `get_budget_summary` reports spent, remaining, and whether a limit was exceeded. Once a friend repays another, record it with `record_settlement`; balances and suggested reimbursements then show the outstanding amount.

## Scale-up roadmap

The current storage and access model is still a small-deployment prototype: one JSON file, one server process, and a shared bearer token. It is suitable for demos and a small trusted group, not a public multi-user service. Before opening it to many groups, the next engineering step is to replace JSON storage with PostgreSQL and add authenticated users, per-trip membership/roles, and tenant-scoped queries. Then move receipt bytes to private object storage, add database migrations/backups, idempotency keys and audit events, and deploy behind HTTPS with monitoring and rate limits. The current manual currency rate is intentional; no payment transfers are initiated.
