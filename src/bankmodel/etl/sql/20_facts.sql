-- Faktlar. Tranzaksiya faktları stg-dəki deltadan inkremental yüklənir (upsert), gündəlik qalıq snapshot-u dəyişən
-- tarixdən etibarən yenidən hesablanır, kredit snapshot-u hər dəfə tam yenidən qurulur (portfel kiçikdir).
-- SCD2 açarları əməliyyat anına görə (as-of) seçilir.

-- ============================================================ fact_account_transaction
INSERT INTO dw.fact_account_transaction (account_transaction_id, transaction_date, date_key, account_key, customer_key, product_key, branch_key,
    currency_key, channel_key, transaction_type_key, posted_at, direction, amount, amount_azn, signed_amount_azn, balance_after, status,
    is_reversal, reference_number)
SELECT t.account_transaction_id, t.transaction_date, to_char(t.transaction_date, 'YYYYMMDD')::int, da.account_key, dc.customer_key,
       dp.product_key, db.branch_key, cur.currency_key, ch.channel_key, tt.transaction_type_key, t.posted_at, t.direction, t.amount,
       round(t.amount * fx.azn_per_unit, 2), round(t.amount * fx.azn_per_unit, 2) * CASE t.direction WHEN 'CREDIT' THEN 1 ELSE -1 END,
       t.balance_after, t.status, t.reversed_account_transaction_id IS NOT NULL, t.reference_number
FROM stg.account_transaction t
JOIN ods.account a ON a.account_id = t.account_id
JOIN dw.dim_account da ON da.account_id = t.account_id AND t.posted_at >= da.valid_from AND t.posted_at < da.valid_to
LEFT JOIN dw.dim_customer dc ON dc.customer_id = a.customer_id AND t.posted_at >= dc.valid_from AND t.posted_at < dc.valid_to
JOIN dw.dim_currency cur ON cur.currency_id = a.currency_id
JOIN dw.fx_rate_daily fx ON fx.currency_code = cur.currency_code AND fx.rate_date = t.transaction_date
LEFT JOIN dw.dim_product dp ON dp.product_id = a.product_id
LEFT JOIN dw.dim_branch db ON db.branch_id = a.branch_id
LEFT JOIN dw.dim_channel ch ON ch.channel_id = t.channel_id
JOIN dw.dim_transaction_type tt ON tt.transaction_type_id = t.transaction_type_id
ON CONFLICT (account_transaction_id, transaction_date) DO UPDATE
SET status = EXCLUDED.status, account_key = EXCLUDED.account_key, customer_key = EXCLUDED.customer_key;

-- ============================================================ fact_account_balance_daily
CREATE TEMP TABLE balance_window ON COMMIT DROP AS
SELECT least((SELECT min(balance_date) FROM stg.account_balance_daily),
             (SELECT max(balance_date) + 1 FROM dw.fact_account_balance_daily)) AS from_date,
       (SELECT max(balance_date) FROM ods.account_balance_daily) AS to_date;

DELETE FROM dw.fact_account_balance_daily WHERE balance_date >= (SELECT from_date FROM balance_window);

INSERT INTO dw.fact_account_balance_daily (balance_date, account_id, date_key, account_key, customer_key, product_key, branch_key, currency_key,
    ledger_balance, available_balance, ledger_balance_azn, debit_turnover, credit_turnover, has_activity)
SELECT x.d, a.account_id, to_char(x.d, 'YYYYMMDD')::int, da.account_key, dc.customer_key, dp.product_key, db.branch_key, cur.currency_key,
       coalesce(b.ledger_balance, 0), coalesce(b.available_balance, 0), round(coalesce(b.ledger_balance, 0) * fx.azn_per_unit, 2),
       CASE WHEN b.balance_date = x.d THEN b.debit_turnover ELSE 0 END, CASE WHEN b.balance_date = x.d THEN b.credit_turnover ELSE 0 END,
       coalesce(b.balance_date = x.d, false)
FROM balance_window w
CROSS JOIN LATERAL generate_series(w.from_date, w.to_date, interval '1 day') g(ts)
CROSS JOIN LATERAL (SELECT g.ts::date AS d, (g.ts::date + time '23:59:59')::timestamptz AS eod) x
JOIN ods.account a ON a.opened_date <= x.d AND (a.closed_date IS NULL OR a.closed_date >= x.d)
LEFT JOIN LATERAL (SELECT * FROM ods.account_balance_daily b WHERE b.account_id = a.account_id AND b.balance_date <= x.d
                   ORDER BY b.balance_date DESC LIMIT 1) b ON true
JOIN dw.dim_account da ON da.account_id = a.account_id AND x.eod >= da.valid_from AND x.eod < da.valid_to
LEFT JOIN dw.dim_customer dc ON dc.customer_id = a.customer_id AND x.eod >= dc.valid_from AND x.eod < dc.valid_to
JOIN dw.dim_currency cur ON cur.currency_id = a.currency_id
JOIN dw.fx_rate_daily fx ON fx.currency_code = cur.currency_code AND fx.rate_date = x.d
LEFT JOIN dw.dim_product dp ON dp.product_id = a.product_id
LEFT JOIN dw.dim_branch db ON db.branch_id = a.branch_id;

