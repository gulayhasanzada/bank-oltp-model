"""Reference (ref) and organisation (org) data: currencies, rates, products, branches, staff, channels, ATMs."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.core import END, Db, Rng, at, days, money, rate


class Ctx:
    """Shared lookups built while seeding; later stages read what earlier stages created."""

    def __init__(self, db: Db, rng: Rng):
        self.db, self.rng = db, rng
        self.currency: dict[str, dict] = {}
        self.country: dict[str, dict] = {}
        self.holidays: set[date] = set()
        self.fx: dict[str, dict[date, Decimal]] = {}  # AZN per 1 unit, every calendar day
        self.fx_rows: dict[tuple[str, str, date], dict] = {}
        self.banks: list[dict] = []  # domestic, other than own bank
        self.foreign_banks: list[dict] = []
        self.own_bank: dict = {}
        self.eac: dict[str, dict] = {}
        self.doc_type: dict[str, dict] = {}
        self.product: dict[str, dict] = {}
        self.product_rates: dict[str, list[dict]] = {}
        self.product_fees: dict[tuple[str, str], dict] = {}
        self.fee_type: dict[str, dict] = {}
        self.ttype: dict[str, dict] = {}
        self.collateral_type: dict[str, dict] = {}
        self.mcc: dict[str, dict] = {}
        self.segment: dict[str, dict] = {}
        self.branches: list[dict] = []
        self.branch_by_city: dict[str, list[dict]] = {}
        self.head_office: dict = {}
        self.corporate_division: dict = {}
        self.staff: dict[str, list[dict]] = {}  # role -> employees
        self.channel: dict[str, dict] = {}
        self.atms: list[dict] = []

    # ---- calendar and FX -------------------------------------------------
    def is_workday(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def next_workday(self, d: date) -> date:
        while not self.is_workday(d):
            d = days(d, 1)
        return d

    def fx_rate(self, ccy: str, d: date) -> Decimal:
        """AZN per one unit of `ccy` (official rate, carried over weekends and holidays)."""
        return Decimal(1) if ccy == "AZN" else self.fx[ccy][min(max(d, FX_FIRST), END)]

    def to_azn(self, amount: Decimal, ccy: str, d: date) -> Decimal:
        return money(amount * self.fx_rate(ccy, d))

    def convert(self, amount: Decimal, src: str, dst: str, d: date) -> Decimal:
        if src == dst:
            return money(amount)
        return money(amount * self.fx_rate(src, d) / self.fx_rate(dst, d))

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


FX_FIRST = date(2025, 12, 1)


def build(ctx: Ctx) -> None:
    _currencies_countries(ctx)
    _holidays(ctx)
    _exchange_rates(ctx)
    _banks(ctx)
    _activities_documents(ctx)
    _products(ctx)
    _transaction_types(ctx)
    _org(ctx)


def _currencies_countries(ctx: Ctx) -> None:
    db, t0 = ctx.db, at(date(2015, 1, 1), 9)
    for code, num, name, minor in data.CURRENCIES:
        ctx.currency[code] = db.add("currency", t0, currency_code=code, numeric_code=num, name=name, minor_units=minor)
    for a2, a3, name, risky in data.COUNTRIES:
        ctx.country[a2] = db.add("country", t0, country_code=a2, alpha3_code=a3, name=name, is_high_risk=risky)


def _holidays(ctx: Ctx) -> None:
    az = ctx.country["AZ"]["country_id"]
    for d, name, kind in data.HOLIDAYS_2026:
        day = date.fromisoformat(d)
        ctx.holidays.add(day)
        ctx.db.add("holiday", at(date(2025, 12, 20), 10), country_id=az, holiday_date=day, name=name, holiday_type=kind)


def _exchange_rates(ctx: Ctx) -> None:
    db, rng = ctx.db, ctx.rng
    azn = ctx.currency["AZN"]["currency_id"]
    level = {c: Decimal(str(v)) for c, (_, v) in data.FX_START.items()}
    nominal = {c: n for c, (n, _) in data.FX_START.items()}
    current = {c: level[c] / nominal[c] for c in level}
    d = FX_FIRST
    while d <= END:
        if ctx.is_workday(d):
            for ccy in level:
                if ccy != "USD":  # AZN is de facto pegged to USD
                    level[ccy] = (level[ccy] * Decimal(str(1 + rng.gauss(0, 0.0035)))).quantize(Decimal("0.0001"))
                official = level[ccy]
                current[ccy] = official / nominal[ccy]
                cid = ctx.currency[ccy]["currency_id"]
                valid = at(d, 9, 30)
                ctx.fx_rows[(ccy, "OFFICIAL_CBAR", d)] = db.add(
                    "exchange_rate", valid, base_currency_id=cid, quote_currency_id=azn, rate_type="OFFICIAL_CBAR",
                    rate_date=d, valid_from=valid, nominal=nominal[ccy], rate=rate(official, 8))
                if ccy in ("USD", "EUR", "RUB"):
                    for kind, spread in (("NONCASH_BUY", -0.003), ("NONCASH_SELL", 0.003), ("CASH_BUY", -0.006), ("CASH_SELL", 0.006)):
                        ctx.fx_rows[(ccy, kind, d)] = db.add(
                            "exchange_rate", valid, base_currency_id=cid, quote_currency_id=azn, rate_type=kind, rate_date=d,
                            valid_from=at(d, 9, 45), nominal=nominal[ccy], rate=rate(official * Decimal(str(1 + spread)), 8))
        for ccy in level:
            ctx.fx.setdefault(ccy, {})[d] = current[ccy]
        d = days(d, 1)


def latest_fx_row(ctx: Ctx, ccy: str, kind: str, d: date) -> dict | None:
    for back in range(10):
        row = ctx.fx_rows.get((ccy, kind, days(d, -back)))
        if row:
            return row
    return None


def _banks(ctx: Ctx) -> None:
    db, rng = ctx.db, ctx.rng
    t0 = at(date(2015, 1, 1), 9)
    az = ctx.country["AZ"]["country_id"]
    ob = data.OWN_BANK
    ctx.own_bank = db.add("bank_directory", t0, country_id=az, bic=ob["bic"], cbar_bank_code=ob["cbar"], name=ob["name"],
                          voen="9900000001", correspondent_account="AZ00NABZ01350100000000000001")
    used_bic = {ob["bic"]}
    for i, name in enumerate(data.DOMESTIC_BANKS):
        letters = "".join(ch for ch in name.upper() if "A" <= ch <= "Z")[:4].ljust(4, "X")
        bic = f"{letters}AZ2{i % 10}"
        while bic in used_bic:
            bic = bic[:-1] + str((int(bic[-1]) + 1) % 10)
        used_bic.add(bic)
        ctx.banks.append(db.add(
            "bank_directory", t0, country_id=az, bic=bic, cbar_bank_code=f"50{1000 + i * 37:04d}", name=name,
            voen=f"{1700000000 + i * 1234567:010d}", correspondent_account=f"AZ{rng.randint(10, 99)}NABZ0135010000000000{i:04d}"))
    for i, (cc, name) in enumerate(data.FOREIGN_BANKS):
        letters = "".join(ch for ch in name.upper() if "A" <= ch <= "Z")[:4]
        ctx.foreign_banks.append(db.add("bank_directory", t0, country_id=ctx.country[cc]["country_id"],
                                        bic=f"{letters}{cc}2{chr(65 + i)}XXX", name=name))
    # An inactive (licence revoked) domestic bank: still referenced by old beneficiaries.
    ctx.banks_inactive = db.add("bank_directory", t0, country_id=az, bic="ATBAAZ22", cbar_bank_code="509001",
                                name="Atrabank ASC (lisenziyası ləğv edilib)", is_active=False)


def _activities_documents(ctx: Ctx) -> None:
    db, t0 = ctx.db, at(date(2015, 1, 1), 9)
    for code, name, level, parent in data.ECONOMIC_ACTIVITIES:
        ctx.eac[code] = db.add("economic_activity_code", t0, code=code, name=name, level=level,
                               parent_economic_activity_code_id=ctx.eac[parent]["economic_activity_code_id"] if parent else None)
    for code, name, applies, expiry in data.DOCUMENT_TYPES:
        ctx.doc_type[code] = db.add("document_type", t0, code=code, name=name, applies_to=applies, requires_expiry=expiry)
    for code, name, haircut, reg in data.COLLATERAL_TYPES:
        ctx.collateral_type[code] = db.add("collateral_type", t0, code=code, name=name, default_haircut_percent=Decimal(haircut),
                                           requires_registration=reg)
    for mcc, desc, risky, _ in data.MCCS:
        ctx.mcc[mcc] = db.add("mcc", t0, mcc_code=mcc, description=desc, is_high_risk=risky)


def _products(ctx: Ctx) -> None:
    db = ctx.db
    cats = {}
    for code, name, line in data.PRODUCT_CATEGORIES:
        cats[code] = db.add("product_category", at(date(2015, 1, 1), 9), code=code, name=name, product_line=line)
    for code, name, cat, ctype, tmin, tmax, amin, amax, launch, withdrawn, status in data.PRODUCTS:
        ctx.product[code] = db.add(
            "product", at(date.fromisoformat(launch), 9), product_category_id=cats[cat]["product_category_id"], product_code=code,
            name=name, customer_type=ctype, min_term_months=tmin, max_term_months=tmax,
            min_amount=money(amin) if amin is not None else None, max_amount=money(amax) if amax is not None else None,
            launch_date=date.fromisoformat(launch), withdrawal_date=date.fromisoformat(withdrawn) if withdrawn else None, status=status)
        ctx.product[code]["_line"] = data_line(cat)

    def add_rate(product, ccy, kind, annual, frm="2025-01-01", to=None, terms=(None, None), amounts=(None, None)):
        row = db.add("product_interest_rate", at(date.fromisoformat(frm), 9), product_id=ctx.product[product]["product_id"],
                     currency_id=ctx.currency[ccy]["currency_id"], rate_kind=kind, term_from_months=terms[0], term_to_months=terms[1],
                     amount_from=money(amounts[0]) if amounts[0] is not None else None,
                     amount_to=money(amounts[1]) if amounts[1] is not None else None, annual_rate=rate(annual),
                     effective_from=date.fromisoformat(frm), effective_to=date.fromisoformat(to) if to else None)
        ctx.product_rates.setdefault(product, []).append(row)

    add_rate("SAV_FLEX", "AZN", "DEPOSIT", 0.03)
    add_rate("SAV_FLEX", "USD", "DEPOSIT", 0.005)
    # Term deposit grid; the 2025 grid was replaced on 1 Jan 2026 (history kept).
    for (lo, hi), r25, r26 in (((3, 5), 0.065, 0.06), ((6, 11), 0.085, 0.08), ((12, 17), 0.105, 0.10), ((18, 36), 0.11, 0.105)):
        add_rate("TD_CLASSIC", "AZN", "DEPOSIT", r25, "2025-01-01", "2025-12-31", (lo, hi))
        add_rate("TD_CLASSIC", "AZN", "DEPOSIT", r26, "2026-01-01", None, (lo, hi))
    for (lo, hi), r in (((3, 11), 0.005), ((12, 36), 0.015)):
        add_rate("TD_CLASSIC", "USD", "DEPOSIT", r, terms=(lo, hi))
        add_rate("TD_CLASSIC", "EUR", "DEPOSIT", r / 2, terms=(lo, hi))
    for (lo, hi), r in (((1, 5), 0.05), ((6, 11), 0.075), ((12, 24), 0.09)):
        add_rate("TD_BIZ", "AZN", "DEPOSIT", r, terms=(lo, hi))
    add_rate("TD_BIZ", "USD", "DEPOSIT", 0.01, terms=(1, 24))
    add_rate("CC_CLASSIC", "AZN", "CREDIT_CARD", 0.28)
    add_rate("CC_PLATINUM", "AZN", "CREDIT_CARD", 0.24)
    for (lo, hi), r in (((300, 4999.99), 0.24), ((5000, 19999.99), 0.21), ((20000, 50000), 0.18)):
        add_rate("CL_CASH", "AZN", "LENDING", r, amounts=(lo, hi))
    add_rate("CL_EXPRESS", "AZN", "LENDING", 0.29, "2017-01-01", "2025-06-30")
    add_rate("MORT_STD", "AZN", "LENDING", 0.10)
    add_rate("MORT_STD", "USD", "LENDING", 0.075, "2015-01-01", "2023-12-31")
    add_rate("BL_SME", "AZN", "LENDING", 0.16)
    add_rate("BL_SME", "USD", "LENDING", 0.10)
    add_rate("BL_INVEST", "AZN", "LENDING", 0.14)
    add_rate("BL_INVEST", "USD", "LENDING", 0.09)
    add_rate("CRL_BIZ", "AZN", "LENDING", 0.15)
    add_rate("OVD_BIZ", "AZN", "OVERDRAFT", 0.20)
    for p in ("CL_CASH", "MORT_STD", "BL_SME", "BL_INVEST", "CRL_BIZ"):
        add_rate(p, "AZN", "PENALTY", 0.001)

    for code, name, cat in data.FEE_TYPES:
        ctx.fee_type[code] = db.add("fee_type", at(date(2015, 1, 1), 9), code=code, name=name, fee_category=cat)

    def add_fee(product, fee, method, freq, fixed=None, pct=None, lo=None, hi=None, ccy="AZN", frm="2025-01-01"):
        ctx.product_fees[(product, fee)] = db.add(
            "product_fee", at(date.fromisoformat(frm), 9), product_id=ctx.product[product]["product_id"],
            fee_type_id=ctx.fee_type[fee]["fee_type_id"], currency_id=ctx.currency[ccy]["currency_id"], calculation_method=method,
            fixed_amount=money(fixed) if fixed is not None else None, percent_rate=rate(pct) if pct is not None else None,
            min_amount=money(lo) if lo is not None else None, max_amount=money(hi) if hi is not None else None,
            frequency=freq, effective_from=date.fromisoformat(frm))

    add_fee("CA_BIZ", "ACC_MAINT", "FIXED", "MONTHLY", fixed=15)
    add_fee("CA_IE", "ACC_MAINT", "FIXED", "MONTHLY", fixed=5)
    add_fee("DC_GOLD", "CARD_MONTHLY", "FIXED", "MONTHLY", fixed=4)
    add_fee("DC_CLASSIC", "CARD_ANNUAL", "FIXED", "ANNUAL", fixed=10)
    add_fee("CC_CLASSIC", "CARD_ANNUAL", "FIXED", "ANNUAL", fixed=30)
    add_fee("CC_PLATINUM", "CARD_ANNUAL", "FIXED", "ANNUAL", fixed=150)
    for p in ("CA_IND", "CA_BIZ", "CA_IE"):
        add_fee(p, "SWIFT_FEE", "FIXED_PLUS_PERCENT", "PER_TRANSACTION", fixed=20, pct=0.0015, lo=25, hi=200)
    for p in ("CA_BIZ", "CA_IE"):
        add_fee(p, "DOMESTIC_FEE", "FIXED", "PER_TRANSACTION", fixed=1)
        add_fee(p, "CASH_OUT_FEE", "PERCENT", "PER_TRANSACTION", pct=0.005, lo=1)
    add_fee("CA_IND", "STATEMENT_FEE", "FIXED", "ONE_TIME", fixed=2)
    add_fee("CL_CASH", "LOAN_ISSUE_FEE", "PERCENT", "ONE_TIME", pct=0.01, lo=10)
    add_fee("MORT_STD", "LOAN_ISSUE_FEE", "PERCENT", "ONE_TIME", pct=0.005, lo=100, hi=1000)
    add_fee("BL_SME", "LOAN_ISSUE_FEE", "PERCENT", "ONE_TIME", pct=0.01, lo=50)

    for code, name, group in data.SEGMENTS:
        ctx.segment[code] = db.add("segment", at(date(2015, 1, 1), 9), segment_code=code, name=name, customer_group=group)


def data_line(cat: str) -> str:
    return {c: line for c, _, line in data.PRODUCT_CATEGORIES}[cat]


def fee_amount(ctx: Ctx, product: str, fee: str, base: Decimal | None = None) -> Decimal | None:
    pf = ctx.product_fees.get((product, fee))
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


def _transaction_types(ctx: Ctx) -> None:
    for code, name, direction, cat, rev in data.TRANSACTION_TYPES:
        ctx.ttype[code] = ctx.db.add("transaction_type", at(date(2015, 1, 1), 9), code=code, name=name, direction=direction,
                                     category=cat, is_reversible=rev)


def _org(ctx: Ctx) -> None:
    db, rng = ctx.db, ctx.rng
    by_code = {}
    for code, name, kind, city, district, parent in data.BRANCHES:
        opened = date(2010, 3, 1) if kind != "BRANCH" else rng.date_between(date(2010, 6, 1), date(2021, 12, 31))
        closed = date(2025, 9, 30) if code == "017" else None
        by_code[code] = db.add(
            "branch", at(opened, 9), parent_branch_id=by_code[parent]["branch_id"] if parent else None, branch_code=code, name=name,
            branch_type=kind, address=f"{rng.pick(data.STREETS)} {rng.randint(1, 180)}", city=city,
            phone=f"(012) 4{rng.digits(2)}-{rng.digits(2)}-{rng.digits(2)}" if city == "Bakı" else f"(02{rng.randint(0, 6)}) {rng.digits(3)}-{rng.digits(2)}-{rng.digits(2)}",
            opened_date=opened, closed_date=closed, status="CLOSED" if closed else "ACTIVE")
        by_code[code]["_city"] = city
    ctx.head_office, ctx.corporate_division = by_code["000"], by_code["100"]
    ctx.branches = [b for b in by_code.values() if b["branch_type"] == "BRANCH" and b["status"] == "ACTIVE"]
    for b in ctx.branches:
        ctx.branch_by_city.setdefault(b["_city"], []).append(b)

    emails, numbers = set(), iter(range(10001, 99999))

    def employee(branch, position, manager=None, role=None, status="ACTIVE"):
        male = rng.chance(0.55)
        first = rng.pick(data.MALE if male else data.FEMALE)
        last = rng.pick(data.SURNAMES) + ("" if male else "a")
        base = f"{translit(first[0])}.{translit(last)}".lower()
        email, n = f"{base}@{data.OWN_BANK['domain']}", 1
        while email in emails:
            n += 1
            email = f"{base}{n}@{data.OWN_BANK['domain']}"
        emails.add(email)
        hired = rng.date_between(max(branch["opened_date"], date(2012, 1, 1)), date(2026, 9, 30))
        terminated = rng.date_between(days(hired, 90), END) if status == "TERMINATED" and days(hired, 90) < END else None
        if status == "TERMINATED" and not terminated:
            status = "ACTIVE"
        row = db.add("employee", at(hired, 9), branch_id=branch["branch_id"], manager_employee_id=manager["employee_id"] if manager else None,
                     employee_number=f"E{next(numbers)}", first_name=first, last_name=last, position=position, email=email,
                     hired_date=hired, terminated_date=terminated, status=status)
        if role and status != "TERMINATED":
            ctx.staff.setdefault(role, []).append(row)
        return row

    ceo = employee(ctx.head_office, data.POSITIONS_HEAD[0], role="board")
    heads = {}
    for pos in data.POSITIONS_HEAD[1:]:
        role = "compliance_head" if "Komplayens" in pos else "risk_head" if "Risk" in pos else "head"
        heads[role] = employee(ctx.head_office, pos, ceo, role=role)
    for _ in range(5):
        employee(ctx.head_office, "Komplayens üzrə mütəxəssis", heads["compliance_head"], role="compliance")
    for _ in range(3):
        employee(ctx.head_office, "Kredit riski analitiki", heads["risk_head"], role="risk")
    div_head = employee(ctx.corporate_division, "Korporativ bankçılıq departamentinin direktoru", ceo, role="head")
    for _ in range(8):
        employee(ctx.corporate_division, "Korporativ müştərilərlə iş üzrə menecer", div_head, role="corporate_rm")
    for _ in range(3):
        employee(ctx.corporate_division, "Korporativ kredit mütəxəssisi", div_head, role="corporate_credit")
    for b in by_code.values():
        if b["branch_type"] != "BRANCH":
            continue
        boss = employee(b, "Filial müdiri", ceo, role=f"branch_head:{b['branch_code']}")
        for pos in data.POSITIONS_BRANCH:
            for _ in range(rng.randint(1, 2) if pos in ("Kassir", "Müştəri xidmətləri üzrə mütəxəssis", "Kredit mütəxəssisi") else 1):
                role = {"Kredit mütəxəssisi": "loan_officer", "Müştəri münasibətləri meneceri": "rm"}.get(pos, "branch_staff")
                st = rng.weighted({"ACTIVE": 90, "ON_LEAVE": 4, "TERMINATED": 6}) if b["status"] == "ACTIVE" else "TERMINATED"
                e = employee(b, pos, boss, role=role, status=st)
                e["_branch_code"] = b["branch_code"]

    for code, name, kind in data.CHANNELS:
        ctx.channel[code] = db.add("channel", at(date(2015, 1, 1), 9), channel_code=code, name=name, channel_type=kind,
                                   is_active=code != "USSD")

    tid = iter(range(1001, 9999))
    for b in ctx.branches:
        for _ in range(rng.randint(1, 3)):
            ctx.atms.append(_atm(ctx, b, b["_city"], next(tid)))
    for _ in range(14):
        city = rng.weighted({c: w for c, w, _ in data.CITIES})
        ctx.atms.append(_atm(ctx, None, city, next(tid)))


def _atm(ctx: Ctx, branch, city, n) -> dict:
    rng = ctx.rng
    installed = rng.date_between(date(2014, 1, 1), date(2026, 6, 30))
    status = rng.weighted({"ACTIVE": 88, "OUT_OF_SERVICE": 7, "DECOMMISSIONED": 5})
    return ctx.db.add("atm", at(installed, 10), branch_id=branch["branch_id"] if branch else None, terminal_id=f"DUB{n:05d}",
                      address=f"{rng.pick(data.STREETS)} {rng.randint(1, 200)}" + ("" if branch else ", ticarət mərkəzi"),
                      city=city, supports_cash_in=rng.chance(0.4), installed_date=installed, status=status)


_TR = str.maketrans({"ə": "a", "Ə": "A", "ü": "u", "Ü": "U", "ö": "o", "Ö": "O", "ğ": "g", "Ğ": "G", "ı": "i", "İ": "I",
                     "ş": "sh", "Ş": "Sh", "ç": "ch", "Ç": "Ch"})


def translit(s: str) -> str:
    return s.translate(_TR)

