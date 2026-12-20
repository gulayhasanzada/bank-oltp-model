"""Load the bank's current state from the OLTP database into memory for the simulator.

Everything the simulator needs to continue the business is read from the tables themselves: customer profiles
(income, employment, segment), balances and blocked amounts, cards and limits, loan schedules, open holds,
payment orders waiting for their value date, salary and payroll patterns observed in past transactions.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from psycopg.rows import dict_row

from bankmodel.seed import data
from bankmodel.seed.accounts import _gl_for
from bankmodel.seed.bank import Acct
from bankmodel.seed.core import ZERO, money

RETAIL_ACTIVITY = {"47.11", "56.10", "47.73", "10.89", "45.20", "79.11"}  # market, restaurant, pharmacy, food, auto, tourism
UTILITY_NAMES = {"Bakı Su Xidməti", "Şəhər Qaz Təchizatı", "Elektrik Şəbəkəsi", "Mobil Operator"}
TREASURY_NAME = "Dövlət Xəzinədarlıq Agentliyi"
ONLINE_MCC = {"5968", "5815", "4511", "7011"}
MAYBE_ONLINE_MCC = {"5732", "5651", "5999"}


def stable(*parts) -> int:
    """Deterministic hash of values (Python's hash() is salted per process)."""
    return int.from_bytes(hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=8).digest(), "big")


@dataclass(eq=False)
class Client:
    row: dict  # party.customer
    party: dict
    kind: str  # IND | LE | IE
    name: str
    segment: str
    income: Decimal  # individuals: monthly net income; business: monthly turnover
    employment: str | None
    retail: bool
    city: str
    risk: str = "LOW"
    kyc_next: date | None = None
    kyc_level: str = "STANDARD"
    accounts: list = field(default_factory=list)
    main: Acct | None = None
    credit_card: Acct | None = None
    beneficiaries: list = field(default_factory=list)
    staff: list = field(default_factory=list)  # payroll: (employee main account, amount, employee name)
    salary: dict | None = None  # observed external income: day, amount, ttype, payer, last
    loans: list = field(default_factory=list)
    address: dict | None = None
    profile_id: object = None  # individual_profile_id (income changes)

    @property
    def party_id(self):
        return self.party["party_id"]

    @property
    def customer(self) -> dict:
        return self.row


@dataclass(eq=False)
class LoanState:
    row: dict
    client: Client
    acct: Acct
    schedule: list  # open rows of the current schedule version, by due date
    penalties: dict  # repayment_schedule_id -> [loan_penalty_charge rows]
    disbursement: dict | None
    distress: bool
    collateral: list = field(default_factory=list)  # open loan_collateral rows with the collateral row in "_col"
    guarantees: list = field(default_factory=list)

    @property
    def gl(self) -> str:
        return "1300" if self.client.kind == "IND" else "1310"

    @property
    def outstanding(self) -> Decimal:
        return self.row["outstanding_principal"]


