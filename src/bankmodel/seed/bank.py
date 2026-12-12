"""Posting engine: account state, holds, transactions and a time-ordered event queue.

Every balance in the seed comes from transactions posted here, so account_balance, balance_after,
daily balances, statements and journal entries all agree with each other.
"""

from __future__ import annotations

import heapq
from datetime import date, datetime, timedelta
from decimal import Decimal

from bankmodel.seed.core import NOW, ZERO, at, money
from bankmodel.seed.reference import Ctx


class Acct:
    def __init__(self, row: dict, cust, ccy: str, product: str, gl: str):
        self.row, self.cust, self.ccy, self.product, self.gl = row, cust, ccy, product, gl
        self.balance = ZERO
        self.blocked = ZERO
        self.limit = ZERO  # overdraft or card credit limit
        self.txns: list[dict] = []
        self.cards: list[dict] = []
        self.credit_line: dict | None = None
        self.overdraft: dict | None = None
        self.term: dict | None = None
        self.rate: Decimal = Decimal(0)
        self.opening: Decimal = ZERO  # balance carried over from before the simulation window
        self.dormant = False
        self.frozen = False
        self.last_moment: datetime | None = None

    @property
    def id(self):
        return self.row["account_id"]

    @property
    def kind(self) -> str:
        return self.row["account_type"]

    @property
    def iban(self) -> str:
        return self.row["iban"]

    @property
    def available(self) -> Decimal:
        return self.balance - self.blocked + self.limit

    def is_open(self, d: date) -> bool:
        return self.row["opened_date"] <= d and (self.row["closed_date"] is None or self.row["closed_date"] >= d)


class Bank:
    def __init__(self, ctx: Ctx):
        self.ctx, self.db = ctx, ctx.db
        self.queue: list = []
        self.seq = 0
        self.ref_seq = 0
        self.txn_log: list[tuple[dict, Acct, str, list | None]] = []
        self.day: date | None = None
        self.turnover: dict[int, list] = {}  # id(acct) -> [acct, debit, credit]
        self.accounts: list[Acct] = []
        self.closed: list[Acct] = []  # closed before the window; balance rows only
        self.by_iban: dict[str, Acct] = {}

    # ---- event queue ------------------------------------------------------
    def schedule(self, moment: datetime, fn, *args) -> None:
        if moment > NOW:
            return
        self.seq += 1
        heapq.heappush(self.queue, (moment, self.seq, fn, args))

    def run(self) -> None:
        while self.queue:
            moment, _, fn, args = heapq.heappop(self.queue)
            self._roll(moment.date())
            fn(moment, *args)
        self._roll(None)

    # ---- posting ----------------------------------------------------------
    def post(self, acct: Acct, moment: datetime, direction: str, amount: Decimal, ttype: str, *, channel: str | None = None,
             narrative: str | None = None, force: bool = False, original: tuple[str, Decimal] | None = None,
             value_date: date | None = None, extra_lines: list | None = None, **links) -> dict | None:
        amount = money(amount)
        if amount <= 0:
            return None
        if direction == "DEBIT" and not force and (amount > acct.available or acct.frozen):
            return None
        if acct.last_moment and moment <= acct.last_moment:
            moment = acct.last_moment + timedelta(seconds=1)  # keep each account's postings strictly ordered in time
        self._roll(moment.date())
        acct.balance += amount if direction == "CREDIT" else -amount
        self.ref_seq += 1
        ctx = self.ctx
        row = self.db.add(
            "account_transaction", moment, account_id=acct.id, transaction_type_id=ctx.ttype[ttype]["transaction_type_id"],
            channel_id=ctx.channel[channel]["channel_id"] if channel else None,
            original_currency_id=ctx.currency[original[0]]["currency_id"] if original else None,
            original_amount=money(original[1]) if original else None, transaction_date=moment.date(), value_date=value_date or moment.date(),
            posted_at=moment, direction=direction, amount=amount, balance_after=acct.balance,
            reference_number=f"FT{moment:%y%m%d}{self.ref_seq:07d}", narrative=narrative, status="POSTED", **links)
        acct.txns.append(row)
        acct.last_moment = moment
        self.txn_log.append((row, acct, ttype, extra_lines))
        t = self.turnover.setdefault(id(acct), [acct, ZERO, ZERO])
        t[1 if direction == "DEBIT" else 2] += amount
        return row

    def reverse(self, original: dict, acct: Acct, moment: datetime, narrative: str) -> dict:
        direction = "CREDIT" if original["direction"] == "DEBIT" else "DEBIT"
        original["status"] = "REVERSED"
        original["updated_at"], original["updated_by"] = moment, "seed"
        return self.post(acct, moment, direction, original["amount"], "REVERSAL", force=True, narrative=narrative,
                         reversed_account_transaction_id=original["account_transaction_id"],
                         reversed_account_transaction_date=original["transaction_date"])

    # ---- holds ------------------------------------------------------------
    def hold(self, acct: Acct, moment: datetime, amount: Decimal, hold_type: str, *, auth: dict | None = None,
             expires: datetime | None = None, legal: str | None = None, reason: str | None = None) -> dict:
        acct.blocked += amount
        return self.db.add("hold", moment, account_id=acct.id,
                           card_authorization_id=auth["card_authorization_id"] if auth else None,
                           card_authorization_date=auth["authorization_date"] if auth else None, hold_type=hold_type,
                           amount=money(amount), placed_at=moment, expires_at=expires, legal_document_reference=legal,
                           reason=reason, status="ACTIVE", _acct=acct)

    def release(self, hold: dict, moment: datetime, status: str = "RELEASED") -> None:
        if hold["status"] != "ACTIVE":
            return
        hold["_acct"].blocked -= hold["amount"]
        hold["status"] = status
        hold["released_at"] = moment
        hold["updated_at"], hold["updated_by"] = moment, "seed"

    # ---- end of day ----------------------------------------------------------
    def _roll(self, d: date | None) -> None:
        if d == self.day:
            return
        if self.day is not None:
            for acct, debit, credit in self.turnover.values():
                self.db.add("account_balance_daily", _eod(self.day), account_id=acct.id, balance_date=self.day,
                            ledger_balance=acct.balance, available_balance=acct.available, debit_turnover=debit, credit_turnover=credit)
        self.turnover = {}
        self.day = d

    def finish(self) -> None:
        for acct in self.accounts + self.closed:
            self.db.add("account_balance", NOW, account_id=acct.id, ledger_balance=acct.balance, blocked_amount=money(acct.blocked),
                        available_balance=money(acct.available), last_transaction_at=acct.last_moment)


def _eod(d: date) -> datetime:
    return at(d, 23, 59, 0)


