from __future__ import annotations

import argparse
import json

from .server import migrate_sqlite_to_postgres


def main() -> None:
    parser = argparse.ArgumentParser(description="Copy an existing SQLite expense-splitter database to an empty PostgreSQL database.")
    parser.add_argument("sqlite_file", help="Path to a SQLite backup or database file")
    arguments = parser.parse_args()
    copied = migrate_sqlite_to_postgres(arguments.sqlite_file)
    print(json.dumps({"status": "imported", "tables": copied}, indent=2))


if __name__ == "__main__":
    main()
