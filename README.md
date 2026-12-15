# Trip Expense Splitter MCP

An MCP server and browser app for tracking shared trip expenses. It supports local stdio use or a shared Streamable HTTP endpoint for friends connecting to the same hosted instance.

See [Deployment readiness](DEPLOYMENT.md) for the Neon and Render pilot setup and remaining launch work.

## Features

- Create trips with participants and a reporting currency.
- Collect an email address or international-format mobile number for each member while creating the trip, ready for settlement summaries. Phone numbers accept common spacing and punctuation and are stored normalized with `+` and the country calling code.
- Choose from international currency codes for trip and expense currencies.
- Add, edit, and delete expenses.
- Split evenly, among a selected group, by custom amounts, percentages, or weights.
- Record an expense in a currency different from the trip currency and save its exchange rate.
- Look up an indicative exchange rate for the expense date.
- Flag possible duplicate expenses before saving.
- Attach, replace, retrieve, or remove JPEG, PNG, and WebP receipt images (up to 5 MiB each).
- Calculate net balances and suggested reimbursements in the trip's reporting currency.
- Convert each friend's trip summary into their chosen currency and copy it to share.
- Create user accounts, invite trip members with expiring links, and assign owner, editor, or viewer roles.
- Add trip comments, receive activity notifications, and see shared changes refresh about every 20 seconds.
- Plan itinerary items, store booking references, and set individual budgets.
- Schedule recurring expenses and require member approval for new expenses.
- Save new expenses offline and sync them when the connection returns.
- Scan receipt images to prefill amount, date, and description in the browser.
- Download trip backups, restore them as a new trip, and print a report to PDF.
- Review an activity history of changes made through the browser interface.
- Track spending by category and set total or category budgets.
- Record repayments so outstanding balances update after people settle up.
- Add or remove trip participants safely; participants with ledger history must first have that history resolved.
- Export expense history as CSV.
- Keep expense dates and creation/update timestamps for reporting and audit context.
- Store trips, participants, expenses, shares, budgets, and settlements in SQLite for local use or PostgreSQL for hosted deployments.

All amounts are stored as integer minor units. Every foreign-currency expense records a conversion rate to the trip currency, so later exchange-rate changes do not rewrite old balances. Set that rate as `1 <expense currency> = N <trip currency>`.

## Install and run locally

Requires Python 3.11+ and `uv`.

```powershell
uv sync
uv run python -m expense_splitter.server
```

The default transport is stdio. The database defaults to `~/.trip-expense-splitter/data.sqlite3`; set `EXPENSE_SPLITTER_DB` to choose another database path. Existing data from the old JSON file is imported automatically the first time the database is created. The JSON file is left intact as a backup. `EXPENSE_SPLITTER_DATA` can point at an older JSON file to import; use `EXPENSE_SPLITTER_DB` for the live database.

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

The project includes a responsive, installable browser interface served by the same HTTP server as the MCP endpoint. Its web manifest and app icons prepare it for Android packaging after it is hosted at a stable HTTPS URL. Start the server in HTTP mode:

```powershell
$env:EXPENSE_SPLITTER_TRANSPORT = "streamable-http"
$env:EXPENSE_SPLITTER_HOST = "127.0.0.1"
$env:EXPENSE_SPLITTER_PORT = "8000"
$env:EXPENSE_SPLITTER_DB = "./data/trips.sqlite3"
$env:EXPENSE_SPLITTER_TOKEN = "<random secret of at least 32 characters>"
uv run python -m expense_splitter.server
```

Open `http://127.0.0.1:8000`. You can connect with the workspace token or create an account/sign in. Account-created trips are private to their members; owners can invite existing trip participants with expiring links. Editors can manage trip details and viewers can read. An invitation link can be copied and shared manually; email delivery is not configured.

Browser accounts use 30-day bearer sessions and PBKDF2 password hashes. The workspace token remains an unrestricted administrator credential for the HTTP and MCP interfaces. Keep it private and use account sessions for participant access. Browser API requests and MCP calls share the same SQLite database.

The UI also offers receipt OCR on demand (loads Tesseract.js from jsDelivr; the receipt image is processed in the browser), historical and friend-summary currency lookup through Frankfurter, local offline queuing for new expenses, itinerary/recurring planning, approvals, and per-person budgets. Exchange rates are references and can be edited to match a card or bank statement. Recurring expenses are materialized when a trip is opened while the server is running. Offline data stays in that browser until it syncs.

