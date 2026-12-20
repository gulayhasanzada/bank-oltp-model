-- Ölçülər: təqvim, SCD1 kataloqları, gündəlik məzənnələr və SCD2 ölçülər (müştəri, hesab, kart).

-- ============================================================ dim_date
INSERT INTO dw.dim_date (date_key, full_date, year, quarter, month, month_name, year_month, day_of_month, iso_day_of_week, day_name,
                         is_weekend, is_workday, is_month_end)
SELECT to_char(d, 'YYYYMMDD')::int, d, extract(year FROM d), extract(quarter FROM d), extract(month FROM d),
       (ARRAY['Yanvar','Fevral','Mart','Aprel','May','İyun','İyul','Avqust','Sentyabr','Oktyabr','Noyabr','Dekabr'])[extract(month FROM d)],
       to_char(d, 'YYYY-MM'), extract(day FROM d), extract(isodow FROM d),
       (ARRAY['Bazar ertəsi','Çərşənbə axşamı','Çərşənbə','Cümə axşamı','Cümə','Şənbə','Bazar'])[extract(isodow FROM d)],
       extract(isodow FROM d) >= 6, extract(isodow FROM d) < 6, d = (date_trunc('month', d) + interval '1 month - 1 day')::date
FROM generate_series(date '2014-01-01', date '2030-12-31', interval '1 day') g(ts), LATERAL (SELECT g.ts::date AS d) x
ON CONFLICT (date_key) DO NOTHING;

UPDATE dw.dim_date d
SET is_holiday = h.holiday_date IS NOT NULL,
    holiday_name = h.name,
    is_workday = NOT (d.iso_day_of_week >= 6 OR h.holiday_date IS NOT NULL)
FROM dw.dim_date d2
LEFT JOIN (SELECT DISTINCT ON (holiday_date) holiday_date, name FROM ods.holiday ORDER BY holiday_date, name) h ON h.holiday_date = d2.full_date
WHERE d2.date_key = d.date_key
  AND (d.is_holiday IS DISTINCT FROM (h.holiday_date IS NOT NULL) OR d.holiday_name IS DISTINCT FROM h.name);

-- ============================================================ SCD1 catalogues
INSERT INTO dw.dim_currency (currency_id, currency_code, name, minor_units)
SELECT currency_id, currency_code, name, minor_units FROM ods.currency
ON CONFLICT (currency_id) DO UPDATE SET currency_code = EXCLUDED.currency_code, name = EXCLUDED.name, minor_units = EXCLUDED.minor_units;

INSERT INTO dw.dim_branch (branch_id, branch_code, name, branch_type, city, parent_branch_code, status)
SELECT b.branch_id, b.branch_code, b.name, b.branch_type, b.city, p.branch_code, b.status
FROM ods.branch b LEFT JOIN ods.branch p ON p.branch_id = b.parent_branch_id
ON CONFLICT (branch_id) DO UPDATE SET branch_code = EXCLUDED.branch_code, name = EXCLUDED.name, branch_type = EXCLUDED.branch_type,
    city = EXCLUDED.city, parent_branch_code = EXCLUDED.parent_branch_code, status = EXCLUDED.status;

INSERT INTO dw.dim_channel (channel_id, channel_code, name, channel_type)
SELECT channel_id, channel_code, name, channel_type FROM ods.channel
ON CONFLICT (channel_id) DO UPDATE SET channel_code = EXCLUDED.channel_code, name = EXCLUDED.name, channel_type = EXCLUDED.channel_type;

INSERT INTO dw.dim_product (product_id, product_code, name, category_code, category_name, product_line, customer_type, status)
SELECT p.product_id, p.product_code, p.name, c.code, c.name, c.product_line, p.customer_type, p.status
FROM ods.product p JOIN ods.product_category c USING (product_category_id)
ON CONFLICT (product_id) DO UPDATE SET product_code = EXCLUDED.product_code, name = EXCLUDED.name, category_code = EXCLUDED.category_code,
    category_name = EXCLUDED.category_name, product_line = EXCLUDED.product_line, customer_type = EXCLUDED.customer_type, status = EXCLUDED.status;

INSERT INTO dw.dim_transaction_type (transaction_type_id, code, name, direction, category)
SELECT transaction_type_id, code, name, direction, category FROM ods.transaction_type
ON CONFLICT (transaction_type_id) DO UPDATE SET code = EXCLUDED.code, name = EXCLUDED.name, direction = EXCLUDED.direction, category = EXCLUDED.category;

INSERT INTO dw.dim_merchant (merchant_id, merchant_code, name, city, country_code, mcc_code, mcc_description, is_high_risk)
SELECT m.merchant_id, m.merchant_code, m.name, m.city, k.country_code, c.mcc_code, c.description, c.is_high_risk
FROM ods.merchant m JOIN ods.mcc c USING (mcc_id) JOIN ods.country k USING (country_id)
ON CONFLICT (merchant_id) DO UPDATE SET merchant_code = EXCLUDED.merchant_code, name = EXCLUDED.name, city = EXCLUDED.city,
    country_code = EXCLUDED.country_code, mcc_code = EXCLUDED.mcc_code, mcc_description = EXCLUDED.mcc_description, is_high_risk = EXCLUDED.is_high_risk;

