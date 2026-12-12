"""After the simulation: statements, the general ledger and compliance (AML alerts, cases, regulatory reports)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.bank import Acct, Bank
from bankmodel.seed.core import END, START, ZERO, add_months, at, days, month_end
from bankmodel.seed.reference import Ctx

COUNTER = {
    "OPENING_BALANCE": "2500", "SALARY_IN": "1100", "TRANSFER_IN": "1100", "SWIFT_IN": "1110", "TRANSFER_OUT": "1100", "SWIFT_OUT": "1110",
    "INTERNAL_TRANSFER": "2500", "BUDGET_PAYMENT": "1100", "PAYMENT_RETURN": "1100", "CASH_DEPOSIT": "1010", "CASH_WITHDRAWAL": "1010",
    "ATM_WITHDRAWAL": "1020", "CARD_PURCHASE": "1400", "ECOM_PURCHASE": "1400", "CARD_REFUND": "1400", "INTEREST_CREDIT": "5100",
    "TAX_WITHHOLDING": "2410", "FEE_CHARGE": "4200", "FX_SELL": "2600", "FX_BUY": "2600", "REVERSAL": "4200",
}
CASH_TYPES = ("CASH_DEPOSIT", "CASH_WITHDRAWAL")
THRESHOLD_AZN = Decimal(20000)


# =================================================================================================== statements
def statements(ctx: Ctx, bank: Bank) -> None:
    rng, db = ctx.rng, ctx.db
    for acct in bank.accounts:
        if acct.kind == "TERM_DEPOSIT":
            continue
        channel = rng.weighted({"INTERNET_BANKING": 50, "EMAIL": 40, "POST": 5, "BRANCH": 5})
        txns = acct.txns
        i, balance = 0, ZERO
        m = START
        while month_end(m) <= END:
            last = month_end(m)
            if acct.row["opened_date"] > last or (acct.row["closed_date"] and acct.row["closed_date"] < m):
                m = add_months(m, 1)
                continue
            opening, debit, credit = balance, ZERO, ZERO
            while i < len(txns) and txns[i]["transaction_date"] <= last:
                t = txns[i]
                if t["direction"] == "DEBIT":
                    debit += t["amount"]
                else:
                    credit += t["amount"]
                balance = t["balance_after"]
                i += 1
            db.add("statement", at(days(last, 1), 6), account_id=acct.id, period_start=max(m, acct.row["opened_date"]), period_end=last,
                   opening_balance=opening, closing_balance=balance, total_debit=debit, total_credit=credit,
                   generated_at=at(days(last, 1), 6), delivery_channel=channel)
            m = add_months(m, 1)


# =================================================================================================== ledger
def ledger(ctx: Ctx, bank: Bank) -> None:
    db = ctx.db
    gl = {}
    for code, name, cls, normal, parent, postable in data.GL_ACCOUNTS:
        gl[code] = db.add("gl_account", at(date(2015, 1, 1), 9), parent_gl_account_id=gl[parent]["gl_account_id"] if parent else None,
                          account_code=code, name=name, account_class=cls, normal_balance=normal, is_postable=postable)
    periods = {}
    m = date(2025, 12, 1)
    while m <= END:
        last = month_end(m)
        if last < date(2026, 11, 1):
            status, closed = "CLOSED", at(days(last, 5), 18)
        elif last < date(2026, 12, 1):
            status, closed = "CLOSING", None
        else:
            status, closed = "OPEN", None
        periods[(m.year, m.month)] = db.add("accounting_period", at(m, 0, 1), period_code=f"{m:%Y-%m}", start_date=m, end_date=last,
                                            status=status, closed_at=closed)
        m = add_months(m, 1)

    rules: dict[tuple, dict] = {}
    product_code = {p["product_id"]: code for code, p in ctx.product.items()}
    seq = 0
    for txn, acct, ttype, extra in bank.txn_log:
        counter = _counter(ttype, acct, extra)
        product = acct.row["product_id"]
        key = (ttype, product)
        direction_type = ctx.ttype[ttype]["direction"]
        if key not in rules:
            debit_first = direction_type == "DEBIT" or (direction_type == "BOTH" and txn["direction"] == "DEBIT")
            dr, cr = (acct.gl, counter) if debit_first else (counter, acct.gl)
            rules[key] = db.add("posting_rule", at(date(2025, 1, 1), 9), transaction_type_id=ctx.ttype[ttype]["transaction_type_id"],
                                product_id=product, debit_gl_account_id=gl[dr]["gl_account_id"], credit_gl_account_id=gl[cr]["gl_account_id"],
                                effective_from=date(2025, 1, 1),
                                description=f"{ctx.ttype[ttype]['name']} – {product_code[product]}"
                                + (" (kredit istiqamətində tərəflər yer dəyişir)" if direction_type == "BOTH" else ""))
        seq += 1
        d = txn["transaction_date"]
        entry = db.add("journal_entry", txn["posted_at"], accounting_period_id=periods[(d.year, d.month)]["accounting_period_id"],
                       account_transaction_id=txn["account_transaction_id"], account_transaction_date=d, entry_number=f"JE{d:%y}{seq:08d}",
                       entry_date=d, description=(txn["narrative"] or ctx.ttype[ttype]["name"])[:255], status="POSTED", posted_at=txn["posted_at"])
        side = txn["direction"]
        other = "CREDIT" if side == "DEBIT" else "DEBIT"
        lines = [(side, acct.gl, txn["amount"])]
        explicit = [x for x in (extra or []) if len(x) == 3]
        lines += explicit if explicit else [(other, counter, txn["amount"])]
        azn = [ctx.to_azn(a, acct.ccy, d) for _, _, a in lines]
        drift = sum(a for (s, _, _), a in zip(lines, azn) if s == "DEBIT") - sum(a for (s, _, _), a in zip(lines, azn) if s == "CREDIT")
        if drift:
            azn[-1] += drift if lines[-1][0] == "CREDIT" else -drift
        for n, ((s, code, amount), a) in enumerate(zip(lines, azn), 1):
            db.add("journal_entry_line", txn["posted_at"], journal_entry_id=entry["journal_entry_id"], gl_account_id=gl[code]["gl_account_id"],
                   currency_id=acct.row["currency_id"], branch_id=acct.row["branch_id"], entry_date=d, line_number=n, side=s,
                   amount=amount, amount_azn=max(a, Decimal("0.01")))
        if txn["status"] == "REVERSED":
            entry["status"] = "REVERSED"


def _counter(ttype: str, acct: Acct, extra) -> str:
    if extra and len(extra[0]) == 2:
        return extra[0][1]
    if ttype in ("LOAN_DISBURSEMENT", "LOAN_REPAYMENT"):
        return "1300" if acct.cust.kind == "IND" else "1310"
    if ttype == "INTEREST_CHARGE":
        return "4110" if acct.credit_line else "4100"
    return COUNTER[ttype]


# =================================================================================================== compliance
class Compliance:
    def __init__(self, ctx: Ctx, bank: Bank, sim):
        self.ctx, self.bank, self.sim, self.db, self.rng = ctx, bank, sim, ctx.db, ctx.rng
        self.alert_seq = 0
        self.case_seq = 0
        self.report_seq = 0
        self.alerts_by_party: dict = defaultdict(list)

    def build(self) -> None:
        cash = [(t, a) for t, a, tt, _ in self.bank.txn_log if tt in CASH_TYPES]
        self._threshold_reports(cash)
        self._structuring(cash)
        self._large_cash(cash)
        self._rapid_movement()
        self._high_risk_mcc()
        self._screening_alerts()
        self._cases()
        self._cbar_reports()

    def _azn(self, t: dict, acct: Acct) -> Decimal:
        return self.ctx.to_azn(t["amount"], acct.ccy, t["transaction_date"])

    def _report(self, rtype: str, regulator: str, period: tuple | None, created, status: str, submitted=None, case=None, ref=True) -> dict:
        self.report_seq += 1
        return self.db.add("regulatory_report", created, aml_case_id=case["aml_case_id"] if case else None,
                           report_number=f"RR{created:%y}{self.report_seq:05d}", report_type=rtype, regulator=regulator,
                           period_start=period[0] if period else None, period_end=period[1] if period else None,
                           submitted_at=submitted if status != "DRAFT" else None,
                           regulator_reference=f"{regulator}-{self.rng.digits(8)}" if status in ("ACCEPTED", "REJECTED") and ref else None,
                           status=status)

    def _threshold_reports(self, cash) -> None:
        by_month = defaultdict(list)
        for t, a in cash:
            amt = self._azn(t, a)
            if amt >= THRESHOLD_AZN:
                by_month[(t["transaction_date"].year, t["transaction_date"].month)].append((t, a, amt))
        m = START
        while month_end(m) <= END:
            last = month_end(m)
            submit = at(self.ctx.next_workday(days(last, 10)), 11)
            status = "ACCEPTED" if days(last, 25) <= END else ("SUBMITTED" if submit.date() <= END else "DRAFT")
            rep = self._report("THRESHOLD_TRANSACTION", "FMS", (m, last), at(days(last, 3), 10), status, submitted=submit)
            for n, (t, a, amt) in enumerate(by_month.get((m.year, m.month), []), 1):
                self.db.add("regulatory_report_item", at(days(last, 3), 10), regulatory_report_id=rep["regulatory_report_id"],
                            account_transaction_id=t["account_transaction_id"], account_transaction_date=t["transaction_date"],
                            party_id=a.cust.party_id, item_number=n, amount_azn=amt,
                            note="Nağd mədaxil" if t["direction"] == "CREDIT" else "Nağd məxaric")
            m = add_months(m, 1)

    def alert(self, party_id, rule: str, score: int, moment, desc: str, txn: dict | None = None, check: dict | None = None,
              escalate: bool = False) -> dict:
        self.alert_seq += 1
        age = (END - moment.date()).days
        if escalate:
            status = "ESCALATED"
        elif age < 7:
            status = "NEW"
        elif age < 20:
            status = "UNDER_REVIEW"
        else:
            status = self.rng.weighted({"CLOSED_FALSE_POSITIVE": 85, "ESCALATED": 15})
        row = self.db.add("aml_alert", moment, party_id=party_id,
                          account_transaction_id=txn["account_transaction_id"] if txn else None,
                          account_transaction_date=txn["transaction_date"] if txn else None,
                          screening_check_id=check["screening_check_id"] if check else None, alert_number=f"AL{moment:%y}{self.alert_seq:06d}",
                          rule_code=rule, risk_score=score, generated_at=moment, description=desc[:255], status=status)
        row["_txn"] = txn
        if status == "ESCALATED":
            self.alerts_by_party[party_id].append(row)
        return row

    def _structuring(self, cash) -> None:
        window: dict = defaultdict(list)
        for t, a in cash:
            if t["direction"] != "CREDIT":
                continue
            amt = self._azn(t, a)
            if Decimal(8000) <= amt < Decimal(10000):
                lst = window[id(a)]
                lst.append(t)
                recent = [x for x in lst if (t["transaction_date"] - x["transaction_date"]).days <= 7]
                window[id(a)] = recent
                if len(recent) == 3:
                    self.alert(a.cust.party_id, "STRUCTURING", 78, t["posted_at"] + timedelta(hours=2),
                               f"7 gün ərzində {len(recent)} nağd mədaxil 8 000–10 000 AZN aralığında (bölünmə əlaməti)", txn=t, escalate=True)

    def _large_cash(self, cash) -> None:
        for t, a in cash:
            amt = self._azn(t, a)
            if t["direction"] == "CREDIT" and amt >= THRESHOLD_AZN and (a.cust.kind == "IND" or amt >= 40000):
                self.alert(a.cust.party_id, "LARGE_CASH", 45 if a.cust.kind != "IND" else 60, t["posted_at"] + timedelta(hours=1),
                           f"Böyük həcmli nağd mədaxil: {amt} AZN", txn=t)

    def _rapid_movement(self) -> None:
        for acct in self.bank.accounts:
            txns = acct.txns
            for i, t in enumerate(txns):
                if t["direction"] != "CREDIT":
                    continue
                amt = self.ctx.to_azn(t["amount"], acct.ccy, t["transaction_date"])
                if amt < 50000 or acct.cust.kind != "IND":
                    continue
                out = ZERO
                for u in txns[i + 1:]:
                    if (u["posted_at"] - t["posted_at"]) > timedelta(hours=48):
                        break
                    if u["direction"] == "DEBIT":
                        out += u["amount"]
                if out >= t["amount"] * Decimal("0.8"):
                    self.alert(acct.cust.party_id, "RAPID_MOVEMENT", 88, t["posted_at"] + timedelta(hours=30),
                               f"Böyük məbləğin 48 saat ərzində hesabdan çıxarılması ({amt} AZN daxil olub)", txn=t, escalate=True)

    def _high_risk_mcc(self) -> None:
        risky = {m["merchant_id"] for m in self.ctx.merchants["foreign"] if self.ctx.mcc[m["_mcc"]]["is_high_risk"]}
        for ct in self.db.rows["card_transaction"]:
            if ct["merchant_id"] in risky and ct["billing_amount"] >= 300:
                card = next(c for c in self.db.rows["card"] if c["card_id"] == ct["card_id"])
                acct = card["_acct"]
                txn = next((t for t in acct.txns if t.get("card_transaction_id") == ct["card_transaction_id"]), None)
                self.alert(acct.cust.party_id, "HIGH_RISK_MCC", 55, at(ct["clearing_date"], 23, 30),
                           f"Yüksək riskli MCC üzrə kart əməliyyatı ({ct['billing_amount']})", txn=txn)

    def _screening_alerts(self) -> None:
        orders = {o["payment_order_id"]: o for o in self.db.rows["payment_order"]}
        for chk in self.db.rows["screening_check"]:
            if chk["result"] not in ("FALSE_POSITIVE", "TRUE_MATCH") or chk["screened_at"].date() < date(2025, 6, 1):
                continue
            party = chk["party_id"]
            if party is None and chk["payment_order_id"]:
                party = orders[chk["payment_order_id"]]["_acct"].cust.party_id
            if party is None:
                continue
            true = chk["result"] == "TRUE_MATCH" and chk["list_name"] != "PEP"
            a = self.alert(party, "SANCTIONS_SCREENING" if chk["list_name"] != "PEP" else "PEP_MATCH", 95 if true else 70,
                           chk["screened_at"] + timedelta(minutes=5), f"{chk['list_name']} siyahısı ilə uyğunluq ({chk['match_score']}%)",
                           check=chk, escalate=true)
            if not true and a["status"] == "ESCALATED":
                a["status"] = "CLOSED_FALSE_POSITIVE"
                self.alerts_by_party[party].remove(a)

    def _cases(self) -> None:
        rng = self.rng
        officers = self.ctx.staff["compliance"]
        sanction_party = self.ctx.sanction_hit[0]["party_id"]
        for party, alerts in self.alerts_by_party.items():
            if not alerts:
                continue
            alerts.sort(key=lambda a: a["generated_at"])
            first = alerts[0]["generated_at"]
            self.case_seq += 1
            age = (END - first.date()).days
            rules = {a["rule_code"] for a in alerts}
            priority = "HIGH" if rules & {"RAPID_MOVEMENT", "SANCTIONS_SCREENING"} else "MEDIUM" if "STRUCTURING" in rules else "LOW"
            if age < 25:
                status, outcome, closed = rng.pick(("OPEN", "IN_PROGRESS")), None, None
            else:
                status = "CLOSED"
                closed = first + timedelta(days=rng.randint(7, 20))
                if party == sanction_party:
                    outcome = "RELATIONSHIP_TERMINATED"
                elif "RAPID_MOVEMENT" in rules or ("STRUCTURING" in rules and rng.chance(0.6)):
                    outcome = "REPORTED_TO_FMS"
                else:
                    outcome = rng.weighted({"NO_ACTION": 60, "ACCOUNT_RESTRICTED": 20, "REPORTED_TO_FMS": 20})
            case = self.db.add("aml_case", first + timedelta(hours=3), party_id=party, assigned_employee_id=rng.pick(officers)["employee_id"],
                               case_number=f"AML-{first:%Y}-{self.case_seq:04d}", opened_at=first + timedelta(hours=3), closed_at=closed,
                               priority=priority, outcome=outcome, status=status)
            for a in alerts:
                a["aml_case_id"] = case["aml_case_id"]
                if status == "CLOSED":
                    a["status"] = "CLOSED_CONFIRMED" if outcome != "NO_ACTION" else "CLOSED_FALSE_POSITIVE"
            if outcome in ("REPORTED_TO_FMS", "RELATIONSHIP_TERMINATED"):
                submitted = closed + timedelta(days=1)
                rep = self._report("SUSPICIOUS_TRANSACTION", "FMS", None, closed, "ACCEPTED" if days(submitted.date(), 10) <= END else "SUBMITTED",
                                   submitted=submitted, case=case)
                n = 0
                for a in alerts:
                    t = a["_txn"]
                    n += 1
                    self.db.add("regulatory_report_item", closed, regulatory_report_id=rep["regulatory_report_id"],
                                account_transaction_id=t["account_transaction_id"] if t else None,
                                account_transaction_date=t["transaction_date"] if t else None, party_id=party, item_number=n,
                                amount_azn=t["amount"] if t else None, note=a["description"][:255])

    def _cbar_reports(self) -> None:
        m = START
        while month_end(m) <= END:
            last = month_end(m)
            submit = at(self.ctx.next_workday(days(last, 7)), 16)
            if m.month == 3:
                self._report("CBAR_PERIODIC", "CBAR", (m, last), at(days(last, 5), 10), "REJECTED", submitted=submit)
                submit = submit + timedelta(days=3)
            status = "ACCEPTED" if days(last, 20) <= END else ("SUBMITTED" if submit.date() <= END else "DRAFT")
            self._report("CBAR_PERIODIC", "CBAR", (m, last), at(days(last, 5), 10), status, submitted=submit)
            m = add_months(m, 1)
