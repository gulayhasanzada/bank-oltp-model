"""Day-to-day banking activity for 2026: salaries, card spending, payments, FX, interest, fees, deposits.

Every activity is an event on the bank's time-ordered queue; an event that needs money checks the
available balance when it runs, so declines and rejections happen naturally.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.bank import Acct, Bank
from bankmodel.seed.core import END, NOW, START, ZERO, add_months, at, days, money, month_end, rate
from bankmodel.seed.parties import Cust, screen_party
from bankmodel.seed.reference import Ctx, fee_amount, latest_fx_row

RETAIL_TRADES = {"Market", "Restoran", "Aptek", "Qida", "Avto", "Turizm"}
BUDGET_CODES = (("142110", "Əlavə dəyər vergisi"), ("141120", "Mənfəət vergisi"), ("121100", "Məcburi dövlət sosial sığorta haqları"),
                ("141110", "Gəlir vergisi (muzdlu işçilər)"))
MCC_TICKET = {"5411": (5, 120), "5499": (3, 40), "5812": (15, 150), "5814": (4, 30), "5541": (20, 90), "5912": (4, 80),
              "5651": (25, 300), "5732": (40, 2500), "5311": (20, 400), "4111": (1, 20), "4121": (3, 25), "4814": (5, 50),
              "4900": (10, 90), "5200": (15, 800), "5945": (10, 120), "5977": (8, 150), "7011": (60, 900), "4511": (90, 1400),
              "7832": (8, 40), "8062": (20, 600), "8220": (100, 2500), "5999": (5, 200), "5968": (5, 25), "5815": (1, 30),
              "4829": (50, 1500), "6051": (100, 3000), "7995": (10, 500)}
MCC_WEIGHT = {"5411": 30, "5499": 8, "5812": 9, "5814": 9, "5541": 8, "5912": 6, "5651": 4, "5732": 2, "5311": 3, "4111": 6,
              "4121": 6, "4814": 3, "4900": 1, "5200": 2, "5945": 1, "5977": 2, "7011": 0.5, "4511": 0.5, "7832": 1, "8062": 1,
              "8220": 0.3, "5999": 3, "5968": 2, "5815": 1, "4829": 0.2, "6051": 0.05, "7995": 0.3}
DECLINE_TEXT = {"51": "Kifayət qədər vəsait yoxdur", "05": "Əməliyyata icazə verilmir", "55": "PIN kod səhvdir", "61": "Limit aşılıb",
                "54": "Kartın müddəti bitib"}


def poisson(rng, lam: float) -> int:
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def months_in_window():
    d = START
    while d <= END:
        yield d
        d = add_months(d, 1)


class Sim:
    def __init__(self, ctx: Ctx, bank: Bank, customers: list[Cust], opener):
        self.ctx, self.bank, self.db, self.rng = ctx, bank, ctx.db, ctx.rng
        self.customers = [c for c in customers if c.accounts]
        self.op = opener
        self.order_seq = 0
        self.msg_seq = 0
        self.deal_seq = 0
        self.rrn = 0
        self.card_day: dict[tuple, Decimal] = {}
        self.fees: list[dict] = []
        self.accrued_on: set[tuple] = set()
        self.by_mcc: dict[str, list[dict]] = {}
        for m in ctx.merchants["domestic"]:
            self.by_mcc.setdefault(m["_mcc"], []).append(m)

    # =================================================================================== payments
    def inbound(self, moment: datetime, acct: Acct, amount: Decimal, ttype: str, payer: str, narrative: str, system: str | None = None,
                original: tuple | None = None) -> dict | None:
        system = system or ("AZIPS" if amount >= 40000 else "XOHKS")
        txn = self.bank.post(acct, moment, "CREDIT", amount, ttype, narrative=narrative, original=original)
        if txn:
            self.msg_seq += 1
            payer_bank = self.rng.pick(self.ctx.foreign_banks if system == "SWIFT" else self.ctx.banks)
            self.db.add("payment_message", moment, direction="INBOUND", payment_system=system,
                        message_type="MT103" if system == "SWIFT" else "pacs.008", message_reference=f"IN{moment:%y%m%d}{self.msg_seq:06d}",
                        exchanged_at=moment - timedelta(minutes=self.rng.randint(1, 30)), status="PROCESSED",
                        payload={"debtor": payer, "debtor_agent": payer_bank["bic"], "creditor_iban": acct.iban,
                                 "amount": str(original[1] if original else amount), "currency": original[0] if original else acct.ccy,
                                 "remittance_info": narrative})
        return txn

    def order(self, moment: datetime, acct: Acct, amount: Decimal, ptype: str, purpose: str, *, ben: dict | None = None,
              target: Acct | None = None, channel: str = "MB", name: str | None = None, budget: tuple | None = None) -> dict | None:
        """Create a payment order and run it through its status flow; returns the order."""
        if not acct.is_open(moment.date()):
            return None
        rng, db, ctx = self.rng, self.db, self.ctx
        amount = money(amount)
        self.order_seq += 1
        target = target or (ben.get("_target") if ben else None)
        if target is not None and (not target.is_open(moment.date()) or target is acct):
            return None
        bank_row = ctx.own_bank if target else (ben.get("_bank") if ben else None)
        ben_name = name or (ben["beneficiary_name"] if ben else target.cust.name)
        biz = acct.cust.kind != "IND"
        order = db.add(
            "payment_order", moment, debit_account_id=acct.id, beneficiary_id=ben["beneficiary_id"] if ben else None,
            beneficiary_bank_id=bank_row["bank_directory_id"] if bank_row else None, currency_id=ctx.currency[acct.ccy]["currency_id"],
            channel_id=ctx.channel[channel]["channel_id"], order_number=f"PO{moment:%y%m%d}{self.order_seq:06d}", payment_type=ptype,
            amount=amount, value_date=moment.date(), purpose=purpose, budget_classification_code=budget[0] if budget else None,
            budget_level_code="1" if budget else None, beneficiary_name=ben_name,
            beneficiary_iban=(target.iban if target else ben["iban"] if ben else None),
            beneficiary_account_number=ben["account_number"] if ben and not target else None,
            beneficiary_tax_id=(ben["tax_id"] if ben else None), charge_bearer=rng.weighted({"SHA": 70, "OUR": 25, "BEN": 5}) if ptype == "SWIFT" else None,
            priority="URGENT" if ptype == "AZIPS" and rng.chance(0.2) else "NORMAL", submitted_at=moment, executed_at=None, status="CREATED")
        order["_acct"], order["_target"] = acct, target
        self._status(order, None, "CREATED", moment)
        t = moment
        if biz and channel in ("IB", "API") and ptype != "INTERNAL":
            t = self._status(order, "CREATED", "PENDING_APPROVAL", t, minutes=rng.randint(1, 20))
        if rng.chance(0.008):
            self._status(order, order["status"], "CANCELLED", t, minutes=rng.randint(5, 240), reason="CUSTOMER_REQUEST")
            return order
        if amount > acct.available or acct.frozen:
            self._status(order, order["status"], "REJECTED", t, minutes=1, reason="INSUFFICIENT_FUNDS" if not acct.frozen else "ACCOUNT_FROZEN")
            return order
        if ptype == "SWIFT":
            t = self._status(order, order["status"], "SCREENING", t, minutes=rng.randint(1, 10))
            checks = screen_party(ctx, None, ben_name, t, lists=("OFAC", "EU", "UN"))
            for c in checks:
                c["payment_order_id"], c["party_id"] = order["payment_order_id"], None
            if any(c["result"] != "NO_MATCH" for c in checks):
                t = t + timedelta(hours=rng.randint(2, 20))
            order["_screening"] = checks
        value = moment.date()
        if ptype in ("AZIPS", "XOHKS", "SWIFT", "BUDGET"):
            cutoff = 17 if ptype != "SWIFT" else 15
            if not ctx.is_workday(value) or t.hour >= cutoff:
                value = ctx.next_workday(days(value, 1))
        order["value_date"] = value
        when = t if value == t.date() else at(value, 10, rng.randint(0, 59))
        if when > NOW:
            if order["status"] == "CREATED" and ptype != "INTERNAL":
                self._status(order, "CREATED", "SENT", t, minutes=2)
            return order
        self.bank.schedule(when, self._execute, order)
        return order

    def _status(self, order, frm, to, moment, minutes=0, reason=None) -> datetime:
        t = moment + timedelta(minutes=minutes)
        order["status"] = to
        if frm is not None:
            order["updated_at"], order["updated_by"] = t, "seed"
        self.db.add("payment_status_history", t, payment_order_id=order["payment_order_id"], from_status=frm, to_status=to, changed_at=t,
                    reason_code=reason)
        return t

    def _execute(self, moment: datetime, order: dict) -> None:
        acct, target, ptype = order["_acct"], order["_target"], order["payment_type"]
        ttype = {"INTERNAL": "INTERNAL_TRANSFER", "SWIFT": "SWIFT_OUT", "BUDGET": "BUDGET_PAYMENT"}.get(ptype, "TRANSFER_OUT")
        txn = self.bank.post(acct, moment, "DEBIT", order["amount"], ttype, channel=None, narrative=f"{order['purpose']} – {order['beneficiary_name']}"[:255],
                             value_date=order["value_date"], payment_order_id=order["payment_order_id"])
        if not txn:
            self._status(order, order["status"], "REJECTED", moment, reason="INSUFFICIENT_FUNDS")
            return
        if ptype == "INTERNAL":
            amount = order["amount"] if target.ccy == acct.ccy else self.ctx.convert(order["amount"], acct.ccy, target.ccy, moment.date())
            self.bank.post(target, moment, "CREDIT", amount, "INTERNAL_TRANSFER", narrative=f"{order['purpose']} – {acct.cust.name}"[:255],
                           payment_order_id=order["payment_order_id"], original=(acct.ccy, order["amount"]) if target.ccy != acct.ccy else None)
            self._status(order, order["status"], "EXECUTED", moment)
        else:
            sent = self._status(order, order["status"], "SENT", moment)
            self.msg_seq += 1
            msg_type = "MT103" if ptype == "SWIFT" else "pacs.008"
            system = "AZIPS" if ptype in ("AZIPS", "BUDGET") else ptype
            self.db.add("payment_message", sent, payment_order_id=order["payment_order_id"], direction="OUTBOUND", payment_system=system,
                        message_type=msg_type, message_reference=f"OUT{sent:%y%m%d}{self.msg_seq:06d}", exchanged_at=sent, status="ACKNOWLEDGED",
                        payload={"order_number": order["order_number"], "debtor_iban": acct.iban, "creditor": order["beneficiary_name"],
                                 "creditor_account": order["beneficiary_iban"] or order["beneficiary_account_number"],
                                 "amount": str(order["amount"]), "currency": acct.ccy})
            done = sent + timedelta(minutes=self.rng.randint(2, 90) if ptype != "SWIFT" else self.rng.randint(60, 600))
            order["executed_at"] = done
            self._status(order, "SENT", "EXECUTED", done, reason=None)
            if ptype in ("AZIPS", "XOHKS", "SWIFT") and self.rng.chance(0.006):
                back = self.ctx.next_workday(days(moment.date(), self.rng.randint(1, 3)))
                self.bank.schedule(at(back, 11, self.rng.randint(0, 59)), self._return, order)
        order["executed_at"] = order["executed_at"] or moment
        if acct.cust.kind != "IND" and ptype == "AZIPS":
            self.fee(moment, acct, "DOMESTIC_FEE", base=order["amount"], narrative=f"Köçürmə komissiyası {order['order_number']}")
        if ptype == "SWIFT":
            self.fee(moment, acct, "SWIFT_FEE", base=self.ctx.to_azn(order["amount"], acct.ccy, moment.date()),
                     narrative=f"SWIFT komissiyası {order['order_number']}")

    def _return(self, moment: datetime, order: dict) -> None:
        acct = order["_acct"]
        reason = self.rng.pick((("AC01", "Alanın hesab nömrəsi səhvdir"), ("AC04", "Alanın hesabı bağlıdır"), ("AM05", "Təkrar ödəniş")))
        self.db.add("payment_return", moment, payment_order_id=order["payment_order_id"], return_reason_code=reason[0],
                    return_reason=reason[1], returned_amount=order["amount"], return_date=moment.date())
        self._status(order, "EXECUTED", "RETURNED", moment, reason=reason[0])
        self.msg_seq += 1
        system = "AZIPS" if order["payment_type"] in ("AZIPS", "BUDGET") else order["payment_type"]
        self.db.add("payment_message", moment, payment_order_id=order["payment_order_id"], direction="INBOUND", payment_system=system,
                    message_type="MT103" if system == "SWIFT" else "pacs.004", message_reference=f"RT{moment:%y%m%d}{self.msg_seq:06d}",
                    exchanged_at=moment, status="PROCESSED", payload={"original_order": order["order_number"], "reason": reason[0]})
        self.bank.post(acct, moment, "CREDIT", order["amount"], "PAYMENT_RETURN", narrative=f"Geri qaytarma: {reason[1]}",
                       payment_order_id=order["payment_order_id"])

    # =================================================================================== fees
    def fee(self, moment: datetime, acct: Acct, code: str, base: Decimal | None = None, narrative: str | None = None,
            product: str | None = None) -> None:
        amt = fee_amount(self.ctx, product or acct.product, code, base)
        if not amt:
            return
        if acct.ccy != "AZN":
            amt = self.ctx.convert(amt, "AZN", acct.ccy, moment.date())
        row = self.db.add("account_fee_charge", moment, account_id=acct.id, fee_type_id=self.ctx.fee_type[code]["fee_type_id"],
                          charge_date=moment.date(), amount=amt, status="PENDING")
        row["_acct"] = acct
        self.fees.append(row)
        if acct.cust.segment in ("PRIVATE", "CORPORATE") and self.rng.chance(0.3):
            row["status"], row["waiver_reason"] = "WAIVED", "Seqment üzrə güzəşt"
            return
        txn = self.bank.post(acct, moment + timedelta(seconds=30), "DEBIT", amt, "FEE_CHARGE", narrative=narrative or self.ctx.fee_type[code]["name"])
        if txn:
            row["status"] = "CHARGED"
            row["account_transaction_id"], row["account_transaction_date"] = txn["account_transaction_id"], txn["transaction_date"]
            if self.rng.chance(0.01):
                self.bank.schedule(moment + timedelta(days=self.rng.randint(1, 6)), self._refund_fee, row, txn)

    def _refund_fee(self, moment: datetime, row: dict, txn: dict) -> None:
        self.bank.reverse(txn, row["_acct"], moment, "Komissiyanın geri qaytarılması (müştəri şikayəti)")
        row["status"], row["updated_at"], row["updated_by"] = "REFUNDED", moment, "seed"

    # =================================================================================== cards
    def active_card(self, acct: Acct, d: date, virtual: bool | None = None) -> dict | None:
        for card in reversed(acct.cards):
            if card["activated_at"] is None or card["activated_at"].date() > d:
                continue
            if card["_from"] <= d <= card["_to"] and (virtual is None or (card["form_factor"] == "VIRTUAL") == virtual):
                if card["status"] in ("BLOCKED", "LOST", "STOLEN", "CLOSED") and card["_to"] <= d:
                    continue
                return card
        return None

    def card_auth(self, moment: datetime, card: dict, kind: str, amount: Decimal, ccy: str, merchant: dict | None = None,
                  atm: dict | None = None) -> None:
        rng, ctx = self.rng, self.ctx
        acct: Acct = card["_acct"]
        d = moment.date()
        if not acct.is_open(d) or card["_to"] < d:
            return
        billing = amount if ccy == acct.ccy else money(ctx.convert(amount, ccy, acct.ccy, d) * Decimal("1.015"))
        limit_type = {"CASH_WITHDRAWAL": "DAILY_CASH", "ECOMMERCE": "DAILY_ECOMMERCE"}.get(kind, "DAILY_PURCHASE")
        key = (card["card_id"], d, limit_type)
        used = self.card_day.get(key, ZERO)
        code = "00"
        if card["status"] in ("BLOCKED", "LOST", "STOLEN") and card["_to"] <= d:
            code = "05"
        elif used + billing > card["_limits"][limit_type]:
            code = "61"
        elif billing > acct.available or acct.frozen:
            code = "51"
        elif rng.chance(0.006):
            code = "55" if kind != "ECOMMERCE" else "05"
        entry = "ECOMMERCE" if kind == "ECOMMERCE" else rng.weighted({"CONTACTLESS": 62, "CHIP": 34, "MAGSTRIPE": 2, "MANUAL": 2}) if kind != "CASH_WITHDRAWAL" else "CHIP"
        self.rrn += 1
        approved = code == "00"
        auth = self.db.add(
            "card_authorization", moment, card_id=card["card_id"], currency_id=ctx.currency[ccy]["currency_id"],
            merchant_id=merchant["merchant_id"] if merchant else None, atm_id=atm["atm_id"] if atm else None, authorization_date=d,
            authorized_at=moment, transaction_kind=kind, amount=money(amount), billing_amount=billing, entry_mode=entry,
            terminal_id=atm["terminal_id"] if atm else (f"T{rng.digits(7)}" if kind != "ECOMMERCE" else None),
            rrn=f"{moment:%y%j}{self.rrn:07d}", stan=f"{self.rrn % 1000000:06d}",
            auth_code=f"{rng.randint(100000, 999999)}" if approved else None, response_code=code,
            decision="APPROVED" if approved else "DECLINED", decline_reason=None if approved else DECLINE_TEXT[code], is_reversed=False)
        if not approved:
            return
        self.card_day[key] = used + billing
        hold = self.bank.hold(acct, moment, billing, "CARD_AUTHORIZATION", auth=auth, expires=moment + timedelta(days=30),
                              reason=(merchant["name"] if merchant else f"ATM {atm['terminal_id']}"))
        r = rng.random()
        if kind != "CASH_WITHDRAWAL" and r < 0.005:
            auth["is_reversed"] = True
            self.bank.schedule(moment + timedelta(minutes=rng.randint(5, 600)), lambda m, h=hold: self.bank.release(h, m, "RELEASED"))
            return
        if kind != "CASH_WITHDRAWAL" and r < 0.007:
            self.bank.schedule(moment + timedelta(days=30), lambda m, h=hold: self.bank.release(h, m, "EXPIRED"))
            return
        delay = timedelta(minutes=rng.randint(5, 90)) if kind == "CASH_WITHDRAWAL" else timedelta(days=rng.randint(1, 3), hours=rng.randint(0, 6))
        clear_at = moment + delay
        if clear_at.date() > END:
            return  # stays as an active hold at the end of the window
        self.bank.schedule(clear_at, self._clear, auth, hold, merchant, ccy, card)

    def _clear(self, moment: datetime, auth: dict, hold: dict, merchant, ccy: str, card: dict) -> None:
        rng, acct = self.rng, card["_acct"]
        self.bank.release(hold, moment, "CAPTURED")
        kind = auth["transaction_kind"]
        settle = self.ctx.next_workday(days(moment.date(), 1))
        ct = self.db.add(
            "card_transaction", moment, card_id=card["card_id"], currency_id=auth["currency_id"], card_authorization_id=auth["card_authorization_id"],
            card_authorization_date=auth["authorization_date"], merchant_id=auth["merchant_id"], transaction_date=auth["authorization_date"],
            clearing_date=moment.date(), settlement_date=settle if settle <= END else None, transaction_kind=kind, amount=auth["amount"],
            billing_amount=auth["billing_amount"], interchange_fee=money(auth["amount"] * Decimal("0.009")) if kind in ("PURCHASE", "ECOMMERCE") else None,
            rrn=auth["rrn"], arn=f"7{rng.digits(22)}" if kind != "CASH_WITHDRAWAL" else None,
            status="DISPUTED" if rng.chance(0.002) else "POSTED")
        ttype = {"CASH_WITHDRAWAL": "ATM_WITHDRAWAL", "ECOMMERCE": "ECOM_PURCHASE"}.get(kind, "CARD_PURCHASE")
        where = merchant["name"] if merchant else f"ATM {auth['terminal_id']}"
        self.bank.post(acct, moment, "DEBIT", auth["billing_amount"], ttype, channel="ATM" if kind == "CASH_WITHDRAWAL" else "POS",
                       force=True, narrative=f"{where} {card['masked_pan'][-4:]}", original=(ccy, auth["amount"]) if ccy != acct.ccy else None,
                       card_transaction_id=ct["card_transaction_id"], card_transaction_date=ct["transaction_date"])
        if kind in ("PURCHASE", "ECOMMERCE") and rng.chance(0.01):
            back = moment + timedelta(days=rng.randint(3, 20))
            self.bank.schedule(back, self._refund, ct, card, merchant, ccy)

    def _refund(self, moment: datetime, ct: dict, card: dict, merchant, ccy: str) -> None:
        acct = card["_acct"]
        part = ct["amount"] if self.rng.chance(0.7) else money(ct["amount"] * Decimal("0.5"))
        billing = part if ccy == acct.ccy else self.ctx.convert(part, ccy, acct.ccy, moment.date())
        if billing <= 0:
            return
        self.rrn += 1
        rf = self.db.add("card_transaction", moment, card_id=card["card_id"], currency_id=ct["currency_id"], merchant_id=ct["merchant_id"],
                         transaction_date=moment.date(), clearing_date=moment.date(), settlement_date=None, transaction_kind="REFUND",
                         amount=part, billing_amount=billing, rrn=f"{moment:%y%j}{self.rrn:07d}", status="POSTED")
        self.bank.post(acct, moment, "CREDIT", billing, "CARD_REFUND", channel="POS", narrative=f"Qaytarma: {merchant['name'] if merchant else ''}",
                       card_transaction_id=rf["card_transaction_id"], card_transaction_date=rf["transaction_date"],
                       original=(ccy, part) if ccy != acct.ccy else None)

    def purchase_event(self, d: date, acct: Acct, scale: float, online_bias: float = 0.15) -> None:
        rng, ctx = self.rng, self.ctx
        online = rng.chance(online_bias)
        card = self.active_card(acct, d, virtual=True) if online else None
        card = card or self.active_card(acct, d)
        if not card:
            return
        if online and ctx.merchants["online"]:
            merchant = rng.pick(ctx.merchants["online"])
            kind = "ECOMMERCE"
        else:
            mcc = rng.weighted(MCC_WEIGHT)
            pool = self.by_mcc.get(mcc) or ctx.merchants["domestic"]
            merchant = rng.pick(pool)
            if rng.chance(0.03) and ctx.merchants["foreign"]:
                merchant = rng.pick(ctx.merchants["foreign"])
            kind = "PURCHASE"
        lo, hi = MCC_TICKET.get(merchant["_mcc"], (5, 100))
        amount = rng.amount(lo, max(lo + 1, hi * scale))
        ccy = "AZN"
        if merchant["_cc"] != "AZ":
            ccy = {"TR": "TRY", "GE": "GEL", "RU": "RUB", "GB": "GBP", "DE": "EUR", "IT": "EUR", "FR": "EUR"}.get(merchant["_cc"], "USD")
            amount = ctx.convert(amount, "AZN", ccy, d)
            if amount <= 0:
                return
        self.bank.schedule(rng.moment(d, 8, 23), self.card_auth, card, kind, amount, ccy, merchant, None)

    def atm_event(self, d: date, acct: Acct, amount: Decimal) -> None:
        card = self.active_card(acct, d, virtual=False)
        atms = [a for a in self.ctx.atms if a["status"] == "ACTIVE"]
        if not card or not atms:
            return
        atm = self.rng.pick(atms)
        amount = min(amount, card["_limits"]["DAILY_CASH"] - 100)
        if amount <= 0:
            return
        if self.rng.chance(0.05):
            self.bank.schedule(self.rng.moment(d, 7, 23), self._balance_inquiry, card, atm)
        self.bank.schedule(self.rng.moment(d, 7, 23), self.card_auth, card, "CASH_WITHDRAWAL", amount, acct.ccy, None, atm)

    def _balance_inquiry(self, moment: datetime, card: dict, atm: dict) -> None:
        self.rrn += 1
        self.db.add("card_authorization", moment, card_id=card["card_id"], currency_id=self.ctx.currency["AZN"]["currency_id"], atm_id=atm["atm_id"],
                    authorization_date=moment.date(), authorized_at=moment, transaction_kind="BALANCE_INQUIRY", amount=ZERO, billing_amount=ZERO,
                    entry_mode="CHIP", terminal_id=atm["terminal_id"], rrn=f"{moment:%y%j}{self.rrn:07d}", stan=f"{self.rrn % 1000000:06d}",
                    auth_code=f"{self.rng.randint(100000, 999999)}", response_code="00", decision="APPROVED", is_reversed=False)

    # =================================================================================== FX
    def fx_deal(self, moment: datetime, cust: Cust, sell: Acct, buy: Acct, sell_amount: Decimal | None = None,
                buy_amount: Decimal | None = None) -> None:
        if not (sell_amount and sell_amount > 0) and not (buy_amount and buy_amount > 0):
            return
        d = moment.date()
        foreign = buy.ccy if sell.ccy == "AZN" else sell.ccy
        kind = "NONCASH_SELL" if sell.ccy == "AZN" else "NONCASH_BUY"  # from the bank's side
        row = latest_fx_row(self.ctx, foreign, kind, d)
        if not row or sell is buy or not sell.is_open(d) or not buy.is_open(d):
            return
        per_unit = row["rate"] / row["nominal"]
        if sell.ccy == "AZN":
            buy_amount = buy_amount or money(sell_amount / per_unit)
            sell_amount = money(buy_amount * per_unit)
        else:
            sell_amount = sell_amount or money(buy_amount / per_unit)
            buy_amount = money(sell_amount * per_unit)
        if sell_amount <= 0 or buy_amount <= 0:
            return
        self.deal_seq += 1
        deal = self.db.add("fx_deal", moment, customer_id=cust.customer["customer_id"], sell_account_id=sell.id, buy_account_id=buy.id,
                           exchange_rate_id=row["exchange_rate_id"], deal_number=f"FX{moment:%y%m%d}{self.deal_seq:05d}", sell_amount=sell_amount,
                           buy_amount=buy_amount, applied_rate=rate(per_unit, 8), deal_at=moment, status="EXECUTED")
        out = self.bank.post(sell, moment, "DEBIT", sell_amount, "FX_SELL", channel="MB" if cust.kind == "IND" else "IB",
                             narrative=f"Valyuta mübadiləsi {deal['deal_number']} ({sell.ccy}→{buy.ccy})")
        if not out:
            deal["status"] = "CANCELLED"
            return
        self.bank.post(buy, moment, "CREDIT", buy_amount, "FX_BUY", channel="MB" if cust.kind == "IND" else "IB",
                       narrative=f"Valyuta mübadiləsi {deal['deal_number']} ({sell.ccy}→{buy.ccy})", original=(sell.ccy, sell_amount))

    # =================================================================================== planning
    def plan(self) -> None:
        self._opening_balances()
        for c in self.customers:
            if c.kind == "IND":
                self._individual(c)
            else:
                self._business(c)
        self._month_end()
        self._credit_cards()
        self._term_deposits()
        self._standing_orders()
        self._special_cases()

    def _opening_balances(self) -> None:
        rng = self.rng
        for acct in self.bank.accounts:
            opened = acct.row["opened_date"]
            if opened < START:
                if acct.opening != 0:
                    self.bank.schedule(at(START, 0, 5), self._post_opening, acct)
            else:
                self.bank.schedule(at(opened, 10, rng.randint(30, 59)), self._fund_new, acct)

    def _post_opening(self, moment: datetime, acct: Acct) -> None:
        direction = "CREDIT" if acct.opening > 0 else "DEBIT"
        self.bank.post(acct, moment, direction, abs(acct.opening), "OPENING_BALANCE", force=True,
                       narrative="31.12.2025 tarixinə qalıq (köhnə sistemdən köçürülüb)", value_date=date(2025, 12, 31))

    def _fund_new(self, moment: datetime, acct: Acct) -> None:
        rng, c = self.rng, acct.cust
        if acct.kind == "TERM_DEPOSIT":
            principal = acct.term["_principal"]
            src = acct.term["_payout"] or c.main
            if src and src.ccy == acct.ccy and src is not acct and src.available >= principal:
                self.order(moment, src, principal, "INTERNAL", "Müddətli əmanətin yerləşdirilməsi", target=acct, channel="BRANCH")
            else:
                self.bank.post(acct, moment, "CREDIT", principal, "CASH_DEPOSIT", channel="BRANCH", narrative="Əmanətin nağd yerləşdirilməsi")
        elif acct.kind in ("CURRENT", "CARD", "SAVINGS") and not acct.credit_line:
            base = float(c.income) if c.kind == "IND" else float(c.income) * 0.3
            amt = money(max(base * rng.uniform(0.05, 0.5), 10)) if acct.ccy == "AZN" else money(rng.uniform(100, 2000))
            if acct.kind != "CARD" or rng.chance(0.5):
                self.bank.post(acct, moment, "CREDIT", amt, "CASH_DEPOSIT", channel="BRANCH", narrative="Hesabın açılışı – nağd mədaxil")

    # ------------------------------------------------------------------------------------- individuals
    def _individual(self, c: Cust) -> None:
        rng, ctx = self.rng, self.ctx
        main = c.main
        inc = float(c.income)
        savings = next((a for a in c.accounts if a.kind == "SAVINGS"), None)
        usd = next((a for a in c.accounts if a.ccy == "USD" and a.kind == "CURRENT" and not a.dormant), None)
        cc = c.credit_card
        for m in months_in_window():
            last = month_end(m)
            # income
            if c.employment == "EMPLOYED" and not c.employer:
                pay = ctx.next_workday(m.replace(day=c.salary_day))
                amt = money(inc * rng.uniform(0.97, 1.03)) if rng.chance(0.97) else money(inc * rng.uniform(1.3, 2.0))  # bonus month
                payer = getattr(c, "_employer_name", None) or self._employer_name(c)
                self.bank.schedule(rng.moment(pay, 9, 16), self._incoming, main, amt, "SALARY_IN", payer, f"Əmək haqqı {m:%m.%Y} – {payer}")
                if rng.chance(0.75):
                    self.atm_event(days(pay, rng.randint(1, 3)), main, money(round(inc * rng.uniform(0.35, 0.7) / 10) * 10))
            elif c.employment == "EMPLOYED" and rng.chance(0.75):  # paid by a business customer on the 26th
                self.atm_event(days(m.replace(day=26), rng.randint(1, 3)), main, money(round(inc * rng.uniform(0.35, 0.7) / 10) * 10))
            elif c.employment == "RETIRED":
                pay = ctx.next_workday(m.replace(day=c.salary_day))
                self.bank.schedule(rng.moment(pay, 9, 16), self._incoming, main, money(inc), "TRANSFER_IN", "Dövlət Sosial Müdafiə Fondu",
                                   f"Pensiya {m:%m.%Y}")
                if rng.chance(0.8):
                    self.atm_event(days(pay, rng.randint(1, 3)), main, money(round(inc * rng.uniform(0.5, 0.85) / 10) * 10))
            elif c.employment == "SELF_EMPLOYED":
                for _ in range(rng.randint(1, 3)):
                    d = rng.date_between(m, last)
                    if ctx.is_workday(d):
                        self.bank.schedule(rng.moment(d, 10, 18), self._cash_in, main, money(inc * rng.uniform(0.3, 0.6)))
            elif rng.chance(0.6):
                d = rng.date_between(m, last)
                self.bank.schedule(rng.moment(d, 9, 21), self._incoming, main, rng.amount(30, 400, 5), "TRANSFER_IN",
                                   f"{rng.pick(data.SURNAMES)} {rng.pick(data.MALE)}", "Ailə yardımı")
            # card spending
            lam = min(5.0, max(0.5, inc / 650))
            scale = min(max(inc / 500, 0.5), 6.0)
            for _ in range(poisson(rng, lam)):
                d = rng.date_between(m, last)
                use_cc = cc is not None and rng.chance(0.4)
                self.purchase_event(d, cc if use_cc else main, scale)
            for _ in range(poisson(rng, 0.7)):
                d = rng.date_between(m, last)
                amt = money(max(round(inc * rng.uniform(0.08, 0.3) / 10) * 10, 20))
                self.atm_event(d, main, amt)
            # payments
            for ben in c.beneficiaries:
                if not ben["is_active"]:
                    continue
                if ben["_kind"] == "UTILITY" and rng.chance(0.2):
                    d = rng.date_between(m, min(days(m, 20), last))
                    self.bank.schedule(rng.moment(d, 9, 22), self._pay, main, ben, rng.amount(8, 90), "Kommunal ödəniş", "MB")
                elif ben["_kind"] != "UTILITY" and rng.chance(0.1):
                    d = rng.date_between(m, last)
                    self.bank.schedule(rng.moment(d, 9, 22), self._pay, main, ben, rng.amount(20, max(30, inc * 0.4), 5),
                                       rng.pick(("Köçürmə", "Borcun qaytarılması", "Hədiyyə", "Ailə xərcləri")), rng.pick(("MB", "IB")))
            if savings and rng.chance(0.35):
                d = rng.date_between(m, last)
                self.bank.schedule(rng.moment(d, 9, 22), self._internal, main, savings, money(max(inc * rng.uniform(0.05, 0.15), 10) // 5 * 5),
                                   "Əmanət hesabına köçürmə")
            if usd and rng.chance(0.12):
                d = rng.date_between(m, last)
                if ctx.is_workday(d):
                    self.bank.schedule(rng.moment(d, 10, 18), lambda t, a=main, b=usd, amt=rng.amount(50, 1000, 10): self.fx_deal(t, c, a, b, buy_amount=amt))
            if usd and rng.chance(0.04):
                d = rng.date_between(m, last)
                if ctx.is_workday(d):
                    self.bank.schedule(rng.moment(d, 10, 18), lambda t, a=usd, b=main, amt=rng.amount(50, 500, 10): self.fx_deal(t, c, a, b, sell_amount=amt))
            if c.segment in ("PREMIUM", "PRIVATE") and rng.chance(0.15):
                d = ctx.next_workday(rng.date_between(m, last))
                self.bank.schedule(rng.moment(d, 10, 17), self._cash_out, main, money(inc * rng.uniform(0.2, 0.6) // 10 * 10))

    def _employer_name(self, c: Cust) -> str:
        root, trade = self.rng.pick(data.COMPANY_ROOTS), self.rng.pick(data.COMPANY_TRADES)[0]
        c._employer_name = f'"{root} {trade}" MMC'
        return c._employer_name

    def _incoming(self, moment, acct, amount, ttype, payer, narrative):
        if acct.is_open(moment.date()):
            self.inbound(moment, acct, amount, ttype, payer, narrative)

    def _cash_in(self, moment, acct, amount):
        if acct.is_open(moment.date()):
            self.bank.post(acct, moment, "CREDIT", amount, "CASH_DEPOSIT", channel="BRANCH", narrative="Nağd mədaxil")

    def _cash_out(self, moment, acct, amount):
        if acct.is_open(moment.date()) and amount > 0:
            txn = self.bank.post(acct, moment, "DEBIT", amount, "CASH_WITHDRAWAL", channel="BRANCH", narrative="Kassadan nağd məxaric")
            if txn and acct.cust.kind != "IND":
                self.fee(moment, acct, "CASH_OUT_FEE", base=amount, narrative="Nağd çıxarış komissiyası")

    def _pay(self, moment, acct, ben, amount, purpose, channel):
        if ben.get("_target") is not None:
            ptype = "INTERNAL"
        elif ben["_kind"] == "FOREIGN":
            ptype = "SWIFT"
        elif ben["_kind"] == "TREASURY":
            ptype = "BUDGET"
        else:
            ptype = "AZIPS" if amount >= 40000 or self.rng.chance(0.08) else "XOHKS"
        budget = self.rng.pick(BUDGET_CODES) if ptype == "BUDGET" else None
        self.order(moment, acct, amount, ptype, budget[1] if budget else purpose, ben=ben, channel=channel, budget=budget)

    def _internal(self, moment, src, dst, amount, purpose):
        self.order(moment, src, amount, "INTERNAL", purpose, target=dst, channel="MB" if src.cust.kind == "IND" else "IB",
                   name=dst.cust.name)

    # ------------------------------------------------------------------------------------- businesses
    def _business(self, c: Cust) -> None:
        rng, ctx = self.rng, self.ctx
        main = c.main
        T = float(c.income)
        usd = next((a for a in c.accounts if a.ccy == "USD" and a.kind == "CURRENT"), None)
        eur = next((a for a in c.accounts if a.ccy == "EUR" and a.kind == "CURRENT"), None)
        retail = c.trade in RETAIL_TRADES
        suppliers = [b for b in c.beneficiaries if b["_kind"] in ("SUPPLIER", "INTERNAL") and b["is_active"]]
        foreign = [b for b in c.beneficiaries if b["_kind"] == "FOREIGN"]
        treasury = next((b for b in c.beneficiaries if b["_kind"] == "TREASURY"), None)
        for m in months_in_window():
            last = month_end(m)
            n_in = rng.randint(2, 4)
            share = (0.7 if retail else 1.0) * T * rng.uniform(0.85, 1.2) / n_in
            for _ in range(n_in):
                d = ctx.next_workday(rng.date_between(m, last))
                if d <= END:
                    payer = f'"{rng.pick(data.COMPANY_ROOTS)} {rng.pick(data.COMPANY_TRADES)[0]}" MMC'
                    self.bank.schedule(rng.moment(d, 9, 17), self._incoming, main, money(share * rng.uniform(0.5, 1.5)), "TRANSFER_IN", payer,
                                       f"Mal və xidmətlərin dəyəri, faktura {rng.digits(6)}")
            if retail:
                for wk in range(4):
                    d = ctx.next_workday(days(m, wk * 7 + rng.randint(0, 3)))
                    if d <= last:
                        self.bank.schedule(rng.moment(d, 16, 19), self._cash_in, main, money(T * 0.3 / 4 * rng.uniform(0.6, 1.4)))
            for a, ccy_share in ((usd, 0.15), (eur, 0.06)):
                if a and rng.chance(0.6):
                    d = ctx.next_workday(rng.date_between(m, last))
                    amt = money(T * ccy_share * rng.uniform(0.5, 1.5) / float(ctx.fx[a.ccy][START]))
                    self.bank.schedule(rng.moment(d, 10, 17), self._incoming_swift, a, amt)
            if suppliers:
                for _ in range(rng.randint(1, 3)):
                    d = ctx.next_workday(rng.date_between(m, last))
                    ben = rng.pick(suppliers)
                    amt = money(T * 0.55 / 3 * rng.uniform(0.3, 1.6))
                    self.bank.schedule(rng.moment(d, 9, 18), self._pay, main, ben, amt, rng.pick((
                        "Müqavilə üzrə ödəniş", "Mal-material dəyəri", "Xidmət haqqı", "İcarə haqqı", "Avans ödənişi")), "IB")
            for a in (usd, eur):
                if a and foreign and rng.chance(0.5):
                    d = ctx.next_workday(rng.date_between(m, last))
                    amt = money(T * 0.12 * rng.uniform(0.3, 1.2) / float(ctx.fx[a.ccy][START]))
                    self.bank.schedule(rng.moment(d, 9, 14), self._pay, a, rng.pick(foreign), amt, "Import contract payment", "IB")
            if usd and rng.chance(0.25):
                d = ctx.next_workday(rng.date_between(m, last))
                self.bank.schedule(rng.moment(d, 10, 16), lambda t, s=usd, b=main: self.fx_deal(t, c, s, b, sell_amount=money(s.available * Decimal("0.4"))))
            if treasury:
                d = ctx.next_workday(m.replace(day=18))
                for code in rng.sample(BUDGET_CODES, rng.randint(1, 2)):
                    amt = money(T * rng.uniform(0.01, 0.04))
                    self.bank.schedule(rng.moment(d, 10, 17), self._budget, main, treasury, amt, code)
            if c.staff:
                d = ctx.next_workday(m.replace(day=26)) if m.replace(day=26) <= END else None
                if d:
                    for emp in c.staff:
                        amt = money(float(emp.income) * rng.uniform(0.98, 1.02))
                        self.bank.schedule(at(d, 11, rng.randint(0, 59)), self._payroll, main, emp, amt, m)
            if retail and rng.chance(0.3):
                d = ctx.next_workday(rng.date_between(m, last))
                self.bank.schedule(rng.moment(d, 10, 16), self._cash_out, main, money(T * rng.uniform(0.02, 0.06) // 10 * 10))
            if main.cards:
                for _ in range(rng.randint(0, 4)):
                    self.purchase_event(rng.date_between(m, last), main, 3.0, online_bias=0.3)

    def _incoming_swift(self, moment, acct, amount):
        if acct.is_open(moment.date()) and amount > 0:
            payer = f"{self.rng.pick(('Global', 'Euro', 'Atlas', 'Delta', 'Prime'))} {self.rng.pick(('Trading', 'Logistics', 'Group'))} Ltd"
            self.inbound(moment, acct, amount, "SWIFT_IN", payer, "Payment for goods under contract", system="SWIFT")

    def _budget(self, moment, acct, ben, amount, code):
        self.order(moment, acct, amount, "BUDGET", f"{code[1]} – {moment:%m.%Y}", ben=ben, channel="IB", budget=code)

    def _payroll(self, moment, acct, emp: Cust, amount, month):
        if emp.main and emp.main.is_open(moment.date()):
            o = self.order(moment, acct, amount, "INTERNAL", f"Əmək haqqı {month:%m.%Y}", target=emp.main, channel="IB", name=emp.name)
            if o and o["status"] == "REJECTED":
                # payroll fell through: the employee is paid from another bank account of the company
                self.inbound(moment + timedelta(hours=3), emp.main, amount, "SALARY_IN", acct.cust.name, f"Əmək haqqı {month:%m.%Y}")

    # ------------------------------------------------------------------------------------- month end
    def _month_end(self) -> None:
        for m in months_in_window():
            last = month_end(m)
            if last > END:
                continue
            self.bank.schedule(at(last, 22, 0), self._close_month, last)

    def _close_month(self, moment: datetime, last: date) -> None:
        first = last.replace(day=1)
        for acct in list(self.bank.accounts):
            if not acct.is_open(last) or acct.dormant:
                continue
            kind = acct.kind
            if kind == "SAVINGS":
                self._accrue(acct, last, capitalize=True, base=acct.balance, day_count=(last - max(first, acct.row["opened_date"])).days + 1)
            elif kind == "TERM_DEPOSIT" and acct.term and acct.term["_principal"] and acct.balance > 0:
                term = acct.term
                start = max(first, term["start_date"])
                if start > last:
                    continue
                accrued = self._accrue(acct, last, capitalize=False, base=acct.balance, day_count=(last - start).days + 1)
                term["_accrued"] = term.get("_accrued", ZERO) + accrued
                freq = term["interest_payment_frequency"]
                if freq == "MONTHLY" or (freq == "QUARTERLY" and last.month % 3 == 0):
                    self._pay_interest(acct, term, moment)
            elif kind == "CURRENT" and acct.overdraft and acct.balance < 0:
                interest = money(-acct.balance * acct.overdraft["annual_rate"] * Decimal(last.day) / Decimal(365))
                self.bank.post(acct, moment, "DEBIT", interest, "INTEREST_CHARGE", force=True, narrative=f"Overdraft faizi {last:%m.%Y}")
            if acct.row["opened_date"] <= first:
                if acct.product in ("CA_BIZ", "CA_IE") and kind == "CURRENT" and acct is acct.cust.main:
                    self.fee(moment, acct, "ACC_MAINT", narrative=f"Hesaba xidmət haqqı {last:%m.%Y}")
                if kind == "CARD":
                    for card in acct.cards:
                        if card["_from"] <= first and card["_to"] >= last and card["activated_at"] and card["is_primary"]:
                            prod = card["_product"]
                            if prod == "DC_GOLD":
                                self.fee(moment, acct, "CARD_MONTHLY", product=prod, narrative=f"Kart xidməti {last:%m.%Y} *{card['masked_pan'][-4:]}")
                            elif card["issued_date"].month == last.month and card["issued_date"] < first:
                                self.fee(moment, acct, "CARD_ANNUAL", product=prod, narrative=f"Kartın illik xidmət haqqı *{card['masked_pan'][-4:]}")

    def _accrue(self, acct: Acct, on: date, capitalize: bool, base: Decimal, day_count: int) -> Decimal:
        if base <= 0 or acct.rate <= 0 or (id(acct), on) in self.accrued_on:
            return ZERO
        self.accrued_on.add((id(acct), on))
        accrued = money(base * acct.rate * Decimal(day_count) / Decimal(365))
        if accrued <= 0:
            return ZERO
        biz = acct.cust.kind != "IND"
        tax = money(accrued * Decimal("0.10")) if biz else ZERO
        self.db.add("interest_accrual", at(on, 22, 5), account_id=acct.id, accrual_date=on, balance_base=money(base), annual_rate=acct.rate,
                    accrued_amount=accrued, withholding_tax_amount=tax, is_capitalized=capitalize)
        if capitalize:
            m = at(on, 22, 5)
            self.bank.post(acct, m, "CREDIT", accrued, "INTEREST_CREDIT", narrative=f"Faiz kapitallaşması {on:%m.%Y}")
            if tax:
                self.bank.post(acct, m, "DEBIT", tax, "TAX_WITHHOLDING", force=True, narrative="Faiz gəlirindən vergi (10%)")
        return accrued

    def _pay_interest(self, acct: Acct, term: dict, moment: datetime) -> None:
        amount = term.pop("_accrued", ZERO)
        if amount <= 0:
            return
        target = term["_payout"] if term["_payout"] and term["_payout"].is_open(moment.date()) else acct
        self.bank.post(target, moment + timedelta(minutes=10), "CREDIT", amount, "INTEREST_CREDIT",
                       narrative=f"Əmanət üzrə faiz ödənişi ({acct.row['account_number']})")
        if acct.cust.kind != "IND":
            self.bank.post(target, moment + timedelta(minutes=10), "DEBIT", money(amount * Decimal("0.10")), "TAX_WITHHOLDING", force=True,
                           narrative="Faiz gəlirindən vergi (10%)")

    # ------------------------------------------------------------------------------------- term deposits
    def _term_deposits(self) -> None:
        for acct in self.bank.accounts:
            t = acct.term
            if t and START <= t["maturity_date"] <= END:
                self.bank.schedule(at(t["maturity_date"], 8, 30), self._mature, acct)

    def _mature(self, moment: datetime, acct: Acct) -> None:
        t = acct.term
        d = moment.date()
        start = max(t["start_date"], d.replace(day=1))
        accrued = self._accrue(acct, d, capitalize=False, base=acct.balance, day_count=max((d - start).days, 0))
        t["_accrued"] = t.get("_accrued", ZERO) + accrued
        if t["auto_rollover"]:
            total = t.pop("_accrued", ZERO)
            if total > 0:
                self.bank.post(acct, moment, "CREDIT", total, "INTEREST_CREDIT", narrative="Faizin əsas məbləğə əlavə edilməsi (avtomatik uzadılma)")
            t["start_date"], t["maturity_date"] = d, add_months(d, t["term_months"])
            t["updated_at"], t["updated_by"] = moment, "seed"
            return
        self._pay_interest(acct, t, moment)
        payout = t["_payout"]
        if payout and payout.is_open(d) and acct.balance > 0:
            self.order(moment + timedelta(minutes=20), acct, acct.balance, "INTERNAL", "Əmanət müddətinin bitməsi – əsas məbləğin qaytarılması",
                       target=payout, channel="BRANCH", name=acct.cust.name)
            self.bank.schedule(moment + timedelta(hours=1), self._close_account, acct, "MATURED")

    def _close_account(self, moment: datetime, acct: Acct, reason: str) -> None:
        if acct.balance != 0 or acct.blocked != 0:
            return
        acct.row["status"], acct.row["closed_date"] = "CLOSED", moment.date()
        acct.row["updated_at"], acct.row["updated_by"] = moment, "seed"
        self.db.add("account_status_history", moment, account_id=acct.id, from_status="ACTIVE", to_status="CLOSED", changed_at=moment, reason_code=reason)

    # ------------------------------------------------------------------------------------- credit cards
    def _credit_cards(self) -> None:
        for acct in self.bank.accounts:
            cl = acct.credit_line
            if not cl:
                continue
            for m in months_in_window():
                bill = m.replace(day=cl["billing_day"])
                if bill >= max(START, add_months(cl["effective_from"], 1)) and bill <= END:
                    self.bank.schedule(at(bill, 23, 30), self._bill, acct)
            acct.behaviour = self.rng.weighted({"FULL": 45, "MIN": 30, "PARTIAL": 18, "NONE": 7})
            acct.statements = []

    def _bill(self, moment: datetime, acct: Acct) -> None:
        cl = acct.credit_line
        d = moment.date()
        prev = acct.statements[-1] if acct.statements else None
        start = days(prev["period_end"], 1) if prev else max(add_months(d, -1), cl["effective_from"])
        period_txns = [t for t in acct.txns if start <= t["transaction_date"] <= d]
        purchases = sum((t["amount"] for t in period_txns if t["direction"] == "DEBIT" and t["transaction_type_id"] != self.ctx.ttype["INTEREST_CHARGE"]["transaction_type_id"]), ZERO)
        payments = sum((t["amount"] for t in period_txns if t["direction"] == "CREDIT"), ZERO)
        interest = ZERO
        if prev and prev["paid_amount"] < prev["closing_balance"] and prev["closing_balance"] > 0:
            unpaid = prev["closing_balance"] - prev["paid_amount"]
            interest = money(unpaid * cl["annual_rate"] / 12)
            if interest > 0:
                self.bank.post(acct, moment - timedelta(minutes=5), "DEBIT", interest, "INTEREST_CHARGE", force=True,
                               narrative=f"Kredit kartı üzrə faiz {d:%m.%Y}")
        opening = prev["closing_balance"] if prev else max(-(acct.balance + payments - purchases - interest), ZERO)
        closing = money(max(-acct.balance, Decimal("-999999")))
        minimum = min(max(closing * cl["min_payment_percent"] / 100, min(Decimal(20), closing)), closing) if closing > 0 else ZERO
        due = days(d, cl["grace_period_days"] - 30)
        st = self.db.add("card_billing_statement", moment, card_credit_line_id=cl["card_credit_line_id"], period_start=start, period_end=d,
                         due_date=due, opening_balance=money(opening), total_purchases=money(purchases), total_payments=money(payments),
                         interest_charged=interest, closing_balance=closing, minimum_payment=money(minimum), paid_amount=ZERO,
                         status="OPEN" if closing > 0 else "PAID")
        acct.statements.append(st)
        if closing > 0:
            pay_day = days(due, -self.rng.randint(0, 6))
            self.bank.schedule(at(pay_day, self.rng.randint(9, 20), self.rng.randint(0, 59)), self._repay_card, acct, st)
            self.bank.schedule(at(due, 23, 50), self._card_due, acct, st)

    def _repay_card(self, moment: datetime, acct: Acct, st: dict) -> None:
        c, rng = acct.cust, self.rng
        b = acct.behaviour
        want = {"FULL": st["closing_balance"], "MIN": st["minimum_payment"], "PARTIAL": money(st["closing_balance"] * Decimal(str(rng.uniform(0.2, 0.7)))),
                "NONE": ZERO}[b]
        if b == "NONE" and rng.chance(0.4):
            want = st["minimum_payment"]
        src = c.main
        if want <= 0 or not src or not src.is_open(moment.date()):
            return
        want = min(want, max(src.available, ZERO))
        if want < Decimal(1):
            return
        o = self.order(moment, src, money(want), "INTERNAL", "Kredit kartı borcunun ödənilməsi", target=acct, channel="MB", name=c.name)
        if o and o["status"] == "EXECUTED":
            st["paid_amount"] = min(st["paid_amount"] + o["amount"], st["closing_balance"])

    def _card_due(self, moment: datetime, acct: Acct, st: dict) -> None:
        if st["paid_amount"] >= st["closing_balance"]:
            st["status"] = "PAID"
        elif st["paid_amount"] >= st["minimum_payment"]:
            st["status"] = "PARTIALLY_PAID"
        else:
            st["status"] = "OVERDUE"
        st["updated_at"], st["updated_by"] = moment, "seed"

    # ------------------------------------------------------------------------------------- standing orders
    def _standing_orders(self) -> None:
        rng = self.rng
        for so in self.ctx.standing_orders:
            if so["status"] == "PAUSED":
                continue
            stop = so["end_date"] or END
            if so["status"] == "CANCELLED":
                stop = min(stop, rng.date_between(START, END))
            d = so["start_date"]
            step = {"WEEKLY": 0, "MONTHLY": 1, "QUARTERLY": 3}[so["frequency"]]
            nxt = None
            while d <= stop:
                run = d if so["frequency"] == "WEEKLY" else d.replace(day=min(so["execution_day"], 28))
                if START <= run <= min(stop, END):
                    self.bank.schedule(at(run, 7, 30), self._run_so, so)
                elif run > END and nxt is None:
                    nxt = run
                d = days(d, 7) if step == 0 else add_months(d, step)
            if so["status"] == "ACTIVE":
                so["next_execution_date"] = nxt or (add_months(END, 1).replace(day=min(so["execution_day"], 28)) if so["frequency"] != "WEEKLY" else days(END, 3))

    def _run_so(self, moment: datetime, so: dict) -> None:
        c, ben = so["_cust"], so["_ben"]
        self._pay(moment, c.main, ben, so["amount"], f"Daimi tapşırıq: {so['purpose']}", "API")

    # ------------------------------------------------------------------------------------- special cases
    def _special_cases(self) -> None:
        """Dormancy, court-ordered freezes and tax holds, and AML scenarios (structuring, large cash, rapid movement)."""
        rng, ctx = self.rng, self.ctx
        for acct in self.bank.accounts:
            if acct.dormant:
                when = at(date(2026, 2, 1), 2, 0)
                acct.row["status"] = "DORMANT"
                self.db.add("account_status_history", when, account_id=acct.id, from_status="ACTIVE", to_status="DORMANT", changed_at=when,
                            reason_code="NO_ACTIVITY_12M")
        inds = [c for c in self.customers if c.kind == "IND" and c.main]
        bizs = [c for c in self.customers if c.kind != "IND" and c.main]
        for c in rng.sample(inds, 4) + rng.sample(bizs, 2):
            d = rng.date_between(date(2026, 2, 1), date(2026, 11, 1))
            self.bank.schedule(at(d, 11, 0), self._court_hold, c.main, rng.chance(0.5))
        self.structurers = rng.sample(inds, 3)
        for c in self.structurers:
            start = rng.date_between(date(2026, 3, 1), date(2026, 10, 1))
            for i in range(rng.randint(3, 5)):
                d = ctx.next_workday(days(start, i * rng.randint(1, 2)))
                self.bank.schedule(rng.moment(d, 10, 17), self._cash_in, c.main, money(rng.uniform(8500, 9950)))
        self.movers = rng.sample(inds, 2)
        for c in self.movers:
            d = ctx.next_workday(rng.date_between(date(2026, 4, 1), date(2026, 11, 20)))
            amt = money(rng.uniform(55000, 120000))
            self.bank.schedule(at(d, 10, 5), self._incoming, c.main, amt, "TRANSFER_IN", f"{rng.pick(('Global', 'Prime'))} Holding Ltd", "Investment return")
            target = rng.pick(bizs).main
            self.bank.schedule(at(d, 15, 40), self._internal, c.main, target, money(amt * Decimal("0.9")), "Borc müqaviləsi üzrə")
        self.cash_heavy = [c for c in bizs if c.trade in RETAIL_TRADES and float(c.income) > 300000]
        for c in rng.sample(bizs, 3):
            d = ctx.next_workday(rng.date_between(date(2026, 1, 15), date(2026, 11, 30)))
            self.bank.schedule(rng.moment(d, 11, 17), self._cash_in, c.main, money(rng.uniform(21000, 60000)))

    def _court_hold(self, moment: datetime, acct: Acct, freeze: bool) -> None:
        rng = self.rng
        amount = money(max(acct.balance * Decimal(str(rng.uniform(0.3, 1.0))), 50))
        kind = rng.pick(("COURT_ORDER", "TAX_AUTHORITY"))
        h = self.bank.hold(acct, moment, amount, kind, legal=f"{'Məhkəmə qərarı' if kind == 'COURT_ORDER' else 'DVX sərəncamı'} №{rng.digits(4)}/{moment.year}",
                           reason="İcra icraatı üzrə həbs" if kind == "COURT_ORDER" else "Vergi borcu üzrə məhdudiyyət")
        if freeze:
            acct.frozen = True
            acct.row["status"] = "FROZEN"
            self.db.add("account_status_history", moment, account_id=acct.id, from_status="ACTIVE", to_status="FROZEN", changed_at=moment,
                        reason_code=kind)
        if rng.chance(0.5):
            self.bank.schedule(moment + timedelta(days=rng.randint(10, 60)), self._lift, acct, h, freeze)

    def _lift(self, moment: datetime, acct: Acct, h: dict, freeze: bool) -> None:
        self.bank.release(h, moment, "RELEASED")
        if freeze:
            acct.frozen = False
            acct.row["status"] = "ACTIVE"
            self.db.add("account_status_history", moment, account_id=acct.id, from_status="FROZEN", to_status="ACTIVE", changed_at=moment,
                        reason_code="RESTRICTION_LIFTED")


def link_payroll(rng, customers: list[Cust]) -> None:
    """About a fifth of employed individuals are paid by one of the bank's larger business customers."""
    employers = [c for c in customers if c.kind == "LE" and c.accounts and float(c.income) > 150000]
    if not employers:
        return
    for c in customers:
        if c.kind == "IND" and c.accounts and c.employment == "EMPLOYED" and rng.chance(0.2):
            emp = rng.pick(employers)
            budget = float(emp.income) * 0.25 - sum(float(s.income) for s in emp.staff)
            if budget > float(c.income):
                c.employer = emp
                emp.staff.append(c)