INSERT INTO dw.dim_gl_account (gl_account_id, account_code, name, account_class, normal_balance, parent_account_code, is_postable)
SELECT g.gl_account_id, g.account_code, g.name, g.account_class, g.normal_balance, p.account_code, g.is_postable
FROM ods.gl_account g LEFT JOIN ods.gl_account p ON p.gl_account_id = g.parent_gl_account_id
ON CONFLICT (gl_account_id) DO UPDATE SET account_code = EXCLUDED.account_code, name = EXCLUDED.name, account_class = EXCLUDED.account_class,
    normal_balance = EXCLUDED.normal_balance, parent_account_code = EXCLUDED.parent_account_code, is_postable = EXCLUDED.is_postable;

INSERT INTO dw.dim_loan (loan_id, loan_number, loan_type, product_code, currency_code, customer_id, principal_amount, annual_rate, rate_type,
                         term_months, repayment_method, contract_date, maturity_date, status)
SELECT l.loan_id, l.loan_number, l.loan_type, p.product_code, c.currency_code, l.customer_id, l.principal_amount, l.annual_rate, l.rate_type,
       l.term_months, l.repayment_method, l.contract_date, l.maturity_date, l.status
FROM ods.loan l JOIN ods.product p USING (product_id) JOIN ods.currency c USING (currency_id)
ON CONFLICT (loan_id) DO UPDATE SET annual_rate = EXCLUDED.annual_rate, term_months = EXCLUDED.term_months, maturity_date = EXCLUDED.maturity_date,
    status = EXCLUDED.status, principal_amount = EXCLUDED.principal_amount;

-- ============================================================ daily FX (official rate carried over non-working days)
TRUNCATE dw.fx_rate_daily;
INSERT INTO dw.fx_rate_daily (rate_date, currency_code, azn_per_unit)
SELECT x.d, c.currency_code, r.azn
FROM ods.currency c
CROSS JOIN LATERAL generate_series((SELECT min(rate_date) FROM ods.exchange_rate), (SELECT max(rate_date) FROM ods.exchange_rate) + 31, interval '1 day') g(ts)
CROSS JOIN LATERAL (SELECT g.ts::date AS d) x
CROSS JOIN LATERAL (
    SELECT CASE WHEN c.currency_code = 'AZN' THEN 1::numeric ELSE (
        SELECT e.rate / e.nominal FROM ods.exchange_rate e
        WHERE e.base_currency_id = c.currency_id AND e.rate_type = 'OFFICIAL_CBAR' AND e.rate_date <= x.d
        ORDER BY e.rate_date DESC, e.valid_from DESC LIMIT 1) END AS azn
) r
WHERE r.azn IS NOT NULL;

-- ============================================================ dim_customer (SCD2)
CREATE TEMP TABLE src_customer ON COMMIT DROP AS
SELECT c.customer_id, c.cif_number, p.party_type, p.display_name, s.segment_code, s.name AS segment_name, s.customer_group,
       b.branch_code AS home_branch_code, addr.city, c.status, k.risk_level, ip.employment_status,
       CASE WHEN p.party_type = 'INDIVIDUAL' THEN
                CASE WHEN ip.monthly_income_azn IS NULL THEN 'Gəlir yoxdur' WHEN ip.monthly_income_azn < 500 THEN '0–500'
                     WHEN ip.monthly_income_azn < 1000 THEN '500–1 000' WHEN ip.monthly_income_azn < 2500 THEN '1 000–2 500'
                     WHEN ip.monthly_income_azn < 5000 THEN '2 500–5 000' ELSE '5 000+' END
            ELSE CASE WHEN op.annual_turnover_azn IS NULL THEN 'Naməlum' WHEN op.annual_turnover_azn < 400000 THEN 'İllik dövriyyə < 400 min'
                      WHEN op.annual_turnover_azn < 6000000 THEN 'İllik dövriyyə 400 min – 6 mln' ELSE 'İllik dövriyyə 6 mln+' END
       END AS income_band,
       ip.is_pep, p.is_resident, c.customer_since,
       greatest(c.created_at, c.updated_at, p.updated_at, ip.updated_at, op.updated_at, addr.created_at, addr.updated_at, k.created_at) AS changed_at
FROM ods.customer c
JOIN ods.party p USING (party_id)
JOIN ods.segment s USING (segment_id)
JOIN ods.branch b ON b.branch_id = c.home_branch_id
LEFT JOIN ods.individual_profile ip ON ip.party_id = c.party_id
LEFT JOIN ods.organization_profile op ON op.party_id = c.party_id
LEFT JOIN LATERAL (SELECT a.city, a.created_at, a.updated_at FROM ods.party_address a
                   WHERE a.party_id = c.party_id AND a.is_primary AND a.effective_to IS NULL ORDER BY a.effective_from DESC LIMIT 1) addr ON true
