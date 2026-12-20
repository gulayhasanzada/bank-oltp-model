"""Write buffer for the simulator: new rows go in with COPY, changed rows with UPDATE, both in one transaction.

New rows are plain dicts (as in the seed), so a change to a row that has not been flushed yet just edits the dict.
Changes to rows that already exist in the database are recorded with `update()` and applied after the inserts.
"""

from __future__ import annotations

from datetime import datetime

from bankmodel.meta import entity_index
from bankmodel.model import DOMAINS
from bankmodel.resolve import primary_key
from bankmodel.seed.core import Db, Rng

SIM_USER = "simulator"


class Writer(Db):
    def __init__(self, rng: Rng):
        super().__init__(rng)
        self.pk = {name: primary_key(e) for name, (_, e) in entity_index(DOMAINS).items()}
        self.pending: dict[tuple[str, tuple], dict] = {}  # (table, pk values) -> changed columns
        self.inserted = 0
        self.updated = 0

    def add(self, table: str, moment: datetime | None = None, **values) -> dict:
        values.setdefault("created_by", SIM_USER)
        row = super().add(table, moment, **values)
        row["_new"] = True
        return row

    def update(self, table: str, row: dict, moment: datetime, **changes) -> None:
        """Change columns of a row; the row dict is updated in place so in-memory state stays current."""
        changes["updated_at"], changes["updated_by"] = moment, SIM_USER
        row.update(changes)
        if row.get("_new"):
            return
        key = (table, tuple(row[c] for c in self.pk[table]))
        self.pending.setdefault(key, {}).update(changes)

    def dirty(self) -> bool:
        return bool(self.pending) or any(self.rows.values())

    def flush(self, conn) -> None:
        """Insert buffered rows (parents first) and apply updates; the caller commits."""
        if not self.dirty():
            return
        self.copy_into(conn)
        self.inserted += sum(len(r) for r in self.rows.values())
        with conn.cursor() as cur:
            by_shape: dict[tuple, list] = {}
            for (table, keys), changes in self.pending.items():
                cols = tuple(sorted(changes))
                by_shape.setdefault((table, cols), []).append([changes[c] for c in cols] + list(keys))
            for (table, cols), params in by_shape.items():
                sets = ", ".join(f"{c} = %s" for c in cols)
                where = " AND ".join(f"{c} = %s" for c in self.pk[table])
                cur.executemany(f"UPDATE {self.schema[table]}.{table} SET {sets} WHERE {where}", params)
                self.updated += len(params)
        for rows in self.rows.values():
            for row in rows:
                row.pop("_new", None)
        self.rows.clear()
        self.pending.clear()
