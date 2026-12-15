"""Provision the existing read-only Neon role and configure GitHub Actions.

Run locally with the project virtual environment and an authenticated GitHub
CLI. Secrets are prompted without echo and are never written to project files.
"""
import getpass
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

REPO = "Prasanna186/Budget-Splitter"
ROLE = "budget_splitter_backup"
GH = shutil.which("gh") or str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "GitHub CLI" / "gh.exe")


def github(*args, secret=None):
    result = subprocess.run(
        [GH, *args, "--repo", REPO], input=secret, text=True,
        capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError("GitHub CLI operation failed. Check gh login and repository permissions.")
    return result.stdout


def read_owner_url():
    for _ in range(3):
        value = getpass.getpass("Paste the direct Neon owner connection URL (hidden): ").strip()
        value = value.strip("\"'")
        try:
            parsed = urlsplit(value)
            host = parsed.hostname or ""
            if parsed.scheme not in {"postgres", "postgresql"}:
                reason = "Copy the connection URI starting with postgresql://, without a psql command."
            elif not host.endswith(".neon.tech"):
                reason = "Use the connection URI from your Neon project."
            elif "-pooler" in host:
                reason = "Turn off connection pooling in Neon's Connect dialog and copy the URI again."
            elif unquote(parsed.username or "") != "neondb_owner":
                reason = "Select the neondb_owner role in Neon's Connect dialog."
            elif parsed.path != "/neondb":
                reason = "Select the neondb database in Neon's Connect dialog."
            elif not parsed.password:
                reason = "Copy the full connection URI including its password."
            else:
                return value, host
        except ValueError:
            reason = "The URI format is invalid. Copy it again from Neon's Connect dialog."
        print(reason)
    raise RuntimeError("No valid connection URI entered. No database changes were made.")


def main():
    if not Path(GH).is_file() and not shutil.which(GH):
        raise RuntimeError("Install GitHub CLI and run gh auth login first.")
    variables = json.loads(github("variable", "list", "--json", "name,value"))
    if any(v["name"] == "ENABLE_DATABASE_BACKUPS" and v["value"].lower() == "true" for v in variables):
        raise RuntimeError("Backups are already enabled. Disable the workflow variable before rotating this role.")

    admin_url, host = read_owner_url()
    print("Target database host:", host)
    if input("Type BACKUP to continue: ").strip() != "BACKUP":
        raise RuntimeError("Cancelled.")
    passphrase = getpass.getpass("Enter a unique backup passphrase (20+ characters): ")
    if len(passphrase) < 20 or passphrase != getpass.getpass("Confirm backup passphrase: "):
        raise RuntimeError("Passphrases must match and contain at least 20 characters.")
    print("Keep this passphrase in your password manager for recovery.")
    password = secrets.token_urlsafe(40)
    with psycopg.connect(admin_url, autocommit=True) as connection:
        row = connection.execute(
            """SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,
                      pg_has_role(oid,'neon_superuser','MEMBER')
               FROM pg_roles WHERE rolname=%s""", (ROLE,)
        ).fetchone()
        if not row or any(row):
            raise RuntimeError("The expected restricted backup role was not found or has elevated privileges.")
        writable = connection.execute(
            """SELECT has_schema_privilege(%s,'public','CREATE') OR EXISTS (
                 SELECT 1 FROM pg_tables WHERE schemaname='public'
                 AND has_table_privilege(%s,quote_ident(schemaname)||'.'||quote_ident(tablename),
                                         'INSERT,UPDATE,DELETE,TRUNCATE'))""", (ROLE, ROLE)
        ).fetchone()[0]
        if writable:
            raise RuntimeError("The backup role has write permissions. Review its grants first.")
        connection.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(ROLE), sql.Literal(password)))
    config = conninfo_to_dict(admin_url)
    config.update(user=ROLE, password=password, sslmode="require")
    backup_dsn = make_conninfo(**config)
    with psycopg.connect(backup_dsn, connect_timeout=20) as connection:
        connection.execute("SELECT 1 FROM public.users LIMIT 0")
        if not connection.execute("SHOW transaction_read_only").fetchone()[0] == "on":
            raise RuntimeError("The backup connection is not read-only.")
    github("secret", "set", "BACKUP_DATABASE_URL", secret=backup_dsn)
    github("secret", "set", "BACKUP_PASSPHRASE", secret=passphrase)
    github("variable", "set", "ENABLE_DATABASE_BACKUPS", "--body", "true")
    github("workflow", "run", "database-backup.yml")
    print("GitHub backup secrets configured and first backup requested.")
    print("Open GitHub Actions → Encrypted database backup to verify the restore check succeeds.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Database exceptions can contain connection details, so never print them.
        message = str(exc) if type(exc) is RuntimeError else "Setup failed. Check connection and GitHub CLI access."
        print(message, file=sys.stderr)
        sys.exit(1)