LEFT JOIN LATERAL (SELECT r.risk_level, r.created_at FROM ods.kyc_review r
                   WHERE r.customer_id = c.customer_id ORDER BY r.review_date DESC, r.created_at DESC LIMIT 1) k ON true;
ALTER TABLE src_customer ADD COLUMN row_hash text;
UPDATE src_customer SET row_hash = md5(concat_ws('|', party_type, display_name, segment_code, home_branch_code, city, status, risk_level,
                                                 employment_status, income_band, is_pep, is_resident));

UPDATE dw.dim_customer d
SET valid_to = greatest(s.changed_at, d.valid_from + interval '1 second'), is_current = false
FROM src_customer s
WHERE d.customer_id = s.customer_id AND d.is_current AND d.row_hash <> s.row_hash;

INSERT INTO dw.dim_customer (customer_id, cif_number, party_type, display_name, segment_code, segment_name, customer_group, home_branch_code, city,
                             status, risk_level, employment_status, income_band, is_pep, is_resident, customer_since, row_hash, valid_from)
SELECT s.customer_id, s.cif_number, s.party_type, s.display_name, s.segment_code, s.segment_name, s.customer_group, s.home_branch_code, s.city,
       s.status, s.risk_level, s.employment_status, s.income_band, s.is_pep, s.is_resident, s.customer_since, s.row_hash,
       coalesce((SELECT max(x.valid_to) FROM dw.dim_customer x WHERE x.customer_id = s.customer_id), '1900-01-01')
FROM src_customer s
WHERE NOT EXISTS (SELECT 1 FROM dw.dim_customer d WHERE d.customer_id = s.customer_id AND d.is_current);

-- ============================================================ dim_account (SCD2)
CREATE TEMP TABLE src_account ON COMMIT DROP AS
SELECT a.account_id, a.account_number, a.iban, a.account_type, c.currency_code, p.product_code, b.branch_code, a.customer_id, a.status,
       a.opened_date, a.closed_date, greatest(a.created_at, a.updated_at) AS changed_at,
       md5(concat_ws('|', a.account_type, p.product_code, b.branch_code, a.customer_id, a.status, a.closed_date)) AS row_hash
FROM ods.account a
JOIN ods.currency c USING (currency_id)
JOIN ods.product p USING (product_id)
JOIN ods.branch b USING (branch_id);

UPDATE dw.dim_account d
SET valid_to = greatest(s.changed_at, d.valid_from + interval '1 second'), is_current = false
FROM src_account s
WHERE d.account_id = s.account_id AND d.is_current AND d.row_hash <> s.row_hash;

INSERT INTO dw.dim_account (account_id, account_number, iban, account_type, currency_code, product_code, branch_code, customer_id, status,
                            opened_date, closed_date, row_hash, valid_from)
SELECT s.account_id, s.account_number, s.iban, s.account_type, s.currency_code, s.product_code, s.branch_code, s.customer_id, s.status,
       s.opened_date, s.closed_date, s.row_hash,
       coalesce((SELECT max(x.valid_to) FROM dw.dim_account x WHERE x.account_id = s.account_id), '1900-01-01')
FROM src_account s
WHERE NOT EXISTS (SELECT 1 FROM dw.dim_account d WHERE d.account_id = s.account_id AND d.is_current);

-- ============================================================ dim_card (SCD2)
CREATE TEMP TABLE src_card ON COMMIT DROP AS
SELECT k.card_id, k.masked_pan, k.card_scheme, k.card_kind, k.form_factor, p.product_code, k.account_id, k.is_primary, k.status,
       k.issued_date, k.expiry_date, greatest(k.created_at, k.updated_at) AS changed_at,
       md5(concat_ws('|', p.product_code, k.account_id, k.is_primary, k.status, k.expiry_date)) AS row_hash
FROM ods.card k JOIN ods.product p USING (product_id);

UPDATE dw.dim_card d
SET valid_to = greatest(s.changed_at, d.valid_from + interval '1 second'), is_current = false
FROM src_card s
WHERE d.card_id = s.card_id AND d.is_current AND d.row_hash <> s.row_hash;

INSERT INTO dw.dim_card (card_id, masked_pan, card_scheme, card_kind, form_factor, product_code, account_id, is_primary, status, issued_date,
                         expiry_date, row_hash, valid_from)
SELECT s.card_id, s.masked_pan, s.card_scheme, s.card_kind, s.form_factor, s.product_code, s.account_id, s.is_primary, s.status, s.issued_date,
       s.expiry_date, s.row_hash, coalesce((SELECT max(x.valid_to) FROM dw.dim_card x WHERE x.card_id = s.card_id), '1900-01-01')
FROM src_card s
WHERE NOT EXISTS (SELECT 1 FROM dw.dim_card d WHERE d.card_id = s.card_id AND d.is_current);
