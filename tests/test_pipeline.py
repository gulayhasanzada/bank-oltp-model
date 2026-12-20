"""End-to-end test against PostgreSQL: apply -> seed -> simulate -> ETL -> simulate -> incremental ETL.

Runs only with BANKMODEL_DB_TESTS=1 (CI sets it). It uses its own databases (bankmodel_test, bankmodel_test_dwh)
on the server configured in .env / environment, so the development database is never touched.
"""

import os
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLTP_DB, DWH_DB = "bankmodel_test", "bankmodel_test_dwh"

INVARIANTS = {
    "balance equals the sum of transactions": """
        SELECT count(*) FROM account.account_balance b
        LEFT JOIN (SELECT account_id, sum(CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END) s
                   FROM account.account_transaction GROUP BY 1) t USING (account_id)
        WHERE b.ledger_balance <> coalesce(t.s, 0)""",
    "balance_after is a running balance": """
        SELECT count(*) FROM (
            SELECT balance_after - lag(balance_after) OVER w AS diff, CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END AS amt,
                   row_number() OVER w AS rn
            FROM account.account_transaction WINDOW w AS (PARTITION BY account_id ORDER BY posted_at, created_at)) z
        WHERE rn > 1 AND diff <> amt""",
    "every journal entry is balanced": """
        SELECT count(*) FROM (SELECT journal_entry_id, sum(CASE side WHEN 'DEBIT' THEN amount_azn ELSE -amount_azn END) s
                              FROM ledger.journal_entry_line GROUP BY 1) j WHERE s <> 0""",
    "every transaction has a journal entry": """
        SELECT count(*) FROM account.account_transaction t WHERE NOT EXISTS (
            SELECT 1 FROM ledger.journal_entry e WHERE e.account_transaction_id = t.account_transaction_id
                                                 AND e.account_transaction_date = t.transaction_date)""",
    "blocked amount equals active holds": """
        SELECT count(*) FROM account.account_balance b
        LEFT JOIN (SELECT account_id, sum(amount) s FROM account.hold WHERE status = 'ACTIVE' GROUP BY 1) h USING (account_id)
        WHERE b.blocked_amount <> coalesce(h.s, 0)""",
    "last daily balance equals the balance": """
        SELECT count(*) FROM account.account_balance b
        JOIN LATERAL (SELECT ledger_balance FROM account.account_balance_daily d WHERE d.account_id = b.account_id
                      ORDER BY balance_date DESC LIMIT 1) d ON true
        WHERE d.ledger_balance <> b.ledger_balance""",
    "loan outstanding equals principal minus principal paid": """
        SELECT count(*) FROM loan.loan l
        JOIN loan.loan_disbursement x ON x.loan_id = l.loan_id AND x.status = 'COMPLETED'
        LEFT JOIN (SELECT r.loan_id, sum(a.amount) s FROM loan.repayment_allocation a JOIN loan.loan_repayment r USING (loan_repayment_id)
                   WHERE a.component = 'PRINCIPAL' GROUP BY 1) p ON p.loan_id = l.loan_id
        WHERE l.status IN ('ACTIVE', 'OVERDUE', 'CLOSED') AND l.outstanding_principal <> greatest(l.principal_amount - coalesce(p.s, 0), 0)""",
}


def quiet(*_args, **_kwargs):
    pass


@unittest.skipUnless(os.environ.get("BANKMODEL_DB_TESTS") == "1", "set BANKMODEL_DB_TESTS=1 to run the PostgreSQL pipeline test")
class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = {k: os.environ.get(k) for k in ("POSTGRES_DB", "DWH_DB")}
        os.environ["POSTGRES_DB"], os.environ["DWH_DB"] = OLTP_DB, DWH_DB
        from bankmodel import cli
        from bankmodel.db import connect, ensure_database
        from bankmodel.seed.core import END

        ensure_database(ROOT, OLTP_DB)
        ensure_database(ROOT, DWH_DB)
        with connect(ROOT, DWH_DB, autocommit=True) as conn:  # start from an empty warehouse
            conn.execute("DROP SCHEMA IF EXISTS mart, dw, ods, stg, etl CASCADE")
        assert cli.main(["apply", "--root", str(ROOT)]) == 0
        assert cli.main(["seed", "--root", str(ROOT)]) == 0
        cls.end = END

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def oltp(self, sql):
        from bankmodel.db import connect

        with connect(ROOT, OLTP_DB) as conn:
            return conn.execute(sql).fetchall()

    def dwh(self, sql):
        from bankmodel.db import connect

        with connect(ROOT, DWH_DB) as conn:
            return conn.execute(sql).fetchall()

    def assert_invariants(self):
        for name, sql in INVARIANTS.items():
            with self.subTest(invariant=name):
                self.assertEqual(self.oltp(sql)[0][0], 0)

    def assert_reconciled(self):
        rows = self.dwh("SELECT check_name, source_value, warehouse_value FROM etl.reconciliation")
        self.assertTrue(rows)
        for name, source, warehouse in rows:
            with self.subTest(check=name):
                self.assertEqual(source, warehouse)

    def test_1_simulation_keeps_business_invariants(self):
        from bankmodel import sim

        sim.run(ROOT, days=4, quiet=True, log=quiet)
        last = self.oltp("SELECT max(balance_date) FROM account.account_balance_daily")[0][0]
        self.assertEqual(last, self.end + timedelta(days=4))
        new = self.oltp(f"SELECT count(*) FROM account.account_transaction WHERE transaction_date > '{self.end}'")[0][0]
        self.assertGreater(new, 300)
        self.assert_invariants()

    def test_2_full_etl_reconciles(self):
        from bankmodel import etl

        etl.run(ROOT, log=quiet)
        self.assertEqual(self.dwh("SELECT mode, status FROM etl.run ORDER BY run_id DESC LIMIT 1")[0], ("FULL", "SUCCESS"))
        self.assert_reconciled()
        days = self.dwh("SELECT count(DISTINCT balance_date) FROM dw.fact_account_balance_daily")[0][0]
        self.assertGreater(days, 340)

    def test_3_incremental_etl_and_scd2(self):
        from bankmodel import etl, sim

        before = self.dwh("SELECT count(*) FROM dw.fact_account_transaction")[0][0]
        customer = self.oltp("""SELECT c.customer_id FROM party.customer c JOIN party.segment s USING (segment_id)
                                WHERE s.segment_code = 'MASS' ORDER BY c.cif_number LIMIT 1""")[0][0]
        sim.run(ROOT, days=2, quiet=True, log=quiet)
        self.oltp(f"""UPDATE party.customer SET segment_id = (SELECT segment_id FROM party.segment WHERE segment_code = 'AFFLUENT'),
                      updated_at = (SELECT max(posted_at) FROM account.account_transaction), updated_by = 'test'
                      WHERE customer_id = '{customer}' RETURNING 1""")
        etl.run(ROOT, log=quiet)
        self.assertEqual(self.dwh("SELECT mode, status FROM etl.run ORDER BY run_id DESC LIMIT 1")[0], ("INCREMENTAL", "SUCCESS"))
        self.assertGreater(self.dwh("SELECT count(*) FROM dw.fact_account_transaction")[0][0], before)
        versions = self.dwh(f"SELECT segment_code, is_current FROM dw.dim_customer WHERE customer_id = '{customer}' ORDER BY valid_from")
        self.assertEqual(versions, [("MASS", False), ("AFFLUENT", True)])
        self.assert_reconciled()
        self.assert_invariants()


if __name__ == "__main__":
    unittest.main()
