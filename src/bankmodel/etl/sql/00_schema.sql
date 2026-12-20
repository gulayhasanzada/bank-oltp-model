-- DWH sxemi: ETL nəzarət cədvəlləri, ulduz sxemi (ölçülər və faktlar), analitik vitrinlər.
-- Bu skript idempotentdir; sxem versiyası dəyişəndə ETL dw/mart/ods/stg sxemlərini silib yenidən qurur.

CREATE SCHEMA IF NOT EXISTS etl;
CREATE SCHEMA IF NOT EXISTS dw;
CREATE SCHEMA IF NOT EXISTS mart;
COMMENT ON SCHEMA etl IS 'ETL nəzarəti: işə salınmalar, addımlar, watermark-lar, meta məlumat.';
COMMENT ON SCHEMA dw IS 'Ulduz sxemi (Kimball): ölçü və fakt cədvəlləri.';
COMMENT ON SCHEMA mart IS 'Analitik vitrinlər (görünüşlər) — hesabat və dashboard üçün.';
COMMENT ON SCHEMA ods IS 'Əməliyyat məlumat anbarı: OLTP cədvəllərinin replikası (mənbə PK ilə).';
COMMENT ON SCHEMA stg IS 'Mərhələ: cari işə salınmada mənbədən çıxarılan dəyişikliklər (delta).';

