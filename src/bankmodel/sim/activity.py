"""Daily plan of the simulated bank: what happens on one business day.

Monthly habits of the seed are turned into daily probabilities. Work that spans days is never kept only in
memory: it is picked up from the persisted state each morning (open card holds are cleared, payment orders reach
their value date, instalments fall due, statements reach their due date, cards reach expiry).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.accounts import BINS, TYPE_DIGIT, _gl_for
from bankmodel.seed.activity import BUDGET_CODES, MCC_TICKET, MCC_WEIGHT, poisson
from bankmodel.seed.bank import Acct
from bankmodel.seed.core import ZERO, add_months, at, iban, money, month_end, rate
from bankmodel.seed.reference import translit
from bankmodel.sim.engine import Engine
from bankmodel.sim.state import Client, LoanState, q, stable

M = 30.4  # average days per month
W = 21.0  # average workdays per month
FINAL_ORDER = ("EXECUTED", "REJECTED", "CANCELLED", "RETURNED")
UPGRADE = {"MASS": "AFFLUENT", "AFFLUENT": "PREMIUM", "MICRO": "SME", "SME": "CORPORATE"}
DOWNGRADE = {v: k for k, v in UPGRADE.items()}
# Azerbaijani public holidays after 2026 (Islamic holidays are estimates until the Cabinet of Ministers announces them)
HOLIDAYS = {
    2027: (
        ("2027-01-01", "Yeni il", "PUBLIC_HOLIDAY"), ("2027-01-02", "Yeni il", "PUBLIC_HOLIDAY"),
        ("2027-01-04", "Yeni il (köçürülmüş istirahət)", "TRANSFERRED_DAY_OFF"), ("2027-01-20", "Ümumxalq Hüzn Günü", "PUBLIC_HOLIDAY"),
        ("2027-03-08", "Qadınlar günü", "PUBLIC_HOLIDAY"), ("2027-03-09", "Ramazan bayramı", "PUBLIC_HOLIDAY"),
        ("2027-03-10", "Ramazan bayramı", "PUBLIC_HOLIDAY"), ("2027-03-20", "Novruz bayramı", "PUBLIC_HOLIDAY"),
        ("2027-03-21", "Novruz bayramı", "PUBLIC_HOLIDAY"), ("2027-03-22", "Novruz bayramı", "PUBLIC_HOLIDAY"),
        ("2027-03-23", "Novruz bayramı", "PUBLIC_HOLIDAY"), ("2027-03-24", "Novruz bayramı", "PUBLIC_HOLIDAY"),
        ("2027-03-25", "Novruz bayramı (köçürülmüş istirahət)", "TRANSFERRED_DAY_OFF"),
        ("2027-03-26", "Novruz bayramı (köçürülmüş istirahət)", "TRANSFERRED_DAY_OFF"),
        ("2027-05-09", "Faşizm üzərində qələbə günü", "PUBLIC_HOLIDAY"), ("2027-05-10", "Qələbə günü (köçürülmüş)", "TRANSFERRED_DAY_OFF"),
        ("2027-05-16", "Qurban bayramı", "PUBLIC_HOLIDAY"), ("2027-05-17", "Qurban bayramı", "PUBLIC_HOLIDAY"),
        ("2027-05-28", "Müstəqillik günü", "PUBLIC_HOLIDAY"), ("2027-06-15", "Milli Qurtuluş günü", "PUBLIC_HOLIDAY"),
        ("2027-06-26", "Silahlı Qüvvələr günü", "PUBLIC_HOLIDAY"), ("2027-06-28", "Silahlı Qüvvələr günü (köçürülmüş)", "TRANSFERRED_DAY_OFF"),
        ("2027-11-08", "Zəfər günü", "PUBLIC_HOLIDAY"), ("2027-11-09", "Dövlət Bayrağı günü", "PUBLIC_HOLIDAY"),
        ("2027-12-31", "Dünya azərbaycanlılarının həmrəyliyi günü", "PUBLIC_HOLIDAY"),
    ),
}


class Planner:
    def __init__(self, engine: Engine, conn):
        self.e, self.st, self.ref, self.w = engine, engine.st, engine.ref, engine.w
        self.conn = conn
        self.accrued_on: set[tuple] = set()
        self.voens = {r["voen"] for r in q(conn, "SELECT voen FROM party.organization_profile WHERE voen IS NOT NULL")}
        self.eac = {r["code"]: r for r in q(conn, "SELECT * FROM ref.economic_activity_code")}
        replaced = {r["replaced_card_id"] for r in q(conn, "SELECT replaced_card_id FROM card.card WHERE replaced_card_id IS NOT NULL")}
        for card in self.st.cards.values():
            card["_replaced"] = card["card_id"] in replaced
        self.by_mcc: dict[str, list[dict]] = {}
        for m in self.ref.merchants["domestic"]:
            self.by_mcc.setdefault(m["_mcc"], []).append(m)

    @property
    def rng(self):
        return self.e.rng

    # =================================================================================================== the day
    def plan(self, d: date) -> None:
        e, ref = self.e, self.ref
        self._calendar(d)
        self._periods(d)
        if ref.is_workday(d):
            e.schedule(at(d, 9, 30), self._fx_rates)
        self._pending_orders(d)
        self._holds(d)
        self._after_sales(d)
        self._standing_orders(d)
        self._loans(d)
        self._credit_cards(d)
        self._term_deposits(d)
        if d.day == 1:
            self._statements(d)
        for c in list(self.st.clients):
            if c.main is None or c.row["status"] != "ACTIVE":
                continue
            if c.kind == "IND":
                self._individual(c, d)
            else:
                self._business(c, d)
        self._lifecycle(d)
        self._onboarding(d)
        self._origination(d)
        if d == month_end(d):
            e.schedule(at(d, 22, 0), self._close_month)
        e.schedule(at(d, 23, 55), self._end_of_day_loans)

    # =================================================================================================== calendar, FX, periods
    def _calendar(self, d: date) -> None:
        if any(h.year == d.year for h in self.ref.holidays) or d.year not in HOLIDAYS:
            return
        az = self.ref.country["AZ"]["country_id"]
        for day, name, kind in HOLIDAYS[d.year]:
            hd = date.fromisoformat(day)
            self.ref.holidays.add(hd)
            self.w.add("holiday", at(d, 0, 0, 1), country_id=az, holiday_date=hd, name=name, holiday_type=kind)

    def _periods(self, d: date) -> None:
        self.e.period(d)
        prev = (d.replace(day=1) - timedelta(days=1))
        p = self.ref.periods.get(f"{prev:%Y-%m}")
        if p is None:
            return
        if d.day == 1 and p["status"] == "OPEN":
            self.w.update("accounting_period", p, at(d, 0, 5), status="CLOSING")
        elif d.day == 15 and p["status"] == "CLOSING":
            self.w.update("accounting_period", p, at(d, 18), status="CLOSED", closed_at=at(d, 18))

    def _fx_rates(self, moment: datetime) -> None:
        ref, rng, d = self.ref, self.rng, moment.date()
        azn = ref.currency["AZN"]["currency_id"]
        for ccy in sorted(ref.fx_level):
            level = ref.fx_level[ccy]
            if ccy != "USD":  # AZN is de facto pegged to USD
                level = (level * Decimal(str(1 + rng.gauss(0, 0.0035)))).quantize(Decimal("0.0001"))
            ref.fx_level[ccy] = level
            nominal = ref.fx_nominal[ccy]
            cid = ref.currency[ccy]["currency_id"]
            ref.fx_rows[(ccy, "OFFICIAL_CBAR")] = self.w.add(
                "exchange_rate", moment, base_currency_id=cid, quote_currency_id=azn, rate_type="OFFICIAL_CBAR", rate_date=d,
                valid_from=moment, nominal=nominal, rate=rate(level, 8))
            if ccy in ("USD", "EUR", "RUB"):
                for kind, spread in (("NONCASH_BUY", -0.003), ("NONCASH_SELL", 0.003), ("CASH_BUY", -0.006), ("CASH_SELL", 0.006)):
                    ref.fx_rows[(ccy, kind)] = self.w.add(
                        "exchange_rate", moment, base_currency_id=cid, quote_currency_id=azn, rate_type=kind, rate_date=d,
                        valid_from=moment + timedelta(minutes=15), nominal=nominal, rate=rate(level * Decimal(str(1 + spread)), 8))

    # =================================================================================================== carried-over work
    def _pending_orders(self, d: date) -> None:
        keep = []
        for o in self.st.pending_orders:
            if o["status"] in FINAL_ORDER:
                continue
            if o["value_date"] <= d:
                self.e.schedule(at(d, 9, self.rng.randint(0, 59), self.rng.randint(0, 59)), self.e.execute, o)
            else:
                keep.append(o)
        self.st.pending_orders = keep

    def _holds(self, d: date) -> None:
        e, rng = self.e, self.rng
        keep = []
        for h in self.st.holds:
            if h["status"] != "ACTIVE":
                continue
            keep.append(h)
            if h["hold_type"] == "CARD_AUTHORIZATION" and h.get("_kind"):
                exp = h["expires_at"]
                if exp is not None and exp.date() <= d:
                    e.schedule(exp if exp.date() == d else at(d, 0, 1), lambda m, hold=h: e.release(hold, m, "EXPIRED"))
                elif stable(h["hold_id"]) % 300 == 0:
                    continue  # never presented by the merchant: expires after 30 days
                elif e.clear_day(h) <= d:
                    e.schedule(at(d, rng.randint(0, 6), rng.randint(0, 59), rng.randint(0, 59)), e.clear, h)
            elif h["hold_type"] in ("COURT_ORDER", "TAX_AUTHORITY") and rng.chance(1 / 45):
                e.schedule(at(d, 11, rng.randint(0, 59)), self._lift, h)
        self.st.holds = keep

    def _lift(self, moment: datetime, h: dict) -> None:
        acct: Acct = h["_acct"]
        self.e.release(h, moment, "RELEASED")
        legal = [x for x in self.st.holds if x["_acct"] is acct and x["status"] == "ACTIVE" and x["hold_type"] in ("COURT_ORDER", "TAX_AUTHORITY")]
        if acct.frozen and not legal:
            acct.frozen = False
            self.e.account_status(acct, moment, "ACTIVE", "RESTRICTION_LIFTED")

    def _after_sales(self, d: date) -> None:
        e, rng = self.e, self.rng
        horizon = d - timedelta(days=20)
        self.st.recent_purchases = [t for t in self.st.recent_purchases if t["clearing_date"] > horizon and t["status"] == "POSTED"]
        for t in self.st.recent_purchases:
            if (d - t["clearing_date"]).days >= 3 and not t.get("_refunded") and rng.chance(0.01 / 17):
                t["_refunded"] = True
                e.schedule(rng.moment(d, 10, 20), e.refund, t)
        self.st.recent_orders = [o for o in self.st.recent_orders if o["executed_at"].date() > d - timedelta(days=4)]
        if self.ref.is_workday(d):
            for o in self.st.recent_orders:
                if o["status"] == "EXECUTED" and o["executed_at"].date() < d and rng.chance(0.006 / 3):
                    e.schedule(at(d, 11, rng.randint(0, 59)), self._return, o)

    def _return(self, moment: datetime, order: dict) -> None:
        if order["status"] == "EXECUTED":
            self.e.payment_return(moment, order)

    def _standing_orders(self, d: date) -> None:
        for so in self.st.standing_orders:
            nxt = so["next_execution_date"]
            if so["status"] != "ACTIVE" or nxt is None or nxt > d:
                continue
            self.e.schedule(at(d, 7, 30), self._run_so, so)

    def _run_so(self, moment: datetime, so: dict) -> None:
        d = moment.date()
        self._pay(moment, so["_acct"], so["_ben"], so["amount"], f"Daimi tapşırıq: {so['purpose']}", "API")
        if so["frequency"] == "WEEKLY":
            nxt = d + timedelta(days=7)
        else:
            nxt = add_months(d, 1 if so["frequency"] == "MONTHLY" else 3, min(so["execution_day"] or d.day, 28))
        if so["end_date"] and nxt > so["end_date"]:
            self.w.update("standing_order", so, moment, status="COMPLETED", next_execution_date=None)
        else:
            self.w.update("standing_order", so, moment, next_execution_date=nxt)

    # =================================================================================================== payments helpers
    def _pay(self, moment: datetime, acct: Acct, ben: dict, amount: Decimal, purpose: str, channel: str) -> None:
        if ben.get("_target") is not None:
            ptype = "INTERNAL"
        elif ben["_kind"] == "FOREIGN":
            ptype = "SWIFT"
        elif ben["_kind"] == "TREASURY":
            ptype = "BUDGET"
        else:
            ptype = "AZIPS" if amount >= 40000 or self.rng.chance(0.08) else "XOHKS"
        budget = self.rng.pick(BUDGET_CODES) if ptype == "BUDGET" else None
        self.e.order(moment, acct, amount, ptype, budget[1] if budget else purpose, ben=ben, channel=channel, budget=budget)

    def _incoming(self, moment: datetime, acct: Acct, amount: Decimal, ttype: str, payer: str, narrative: str) -> None:
        if acct.is_open(moment.date()):
            self.e.inbound(moment, acct, amount, ttype, payer, narrative)

    def _cash_in(self, moment: datetime, acct: Acct, amount: Decimal) -> None:
        if not acct.is_open(moment.date()):
            return
        txn = self.e.post(acct, moment, "CREDIT", amount, "CASH_DEPOSIT", channel="BRANCH", narrative="Nağd mədaxil")
        azn = self.ref.to_azn(money(amount), acct.ccy)
        if txn and azn >= Decimal(20000) and (acct.cust.kind == "IND" or azn >= 40000):
            self._alert(acct.cust, "LARGE_CASH", 60 if acct.cust.kind == "IND" else 45, min(moment + timedelta(hours=1), at(moment.date(), 23, 58)),
                        f"Nağd mədaxil {azn:,.2f} AZN (hədd: 20 000 AZN)", txn)

    def _cash_out(self, moment: datetime, acct: Acct, amount: Decimal) -> None:
        if acct.is_open(moment.date()) and amount > 0:
            txn = self.e.post(acct, moment, "DEBIT", amount, "CASH_WITHDRAWAL", channel="BRANCH", narrative="Kassadan nağd məxaric")
            if txn and acct.cust.kind != "IND":
                self.e.fee(moment, acct, "CASH_OUT_FEE", base=amount, narrative="Nağd çıxarış komissiyası")

    def _internal(self, moment: datetime, src: Acct, dst: Acct, amount: Decimal, purpose: str) -> None:
        self.e.order(moment, src, amount, "INTERNAL", purpose, target=dst, channel="MB" if src.cust.kind == "IND" else "IB", name=dst.cust.name)

    def _alert(self, c: Client, rule: str, score: int, moment: datetime, desc: str, txn: dict | None = None) -> None:
        self.w.add("aml_alert", moment, party_id=c.party_id, account_transaction_id=txn["account_transaction_id"] if txn else None,
                   account_transaction_date=txn["transaction_date"] if txn else None, alert_number=f"AL{moment:%y}{self.e.next('alert'):06d}",
                   rule_code=rule, risk_score=score, generated_at=moment, description=desc[:255], status="NEW")
        self.e.count("aml_alerts")

    # =================================================================================================== cards (customer side)
    def _purchase(self, d: date, acct: Acct, scale: float, online_bias: float = 0.15) -> None:
        rng, ref, e = self.rng, self.ref, self.e
        online = rng.chance(online_bias)
        card = e.active_card(acct, d, virtual=True) if online else None
        card = card or e.active_card(acct, d)
        if not card:
            return
        if online and ref.merchants["online"]:
            merchant, kind = rng.pick(ref.merchants["online"]), "ECOMMERCE"
        else:
            mcc = rng.weighted(MCC_WEIGHT)
            merchant = rng.pick(self.by_mcc.get(mcc) or ref.merchants["domestic"])
            if rng.chance(0.03) and ref.merchants["foreign"]:
                merchant = rng.pick(ref.merchants["foreign"])
            kind = "PURCHASE"
        lo, hi = MCC_TICKET.get(merchant["_mcc"], (5, 100))
        amount = rng.amount(lo, max(lo + 1, hi * scale))
        ccy = "AZN"
        if merchant["_cc"] != "AZ":
            ccy = {"TR": "TRY", "GE": "GEL", "RU": "RUB", "GB": "GBP", "DE": "EUR", "IT": "EUR", "FR": "EUR"}.get(merchant["_cc"], "USD")
            amount = ref.convert(amount, "AZN", ccy)
            if amount <= 0:
                return
        e.schedule(rng.moment(d, 8, 23), e.card_auth, card, kind, amount, ccy, merchant, None)

    def _atm(self, d: date, acct: Acct, amount: Decimal) -> None:
        e = self.e
        card = e.active_card(acct, d, virtual=False)
        if not card or not self.ref.atms:
            return
        atm = self.rng.pick(self.ref.atms)
        amount = min(amount, card["_limits"]["DAILY_CASH"] - 100)
        if amount <= 0:
            return
        if self.rng.chance(0.05):
            e.schedule(self.rng.moment(d, 7, 23), e.balance_inquiry, card, atm)
        e.schedule(self.rng.moment(d, 7, 23), e.card_auth, card, "CASH_WITHDRAWAL", amount, acct.ccy, None, atm)

    # =================================================================================================== individuals
    def _individual(self, c: Client, d: date) -> None:
        rng, ref, e = self.rng, self.ref, self.e
        main = c.main
        inc = float(c.income) or 150.0
        wd = ref.is_workday(d)
        sal = c.salary
        if sal:
            pay = ref.next_workday(d.replace(day=sal["day"]))
            if d == pay and (d - sal["last"]).days > 20:
                self._salary(c, d)
            since = (d - sal["last"]).days
            if 1 <= since <= 3 and since == 1 + stable(main.id, sal["last"]) % 3 and stable(main.id, sal["last"], "atm") % 100 < 75:
                share = (0.5, 0.85) if sal["pension"] else (0.35, 0.7)
                self._atm(d, main, money(round(float(sal["amount"]) * rng.uniform(*share) / 10) * 10))
        elif c.employment == "EMPLOYED":
            pay = ref.next_workday(d.replace(day=26))  # paid by a business customer of the bank
            since = (d - pay).days
            if 1 <= since <= 3 and since == 1 + stable(main.id, pay) % 3 and stable(main.id, pay, "atm") % 100 < 75:
                self._atm(d, main, money(round(inc * rng.uniform(0.35, 0.7) / 10) * 10))
        elif c.employment == "SELF_EMPLOYED":
            if wd and rng.chance(2 / W):
                e.schedule(rng.moment(d, 10, 18), self._cash_in, main, money(inc * rng.uniform(0.3, 0.6)))
        elif rng.chance(0.6 / M):
            e.schedule(rng.moment(d, 9, 21), self._incoming, main, rng.amount(30, 400, 5), "TRANSFER_IN",
                       f"{rng.pick(data.SURNAMES)} {rng.pick(data.MALE)}", "Ailə yardımı")
        # card spending
        lam = min(5.0, max(0.5, inc / 650))
        scale = min(max(inc / 500, 0.5), 6.0)
        for _ in range(poisson(rng, lam / M)):
            use_cc = c.credit_card is not None and rng.chance(0.4)
            self._purchase(d, c.credit_card if use_cc else main, scale)
        for _ in range(poisson(rng, 0.7 / M)):
            self._atm(d, main, money(max(round(inc * rng.uniform(0.08, 0.3) / 10) * 10, 20)))
        # payments
        for ben in c.beneficiaries:
            if ben["_kind"] == "UTILITY":
                if d.day <= 20 and rng.chance(0.2 / 20):
                    e.schedule(rng.moment(d, 9, 22), self._pay, main, ben, rng.amount(8, 90), "Kommunal ödəniş", "MB")
            elif rng.chance(0.1 / M):
                e.schedule(rng.moment(d, 9, 22), self._pay, main, ben, rng.amount(20, max(30, inc * 0.4), 5),
                           rng.pick(("Köçürmə", "Borcun qaytarılması", "Hədiyyə", "Ailə xərcləri")), rng.pick(("MB", "IB")))
        savings = next((a for a in c.accounts if a.kind == "SAVINGS" and a.is_open(d)), None)
        if savings and rng.chance(0.35 / M):
            e.schedule(rng.moment(d, 9, 22), self._internal, main, savings, money(max(inc * rng.uniform(0.05, 0.15), 10) // 5 * 5),
                       "Əmanət hesabına köçürmə")
        usd = next((a for a in c.accounts if a.ccy == "USD" and a.kind == "CURRENT" and not a.dormant and a.is_open(d)), None)
        if usd and wd:
            if rng.chance(0.12 / W):
                amt = rng.amount(50, 1000, 10)
                e.schedule(rng.moment(d, 10, 18), lambda t, a=main, b=usd, x=amt: e.fx_deal(t, c, a, b, buy_amount=x))
            if rng.chance(0.04 / W):
                amt = rng.amount(50, 500, 10)
                e.schedule(rng.moment(d, 10, 18), lambda t, a=usd, b=main, x=amt: e.fx_deal(t, c, a, b, sell_amount=x))
        if wd and c.segment in ("PREMIUM", "PRIVATE") and rng.chance(0.15 / W):
            e.schedule(rng.moment(d, 10, 17), self._cash_out, main, money(inc * rng.uniform(0.2, 0.6) // 10 * 10))
        if wd and inc >= 1500 and rng.chance(0.25 / 365):
            e.schedule(rng.moment(d, 10, 17), self._open_term_deposit, c)

    def _salary(self, c: Client, d: date) -> None:
        rng, sal = self.rng, c.salary
        m = d if d.day >= sal["day"] else (d.replace(day=1) - timedelta(days=1))
        if sal["pension"]:
            amt, narrative = sal["amount"], f"Pensiya {m:%m.%Y}"
        else:
            base = float(c.income) if c.income else float(sal["amount"])
            if rng.chance(0.03) and c.profile_id:  # pay rise: the profile's declared income follows
                c.income = money(base * rng.uniform(1.05, 1.15))
                self.w.update("individual_profile", {"individual_profile_id": c.profile_id}, at(d, 8), monthly_income_azn=c.income)
                base = float(c.income)
            amt = money(base * rng.uniform(0.97, 1.03)) if rng.chance(0.97) else money(base * rng.uniform(1.3, 2.0))
            narrative = f"Əmək haqqı {m:%m.%Y} – {sal['payer']}"
        sal["last"] = d
        self.e.schedule(rng.moment(d, 9, 16), self._incoming, c.main, amt, sal["ttype"], sal["payer"], narrative)

    # =================================================================================================== businesses
    def _business(self, c: Client, d: date) -> None:
        rng, ref, e = self.rng, self.ref, self.e
        main = c.main
        T = float(c.income) or 5000.0
        usd = next((a for a in c.accounts if a.ccy == "USD" and a.kind == "CURRENT" and a.is_open(d)), None)
        eur = next((a for a in c.accounts if a.ccy == "EUR" and a.kind == "CURRENT" and a.is_open(d)), None)
        if ref.is_workday(d):
            if rng.chance(3 / W):
                payer = f'"{rng.pick(data.COMPANY_ROOTS)} {rng.pick(data.COMPANY_TRADES)[0]}" MMC'
                amt = money((0.7 if c.retail else 1.0) * T * rng.uniform(0.85, 1.2) / 3 * rng.uniform(0.5, 1.5))
                e.schedule(rng.moment(d, 9, 17), self._incoming, main, amt, "TRANSFER_IN", payer, f"Mal və xidmətlərin dəyəri, faktura {rng.digits(6)}")
            if c.retail and rng.chance(1 / 5):
                e.schedule(rng.moment(d, 16, 19), self._cash_in, main, money(T * 0.3 / 4 * rng.uniform(0.6, 1.4)))
            for a, share in ((usd, 0.15), (eur, 0.06)):
                if a and rng.chance(0.6 / W):
                    e.schedule(rng.moment(d, 10, 17), self._incoming_swift, a, money(T * share * rng.uniform(0.5, 1.5) / float(ref.fx_rate(a.ccy))))
            suppliers = [b for b in c.beneficiaries if b["_kind"] in ("SUPPLIER", "INTERNAL")]
            if suppliers and rng.chance(2 / W):
                e.schedule(rng.moment(d, 9, 18), self._pay, main, rng.pick(suppliers), money(T * 0.55 / 3 * rng.uniform(0.3, 1.6)),
                           rng.pick(("Müqavilə üzrə ödəniş", "Mal-material dəyəri", "Xidmət haqqı", "İcarə haqqı", "Avans ödənişi")), "IB")
            foreign = [b for b in c.beneficiaries if b["_kind"] == "FOREIGN"]
            for a in (usd, eur):
                if a and foreign and rng.chance(0.5 / W):
                    amt = money(T * 0.12 * rng.uniform(0.3, 1.2) / float(ref.fx_rate(a.ccy)))
                    e.schedule(rng.moment(d, 9, 14), self._pay, a, rng.pick(foreign), amt, "Import contract payment", "IB")
            if usd and rng.chance(0.25 / W):
                e.schedule(rng.moment(d, 10, 16), lambda t, s=usd, b=main: e.fx_deal(t, c, s, b, sell_amount=money(max(s.available, ZERO) * Decimal("0.4"))))
            treasury = next((b for b in c.beneficiaries if b["_kind"] == "TREASURY"), None)
            if treasury and d == ref.next_workday(d.replace(day=18)):
                for code in rng.sample(BUDGET_CODES, rng.randint(1, 2)):
                    e.schedule(rng.moment(d, 10, 17), self._budget, main, treasury, money(T * rng.uniform(0.01, 0.04)), code)
            if c.staff and d == ref.next_workday(d.replace(day=26)):
                for emp_acct, amount, name in c.staff:
                    e.schedule(at(d, 11, rng.randint(0, 59)), self._payroll, main, emp_acct, money(float(amount) * rng.uniform(0.98, 1.02)), name)
            if c.retail and rng.chance(0.3 / W):
                e.schedule(rng.moment(d, 10, 16), self._cash_out, main, money(T * rng.uniform(0.02, 0.06) // 10 * 10))
        if main.cards:
            for _ in range(poisson(rng, 2 / M)):
                self._purchase(d, main, 3.0, online_bias=0.3)

    def _incoming_swift(self, moment: datetime, acct: Acct, amount: Decimal) -> None:
        if acct.is_open(moment.date()) and amount > 0:
            payer = f"{self.rng.pick(('Global', 'Euro', 'Atlas', 'Delta', 'Prime'))} {self.rng.pick(('Trading', 'Logistics', 'Group'))} Ltd"
            self.e.inbound(moment, acct, amount, "SWIFT_IN", payer, "Payment for goods under contract", system="SWIFT")

    def _budget(self, moment: datetime, acct: Acct, ben: dict, amount: Decimal, code: tuple) -> None:
        self.e.order(moment, acct, amount, "BUDGET", f"{code[1]} – {moment:%m.%Y}", ben=ben, channel="IB", budget=code)

    def _payroll(self, moment: datetime, acct: Acct, emp: Acct, amount: Decimal, name: str) -> None:
        if not emp.is_open(moment.date()):
            return
        purpose = f"Əmək haqqı {moment:%m.%Y}"
        o = self.e.order(moment, acct, amount, "INTERNAL", purpose, target=emp, channel="IB", name=name)
        if o and o["status"] == "REJECTED":  # paid from the company's account at another bank
            self.e.inbound(moment + timedelta(hours=3), emp, amount, "SALARY_IN", acct.cust.name, f"{purpose} – {acct.cust.name}")

    # =================================================================================================== loans
    def _loans(self, d: date) -> None:
        e, rng = self.e, self.rng
        for loan in self.st.loans:
            row = loan.row
            if row["status"] in ("CLOSED", "WRITTEN_OFF"):
                continue
            disb = loan.disbursement
            if disb and disb["status"] == "PENDING" and disb["disbursement_date"] <= d:
                e.schedule(at(d, 11, rng.randint(0, 59)), self._disburse, loan)
            if row["status"] == "APPROVED":
                continue
            unpaid = [s for s in loan.schedule if s["status"] not in ("PAID", "SUPERSEDED") and s["due_date"] <= d]
            if unpaid:
                oldest = min(s["due_date"] for s in unpaid)
                if any(s["due_date"] == d for s in unpaid) or (d - oldest).days % 7 == 0:
                    e.schedule(at(d, 9, rng.randint(0, 59)), self._collect, loan)
            elif row["status"] == "ACTIVE" and not loan.distress and rng.chance(0.04 / 365):
                e.schedule(at(d, 14, rng.randint(0, 59)), self._prepay, loan)

    def _disburse(self, moment: datetime, loan: LoanState) -> None:
        row = loan.row
        txn = self.e.post(loan.acct, moment, "CREDIT", row["principal_amount"], "LOAN_DISBURSEMENT", channel="BRANCH",
                          narrative=f"Kredit {row['loan_number']} üzrə vəsaitin verilməsi",
                          loan_disbursement_id=loan.disbursement["loan_disbursement_id"], extra_lines=[("DEBIT", loan.gl)])
        if not txn:
            return
        self.w.update("loan_disbursement", loan.disbursement, moment, status="COMPLETED")
        self._loan_status(loan, "ACTIVE", moment)
        product = self.ref.product_code[row["product_id"]]
        if loan.acct.ccy == "AZN":
            self.e.fee(moment + timedelta(minutes=5), loan.acct, "LOAN_ISSUE_FEE", base=row["principal_amount"], product=product,
                       narrative=f"Kreditin verilməsi komissiyası {row['loan_number']}")
        self.e.count("loans_disbursed")

    def _loan_status(self, loan: LoanState, to: str, moment: datetime, reason: str | None = None) -> None:
        frm = loan.row["status"]
        if frm == to:
            return
        self.w.update("loan", loan.row, moment, status=to)
        self.w.add("loan_status_history", moment, loan_id=loan.row["loan_id"], from_status=frm, to_status=to, changed_at=moment, reason_code=reason)

    def _unpaid(self, loan: LoanState, d: date) -> list[dict]:
        return sorted((s for s in loan.schedule if s["status"] not in ("PAID", "SUPERSEDED") and s["due_date"] <= d), key=lambda s: s["due_date"])

    def _collect(self, moment: datetime, loan: LoanState) -> None:
        d = moment.date()
        unpaid = self._unpaid(loan, d)
        if not unpaid:
            return
        skip = loan.distress and self.rng.chance(0.7)
        owed = money(sum((s["principal_due"] - s["principal_paid"]) + (s["interest_due"] - s["interest_paid"]) + self._penalty(loan, s, d, dry=True)
                         for s in unpaid))
        avail = ZERO if loan.acct.frozen else max(loan.acct.available, ZERO)
        pay = ZERO if skip else min(owed, avail)
        if pay > 0 and pay >= min(owed, Decimal(1)):
            self._loan_pay(moment, loan, money(pay), unpaid, early=False)
        left = [s for s in unpaid if s["status"] not in ("PAID", "SUPERSEDED")]
        for s in left:
            status = "PARTIALLY_PAID" if s["principal_paid"] + s["interest_paid"] > 0 else "OVERDUE"
            if s["status"] != status:
                self.w.update("repayment_schedule", s, moment, status=status)
        if left:
            if loan.row["status"] == "ACTIVE":
                self._loan_status(loan, "OVERDUE", moment + timedelta(hours=14) if moment.hour < 9 else moment)
        else:
            if loan.row["status"] == "OVERDUE":
                self._loan_status(loan, "ACTIVE", moment, "ARREARS_CLEARED")
            self._maybe_close(moment, loan)

    def _penalty(self, loan: LoanState, s: dict, d: date, dry: bool) -> Decimal:
        charges = loan.penalties.setdefault(s["repayment_schedule_id"], [])
        frm = max([p["penalty_date"] for p in charges] + [s["due_date"]])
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
        p = self.w.add("loan_penalty_charge", at(d, 9), repayment_schedule_id=s["repayment_schedule_id"], penalty_date=d, overdue_amount=money(base),
                       daily_rate=loan.row["penalty_daily_rate"], penalty_amount=amount, paid_amount=ZERO, status="ACCRUED")
        charges.append(p)
        return amount

    def _loan_pay(self, moment: datetime, loan: LoanState, amount: Decimal, unpaid: list[dict], early: bool) -> None:
        d = moment.date()
        rep = self.w.add("loan_repayment", moment, loan_id=loan.row["loan_id"], source_account_id=loan.acct.id, payment_date=d, value_date=d,
                         amount=amount, is_early_repayment=early, status="POSTED")
        left = amount
        parts = {"PENALTY": ZERO, "INTEREST": ZERO, "PRINCIPAL": ZERO}
        for s in unpaid:
            if left <= 0:
                break
            if not early:
                self._penalty(loan, s, d, dry=False)
            for p in loan.penalties.get(s["repayment_schedule_id"], []):
                take = min(left, p["penalty_amount"] - p["paid_amount"])
                if take > 0:
                    paid = p["paid_amount"] + take
                    self.w.update("loan_penalty_charge", p, moment, paid_amount=paid, status="PAID" if paid >= p["penalty_amount"] else "ACCRUED")
                    left -= take
                    parts["PENALTY"] += take
                    self.w.add("repayment_allocation", moment, loan_repayment_id=rep["loan_repayment_id"], repayment_schedule_id=s["repayment_schedule_id"],
                               component="PENALTY", amount=take)
            changes = {}
            for comp, due_k, paid_k in (("INTEREST", "interest_due", "interest_paid"), ("PRINCIPAL", "principal_due", "principal_paid")):
                take = min(left, s[due_k] - s[paid_k])
                if take > 0:
                    changes[paid_k] = s[paid_k] + take
                    left -= take
                    parts[comp] += take
                    self.w.add("repayment_allocation", moment, loan_repayment_id=rep["loan_repayment_id"], repayment_schedule_id=s["repayment_schedule_id"],
                               component=comp, amount=take)
            if changes:
                principal_paid = changes.get("principal_paid", s["principal_paid"])
                interest_paid = changes.get("interest_paid", s["interest_paid"])
                if principal_paid >= s["principal_due"] and interest_paid >= s["interest_due"]:
                    changes["status"] = "PAID"
                self.w.update("repayment_schedule", s, moment, **changes)
        loan.penalties = {k: [p for p in v if p["status"] == "ACCRUED"] for k, v in loan.penalties.items()}
        outstanding = money(max(loan.row["outstanding_principal"] - parts["PRINCIPAL"], ZERO))
        self.w.update("loan", loan.row, moment, outstanding_principal=outstanding)
        lines = [("CREDIT", gl, amt) for gl, amt in ((loan.gl, parts["PRINCIPAL"]), ("4100", parts["INTEREST"]), ("4400", parts["PENALTY"])) if amt > 0]
        paid_total = parts["PRINCIPAL"] + parts["INTEREST"] + parts["PENALTY"]
        if paid_total != amount:  # nothing left to allocate (rounding): book only what was allocated
            self.w.update("loan_repayment", rep, moment, amount=paid_total)
        if paid_total > 0:
            self.e.post(loan.acct, moment, "DEBIT", paid_total, "LOAN_REPAYMENT", force=True, narrative=f"Kredit {loan.row['loan_number']} üzrə ödəniş",
                        loan_repayment_id=rep["loan_repayment_id"], extra_lines=lines)
        self.e.count("loan_repayments")

    def _maybe_close(self, moment: datetime, loan: LoanState) -> None:
        if loan.outstanding > 0 or any(s["status"] not in ("PAID", "SUPERSEDED") for s in loan.schedule):
            return
        self._loan_status(loan, "CLOSED", moment, "FULLY_REPAID")
        for link in loan.collateral:
            self.w.update("loan_collateral", link, moment, effective_to=moment.date())
            self.w.update("collateral", link["_col"], moment, status="RELEASED")
            for h in self.st.holds:
                if h["status"] == "ACTIVE" and h["hold_type"] == "COLLATERAL" and h["legal_document_reference"] == link["pledge_agreement_number"]:
                    self.e.release(h, moment)
        for g in loan.guarantees:
            self.w.update("loan_guarantee", g, moment, status="RELEASED", effective_to=moment.date())
        self.e.count("loans_closed")

    def _prepay(self, moment: datetime, loan: LoanState) -> None:
        d = moment.date()
        if loan.row["status"] != "ACTIVE" or loan.outstanding <= 0 or self._unpaid(loan, d):
            return
        pending = sorted((s for s in loan.schedule if s["status"] == "PENDING"), key=lambda s: s["due_date"])
        if not pending:
            return
        nxt = pending[0]
        prev_due = max([s["due_date"] for s in loan.schedule if s["due_date"] < nxt["due_date"]] or [loan.row["start_date"]])
        interest = money(loan.outstanding * loan.row["annual_rate"] * Decimal(max((d - prev_due).days, 0)) / Decimal(365))
        payoff = loan.outstanding + interest
        if loan.acct.available < payoff:
            return
        self.w.update("repayment_schedule", nxt, moment, principal_due=money(loan.outstanding), interest_due=interest, due_date=d)
        for s in pending[1:]:
            self.w.update("repayment_schedule", s, moment, status="SUPERSEDED")
        self._loan_pay(moment, loan, payoff, [nxt], early=True)
        self._maybe_close(moment, loan)

    def _end_of_day_loans(self, moment: datetime) -> None:
        d = moment.date()
        for loan in self.st.loans:
            if loan.row["status"] not in ("ACTIVE", "OVERDUE", "RESTRUCTURED"):
                continue
            unpaid = self._unpaid(loan, d)
            dpd = (d - unpaid[0]["due_date"]).days if unpaid else 0
            if dpd != loan.row["days_past_due"]:
                self.w.update("loan", loan.row, moment, days_past_due=dpd)

    def _origination(self, d: date) -> None:
        if not self.ref.is_workday(d):
            return
        n = poisson(self.rng, 0.8)
        if not n:
            return
        busy = {l.client.row["customer_id"] for l in self.st.loans if l.row["loan_type"] == "CONSUMER" and l.row["status"] != "CLOSED"}
        pool = [c for c in self.st.clients if c.kind == "IND" and c.main and c.employment in ("EMPLOYED", "SELF_EMPLOYED")
                and c.income >= 500 and c.row["customer_id"] not in busy and c.row["status"] == "ACTIVE"]
        for c in self.rng.sample(pool, min(n, len(pool))):
            self.e.schedule(self.rng.moment(d, 9, 15), self._apply_loan, c)

    def _apply_loan(self, moment: datetime, c: Client) -> None:
        rng, ref, w = self.rng, self.ref, self.w
        d = moment.date()
        term = rng.choice((6, 12, 12, 18, 24, 24, 36, 36, 48, 60))
        capacity = float(c.income) * rng.uniform(0.15, 0.35)
        r = 0.21
        principal = money(min(max(capacity * (1 - (1 + r / 12) ** -term) / (r / 12), 300), 50000) // 50 * 50)
        requested = money(principal * Decimal(str(rng.choice((1, 1, 1.1, 1.25)))))
        branch = ref.branches.get(c.row["home_branch_id"]) or next(iter(ref.branches.values()))
        officers = [x for x in ref.staff.get("loan_officer", []) if x["branch_id"] == branch["branch_id"]] or ref.staff.get("loan_officer") or ref.staff["all"]
        decision = moment + timedelta(hours=rng.randint(2, 5))
        bureau_ok = rng.chance(0.8)
        pr = ref.rate_for("CL_CASH", "AZN", "LENDING", d, amount=principal)
        annual = pr["annual_rate"] if pr else rate(0.22)
        approved = bureau_ok and decision.date() == d
        app = w.add("credit_application", moment, customer_id=c.row["customer_id"], product_id=ref.product["CL_CASH"]["product_id"],
                    currency_id=ref.currency["AZN"]["currency_id"], branch_id=branch["branch_id"], loan_officer_id=rng.pick(officers)["employee_id"],
                    application_number=f"KM{moment:%y}{self.e.next('app'):06d}", requested_amount=requested, requested_term_months=term,
                    purpose=rng.pick(("İstehlak məqsədləri", "Təmir işləri", "Təhsil haqqı", "Məişət texnikasının alınması", "Müalicə xərcləri")),
                    submitted_at=moment, decision_at=decision if decision.date() == d else None,
                    approved_amount=principal if approved else None, approved_term_months=term if approved else None,
                    approved_rate=annual if approved else None, rejection_reason=None if bureau_ok else "Kredit tarixçəsi qənaətbəxş deyil",
                    status="CONTRACTED" if approved else ("REJECTED" if decision.date() == d else "UNDER_REVIEW"))
        score = rng.randint(560, 830) if bureau_ok else rng.randint(320, 560)
        w.add("credit_bureau_check", moment + timedelta(minutes=10), party_id=c.party_id, credit_application_id=app["credit_application_id"],
              requested_at=moment + timedelta(minutes=10), bureau_reference=f"AKB{rng.digits(10)}", credit_score=score,
              total_outstanding_debt=money(rng.uniform(0, float(c.income) * 6)), active_loan_count=rng.randint(0, 3),
              max_days_past_due=0 if bureau_ok else rng.choice((15, 35, 95)), result="SUCCESS",
              report={"bureau": "Azərbaycan Kredit Bürosu", "score_band": "A" if score > 750 else "B" if score > 650 else "C" if score > 550 else "D",
                      "inquiries_last_6m": rng.randint(0, 6), "closed_loans": rng.randint(0, 8)})
        self.e.count("credit_applications")
        if not approved:
            return
        start = ref.next_workday(d + timedelta(days=1))
        payment_day = min(start.day, 28)
        loan_row = w.add("loan", decision, customer_id=c.row["customer_id"], product_id=ref.product["CL_CASH"]["product_id"],
                         currency_id=ref.currency["AZN"]["currency_id"], credit_application_id=app["credit_application_id"], credit_facility_id=None,
                         settlement_account_id=c.main.id, branch_id=branch["branch_id"], loan_number=f"KR{d:%y}{self.e.next('loan'):06d}",
                         loan_type="CONSUMER", principal_amount=principal, annual_rate=annual, rate_type="FIXED", term_months=term, contract_date=d,
                         start_date=start, maturity_date=add_months(start, term, payment_day), repayment_method="ANNUITY", payment_day=payment_day,
                         penalty_daily_rate=rate(0.001), penalty_base="OVERDUE_PRINCIPAL_AND_INTEREST", outstanding_principal=principal,
                         days_past_due=0, status="APPROVED")
        w.add("loan_status_history", decision, loan_id=loan_row["loan_id"], from_status=None, to_status="APPROVED", changed_at=decision)
        schedule = self._schedule(loan_row, principal, annual, term, start, payment_day, decision)
        disb = w.add("loan_disbursement", decision, loan_id=loan_row["loan_id"], target_account_id=c.main.id, disbursement_date=start, amount=principal,
                     status="PENDING")
        loan = LoanState(loan_row, c, c.main, schedule, {}, disb, distress=rng.chance(0.06))
        self.st.loans.append(loan)
        c.loans.append(loan)
        self.e.count("loans_contracted")

    def _schedule(self, row: dict, principal: Decimal, annual: Decimal, term: int, start: date, payment_day: int, moment: datetime) -> list[dict]:
        out, bal, prev = [], Decimal(principal), start
        r = float(annual) / 12
        annuity = Decimal(str(float(principal) * r / (1 - (1 + r) ** -term))) if r > 0 else Decimal(principal) / term
        for k in range(1, term + 1):
            due = add_months(start, k, payment_day)
            interest = money(bal * annual * Decimal((due - prev).days) / Decimal(365))
            princ = money(bal) if k == term else money(max(annuity - interest, Decimal(0)))
            princ = min(princ, money(bal))
            bal -= princ
            out.append(self.w.add("repayment_schedule", moment, loan_id=row["loan_id"], schedule_version=1, installment_number=k, due_date=due,
                                  principal_due=princ, interest_due=interest, fee_due=ZERO, principal_paid=ZERO, interest_paid=ZERO, fee_paid=ZERO,
                                  status="PENDING"))
            prev = due
        return out

    # =================================================================================================== credit cards
    def _credit_cards(self, d: date) -> None:
        e = self.e
        for acct in self.st.accounts:
            cl = acct.credit_line
            if not cl or not acct.is_open(d):
                continue
            prev = self.st.statements.get(cl["card_credit_line_id"])
            if d.day == cl["billing_day"] and (prev is None or prev["period_end"] < d):
                e.schedule(at(d, 23, 30), self._bill, acct)
            if prev and prev["status"] == "OPEN":
                if d == prev["due_date"] - timedelta(days=stable(prev["card_billing_statement_id"]) % 7):
                    e.schedule(at(d, self.rng.randint(9, 20), self.rng.randint(0, 59)), self._repay_card, acct, prev)
                if d == prev["due_date"]:
                    e.schedule(at(d, 23, 50), self._card_due, acct, prev)

    def _bill(self, moment: datetime, acct: Acct) -> None:
        cl = acct.credit_line
        d = moment.date()
        prev = self.st.statements.get(cl["card_credit_line_id"])
        start = prev["period_end"] + timedelta(days=1) if prev else max(add_months(d, -1), cl["effective_from"])
        interest = ZERO
        if prev and prev["paid_amount"] < prev["closing_balance"] and prev["closing_balance"] > 0:
            interest = money((prev["closing_balance"] - prev["paid_amount"]) * cl["annual_rate"] / 12)
            if interest > 0:
                self.e.post(acct, moment - timedelta(minutes=5), "DEBIT", interest, "INTEREST_CHARGE", force=True, narrative=f"Kredit kartı üzrə faiz {d:%m.%Y}")
        closing = money(max(-acct.balance, ZERO))
        minimum = min(max(closing * cl["min_payment_percent"] / 100, min(Decimal(20), closing)), closing) if closing > 0 else ZERO
        st = self.w.add("card_billing_statement", moment, card_credit_line_id=cl["card_credit_line_id"], period_start=start, period_end=d,
                        due_date=d + timedelta(days=cl["grace_period_days"] - 30), opening_balance=prev["closing_balance"] if prev else ZERO,
                        total_purchases=money(acct.cc_purchases), total_payments=money(acct.cc_payments), interest_charged=interest,
                        closing_balance=closing, minimum_payment=money(minimum), paid_amount=ZERO, status="OPEN" if closing > 0 else "PAID")
        acct.cc_purchases = acct.cc_payments = ZERO
        self.st.statements[cl["card_credit_line_id"]] = st

    def _repay_card(self, moment: datetime, acct: Acct, st: dict) -> None:
        c, rng = acct.cust, self.rng
        b = stable(acct.id, "behaviour") % 100
        if b < 45:
            want = st["closing_balance"]
        elif b < 75:
            want = st["minimum_payment"]
        elif b < 93:
            want = money(st["closing_balance"] * Decimal(str(rng.uniform(0.2, 0.7))))
        else:
            want = st["minimum_payment"] if rng.chance(0.4) else ZERO
        want = max(want - acct.cc_payments, ZERO)  # what was already paid in this period counts
        src = c.main
        if want <= 0 or not src or not src.is_open(moment.date()):
            return
        want = min(want, max(src.available, ZERO))
        if want >= Decimal(1):
            self.e.order(moment, src, money(want), "INTERNAL", "Kredit kartı borcunun ödənilməsi", target=acct, channel="MB", name=c.name)

    def _card_due(self, moment: datetime, acct: Acct, st: dict) -> None:
        paid = min(acct.cc_payments, st["closing_balance"])
        status = "PAID" if paid >= st["closing_balance"] else "PARTIALLY_PAID" if paid >= st["minimum_payment"] else "OVERDUE"
        self.w.update("card_billing_statement", st, moment, paid_amount=money(paid), status=status)

    # =================================================================================================== deposits, month end
    def _term_deposits(self, d: date) -> None:
        for acct in self.st.accounts:
            t = acct.term
            if t and t["maturity_date"] == d and acct.is_open(d) and acct.balance > 0:
                self.e.schedule(at(d, 8, 30), self._mature, acct)

    def _accrue(self, acct: Acct, on: date, capitalize: bool, base: Decimal, day_count: int) -> Decimal:
        if base <= 0 or acct.rate <= 0 or day_count <= 0 or (acct.id, on) in self.accrued_on:
            return ZERO
        self.accrued_on.add((acct.id, on))
        accrued = money(base * acct.rate * Decimal(day_count) / Decimal(365))
        if accrued <= 0:
            return ZERO
        tax = money(accrued * Decimal("0.10")) if acct.cust.kind != "IND" else ZERO
        m = at(on, 22, 5)
        self.w.add("interest_accrual", m, account_id=acct.id, accrual_date=on, balance_base=money(base), annual_rate=acct.rate,
                   accrued_amount=accrued, withholding_tax_amount=tax, is_capitalized=capitalize)
        if capitalize:
            self.e.post(acct, m, "CREDIT", accrued, "INTEREST_CREDIT", narrative=f"Faiz kapitallaşması {on:%m.%Y}")
            if tax:
                self.e.post(acct, m, "DEBIT", tax, "TAX_WITHHOLDING", force=True, narrative="Faiz gəlirindən vergi (10%)")
        return accrued

    def _pay_interest(self, acct: Acct, moment: datetime) -> None:
        t = acct.term
        amount = t.get("_accrued", ZERO)
        t["_accrued"] = ZERO
        if amount <= 0:
            return
        payout = t.get("_payout")
        target = payout if payout is not None and payout.is_open(moment.date()) else acct
        self.e.post(target, moment + timedelta(minutes=10), "CREDIT", amount, "INTEREST_CREDIT", narrative=f"Əmanət üzrə faiz ödənişi ({acct.row['account_number']})")
        if acct.cust.kind != "IND":
            self.e.post(target, moment + timedelta(minutes=10), "DEBIT", money(amount * Decimal("0.10")), "TAX_WITHHOLDING", force=True,
                        narrative="Faiz gəlirindən vergi (10%)")

    def _mature(self, moment: datetime, acct: Acct) -> None:
        t, d = acct.term, moment.date()
        start = max(t["start_date"], d.replace(day=1))
        t["_accrued"] = t.get("_accrued", ZERO) + self._accrue(acct, d, False, acct.balance, (d - start).days)
        if t["auto_rollover"]:
            total, t["_accrued"] = t.get("_accrued", ZERO), ZERO
            if total > 0:
                self.e.post(acct, moment, "CREDIT", total, "INTEREST_CREDIT", narrative="Faizin əsas məbləğə əlavə edilməsi (avtomatik uzadılma)")
            self.w.update("term_deposit_term", t, moment, start_date=d, maturity_date=add_months(d, t["term_months"]))
            return
        self._pay_interest(acct, moment)
        payout = t.get("_payout")
        if payout is not None and payout.is_open(d) and acct.balance > 0:
            self.e.order(moment + timedelta(minutes=20), acct, acct.balance, "INTERNAL", "Əmanət müddətinin bitməsi – əsas məbləğin qaytarılması",
                         target=payout, channel="BRANCH", name=acct.cust.name)
            self.e.schedule(moment + timedelta(hours=1), self._close_account, acct, "MATURED")

    def _close_account(self, moment: datetime, acct: Acct, reason: str) -> None:
        if acct.balance != 0 or acct.blocked != 0:
            return
        self.e.account_status(acct, moment, "CLOSED", reason, closed_date=moment.date())
        self.e.count("accounts_closed")

    def _open_term_deposit(self, moment: datetime, c: Client) -> None:
        rng, d = self.rng, moment.date()
        src = c.main
        principal = money(max(float(c.income) * rng.uniform(1.0, 6.0), 500) // 50 * 50)
        if not src or src.available < principal:
            return
        term = rng.choice((3, 6, 12, 12, 18, 24))
        acct = self._open_account(c, "TD_CLASSIC", "AZN", "TERM_DEPOSIT", moment, name=f"{term} aylıq əmanət")
        freq = rng.weighted({"MONTHLY": 40, "QUARTERLY": 10, "AT_MATURITY": 50})
        acct.term = self.w.add("term_deposit_term", moment, account_id=acct.id, payout_account_id=src.id, term_months=term, start_date=d,
                               maturity_date=add_months(d, term), interest_payment_frequency=freq, auto_rollover=rng.chance(0.3), allows_top_up=rng.chance(0.4),
                               allows_partial_withdrawal=False, early_withdrawal_rate=rate(0.01))
        acct.term["_payout"], acct.term["_accrued"] = src, ZERO
        pr = self.ref.rate_for("TD_CLASSIC", "AZN", "DEPOSIT", d, term, principal)
        acct.rate = pr["annual_rate"] if pr else Decimal("0.0800")
        self.w.add("account_interest_rate", moment, account_id=acct.id, product_interest_rate_id=pr["product_interest_rate_id"] if pr else None,
                   annual_rate=acct.rate, effective_from=d)
        self.e.order(moment + timedelta(minutes=5), src, principal, "INTERNAL", "Müddətli əmanətin yerləşdirilməsi", target=acct, channel="BRANCH",
                     name=c.name)
        self.e.count("term_deposits_opened")

    def _close_month(self, moment: datetime) -> None:
        last = moment.date()
        first = last.replace(day=1)
        e = self.e
        for acct in list(self.st.accounts):
            if not acct.is_open(last) or acct.dormant:
                continue
            kind = acct.kind
            if kind == "SAVINGS":
                self._accrue(acct, last, True, acct.balance, (last - max(first, acct.row["opened_date"])).days + 1)
            elif kind == "TERM_DEPOSIT" and acct.term and acct.balance > 0:
                t = acct.term
                start = max(first, t["start_date"])
                if start > last:
                    continue
                t["_accrued"] = t.get("_accrued", ZERO) + self._accrue(acct, last, False, acct.balance, (last - start).days + 1)
                freq = t["interest_payment_frequency"]
                if freq == "MONTHLY" or (freq == "QUARTERLY" and last.month % 3 == 0):
                    self._pay_interest(acct, moment)
            elif kind == "CURRENT" and acct.overdraft and acct.balance < 0:
                interest = money(-acct.balance * acct.overdraft["annual_rate"] * Decimal(last.day) / Decimal(365))
                e.post(acct, moment, "DEBIT", interest, "INTEREST_CHARGE", force=True, narrative=f"Overdraft faizi {last:%m.%Y}")
            if acct.row["opened_date"] <= first:
                if acct.product in ("CA_BIZ", "CA_IE") and kind == "CURRENT" and acct is acct.cust.main:
                    e.fee(moment, acct, "ACC_MAINT", narrative=f"Hesaba xidmət haqqı {last:%m.%Y}")
                if kind == "CARD":
                    for card in acct.cards:
                        if card["_from"] <= first and card["_to"] >= last and card["activated_at"] and card["is_primary"] and card["status"] == "ACTIVE":
                            if card["_product"] == "DC_GOLD":
                                e.fee(moment, acct, "CARD_MONTHLY", product=card["_product"], narrative=f"Kart xidməti {last:%m.%Y} *{card['masked_pan'][-4:]}")
                            elif card["issued_date"].month == last.month and card["issued_date"] < first:
                                e.fee(moment, acct, "CARD_ANNUAL", product=card["_product"], narrative=f"Kartın illik xidmət haqqı *{card['masked_pan'][-4:]}")

    def _statements(self, d: date) -> None:
        last = d - timedelta(days=1)
        first = last.replace(day=1)
        turnover = {r["account_id"]: r for r in q(self.conn, """
            SELECT account_id, sum(debit_turnover) AS debit, sum(credit_turnover) AS credit FROM account.account_balance_daily
            WHERE balance_date BETWEEN %s AND %s GROUP BY account_id""", (first, last))}
        channels = ("INTERNET_BANKING", "EMAIL", "EMAIL", "POST", "BRANCH", "INTERNET_BANKING")
        for acct in self.st.accounts:
            if acct.kind == "TERM_DEPOSIT" or not acct.is_open(last) or acct.row["opened_date"] > last:
                continue
            t = turnover.get(acct.id, {})
            debit, credit = money(t.get("debit") or 0), money(t.get("credit") or 0)
            closing = acct.balance
            self.w.add("statement", at(d, 3, 0), account_id=acct.id, period_start=max(first, acct.row["opened_date"]), period_end=last,
                       opening_balance=closing - credit + debit, closing_balance=closing, total_debit=debit, total_credit=credit,
                       generated_at=at(d, 3, 0), delivery_channel=channels[stable(acct.id) % len(channels)])

    # =================================================================================================== lifecycle (slowly changing attributes)
    def _lifecycle(self, d: date) -> None:
        rng, e = self.rng, self.e
        wd = self.ref.is_workday(d)
        for c in self.st.clients:
            if c.row["status"] != "ACTIVE":
                continue
            if wd and c.kyc_next and c.kyc_next <= d and stable(c.row["customer_id"], d) % 5 == 0:
                e.schedule(rng.moment(d, 10, 17), self._kyc_review, c)
            if d.day == 1 and rng.chance(0.004):
                e.schedule(at(d, 6, rng.randint(0, 59)), self._segment_change, c)
            if c.kind == "IND" and rng.chance(0.0002):
                e.schedule(rng.moment(d, 10, 18), self._move, c)
        for card in list(self.st.cards.values()):
            acct: Acct = card["_acct"]
            if card["status"] == "ISSUED" and (d - card["issued_date"]).days >= 1 + stable(card["card_id"]) % 10:
                e.schedule(rng.moment(d, 9, 21), self._card_event, card, "ACTIVE", "ACTIVATED")
            elif card["status"] == "ACTIVE":
                if card["expiry_date"] < d:
                    e.schedule(at(d, 0, 10), self._card_event, card, "EXPIRED", "EXPIRY")
                elif card["expiry_date"] - timedelta(days=20) <= d and not card["_replaced"] and acct.is_open(d):
                    e.schedule(at(d, 11), self._reissue, card, None)
                elif rng.chance(0.015 / 365):
                    e.schedule(rng.moment(d, 8, 22), self._reissue, card, rng.pick(("LOST", "STOLEN")))
        if wd and rng.chance(6 / 250):
            c = rng.pick([x for x in self.st.clients if x.main and x.row["status"] == "ACTIVE"])
            e.schedule(at(d, 11, rng.randint(0, 59)), self._court_hold, c.main, rng.chance(0.5))

    def _kyc_review(self, moment: datetime, c: Client) -> None:
        rng, d = self.rng, moment.date()
        if rng.chance(0.06):
            c.risk = {"LOW": "MEDIUM", "MEDIUM": rng.pick(("LOW", "HIGH")), "HIGH": "MEDIUM"}.get(c.risk, c.risk)
        level = "ENHANCED" if c.risk == "HIGH" else c.kyc_level if c.kyc_level != "ENHANCED" else "STANDARD"
        nxt = add_months(d, {"LOW": 36, "MEDIUM": 24, "HIGH": 12}.get(c.risk, 24))
        officers = self.ref.staff.get("branch_staff") or self.ref.staff["all"]
        self.w.add("kyc_review", moment, customer_id=c.row["customer_id"], reviewed_by_employee_id=rng.pick(officers)["employee_id"],
                   review_type="PERIODIC", due_diligence_level=level, risk_level=c.risk, outcome="APPROVED", review_date=d, next_review_date=nxt,
                   source_of_funds="Əmək haqqı" if c.kind == "IND" else "Əsas fəaliyyətdən gəlir")
        c.kyc_next, c.kyc_level = nxt, level
        self.e.count("kyc_reviews")

    def _segment_change(self, moment: datetime, c: Client) -> None:
        high = (c.kind == "IND" and c.income >= 2500) or (c.kind != "IND" and c.income >= 150000)
        new = UPGRADE.get(c.segment) if high or self.rng.chance(0.5) else DOWNGRADE.get(c.segment)
        new = new or DOWNGRADE.get(c.segment) or UPGRADE.get(c.segment)
        if not new or new == c.segment:
            return
        c.segment = new
        self.w.update("customer", c.row, moment, segment_id=self.ref.segment[new]["segment_id"])
        self.e.count("segment_changes")

    def _move(self, moment: datetime, c: Client) -> None:
        rng, d = self.rng, moment.date()
        if c.address is not None:
            self.w.update("party_address", c.address, moment, effective_to=d - timedelta(days=1), is_primary=False)
        city = c.city if rng.chance(0.8) else rng.weighted({x: w for x, w, _ in data.CITIES})
        c.city = city
        c.address = self._address(c.party_id, city, "REGISTRATION", moment, d)
        self.e.count("address_changes")

    def _address(self, party_id, city: str, kind: str, moment: datetime, frm: date) -> dict:
        rng = self.rng
        districts = next((dd for x, _, dd in data.CITIES if x == city), ("Mərkəz",))
        line = f"{rng.pick(data.STREETS)} {rng.randint(1, 250)}" + (f", m. {rng.randint(1, 180)}" if kind in ("REGISTRATION", "ACTUAL") and rng.chance(0.7) else "")
        postal = f"AZ{1000 + rng.randint(0, 150) if city == 'Bakı' else rng.randint(2000, 6900)}"
        return self.w.add("party_address", moment, party_id=party_id, country_id=self.ref.country["AZ"]["country_id"], address_type=kind,
                          address_line=line, city=city, district=rng.pick(districts), postal_code=postal, effective_from=frm, effective_to=None,
                          is_primary=True)

    def _card_event(self, moment: datetime, card: dict, to: str, reason: str) -> None:
        frm = card["status"]
        if frm == to:
            return
        changes = {"status": to}
        if to == "ACTIVE":
            changes["activated_at"] = moment
        self.w.update("card", card, moment, **changes)
        self.w.add("card_status_history", moment, card_id=card["card_id"], from_status=frm, to_status=to, changed_at=moment, reason_code=reason)
        if to != "ACTIVE":
            card["_to"] = moment.date()

    def _reissue(self, moment: datetime, card: dict, lost: str | None) -> None:
        if card["_replaced"] or card["status"] != "ACTIVE":
            return
        if lost:
            self._card_event(moment, card, lost, "CUSTOMER_REPORT")
        acct = card["_acct"]
        self.issue_card(acct, card["cardholder_party_id"], card["_product"], moment, kind=card["card_kind"],
                        virtual=card["form_factor"] == "VIRTUAL", primary=card["is_primary"], replaced=card, embossed=card["embossed_name"])
        card["_replaced"] = True
        self.e.count("cards_reissued")

    def issue_card(self, acct: Acct, holder_party_id, product: str, moment: datetime, *, kind="DEBIT", virtual=False, primary=True,
                   replaced: dict | None = None, embossed: str | None = None) -> dict:
        rng, d = self.rng, moment.date()
        scheme, bin_ = BINS[product]
        expiry = month_end(add_months(d, 36))
        card = self.w.add("card", moment, account_id=acct.id, cardholder_party_id=holder_party_id, product_id=self.ref.product[product]["product_id"],
                          replaced_card_id=replaced["card_id"] if replaced else None, card_token=f"tok_{rng.getrandbits(96):024x}",
                          masked_pan=f"{bin_}******{rng.digits(4)}", card_scheme=scheme, card_kind=kind, form_factor="VIRTUAL" if virtual else "PHYSICAL",
                          embossed_name=None if virtual else embossed, expiry_date=expiry, issued_date=d, activated_at=None, is_primary=primary,
                          status="ISSUED")
        self.w.add("card_status_history", moment, card_id=card["card_id"], from_status=None, to_status="ISSUED", changed_at=moment,
                   reason_code="NEW" if not replaced else "REISSUE")
        limits = {"DAILY_CASH": (2000, 10), "DAILY_PURCHASE": (5000, 50), "DAILY_ECOMMERCE": (3000, 20)}
        if product in ("DC_GOLD", "CC_PLATINUM", "DC_BIZ"):
            limits = {"DAILY_CASH": (5000, 10), "DAILY_PURCHASE": (20000, 100), "DAILY_ECOMMERCE": (10000, 50)}
        for lt, (amt, cnt) in limits.items():
            self.w.add("card_limit", moment, card_id=card["card_id"], limit_type=lt, limit_amount=money(amt), max_count=cnt, effective_from=d)
        card.update(_acct=acct, _from=d, _to=expiry, _product=product, _replaced=False, _limits={k: Decimal(v[0]) for k, v in limits.items()})
        acct.cards.append(card)
        self.st.cards[card["card_id"]] = card
        return card

    def _court_hold(self, moment: datetime, acct: Acct, freeze: bool) -> None:
        rng = self.rng
        if not acct.is_open(moment.date()) or acct.frozen:
            return
        kind = rng.pick(("COURT_ORDER", "TAX_AUTHORITY"))
        amount = money(max(acct.balance * Decimal(str(rng.uniform(0.3, 1.0))), 50))
        self.e.hold(acct, moment, amount, kind, legal=f"{'Məhkəmə qərarı' if kind == 'COURT_ORDER' else 'DVX sərəncamı'} №{rng.digits(4)}/{moment.year}",
                    reason="İcra icraatı üzrə həbs" if kind == "COURT_ORDER" else "Vergi borcu üzrə məhdudiyyət")
        if freeze:
            acct.frozen = True
            self.e.account_status(acct, moment, "FROZEN", kind)

    # =================================================================================================== onboarding
    def _onboarding(self, d: date) -> None:
        if not self.ref.is_workday(d):
            return
        for _ in range(poisson(self.rng, 1.2)):
            self.e.schedule(self.rng.moment(d, 9, 18), self._new_individual)
        if self.rng.chance(0.12):
            self.e.schedule(self.rng.moment(d, 9, 17), self._new_business)

    def _branch(self, city: str) -> dict:
        options = self.ref.branch_by_city.get(city) or self.ref.branch_by_city.get("Bakı") or list(self.ref.branches.values())
        return self.rng.pick(options)

    def _fin(self) -> str:
        alphabet = "0123456789ABCDEFGHJKLMNPRSTUVXYZ"
        while True:
            v = "".join(self.rng.pick(alphabet) for _ in range(7))
            if v not in self.st.fins:
                self.st.fins.add(v)
                return v

    def _customer(self, moment: datetime, party: dict, kind: str, name: str, segment: str, income: Decimal, employment: str | None,
                  city: str, retail: bool = False, profile_id=None) -> Client:
        rng, w, d = self.rng, self.w, moment.date()
        branch = self._branch(city)
        rms = [x for x in self.ref.staff.get("rm", []) if x["branch_id"] == branch["branch_id"]]
        row = w.add("customer", moment, party_id=party["party_id"], segment_id=self.ref.segment[segment]["segment_id"], home_branch_id=branch["branch_id"],
                    relationship_manager_id=rng.pick(rms)["employee_id"] if rms and segment in ("SME", "PREMIUM", "PRIVATE") else None,
                    cif_number=f"{self.e.next('cif'):08d}", customer_since=d, preferred_language=rng.weighted({"AZ": 82, "RU": 13, "EN": 5}), status="ACTIVE")
        w.add("party_status_history", moment, party_id=party["party_id"], from_status=None, to_status="PROSPECT", changed_at=moment, reason_code="ONBOARDING_STARTED")
        w.add("party_status_history", moment + timedelta(minutes=30), party_id=party["party_id"], from_status="PROSPECT", to_status="ACTIVE",
              changed_at=moment + timedelta(minutes=30), reason_code="KYC_APPROVED")
        risk = rng.weighted({"LOW": 70, "MEDIUM": 25, "HIGH": 5})
        level = "ENHANCED" if risk == "HIGH" else ("SIMPLIFIED" if kind == "IND" and rng.chance(0.15) else "STANDARD")
        officers = [x for x in self.ref.staff.get("branch_staff", []) if x["branch_id"] == branch["branch_id"]] or self.ref.staff["all"]
        nxt = add_months(d, {"LOW": 36, "MEDIUM": 24, "HIGH": 12}[risk])
        w.add("kyc_review", moment + timedelta(minutes=20), customer_id=row["customer_id"], reviewed_by_employee_id=rng.pick(officers)["employee_id"],
              review_type="ONBOARDING", due_diligence_level=level, risk_level=risk, outcome="APPROVED", review_date=d, next_review_date=nxt,
              source_of_funds="Əmək haqqı" if kind == "IND" else "Əsas fəaliyyətdən gəlir")
        for consent, p in (("PERSONAL_DATA_PROCESSING", 1.0), ("ELECTRONIC_COMMUNICATION", 0.7), ("MARKETING", 0.4), ("CREDIT_BUREAU_INQUIRY", 0.35)):
            if rng.chance(p):
                w.add("consent", moment, party_id=party["party_id"], consent_type=consent, granted_at=moment, document_reference=f"RAZ-{d.year}-{rng.digits(6)}")
        self.e.screen(party["party_id"], name, moment, lists=("UN", "EU", "LOCAL") + (("PEP",) if kind == "IND" else ()))
        c = Client(row=row, party=party, kind=kind, name=name, segment=segment, income=income, employment=employment, retail=retail, city=city,
                   risk=risk, kyc_next=nxt, kyc_level=level, profile_id=profile_id)
        self.st.clients.append(c)
        self.st.client_by_id[row["customer_id"]] = c
        self.e.count("new_customers")
        return c

    def _contacts(self, party_id, slug: str, moment: datetime, business: bool) -> None:
        rng = self.rng
        self.w.add("party_contact", moment, party_id=party_id, contact_type="WORK_PHONE" if business else "MOBILE_PHONE",
                   contact_value=f"+994{rng.pick(data.MOBILE_PREFIXES)}{rng.digits(7)}", is_primary=True, is_verified=True, verified_at=moment)
        if business or rng.chance(0.6):
            domain = f"{slug.split('.')[0]}.az" if business else rng.pick(("gmail.com", "mail.ru", "yahoo.com", "outlook.com", "box.az"))
            self.w.add("party_contact", moment, party_id=party_id, contact_type="EMAIL",
                       contact_value=f"{'info' if business else slug}{'' if business else rng.randint(1, 99)}@{domain}", is_primary=False,
                       is_verified=rng.chance(0.7))

    def _open_account(self, c: Client, product: str, ccy: str, kind: str, moment: datetime, name: str | None = None) -> Acct:
        d = moment.date()
        branch = self.ref.branches.get(c.row["home_branch_id"]) or self._branch(c.city)
        tail = f"{branch['branch_code']}{TYPE_DIGIT[kind]}{self.e.next('account'):013d}{self.ref.currency[ccy]['numeric_code']}"
        row = self.w.add("account", moment, customer_id=c.row["customer_id"], product_id=self.ref.product[product]["product_id"],
                         currency_id=self.ref.currency[ccy]["currency_id"], branch_id=branch["branch_id"], account_number=tail,
                         iban=iban(data.OWN_BANK["code"], tail), account_type=kind, account_name=name, opened_date=d, closed_date=None, is_joint=False,
                         status="ACTIVE")
        acct = Acct(row, c, ccy, product, _gl_for(c, kind))
        acct.cc_purchases = acct.cc_payments = ZERO
        self.w.add("account_status_history", moment, account_id=acct.id, from_status=None, to_status="PENDING", changed_at=moment, reason_code="OPENED")
        self.w.add("account_status_history", moment + timedelta(minutes=45), account_id=acct.id, from_status="PENDING", to_status="ACTIVE",
                   changed_at=moment + timedelta(minutes=45), reason_code="KYC_COMPLETED")
        self.w.add("account_holder", moment, account_id=acct.id, party_id=c.party_id, holder_role="PRIMARY_OWNER", signing_rule="SOLE", effective_from=d)
        self.st.balance_rows[acct.id] = self.w.add("account_balance", moment, account_id=acct.id, ledger_balance=ZERO, blocked_amount=ZERO,
                                                   available_balance=ZERO, last_transaction_at=None)
        self.st.accounts.append(acct)
        self.st.acct_by_id[acct.id] = acct
        self.st.by_iban[row["iban"]] = acct
        c.accounts.append(acct)
        self.e.count("accounts_opened")
        return acct

    def _new_individual(self, moment: datetime) -> None:
        rng, w, ref = self.rng, self.w, self.ref
        d = moment.date()
        male = rng.chance(0.5)
        first = rng.pick(data.MALE if male else data.FEMALE)
        root = rng.pick(data.SURNAMES)
        last = root if male else root + "a"
        patronymic = f"{rng.pick(data.MALE)} {'oğlu' if male else 'qızı'}"
        age = min(max(int(rng.triangular(18, 70, 30)), 18), 70)
        city = rng.weighted({x: wt for x, wt, _ in data.CITIES})
        name = f"{last} {first} {patronymic}"
        party = w.add("party", moment, residence_country_id=ref.country["AZ"]["country_id"], party_type="INDIVIDUAL", display_name=name, is_resident=True,
                      status="ACTIVE")
        employment = rng.weighted({"EMPLOYED": 66, "SELF_EMPLOYED": 9, "UNEMPLOYED": 5, "RETIRED": 10 if age < 62 else 80, "STUDENT": 10 if age < 25 else 0})
        income = money(max({"EMPLOYED": rng.lognormvariate(6.95, 0.55), "SELF_EMPLOYED": rng.lognormvariate(7.1, 0.7), "UNEMPLOYED": rng.uniform(0, 250),
                            "RETIRED": rng.uniform(320, 900), "STUDENT": rng.uniform(0, 400)}[employment], 0))
        if employment == "EMPLOYED":
            income = max(income, money(400))
        profile = w.add("individual_profile", moment, party_id=party["party_id"], citizenship_country_id=ref.country["AZ"]["country_id"], last_name=last,
                        first_name=first, patronymic=patronymic, birth_date=date(d.year - age, rng.randint(1, 12), rng.randint(1, 28)), birth_place=city,
                        gender="MALE" if male else "FEMALE", fin=self._fin(), is_pep=False,
                        marital_status=rng.weighted({"SINGLE": 30 if age < 30 else 10, "MARRIED": 60, "DIVORCED": 8, "WIDOWED": 2}),
                        employment_status=employment, monthly_income_azn=income if income > 0 else None)
        number = rng.digits(8)
        while "AZE" + number in self.st.doc_numbers:
            number = rng.digits(8)
        self.st.doc_numbers.add("AZE" + number)
        issued = d - timedelta(days=rng.randint(30, 3000))
        w.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ref.doc_type["ID_CARD"]["document_type_id"],
              issuing_country_id=ref.country["AZ"]["country_id"], document_series="AZE", document_number=number, issue_date=issued,
              expiry_date=add_months(issued, 120), issuing_authority="Azərbaycan Respublikası Daxili İşlər Nazirliyi", is_primary=True, is_verified=True)
        address = self._address(party["party_id"], city, "REGISTRATION", moment, d)
        self._contacts(party["party_id"], translit(f"{first}.{last}").lower()[:24], moment, business=False)
        segment = "AFFLUENT" if income >= 2500 else "MASS"
        c = self._customer(moment, party, "IND", name, segment, income, employment, city, profile_id=profile["individual_profile_id"])
        c.address = address
        product = "DC_GOLD" if segment != "MASS" and rng.chance(0.6) else "DC_CLASSIC"
        acct = self._open_account(c, product, "AZN", "CARD", moment + timedelta(minutes=50), name="Əsas kart hesabı")
        c.main = acct
        self.issue_card(acct, party["party_id"], product, moment + timedelta(minutes=55), embossed=translit(f"{first} {last}").upper()[:26])
        if employment in ("EMPLOYED", "RETIRED"):
            pension = employment == "RETIRED"
            day = rng.randint(1, 28)
            c.salary = {"day": day, "amount": income, "ttype": "TRANSFER_IN" if pension else "SALARY_IN",
                        "payer": "Dövlət Sosial Müdafiə Fondu" if pension else f'"{rng.pick(data.COMPANY_ROOTS)} {rng.pick(data.COMPANY_TRADES)[0]}" MMC',
                        "last": d, "pension": pension}
        if rng.chance(0.5):
            amt = money(max(float(income) * rng.uniform(0.05, 0.5), 10))
            self.e.schedule(moment + timedelta(hours=1), lambda t, a=acct, x=amt: self.e.post(a, t, "CREDIT", x, "CASH_DEPOSIT", channel="BRANCH",
                                                                                              narrative="Hesabın açılışı – nağd mədaxil"))

    def _new_business(self, moment: datetime) -> None:
        rng, w, ref = self.rng, self.w, self.ref
        d = moment.date()
        root = rng.pick(data.COMPANY_ROOTS)
        trade, eac_code, mult = rng.pick(data.COMPANY_TRADES)
        legal = f'"{root} {trade}" MMC'
        eac = self.eac.get(eac_code) or next(iter(self.eac.values()))
        city = rng.weighted({x: wt for x, wt, _ in data.CITIES})
        while True:
            voen = rng.digits(9) + "1"
            if voen[0] != "0" and voen not in self.voens:
                self.voens.add(voen)
                break
        size = rng.weighted({"MICRO": 75, "SME": 25})
        turnover = money({"MICRO": rng.uniform(40e3, 400e3), "SME": rng.uniform(400e3, 6e6)}[size] * mult)
        party = w.add("party", moment, residence_country_id=ref.country["AZ"]["country_id"], party_type="LEGAL_ENTITY", display_name=legal,
                      is_resident=True, status="ACTIVE")
        w.add("organization_profile", moment, party_id=party["party_id"], economic_activity_code_id=eac["economic_activity_code_id"],
              registration_country_id=ref.country["AZ"]["country_id"], legal_name=legal, short_name=f"{root} {trade}", voen=voen, legal_form="LLC",
              registration_number=f"{d.year}{rng.digits(6)}", registration_date=d - timedelta(days=rng.randint(10, 2000)),
              registration_authority="Dövlət Vergi Xidməti", authorized_capital=money(rng.choice((100, 1000, 5000, 50000))),
              employee_count=rng.randint(1, 9) if size == "MICRO" else rng.randint(10, 120), annual_turnover_azn=turnover)
        w.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ref.doc_type["TAX_CERTIFICATE"]["document_type_id"],
              issuing_country_id=ref.country["AZ"]["country_id"], document_number=voen, issue_date=d - timedelta(days=rng.randint(10, 2000)),
              issuing_authority="Dövlət Vergi Xidməti", is_primary=True, is_verified=True)
        address = self._address(party["party_id"], city, "LEGAL", moment, d)
        self._contacts(party["party_id"], translit(f"{root}{trade}").lower().replace(" ", "")[:24], moment, business=True)
        c = self._customer(moment, party, "LE", legal, size, money(turnover / 12), None, city, retail=eac_code in ("47.11", "56.10", "47.73", "10.89", "45.20", "79.11"))
        c.address = address
        acct = self._open_account(c, "CA_BIZ", "AZN", "CURRENT", moment + timedelta(minutes=50), name="Əsas hesablaşma hesabı")
        c.main = acct
        treasury = self.w.add("beneficiary", moment + timedelta(hours=1), customer_id=c.row["customer_id"], bank_directory_id=ref.banks[0]["bank_directory_id"],
                              beneficiary_name="Dövlət Xəzinədarlıq Agentliyi", iban=iban("CTRE", "00000000000000000944"), tax_id="1401555071", is_active=True)
        treasury.update(_kind="TREASURY", _target=None, _bank=ref.banks[0])
        c.beneficiaries.append(treasury)
        for _ in range(rng.randint(1, 3)):
            bank = rng.pick(ref.banks)
            ben = self.w.add("beneficiary", moment + timedelta(hours=1), customer_id=c.row["customer_id"], bank_directory_id=bank["bank_directory_id"],
                             beneficiary_name=f'"{rng.pick(data.COMPANY_ROOTS)} {rng.pick(data.COMPANY_TRADES)[0]}" MMC',
                             iban=iban(bank["bic"][:4], rng.digits(20)), tax_id=rng.digits(9) + "1", is_active=True)
            ben.update(_kind="SUPPLIER", _target=None, _bank=bank)
            c.beneficiaries.append(ben)
        amt = money(max(float(turnover) / 12 * rng.uniform(0.1, 0.4), 500))
        self.e.schedule(moment + timedelta(hours=2), lambda t, a=acct, x=amt: self.e.post(a, t, "CREDIT", x, "CASH_DEPOSIT", channel="BRANCH",
                                                                                          narrative="Nizamnamə kapitalının mədaxili"))

