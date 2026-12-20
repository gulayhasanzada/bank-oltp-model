import unittest
from collections import defaultdict
from decimal import Decimal

from bankmodel.seed import generate
from bankmodel.seed.core import iban


class SeedTest(unittest.TestCase):
    """Business invariants of the generated test data (one generation, ~20 s)."""

    @classmethod
    def setUpClass(cls):
        cls.db = generate()
        cls.sql = cls.db.sql()  # raises if a NOT NULL column is left empty

    def test_every_table_has_rows(self):
        empty = [t for t, n in self.db.counts().items() if n == 0]
        self.assertEqual(empty, [])

    def test_balances_equal_sum_of_transactions(self):
        totals = defaultdict(Decimal)
        for t in self.db.rows["account_transaction"]:
            totals[t["account_id"]] += t["amount"] if t["direction"] == "CREDIT" else -t["amount"]
        for b in self.db.rows["account_balance"]:
            self.assertEqual(b["ledger_balance"], totals.get(b["account_id"], Decimal(0)))

    def test_journal_entries_are_balanced(self):
        net = defaultdict(Decimal)
        for line in self.db.rows["journal_entry_line"]:
            net[line["journal_entry_id"]] += line["amount_azn"] if line["side"] == "DEBIT" else -line["amount_azn"]
        self.assertEqual(len(net), len(self.db.rows["account_transaction"]))
        self.assertEqual([k for k, v in net.items() if v], [])

    def test_ibans_are_valid(self):
        for a in self.db.rows["account"]:
            self.assertEqual(iban(a["iban"][4:8], a["iban"][8:]), a["iban"])
            self.assertRegex(a["iban"], r"^AZ[0-9]{2}[A-Z]{4}[A-Z0-9]{20}$")

    def test_sql_is_lf_only(self):
        self.assertNotIn("\r\n", self.sql)


if __name__ == "__main__":
    unittest.main()