The signed-in interface includes an **About Budget Splitter** panel from the sidebar and Profile. Founder details are optional public information served by the app; set `EXPENSE_SPLITTER_FOUNDER_NAME`, `EXPENSE_SPLITTER_FOUNDER_TITLE`, `EXPENSE_SPLITTER_FOUNDER_BIO`, `EXPENSE_SPLITTER_FOUNDER_EMAIL`, and `EXPENSE_SPLITTER_FOUNDER_GITHUB` in the server environment. Leave fields blank to hide them. Do not put SMTP passwords, database URLs, or other secrets in these public profile fields.

Public founder details and the five lines of the story are editable in `src/expense_splitter/web/founder-profile.json`. Server environment settings override the corresponding profile fields, including `EXPENSE_SPLITTER_FOUNDER_LINKEDIN`. To display a photo, place one image named `founder-photo.jpg`, `founder-photo.jpeg`, `founder-photo.png`, or `founder-photo.webp` in `src/expense_splitter/web/`. Images in this directory are publicly served with the app. If no photo is present, the founder's initial is shown.

Use **Print / PDF** to open the browser print dialog and choose Save as PDF. Restore creates a separate trip, leaving the source data in place. Backups may contain receipt images and trip details; store them carefully.

The root page, `/healthz`, and static assets are public. Account registration and sign-in endpoints are public; other `/api/*` routes require a valid account session or the unrestricted workspace token. MCP `/mcp` access requires the workspace token. Keep remote deployments behind HTTPS.

### Quick visual preview

If Python dependencies are not installed yet, run the read-only sample-data preview with Node.js (no packages to install):

```powershell
node preview.mjs
```

Open `http://127.0.0.1:8000/?demo=1`. This preview is for the interface only; changes are disabled and are not saved. Stop it with `Ctrl+C`. To use real trip data, run the HTTP MCP server above instead.

## Share one data store across devices

Run the same MCP server on a machine or hosting service reachable by all participants. Configure a persistent `EXPENSE_SPLITTER_DB` path on that server, then set:

```powershell
$env:EXPENSE_SPLITTER_TRANSPORT = "streamable-http"
$env:EXPENSE_SPLITTER_HOST = "127.0.0.1"
$env:EXPENSE_SPLITTER_PORT = "8000"
$env:EXPENSE_SPLITTER_TOKEN = "<random secret of at least 32 characters>"
uv run python -m expense_splitter.server
```

The MCP endpoint is `/mcp`. It requires `Authorization: Bearer <token>`. Keep the loopback host when an HTTPS reverse proxy runs on the same machine. If your hosting platform requires the app to bind to all container interfaces, set `EXPENSE_SPLITTER_HOST` to `0.0.0.0` and restrict access at the platform ingress; expose it only through HTTPS. The workspace token can read and change every trip, so do not share it with ordinary participants. Use account invitations for trip-level access. Use one server process with a persistent database volume and regular database backups.

### Operational endpoints and container deployment

`GET /healthz` reports whether the app and selected database are ready. The workspace administrator can download a consistent full-database snapshot from `GET /api/admin/database-backup` using the workspace bearer token; it uses SQLite's online backup API or `pg_dump` for PostgreSQL. Store snapshots outside the web server and test restoring them periodically. Windows users can run `scripts/backup_database.ps1` manually or schedule it in Task Scheduler; set `EXPENSE_SPLITTER_TOKEN`, `EXPENSE_SPLITTER_DATABASE_URL` (for PostgreSQL), and optionally `EXPENSE_SPLITTER_BACKUP_DIRECTORY` in the task environment. For Linux, schedule the same authenticated backup endpoint with `curl` and a protected token file. Authentication endpoints apply a shared five-minute rate limit through Redis when `EXPENSE_SPLITTER_REDIS_URL` is configured, with a per-process fallback for local development. Security response headers are enabled by default.

For a container deployment, copy `.env.example` to `.env`, set a unique workspace token, PostgreSQL credentials, and any mail/SMS provider settings, then run `docker compose up --build -d`. Set secrets through the deployment environment or this untracked `.env` file; never commit provider credentials or workspace tokens. For HTTPS, point a domain at the host, set `SITE_ADDRESS`, allow inbound ports 80 and 443, and start with `docker compose --profile https up --build -d`; Caddy obtains and renews the certificate. PostgreSQL data persists in its own volume; Redis provides shared authentication throttling. The compose sample is a single app instance. Keep one app instance active for now: some trip updates still use a read-modify-write flow that needs row-level transactional coordination before safely enabling concurrent app replicas.

