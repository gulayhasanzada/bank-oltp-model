"""Lending: applications, bureau checks, loans with schedules and repayments, collateral, guarantees, covenants, facilities."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.bank import Acct, Bank
from bankmodel.seed.core import END, NOW, START, ZERO, add_months, at, days, money, rate
from bankmodel.seed.parties import Cust
from bankmodel.seed.reference import Ctx

VALUERS = ("Ekspert Qiymətləndirmə MMC", "Əmlak Audit Mərkəzi MMC", "Kapital Dəyər Konsaltinq MMC", "Ədalətli Qiymət MMC")


class Loan:
    def __init__(self, row: dict, cust: Cust, acct: Acct, schedule: list[dict]):
        self.row, self.cust, self.acct, self.schedule = row, cust, acct, schedule
        self.outstanding = row["principal_amount"]
        self.unpaid: list[dict] = []
        self.distress = False
        self.miss_from: date | None = None
        self.retry = False
        self.version = 1
        self.collateral_links: list[dict] = []
        self.guarantees: list[dict] = []

    @property
    def gl(self) -> str:
        return "1300" if self.cust.kind == "IND" else "1310"


class Lending:
    def __init__(self, ctx: Ctx, bank: Bank, sim, customers: list[Cust]):
        self.ctx, self.bank, self.sim, self.db, self.rng = ctx, bank, sim, ctx.db, ctx.rng
        self.customers = [c for c in customers if c.accounts]
        self.loans: list[Loan] = []
        self.seq = {"app": 0, "loan": 0, "fac": 0, "gm": 0, "zm": 0, "col": 0}

    def _next(self, key: str) -> int:
        self.seq[key] += 1
        return self.seq[key]

    # =============================================================================== portfolio
    def build(self) -> None:
        rng = self.rng
        inds = [c for c in self.customers if c.kind == "IND" and c.employment in ("EMPLOYED", "SELF_EMPLOYED", "RETIRED") and c.income >= 400]
        rng.shuffle(inds)
        consumer, rest = inds[:220], inds[220:]
        mortgage = [c for c in rest if c.income >= 1500][:30]
        for c in consumer:
            self._consumer(c)
        for c in mortgage:
            self._mortgage(c)
        for c in rng.sample([c for c in consumer if c.loans], 2):
            self._written_off(c)
        bizs = [c for c in self.customers if c.kind != "IND"]
        rng.shuffle(bizs)
        for c in bizs[:50]:
            self._business(c)
        corp = [c for c in bizs[50:] if c.kind == "LE" and c.segment in ("SME", "CORPORATE")][:15]
        for c in corp:
            self._facility(c)
        self._other_applications()
        self._schedule_events()

    def _officer(self, c: Cust) -> dict:
        if c.segment in ("SME", "CORPORATE"):
            return self.rng.pick(self.ctx.staff["corporate_credit"])
        pool = [e for e in self.ctx.staff.get("loan_officer", []) if e.get("_branch_code") == c.branch["branch_code"]]
        return self.rng.pick(pool or self.ctx.staff["loan_officer"])

    def _consumer(self, c: Cust) -> None:
        rng = self.rng
        term = rng.choice((6, 12, 12, 18, 24, 24, 36, 36, 48, 60))
        start = rng.date_between(max(add_months(START, -term + 1), c.since, date(2021, 1, 1)), days(END, -10))
        capacity = float(c.income) * rng.uniform(0.15, 0.35)
        r = 0.21
        principal = money(min(max(capacity * (1 - (1 + r / 12) ** -term) / (r / 12), 300), 50000) // 50 * 50)
        product = "CL_EXPRESS" if start < date(2025, 6, 30) and principal <= 5000 and term <= 24 and rng.chance(0.3) else "CL_CASH"
        pr = self.ctx.rate_for(product, "AZN", "LENDING", max(start, date(2025, 1, 1)) if product == "CL_CASH" else start, amount=principal)
        annual = pr["annual_rate"] if pr else rate(0.22)
        loan = self.make(c, product, "CONSUMER", "AZN", principal, term, annual, start, "ANNUITY", c.main,
                         purpose=rng.pick(("İstehlak məqsədləri", "Təmir işləri", "Təhsil haqqı", "Məişət texnikasının alınması", "Müalicə xərcləri")))
        loan.distress = c.distress
        if principal > 10000 and rng.chance(0.3):
            self._guarantee(loan, self._other_person(c))
        elif principal > 8000 and rng.chance(0.25):
            self._collateral(loan, "VEHICLE", c.party, principal * Decimal("1.4"))

    def _mortgage(self, c: Cust) -> None:
        rng = self.rng
        term = rng.choice((120, 180, 240, 300))
        start = rng.date_between(date(2016, 1, 1), days(END, -20))
        principal = money(min(max(float(c.income) * rng.uniform(40, 110), 20000), 300000) // 1000 * 1000)
        ccy = "USD" if start < date(2019, 1, 1) and rng.chance(0.3) and any(a.ccy == "USD" for a in c.accounts) else "AZN"
        settle = next((a for a in c.accounts if a.ccy == ccy and a.kind in ("CURRENT", "CARD") and not a.credit_line), c.main)
        if settle.ccy != ccy:
            ccy = "AZN"
            settle = c.main
        if ccy == "USD":
            principal = money(principal / Decimal("1.7") // 1000 * 1000)
        annual = rate(0.075) if ccy == "USD" else rate(rng.choice((0.08, 0.09, 0.10, 0.11)))
        loan = self.make(c, "MORT_STD", "MORTGAGE", ccy, principal, term, annual, start, "ANNUITY", settle,
                         purpose="Mənzilin alınması" if rng.chance(0.85) else "Fərdi yaşayış evinin tikintisi")
        loan.distress = c.distress and rng.chance(0.5)
        self._collateral(loan, "REAL_ESTATE_RES", c.party, principal / Decimal(str(rng.uniform(0.55, 0.8))))
        if c.spouse:
            self._guarantee(loan, c.spouse.party)

    def _business(self, c: Cust) -> None:
        rng = self.rng
        T = float(c.income)
        invest = c.kind == "LE" and c.segment == "CORPORATE" and rng.chance(0.5)
        product = "BL_INVEST" if invest else "BL_SME"
        term = rng.choice((24, 36, 48, 60, 84)) if invest else rng.choice((6, 12, 12, 18, 24, 36, 48, 60))
        start = rng.date_between(max(add_months(START, -term + 1), c.since, date(2020, 1, 1)), days(END, -15))
        usd = next((a for a in c.accounts if a.ccy == "USD" and a.kind == "CURRENT"), None)
        ccy = "USD" if usd and rng.chance(0.25) else "AZN"
        principal = money(min(max(T * rng.uniform(0.8, 4), 5000), 3_000_000 if invest else 1_000_000) // 1000 * 1000)
        if ccy == "USD":
            principal = money(principal / Decimal("1.7") // 1000 * 1000)
        method = "BULLET" if term <= 12 and rng.chance(0.3) else rng.weighted({"ANNUITY": 60, "DIFFERENTIATED": 40})
        pr = self.ctx.rate_for(product, ccy, "LENDING", max(start, date(2025, 1, 1)))
        annual = rate(float(pr["annual_rate"]) + rng.choice((-0.01, 0, 0, 0.01))) if pr else rate(0.16)
        loan = self.make(c, product, "BUSINESS", ccy, principal, term, annual, start, method, usd if ccy == "USD" else c.main,
                         purpose=rng.pick(("Dövriyyə vəsaitlərinin artırılması", "Avadanlıq alınması", "Nəqliyyat vasitələrinin alınması",
                                           "Anbar tikintisi", "İstehsalatın genişləndirilməsi")))
        loan.distress = c.distress or rng.chance(0.05)
        if rng.chance(0.7):
            kinds = ["REAL_ESTATE_COM", "VEHICLE", "EQUIPMENT", "GOODS_IN_TURNOVER", "LAND", "GOLD"]
            td = next((a for a in c.accounts if a.kind == "TERM_DEPOSIT" and a.ccy == ccy), None)
            if td:
                kinds.append("DEPOSIT")
            for kind in rng.sample(kinds, rng.randint(1, 2)):
                owner = c.officers[0][0] if kind == "REAL_ESTATE_COM" and c.officers and rng.chance(0.3) else c.party
                self._collateral(loan, kind, owner, principal * Decimal(str(rng.uniform(0.7, 1.6))), pledged=td if kind == "DEPOSIT" else None)
        if c.officers and rng.chance(0.4):
            self._guarantee(loan, c.officers[0][0])
        if c.kind == "LE":
            self._covenants(loan_id=loan.row["loan_id"], facility_id=None, start=start, financial=principal > 100000)

    def _other_person(self, c: Cust) -> dict:
        if c.spouse:
            return c.spouse.party
        others = [x for x in self.customers if x.kind == "IND" and x is not c]
        return self.rng.pick(others).party

    # =============================================================================== loan core
    def application(self, c: Cust, product: str, ccy: str, amount: Decimal, term: int, purpose: str, submitted: datetime, status: str,
                    approved: tuple | None = None, decision: datetime | None = None, rejection: str | None = None) -> dict:
        n = self._next("app")
        app = self.db.add("credit_application", submitted, customer_id=c.customer["customer_id"], product_id=self.ctx.product[product]["product_id"],
                          currency_id=self.ctx.currency[ccy]["currency_id"], branch_id=c.branch["branch_id"],
                          loan_officer_id=self._officer(c)["employee_id"] if status != "DRAFT" else None,
                          application_number=f"KM{submitted:%y}{n:06d}", requested_amount=money(amount), requested_term_months=term,
                          purpose=purpose, submitted_at=submitted, decision_at=decision,
                          approved_amount=money(approved[0]) if approved else None, approved_term_months=approved[1] if approved else None,
                          approved_rate=approved[2] if approved else None, rejection_reason=rejection, status=status)
        if status != "DRAFT":
            self._bureau(c, app, submitted, bad=status == "REJECTED")
        return app

    def _bureau(self, c: Cust, app: dict, moment: datetime, bad: bool = False) -> None:
        rng = self.rng
        result = rng.weighted({"SUCCESS": 85, "NO_HIT": 12, "ERROR": 3})
        score = (rng.randint(320, 560) if bad else rng.randint(560, 830)) if result == "SUCCESS" else None
        loans = rng.randint(0, 4) if result == "SUCCESS" else None
        debt = money(rng.uniform(0, float(c.income) * 12)) if loans else (ZERO if result == "SUCCESS" else None)
        dpd = (rng.choice((0, 0, 0, 5, 15, 35, 95)) if bad else rng.choice((0, 0, 0, 0, 3))) if result == "SUCCESS" else None
        self.db.add("credit_bureau_check", moment + timedelta(minutes=rng.randint(5, 120)), party_id=c.party_id,
                    credit_application_id=app["credit_application_id"], requested_at=moment + timedelta(minutes=rng.randint(5, 120)),
                    bureau_reference=f"AKB{rng.digits(10)}" if result != "ERROR" else None, credit_score=score, total_outstanding_debt=debt,
                    active_loan_count=loans, max_days_past_due=dpd, result=result,
                    report={"bureau": "Azərbaycan Kredit Bürosu", "score_band": None if score is None else ("A" if score > 750 else "B" if score > 650 else "C" if score > 550 else "D"),
                            "inquiries_last_6m": rng.randint(0, 6), "closed_loans": rng.randint(0, 8)} if result == "SUCCESS" else
                    ({"error": "TIMEOUT"} if result == "ERROR" else {"message": "Kredit tarixçəsi tapılmadı"}))

    def make(self, c: Cust, product: str, ltype: str, ccy: str, principal: Decimal, term: int, annual: Decimal, start: date, method: str,
             settle: Acct, purpose: str, facility: dict | None = None) -> Loan:
        rng, db = self.rng, self.db
        contract = days(start, -rng.randint(0, 3))
        app = None
        if facility is None:
            submitted = at(days(contract, -rng.randint(3, 20)), rng.randint(9, 17), rng.randint(0, 59))
            app = self.application(c, product, ccy, principal * Decimal(str(rng.choice((1, 1, 1.1, 1.25)))), term, purpose, submitted,
                                   "CONTRACTED", approved=(principal, term, annual), decision=submitted + timedelta(days=rng.randint(1, 3)))
        payment_day = min(max(start.day, 1), 28)
        maturity = add_months(start, term, payment_day)
        n = self._next("loan")
        row = db.add("loan", at(contract, 12), customer_id=c.customer["customer_id"], product_id=self.ctx.product[product]["product_id"],
                     currency_id=self.ctx.currency[ccy]["currency_id"], credit_application_id=app["credit_application_id"] if app else None,
                     credit_facility_id=facility["credit_facility_id"] if facility else None, settlement_account_id=settle.id,
                     branch_id=c.branch["branch_id"], loan_number=f"KR{contract:%y}{n:06d}", loan_type=ltype, principal_amount=money(principal),
                     annual_rate=annual, rate_type="FLOATING" if ltype == "BUSINESS" and rng.chance(0.1) else "FIXED", term_months=term,
                     contract_date=contract, start_date=start, maturity_date=maturity, repayment_method=method, payment_day=payment_day,
                     penalty_daily_rate=rate(0.001 if ltype != "MORTGAGE" else 0.0005),
                     penalty_base="OVERDUE_PRINCIPAL_AND_INTEREST" if ltype != "MORTGAGE" else "OVERDUE_PRINCIPAL",
                     outstanding_principal=money(principal), days_past_due=0, status="APPROVED")
        sched = self._schedule(row, principal, annual, term, start, method, payment_day, version=1)
        loan = Loan(row, c, settle, sched)
        self._history(row, None, "APPROVED", at(contract, 12))
        db.add("loan_disbursement", at(start, 11), loan_id=row["loan_id"], target_account_id=settle.id, disbursement_date=start,
               amount=money(principal), status="COMPLETED" if start < START else "PENDING")
        loan.disbursement = db.rows["loan_disbursement"][-1]
        if start < START:
            self._history(row, "APPROVED", "ACTIVE", at(start, 11))
            row["status"] = "ACTIVE"
            for s in sched:
                if s["due_date"] < START:
                    self._historic_payment(loan, s)
        c.loans.append(loan)
        self.loans.append(loan)
        return loan

    def _schedule(self, row: dict, principal: Decimal, annual: Decimal, term: int, start: date, method: str, payment_day: int,
                  version: int, first_number: int = 1) -> list[dict]:
        out, bal, prev = [], Decimal(principal), start
        r = float(annual) / 12
        annuity = Decimal(str(float(principal) * r / (1 - (1 + r) ** -term))) if r > 0 else Decimal(principal) / term
        for k in range(1, term + 1):
            due = add_months(start, k, payment_day)
            interest = money(bal * annual * Decimal((due - prev).days) / Decimal(365))
            if k == term:
                princ = money(bal)
            elif method == "ANNUITY":
                princ = money(max(annuity - interest, Decimal(0)))
            elif method == "DIFFERENTIATED":
                princ = money(Decimal(principal) / term)
            else:
                princ = ZERO
            princ = min(princ, money(bal))
            bal -= princ
            out.append(self.db.add("repayment_schedule", at(start, 12), loan_id=row["loan_id"], schedule_version=version,
                                   installment_number=first_number + k - 1, due_date=due, principal_due=princ, interest_due=interest,
                                   fee_due=ZERO, principal_paid=ZERO, interest_paid=ZERO, fee_paid=ZERO, status="PENDING"))
            prev = due
        return out

    def _history(self, row: dict, frm: str | None, to: str, moment: datetime, reason: str | None = None) -> None:
        self.db.add("loan_status_history", moment, loan_id=row["loan_id"], from_status=frm, to_status=to, changed_at=moment, reason_code=reason)

    def _historic_payment(self, loan: Loan, s: dict) -> None:
        """Instalments before 2026: paid on time, recorded without account transactions (pre-migration history)."""
        amount = s["principal_due"] + s["interest_due"]
        rep = self.db.add("loan_repayment", at(s["due_date"], 9, 15), loan_id=loan.row["loan_id"], source_account_id=loan.acct.id,
                          payment_date=s["due_date"], value_date=s["due_date"], amount=money(amount), is_early_repayment=False, status="POSTED")
        for comp, amt in (("INTEREST", s["interest_due"]), ("PRINCIPAL", s["principal_due"])):
            if amt > 0:
                self.db.add("repayment_allocation", at(s["due_date"], 9, 15), loan_repayment_id=rep["loan_repayment_id"],
                            repayment_schedule_id=s["repayment_schedule_id"], component=comp, amount=amt)
        s["principal_paid"], s["interest_paid"], s["status"] = s["principal_due"], s["interest_due"], "PAID"
        loan.outstanding -= s["principal_due"]

    # =============================================================================== collateral, guarantees, covenants
    def _collateral(self, loan: Loan | None, kind: str, owner: dict, value: Decimal, pledged: Acct | None = None, facility: dict | None = None,
                    start: date | None = None) -> None:
        rng, db = self.rng, self.db
        start = start or loan.row["contract_date"]
        ccy = loan.row["currency_id"] if loan else facility["currency_id"]
        value = money(value // 100 * 100 + 100)
        if pledged:
            value = money(min(value, max(pledged.term["_principal"], Decimal(100))))
        desc = {"REAL_ESTATE_RES": f"{rng.randint(1, 5)} otaqlı mənzil, {rng.randint(45, 180)} m², {rng.pick(data.STREETS)}",
                "REAL_ESTATE_COM": f"Qeyri-yaşayış sahəsi, {rng.randint(80, 1500)} m²", "VEHICLE": f"Minik avtomobili, {rng.randint(2015, 2025)} buraxılış ili",
                "EQUIPMENT": "İstehsal avadanlığı dəsti", "GOODS_IN_TURNOVER": "Anbarda olan mallar (dövriyyədə)", "LAND": f"Torpaq sahəsi, {rng.randint(5, 300)} sot",
                "GOLD": f"Qızıl məmulatlar, {rng.randint(20, 500)} qram", "DEPOSIT": "Bankdakı müddətli əmanət"}[kind]
        reg = kind in ("REAL_ESTATE_RES", "REAL_ESTATE_COM", "VEHICLE", "LAND")
        n = self._next("col")
        col = db.add("collateral", at(start, 13), collateral_type_id=self.ctx.collateral_type[kind]["collateral_type_id"], owner_party_id=owner["party_id"],
                     currency_id=ccy, pledged_account_id=pledged.id if pledged else None, description=desc,
                     registry_number=f"{'DA' if kind != 'VEHICLE' else 'NV'}-{start.year}-{n:06d}" if reg else None,
                     registry_authority=("Əmlak Məsələləri Dövlət Xidməti" if kind != "VEHICLE" else "DİN Dövlət Yol Polisi") if reg else None,
                     location_address=f"{rng.pick(data.STREETS)} {rng.randint(1, 200)}, Bakı" if kind.startswith("REAL") or kind == "LAND" else None,
                     initial_value=value, status="ACTIVE")
        haircut = self.ctx.collateral_type[kind]["default_haircut_percent"] / 100
        v_date = start
        market = value
        while v_date <= END:
            db.add("collateral_valuation", at(v_date, 14), collateral_id=col["collateral_id"], valuation_date=v_date, market_value=market,
                   liquidation_value=money(market * (1 - haircut)), valuation_method="MARKET" if kind != "EQUIPMENT" else "COST",
                   valuer_name=rng.pick(VALUERS) if kind != "DEPOSIT" else "Bankın daxili qiymətləndirməsi",
                   next_valuation_date=add_months(v_date, 12) if kind != "DEPOSIT" else None)
            if kind in ("DEPOSIT", "GOODS_IN_TURNOVER"):
                break
            v_date = days(add_months(v_date, 12), rng.randint(-10, 20))
            market = money(market * Decimal(str(rng.uniform(0.95, 1.12))))
        link = db.add("loan_collateral", at(start, 13), collateral_id=col["collateral_id"], loan_id=loan.row["loan_id"] if loan else None,
                      credit_facility_id=facility["credit_facility_id"] if facility else None, pledge_agreement_number=f"GM-{start:%y}-{self._next('gm'):05d}",
                      secured_amount=money(min(value, loan.row["principal_amount"] if loan else facility["limit_amount"])), priority_rank=1,
                      effective_from=start)
        link["_col"] = col
        if loan:
            loan.collateral_links.append(link)
        if pledged:
            self.bank.hold(pledged, at(max(start, pledged.row["opened_date"]), 13), link["secured_amount"], "COLLATERAL",
                           legal=link["pledge_agreement_number"], reason="Kredit üzrə girov qoyulmuş əmanət")

    def _guarantee(self, loan: Loan | None, party: dict, facility: dict | None = None, start: date | None = None) -> None:
        start = start or loan.row["contract_date"]
        g = self.db.add("loan_guarantee", at(start, 13), guarantor_party_id=party["party_id"], loan_id=loan.row["loan_id"] if loan else None,
                        credit_facility_id=facility["credit_facility_id"] if facility else None,
                        guarantee_agreement_number=f"ZM-{start:%y}-{self._next('zm'):05d}",
                        guaranteed_amount=loan.row["principal_amount"] if loan else facility["limit_amount"], effective_from=start, status="ACTIVE")
        if loan:
            loan.guarantees.append(g)

    def _covenants(self, loan_id, facility_id, start: date, financial: bool) -> None:
        rng = self.rng
        items = [("NON_FINANCIAL", "Rüblük maliyyə hesabatlarını 45 gün ərzində təqdim etmək", None, None, None, "QUARTERLY")]
        if financial:
            items += [("FINANCIAL", "Borcun xidmət əmsalı (DSCR) 1.20-dən aşağı olmamalıdır", "DSCR", "GE", Decimal("1.20"), "QUARTERLY"),
                      ("FINANCIAL", "Xalis borc / EBITDA 3.5-dən yüksək olmamalıdır", "NET_DEBT_TO_EBITDA", "LE", Decimal("3.50"), "ANNUAL")]
        for kind, desc, metric, op, thr, freq in items:
            tested = date(2026, 9, 30) if freq == "QUARTERLY" else date(2025, 12, 31)
            tested = tested if tested > start else None
            self.db.add("covenant", at(start, 13), loan_id=loan_id, credit_facility_id=facility_id, covenant_type=kind, description=desc,
                        metric=metric, threshold_operator=op, threshold_value=thr, test_frequency=freq, last_tested_date=tested,
                        last_test_result=rng.weighted({"MET": 85, "BREACHED": 10, "WAIVED": 5}) if tested else None, status="ACTIVE")

    # =============================================================================== facilities
    def _facility(self, c: Cust) -> None:
        rng, db = self.rng, self.db
        frm = rng.date_between(max(c.since, date(2024, 6, 1)), date(2026, 6, 30))
        until = add_months(frm, 24)
        limit = money(min(float(c.income) * rng.uniform(1, 3), 3_000_000) // 10000 * 10000 + 10000)
        submitted = at(days(frm, -rng.randint(10, 40)), 11)
        app = self.application(c, "CRL_BIZ", "AZN", limit, 36, "Dövriyyə vəsaitlərinin maliyyələşdirilməsi (kredit xətti)", submitted, "CONTRACTED",
                               approved=(limit, 36, rate(0.15)), decision=submitted + timedelta(days=5))
        fac = db.add("credit_facility", at(frm, 12), customer_id=c.customer["customer_id"], credit_application_id=app["credit_application_id"],
                     currency_id=self.ctx.currency["AZN"]["currency_id"], facility_number=f"KX{frm:%y}{self._next('fac'):05d}",
                     facility_type=rng.weighted({"REVOLVING": 60, "NON_REVOLVING": 40}), limit_amount=limit, available_from=frm,
                     available_until=until, maturity_date=add_months(frm, 36), commitment_fee_rate=rate(0.005),
                     status="ACTIVE" if until >= END else "EXPIRED")
        drawn = Decimal(0)
        d = frm
        for _ in range(rng.randint(1, 3)):
            d = rng.date_between(d, min(until, days(END, -30)))
            amount = money(min(limit - drawn, limit * Decimal(str(rng.uniform(0.2, 0.6)))) // 1000 * 1000)
            if amount < 1000 or d >= days(END, -30):
                break
            term = rng.choice((6, 9, 12))
            loan = self.make(c, "CRL_BIZ", "FACILITY_TRANCHE", "AZN", amount, term, rate(0.15), d, rng.weighted({"BULLET": 40, "ANNUITY": 60}),
                             c.main, purpose="Kredit xətti üzrə tranş", facility=fac)
            loan.distress = False
            drawn += amount
            d = days(d, 30)
        self._collateral(None, rng.pick(("REAL_ESTATE_COM", "LAND", "GOODS_IN_TURNOVER")), c.party, limit * Decimal("1.3"), facility=fac, start=frm)
        if c.officers:
            self._guarantee(None, c.officers[0][0], facility=fac, start=frm)
        self._covenants(loan_id=None, facility_id=fac["credit_facility_id"], start=frm, financial=True)

    def _other_applications(self) -> None:
        rng = self.rng
        inds = [c for c in self.customers if c.kind == "IND"]
        reasons = ("Aşağı kredit balı", "Gəlir kifayət etmir", "Mövcud borc yükü yüksəkdir", "Sənədlər natamamdır", "Kredit tarixçəsində gecikmələr")
        plan = {"REJECTED": 60, "CANCELLED": 15, "UNDER_REVIEW": 8, "SUBMITTED": 5, "APPROVED": 6, "DRAFT": 4}
        for status, n in plan.items():
            for _ in range(n):
                c = rng.pick(inds)
                if status in ("UNDER_REVIEW", "SUBMITTED", "DRAFT"):
                    d = rng.date_between(days(END, -20), END)
                elif status == "APPROVED":
                    d = rng.date_between(days(END, -25), days(END, -3))
                else:
                    d = rng.date_between(date(2025, 6, 1), END)
                submitted = at(d, rng.randint(9, 18), rng.randint(0, 59))
                amount = money(rng.uniform(500, 30000) // 100 * 100)
                term = rng.choice((12, 24, 36, 48))
                decision = submitted + timedelta(days=rng.randint(1, 4)) if status in ("REJECTED", "APPROVED", "CANCELLED") else None
                if decision and decision > NOW:
                    decision = NOW
                self.application(c, "CL_CASH", "AZN", amount, term, rng.pick(("İstehlak məqsədləri", "Avtomobil alınması", "Təmir işləri")),
                                 submitted, status, approved=(amount, term, rate(0.21)) if status == "APPROVED" else None, decision=decision,
                                 rejection=rng.pick(reasons) if status == "REJECTED" else None)

    def _written_off(self, c: Cust) -> None:
        """An old consumer loan that defaulted in 2023 and was written off in 2024."""
        rng, db = self.rng, self.db
        start = date(2022, rng.randint(1, 6), rng.randint(1, 28))
        principal = money(rng.uniform(3000, 12000) // 100 * 100)
        loan = self.make(c, "CL_CASH", "CONSUMER", "AZN", principal, 36, rate(0.24), start, "ANNUITY", c.main, purpose="İstehlak məqsədləri")
        # undo the on-time history after the default date
        default = date(2023, rng.randint(3, 9), 1)
        for s in loan.schedule:
            if s["due_date"] >= default and s["status"] == "PAID":
                loan.outstanding += s["principal_paid"]
                s["principal_paid"] = s["interest_paid"] = ZERO
                s["status"] = "OVERDUE"
        repayments = {r["loan_repayment_id"] for r in db.rows["loan_repayment"] if r["loan_id"] == loan.row["loan_id"] and r["payment_date"] >= default}
        db.rows["loan_repayment"] = [r for r in db.rows["loan_repayment"] if r["loan_repayment_id"] not in repayments]
        db.rows["repayment_allocation"] = [a for a in db.rows["repayment_allocation"] if a["loan_repayment_id"] not in repayments]
        for s in loan.schedule:
            if s["status"] == "PENDING":
                s["status"] = "OVERDUE"
        first_miss = min(s["due_date"] for s in loan.schedule if s["status"] == "OVERDUE")
        self._history(loan.row, "ACTIVE", "OVERDUE", at(days(first_miss, 1), 2))
        wo = date(2024, rng.randint(2, 6), 15)
        self._history(loan.row, "OVERDUE", "WRITTEN_OFF", at(wo, 15), reason="PROVISIONED_100")
        loan.row["status"] = "WRITTEN_OFF"
        loan.written_off = True
        for g in loan.guarantees:
            g["status"] = "CALLED"
        s = next(s for s in loan.schedule if s["status"] == "OVERDUE")
        db.add("loan_penalty_charge", at(wo, 15), repayment_schedule_id=s["repayment_schedule_id"], penalty_date=wo,
               overdue_amount=money(s["principal_due"] + s["interest_due"]), daily_rate=loan.row["penalty_daily_rate"],
               penalty_amount=money((s["principal_due"] + s["interest_due"]) * loan.row["penalty_daily_rate"] * (wo - s["due_date"]).days),
               paid_amount=ZERO, status="WAIVED")

    # =============================================================================== 2026 events
    def _schedule_events(self) -> None:
        rng = self.rng
        for loan in self.loans:
            if getattr(loan, "written_off", False):
                continue
            start = loan.row["start_date"]
            if start >= START:
                self.bank.schedule(at(start, 11, rng.randint(0, 59)), self._disburse, loan)
            if loan.distress:
                loan.miss_from = rng.date_between(max(start, START), date(2026, 11, 1))
            for s in loan.schedule:
                if START <= s["due_date"] <= END:
                    self.bank.schedule(at(s["due_date"], 9, rng.randint(0, 59)), self._due, loan, s)
            if not loan.distress and rng.chance(0.04):
                d = rng.date_between(max(start, START), days(END, -5))
                self.bank.schedule(at(d, 14, rng.randint(0, 59)), self._prepay, loan)
        distressed = [l for l in self.loans if l.distress and not getattr(l, "written_off", False) and l.row["loan_type"] != "FACILITY_TRANCHE"]
        for i, loan in enumerate(rng.sample(distressed, min(6, len(distressed)))):
            d = rng.date_between(date(2026, 9, 1), date(2026, 11, 20))
            status = "APPLIED" if i < 4 else ("PROPOSED" if i == 4 else "REJECTED")
            self.bank.schedule(at(d, 15), self._restructure, loan, status)

    def _disburse(self, moment: datetime, loan: Loan) -> None:
        txn = self.bank.post(loan.acct, moment, "CREDIT", loan.row["principal_amount"], "LOAN_DISBURSEMENT", channel="BRANCH",
                             narrative=f"Kredit {loan.row['loan_number']} üzrə vəsaitin verilməsi",
                             loan_disbursement_id=loan.disbursement["loan_disbursement_id"], extra_lines=[("DEBIT", loan.gl)])
        if txn:
            loan.disbursement["status"] = "COMPLETED"
            self._history(loan.row, "APPROVED", "ACTIVE", moment)
            loan.row["status"] = "ACTIVE"
            product = next(code for code, p in self.ctx.product.items() if p["product_id"] == loan.row["product_id"])
            if loan.acct.ccy == "AZN":
                self.sim.fee(moment + timedelta(minutes=5), loan.acct, "LOAN_ISSUE_FEE", base=loan.row["principal_amount"], product=product,
                             narrative=f"Kreditin verilməsi komissiyası {loan.row['loan_number']}")

    def _due(self, moment: datetime, loan: Loan, s: dict) -> None:
        if s["status"] in ("PAID", "SUPERSEDED") or loan.row["status"] in ("CLOSED", "WRITTEN_OFF", "APPROVED"):
            return
        if s not in loan.unpaid:
            loan.unpaid.append(s)
        self._collect(moment, loan)

    def _collect(self, moment: datetime, loan: Loan, retry: bool = False) -> None:
        rng = self.rng
        if retry:
            loan.retry = False
        loan.unpaid = [s for s in loan.unpaid if s["status"] not in ("PAID", "SUPERSEDED")]
        if not loan.unpaid:
            return
        d = moment.date()
        skip = loan.distress and loan.miss_from and d >= loan.miss_from and rng.chance(0.8 if not retry else 0.6)
        owed = self._owed(loan, d)
        avail = max(loan.acct.available, ZERO) if not loan.acct.frozen else ZERO
        pay = ZERO if skip else min(owed, avail)
        if pay >= min(owed, Decimal(1)) and pay > 0:
            self._pay(moment, loan, pay, early=False)
        for s in loan.unpaid:
            if s["status"] not in ("PAID", "SUPERSEDED"):
                if s["due_date"] < d or (s["due_date"] == d and s["principal_paid"] + s["interest_paid"] < s["principal_due"] + s["interest_due"]):
                    s["status"] = "PARTIALLY_PAID" if s["principal_paid"] + s["interest_paid"] > 0 else "OVERDUE"
        loan.unpaid = [s for s in loan.unpaid if s["status"] not in ("PAID", "SUPERSEDED")]
        if loan.unpaid:
            if loan.row["status"] == "ACTIVE":
                self._history(loan.row, "ACTIVE", "OVERDUE", moment + timedelta(hours=14))
                loan.row["status"] = "OVERDUE"
            if not loan.retry:
                loan.retry = True
                self.bank.schedule(moment + timedelta(days=7), lambda m, l=loan: self._collect(m, l, retry=True))
        else:
            if loan.row["status"] == "OVERDUE":
                self._history(loan.row, "OVERDUE", "ACTIVE", moment, reason="ARREARS_CLEARED")
                loan.row["status"] = "ACTIVE"
            self._maybe_close(moment, loan)

    def _owed(self, loan: Loan, d: date) -> Decimal:
        total = ZERO
        for s in loan.unpaid:
            total += (s["principal_due"] - s["principal_paid"]) + (s["interest_due"] - s["interest_paid"]) + self._penalty(loan, s, d, dry=True)
        return money(total)

    def _penalty(self, loan: Loan, s: dict, d: date, dry: bool) -> Decimal:
        frm = s.get("_pen_from", s["due_date"])
        late = (d - frm).days
        if late <= 0:
            return ZERO
        base = s["principal_due"] - s["principal_paid"]
        if loan.row["penalty_base"] == "OVERDUE_PRINCIPAL_AND_INTEREST":
            base += s["interest_due"] - s["interest_paid"]
        if base <= 0:
            return ZERO
        amount = money(base * loan.row["penalty_daily_rate"] * late)
        if dry or amount <= 0:
            return amount
        if any(p["repayment_schedule_id"] == s["repayment_schedule_id"] and p["penalty_date"] == d for p in s.get("_penalties", [])):
            return ZERO
        p = self.db.add("loan_penalty_charge", at(d, 9), repayment_schedule_id=s["repayment_schedule_id"], penalty_date=d, overdue_amount=money(base),
                        daily_rate=loan.row["penalty_daily_rate"], penalty_amount=amount, paid_amount=ZERO, status="ACCRUED")
        s.setdefault("_penalties", []).append(p)
        s["_pen_from"] = d
        return amount

    def _pay(self, moment: datetime, loan: Loan, amount: Decimal, early: bool) -> None:
        d = moment.date()
        rep = self.db.add("loan_repayment", moment, loan_id=loan.row["loan_id"], source_account_id=loan.acct.id, payment_date=d, value_date=d,
                          amount=money(amount), is_early_repayment=early, status="POSTED")
        left = money(amount)
        parts = {"PENALTY": ZERO, "INTEREST": ZERO, "PRINCIPAL": ZERO}
        allocations = []
        for s in sorted(loan.unpaid, key=lambda x: x["due_date"]):
            if left <= 0:
                break
            if not early:
                self._penalty(loan, s, d, dry=False)
            for p in s.get("_penalties", []):
                take = min(left, p["penalty_amount"] - p["paid_amount"])
                if take > 0:
                    p["paid_amount"] += take
                    p["status"] = "PAID" if p["paid_amount"] >= p["penalty_amount"] else "ACCRUED"
                    left -= take
                    parts["PENALTY"] += take
                    allocations.append((s, "PENALTY", take))
            for comp, due_k, paid_k in (("INTEREST", "interest_due", "interest_paid"), ("PRINCIPAL", "principal_due", "principal_paid")):
                take = min(left, s[due_k] - s[paid_k])
                if take > 0:
                    s[paid_k] += take
                    left -= take
                    parts[comp] += take
                    allocations.append((s, comp, take))
            if s["principal_paid"] >= s["principal_due"] and s["interest_paid"] >= s["interest_due"]:
                s["status"] = "PAID"
                s["updated_at"], s["updated_by"] = moment, "seed"
        for s, comp, take in allocations:
            self.db.add("repayment_allocation", moment, loan_repayment_id=rep["loan_repayment_id"], repayment_schedule_id=s["repayment_schedule_id"],
                        component=comp, amount=take)
        loan.outstanding -= parts["PRINCIPAL"]
        lines = [("CREDIT", gl, amt) for gl, amt in ((loan.gl, parts["PRINCIPAL"]), ("4100", parts["INTEREST"]), ("4400", parts["PENALTY"])) if amt > 0]
        self.bank.post(loan.acct, moment, "DEBIT", amount, "LOAN_REPAYMENT", force=True, channel=None,
                       narrative=f"Kredit {loan.row['loan_number']} üzrə ödəniş", loan_repayment_id=rep["loan_repayment_id"], extra_lines=lines)

    def _maybe_close(self, moment: datetime, loan: Loan) -> None:
        if loan.outstanding <= 0 and all(s["status"] in ("PAID", "SUPERSEDED") for s in loan.schedule):
            self._history(loan.row, loan.row["status"], "CLOSED", moment, reason="FULLY_REPAID")
            loan.row["status"] = "CLOSED"
            for link in loan.collateral_links:
                link["effective_to"] = moment.date()
                link["_col"]["status"] = "RELEASED"
                pledged = link["_col"]["pledged_account_id"]
                if pledged:
                    for h in self.db.rows["hold"]:
                        if h["hold_type"] == "COLLATERAL" and h["legal_document_reference"] == link["pledge_agreement_number"]:
                            self.bank.release(h, moment)
            for g in loan.guarantees:
                g["status"], g["effective_to"] = "RELEASED", moment.date()

    def _prepay(self, moment: datetime, loan: Loan) -> None:
        if loan.row["status"] != "ACTIVE" or loan.unpaid or loan.outstanding <= 0:
            return
        d = moment.date()
        pending = [s for s in loan.schedule if s["status"] == "PENDING" and s["schedule_version"] == loan.version]
        if not pending:
            return
        nxt = pending[0]
        prev_due = max([s["due_date"] for s in loan.schedule if s["due_date"] < nxt["due_date"]] or [loan.row["start_date"]])
        interest = money(loan.outstanding * loan.row["annual_rate"] * Decimal(max((d - prev_due).days, 0)) / Decimal(365))
        payoff = loan.outstanding + interest
        if loan.acct.available < payoff:
            return
        nxt["principal_due"], nxt["interest_due"] = money(loan.outstanding), interest
        drop = {id(s) for s in pending[1:]}
        self.db.rows["repayment_schedule"] = [s for s in self.db.rows["repayment_schedule"] if id(s) not in drop]
        loan.schedule = [s for s in loan.schedule if id(s) not in drop]
        loan.unpaid = [nxt]
        self._pay(moment, loan, payoff, early=True)
        loan.unpaid = []
        self._maybe_close(moment, loan)

    def _restructure(self, moment: datetime, loan: Loan, status: str) -> None:
        if loan.row["status"] in ("CLOSED", "WRITTEN_OFF", "APPROVED") or loan.outstanding <= 0:
            return
        d = moment.date()
        row = loan.row
        new_rate = rate(max(float(row["annual_rate"]) - 0.02, 0.05))
        new_maturity = add_months(row["maturity_date"], 12, row["payment_day"])
        approver = self.rng.pick(self.ctx.staff["risk"])
        self.db.add("loan_restructuring", moment, loan_id=row["loan_id"], approved_by_employee_id=approver["employee_id"] if status != "PROPOSED" else None,
                    effective_date=days(d, 1), reason="Borcalanın gəlirinin azalması səbəbindən ödəniş yükünün yüngülləşdirilməsi",
                    old_annual_rate=row["annual_rate"], new_annual_rate=new_rate, old_maturity_date=row["maturity_date"], new_maturity_date=new_maturity,
                    new_schedule_version=loan.version + 1, status=status)
        if status != "APPLIED":
            return
        open_rows = [s for s in loan.schedule if s["status"] != "PAID" and s["schedule_version"] == loan.version]
        for s in open_rows:
            s["status"] = "SUPERSEDED"
            s["updated_at"], s["updated_by"] = moment, "seed"
            for p in s.get("_penalties", []):
                if p["status"] == "ACCRUED":
                    p["status"] = "WAIVED"
        remaining = max(len([s for s in open_rows if s["due_date"] > d]), 1) + 12
        loan.version += 1
        start = d
        first_number = max(s["installment_number"] for s in loan.schedule) + 1
        new_rows = self._schedule(row, loan.outstanding, new_rate, remaining, start, "ANNUITY", row["payment_day"], loan.version, first_number)
        loan.schedule += new_rows
        loan.unpaid = []
        loan.distress = False
        self._history(row, row["status"], "RESTRUCTURED", moment, reason="RESTRUCTURING_APPLIED")
        row["status"], row["annual_rate"], row["maturity_date"] = "RESTRUCTURED", new_rate, new_rows[-1]["due_date"]
        row["updated_at"], row["updated_by"] = moment, "seed"
        for s in new_rows:
            if s["due_date"] <= END:
                self.bank.schedule(at(s["due_date"], 9, 30), self._due, loan, s)

    # =============================================================================== end of window
    def finish(self) -> None:
        for loan in self.loans:
            row = loan.row
            if getattr(loan, "written_off", False):
                row["outstanding_principal"] = money(max(loan.outstanding, ZERO))
                row["days_past_due"] = (END - min(s["due_date"] for s in loan.schedule if s["status"] == "OVERDUE")).days
                continue
            overdue = [s for s in loan.schedule if s["status"] in ("OVERDUE", "PARTIALLY_PAID") and s["due_date"] <= END]
            for s in overdue:
                self._penalty(loan, s, END, dry=False)
            row["outstanding_principal"] = money(max(min(loan.outstanding, row["principal_amount"]), ZERO))
            row["days_past_due"] = (END - min(s["due_date"] for s in overdue)).days if overdue else 0
            for s in loan.schedule:
                if s["status"] == "PENDING" and s["due_date"] < END:
                    s["status"] = "OVERDUE"

