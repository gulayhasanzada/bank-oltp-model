"""Accounts and everything hanging off them: holders, rates, terms, credit lines, cards, limits, beneficiaries."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.bank import Acct, Bank
from bankmodel.seed.core import END, START, ZERO, add_months, at, days, iban, money, month_end, rate
from bankmodel.seed.parties import Cust, days_at
from bankmodel.seed.reference import Ctx, translit

UTILITY_VOEN = {"Bakı Su Xidməti": "1400057421", "Şəhər Qaz Təchizatı": "1400122681", "Elektrik Şəbəkəsi": "1700038881",
                "Mobil Operator": "1300036291"}
TYPE_DIGIT = {"CURRENT": "1", "SAVINGS": "2", "TERM_DEPOSIT": "3", "CARD": "4"}
BINS = {"DC_CLASSIC": ("VISA", "416973"), "DC_GOLD": ("VISA", "427285"), "DC_BIZ": ("MASTERCARD", "523411"),
        "CC_CLASSIC": ("MASTERCARD", "532130"), "CC_PLATINUM": ("VISA", "462273")}


class Opener:
    def __init__(self, ctx: Ctx, bank: Bank):
        self.ctx, self.bank, self.db, self.rng = ctx, bank, ctx.db, ctx.rng
        self.seq = 0
        self.tokens: set[str] = set()

    # ---- accounts -------------------------------------------------------------
    def account(self, cust: Cust, product: str, ccy: str, kind: str, opened: date, name: str | None = None,
                closed: date | None = None, gl: str | None = None) -> Acct:
        self.seq += 1
        branch = cust.branch
        tail = f"{branch['branch_code']}{TYPE_DIGIT[kind]}{self.seq:013d}{self.ctx.currency[ccy]['numeric_code']}"
        status = "CLOSED" if closed else "ACTIVE"
        row = self.db.add("account", at(opened, 10), customer_id=cust.customer["customer_id"], product_id=self.ctx.product[product]["product_id"],
                          currency_id=self.ctx.currency[ccy]["currency_id"], branch_id=branch["branch_id"], account_number=tail,
                          iban=iban(data.OWN_BANK["code"], tail), account_type=kind, account_name=name, opened_date=opened,
                          closed_date=closed, is_joint=False, status=status)
        acct = Acct(row, cust, ccy, product, gl or _gl_for(cust, kind))
        moment = at(opened, 10, self.rng.randint(0, 59))
        self.db.add("account_status_history", moment, account_id=row["account_id"], from_status=None, to_status="PENDING", changed_at=moment,
                    reason_code="OPENED")
        self.db.add("account_status_history", moment, account_id=row["account_id"], from_status="PENDING", to_status="ACTIVE",
                    changed_at=days_at(moment, 0, 45), reason_code="KYC_COMPLETED")
        if closed:
            self.db.add("account_status_history", at(closed, 16), account_id=row["account_id"], from_status="ACTIVE", to_status="CLOSED",
                        changed_at=at(closed, 16), reason_code="CUSTOMER_REQUEST")
        self.db.add("account_holder", moment, account_id=row["account_id"], party_id=cust.party_id, holder_role="PRIMARY_OWNER",
                    signing_rule="SOLE", effective_from=opened, effective_to=closed)
        if closed:
            self.bank.closed.append(acct)
        else:
            cust.accounts.append(acct)
            self.bank.accounts.append(acct)
            self.bank.by_iban[row["iban"]] = acct
        return acct

    def interest_rate(self, acct: Acct, kind: str, term: int | None = None, amount: Decimal | None = None) -> None:
        on = max(acct.row["opened_date"], date(2025, 1, 1))
        pr = self.ctx.rate_for(acct.product, acct.ccy, kind, on, term, amount)
        if not pr:
            return
        acct.rate = pr["annual_rate"]
        self.db.add("account_interest_rate", at(acct.row["opened_date"], 10), account_id=acct.id,
                    product_interest_rate_id=pr["product_interest_rate_id"], annual_rate=pr["annual_rate"],
                    effective_from=acct.row["opened_date"])

    # ---- cards ------------------------------------------------------------------
    def card(self, acct: Acct, holder_party: dict, product: str, issued: date, *, kind="DEBIT", virtual=False, primary=True,
             replaced: dict | None = None, status="ACTIVE", embossed: str | None = None) -> dict:
        rng = self.rng
        scheme, bin_ = BINS[product]
        token = f"tok_{rng.getrandbits(96):024x}"
        expiry = month_end(add_months(issued, 36))
        moment = at(issued, 11)
        activated = days_at(moment, rng.randint(1, 10)) if status != "ISSUED" else None
        card = self.db.add("card", moment, account_id=acct.id, cardholder_party_id=holder_party["party_id"],
                           product_id=self.ctx.product[product]["product_id"], replaced_card_id=replaced["card_id"] if replaced else None,
                           card_token=token, masked_pan=f"{bin_}******{rng.digits(4)}", card_scheme=scheme, card_kind=kind,
                           form_factor="VIRTUAL" if virtual else "PHYSICAL", embossed_name=None if virtual else embossed,
                           expiry_date=expiry, issued_date=issued, activated_at=activated, is_primary=primary, status=status,
                           _from=issued, _to=expiry, _acct=acct, _product=product)
        self.db.add("card_status_history", moment, card_id=card["card_id"], from_status=None, to_status="ISSUED", changed_at=moment,
                    reason_code="NEW" if not replaced else "REISSUE")
        if activated:
            self.db.add("card_status_history", activated, card_id=card["card_id"], from_status="ISSUED", to_status="ACTIVE",
                        changed_at=activated, reason_code="ACTIVATED")
            card["status"] = "ACTIVE"
        limits = {"DAILY_CASH": (2000, 10), "DAILY_PURCHASE": (5000, 50), "DAILY_ECOMMERCE": (3000, 20)}
        if product in ("DC_GOLD", "CC_PLATINUM", "DC_BIZ"):
            limits = {"DAILY_CASH": (5000, 10), "DAILY_PURCHASE": (20000, 100), "DAILY_ECOMMERCE": (10000, 50)}
        for lt, (amt, cnt) in limits.items():
            self.db.add("card_limit", moment, card_id=card["card_id"], limit_type=lt, limit_amount=money(amt), max_count=cnt,
                        effective_from=issued)
        card["_limits"] = {k: Decimal(v[0]) for k, v in limits.items()}
        acct.cards.append(card)
        return card

    def end_card(self, card: dict, when: date, status: str, reason: str) -> None:
        card["status"] = status
        card["_to"] = when
        card["updated_at"], card["updated_by"] = at(when, 9), "seed"
        prev = "ACTIVE" if card["activated_at"] else "ISSUED"
        self.db.add("card_status_history", at(when, 9), card_id=card["card_id"], from_status=prev, to_status=status,
                    changed_at=at(when, 9), reason_code=reason)

    def card_lifecycle(self, acct: Acct, holder: dict, product: str, first_issue: date, embossed: str, kind="DEBIT") -> None:
        """Issue the card chain: at most one card that expired before 2026, the current card, a reissue if it
        expires inside the window, and occasionally a lost/stolen replacement, a block or an unactivated upgrade."""
        rng = self.rng
        issues = [first_issue]
        while month_end(add_months(issues[-1], 36)) < START:
            issues.append(days(month_end(add_months(issues[-1], 36)), -20))
        old = None
        if len(issues) > 1:
            old = self.card(acct, holder, product, issues[-2], kind=kind, embossed=embossed)
            self.end_card(old, old["expiry_date"], "EXPIRED", "EXPIRY")
            old["_to"] = days(issues[-1], 5)
        card = self.card(acct, holder, product, issues[-1], kind=kind, replaced=old, embossed=embossed)
        if card["expiry_date"] <= END:
            reissue = days(card["expiry_date"], -20)
            new = self.card(acct, holder, product, reissue, kind=kind, replaced=card, embossed=embossed)
            self.end_card(card, card["expiry_date"], "EXPIRED", "EXPIRY")
            card["_to"] = days(reissue, 5)
            card = new
        r = rng.random()
        if r < 0.02 and card["_from"] < date(2026, 10, 1):
            lost = rng.date_between(max(card["_from"], START), date(2026, 11, 15))
            self.end_card(card, lost, rng.pick(("LOST", "STOLEN")), "CUSTOMER_REPORT")
            self.card(acct, holder, product, days(lost, 2), kind=kind, replaced=card, embossed=embossed)
        elif r < 0.03:
            blocked = rng.date_between(max(card["_from"], START), END)
            self.end_card(card, blocked, "BLOCKED", rng.pick(("FRAUD_SUSPECTED", "CUSTOMER_REQUEST", "PIN_TRIES_EXCEEDED")))
        elif r < 0.04:
            # issued recently and never activated
            fresh = rng.date_between(date(2026, 11, 20), days(END, -1))
            self.end_card(card, fresh, "CLOSED", "REPLACED_BY_UPGRADE")
            self.card(acct, holder, product, fresh, kind=kind, replaced=card, embossed=embossed, status="ISSUED")


def _gl_for(cust: Cust, kind: str) -> str:
    biz = cust.kind != "IND"
    return {"CURRENT": "2110" if biz else "2100", "CARD": "2120", "SAVINGS": "2200", "TERM_DEPOSIT": "2220" if biz else "2210"}[kind]


def embossed_name(cust: Cust) -> str:
    p = cust.person
    if p:
        return translit(f"{p['first_name']} {p['last_name']}").upper()
    return translit(cust.org["short_name"] or "BUSINESS").upper()[:26]


def build(ctx: Ctx, bank: Bank, customers: list[Cust]) -> Opener:
    op = Opener(ctx, bank)
    for c in customers:
        if c.kind == "IND":
            _individual_accounts(ctx, op, c)
        else:
            _business_accounts(ctx, op, c)
    _closed_customers(ctx, op, customers)
    _joint_and_signatories(ctx, op, customers)
    _beneficiaries(ctx, bank, customers)
    _standing_orders(ctx, customers)
    _merchants(ctx)
    return op


def _opened(rng, cust: Cust, lag_max: int = 900) -> date:
    return min(days(cust.since, rng.randint(0, lag_max)), END)


def _individual_accounts(ctx: Ctx, op: Opener, c: Cust) -> None:
    rng, inc = ctx.rng, float(c.income) or 150.0
    premium = c.segment in ("AFFLUENT", "PREMIUM", "PRIVATE")
    product = "DC_GOLD" if premium and rng.chance(0.6) else "DC_CLASSIC"
    main = op.account(c, product, "AZN", "CARD", c.since, name="Əsas kart hesabı")
    main.opening = money(inc * rng.uniform(0.1, 1.4))
    op.card_lifecycle(main, c.party, product, c.since, embossed_name(c))
    if rng.chance(0.10):
        op.card(main, c.party, product, rng.date_between(max(c.since, date(2025, 1, 1)), END), virtual=True, primary=False)
    c.main = main
    if rng.chance(0.30):
        a = op.account(c, "CA_IND", "AZN", "CURRENT", _opened(rng, c))
        a.opening = money(inc * rng.uniform(0.1, 2.0))
        if rng.chance(0.08):
            a.dormant = True
    if rng.chance(0.25 if not premium else 0.6):
        a = op.account(c, "CA_IND", "USD", "CURRENT", _opened(rng, c), name="Dollar hesabı")
        a.opening = money(rng.uniform(30, 3000) * max(inc / 1000, 0.3))
        if rng.chance(0.1):
            a.dormant = True
    if rng.chance(0.04 if not premium else 0.2):
        a = op.account(c, "CA_IND", "EUR", "CURRENT", _opened(rng, c), name="Avro hesabı")
        a.opening = money(rng.uniform(50, 2500) * max(inc / 1000, 0.3))
    if rng.chance(0.20 if not premium else 0.45):
        a = op.account(c, "SAV_FLEX", "AZN", "SAVINGS", _opened(rng, c))
        a.opening = money(inc * rng.uniform(0.5, 8))
        op.interest_rate(a, "DEPOSIT")
    if rng.chance(0.16 if not premium else 0.4):
        _term_deposit(ctx, op, c, "TD_CLASSIC", inc)
    if rng.chance(0.16 if not premium else 0.3) and c.employment in ("EMPLOYED", "SELF_EMPLOYED"):
        plat = premium and rng.chance(0.35)
        prod = "CC_PLATINUM" if plat else "CC_CLASSIC"
        opened = _opened(rng, c, 1500)
        a = op.account(c, prod, "AZN", "CARD", opened, name="Kredit kartı hesabı")
        limit = money(min(max(inc * rng.uniform(1, 3), 300 if not plat else 3000), 10000 if not plat else 30000) // 100 * 100)
        a.credit_line = ctx.db.add("card_credit_line", at(opened, 11), account_id=a.id, credit_limit=limit, annual_rate=ctx.rate_for(prod, "AZN", "CREDIT_CARD", date(2025, 6, 1))["annual_rate"],
                                   billing_day=rng.randint(1, 28), grace_period_days=50, min_payment_percent=Decimal("5.00"),
                                   effective_from=opened, status="ACTIVE")
        a.limit = limit
        a.rate = a.credit_line["annual_rate"]
        op.interest_rate(a, "CREDIT_CARD")
        a.opening = -money(float(limit) * rng.uniform(0, 0.5)) if opened < START else ZERO
        op.card_lifecycle(a, c.party, prod, opened, embossed_name(c), kind="CREDIT")
        c.credit_card = a
        if c.spouse and rng.chance(0.25):
            op.card(a, c.spouse.party, prod, rng.date_between(max(opened, date(2025, 1, 1)), END), kind="CREDIT", primary=False,
                    embossed=embossed_name(c.spouse))


def _term_deposit(ctx: Ctx, op: Opener, c: Cust, product: str, base: float) -> None:
    rng = ctx.rng
    term = rng.choice((3, 6, 12, 12, 18, 24, 36) if product == "TD_CLASSIC" else (1, 3, 6, 12, 24))
    ccy = rng.weighted({"AZN": 70, "USD": 25, "EUR": 5})
    if not any(a.ccy == ccy and a.kind in ("CURRENT", "CARD") for a in c.accounts):
        ccy = "AZN"
    earliest = max(add_months(START, -term), c.since)
    opened = rng.date_between(earliest, days(END, -5))
    if product == "TD_CLASSIC":
        principal = money(max(base * rng.uniform(1.5, 20), 500))
    else:
        principal = money(max(base * rng.uniform(0.5, 3), 10000))
    if ccy != "AZN":
        principal = money(principal / Decimal("1.8"))
    a = op.account(c, product, ccy, "TERM_DEPOSIT", opened, name=f"{term} aylıq əmanət")
    payout = next((x for x in c.accounts if x.ccy == ccy and x.kind in ("CURRENT", "CARD") and x is not a and not x.credit_line), None)
    freq = rng.weighted({"MONTHLY": 40, "QUARTERLY": 10, "AT_MATURITY": 50}) if payout else "AT_MATURITY"
    a.term = ctx.db.add("term_deposit_term", at(opened, 10), account_id=a.id, payout_account_id=payout.id if payout else None,
                        term_months=term, start_date=opened, maturity_date=add_months(opened, term), interest_payment_frequency=freq,
                        auto_rollover=rng.chance(0.3) or payout is None, allows_top_up=rng.chance(0.4), allows_partial_withdrawal=False,
                        early_withdrawal_rate=rate(0.01), _payout=payout, _principal=principal)
    op.interest_rate(a, "DEPOSIT", term, principal if ccy == "AZN" else None)
    if a.rate == 0:
        a.rate = Decimal("0.0100")
    a.opening = principal if opened < START else ZERO


def _business_accounts(ctx: Ctx, op: Opener, c: Cust) -> None:
    rng, turnover = ctx.rng, float(c.income)
    product = "CA_BIZ" if c.kind == "LE" else "CA_IE"
    main = op.account(c, product, "AZN", "CURRENT", c.since, name="Əsas hesablaşma hesabı")
    main.opening = money(turnover * rng.uniform(0.3, 1.0))
    c.main = main
    if rng.chance(0.5):
        holder = c.officers[0][0] if c.officers else c.party
        op.card_lifecycle(main, holder, "DC_BIZ", days(c.since, rng.randint(0, 60)), embossed_name(c))
    if rng.chance(0.9 if c.segment == "CORPORATE" else 0.35):
        a = op.account(c, product, "USD", "CURRENT", _opened(rng, c, 400), name="Valyuta hesabı (USD)")
        a.opening = money(turnover * rng.uniform(0.05, 0.4) / 1.7)
    if rng.chance(0.5 if c.segment == "CORPORATE" else 0.1):
        a = op.account(c, product, "EUR", "CURRENT", _opened(rng, c, 400), name="Valyuta hesabı (EUR)")
        a.opening = money(turnover * rng.uniform(0.03, 0.2) / 2.0)
    if c.kind == "LE" and rng.chance(0.2):
        _term_deposit(ctx, op, c, "TD_BIZ", turnover)
    if rng.chance(0.15):
        opened = max(main.row["opened_date"], date(2024, 1, 1)) if main.row["opened_date"] < date(2026, 6, 1) else main.row["opened_date"]
        opened = min(opened, END)
        limit = money(min(max(turnover * rng.uniform(0.05, 0.15), 1000), 200000) // 100 * 100)
        main.overdraft = ctx.db.add("overdraft_facility", at(opened, 12), account_id=main.id, limit_amount=limit,
                                    annual_rate=rate(0.20), effective_from=opened, status="ACTIVE")
        main.limit = limit
    if rng.chance(0.4):
        db = ctx.db
        opened = main.row["opened_date"]
        db.add("account_limit", at(opened, 12), account_id=main.id, channel_id=ctx.channel["IB"]["channel_id"], limit_type="DAILY_DEBIT",
               limit_amount=money(min(turnover / 4, 500000) // 1000 * 1000 + 1000), effective_from=opened)
        db.add("account_limit", at(opened, 12), account_id=main.id, channel_id=None, limit_type="MONTHLY_DEBIT",
               limit_amount=money(min(turnover * 3, 5000000) // 1000 * 1000 + 1000), effective_from=opened)


def _closed_customers(ctx: Ctx, op: Opener, customers: list[Cust]) -> None:
    """Old accounts closed before 2026; a handful of customers left the bank altogether."""
    rng, db = ctx.rng, ctx.db
    for c in customers:
        if c.since < date(2024, 1, 1) and rng.chance(0.06):
            opened = days(c.since, rng.randint(0, 200))
            closed = rng.date_between(days(opened, 60), date(2025, 12, 20))
            if closed > opened:
                op.account(c, "CA_IND" if c.kind == "IND" else ("CA_BIZ" if c.kind == "LE" else "CA_IE"), rng.pick(("AZN", "USD")),
                           "CURRENT", opened, closed=closed)
    leavers = [c for c in customers if c.kind == "IND" and c.since < date(2023, 1, 1)]
    for c in rng.sample(leavers, 6):
        when = rng.date_between(date(2025, 2, 1), date(2025, 12, 15))
        deceased = c is leavers[0]
        for a in list(c.accounts):
            a.row["status"], a.row["closed_date"] = "CLOSED", when
            ctx.db.add("account_status_history", at(when, 15), account_id=a.id, from_status="ACTIVE", to_status="CLOSED",
                       changed_at=at(when, 15), reason_code="DECEASED" if deceased else "CUSTOMER_REQUEST")
            for card in a.cards:
                if card["status"] in ("ACTIVE", "ISSUED") and card["_from"] <= when:
                    op.end_card(card, when, "CLOSED", "ACCOUNT_CLOSED")
                elif card["_from"] > when:
                    card["_from"] = card["_to"] = when
            if a.credit_line:
                a.credit_line["status"] = "CLOSED"
            op.bank.accounts.remove(a)
            op.bank.by_iban.pop(a.iban, None)
            op.bank.closed.append(a)
        c.accounts = []
        c.customer["status"], c.customer["closed_date"] = "CLOSED", when
        new_status = "DECEASED" if deceased else "INACTIVE"
        db.add("party_status_history", at(when, 15), party_id=c.party_id, from_status="ACTIVE", to_status=new_status, changed_at=at(when, 15),
               reason_code="DEATH_CERTIFICATE" if deceased else "RELATIONSHIP_ENDED")
        c.party["status"] = new_status
        c.closed = True


def _joint_and_signatories(ctx: Ctx, op: Opener, customers: list[Cust]) -> None:
    rng, db = ctx.rng, ctx.db
    for c in customers:
        if c.closed:
            continue
        if c.kind == "IND" and c.spouse and not c.spouse.closed:
            for a in c.accounts:
                if a.kind == "CURRENT" and rng.chance(0.35):
                    a.row["is_joint"] = True
                    frm = max(a.row["opened_date"], c.spouse.since)
                    db.add("account_holder", at(frm, 12), account_id=a.id, party_id=c.spouse.party_id, holder_role="JOINT_OWNER",
                           signing_rule="SOLE", effective_from=frm)
        if c.kind == "IND" and rng.chance(0.01) and c.accounts:
            other = rng.pick([x for x in customers if x.kind == "IND" and x is not c])
            a = c.accounts[0]
            frm = max(a.row["opened_date"], date(2025, 1, 1))
            db.add("account_holder", at(frm, 12), account_id=a.id, party_id=other.party_id, holder_role="POWER_OF_ATTORNEY",
                   signing_rule="SOLE", power_of_attorney_number=f"VK-{frm.year}-{rng.digits(5)}", effective_from=frm,
                   effective_to=add_months(frm, 12))
        if c.kind == "LE":
            for a in c.accounts:
                if a.kind != "CURRENT":
                    continue
                rule = "ANY_TWO" if c.segment == "CORPORATE" else "SOLE"
                for party, role in c.officers:
                    db.add("account_holder", at(a.row["opened_date"], 12), account_id=a.id, party_id=party["party_id"],
                           holder_role="AUTHORIZED_SIGNATORY", signing_rule=rule, effective_from=a.row["opened_date"])


def _beneficiaries(ctx: Ctx, bank: Bank, customers: list[Cust]) -> None:
    """Saved payees. Some point at accounts of our own customers, which makes those payments internal."""
    rng, db = ctx.rng, ctx.db
    active = [c for c in customers if c.accounts]
    individuals = [c for c in active if c.kind == "IND"]
    businesses = [c for c in active if c.kind != "IND"]
    treasury = ("Dövlət Xəzinədarlıq Agentliyi", "1401555071")

    def ext_iban() -> tuple[dict, str]:
        bank_row = rng.pick(ctx.banks)
        code = "".join(ch for ch in bank_row["bic"][:4])
        return bank_row, iban(code, rng.digits(20))

    def add(c: Cust, name, iban_=None, bank_row=None, account_number=None, tax_id=None, alias=None, active=True, kind="EXT", target=None):
        row = db.add("beneficiary", at(max(c.since, date(2020, 1, 1)), 13), customer_id=c.customer["customer_id"],
                     bank_directory_id=bank_row["bank_directory_id"] if bank_row else None, beneficiary_name=name, iban=iban_,
                     account_number=account_number, tax_id=tax_id, alias=alias, is_active=active)
        row["_kind"], row["_target"], row["_bank"] = kind, target, bank_row
        c.beneficiaries.append(row)
        return row

    for c in active:
        if c.kind == "IND":
            for _ in range(rng.randint(0, 3)):
                if rng.chance(0.35):
                    other = rng.pick(individuals)
                    if other is c:
                        continue
                    target = other.main
                    add(c, other.name, target.iban, ctx.own_bank, alias=rng.pick(("Qardaş", "Bacı", "Dost", "Ana", "Ata", None)),
                        kind="INTERNAL", target=target)
                else:
                    b, ib = ext_iban()
                    add(c, f"{rng.pick(data.SURNAMES)} {rng.pick(data.MALE + data.FEMALE)}", ib, b, alias=rng.pick(("Ev sahibi", "Dost", None)))
            if rng.chance(0.6):
                for util in rng.sample(("Bakı Su Xidməti", "Şəhər Qaz Təchizatı", "Elektrik Şəbəkəsi", "Mobil Operator"), rng.randint(1, 3)):
                    b, ib = ext_iban()
                    add(c, util, ib, b, tax_id=UTILITY_VOEN[util], alias="Kommunal", kind="UTILITY")
            if rng.chance(0.03):
                add(c, "Köhnə əmanət hesabı", iban("ATBA", rng.digits(20)), ctx.banks_inactive, active=False)
        else:
            for _ in range(rng.randint(3, 8)):
                if rng.chance(0.3) and len(businesses) > 1:
                    other = rng.pick(businesses)
                    if other is c:
                        continue
                    add(c, other.name, other.main.iban, ctx.own_bank, tax_id=other.org["voen"], kind="INTERNAL", target=other.main)
                else:
                    b, ib = ext_iban()
                    root = rng.pick(data.COMPANY_ROOTS)
                    trade = rng.pick(data.COMPANY_TRADES)[0]
                    add(c, f'"{root} {trade}" MMC', ib, b, tax_id=rng.digits(9) + "1", kind="SUPPLIER")
            add(c, treasury[0], iban("CTRE", "00000000000000000944"), ctx.banks[0], tax_id=treasury[1], kind="TREASURY")
            if any(a.ccy != "AZN" for a in c.accounts):
                for _ in range(rng.randint(1, 2)):
                    fb = rng.pick(ctx.foreign_banks)
                    cc = next(code for code, row in ctx.country.items() if row["country_id"] == fb["country_id"])
                    name = f"{rng.pick(('Global', 'Euro', 'Atlas', 'Delta', 'Prime', 'Orient'))} {rng.pick(('Trading', 'Supply', 'Logistics', 'Industries'))} {rng.pick(('Ltd', 'GmbH', 'LLC', 'A.Ş.'))}"
                    if cc in ("DE", "GB", "IT", "TR", "GE", "AE"):
                        add(c, name, iban(fb["bic"][:4], rng.digits(14), cc), fb, kind="FOREIGN")
                    else:
                        add(c, name, None, fb, account_number=rng.digits(12), kind="FOREIGN")


def _standing_orders(ctx: Ctx, customers: list[Cust]) -> None:
    rng, db = ctx.rng, ctx.db
    ctx.standing_orders = []
    for c in customers:
        if not c.accounts or not c.beneficiaries:
            continue
        if rng.chance(0.12 if c.kind == "IND" else 0.2):
            ben = rng.pick([b for b in c.beneficiaries if b["is_active"] and b["_kind"] not in ("FOREIGN", "TREASURY")] or [None])
            if not ben:
                continue
            start = rng.date_between(max(c.since, date(2024, 6, 1)), date(2026, 10, 1))
            amount = money(max(float(c.income) * rng.uniform(0.05, 0.25), 20) // 5 * 5)
            status = rng.weighted({"ACTIVE": 80, "PAUSED": 5, "CANCELLED": 8, "COMPLETED": 7})
            end = None
            if status == "COMPLETED":
                end = rng.date_between(max(start, START), days(END, -10))
            elif status != "ACTIVE" or rng.chance(0.3):
                end = add_months(start, rng.choice((6, 12, 24)))
                if status == "ACTIVE" and end <= END:
                    end = add_months(end, 12)
            freq = rng.weighted({"MONTHLY": 85, "QUARTERLY": 10, "WEEKLY": 5})
            day = rng.randint(1, 28) if freq != "WEEKLY" else rng.randint(1, 5)
            so = db.add("standing_order", at(start, 10), debit_account_id=c.main.id, beneficiary_id=ben["beneficiary_id"], amount=amount,
                        frequency=freq, execution_day=day, start_date=start, end_date=end, next_execution_date=None,
                        purpose=rng.pick(("Kirayə haqqı", "Ailəyə yardım", "Kommunal ödəniş", "Kredit üzrə ödəniş (başqa bank)", "Ofis icarəsi")),
                        status=status)
            so["_cust"], so["_ben"] = c, ben
            ctx.standing_orders.append(so)


def _merchants(ctx: Ctx) -> None:
    rng, db = ctx.rng, ctx.db
    ctx.merchants = {"domestic": [], "foreign": [], "online": []}
    acquirers = ["DEMO"] + [b["bic"][:4] for b in ctx.banks[:6]]
    codes = iter(range(100000000000001, 999999999999999, 7919))
    foreign_cities = {"TR": ("İstanbul", "Antalya", "Ankara"), "GE": ("Tbilisi", "Batumi"), "AE": ("Dubai",), "DE": ("Berlin", "München"),
                      "RU": ("Moskva",), "GB": ("London",), "IT": ("Roma", "Milan"), "FR": ("Paris",)}
    for mcc, desc, risky, stems in data.MCCS:
        if not stems:
            continue
        n = 3 if risky else rng.randint(6, 14)
        for _ in range(n):
            foreign = risky or rng.chance(0.15)
            if foreign:
                cc = rng.pick(tuple(foreign_cities))
                city = rng.pick(foreign_cities[cc])
                name = f"{translit(rng.pick(stems))} {city}" if rng.chance(0.5) else f"{rng.pick(('Grand', 'Blue', 'Royal', 'City', 'Sun'))} {translit(rng.pick(stems))}"
                acquirer = f"F{cc}{rng.randint(100, 999)}"
            else:
                cc = "AZ"
                city = rng.weighted({c: w for c, w, _ in data.CITIES})
                name = f"{rng.pick(data.COMPANY_ROOTS)} {rng.pick(stems)}"
                acquirer = rng.pick(acquirers)
            m = db.add("merchant", at(date(2019, 1, 1), 10), mcc_id=ctx.mcc[mcc]["mcc_id"], country_id=ctx.country[cc]["country_id"],
                       acquirer_id=acquirer, merchant_code=str(next(codes)), name=name, city=city)
            m["_mcc"], m["_cc"] = mcc, cc
            online = mcc in ("5968", "5815", "4511", "7011") or (mcc in ("5732", "5651", "5999") and rng.chance(0.3))
            if online:
                ctx.merchants["online"].append(m)
            ctx.merchants["foreign" if foreign else "domestic"].append(m)
