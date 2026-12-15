# Deployment readiness

## Recommended pilot setup

The included `render.yaml` prepares one free Render web service using the Dockerfile and your existing Neon PostgreSQL database. Render Free is suitable for a small pilot. It sleeps after 15 minutes without traffic, can take about a minute to wake, and has usage limits. Review [Render Free limitations](https://render.com/docs/free) before launch.

Render Free blocks outbound SMTP ports 25, 465 and 587. The app therefore supports the optional Brevo HTTPS email API. Create a Brevo account, verify a sender, and enter `EXPENSE_SPLITTER_BREVO_API_KEY` and `EXPENSE_SPLITTER_EMAIL_FROM` in Render's secret environment settings. Brevo may replace a Gmail sender address and recommends an authenticated domain for reliable delivery. See [Brevo sender guidance](https://help.brevo.com/hc/en-us/articles/14925263522578-Comply-with-Gmail-Yahoo-and-Microsoft-s-requirements-for-email-senders). SMTP remains available on hosts that permit it. SMS requires separate Twilio configuration.

## Before inviting real users

1. Verify email verification, password reset, expired links and existing account sign-in with a configured email provider. Hosted verification is required by the Render template. Existing accounts must verify on their next sign-in.
2. Verify trip roles and invitation acceptance using separate owner, editor and viewer accounts. Confirm contact details, invitations and backups are restricted to owners.
3. Verify expense creation, edits, approvals, duplicate request handling, receipts, currency conversion and settlements against a disposable PostgreSQL database. Check simultaneous updates and stale-write rejection before scaling. Amount storage currently assumes two decimal places for every currency. Support for currencies with different precision needs a data migration and verification before claiming full currency support.
4. Enable the encrypted off-site backup workflow and perform a restore into a separate database. The admin backup endpoint requires a `pg_dump` version compatible with the Neon server.
5. Configure an external uptime alert and review the privacy notice, account deletion behavior and retention of contact details and receipts. The app logs request IDs and server errors without request bodies or query strings.
6. Verify authentication throttling behind the hosting proxy. The Render template uses Cloudflare's `CF-Connecting-IP` header. Trust proxy headers only when the service is reachable through the expected ingress. The current in-memory limiter resets on restart and supports one instance.
7. Check the hosted app on mobile and desktop, including sign-in, invitations, offline sync and settlement delivery. Obtain consent before sending real notifications.

## Monitoring

The hosted health workflow runs every six hours and checks both `/healthz` and `/statusz`. The latter reports degradation after five server errors in twelve hours. Error records contain only a random request ID, broad feature area, status and timestamp. They are retained for up to seven days under normal scheduled checks.

Enable **Actions** email notifications in [GitHub notification settings](https://github.com/settings/notifications), and select **Only notify for failed workflows**. Scheduled workflow notifications go to the workflow creator or the user who last changed its schedule. Check these settings for the intended operator. GitHub scheduling can be delayed, and the health check provides a coarse signal.

Offline expenses are scoped to the signed-in account. Older unassigned entries require explicit recovery from the dashboard. Device-level offline/reconnect behavior should also be checked on an actual phone before launch.

## Pilot deployment

1. In Render, create a Blueprint from the GitHub repository and select the branch containing this configuration. Review the free plan and configuration before creating resources.
2. Supply the direct Neon TLS connection string as `EXPENSE_SPLITTER_DATABASE_URL`. Use the intended Neon project and keep the string in Render's secret settings. The backup command needs a direct connection and a compatible `pg_dump` version.
3. Supply the Brevo API key and verified sender. The hosted service requires email delivery for verification. Render generates the workspace administrator token and registration access code. Keep the administrator token private and share only the registration code with invited testers.
4. Open the HTTPS service URL and check `/healthz`. Render supplies its public URL for invitation links. Set `EXPENSE_SPLITTER_PUBLIC_URL` if using a custom domain.
5. Confirm existing Neon trips appear after signing in and run the checks above. Keep registration restricted until the account security work is complete.

The template does not create a database or move data. Use a separate Neon branch or database for prelaunch checks. Keep one app instance until concurrent writes are coordinated. A packaged Android APK can follow once the HTTPS deployment is stable.

## Encrypted database backups

The GitHub Actions workflow runs daily at 02:23 UTC when enabled. It uses a direct PostgreSQL connection, checks the archive with `pg_restore --list`, encrypts it with GnuPG and uploads only the encrypted archive as a 14-day artifact. Review GitHub Actions usage and artifact storage limits for your plan.

The workflow also restores each dump into a disposable PostgreSQL container and checks the core tables before publishing. Keep a recovery copy of the passphrase in your password manager. Losing it makes the archives unreadable.

For the existing `budget_splitter_backup` read-only Neon role, run the setup script locally after installing and signing into GitHub CLI. It prompts for the direct Neon owner URL and a new backup passphrase without echoing them, generates the role password, and places the restricted connection and passphrase in GitHub Actions secrets. It enables the schedule and requests the first backup. Never paste either connection URL or the passphrase into chat or commit them.

```powershell
winget install --id GitHub.cli
gh auth login
.\.venv\Scripts\python.exe scripts/configure_hosted_backups.py
```

In Neon, choose Connect and turn off connection pooling to obtain the owner URL. Confirm the target hostname shown by the script. After setup, check GitHub Actions for a successful **Encrypted database backup** run. The script refuses to rotate the role while backups are already enabled.

1. In repository Actions secrets, add `BACKUP_DATABASE_URL` with the direct Neon TLS connection string and `BACKUP_PASSPHRASE` with a long, unique passphrase. Store a recovery copy of the passphrase separately in a password manager.
2. Set the repository Actions variable `ENABLE_DATABASE_BACKUPS` to `true`. The workflow must be on the repository default branch for the schedule to run. Use Actions to run it manually first and inspect the result.
3. Download an encrypted artifact and decrypt it with `gpg --output database.dump --decrypt database.dump.gpg`. Restore with a compatible `pg_restore` into a new, empty, disposable database. Never point a trial restore at production.
4. Confirm expected accounts, trips and balances in the restored database. Monitor workflow failures and set a separate retention policy if 14 days is insufficient.

The workflow is disabled until these settings are supplied. A successful archive listing alone does not prove a successful restore. PostgreSQL documents the [version requirements for pg_dump](https://www.postgresql.org/docs/current/app-pgdump.html).

## Account deletion

The profile offers password-confirmed deletion. Shared financial records retain participant names for the remaining members. Owners can transfer a trip to a joined member using Transfer ownership. Without a transfer, owners must explicitly choose to delete all their owned trips, including other members’ records. Review this behavior with users before launch. Encrypted backups retain deleted records until expiry.
# Currency storage upgrade

This release changes stored monetary integers from hundredths to ten-thousandths. The first startup migrates existing values transactionally and records the migration. Version 1 trip backups remain importable.

Before deploying, verify an encrypted database backup and its restore check. Stop writes and stop the old application instance before starting the new version, since old code interprets these integers differently. Verify trip totals and balances after startup. A rollback to the old code requires restoring the pre-upgrade database into an isolated database and switching to it after verification. Do not run old and new versions against the same database.