class Ref:
    """Reference data keyed by business code, plus id -> code reverse maps."""

    def __init__(self):
        self.currency: dict[str, dict] = {}
        self.currency_code: dict = {}
        self.country: dict[str, dict] = {}
        self.country_code: dict = {}
        self.ttype: dict[str, dict] = {}
        self.channel: dict[str, dict] = {}
        self.fee_type: dict[str, dict] = {}
        self.product: dict[str, dict] = {}
        self.product_code: dict = {}
        self.product_fees: dict[tuple[str, str], dict] = {}
        self.product_rates: dict[str, list[dict]] = {}
        self.segment: dict[str, dict] = {}
        self.holidays: set[date] = set()
        self.doc_type: dict[str, dict] = {}
        self.mcc: dict[str, dict] = {}
        self.gl: dict[str, dict] = {}
        self.posting_rules: dict[tuple, dict] = {}
        self.periods: dict[str, dict] = {}
        self.own_bank: dict = {}
        self.banks: list[dict] = []
        self.foreign_banks: list[dict] = []
        self.branches: dict = {}
        self.branch_by_city: dict[str, list[dict]] = {}
        self.staff: dict[str, list[dict]] = {}
        self.atms: list[dict] = []
        self.merchants: dict[str, list[dict]] = {"domestic": [], "foreign": [], "online": []}
        self.merchant_by_id: dict = {}
        self.fx_level: dict[str, Decimal] = {}  # latest official rate per `nominal` units
        self.fx_nominal: dict[str, int] = {}
        self.fx_rows: dict[tuple[str, str], dict] = {}  # (ccy, rate_type) -> latest exchange_rate row

    # ---- calendar and FX -------------------------------------------------
    def is_workday(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def next_workday(self, d: date) -> date:
        while not self.is_workday(d):
            d += timedelta(days=1)
        return d

    def fx_rate(self, ccy: str) -> Decimal:
        """AZN per one unit of `ccy` at the latest official rate."""
        return Decimal(1) if ccy == "AZN" else self.fx_level[ccy] / self.fx_nominal[ccy]

    def to_azn(self, amount: Decimal, ccy: str) -> Decimal:
        return money(amount * self.fx_rate(ccy))

    def convert(self, amount: Decimal, src: str, dst: str) -> Decimal:
        return money(amount) if src == dst else money(amount * self.fx_rate(src) / self.fx_rate(dst))

    def rate_for(self, product: str, ccy: str, kind: str, on: date, term: int | None = None, amount: Decimal | None = None):
        for r in self.product_rates.get(product, ()):
            if r["currency_id"] != self.currency[ccy]["currency_id"] or r["rate_kind"] != kind:
                continue
            if r["effective_from"] > on or (r["effective_to"] and r["effective_to"] < on):
                continue
            if term is not None and r["term_from_months"] is not None and not (r["term_from_months"] <= term <= r["term_to_months"]):
                continue
            if amount is not None and r["amount_from"] is not None and not (r["amount_from"] <= amount <= r["amount_to"]):
                continue
            return r
        return None

    def fee_amount(self, product: str, fee: str, base: Decimal | None = None) -> Decimal | None:
        pf = self.product_fees.get((product, fee))
        if not pf:
            return None
        amt = pf["fixed_amount"] or Decimal(0)
        if pf["percent_rate"] is not None and base is not None:
            amt += base * pf["percent_rate"]
        if pf["min_amount"] is not None:
            amt = max(amt, pf["min_amount"])
        if pf["max_amount"] is not None:
            amt = min(amt, pf["max_amount"])
        return money(amt)


class State:
    def __init__(self):
        self.ref = Ref()
        self.last_day: date | None = None  # last day with end-of-day processing done
        self.open_day: date | None = None  # a day with postings but no end-of-day yet (interrupted live run)
        self.resume_after: datetime | None = None
        self.open_turnover: dict = {}  # account_id -> (debit, credit) already posted on the open day
        self.clients: list[Client] = []
        self.client_by_id: dict = {}
        self.accounts: list[Acct] = []
        self.acct_by_id: dict = {}
        self.by_iban: dict[str, Acct] = {}
        self.balance_rows: dict = {}  # account_id -> account_balance row
        self.cards: dict = {}  # card_id -> card row
        self.loans: list[LoanState] = []
        self.holds: list[dict] = []  # active holds
        self.pending_orders: list[dict] = []
        self.recent_purchases: list[dict] = []
        self.recent_orders: list[dict] = []
        self.statements: dict = {}  # card_credit_line_id -> latest card_billing_statement
        self.standing_orders: list[dict] = []
        self.counters: dict[str, int] = {}
        self.fins: set[str] = set()
        self.doc_numbers: set[str] = set()


# =================================================================================================== loading
def q(conn, sql: str, params=None) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _m(row: dict, *cols: str) -> dict:
    """numeric(19,4) money columns arrive with 4 decimals; keep 2 like the seed."""
    for c in cols:
        if row.get(c) is not None:
            row[c] = money(row[c])
    return row


def load(conn) -> State:
    conn.execute("SET TIME ZONE 'Asia/Baku'")
    st = State()
    _calendar_state(conn, st)
    _reference(conn, st.ref)
    _clients(conn, st)
    _accounts(conn, st)
    _cards(conn, st)
    _beneficiaries(conn, st)
    _income_patterns(conn, st)
    _loans(conn, st)
    _holds(conn, st)
    _orders(conn, st)
    _card_statements(conn, st)
    _standing_orders(conn, st)
    _counters(conn, st)
    return st


def _calendar_state(conn, st: State) -> None:
    row = q(conn, "SELECT max(balance_date) AS d FROM account.account_balance_daily")[0]
    if row["d"] is None:
        raise SystemExit("The OLTP database has no data; run: uv run bankmodel seed")
    st.last_day = row["d"]
    nxt = q(conn, "SELECT max(posted_at) AS t FROM account.account_transaction WHERE transaction_date > %s", (st.last_day,))[0]["t"]
    if nxt is not None:
        st.open_day, st.resume_after = nxt.date(), nxt
        for r in q(conn, """SELECT account_id, coalesce(sum(amount) FILTER (WHERE direction = 'DEBIT'), 0) AS debit,
                                   coalesce(sum(amount) FILTER (WHERE direction = 'CREDIT'), 0) AS credit
                            FROM account.account_transaction WHERE transaction_date = %s GROUP BY account_id""", (st.open_day,)):
            st.open_turnover[r["account_id"]] = (money(r["debit"]), money(r["credit"]))


def _reference(conn, ref: Ref) -> None:
    for r in q(conn, "SELECT * FROM ref.currency"):
        ref.currency[r["currency_code"]] = r
        ref.currency_code[r["currency_id"]] = r["currency_code"]
    for r in q(conn, "SELECT * FROM ref.country"):
        ref.country[r["country_code"]] = r
        ref.country_code[r["country_id"]] = r["country_code"]
    ref.ttype = {r["code"]: r for r in q(conn, "SELECT * FROM ref.transaction_type")}
    ref.channel = {r["channel_code"]: r for r in q(conn, "SELECT * FROM org.channel")}
    ref.fee_type = {r["code"]: r for r in q(conn, "SELECT * FROM ref.fee_type")}
    ref.doc_type = {r["code"]: r for r in q(conn, "SELECT * FROM ref.document_type")}
    ref.mcc = {r["mcc_code"]: r for r in q(conn, "SELECT * FROM ref.mcc")}
    ref.segment = {r["segment_code"]: r for r in q(conn, "SELECT * FROM party.segment")}
    for r in q(conn, "SELECT * FROM ref.product ORDER BY product_code"):
        ref.product[r["product_code"]] = r
        ref.product_code[r["product_id"]] = r["product_code"]
    for r in q(conn, """SELECT pf.*, p.product_code, f.code AS fee_code FROM ref.product_fee pf
                        JOIN ref.product p USING (product_id) JOIN ref.fee_type f USING (fee_type_id)
                        WHERE pf.effective_to IS NULL ORDER BY pf.effective_from"""):
        ref.product_fees[(r["product_code"], r["fee_code"])] = r
    for r in q(conn, """SELECT r.*, p.product_code FROM ref.product_interest_rate r JOIN ref.product p USING (product_id)
                        ORDER BY p.product_code, r.effective_from DESC, r.product_interest_rate_id"""):
        ref.product_rates.setdefault(r["product_code"], []).append(r)
    ref.holidays = {r["holiday_date"] for r in q(conn, "SELECT holiday_date FROM ref.holiday")}
    ref.gl = {r["account_code"]: r for r in q(conn, "SELECT * FROM ledger.gl_account")}
    for r in q(conn, "SELECT * FROM ledger.posting_rule WHERE effective_to IS NULL ORDER BY effective_from"):
        ref.posting_rules[(r["transaction_type_id"], r["product_id"])] = r
    ref.periods = {r["period_code"]: r for r in q(conn, "SELECT * FROM ledger.accounting_period")}
    for r in q(conn, "SELECT * FROM ref.bank_directory ORDER BY name, bank_directory_id"):
        cc = ref.country_code[r["country_id"]]
        r["_cc"] = cc
        if r["bic"] == data.OWN_BANK["bic"]:
            ref.own_bank = r
        elif cc == "AZ" and r["is_active"] and r["bic"]:
            ref.banks.append(r)
        elif cc != "AZ" and r["is_active"]:
            ref.foreign_banks.append(r)
    for r in q(conn, "SELECT * FROM org.branch WHERE status = 'ACTIVE' ORDER BY branch_code"):
        ref.branches[r["branch_id"]] = r
        if r["branch_type"] == "BRANCH":
            ref.branch_by_city.setdefault(r["city"], []).append(r)
    roles = {"Kredit mütəxəssisi": "loan_officer", "Müştəri münasibətləri meneceri": "rm", "Müştəri xidmətləri üzrə mütəxəssis": "branch_staff",
             "Komplayens": "compliance", "Risk": "risk"}
    for r in q(conn, "SELECT * FROM org.employee WHERE status = 'ACTIVE' ORDER BY employee_number"):
        for stem, role in roles.items():
            if stem.lower() in r["position"].lower():
                ref.staff.setdefault(role, []).append(r)
        ref.staff.setdefault("all", []).append(r)
    ref.atms = q(conn, "SELECT * FROM org.atm WHERE status = 'ACTIVE' ORDER BY terminal_id")
    for m in q(conn, """SELECT m.*, c.mcc_code AS _mcc, k.country_code AS _cc FROM card.merchant m
                        JOIN ref.mcc c USING (mcc_id) JOIN ref.country k USING (country_id) ORDER BY m.merchant_code"""):
        ref.merchant_by_id[m["merchant_id"]] = m
        if m["_mcc"] in ONLINE_MCC or (m["_mcc"] in MAYBE_ONLINE_MCC and stable(m["merchant_id"]) % 10 < 3):
            ref.merchants["online"].append(m)
        ref.merchants["foreign" if m["_cc"] != "AZ" else "domestic"].append(m)
    for r in q(conn, """SELECT DISTINCT ON (base_currency_id, rate_type) * FROM ref.exchange_rate
                        ORDER BY base_currency_id, rate_type, rate_date DESC, valid_from DESC"""):
        ccy = ref.currency_code[r["base_currency_id"]]
        ref.fx_rows[(ccy, r["rate_type"])] = r
        if r["rate_type"] == "OFFICIAL_CBAR":
            ref.fx_level[ccy] = r["rate"]
            ref.fx_nominal[ccy] = r["nominal"]


def _clients(conn, st: State) -> None:
    kyc = {r["customer_id"]: r for r in q(conn, """SELECT DISTINCT ON (customer_id) customer_id, risk_level, next_review_date, due_diligence_level
                                                   FROM party.kyc_review ORDER BY customer_id, review_date DESC, created_at DESC""")}
    addresses = {r["party_id"]: r for r in q(conn, """SELECT DISTINCT ON (party_id) * FROM party.party_address
                                                      WHERE is_primary AND effective_to IS NULL ORDER BY party_id, effective_from DESC""")}
    rows = q(conn, """
        SELECT c.*, p.party_type, p.display_name, p.status AS party_status, p.residence_country_id, p.is_resident, s.segment_code,
               ip.individual_profile_id, ip.employment_status, ip.monthly_income_azn, op.annual_turnover_azn, e.code AS eac_code
        FROM party.customer c
        JOIN party.party p USING (party_id)
        JOIN party.segment s USING (segment_id)
        LEFT JOIN party.individual_profile ip USING (party_id)
        LEFT JOIN party.organization_profile op USING (party_id)
        LEFT JOIN ref.economic_activity_code e ON e.economic_activity_code_id = op.economic_activity_code_id
        WHERE c.status <> 'CLOSED'
        ORDER BY c.customer_id""")
    kinds = {"INDIVIDUAL": "IND", "LEGAL_ENTITY": "LE", "INDIVIDUAL_ENTREPRENEUR": "IE"}
    party_cols = ("party_id", "party_type", "display_name", "residence_country_id", "is_resident")
    customer_cols = ("customer_id", "party_id", "segment_id", "home_branch_id", "relationship_manager_id", "cif_number", "customer_since",
                     "closed_date", "preferred_language", "status")
    for r in rows:
        kind = kinds[r["party_type"]]
        income = r["monthly_income_azn"] if kind == "IND" else (r["annual_turnover_azn"] or Decimal(0)) / 12
        party = {k: r[k] for k in party_cols}
        party["status"] = r["party_status"]
        k = kyc.get(r["customer_id"], {})
        addr = addresses.get(r["party_id"])
        c = Client(row={k: r[k] for k in customer_cols}, party=party, kind=kind, name=r["display_name"], segment=r["segment_code"],
                   income=money(income or 0), employment=r["employment_status"], retail=r["eac_code"] in RETAIL_ACTIVITY,
                   city=addr["city"] if addr else "Bakı", risk=k.get("risk_level", "LOW"), kyc_next=k.get("next_review_date"),
                   kyc_level=k.get("due_diligence_level", "STANDARD"), address=addr, profile_id=r["individual_profile_id"])
        st.clients.append(c)
        st.client_by_id[r["customer_id"]] = c
    for r in q(conn, "SELECT fin FROM party.individual_profile WHERE fin IS NOT NULL"):
        st.fins.add(r["fin"])
    for r in q(conn, "SELECT coalesce(document_series, '') || document_number AS n FROM party.party_identifier"):
        st.doc_numbers.add(r["n"])


def _accounts(conn, st: State) -> None:
    rates = {r["account_id"]: r["annual_rate"] for r in q(conn, """SELECT DISTINCT ON (account_id) account_id, annual_rate
                                                                  FROM account.account_interest_rate ORDER BY account_id, effective_from DESC""")}
    overdrafts = {r["account_id"]: _m(r, "limit_amount") for r in q(conn, "SELECT * FROM account.overdraft_facility WHERE status = 'ACTIVE'")}
    lines = {r["account_id"]: _m(r, "credit_limit") for r in q(conn, "SELECT * FROM card.card_credit_line WHERE status = 'ACTIVE'")}
    terms = {r["account_id"]: r for r in q(conn, "SELECT * FROM account.term_deposit_term")}
    rows = q(conn, """
        SELECT a.*, b.account_balance_id, b.ledger_balance, b.blocked_amount, b.last_transaction_at, p.product_code, cur.currency_code
        FROM account.account a
        JOIN account.account_balance b USING (account_id)
        JOIN ref.product p USING (product_id)
        JOIN ref.currency cur USING (currency_id)
        WHERE a.status <> 'CLOSED' OR a.closed_date > %s  -- closed during an interrupted day: still needs its end-of-day row
        ORDER BY a.opened_date, a.account_id""", (st.last_day,))
    acct_cols = [c for c in rows[0] if c not in ("account_balance_id", "ledger_balance", "blocked_amount", "last_transaction_at", "product_code",
                                                  "currency_code")] if rows else []
    for r in rows:
        c = st.client_by_id.get(r["customer_id"])
        if c is None:
            continue
        row = {k: r[k] for k in acct_cols}
        acct = Acct(row, c, r["currency_code"], r["product_code"], _gl_for(c, r["account_type"]))
        acct.balance = money(r["ledger_balance"])
        acct.blocked = money(r["blocked_amount"])
        acct.last_moment = r["last_transaction_at"]
        acct.rate = rates.get(acct.id, Decimal(0))
        acct.overdraft = overdrafts.get(acct.id)
        acct.credit_line = lines.get(acct.id)
        acct.limit = (acct.overdraft["limit_amount"] if acct.overdraft else ZERO) + (acct.credit_line["credit_limit"] if acct.credit_line else ZERO)
        acct.term = terms.get(acct.id)
        acct.dormant = row["status"] == "DORMANT"
        acct.frozen = row["status"] == "FROZEN"
        st.accounts.append(acct)
        st.acct_by_id[acct.id] = acct
        st.by_iban[row["iban"]] = acct
        st.balance_rows[acct.id] = {"account_balance_id": r["account_balance_id"], "account_id": acct.id}
        c.accounts.append(acct)
    pending_interest = {r["account_id"]: money(r["s"]) for r in q(conn, """
        SELECT i.account_id, sum(i.accrued_amount) AS s
        FROM account.interest_accrual i JOIN account.term_deposit_term t USING (account_id)
        WHERE NOT i.is_capitalized AND i.accrual_date >= CASE t.interest_payment_frequency
              WHEN 'MONTHLY' THEN %(after)s::date + 1
              WHEN 'QUARTERLY' THEN date_trunc('quarter', %(after)s::date + 1)::date
              ELSE t.start_date END
        GROUP BY i.account_id""", {"after": st.last_day})}
    for acct in st.accounts:
        if acct.term:
            acct.term["_payout"] = st.acct_by_id.get(acct.term["payout_account_id"])
            acct.term["_accrued"] = pending_interest.get(acct.id, ZERO)
        acct.cc_purchases = acct.cc_payments = ZERO
    for r in q(conn, """
            SELECT t.account_id,
                   coalesce(sum(t.amount) FILTER (WHERE t.direction = 'DEBIT' AND tt.code <> 'INTEREST_CHARGE'), 0) AS purchases,
                   coalesce(sum(t.amount) FILTER (WHERE t.direction = 'CREDIT'), 0) AS payments
            FROM account.account_transaction t
            JOIN ref.transaction_type tt USING (transaction_type_id)
            JOIN card.card_credit_line l USING (account_id)
            LEFT JOIN LATERAL (SELECT max(period_end) AS pe FROM card.card_billing_statement s
                               WHERE s.card_credit_line_id = l.card_credit_line_id) s ON true
            WHERE t.transaction_date > coalesce(s.pe, l.effective_from - 1)
            GROUP BY t.account_id"""):
        acct = st.acct_by_id.get(r["account_id"])
        if acct is not None:
            acct.cc_purchases, acct.cc_payments = money(r["purchases"]), money(r["payments"])
    for c in st.clients:
        c.main = _main_account(c)
        c.credit_card = next((a for a in c.accounts if a.credit_line), None)


def _main_account(c: Client) -> Acct | None:
    usable = [a for a in c.accounts if a.ccy == "AZN" and not a.credit_line and not a.dormant and a.kind in ("CARD", "CURRENT")
              and a.row["status"] != "CLOSED"]
    if c.kind == "IND":
        preferred = [a for a in usable if a.kind == "CARD"] or usable
    else:
        preferred = [a for a in usable if a.product in ("CA_BIZ", "CA_IE")] or usable
    return preferred[0] if preferred else None


def _cards(conn, st: State) -> None:
    limits: dict = {}
    for r in q(conn, "SELECT card_id, limit_type, limit_amount FROM card.card_limit WHERE effective_to IS NULL"):
        limits.setdefault(r["card_id"], {})[r["limit_type"]] = money(r["limit_amount"])
    for r in q(conn, """SELECT c.*, p.product_code AS _product FROM card.card c JOIN ref.product p USING (product_id)
                        WHERE c.status IN ('ACTIVE', 'ISSUED')
                           OR c.card_id IN (SELECT a.card_id FROM account.hold h  -- blocked/expired cards still clear their open holds
                                            JOIN card.card_authorization a ON a.card_authorization_id = h.card_authorization_id
                                                                          AND a.authorization_date = h.card_authorization_date
                                            WHERE h.status = 'ACTIVE')
                        ORDER BY c.issued_date, c.card_id"""):
        acct = st.acct_by_id.get(r["account_id"])
        if acct is None:
            continue
        r["_acct"], r["_from"], r["_to"] = acct, r["issued_date"], r["expiry_date"]
        r["_limits"] = {"DAILY_CASH": Decimal(2000), "DAILY_PURCHASE": Decimal(5000), "DAILY_ECOMMERCE": Decimal(3000)} | limits.get(r["card_id"], {})
        acct.cards.append(r)
        st.cards[r["card_id"]] = r


def _beneficiaries(conn, st: State) -> None:
    own = st.ref.own_bank.get("bank_directory_id")
    for b in q(conn, """SELECT b.*, k.country_code AS _cc FROM payment.beneficiary b
                        LEFT JOIN ref.bank_directory d USING (bank_directory_id) LEFT JOIN ref.country k ON k.country_id = d.country_id
                        WHERE b.is_active ORDER BY b.beneficiary_id"""):
        c = st.client_by_id.get(b["customer_id"])
        if c is None:
            continue
        b["_target"] = st.by_iban.get(b["iban"]) if b["bank_directory_id"] == own else None
        if b["_target"] is not None:
            b["_kind"] = "INTERNAL"
        elif b["_cc"] and b["_cc"] != "AZ":
            b["_kind"] = "FOREIGN"
        elif b["beneficiary_name"] == TREASURY_NAME:
            b["_kind"] = "TREASURY"
        elif b["beneficiary_name"] in UTILITY_NAMES:
            b["_kind"] = "UTILITY"
        elif b["bank_directory_id"] == own:
            continue  # payee account at our bank no longer open
        else:
            b["_kind"] = "SUPPLIER" if c.kind != "IND" else "EXT"
        b["_bank"] = None
        c.beneficiaries.append(b)
    banks = {r["bank_directory_id"]: r for r in st.ref.banks + st.ref.foreign_banks + ([st.ref.own_bank] if st.ref.own_bank else [])}
    for c in st.clients:
        for b in c.beneficiaries:
            b["_bank"] = banks.get(b["bank_directory_id"])


def _income_patterns(conn, st: State) -> None:
    since = st.last_day - timedelta(days=75)
    for r in q(conn, """
            SELECT DISTINCT ON (t.account_id) t.account_id, t.transaction_date, t.amount, t.narrative, tt.code
            FROM account.account_transaction t JOIN ref.transaction_type tt USING (transaction_type_id)
            WHERE t.transaction_date >= %s AND t.payment_order_id IS NULL
              AND (tt.code = 'SALARY_IN' OR (tt.code = 'TRANSFER_IN' AND t.narrative LIKE 'Pensiya%%'))
            ORDER BY t.account_id, t.transaction_date DESC, t.posted_at DESC""", (since,)):
        acct = st.acct_by_id.get(r["account_id"])
        if acct is None or acct.cust.main is not acct:
            continue
        narrative = r["narrative"] or ""
        payer = narrative.split(" – ", 1)[1] if " – " in narrative else "Dövlət Sosial Müdafiə Fondu"
        acct.cust.salary = {"day": min(r["transaction_date"].day, 28), "amount": money(r["amount"]), "ttype": r["code"], "payer": payer,
                            "last": r["transaction_date"], "pension": r["code"] == "TRANSFER_IN"}
    for r in q(conn, """
            SELECT DISTINCT ON (po.debit_account_id, po.beneficiary_iban) po.debit_account_id, po.beneficiary_iban, po.amount, po.beneficiary_name
            FROM payment.payment_order po
            WHERE po.payment_type = 'INTERNAL' AND po.purpose LIKE 'Əmək haqqı%%' AND po.submitted_at >= %s
            ORDER BY po.debit_account_id, po.beneficiary_iban, po.submitted_at DESC""", (since,)):
        src, dst = st.acct_by_id.get(r["debit_account_id"]), st.by_iban.get(r["beneficiary_iban"])
        if src and dst and src.cust.main is src:
            src.cust.staff.append((dst, money(r["amount"]), r["beneficiary_name"]))


def _loans(conn, st: State) -> None:
    sched: dict = {}
    for r in q(conn, """
            SELECT s.* FROM loan.repayment_schedule s JOIN loan.loan l USING (loan_id)
            WHERE l.status IN ('APPROVED', 'ACTIVE', 'OVERDUE', 'RESTRUCTURED') AND s.status NOT IN ('PAID', 'SUPERSEDED')
            ORDER BY s.loan_id, s.due_date, s.installment_number"""):
        sched.setdefault(r["loan_id"], []).append(_m(r, "principal_due", "interest_due", "fee_due", "principal_paid", "interest_paid", "fee_paid"))
    penalties: dict = {}
    for r in q(conn, "SELECT * FROM loan.loan_penalty_charge WHERE status = 'ACCRUED' ORDER BY penalty_date"):
        penalties.setdefault(r["repayment_schedule_id"], []).append(_m(r, "overdue_amount", "penalty_amount", "paid_amount"))
    disb = {r["loan_id"]: r for r in q(conn, "SELECT * FROM loan.loan_disbursement WHERE status = 'PENDING'")}
    for r in q(conn, """SELECT * FROM loan.loan WHERE status IN ('APPROVED', 'ACTIVE', 'OVERDUE', 'RESTRUCTURED')
                        ORDER BY contract_date, loan_id"""):
        acct = st.acct_by_id.get(r["settlement_account_id"])
        c = st.client_by_id.get(r["customer_id"])
        if acct is None or c is None:
            continue
        _m(r, "principal_amount", "outstanding_principal")
        loan = LoanState(r, c, acct, sched.get(r["loan_id"], []), penalties, disb.get(r["loan_id"]),
                         distress=r["status"] == "OVERDUE" or r["days_past_due"] > 0)
        st.loans.append(loan)
        c.loans.append(loan)
    by_loan = {l.row["loan_id"]: l for l in st.loans}
    for r in q(conn, """SELECT lc.*, c.status AS _col_status, c.pledged_account_id AS _pledged FROM loan.loan_collateral lc
                        JOIN loan.collateral c USING (collateral_id) WHERE lc.effective_to IS NULL AND lc.loan_id IS NOT NULL
                        ORDER BY lc.loan_collateral_id"""):
        loan = by_loan.get(r["loan_id"])
        if loan is not None:
            r["_col"] = {"collateral_id": r["collateral_id"], "status": r["_col_status"], "pledged_account_id": r["_pledged"]}
            loan.collateral.append(r)
    for r in q(conn, "SELECT * FROM loan.loan_guarantee WHERE status = 'ACTIVE' AND loan_id IS NOT NULL ORDER BY loan_guarantee_id"):
        loan = by_loan.get(r["loan_id"])
        if loan is not None:
            loan.guarantees.append(r)


def _holds(conn, st: State) -> None:
    for h in q(conn, """
            SELECT h.*, a.card_id AS _card_id, a.transaction_kind AS _kind, a.amount AS _amount, a.billing_amount AS _billing,
                   a.currency_id AS _currency_id, a.merchant_id AS _merchant_id, a.terminal_id AS _terminal_id, a.rrn AS _rrn
            FROM account.hold h
            LEFT JOIN card.card_authorization a ON a.card_authorization_id = h.card_authorization_id
                                               AND a.authorization_date = h.card_authorization_date
            WHERE h.status = 'ACTIVE' ORDER BY h.placed_at, h.hold_id"""):
        acct = st.acct_by_id.get(h["account_id"])
        if acct is None:
            continue
        h["_acct"] = acct
        _m(h, "amount", "_amount", "_billing")
        st.holds.append(h)


def _orders(conn, st: State) -> None:
    for o in q(conn, """SELECT * FROM payment.payment_order
                        WHERE status IN ('CREATED', 'PENDING_APPROVAL', 'SCREENING', 'SENT') AND executed_at IS NULL
                        ORDER BY submitted_at, payment_order_id"""):
        acct = st.acct_by_id.get(o["debit_account_id"])
        if acct is None:
            continue
        o["_acct"] = acct
        o["_target"] = st.by_iban.get(o["beneficiary_iban"]) if o["payment_type"] == "INTERNAL" else None
        _m(o, "amount")
        st.pending_orders.append(o)
    for o in q(conn, """SELECT * FROM payment.payment_order WHERE status = 'EXECUTED' AND payment_type IN ('AZIPS', 'XOHKS', 'SWIFT')
                        AND executed_at >= %s ORDER BY executed_at, payment_order_id""", (st.last_day - timedelta(days=3),)):
        acct = st.acct_by_id.get(o["debit_account_id"])
        if acct is not None:
            o["_acct"] = acct
            st.recent_orders.append(_m(o, "amount"))
    for t in q(conn, """SELECT * FROM card.card_transaction WHERE transaction_kind IN ('PURCHASE', 'ECOMMERCE') AND status = 'POSTED'
                        AND clearing_date >= %s ORDER BY clearing_date, card_transaction_id""", (st.last_day - timedelta(days=20),)):
        card = st.cards.get(t["card_id"])
        if card is not None:
            t["_card"] = card
            st.recent_purchases.append(_m(t, "amount", "billing_amount"))


def _card_statements(conn, st: State) -> None:
    for r in q(conn, """SELECT DISTINCT ON (card_credit_line_id) * FROM card.card_billing_statement
                        ORDER BY card_credit_line_id, period_end DESC"""):
        st.statements[r["card_credit_line_id"]] = _m(r, "opening_balance", "total_purchases", "total_payments", "interest_charged",
                                                     "closing_balance", "minimum_payment", "paid_amount")


def _standing_orders(conn, st: State) -> None:
    bens = {b["beneficiary_id"]: b for c in st.clients for b in c.beneficiaries}
    for so in q(conn, "SELECT * FROM account.standing_order WHERE status = 'ACTIVE' ORDER BY standing_order_id"):
        acct, ben = st.acct_by_id.get(so["debit_account_id"]), bens.get(so["beneficiary_id"])
        if acct is None or ben is None:
            continue
        so["_acct"], so["_ben"] = acct, ben
        st.standing_orders.append(_m(so, "amount"))


COUNTERS = {
    # name: (sql returning the reference column, regex capturing the running number)
    "ref": ("SELECT reference_number AS v FROM account.account_transaction WHERE reference_number LIKE 'FT%%' ORDER BY substr(reference_number, 9) DESC LIMIT 1", r"^FT\d{6}(\d+)$"),
    "order": ("SELECT order_number AS v FROM payment.payment_order ORDER BY substr(order_number, 9) DESC LIMIT 1", r"^PO\d{6}(\d+)$"),
    "msg": ("SELECT message_reference AS v FROM payment.payment_message ORDER BY substring(message_reference from '\\d{6}$') DESC LIMIT 1", r"(\d{6})$"),
    "deal": ("SELECT deal_number AS v FROM payment.fx_deal ORDER BY substr(deal_number, 9) DESC LIMIT 1", r"^FX\d{6}(\d+)$"),
    "rrn": ("SELECT rrn AS v FROM card.card_authorization ORDER BY substr(rrn, 6) DESC LIMIT 1", r"^\d{5}(\d+)$"),
    "rrn_ct": ("SELECT rrn AS v FROM card.card_transaction ORDER BY substr(rrn, 6) DESC LIMIT 1", r"^\d{5}(\d+)$"),
    "je": ("SELECT entry_number AS v FROM ledger.journal_entry ORDER BY substr(entry_number, 5) DESC LIMIT 1", r"^JE\d{2}(\d+)$"),
    "loan": ("SELECT loan_number AS v FROM loan.loan ORDER BY substr(loan_number, 5) DESC LIMIT 1", r"^KR\d{2}(\d+)$"),
    "app": ("SELECT application_number AS v FROM loan.credit_application ORDER BY substr(application_number, 5) DESC LIMIT 1", r"^KM\d{2}(\d+)$"),
    "alert": ("SELECT alert_number AS v FROM compliance.aml_alert ORDER BY substr(alert_number, 5) DESC LIMIT 1", r"^AL\d{2}(\d+)$"),
    "cif": ("SELECT cif_number AS v FROM party.customer ORDER BY cif_number DESC LIMIT 1", r"^(\d+)$"),
    "account": ("SELECT account_number AS v FROM account.account ORDER BY substr(account_number, 5, 13) DESC LIMIT 1", r"^\d{4}(\d{13})\d{3}$"),
}


def _counters(conn, st: State) -> None:
    for name, (sql, pattern) in COUNTERS.items():
        rows = q(conn, sql)
        m = re.search(pattern, rows[0]["v"]) if rows and rows[0]["v"] else None
        st.counters[name] = int(m.group(1)) if m else 0
    st.counters["rrn"] = max(st.counters.pop("rrn_ct"), st.counters["rrn"])
