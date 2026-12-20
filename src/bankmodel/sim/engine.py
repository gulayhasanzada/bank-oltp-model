"""Posting engine of the simulator: the same business invariants as the seed, but against live database state.

Every posting updates the in-memory balance, writes the account transaction with a consecutive balance_after,
a balanced journal entry (via ledger.posting_rule) and, at end of day, the daily balance row; account_balance is
rewritten for each touched account whenever the write buffer is flushed.
"""

from __future__ import annotations

import heapq
from datetime import date, datetime, timedelta
from decimal import Decimal

from bankmodel.seed.activity import DECLINE_TEXT
from bankmodel.seed.bank import Acct
from bankmodel.seed.core import ZERO, Rng, at, money, rate
from bankmodel.seed.finalize import COUNTER
from bankmodel.sim.state import State, stable
from bankmodel.sim.writer import Writer


class Engine:
    def __init__(self, state: State, writer: Writer, rng: Rng):
        self.st, self.ref, self.w, self.rng = state, state.ref, writer, rng
        self.day: date | None = None
        self.queue: list = []
        self.seq = 0
        self.turnover: dict = {}  # account_id -> [acct, debit, credit]
        self.touched: dict = {}  # account_id -> acct whose account_balance must be rewritten
        self.card_day: dict[tuple, Decimal] = {}
        self.stats: dict[str, int] = {}

    # ---- counters and calendar -------------------------------------------------------
    def next(self, name: str) -> int:
        self.st.counters[name] = self.st.counters.get(name, 0) + 1
        return self.st.counters[name]

    def count(self, what: str, n: int = 1) -> None:
        self.stats[what] = self.stats.get(what, 0) + n

    # ---- event queue (one business day) -------------------------------------------------
    def schedule(self, moment: datetime, fn, *args) -> None:
        """Queue an event of the current day; later days pick up their work from the persisted state instead."""
        if self.day is None or moment.date() != self.day:
            return
        self.seq += 1
        heapq.heappush(self.queue, (moment, self.seq, fn, args))

    def pop(self):
        return heapq.heappop(self.queue) if self.queue else None

    # ---- posting -------------------------------------------------------------------------
    def post(self, acct: Acct, moment: datetime, direction: str, amount: Decimal, ttype: str, *, channel: str | None = None,
             narrative: str | None = None, force: bool = False, original: tuple[str, Decimal] | None = None, value_date: date | None = None,
             extra_lines: list | None = None, **links) -> dict | None:
        amount = money(amount)
        if amount <= 0:
            return None
        if direction == "DEBIT" and not force and (amount > acct.available or acct.frozen):
            return None
        if acct.last_moment and moment <= acct.last_moment:
            moment = acct.last_moment + timedelta(seconds=1)
        acct.balance += amount if direction == "CREDIT" else -amount
        ref = self.ref
        row = self.w.add(
            "account_transaction", moment, account_id=acct.id, transaction_type_id=ref.ttype[ttype]["transaction_type_id"],
            channel_id=ref.channel[channel]["channel_id"] if channel else None,
            original_currency_id=ref.currency[original[0]]["currency_id"] if original else None,
            original_amount=money(original[1]) if original else None, transaction_date=moment.date(), value_date=value_date or moment.date(),
            posted_at=moment, direction=direction, amount=amount, balance_after=acct.balance,
            reference_number=f"FT{moment:%y%m%d}{self.next('ref'):07d}", narrative=narrative[:255] if narrative else None, status="POSTED", **links)
        acct.last_moment = moment
        if acct.credit_line:  # running totals of the open billing period
            if direction == "CREDIT":
                acct.cc_payments = getattr(acct, "cc_payments", ZERO) + amount
            elif ttype != "INTEREST_CHARGE":
                acct.cc_purchases = getattr(acct, "cc_purchases", ZERO) + amount
        t = self.turnover.setdefault(acct.id, [acct, ZERO, ZERO])
        t[1 if direction == "DEBIT" else 2] += amount
        self.touched[acct.id] = acct
        self._journal(row, acct, ttype, extra_lines)
        self.count("transactions")
        return row

    def reverse(self, original: dict, acct: Acct, moment: datetime, narrative: str) -> dict | None:
        direction = "CREDIT" if original["direction"] == "DEBIT" else "DEBIT"
        self.w.update("account_transaction", original, moment, status="REVERSED")
        entry = original.get("_entry")
        if entry is not None:
            self.w.update("journal_entry", entry, moment, status="REVERSED")
        return self.post(acct, moment, direction, original["amount"], "REVERSAL", force=True, narrative=narrative,
                         reversed_account_transaction_id=original["account_transaction_id"],
                         reversed_account_transaction_date=original["transaction_date"])

    # ---- general ledger ---------------------------------------------------------------------
    def _counter(self, ttype: str, acct: Acct, extra) -> str:
        if extra and len(extra[0]) == 2:
            return extra[0][1]
        if ttype in ("LOAN_DISBURSEMENT", "LOAN_REPAYMENT"):
            return "1300" if acct.cust.kind == "IND" else "1310"
        if ttype == "INTEREST_CHARGE":
            return "4110" if acct.credit_line else "4100"
        return COUNTER[ttype]

    def _rule(self, ttype: str, acct: Acct, txn: dict, counter: str) -> None:
        ref = self.ref
        tt = ref.ttype[ttype]
        key = (tt["transaction_type_id"], acct.row["product_id"])
        if key in ref.posting_rules:
            return
        debit_first = tt["direction"] == "DEBIT" or (tt["direction"] == "BOTH" and txn["direction"] == "DEBIT")
        dr, cr = (acct.gl, counter) if debit_first else (counter, acct.gl)
        ref.posting_rules[key] = self.w.add(
            "posting_rule", at(self.day, 0, 1), transaction_type_id=tt["transaction_type_id"], product_id=acct.row["product_id"],
            debit_gl_account_id=ref.gl[dr]["gl_account_id"], credit_gl_account_id=ref.gl[cr]["gl_account_id"], effective_from=self.day,
            description=f"{tt['name']} – {acct.product}" + (" (kredit istiqamətində tərəflər yer dəyişir)" if tt["direction"] == "BOTH" else ""))

    def _journal(self, txn: dict, acct: Acct, ttype: str, extra) -> None:
        ref = self.ref
        counter = self._counter(ttype, acct, extra)
        self._rule(ttype, acct, txn, counter)
        d = txn["transaction_date"]
        period = self.period(d)
        entry = self.w.add("journal_entry", txn["posted_at"], accounting_period_id=period["accounting_period_id"],
                           account_transaction_id=txn["account_transaction_id"], account_transaction_date=d,
                           entry_number=f"JE{d:%y}{self.next('je'):08d}", entry_date=d,
                           description=(txn["narrative"] or ref.ttype[ttype]["name"])[:255], status="POSTED", posted_at=txn["posted_at"])
        txn["_entry"] = entry
        side = txn["direction"]
        other = "CREDIT" if side == "DEBIT" else "DEBIT"
        lines = [(side, acct.gl, txn["amount"])]
        explicit = [x for x in (extra or []) if len(x) == 3]
        lines += explicit if explicit else [(other, counter, txn["amount"])]
        azn = [ref.to_azn(a, acct.ccy) for _, _, a in lines]
        drift = sum(a for (s, _, _), a in zip(lines, azn) if s == "DEBIT") - sum(a for (s, _, _), a in zip(lines, azn) if s == "CREDIT")
        if drift:
            azn[-1] += drift if lines[-1][0] == "CREDIT" else -drift
        for n, ((s, code, amount), a) in enumerate(zip(lines, azn), 1):
            self.w.add("journal_entry_line", txn["posted_at"], journal_entry_id=entry["journal_entry_id"], gl_account_id=ref.gl[code]["gl_account_id"],
                       currency_id=acct.row["currency_id"], branch_id=acct.row["branch_id"], entry_date=d, line_number=n, side=s, amount=amount,
                       amount_azn=max(a, Decimal("0.01")))

    def period(self, d: date) -> dict:
        code = f"{d:%Y-%m}"
        p = self.ref.periods.get(code)
        if p is None:
            first = d.replace(day=1)
            last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
            p = self.w.add("accounting_period", at(first, 0, 1), period_code=code, start_date=first, end_date=last, status="OPEN", closed_at=None)
            self.ref.periods[code] = p
        return p

    # ---- holds ----------------------------------------------------------------------------------
    def hold(self, acct: Acct, moment: datetime, amount: Decimal, hold_type: str, *, auth: dict | None = None, expires: datetime | None = None,
             legal: str | None = None, reason: str | None = None) -> dict:
        acct.blocked += amount
        self.touched[acct.id] = acct
        h = self.w.add("hold", moment, account_id=acct.id, card_authorization_id=auth["card_authorization_id"] if auth else None,
                       card_authorization_date=auth["authorization_date"] if auth else None, hold_type=hold_type, amount=money(amount),
                       placed_at=moment, expires_at=expires, legal_document_reference=legal, reason=reason, status="ACTIVE")
        h["_acct"] = acct
        self.st.holds.append(h)
        return h

    def release(self, h: dict, moment: datetime, status: str = "RELEASED") -> None:
        if h["status"] != "ACTIVE":
            return
        acct = h["_acct"]
        acct.blocked -= h["amount"]
        self.touched[acct.id] = acct
        self.w.update("hold", h, moment, status=status, released_at=moment)

    # ---- fees -------------------------------------------------------------------------------------
    def fee(self, moment: datetime, acct: Acct, code: str, base: Decimal | None = None, narrative: str | None = None,
            product: str | None = None) -> None:
        amt = self.ref.fee_amount(product or acct.product, code, base)
        if not amt:
            return
        if acct.ccy != "AZN":
            amt = self.ref.convert(amt, "AZN", acct.ccy)
        row = self.w.add("account_fee_charge", moment, account_id=acct.id, fee_type_id=self.ref.fee_type[code]["fee_type_id"],
                         charge_date=moment.date(), amount=amt, status="PENDING")
        if acct.cust.segment in ("PRIVATE", "CORPORATE") and self.rng.chance(0.3):
            row["status"], row["waiver_reason"] = "WAIVED", "Seqment üzrə güzəşt"
            return
        txn = self.post(acct, moment + timedelta(seconds=30), "DEBIT", amt, "FEE_CHARGE", narrative=narrative or self.ref.fee_type[code]["name"])
        if txn:
            row["status"] = "CHARGED"
            row["account_transaction_id"], row["account_transaction_date"] = txn["account_transaction_id"], txn["transaction_date"]
            if self.rng.chance(0.01):
                self.schedule(moment + timedelta(hours=self.rng.randint(1, 6)), self._refund_fee, row, txn, acct)

    def _refund_fee(self, moment: datetime, row: dict, txn: dict, acct: Acct) -> None:
        if self.reverse(txn, acct, moment, "Komissiyanın geri qaytarılması (müştəri şikayəti)"):
            self.w.update("account_fee_charge", row, moment, status="REFUNDED")

    # ---- payments ------------------------------------------------------------------------------------
    def inbound(self, moment: datetime, acct: Acct, amount: Decimal, ttype: str, payer: str, narrative: str, system: str | None = None,
                original: tuple | None = None) -> dict | None:
        system = system or ("AZIPS" if amount >= 40000 else "XOHKS")
        txn = self.post(acct, moment, "CREDIT", amount, ttype, narrative=narrative, original=original)
        if txn:
            payer_bank = self.rng.pick(self.ref.foreign_banks if system == "SWIFT" else self.ref.banks)
            self.w.add("payment_message", moment, direction="INBOUND", payment_system=system,
                       message_type="MT103" if system == "SWIFT" else "pacs.008", message_reference=f"IN{moment:%y%m%d}{self.next('msg'):06d}",
                       exchanged_at=moment - timedelta(minutes=self.rng.randint(1, 30)), status="PROCESSED",
                       payload={"debtor": payer, "debtor_agent": payer_bank["bic"], "creditor_iban": acct.iban,
                                "amount": str(original[1] if original else amount), "currency": original[0] if original else acct.ccy,
                                "remittance_info": narrative})
        return txn

    def order(self, moment: datetime, acct: Acct, amount: Decimal, ptype: str, purpose: str, *, ben: dict | None = None,
              target: Acct | None = None, channel: str = "MB", name: str | None = None, budget: tuple | None = None) -> dict | None:
        """Create a payment order and run it through its status flow; execution waits for the value date."""
        d = moment.date()
        if not acct.is_open(d):
            return None
        rng, ref = self.rng, self.ref
        amount = money(amount)
        target = target or (ben.get("_target") if ben else None)
        if target is not None and (not target.is_open(d) or target is acct):
            return None
        bank_row = ref.own_bank if target else (ben.get("_bank") if ben else None)
        ben_name = name or (ben["beneficiary_name"] if ben else target.cust.name)
        order = self.w.add(
            "payment_order", moment, debit_account_id=acct.id, beneficiary_id=ben["beneficiary_id"] if ben else None,
            beneficiary_bank_id=bank_row["bank_directory_id"] if bank_row else None, currency_id=ref.currency[acct.ccy]["currency_id"],
            channel_id=ref.channel[channel]["channel_id"], order_number=f"PO{moment:%y%m%d}{self.next('order'):06d}", payment_type=ptype,
            amount=amount, value_date=d, purpose=purpose[:255], budget_classification_code=budget[0] if budget else None,
            budget_level_code="1" if budget else None, beneficiary_name=ben_name[:255],
            beneficiary_iban=(target.iban if target else ben.get("iban") if ben else None),
            beneficiary_account_number=ben.get("account_number") if ben and not target else None,
            beneficiary_tax_id=(ben.get("tax_id") if ben else None), charge_bearer=rng.weighted({"SHA": 70, "OUR": 25, "BEN": 5}) if ptype == "SWIFT" else None,
            priority="URGENT" if ptype == "AZIPS" and rng.chance(0.2) else "NORMAL", submitted_at=moment, executed_at=None, status="CREATED")
        order["_acct"], order["_target"] = acct, target
        self.count("payment_orders")
        self._status(order, None, "CREATED", moment)
        t = moment
        if acct.cust.kind != "IND" and channel in ("IB", "API") and ptype != "INTERNAL":
            t = self._status(order, "CREATED", "PENDING_APPROVAL", t, minutes=rng.randint(1, 20))
        if rng.chance(0.008):
            self._status(order, order["status"], "CANCELLED", t, minutes=rng.randint(5, 240), reason="CUSTOMER_REQUEST")
            return order
        if amount > acct.available or acct.frozen:
            self._status(order, order["status"], "REJECTED", t, minutes=1, reason="INSUFFICIENT_FUNDS" if not acct.frozen else "ACCOUNT_FROZEN")
            return order
        if ptype == "SWIFT":
            t = self._status(order, order["status"], "SCREENING", t, minutes=rng.randint(1, 10))
            hits = self.screen(None, ben_name, t, lists=("OFAC", "EU", "UN"), order=order)
            if hits:
                t = t + timedelta(hours=rng.randint(2, 20))
        value = d
        if ptype in ("AZIPS", "XOHKS", "SWIFT", "BUDGET"):
            cutoff = 17 if ptype != "SWIFT" else 15
            if not ref.is_workday(value) or t.hour >= cutoff:
                value = ref.next_workday(value + timedelta(days=1))
        order["value_date"] = value
        if value != d or t.date() != d:
            if ptype != "INTERNAL":
                self._status(order, order["status"], "SENT", t, minutes=2)
            self.st.pending_orders.append(order)  # executed on its value date
            return order
        self.schedule(t, self.execute, order)
        return order

    def _status(self, order: dict, frm, to, moment: datetime, minutes: int = 0, reason=None) -> datetime:
        t = moment + timedelta(minutes=minutes)
        if frm is None:
            order["status"] = to
        else:
            self.w.update("payment_order", order, t, status=to)
        self.w.add("payment_status_history", t, payment_order_id=order["payment_order_id"], from_status=frm, to_status=to, changed_at=t,
                   reason_code=reason)
        return t

    def execute(self, moment: datetime, order: dict) -> None:
        acct, target, ptype = order["_acct"], order["_target"], order["payment_type"]
        if order["status"] in ("EXECUTED", "REJECTED", "CANCELLED", "RETURNED"):
            return
        ttype = {"INTERNAL": "INTERNAL_TRANSFER", "SWIFT": "SWIFT_OUT", "BUDGET": "BUDGET_PAYMENT"}.get(ptype, "TRANSFER_OUT")
        if ptype == "INTERNAL" and (target is None or not target.is_open(moment.date())):
            self._status(order, order["status"], "REJECTED", moment, reason="BENEFICIARY_ACCOUNT_CLOSED")
            return
        txn = self.post(acct, moment, "DEBIT", order["amount"], ttype, narrative=f"{order['purpose']} – {order['beneficiary_name']}",
                        value_date=order["value_date"], payment_order_id=order["payment_order_id"])
        if not txn:
            self._status(order, order["status"], "REJECTED", moment, reason="INSUFFICIENT_FUNDS")
            return
        if ptype == "INTERNAL":
            amount = order["amount"] if target.ccy == acct.ccy else self.ref.convert(order["amount"], acct.ccy, target.ccy)
            self.post(target, moment, "CREDIT", amount, "INTERNAL_TRANSFER", narrative=f"{order['purpose']} – {acct.cust.name}",
                      payment_order_id=order["payment_order_id"], original=(acct.ccy, order["amount"]) if target.ccy != acct.ccy else None)
            self._status(order, order["status"], "EXECUTED", moment)
            self.w.update("payment_order", order, moment, executed_at=moment)
        else:
            sent = moment if order["status"] == "SENT" else self._status(order, order["status"], "SENT", moment)
            system = "AZIPS" if ptype in ("AZIPS", "BUDGET") else ptype
            self.w.add("payment_message", sent, payment_order_id=order["payment_order_id"], direction="OUTBOUND", payment_system=system,
                       message_type="MT103" if ptype == "SWIFT" else "pacs.008", message_reference=f"OUT{sent:%y%m%d}{self.next('msg'):06d}",
                       exchanged_at=sent, status="ACKNOWLEDGED",
                       payload={"order_number": order["order_number"], "debtor_iban": acct.iban, "creditor": order["beneficiary_name"],
                                "creditor_account": order["beneficiary_iban"] or order["beneficiary_account_number"],
                                "amount": str(order["amount"]), "currency": acct.ccy})
            done = sent + timedelta(minutes=self.rng.randint(2, 90) if ptype != "SWIFT" else self.rng.randint(60, 600))
            done = min(done, at(moment.date(), 23, 58))
            self._status(order, "SENT", "EXECUTED", done)
            self.w.update("payment_order", order, done, executed_at=done)
            if ptype in ("AZIPS", "XOHKS", "SWIFT"):
                self.st.recent_orders.append(order)
        if acct.cust.kind != "IND" and ptype == "AZIPS":
            self.fee(moment, acct, "DOMESTIC_FEE", base=order["amount"], narrative=f"Köçürmə komissiyası {order['order_number']}")
        if ptype == "SWIFT":
            self.fee(moment, acct, "SWIFT_FEE", base=self.ref.to_azn(order["amount"], acct.ccy), narrative=f"SWIFT komissiyası {order['order_number']}")

    def payment_return(self, moment: datetime, order: dict) -> None:
        acct = order["_acct"]
        reason = self.rng.pick((("AC01", "Alanın hesab nömrəsi səhvdir"), ("AC04", "Alanın hesabı bağlıdır"), ("AM05", "Təkrar ödəniş")))
        self.w.add("payment_return", moment, payment_order_id=order["payment_order_id"], return_reason_code=reason[0], return_reason=reason[1],
                   returned_amount=order["amount"], return_date=moment.date())
        self._status(order, "EXECUTED", "RETURNED", moment, reason=reason[0])
        system = "AZIPS" if order["payment_type"] in ("AZIPS", "BUDGET") else order["payment_type"]
        self.w.add("payment_message", moment, payment_order_id=order["payment_order_id"], direction="INBOUND", payment_system=system,
                   message_type="MT103" if system == "SWIFT" else "pacs.004", message_reference=f"RT{moment:%y%m%d}{self.next('msg'):06d}",
                   exchanged_at=moment, status="PROCESSED", payload={"original_order": order["order_number"], "reason": reason[0]})
        self.post(acct, moment, "CREDIT", order["amount"], "PAYMENT_RETURN", narrative=f"Geri qaytarma: {reason[1]}",
                  payment_order_id=order["payment_order_id"])

    # ---- screening -------------------------------------------------------------------------------------
    def screen(self, party_id, name: str, moment: datetime, lists=("UN", "EU", "LOCAL"), pep: bool = False, order: dict | None = None) -> list:
        hits = []
        for lst in lists:
            if lst == "PEP" and pep:
                result, score, decided = "TRUE_MATCH", Decimal("100.00"), moment + timedelta(minutes=40)
            elif self.rng.chance(0.015):
                result, score, decided = "FALSE_POSITIVE", money(self.rng.uniform(72, 91)), moment + timedelta(hours=self.rng.randint(1, 30))
            else:
                result, score, decided = "NO_MATCH", None, None
            row = self.w.add("screening_check", moment, party_id=party_id, payment_order_id=order["payment_order_id"] if order else None,
                             screened_at=moment, list_name=lst, screened_name=name[:255], match_score=score, result=result, decided_at=decided)
            if result != "NO_MATCH":
                hits.append(row)
        return hits

    # ---- cards -------------------------------------------------------------------------------------------
    def active_card(self, acct: Acct, d: date, virtual: bool | None = None) -> dict | None:
        for card in reversed(acct.cards):
            if card["status"] != "ACTIVE" or card["activated_at"] is None or card["activated_at"].date() > d:
                continue
            if card["_from"] <= d <= card["_to"] and (virtual is None or (card["form_factor"] == "VIRTUAL") == virtual):
                return card
        return None

    def card_auth(self, moment: datetime, card: dict, kind: str, amount: Decimal, ccy: str, merchant: dict | None = None,
                  atm: dict | None = None) -> None:
        rng, ref = self.rng, self.ref
        acct: Acct = card["_acct"]
        d = moment.date()
        if not acct.is_open(d) or card["_to"] < d:
            return
        billing = amount if ccy == acct.ccy else money(ref.convert(amount, ccy, acct.ccy) * Decimal("1.015"))
        limit_type = {"CASH_WITHDRAWAL": "DAILY_CASH", "ECOMMERCE": "DAILY_ECOMMERCE"}.get(kind, "DAILY_PURCHASE")
        key = (card["card_id"], d, limit_type)
        used = self.card_day.get(key, ZERO)
        code = "00"
        if card["status"] != "ACTIVE":
            code = "05"
        elif used + billing > card["_limits"][limit_type]:
            code = "61"
        elif billing > acct.available or acct.frozen:
            code = "51"
        elif rng.chance(0.006):
            code = "55" if kind != "ECOMMERCE" else "05"
        entry = "ECOMMERCE" if kind == "ECOMMERCE" else ("CHIP" if kind == "CASH_WITHDRAWAL" else
                                                         rng.weighted({"CONTACTLESS": 62, "CHIP": 34, "MAGSTRIPE": 2, "MANUAL": 2}))
        n = self.next("rrn")
        approved = code == "00"
        auth = self.w.add(
            "card_authorization", moment, card_id=card["card_id"], currency_id=ref.currency[ccy]["currency_id"],
            merchant_id=merchant["merchant_id"] if merchant else None, atm_id=atm["atm_id"] if atm else None, authorization_date=d,
            authorized_at=moment, transaction_kind=kind, amount=money(amount), billing_amount=billing, entry_mode=entry,
            terminal_id=atm["terminal_id"] if atm else (f"T{rng.digits(7)}" if kind != "ECOMMERCE" else None),
            rrn=f"{moment:%y%j}{n:07d}", stan=f"{n % 1000000:06d}", auth_code=f"{rng.randint(100000, 999999)}" if approved else None,
            response_code=code, decision="APPROVED" if approved else "DECLINED", decline_reason=None if approved else DECLINE_TEXT[code],
            is_reversed=False)
        self.count("card_authorizations")
        if not approved:
            return
        self.card_day[key] = used + billing
        h = self.hold(acct, moment, billing, "CARD_AUTHORIZATION", auth=auth, expires=moment + timedelta(days=30),
                      reason=(merchant["name"] if merchant else f"ATM {atm['terminal_id']}"))
        h.update(_card_id=card["card_id"], _kind=kind, _amount=auth["amount"], _billing=billing, _currency_id=auth["currency_id"],
                 _merchant_id=auth["merchant_id"], _terminal_id=auth["terminal_id"], _rrn=auth["rrn"], _auth=auth)
        if kind != "CASH_WITHDRAWAL" and rng.chance(0.005):
            self.w.update("card_authorization", auth, moment, is_reversed=True)
            self.schedule(moment + timedelta(minutes=rng.randint(5, 300)), lambda m, hold=h: self.release(hold, m, "RELEASED"))
        elif kind == "CASH_WITHDRAWAL":
            self.schedule(moment + timedelta(minutes=rng.randint(5, 90)), self.clear, h)

    def clear_day(self, h: dict) -> date:
        """Purchases clear 1–3 days after authorisation (deterministic per hold), ATM withdrawals the same day."""
        placed = h["placed_at"].date()
        return placed if h["_kind"] == "CASH_WITHDRAWAL" else placed + timedelta(days=1 + stable(h["hold_id"]) % 3)

    def clear(self, moment: datetime, h: dict) -> None:
        if h["status"] != "ACTIVE":
            return
        card = self.st.cards.get(h["_card_id"])
        acct: Acct = h["_acct"]
        if card is None:
            self.release(h, moment, "EXPIRED")
            return
        rng = self.rng
        self.release(h, moment, "CAPTURED")
        kind = h["_kind"]
        settle = self.ref.next_workday(moment.date() + timedelta(days=1))
        merchant = self.ref.merchant_by_id.get(h["_merchant_id"])
        ct = self.w.add(
            "card_transaction", moment, card_id=card["card_id"], currency_id=h["_currency_id"], card_authorization_id=h["card_authorization_id"],
            card_authorization_date=h["card_authorization_date"], merchant_id=h["_merchant_id"], transaction_date=h["card_authorization_date"],
            clearing_date=moment.date(), settlement_date=settle, transaction_kind=kind, amount=h["_amount"], billing_amount=h["_billing"],
            interchange_fee=money(h["_amount"] * Decimal("0.009")) if kind in ("PURCHASE", "ECOMMERCE") else None, rrn=h["_rrn"],
            arn=f"7{rng.digits(22)}" if kind != "CASH_WITHDRAWAL" else None, status="DISPUTED" if rng.chance(0.002) else "POSTED")
        ccy = self.ref.currency_code[h["_currency_id"]]
        ttype = {"CASH_WITHDRAWAL": "ATM_WITHDRAWAL", "ECOMMERCE": "ECOM_PURCHASE"}.get(kind, "CARD_PURCHASE")
        where = merchant["name"] if merchant else f"ATM {h['_terminal_id']}"
        self.post(acct, moment, "DEBIT", h["_billing"], ttype, channel="ATM" if kind == "CASH_WITHDRAWAL" else "POS", force=True,
                  narrative=f"{where} {card['masked_pan'][-4:]}", original=(ccy, h["_amount"]) if ccy != acct.ccy else None,
                  card_transaction_id=ct["card_transaction_id"], card_transaction_date=ct["transaction_date"])
        if kind in ("PURCHASE", "ECOMMERCE") and ct["status"] == "POSTED":
            ct["_card"] = card
            self.st.recent_purchases.append(ct)

    def refund(self, moment: datetime, ct: dict) -> None:
        card = ct["_card"]
        acct: Acct = card["_acct"]
        if not acct.is_open(moment.date()):
            return
        ccy = self.ref.currency_code[ct["currency_id"]]
        part = ct["amount"] if self.rng.chance(0.7) else money(ct["amount"] * Decimal("0.5"))
        billing = part if ccy == acct.ccy else self.ref.convert(part, ccy, acct.ccy)
        if billing <= 0:
            return
        n = self.next("rrn")
        merchant = self.ref.merchant_by_id.get(ct["merchant_id"])
        rf = self.w.add("card_transaction", moment, card_id=card["card_id"], currency_id=ct["currency_id"], merchant_id=ct["merchant_id"],
                        transaction_date=moment.date(), clearing_date=moment.date(), settlement_date=None, transaction_kind="REFUND",
                        amount=part, billing_amount=billing, rrn=f"{moment:%y%j}{n:07d}", status="POSTED")
        self.post(acct, moment, "CREDIT", billing, "CARD_REFUND", channel="POS", narrative=f"Qaytarma: {merchant['name'] if merchant else ''}",
                  card_transaction_id=rf["card_transaction_id"], card_transaction_date=rf["transaction_date"],
                  original=(ccy, part) if ccy != acct.ccy else None)

    def balance_inquiry(self, moment: datetime, card: dict, atm: dict) -> None:
        n = self.next("rrn")
        self.w.add("card_authorization", moment, card_id=card["card_id"], currency_id=self.ref.currency["AZN"]["currency_id"], atm_id=atm["atm_id"],
                   authorization_date=moment.date(), authorized_at=moment, transaction_kind="BALANCE_INQUIRY", amount=ZERO, billing_amount=ZERO,
                   entry_mode="CHIP", terminal_id=atm["terminal_id"], rrn=f"{moment:%y%j}{n:07d}", stan=f"{n % 1000000:06d}",
                   auth_code=f"{self.rng.randint(100000, 999999)}", response_code="00", decision="APPROVED", is_reversed=False)

    # ---- FX -------------------------------------------------------------------------------------------------
    def fx_deal(self, moment: datetime, cust, sell: Acct, buy: Acct, sell_amount: Decimal | None = None, buy_amount: Decimal | None = None) -> None:
        if not (sell_amount and sell_amount > 0) and not (buy_amount and buy_amount > 0):
            return
        d = moment.date()
        foreign = buy.ccy if sell.ccy == "AZN" else sell.ccy
        kind = "NONCASH_SELL" if sell.ccy == "AZN" else "NONCASH_BUY"  # from the bank's side
        row = self.ref.fx_rows.get((foreign, kind))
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
        deal = self.w.add("fx_deal", moment, customer_id=cust.row["customer_id"], sell_account_id=sell.id, buy_account_id=buy.id,
                          exchange_rate_id=row["exchange_rate_id"], deal_number=f"FX{moment:%y%m%d}{self.next('deal'):05d}", sell_amount=sell_amount,
                          buy_amount=buy_amount, applied_rate=rate(per_unit, 8), deal_at=moment, status="EXECUTED")
        channel = "MB" if cust.kind == "IND" else "IB"
        text = f"Valyuta mübadiləsi {deal['deal_number']} ({sell.ccy}→{buy.ccy})"
        if not self.post(sell, moment, "DEBIT", sell_amount, "FX_SELL", channel=channel, narrative=text):
            deal["status"] = "CANCELLED"
            return
        self.post(buy, moment, "CREDIT", buy_amount, "FX_BUY", channel=channel, narrative=text, original=(sell.ccy, sell_amount))

    # ---- account status -----------------------------------------------------------------------------------------
    def account_status(self, acct: Acct, moment: datetime, to: str, reason: str, **extra) -> None:
        frm = acct.row["status"]
        self.w.update("account", acct.row, moment, status=to, **extra)
        self.w.add("account_status_history", moment, account_id=acct.id, from_status=frm, to_status=to, changed_at=moment, reason_code=reason)

    # ---- end of day -----------------------------------------------------------------------------------------------
    def end_of_day(self, d: date) -> None:
        eod = at(d, 23, 59, 0)
        for acct, debit, credit in self.turnover.values():
            self.w.add("account_balance_daily", eod, account_id=acct.id, balance_date=d, ledger_balance=acct.balance,
                       available_balance=money(acct.available), debit_turnover=debit, credit_turnover=credit)
        self.turnover = {}
        self.sync_balances(eod)

    def sync_balances(self, moment: datetime) -> None:
        for acct in self.touched.values():
            row = self.st.balance_rows.get(acct.id)
            if row is None:
                row = self.w.add("account_balance", moment, account_id=acct.id, ledger_balance=acct.balance, blocked_amount=money(acct.blocked),
                                 available_balance=money(acct.available), last_transaction_at=acct.last_moment)
                self.st.balance_rows[acct.id] = row
            else:
                self.w.update("account_balance", row, moment, ledger_balance=acct.balance, blocked_amount=money(acct.blocked),
                              available_balance=money(acct.available), last_transaction_at=acct.last_moment)
        self.touched = {}
