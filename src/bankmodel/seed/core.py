"""Seed infrastructure: deterministic randomness, ids, money, IBANs and the COPY writer.

Rows are collected in memory as dicts keyed by column name, checked against the model
(unknown columns fail fast) and serialised as PostgreSQL COPY blocks in foreign-key order.
"""

from __future__ import annotations

import json
import random
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from bankmodel.meta import entity_index
from bankmodel.model import DOMAINS
from bankmodel.resolve import columns, foreign_keys

TZ = timezone(timedelta(hours=4))  # Asia/Baku, no DST
START = date(2026, 1, 1)  # first day of simulated activity
END = date(2026, 12, 11)  # last simulated business day ("yesterday")
NOW = datetime.combine(END, time(21, 0), TZ)
SEED_USER = "seed"

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(x) -> Decimal:
    return Decimal(str(x)).quantize(CENT, ROUND_HALF_UP)


def rate(x, places: int = 6) -> Decimal:
    return Decimal(str(x)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)


def at(d: date, hour: int = 12, minute: int = 0, second: int = 0) -> datetime:
    return datetime.combine(d, time(hour, minute, second), TZ)


def days(d: date, n: int) -> date:
    return d + timedelta(days=n)


def add_months(d: date, n: int, day: int | None = None) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    year, month = d.year + y, m + 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day or d.day, last))


def month_end(d: date) -> date:
    return add_months(d.replace(day=1), 1) - timedelta(days=1)


def months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


class Rng(random.Random):
    def chance(self, p: float) -> bool:
        return self.random() < p

    def pick(self, seq):
        return seq[self.randrange(len(seq))]

    def weighted(self, options: dict):
        keys = list(options)
        return self.choices(keys, weights=[options[k] for k in keys])[0]

    def amount(self, lo: float, hi: float, step: float = 0.01) -> Decimal:
        """Log-uniform amount: small values more frequent, like real payments."""
        import math

        v = math.exp(self.uniform(math.log(lo), math.log(hi)))
        return money(round(v / step) * step) if step >= 1 else money(v)

    def date_between(self, a: date, b: date) -> date:
        return a + timedelta(days=self.randint(0, max((b - a).days, 0)))

    def moment(self, d: date, h_from: int = 8, h_to: int = 21) -> datetime:
        return at(d, self.randint(h_from, h_to - 1), self.randint(0, 59), self.randint(0, 59))

    def digits(self, n: int) -> str:
        return "".join(str(self.randint(0, 9)) for _ in range(n))

    def uuid7(self, moment: datetime) -> uuid.UUID:
        ms = int(moment.timestamp() * 1000) & ((1 << 48) - 1)
        rand_a = self.getrandbits(12)
        rand_b = self.getrandbits(62)
        value = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
        return uuid.UUID(int=value)


def iban(bank_code: str, bban_tail: str, country: str = "AZ") -> str:
    """IBAN with real ISO 7064 check digits; Azerbaijani format is AZkk + 4-letter bank code + 20 alphanumerics."""
    bban = bank_code + bban_tail
    numeric = "".join(str(int(ch, 36)) for ch in bban + country + "00")
    return f"{country}{98 - int(numeric) % 97:02d}{bban}"


def _literal_default(default: str | None):
    if default is None:
        return None
    if default in ("true", "false"):
        return default == "true"
    if default.startswith("'"):
        return default.strip("'")
    try:
        return int(default)
    except ValueError:
        return None  # expression defaults (now(), current_user, uuidv7()) are always supplied explicitly


class Db:
    """In-memory row store for every table of the model."""

    def __init__(self, rng: Rng):
        self.rng = rng
        self.index = entity_index(DOMAINS)
        self.schema = {name: d.schema for name, (d, _) in self.index.items()}
        self.cols = {name: columns(e, self.index) for name, (_, e) in self.index.items()}
        self.colnames = {name: [c.name for c in cols] for name, cols in self.cols.items()}
        self.rows: dict[str, list[dict]] = defaultdict(list)

    def add(self, table: str, moment: datetime | None = None, **values) -> dict:
        if table not in self.index:
            raise KeyError(f"unknown table {table}")
        moment = moment or NOW
        pk = f"{table}_id"
        values.setdefault(pk, self.rng.uuid7(moment))
        values.setdefault("created_at", moment)
        values.setdefault("created_by", SEED_USER)
        unknown = {k for k in values if not k.startswith("_")} - set(self.colnames[table])
        if unknown:
            raise KeyError(f"{table}: unknown columns {sorted(unknown)}")
        self.rows[table].append(values)
        return values

    def load_order(self) -> list[str]:
        """Parents before children (self-references are satisfied by insertion order)."""
        deps = {
            name: {fk.parent for fk in foreign_keys(e, self.index) if fk.parent != name} for name, (_, e) in self.index.items()
        }
        order, done = [], set()
        model_order = [e.name for d in DOMAINS for e in d.entities]
        while len(order) < len(model_order):
            progressed = False
            for name in model_order:
                if name not in done and deps[name] <= done:
                    order.append(name)
                    done.add(name)
                    progressed = True
            if not progressed:
                raise RuntimeError("cyclic foreign keys between tables")
        return order

    def counts(self) -> dict[str, int]:
        return {f"{self.schema[t]}.{t}": len(self.rows[t]) for t in self.load_order()}

    def copy_lines(self, table: str):
        """COPY text-format lines for the collected rows of one table (raises on missing NOT NULL values)."""
        cols = self.cols[table]
        defaults = [_literal_default(c.default) for c in cols]
        required = [c.name for c in cols if not c.optional and _literal_default(c.default) is None]
        for row in self.rows[table]:
            missing = [c for c in required if row.get(c) is None]
            if missing:
                raise ValueError(f"{table}: NOT NULL columns without value {missing} in row {row}")
            yield "\t".join(_copy_value(row.get(c.name, d)) for c, d in zip(cols, defaults))

    def copy_statement(self, table: str) -> str:
        return f"COPY {self.schema[table]}.{table} ({', '.join(self.colnames[table])}) FROM stdin"

    def sql(self) -> str:
        order = self.load_order()
        out = [
            "\\set ON_ERROR_STOP on",
            "BEGIN;",
            "SET LOCAL client_encoding = 'UTF8';",
            "TRUNCATE " + ", ".join(f"{self.schema[t]}.{t}" for t in order) + ";",
        ]
        for table in order:
            if not self.rows[table]:
                continue
            out.append(self.copy_statement(table) + ";")
            out.extend(self.copy_lines(table))
            out.append("\\.")
        out += ["COMMIT;", "ANALYZE;", ""]
        return "\n".join(out)

    def copy_into(self, conn, truncate: bool = False) -> None:
        """Load the collected rows through an open psycopg connection (the caller owns the transaction)."""
        order = self.load_order()
        with conn.cursor() as cur:
            if truncate:
                cur.execute("TRUNCATE " + ", ".join(f"{self.schema[t]}.{t}" for t in order))
            for table in order:
                if not self.rows[table]:
                    continue
                with cur.copy(self.copy_statement(table)) as copy:
                    batch: list[str] = []
                    for line in self.copy_lines(table):
                        batch.append(line)
                        if len(batch) == 5000:
                            copy.write("\n".join(batch) + "\n")
                            batch = []
                    if batch:
                        copy.write("\n".join(batch) + "\n")


def _copy_value(v) -> str:
    if v is None:
        return "\\N"
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, (date, Decimal, int, uuid.UUID)):
        return str(v)
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    s = str(v)
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