-- ============================================================ fact_card_authorization
INSERT INTO dw.fact_card_authorization (card_authorization_id, authorization_date, date_key, card_key, customer_key, merchant_key, currency_key,
    authorized_at, hour_of_day, transaction_kind, entry_mode, decision, response_code, amount, billing_amount, amount_azn, is_reversed)
SELECT t.card_authorization_id, t.authorization_date, to_char(t.authorization_date, 'YYYYMMDD')::int, dk.card_key, dc.customer_key, dm.merchant_key,
       cur.currency_key, t.authorized_at, extract(hour FROM t.authorized_at), t.transaction_kind, t.entry_mode, t.decision, t.response_code,
       t.amount, t.billing_amount, round(t.amount * fx.azn_per_unit, 2), t.is_reversed
FROM stg.card_authorization t
JOIN ods.card k ON k.card_id = t.card_id
JOIN ods.account a ON a.account_id = k.account_id
JOIN dw.dim_card dk ON dk.card_id = t.card_id AND t.authorized_at >= dk.valid_from AND t.authorized_at < dk.valid_to
LEFT JOIN dw.dim_customer dc ON dc.customer_id = a.customer_id AND t.authorized_at >= dc.valid_from AND t.authorized_at < dc.valid_to
LEFT JOIN dw.dim_merchant dm ON dm.merchant_id = t.merchant_id
JOIN dw.dim_currency cur ON cur.currency_id = t.currency_id
JOIN dw.fx_rate_daily fx ON fx.currency_code = cur.currency_code AND fx.rate_date = t.authorization_date
ON CONFLICT (card_authorization_id, authorization_date) DO UPDATE SET is_reversed = EXCLUDED.is_reversed, decision = EXCLUDED.decision;

-- ============================================================ fact_payment_order (accumulating snapshot)
INSERT INTO dw.fact_payment_order (payment_order_id, submitted_date_key, executed_date_key, account_key, customer_key, channel_key, currency_key,
    payment_type, priority, status, amount, amount_azn, submitted_at, executed_at, minutes_to_execute, is_returned)
SELECT o.payment_order_id, to_char(o.submitted_at::date, 'YYYYMMDD')::int, to_char(o.executed_at::date, 'YYYYMMDD')::int, da.account_key,
       dc.customer_key, ch.channel_key, cur.currency_key, o.payment_type, o.priority, o.status, o.amount,
       round(o.amount * fx.azn_per_unit, 2), o.submitted_at, o.executed_at,
       round((extract(epoch FROM o.executed_at - o.submitted_at) / 60)::numeric, 1),
       EXISTS (SELECT 1 FROM ods.payment_return r WHERE r.payment_order_id = o.payment_order_id)
FROM ods.payment_order o
JOIN ods.account a ON a.account_id = o.debit_account_id
JOIN dw.dim_account da ON da.account_id = o.debit_account_id AND o.submitted_at >= da.valid_from AND o.submitted_at < da.valid_to
LEFT JOIN dw.dim_customer dc ON dc.customer_id = a.customer_id AND o.submitted_at >= dc.valid_from AND o.submitted_at < dc.valid_to
LEFT JOIN dw.dim_channel ch ON ch.channel_id = o.channel_id
JOIN dw.dim_currency cur ON cur.currency_id = o.currency_id
JOIN dw.fx_rate_daily fx ON fx.currency_code = cur.currency_code AND fx.rate_date = o.submitted_at::date
WHERE o.payment_order_id IN (SELECT payment_order_id FROM stg.payment_order
                             UNION SELECT payment_order_id FROM stg.payment_return)
ON CONFLICT (payment_order_id) DO UPDATE
SET status = EXCLUDED.status, executed_date_key = EXCLUDED.executed_date_key, executed_at = EXCLUDED.executed_at,
    minutes_to_execute = EXCLUDED.minutes_to_execute, is_returned = EXCLUDED.is_returned;

-- ============================================================ fact_journal_line
INSERT INTO dw.fact_journal_line (journal_entry_line_id, entry_date, date_key, gl_account_key, branch_key, currency_key, entry_number, entry_status,
    side, amount, amount_azn)
SELECT l.journal_entry_line_id, l.entry_date, to_char(l.entry_date, 'YYYYMMDD')::int, g.gl_account_key, b.branch_key, cur.currency_key,
       e.entry_number, e.status, l.side, l.amount, l.amount_azn
