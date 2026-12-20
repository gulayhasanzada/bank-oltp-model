"""Database connections: settings come from environment variables, falling back to the project's .env file.

The OLTP database is POSTGRES_DB (default `bank`); the warehouse is DWH_DB (default `dwh`) in the same server.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    user: str
    password: str
    oltp_db: str
    dwh_db: str

    def conninfo(self, dbname: str) -> str:
        return make_conninfo(host=self.host, port=self.port, user=self.user, password=self.password, dbname=dbname)


def _dotenv(root: Path) -> dict[str, str]:
    path = root / ".env"
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def settings(root: Path) -> Settings:
    env = {**_dotenv(root), **os.environ}
    return Settings(
        host=env.get("POSTGRES_HOST", "localhost"),
        port=int(env.get("POSTGRES_PORT", "5432")),
        user=env.get("POSTGRES_USER", "bank"),
        password=env.get("POSTGRES_PASSWORD", ""),
        oltp_db=env.get("POSTGRES_DB", "bank"),
        dwh_db=env.get("DWH_DB", "dwh"),
    )


def connect(root: Path, dbname: str | None = None, autocommit: bool = False) -> psycopg.Connection:
    s = settings(root)
    return psycopg.connect(s.conninfo(dbname or s.oltp_db), autocommit=autocommit)


def run_script(conn: psycopg.Connection, sql: str) -> None:
    """Execute a multi-statement SQL script; psql meta-commands (lines starting with a backslash) are skipped."""
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))
    conn.execute(body.encode("utf-8"))


def ensure_database(root: Path, dbname: str) -> bool:
    """Create the database if it does not exist; returns True when it was created."""
    s = settings(root)
    with psycopg.connect(s.conninfo("postgres"), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone():
            return False
        conn.execute(pgsql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(pgsql.Identifier(dbname)))
        return True
