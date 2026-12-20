"""ETL: OLTP database -> warehouse database (same PostgreSQL server, database DWH_DB, default `dwh`).

Layers: stg (delta of this run) -> ods (replica of every OLTP table) -> dw (star schema) -> mart (views).
Extraction is incremental by each table's change timestamp (created_at/updated_at) with a lookback window;
loads are idempotent upserts, so re-reading rows is harmless. The warehouse is rebuilt from scratch when the
schema version changes, when the source was reseeded (its tables were truncated) or with --full.
"""

from __future__ import annotations

import time
from importlib import resources
from pathlib import Path

from psycopg import IsolationLevel

from bankmodel.db import connect, ensure_database, run_script, settings
from bankmodel.etl import ods

TRANSFORMS = ("10_dimensions.sql", "20_facts.sql")


def _sql(name: str) -> str:
    return resources.files("bankmodel.etl").joinpath("sql", name).read_text(encoding="utf-8")


def schema_version() -> str:
    """Hash of the warehouse DDL; a change rebuilds the warehouse (transform changes need `etl --full` to reprocess history)."""
    return ods.schema_hash(ods.ods_ddl(), _sql("00_schema.sql"))


def _meta(dwh, key: str) -> str | None:
    row = dwh.execute("SELECT value FROM etl.meta WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


def _set_meta(dwh, key: str, value: str) -> None:
    dwh.execute("INSERT INTO etl.meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (key, value))


def _bootstrap(dwh, rebuild: bool) -> None:
    if rebuild:
        dwh.execute("DROP SCHEMA IF EXISTS mart, dw, ods, stg, etl CASCADE")
    run_script(dwh, ods.ods_ddl())
    run_script(dwh, _sql("00_schema.sql"))


def run(root: Path, full: bool = False, log=print) -> int:
    started = time.monotonic()
    s = settings(root)
    if ensure_database(root, s.dwh_db):
        log(f"created database {s.dwh_db}")
    with connect(root, s.oltp_db) as src, connect(root, s.dwh_db) as dwh:
        src.isolation_level = IsolationLevel.REPEATABLE_READ  # one consistent snapshot for all tables
        src.read_only = True
        for conn in (src, dwh):
            conn.execute("SET TIME ZONE 'Asia/Baku'")
        src.commit()

        exists = dwh.execute("SELECT to_regclass('etl.meta') IS NOT NULL").fetchone()[0]
        version = schema_version()
        stored = _meta(dwh, "schema_version") if exists else None
        fp = ods.fingerprint(src)
        reason = ("--full" if full else "first run" if stored is None else "warehouse schema changed" if stored != version
                  else "source was reloaded" if _meta(dwh, "source_fingerprint") != fp else None)
        if reason is None:
            src_n, ods_n = ods.source_counts(src), ods.ods_counts(dwh)
            shrunk = [t for t, n in src_n.items() if n < ods_n.get(t, 0)]
            if shrunk:
                reason = f"rows disappeared from the source ({', '.join(shrunk[:3])})"
        mode = "FULL" if reason else "INCREMENTAL"
        _bootstrap(dwh, rebuild=reason is not None)
        dwh.commit()
        log(f"ETL {mode.lower()}" + (f" ({reason})" if reason else ""))

        run_id = dwh.execute("INSERT INTO etl.run (mode, status) VALUES (%s, 'RUNNING') RETURNING run_id", (mode,)).fetchone()[0]
        dwh.commit()
        try:
            marks = dict(dwh.execute("SELECT table_name, high_water FROM etl.watermark").fetchall())
            steps: list[tuple[str, int, float]] = []
            total = 0
            t0 = time.monotonic()
            new_marks = {}
            clock = ods.business_clock(src)
            for t in ods.tables():
                n = ods.extract(src, dwh, t, marks.get(t.name))
                hw = ods.merge(dwh, t)
                # never move past the source's business clock: rows stamped in the future (pre-recorded events) would
                # otherwise push the watermark over rows that are committed later with earlier timestamps
                hw = min(hw, clock) if hw is not None and clock is not None else hw
                new_marks[t.name] = (hw or marks.get(t.name), n)
                total += n
            # the replica must hold exactly the rows of the source snapshot it was extracted from
            src_n, ods_n = ods.source_counts(src), ods.ods_counts(dwh)
            gaps = {t: (src_n[t], ods_n.get(t, 0)) for t in src_n if src_n[t] != ods_n.get(t, 0)}
            if gaps:
                raise RuntimeError("replica incomplete (source rows vs ODS rows): "
                                   + ", ".join(f"{t} {a} vs {b}" for t, (a, b) in sorted(gaps.items())) + "; run: uv run bankmodel etl --full")
            src.commit()
            steps.append(("extract+ods", total, time.monotonic() - t0))
            log(f"  extracted {total:,} changed rows from {len(new_marks)} tables ({time.monotonic() - t0:.1f}s)")
            for name in TRANSFORMS:
                t0 = time.monotonic()
                run_script(dwh, _sql(name))
                steps.append((name.removesuffix(".sql"), None, time.monotonic() - t0))
                log(f"  {name:<18} {time.monotonic() - t0:6.1f}s")
            dwh.execute("ANALYZE dw.fact_account_transaction; ANALYZE dw.fact_account_balance_daily; ANALYZE dw.fact_loan_snapshot")
            for name, (hw, n) in new_marks.items():
                dwh.execute("""INSERT INTO etl.watermark (table_name, high_water, rows_total) VALUES (%s, %s, %s)
                               ON CONFLICT (table_name) DO UPDATE SET high_water = EXCLUDED.high_water,
                               rows_total = etl.watermark.rows_total + EXCLUDED.rows_total, updated_at = now()""", (name, hw, n))
            for step, rows, seconds in steps:
                dwh.execute("INSERT INTO etl.run_step (run_id, step, rows, seconds) VALUES (%s, %s, %s, %s)", (run_id, step, rows, round(seconds, 3)))
            as_of = dwh.execute("SELECT max(balance_date) FROM ods.account_balance_daily").fetchone()[0]
            dwh.execute("UPDATE etl.run SET status = 'SUCCESS', finished_at = clock_timestamp(), rows_extracted = %s, as_of_date = %s WHERE run_id = %s",
                        (total, as_of, run_id))
            _set_meta(dwh, "schema_version", version)
            _set_meta(dwh, "source_fingerprint", fp)
            dwh.commit()
        except Exception as exc:
            dwh.rollback()
            src.rollback()
            dwh.execute("UPDATE etl.run SET status = 'FAILED', finished_at = clock_timestamp(), message = %s WHERE run_id = %s", (str(exc)[:2000], run_id))
            dwh.commit()
            raise
        summary(dwh, log)
        log(f"ETL run {run_id} finished in {time.monotonic() - started:.0f}s (business date {as_of})")
    return 0


def summary(dwh, log=print) -> None:
    rows = dwh.execute("""
        SELECT * FROM (
            SELECT 1 AS n, 'dim_customer' AS t, count(*) FILTER (WHERE is_current) AS current, count(*) AS total FROM dw.dim_customer
            UNION ALL SELECT 2, 'dim_account', count(*) FILTER (WHERE is_current), count(*) FROM dw.dim_account
            UNION ALL SELECT 3, 'dim_card', count(*) FILTER (WHERE is_current), count(*) FROM dw.dim_card
            UNION ALL SELECT 4, 'fact_account_transaction', count(*), count(*) FROM dw.fact_account_transaction
            UNION ALL SELECT 5, 'fact_account_balance_daily', count(*), count(*) FROM dw.fact_account_balance_daily
            UNION ALL SELECT 6, 'fact_card_authorization', count(*), count(*) FROM dw.fact_card_authorization
            UNION ALL SELECT 7, 'fact_payment_order', count(*), count(*) FROM dw.fact_payment_order
            UNION ALL SELECT 8, 'fact_loan_snapshot', count(*), count(*) FROM dw.fact_loan_snapshot
            UNION ALL SELECT 9, 'fact_journal_line', count(*), count(*) FROM dw.fact_journal_line
        ) x ORDER BY n""").fetchall()
    for _, t, current, total in rows:
        extra = f"  ({total - current:,} historical versions)" if t.startswith("dim_") else ""
        log(f"  {t:<28} {current:>10,}{extra}")
    bad = [(name, a, b) for name, a, b in dwh.execute("SELECT * FROM etl.reconciliation").fetchall() if a != b]
    if bad:
        for name, a, b in bad:
            log(f"  RECONCILIATION MISMATCH  {name}: source {a} vs warehouse {b}")
    else:
        log("  reconciliation: all checks match")
