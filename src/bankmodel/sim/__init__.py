"""Bank simulator: continues the business day by day after the seeded history, against the OLTP database.

Batch mode (`bankmodel simulate --days N`) runs whole days, one transaction per day, as fast as possible.
Live mode (`bankmodel simulate --live --speed 60`) plays each day on an accelerated clock and commits every
event on its own, so other processes (the ETL) see new rows as they happen. Each day is seeded from
(seed, date): the same starting database and seed always produce the same days.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path

from bankmodel.db import connect
from bankmodel.seed.core import Rng, at
from bankmodel.sim.activity import Planner
from bankmodel.sim.engine import Engine
from bankmodel.sim.state import load
from bankmodel.sim.writer import Writer

DEFAULT_SEED = 20261212


def run(root: Path, days: int | None = None, until: date | None = None, seed: int = DEFAULT_SEED, live: bool = False,
        speed: float = 60.0, quiet: bool = False, log=print) -> int:
    started = time.monotonic()
    with connect(root) as conn:
        state = load(conn)
        conn.commit()
        rng = Rng(seed)
        writer = Writer(rng)
        engine = Engine(state, writer, rng)
        planner = Planner(engine, conn)
        ttype_code = {r["transaction_type_id"]: code for code, r in state.ref.ttype.items()}
        d = state.open_day or state.last_day + timedelta(days=1)
        resume_after = state.resume_after
        log(f"loaded state in {time.monotonic() - started:.1f}s: {len(state.clients):,} customers, {len(state.accounts):,} accounts, "
            f"{len(state.cards):,} cards, {len(state.loans):,} loans; last closed day {state.last_day}")
        if resume_after:
            log(f"resuming {d} after {resume_after:%H:%M:%S} (interrupted live run)")
        done = 0
        try:
            while (days is None or done < days) and (until is None or d <= until):
                rng.seed(f"sim:{seed}:{d.isoformat()}")
                engine.day, engine.queue, engine.card_day, engine.stats = d, [], {}, {}
                if d == state.open_day:  # postings of the interrupted run still belong to this day's turnover
                    for account_id, (debit, credit) in state.open_turnover.items():
                        if account_id in state.acct_by_id:
                            engine.turnover[account_id] = [state.acct_by_id[account_id], debit, credit]
                planner.plan(d)
                clock = at(d, 0, 0)
                wall = time.monotonic()
                while (event := engine.pop()) is not None:
                    moment, _, fn, args = event
                    if resume_after and moment <= resume_after:
                        continue
                    if live:
                        wall += max((moment - clock).total_seconds(), 0) / speed
                        time.sleep(max(wall - time.monotonic(), 0))
                        clock = moment
                    fn(moment, *args)
                    if live:
                        new = list(writer.rows.get("account_transaction", ()))
                        engine.sync_balances(moment)
                        writer.flush(conn)
                        conn.commit()
                        if not quiet:
                            for t in new:
                                sign = "+" if t["direction"] == "CREDIT" else "-"
                                log(f"{t['posted_at']:%Y-%m-%d %H:%M:%S}  {ttype_code[t['transaction_type_id']]:<18} {sign}{t['amount']:>12,.2f}  "
                                    f"{(t['narrative'] or '')[:60]}")
                if live:
                    wall += max((at(d, 23, 59) - clock).total_seconds(), 0) / speed
                    time.sleep(max(wall - time.monotonic(), 0))
                engine.end_of_day(d)
                writer.flush(conn)
                conn.commit()
                resume_after = None
                stats = ", ".join(f"{k} {v:,}" for k, v in sorted(engine.stats.items()))
                log(f"{d}  {'workday' if state.ref.is_workday(d) else 'holiday'}  {stats}")
                done += 1
                d += timedelta(days=1)
        except KeyboardInterrupt:
            conn.rollback()
            log("stopped; committed events are kept and the next run resumes from them")
        log(f"simulated {done} day(s): {writer.inserted:,} rows inserted, {writer.updated:,} updated ({time.monotonic() - started:.0f}s)")
    return 0


def parse_until(value: str | None) -> date | None:
    return datetime.strptime(value, "%Y-%m-%d").date() if value else None