-- ============================================================ etl
CREATE TABLE IF NOT EXISTS etl.meta (
    key text PRIMARY KEY,
    value text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS etl.watermark (
    table_name text PRIMARY KEY,
    high_water timestamptz,
    rows_total bigint NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE etl.watermark IS 'Hər mənbə cədvəli üzrə çıxarılmış ən son dəyişiklik anı (created_at/updated_at, biznes vaxtı).';
CREATE TABLE IF NOT EXISTS etl.run (
    run_id bigserial PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    mode text NOT NULL CHECK (mode IN ('FULL', 'INCREMENTAL')),
    status text NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    rows_extracted bigint,
    as_of_date date,
    message text
);
CREATE TABLE IF NOT EXISTS etl.run_step (
    run_id bigint NOT NULL REFERENCES etl.run (run_id) ON DELETE CASCADE,
    step text NOT NULL,
    rows bigint,
    seconds numeric(10,3) NOT NULL,
    PRIMARY KEY (run_id, step)
);

-- ============================================================ indexes on the replica used by the transforms
CREATE INDEX IF NOT EXISTS ix_ods_abd_account_date ON ods.account_balance_daily (account_id, balance_date);
CREATE INDEX IF NOT EXISTS ix_ods_abd_date ON ods.account_balance_daily (balance_date);
CREATE INDEX IF NOT EXISTS ix_ods_alloc_repayment ON ods.repayment_allocation (loan_repayment_id);
CREATE INDEX IF NOT EXISTS ix_ods_alloc_schedule ON ods.repayment_allocation (repayment_schedule_id);
CREATE INDEX IF NOT EXISTS ix_ods_schedule_loan ON ods.repayment_schedule (loan_id);
CREATE INDEX IF NOT EXISTS ix_ods_repayment_loan ON ods.loan_repayment (loan_id);
CREATE INDEX IF NOT EXISTS ix_ods_address_party ON ods.party_address (party_id);
CREATE INDEX IF NOT EXISTS ix_ods_kyc_customer ON ods.kyc_review (customer_id);
CREATE INDEX IF NOT EXISTS ix_ods_fx_date ON ods.exchange_rate (rate_type, rate_date);
CREATE INDEX IF NOT EXISTS ix_ods_jel_entry ON ods.journal_entry_line (journal_entry_id);

-- ============================================================ dimensions
CREATE TABLE IF NOT EXISTS dw.dim_date (
    date_key integer PRIMARY KEY,
    full_date date NOT NULL UNIQUE,
    year smallint NOT NULL,
    quarter smallint NOT NULL,
    month smallint NOT NULL,
    month_name text NOT NULL,
    year_month char(7) NOT NULL,
    day_of_month smallint NOT NULL,
    iso_day_of_week smallint NOT NULL,
    day_name text NOT NULL,
    is_weekend boolean NOT NULL,
    is_holiday boolean NOT NULL DEFAULT false,
    holiday_name text,
    is_workday boolean NOT NULL,
    is_month_end boolean NOT NULL
);
COMMENT ON TABLE dw.dim_date IS 'Təqvim ölçüsü (2014–2030); bayramlar ref.holiday-dən yenilənir.';

CREATE TABLE IF NOT EXISTS dw.dim_currency (
    currency_key serial PRIMARY KEY,
    currency_id uuid NOT NULL UNIQUE,
    currency_code char(3) NOT NULL,
    name text NOT NULL,
    minor_units integer NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_branch (
    branch_key serial PRIMARY KEY,
    branch_id uuid NOT NULL UNIQUE,
    branch_code text NOT NULL,
    name text NOT NULL,
    branch_type text NOT NULL,
    city text NOT NULL,
    parent_branch_code text,
    status text NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_channel (
    channel_key serial PRIMARY KEY,
    channel_id uuid NOT NULL UNIQUE,
    channel_code text NOT NULL,
    name text NOT NULL,
    channel_type text NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_product (
    product_key serial PRIMARY KEY,
    product_id uuid NOT NULL UNIQUE,
    product_code text NOT NULL,
    name text NOT NULL,
    category_code text NOT NULL,
    category_name text NOT NULL,
    product_line text NOT NULL,
    customer_type text NOT NULL,
    status text NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_transaction_type (
    transaction_type_key serial PRIMARY KEY,
    transaction_type_id uuid NOT NULL UNIQUE,
    code text NOT NULL,
    name text NOT NULL,
    direction text NOT NULL,
    category text NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_merchant (
    merchant_key serial PRIMARY KEY,
    merchant_id uuid NOT NULL UNIQUE,
    merchant_code text NOT NULL,
    name text NOT NULL,
    city text,
    country_code char(2) NOT NULL,
    mcc_code text NOT NULL,
    mcc_description text NOT NULL,
    is_high_risk boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_gl_account (
    gl_account_key serial PRIMARY KEY,
    gl_account_id uuid NOT NULL UNIQUE,
    account_code text NOT NULL,
    name text NOT NULL,
    account_class text NOT NULL,
    normal_balance text NOT NULL,
    parent_account_code text,
    is_postable boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS dw.dim_loan (
    loan_key serial PRIMARY KEY,
    loan_id uuid NOT NULL UNIQUE,
    loan_number text NOT NULL,
    loan_type text NOT NULL,
    product_code text NOT NULL,
    currency_code char(3) NOT NULL,
    customer_id uuid NOT NULL,
    principal_amount numeric(19,4) NOT NULL,
    annual_rate numeric(9,6) NOT NULL,
    rate_type text NOT NULL,
    term_months integer NOT NULL,
    repayment_method text NOT NULL,
    contract_date date NOT NULL,
    maturity_date date NOT NULL,
    status text NOT NULL
);
COMMENT ON TABLE dw.dim_loan IS 'Kredit müqaviləsi (SCD1: atributlar üzərinə yazılır; status tarixçəsi fact_loan_snapshot-dadır).';

-- SCD2 dimensions: valid_from/valid_to in business time, the first version starts at 1900-01-01
CREATE TABLE IF NOT EXISTS dw.dim_customer (
    customer_key serial PRIMARY KEY,
    customer_id uuid NOT NULL,
    cif_number text NOT NULL,
    party_type text NOT NULL,
    display_name text NOT NULL,
    segment_code text NOT NULL,
    segment_name text NOT NULL,
    customer_group text NOT NULL,
    home_branch_code text NOT NULL,
    city text,
    status text NOT NULL,
    risk_level text,
    employment_status text,
    income_band text,
    is_pep boolean,
    is_resident boolean NOT NULL,
    customer_since date NOT NULL,
    row_hash text NOT NULL,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz NOT NULL DEFAULT 'infinity',
    is_current boolean NOT NULL DEFAULT true
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dim_customer_current ON dw.dim_customer (customer_id) WHERE is_current;
CREATE INDEX IF NOT EXISTS ix_dim_customer_asof ON dw.dim_customer (customer_id, valid_from, valid_to);
COMMENT ON TABLE dw.dim_customer IS 'Müştəri (SCD2): seqment, status, risk səviyyəsi, şəhər, məşğulluq və gəlir qrupu dəyişəndə yeni versiya yaranır.';

CREATE TABLE IF NOT EXISTS dw.dim_account (
    account_key serial PRIMARY KEY,
    account_id uuid NOT NULL,
    account_number text NOT NULL,
    iban text NOT NULL,
    account_type text NOT NULL,
    currency_code char(3) NOT NULL,
    product_code text NOT NULL,
    branch_code text NOT NULL,
    customer_id uuid NOT NULL,
    status text NOT NULL,
    opened_date date NOT NULL,
    closed_date date,
    row_hash text NOT NULL,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz NOT NULL DEFAULT 'infinity',
    is_current boolean NOT NULL DEFAULT true
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dim_account_current ON dw.dim_account (account_id) WHERE is_current;
CREATE INDEX IF NOT EXISTS ix_dim_account_asof ON dw.dim_account (account_id, valid_from, valid_to);
COMMENT ON TABLE dw.dim_account IS 'Hesab (SCD2): status və bağlanma tarixi dəyişəndə yeni versiya yaranır.';

CREATE TABLE IF NOT EXISTS dw.dim_card (
    card_key serial PRIMARY KEY,
    card_id uuid NOT NULL,
    masked_pan text NOT NULL,
    card_scheme text NOT NULL,
    card_kind text NOT NULL,
    form_factor text NOT NULL,
    product_code text NOT NULL,
    account_id uuid NOT NULL,
    is_primary boolean NOT NULL,
    status text NOT NULL,
    issued_date date NOT NULL,
    expiry_date date NOT NULL,
    row_hash text NOT NULL,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz NOT NULL DEFAULT 'infinity',
    is_current boolean NOT NULL DEFAULT true
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dim_card_current ON dw.dim_card (card_id) WHERE is_current;
CREATE INDEX IF NOT EXISTS ix_dim_card_asof ON dw.dim_card (card_id, valid_from, valid_to);
COMMENT ON TABLE dw.dim_card IS 'Kart (SCD2): status dəyişəndə (aktivləşmə, bloklama, müddətin bitməsi) yeni versiya yaranır.';

-- helper: official AZN rate for every calendar day (carried over weekends and holidays)
CREATE TABLE IF NOT EXISTS dw.fx_rate_daily (
    rate_date date NOT NULL,
    currency_code char(3) NOT NULL,
    azn_per_unit numeric(18,8) NOT NULL,
    PRIMARY KEY (currency_code, rate_date)
);

-- ============================================================ facts
CREATE TABLE IF NOT EXISTS dw.fact_account_transaction (
    account_transaction_id uuid NOT NULL,
    transaction_date date NOT NULL,
    date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    account_key integer NOT NULL REFERENCES dw.dim_account (account_key),
    customer_key integer REFERENCES dw.dim_customer (customer_key),
    product_key integer REFERENCES dw.dim_product (product_key),
    branch_key integer REFERENCES dw.dim_branch (branch_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    channel_key integer REFERENCES dw.dim_channel (channel_key),
    transaction_type_key integer NOT NULL REFERENCES dw.dim_transaction_type (transaction_type_key),
    posted_at timestamptz NOT NULL,
    direction text NOT NULL,
    amount numeric(19,4) NOT NULL,
    amount_azn numeric(19,4) NOT NULL,
    signed_amount_azn numeric(19,4) NOT NULL,
    balance_after numeric(19,4) NOT NULL,
    status text NOT NULL,
    is_reversal boolean NOT NULL,
    reference_number text NOT NULL,
    PRIMARY KEY (account_transaction_id, transaction_date)
);
CREATE INDEX IF NOT EXISTS ix_fat_date ON dw.fact_account_transaction (date_key);
CREATE INDEX IF NOT EXISTS ix_fat_account ON dw.fact_account_transaction (account_key);
COMMENT ON TABLE dw.fact_account_transaction IS 'Hesab əməliyyatı (tranzaksiya qranulu). amount_azn — əməliyyat günü AMB rəsmi məzənnəsi ilə.';

CREATE TABLE IF NOT EXISTS dw.fact_account_balance_daily (
    balance_date date NOT NULL,
    account_id uuid NOT NULL,
    date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    account_key integer NOT NULL REFERENCES dw.dim_account (account_key),
    customer_key integer REFERENCES dw.dim_customer (customer_key),
    product_key integer REFERENCES dw.dim_product (product_key),
    branch_key integer REFERENCES dw.dim_branch (branch_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    ledger_balance numeric(19,4) NOT NULL,
    available_balance numeric(19,4) NOT NULL,
    ledger_balance_azn numeric(19,4) NOT NULL,
    debit_turnover numeric(19,4) NOT NULL,
    credit_turnover numeric(19,4) NOT NULL,
    has_activity boolean NOT NULL,
    PRIMARY KEY (balance_date, account_id)
);
COMMENT ON TABLE dw.fact_account_balance_daily IS 'Gündəlik qalıq (dövri snapshot): hər açıq hesab üçün hər gün bir sətir; dövriyyəsiz günlərdə qalıq əvvəlki gündən keçir.';

CREATE TABLE IF NOT EXISTS dw.fact_card_authorization (
    card_authorization_id uuid NOT NULL,
    authorization_date date NOT NULL,
    date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    card_key integer NOT NULL REFERENCES dw.dim_card (card_key),
    customer_key integer REFERENCES dw.dim_customer (customer_key),
    merchant_key integer REFERENCES dw.dim_merchant (merchant_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    authorized_at timestamptz NOT NULL,
    hour_of_day smallint NOT NULL,
    transaction_kind text NOT NULL,
    entry_mode text NOT NULL,
    decision text NOT NULL,
    response_code text NOT NULL,
    amount numeric(19,4) NOT NULL,
    billing_amount numeric(19,4) NOT NULL,
    amount_azn numeric(19,4) NOT NULL,
    is_reversed boolean NOT NULL,
    PRIMARY KEY (card_authorization_id, authorization_date)
);

CREATE TABLE IF NOT EXISTS dw.fact_payment_order (
    payment_order_id uuid PRIMARY KEY,
    submitted_date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    executed_date_key integer REFERENCES dw.dim_date (date_key),
    account_key integer NOT NULL REFERENCES dw.dim_account (account_key),
    customer_key integer REFERENCES dw.dim_customer (customer_key),
    channel_key integer REFERENCES dw.dim_channel (channel_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    payment_type text NOT NULL,
    priority text NOT NULL,
    status text NOT NULL,
    amount numeric(19,4) NOT NULL,
    amount_azn numeric(19,4) NOT NULL,
    submitted_at timestamptz NOT NULL,
    executed_at timestamptz,
    minutes_to_execute numeric(12,1),
    is_returned boolean NOT NULL
);
COMMENT ON TABLE dw.fact_payment_order IS 'Ödəniş tapşırığı (yığılan snapshot): status dəyişdikcə sətir yenilənir.';

CREATE TABLE IF NOT EXISTS dw.fact_loan_snapshot (
    snapshot_date date NOT NULL,
    loan_id uuid NOT NULL,
    date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    loan_key integer NOT NULL REFERENCES dw.dim_loan (loan_key),
    customer_key integer REFERENCES dw.dim_customer (customer_key),
    product_key integer REFERENCES dw.dim_product (product_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    outstanding_principal numeric(19,4) NOT NULL,
    outstanding_principal_azn numeric(19,4) NOT NULL,
    overdue_principal numeric(19,4) NOT NULL,
    overdue_interest numeric(19,4) NOT NULL,
    days_past_due integer NOT NULL,
    dpd_bucket text NOT NULL,
    is_npl boolean NOT NULL,
    PRIMARY KEY (snapshot_date, loan_id)
);
COMMENT ON TABLE dw.fact_loan_snapshot IS 'Kredit portfeli (ay sonu və son biznes günü üzrə snapshot): qalıq, gecikmə, DPD qrupu, NPL (90+ gün).';

CREATE TABLE IF NOT EXISTS dw.fact_journal_line (
    journal_entry_line_id uuid NOT NULL,
    entry_date date NOT NULL,
    date_key integer NOT NULL REFERENCES dw.dim_date (date_key),
    gl_account_key integer NOT NULL REFERENCES dw.dim_gl_account (gl_account_key),
    branch_key integer REFERENCES dw.dim_branch (branch_key),
    currency_key integer NOT NULL REFERENCES dw.dim_currency (currency_key),
    entry_number text NOT NULL,
    entry_status text NOT NULL,
    side text NOT NULL,
    amount numeric(19,4) NOT NULL,
    amount_azn numeric(19,4) NOT NULL,
    PRIMARY KEY (journal_entry_line_id, entry_date)
);

-- ============================================================ marts
CREATE OR REPLACE VIEW mart.daily_transactions AS
SELECT d.full_date, d.year_month, tt.category, tt.code AS transaction_type, ch.channel_code,
       count(*) AS transactions, sum(f.amount_azn) AS volume_azn,
       sum(f.signed_amount_azn) AS net_flow_azn
FROM dw.fact_account_transaction f
JOIN dw.dim_date d USING (date_key)
JOIN dw.dim_transaction_type tt USING (transaction_type_key)
LEFT JOIN dw.dim_channel ch USING (channel_key)
WHERE f.status = 'POSTED'
GROUP BY 1, 2, 3, 4, 5;
COMMENT ON VIEW mart.daily_transactions IS 'Gündəlik əməliyyat həcmi: növ, kateqoriya və kanal üzrə.';

CREATE OR REPLACE VIEW mart.deposit_portfolio AS
SELECT f.balance_date, p.product_line, p.product_code, c.segment_code, c.customer_group, cur.currency_code,
       count(*) AS accounts, sum(f.ledger_balance) AS balance, sum(f.ledger_balance_azn) AS balance_azn
FROM dw.fact_account_balance_daily f
JOIN dw.dim_product p USING (product_key)
JOIN dw.dim_currency cur USING (currency_key)
LEFT JOIN dw.dim_customer c USING (customer_key)
WHERE f.ledger_balance > 0
GROUP BY 1, 2, 3, 4, 5, 6;
COMMENT ON VIEW mart.deposit_portfolio IS 'Öhdəliklər portfeli (müştəri vəsaitləri) gün, məhsul, seqment və valyuta üzrə.';

CREATE OR REPLACE VIEW mart.loan_portfolio AS
SELECT f.snapshot_date, l.loan_type, l.product_code, f.dpd_bucket, cur.currency_code,
       count(*) AS loans, sum(f.outstanding_principal_azn) AS outstanding_azn,
       sum(f.outstanding_principal_azn) FILTER (WHERE f.is_npl) AS npl_azn,
       round(100 * coalesce(sum(f.outstanding_principal_azn) FILTER (WHERE f.is_npl), 0) / nullif(sum(f.outstanding_principal_azn), 0), 2) AS npl_ratio_pct
FROM dw.fact_loan_snapshot f
JOIN dw.dim_loan l USING (loan_key)
JOIN dw.dim_currency cur USING (currency_key)
GROUP BY 1, 2, 3, 4, 5;
COMMENT ON VIEW mart.loan_portfolio IS 'Kredit portfeli: DPD qrupları, NPL məbləği və payı.';

CREATE OR REPLACE VIEW mart.card_approval AS
SELECT d.full_date, f.transaction_kind, coalesce(m.country_code, 'AZ') AS merchant_country,
       count(*) AS authorizations, count(*) FILTER (WHERE f.decision = 'APPROVED') AS approved,
       round(100.0 * count(*) FILTER (WHERE f.decision = 'APPROVED') / count(*), 2) AS approval_rate_pct,
       sum(f.amount_azn) FILTER (WHERE f.decision = 'APPROVED') AS approved_azn
FROM dw.fact_card_authorization f
JOIN dw.dim_date d USING (date_key)
LEFT JOIN dw.dim_merchant m USING (merchant_key)
GROUP BY 1, 2, 3;
COMMENT ON VIEW mart.card_approval IS 'Kart avtorizasiyalarının təsdiq faizi gün, növ və merchant ölkəsi üzrə.';

CREATE OR REPLACE VIEW mart.trial_balance AS
SELECT d.year_month, g.account_code, g.name, g.account_class,
       sum(f.amount_azn) FILTER (WHERE f.side = 'DEBIT') AS debit_azn,
       sum(f.amount_azn) FILTER (WHERE f.side = 'CREDIT') AS credit_azn,
       sum(CASE f.side WHEN 'DEBIT' THEN f.amount_azn ELSE -f.amount_azn END) AS net_debit_azn
FROM dw.fact_journal_line f
JOIN dw.dim_date d USING (date_key)
JOIN dw.dim_gl_account g USING (gl_account_key)
GROUP BY 1, 2, 3, 4;
COMMENT ON VIEW mart.trial_balance IS 'Sınaq balansı: ay və baş kitab hesabı üzrə debet/kredit dövriyyəsi (AZN).';

CREATE OR REPLACE VIEW mart.customer_360 AS
SELECT c.customer_id, c.cif_number, c.display_name, c.party_type, c.segment_code, c.city, c.risk_level, c.status,
       b.accounts, b.deposits_azn, b.overdrawn_azn, l.loans, l.loan_outstanding_azn, l.max_dpd
FROM dw.dim_customer c
LEFT JOIN LATERAL (
    SELECT count(*) AS accounts, sum(f.ledger_balance_azn) FILTER (WHERE f.ledger_balance > 0) AS deposits_azn,
           -sum(f.ledger_balance_azn) FILTER (WHERE f.ledger_balance < 0) AS overdrawn_azn
    FROM dw.fact_account_balance_daily f
    JOIN dw.dim_account a ON a.account_key = f.account_key
    WHERE a.customer_id = c.customer_id AND f.balance_date = (SELECT max(balance_date) FROM dw.fact_account_balance_daily)
) b ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS loans, sum(f.outstanding_principal_azn) AS loan_outstanding_azn, max(f.days_past_due) AS max_dpd
    FROM dw.fact_loan_snapshot f
    JOIN dw.dim_loan dl ON dl.loan_key = f.loan_key
    WHERE dl.customer_id = c.customer_id AND f.snapshot_date = (SELECT max(snapshot_date) FROM dw.fact_loan_snapshot)
) l ON true
WHERE c.is_current;
COMMENT ON VIEW mart.customer_360 IS 'Müştəri 360: cari profil, son gün hesab qalıqları və kredit vəziyyəti.';

-- reconciliation used by tests and CI: the warehouse must agree with the replicated source
CREATE OR REPLACE VIEW etl.reconciliation AS
SELECT 'transactions: rows' AS check_name,
       (SELECT count(*) FROM ods.account_transaction)::numeric AS source_value,
       (SELECT count(*) FROM dw.fact_account_transaction)::numeric AS warehouse_value
UNION ALL
SELECT 'transactions: net amount by account currency',
       (SELECT coalesce(sum(CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END), 0) FROM ods.account_transaction),
       (SELECT coalesce(sum(CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END), 0) FROM dw.fact_account_transaction)
UNION ALL
SELECT 'balances: sum of transactions = ledger balance on the last closed day',
       (SELECT coalesce(sum(CASE direction WHEN 'CREDIT' THEN amount ELSE -amount END), 0) FROM ods.account_transaction
         WHERE transaction_date <= (SELECT max(balance_date) FROM dw.fact_account_balance_daily)),
       (SELECT coalesce(sum(ledger_balance), 0) FROM dw.fact_account_balance_daily WHERE balance_date = (SELECT max(balance_date) FROM dw.fact_account_balance_daily))
UNION ALL
SELECT 'journal: debit = credit (AZN)',
       (SELECT coalesce(sum(amount_azn) FILTER (WHERE side = 'DEBIT'), 0) FROM dw.fact_journal_line),
       (SELECT coalesce(sum(amount_azn) FILTER (WHERE side = 'CREDIT'), 0) FROM dw.fact_journal_line)
UNION ALL
SELECT 'card authorizations: rows',
       (SELECT count(*) FROM ods.card_authorization)::numeric,
       (SELECT count(*) FROM dw.fact_card_authorization)::numeric
UNION ALL
SELECT 'payment orders: rows',
       (SELECT count(*) FROM ods.payment_order)::numeric,
       (SELECT count(*) FROM dw.fact_payment_order)::numeric
UNION ALL
SELECT 'customers: one current version each',
       (SELECT count(*) FROM ods.customer)::numeric,
       (SELECT count(*) FROM dw.dim_customer WHERE is_current)::numeric;
COMMENT ON VIEW etl.reconciliation IS 'Uzlaşdırma: mənbə replikası ilə anbar arasında sətir sayları və məbləğlər üst-üstə düşməlidir.';
