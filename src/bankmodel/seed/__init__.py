"""Deterministic test data for the bank model (2026 activity, Azerbaijan).

Stages: reference/org data -> parties -> accounts and cards -> lending -> a time-ordered simulation of
2026 activity -> statements, general ledger and compliance. The same seed always yields the same data.
"""

from __future__ import annotations

from bankmodel.seed import accounts, finalize, parties, reference
from bankmodel.seed.activity import Sim, link_payroll
from bankmodel.seed.bank import Bank
from bankmodel.seed.core import Db, Rng
from bankmodel.seed.loans import Lending

DEFAULT_SEED = 20261211


def generate(seed: int = DEFAULT_SEED) -> Db:
    rng = Rng(seed)
    db = Db(rng)
    ctx = reference.Ctx(db, rng)
    reference.build(ctx)
    customers = parties.build(ctx)
    bank = Bank(ctx)
    opener = accounts.build(ctx, bank, customers)
    link_payroll(rng, customers)
    sim = Sim(ctx, bank, customers, opener)
    lending = Lending(ctx, bank, sim, customers)
    lending.build()
    sim.plan()
    bank.run()
    lending.finish()
    bank.finish()
    finalize.statements(ctx, bank)
    finalize.ledger(ctx, bank)
    finalize.Compliance(ctx, bank, sim).build()
    return db
