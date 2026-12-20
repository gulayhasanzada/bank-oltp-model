"""Unit tests of the simulator and ETL building blocks that need no database."""

import unittest
from datetime import date, datetime
from decimal import Decimal

from bankmodel.etl import TRANSFORMS, _sql, ods, schema_version
from bankmodel.meta import entity_index
from bankmodel.model import DOMAINS
from bankmodel.seed.core import TZ, Rng
from bankmodel.sim.activity import HOLIDAYS
from bankmodel.sim.state import stable
from bankmodel.sim.writer import Writer


class OdsTest(unittest.TestCase):
    def test_every_model_table_is_replicated(self):
        names = {t.name for t in ods.tables()}
        self.assertEqual(names, set(entity_index(DOMAINS)))
        ddl = ods.ods_ddl()
        for name in names:
            self.assertIn(f"CREATE TABLE IF NOT EXISTS ods.{name} (", ddl)
            self.assertIn(f"CREATE UNLOGGED TABLE IF NOT EXISTS stg.{name} (LIKE ods.{name});", ddl)

    def test_partitioned_tables_keep_the_partition_column_in_the_key(self):
        pk = {t.name: t.pk for t in ods.tables()}
        self.assertEqual(pk["account_transaction"], ("account_transaction_id", "transaction_date"))
        self.assertEqual(pk["journal_entry_line"], ("journal_entry_line_id", "entry_date"))

    def test_schema_version_is_stable(self):
        self.assertEqual(schema_version(), schema_version())
        self.assertRegex(schema_version(), r"^[0-9a-f]{16}$")

    def test_sql_files_are_packaged(self):
        for name in ("00_schema.sql", *TRANSFORMS):
            self.assertIn("dw.", _sql(name))


class WriterTest(unittest.TestCase):
    def test_new_rows_are_edited_in_place_and_existing_rows_queue_updates(self):
        w = Writer(Rng(1))
        moment = datetime(2026, 12, 12, 10, 0, tzinfo=TZ)
        new = w.add("hold", moment, account_id="a", hold_type="BANK_INTERNAL", amount=Decimal("1.00"), placed_at=moment, status="ACTIVE")
        w.update("hold", new, moment, status="RELEASED")
        self.assertEqual(new["status"], "RELEASED")
        self.assertEqual(w.pending, {})
        existing = {"hold_id": "h1", "status": "ACTIVE"}
        w.update("hold", existing, moment, status="EXPIRED")
        self.assertEqual(w.pending[("hold", ("h1",))]["status"], "EXPIRED")
        self.assertEqual(new["created_by"], "simulator")

    def test_partitioned_rows_are_updated_by_their_composite_key(self):
        w = Writer(Rng(1))
        moment = datetime(2026, 12, 12, 10, 0, tzinfo=TZ)
        txn = {"account_transaction_id": "t1", "transaction_date": date(2026, 12, 12)}
        w.update("account_transaction", txn, moment, status="REVERSED")
        self.assertIn(("account_transaction", ("t1", date(2026, 12, 12))), w.pending)


class CalendarTest(unittest.TestCase):
    def test_future_holidays_are_valid_dates_of_their_year(self):
        for year, rows in HOLIDAYS.items():
            days = [date.fromisoformat(d) for d, _, _ in rows]
            self.assertTrue(all(d.year == year for d in days))
            self.assertEqual(len(days), len(set(days)))

    def test_stable_hash_is_deterministic(self):
        self.assertEqual(stable("x", 1), stable("x", 1))
        self.assertNotEqual(stable("x", 1), stable("x", 2))


if __name__ == "__main__":
    unittest.main()
