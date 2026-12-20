"""Extract and replicate: OLTP tables -> stg (this run's delta) -> ods (full replica keyed by the source PK).

The ODS and staging DDL is generated from the same model that produces the OLTP DDL, so a model change flows
into the warehouse automatically (the schema version changes and the warehouse is rebuilt).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from psycopg import sql as pgsql

from bankmodel.meta import entity_index
from bankmodel.model import DOMAINS
from bankmodel.physical import pg_type
from bankmodel.resolve import columns, primary_key

LOOKBACK = "1 day"  # re-read rows changed this long before the watermark (live writers commit slightly out of time order)


@dataclass(frozen=True)
class Table:
    name: str
    schema: str  # source schema
    columns: tuple[str, ...]
    types: tuple[str, ...]
    pk: tuple[str, ...]

    @property
    def source(self) -> str:
        return f"{self.schema}.{self.name}"


def tables() -> list[Table]:
    index = entity_index(DOMAINS)
    out = []
    for d in DOMAINS:
        for e in d.entities:
            cols = columns(e, index)
            out.append(Table(e.name, d.schema, tuple(c.name for c in cols), tuple(pg_type(c.ltype) for c in cols), primary_key(e)))
    return out


def ods_ddl() -> str:
    parts = ["CREATE SCHEMA IF NOT EXISTS ods;", "CREATE SCHEMA IF NOT EXISTS stg;"]
    for t in tables():
        cols = ",\n    ".join(f"{c} {ty}" for c, ty in zip(t.columns, t.types))
        parts.append(f"CREATE TABLE IF NOT EXISTS ods.{t.name} (\n    {cols},\n    PRIMARY KEY ({', '.join(t.pk)})\n);")
        parts.append(f"COMMENT ON TABLE ods.{t.name} IS 'Replica of {t.source} (ETL ODS layer)';")
        parts.append(f"CREATE UNLOGGED TABLE IF NOT EXISTS stg.{t.name} (LIKE ods.{t.name});")
    return "\n".join(parts) + "\n"


def schema_hash(*texts: str) -> str:
    h = hashlib.sha256()
    for t in texts:
        h.update(t.encode("utf-8"))
    return h.hexdigest()[:16]


def _changed(alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return f"greatest({p}created_at, coalesce({p}updated_at, {p}created_at))"


def extract(src, dwh, t: Table, watermark) -> int:
    """Copy rows changed since the watermark (minus the lookback) from the source into stg.<table>; returns the row count."""
    cols = pgsql.SQL(", ").join(pgsql.Identifier(c) for c in t.columns)
    query = pgsql.SQL("COPY (SELECT {cols} FROM {schema}.{table}{where}) TO STDOUT").format(
        cols=cols, schema=pgsql.Identifier(t.schema), table=pgsql.Identifier(t.name),
        where=pgsql.SQL("") if watermark is None else pgsql.SQL(" WHERE {changed} > {wm}::timestamptz - interval {lb}").format(
            changed=pgsql.SQL(_changed()), wm=pgsql.Literal(watermark), lb=pgsql.Literal(LOOKBACK)))
    target = pgsql.SQL("COPY stg.{table} ({cols}) FROM STDIN").format(table=pgsql.Identifier(t.name), cols=cols)
    with dwh.cursor() as dcur:
        dcur.execute(pgsql.SQL("TRUNCATE stg.{}").format(pgsql.Identifier(t.name)))
        with src.cursor() as scur, scur.copy(query) as out, dcur.copy(target) as inp:
            for chunk in out:
                inp.write(chunk)
        dcur.execute(pgsql.SQL("SELECT count(*) FROM stg.{}").format(pgsql.Identifier(t.name)))
        return dcur.fetchone()[0]


def merge(dwh, t: Table) -> tuple:
    """Upsert stg.<table> into ods.<table>; returns the new high-water mark (max change timestamp in the delta)."""
    non_key = [c for c in t.columns if c not in t.pk]
    cols = pgsql.SQL(", ").join(pgsql.Identifier(c) for c in t.columns)
    stmt = pgsql.SQL("INSERT INTO ods.{table} ({cols}) SELECT {cols} FROM stg.{table} ON CONFLICT ({pk}) DO UPDATE SET {sets}").format(
        table=pgsql.Identifier(t.name), cols=cols, pk=pgsql.SQL(", ").join(pgsql.Identifier(c) for c in t.pk),
        sets=pgsql.SQL(", ").join(pgsql.SQL("{c} = EXCLUDED.{c}").format(c=pgsql.Identifier(c)) for c in non_key))
    with dwh.cursor() as cur:
        cur.execute(stmt)
        cur.execute(pgsql.SQL("SELECT max({changed}) FROM stg.{table}").format(changed=pgsql.SQL(_changed()), table=pgsql.Identifier(t.name)))
        return cur.fetchone()[0]


def source_counts(src) -> dict[str, int]:
    parts = [f"SELECT '{t.name}' AS t, count(*) AS n FROM {t.source}" for t in tables()]
    with src.cursor() as cur:
        cur.execute(" UNION ALL ".join(parts))
        return dict(cur.fetchall())


def ods_counts(dwh) -> dict[str, int]:
    parts = [f"SELECT '{t.name}' AS t, count(*) AS n FROM ods.{t.name}" for t in tables()]
    with dwh.cursor() as cur:
        cur.execute(" UNION ALL ".join(parts))
        return dict(cur.fetchall())


def fingerprint(src) -> str:
    """Changes whenever the source tables are truncated or recreated (seed, apply): their storage files change."""
    with src.cursor() as cur:
        cur.execute("SELECT pg_relation_filenode('party.party')::text || ':' || pg_relation_filenode('account.account_balance')::text")
        return cur.fetchone()[0]


def business_clock(src):
    """The source's "now" in business time: the latest posting (the simulator's clock runs ahead of the wall clock)."""
    with src.cursor() as cur:
        cur.execute("SELECT max(posted_at) FROM account.account_transaction")
        return cur.fetchone()[0]