To migrate an existing SQLite database, first download a database backup from the admin endpoint (or stop the server and copy the database plus any WAL files), configure `EXPENSE_SPLITTER_DATABASE_URL` to the new, empty PostgreSQL database, install the updated project dependencies, then run `uv run budget-splitter-migrate-sqlite path/to/backup.sqlite3`. The importer refuses to run when PostgreSQL already contains trips or users. Keep the SQLite source unchanged and verify the imported trip/member counts before switching users to the new deployment. PostgreSQL snapshots are downloaded in `pg_dump` custom format and can be restored with `pg_restore`.

Each participant's MCP client connects to the same `https://your-host.example/mcp` endpoint using the bearer token. Do not run independent local copies if you want their changes to appear in one shared dataset.

### Use Neon PostgreSQL

The app uses PostgreSQL through `EXPENSE_SPLITTER_DATABASE_URL`, so a Neon project can be used without changing the app schema. Create a Neon project, copy its PostgreSQL connection string, and set it as a secret in the backend host's environment. Keep the connection string private; do not commit it to GitHub or put it in browser code. The app creates its tables on first startup.

The current local SQLite database is a separate file and is not uploaded to GitHub or Neon automatically. To move existing trips, first create and keep a local SQLite backup, set `EXPENSE_SPLITTER_DATABASE_URL` to the Neon connection string in the environment used by the migration command, then run `uv run budget-splitter-migrate-sqlite path/to/backup.sqlite3`. The Neon database must be empty; the importer refuses to overwrite data. Verify the copied table counts and open several trips in the app before relying on the hosted copy. Keep the SQLite backup unchanged until that check is complete.

Neon's Free plan currently includes 1 GB of PostgreSQL storage and scales compute to zero after inactivity. It has a six-hour restore history and one manual snapshot; scheduled snapshots are not available on Free. Keep independent off-site backups using the database backup endpoint and a protected backup destination. Review [Neon's current plan limits](https://neon.com/docs/introduction/plans) before launch because free-plan limits can change.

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

The current deployment remains a small-group prototype: SQLite, one server process, account sessions plus an unrestricted workspace administrator token. For larger public deployments, migrate to PostgreSQL, add formal migrations and rate limiting, move receipts to private object storage, and add monitoring and hardened account recovery. Email delivery requires an email provider. Payment links require choosing and configuring a regional payment provider; this app records repayments but does not move money.

### Friend currency summaries

Trip and expense currencies are selected from a currency list. In the Settlements tab, each friend can choose a preferred currency, fetch an indicative reference exchange rate, edit the rate manually, and copy a personal summary with converted group spend, balance, and suggested transfers. Rates and currency options use [Frankfurter](https://frankfurter.dev/) when available, with browser currency data as a fallback. Reference rates may differ from bank or card rates.

### Final settlement notifications

In the Settlements tab, the trip owner can save an email address and/or international-format phone number for each member, then send a personalized final settlement summary to everyone. Phone numbers may use `+` or the international dialing prefix `00`, followed by the country calling code and number; common spaces, parentheses, periods, and hyphens are accepted and normalized before saving. Email uses SMTP or the optional Brevo HTTPS API. For Brevo, set `EXPENSE_SPLITTER_BREVO_API_KEY` and `EXPENSE_SPLITTER_EMAIL_FROM`. For SMTP, set `EXPENSE_SPLITTER_SMTP_HOST`, `EXPENSE_SPLITTER_SMTP_PORT` (default `587`), `EXPENSE_SPLITTER_SMTP_USER`, `EXPENSE_SPLITTER_SMTP_PASSWORD`, and `EXPENSE_SPLITTER_EMAIL_FROM`. For SMS, set `EXPENSE_SPLITTER_TWILIO_ACCOUNT_SID`, `EXPENSE_SPLITTER_TWILIO_AUTH_TOKEN`, and `EXPENSE_SPLITTER_TWILIO_FROM`. Keep credentials in the deployment environment, never in browser code. The send action reports per-member delivery status; each member needs at least one contact, and the configured provider must support the destination. The notification shares trip settlement amounts and should only be sent to addresses/numbers supplied by the group.