FROM ods.journal_entry_line l
JOIN ods.journal_entry e ON e.journal_entry_id = l.journal_entry_id
JOIN dw.dim_gl_account g ON g.gl_account_id = l.gl_account_id
LEFT JOIN dw.dim_branch b ON b.branch_id = l.branch_id
JOIN dw.dim_currency cur ON cur.currency_id = l.currency_id
WHERE l.journal_entry_id IN (SELECT journal_entry_id FROM stg.journal_entry_line UNION SELECT journal_entry_id FROM stg.journal_entry)
ON CONFLICT (journal_entry_line_id, entry_date) DO UPDATE SET entry_status = EXCLUDED.entry_status;

-- ============================================================ fact_loan_snapshot (month ends + last business day, rebuilt)
CREATE TEMP TABLE loan_alloc ON COMMIT DROP AS
SELECT r.loan_id, a.repayment_schedule_id, a.component, a.amount, r.payment_date
FROM ods.repayment_allocation a JOIN ods.loan_repayment r USING (loan_repayment_id)
WHERE r.status = 'POSTED';
CREATE INDEX ON loan_alloc (repayment_schedule_id);
CREATE INDEX ON loan_alloc (loan_id);

CREATE TEMP TABLE loan_dates ON COMMIT DROP AS
SELECT DISTINCT d FROM (
    SELECT (date_trunc('month', g.ts) + interval '1 month - 1 day')::date AS d
    FROM generate_series((SELECT date_trunc('month', min(balance_date)) FROM ods.account_balance_daily),
                         (SELECT max(balance_date) FROM ods.account_balance_daily), interval '1 month') g(ts)
    UNION ALL
    SELECT max(balance_date) FROM ods.account_balance_daily
) x
WHERE d <= (SELECT max(balance_date) FROM ods.account_balance_daily);

TRUNCATE dw.fact_loan_snapshot;
INSERT INTO dw.fact_loan_snapshot (snapshot_date, loan_id, date_key, loan_key, customer_key, product_key, currency_key, outstanding_principal,
    outstanding_principal_azn, overdue_principal, overdue_interest, days_past_due, dpd_bucket, is_npl)
SELECT dt.d, l.loan_id, to_char(dt.d, 'YYYYMMDD')::int, dl.loan_key, dc.customer_key, dp.product_key, cur.currency_key,
       s.outstanding, round(s.outstanding * fx.azn_per_unit, 2), s.overdue_principal, s.overdue_interest, s.dpd,
       CASE WHEN s.dpd = 0 THEN '0' WHEN s.dpd <= 30 THEN '1–30' WHEN s.dpd <= 60 THEN '31–60' WHEN s.dpd <= 90 THEN '61–90' ELSE '90+' END,
       s.dpd > 90 OR l.status = 'WRITTEN_OFF'
FROM ods.loan l
JOIN loan_dates dt ON l.contract_date <= dt.d
CROSS JOIN LATERAL (
    SELECT greatest(CASE WHEN EXISTS (SELECT 1 FROM ods.loan_disbursement x WHERE x.loan_id = l.loan_id AND x.status = 'COMPLETED'
                                                                          AND x.disbursement_date <= dt.d)
                         THEN l.principal_amount ELSE 0 END
                    - coalesce((SELECT sum(a.amount) FROM loan_alloc a WHERE a.loan_id = l.loan_id AND a.component = 'PRINCIPAL'
                                                                    AND a.payment_date <= dt.d), 0), 0) AS outstanding,
           coalesce(sum(o.principal_left), 0) AS overdue_principal,
           coalesce(sum(o.interest_left), 0) AS overdue_interest,
           coalesce(dt.d - min(o.due_date) FILTER (WHERE o.principal_left + o.interest_left > 0.005), 0) AS dpd
    FROM (
        SELECT rs.due_date,
               greatest(rs.principal_due - coalesce(sum(a.amount) FILTER (WHERE a.component = 'PRINCIPAL'), 0), 0) AS principal_left,
               greatest(rs.interest_due - coalesce(sum(a.amount) FILTER (WHERE a.component = 'INTEREST'), 0), 0) AS interest_left
        FROM ods.repayment_schedule rs
        LEFT JOIN loan_alloc a ON a.repayment_schedule_id = rs.repayment_schedule_id AND a.payment_date <= dt.d
        WHERE rs.loan_id = l.loan_id AND rs.status <> 'SUPERSEDED' AND rs.due_date <= dt.d
        GROUP BY rs.repayment_schedule_id, rs.due_date, rs.principal_due, rs.interest_due
    ) o
) s
JOIN dw.dim_loan dl ON dl.loan_id = l.loan_id
LEFT JOIN dw.dim_customer dc ON dc.customer_id = l.customer_id AND (dt.d + time '23:59:59')::timestamptz >= dc.valid_from
                                                            AND (dt.d + time '23:59:59')::timestamptz < dc.valid_to
LEFT JOIN dw.dim_product dp ON dp.product_id = l.product_id
JOIN dw.dim_currency cur ON cur.currency_id = l.currency_id
JOIN dw.fx_rate_daily fx ON fx.currency_code = cur.currency_code AND fx.rate_date = dt.d
WHERE s.outstanding > 0 OR s.overdue_principal + s.overdue_interest > 0;
