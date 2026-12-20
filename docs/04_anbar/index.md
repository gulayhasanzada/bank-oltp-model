# Verilənlər anbarı (DWH) və ETL

[Konseptual model](../01_konseptual/index.md) · [Məntiqi model](../02_mentiqi/index.md) · [Fiziki model](../03_fiziki/index.md) · **Anbar və ETL** · [Simulyasiya](../05_simulyasiya/index.md)

OLTP bazası (`bank`) əməliyyatlar üçün normallaşdırılıb. Analitika üçün eyni PostgreSQL serverində ayrıca
**`dwh`** bazası qurulur. Burada məlumat Kimball üsulu ilə ulduz sxeminə yığılır. ETL `uv run bankmodel etl`
əmri ilə işləyir. Transformasiyalar SQL-də, orkestrasiya Python-da yazılıb (`src/bankmodel/etl/`).

## Arxitektura

```mermaid
flowchart LR
    subgraph OLTP["bank (OLTP, 86 cədvəl)"]
        SRC[(ref, org, party,<br/>account, payment, card,<br/>loan, ledger, compliance)]
    end
    subgraph DWH["dwh"]
        STG[stg<br/>cari işləmənin deltası]
        ODS[ods<br/>OLTP replikası]
        DW[dw<br/>ölçülər + faktlar]
        MART[mart<br/>vitrinlər]
        ETL[(etl<br/>run, watermark,<br/>reconciliation)]
    end
    SIM[bankmodel simulate] -->|yeni əməliyyatlar| SRC
    SRC -->|COPY, inkremental<br/>created_at / updated_at| STG
    STG -->|upsert PK üzrə| ODS
    ODS -->|SQL transformasiyalar| DW
    STG -.->|delta faktlar| DW
    DW --> MART
```

| Qat | Sxem | Məzmun | Yüklənmə |
|---|---|---|---|
| Mərhələ | `stg` | Bu işləmədə dəyişən sətirlər (hər OLTP cədvəli üçün eyni strukturlu cədvəl) | Hər işləmədə `TRUNCATE` + `COPY` |
| Replika | `ods` | Bütün 86 OLTP cədvəlinin tam surəti, mənbə PK ilə | `INSERT … ON CONFLICT DO UPDATE` |
| Ulduz sxemi | `dw` | Ölçülər (SCD1/SCD2) və faktlar | Ölçülər tam müqayisə, faktlar delta üzrə |
| Vitrin | `mart` | Hesabat görünüşləri | Görünüş (view) |
| Nəzarət | `etl` | İşləmələr, addımlar, watermark-lar, uzlaşdırma | — |

`ods` və `stg` cədvəllərinin DDL-i OLTP DDL-i ilə **eyni modeldən** generasiya olunur (`etl/ods.py`). Modelə sütun
əlavə edilsə, anbarın sxem versiyası dəyişir və növbəti işləmə anbarı sıfırdan qurur.

## İnkremental çıxarış

1. Mənbəyə `REPEATABLE READ` tranzaksiyası açılır: bütün cədvəllər eyni anın snapshot-undan oxunur.
2. Hər cədvəl üçün `greatest(created_at, updated_at) > watermark − 1 gün` olan sətirlər `COPY` ilə `stg`-yə axır.
   Geriyə baxma pəncərəsi canlı simulyatorun sətirləri biznes vaxtına görə bir qədər qarışıq ardıcıllıqla commit
   etməsini örtür. Təkrar oxunan sətirlər upsert ilə zərərsiz birləşir.
3. Yeni watermark deltadakı ən böyük dəyişiklik anıdır, amma **mənbənin biznes saatını** (son əməliyyatın `posted_at`
   anını) keçmir. Gələcək tarixlə yazılmış sətirlər (məsələn, əvvəlcədən qeydə alınmış kart aktivləşməsi) watermark-ı
   irəli atıb aradakı sətirləri buraxdıra bilməz.
4. Replika tamlığı yoxlanılır: eyni snapshot-da mənbə və `ods` sətir sayları bərabər olmalıdır. Fərq varsa işləmə
   dayandırılır və `--full` tövsiyə olunur.

**Tam yenidən yükləmə** avtomatik baş verir:
- ilk işləmədə;
- anbarın DDL versiyası dəyişəndə;
- mənbə yenidən yüklənəndə (`seed`/`apply`): cədvəllərin fayl identifikatoru (`pg_relation_filenode`) dəyişir;
- mənbədə sətir sayı azalanda;
- `uv run bankmodel etl --full` ilə.

## Ulduz sxemi

```mermaid
erDiagram
    dim_date ||--o{ fact_account_transaction : ""
    dim_account ||--o{ fact_account_transaction : ""
    dim_customer ||--o{ fact_account_transaction : ""
    dim_product ||--o{ fact_account_transaction : ""
    dim_transaction_type ||--o{ fact_account_transaction : ""
    dim_channel ||--o{ fact_account_transaction : ""
    dim_date ||--o{ fact_account_balance_daily : ""
    dim_account ||--o{ fact_account_balance_daily : ""
    dim_customer ||--o{ fact_account_balance_daily : ""
    dim_card ||--o{ fact_card_authorization : ""
    dim_merchant ||--o{ fact_card_authorization : ""
    dim_account ||--o{ fact_payment_order : ""
    dim_loan ||--o{ fact_loan_snapshot : ""
    dim_customer ||--o{ fact_loan_snapshot : ""
    dim_gl_account ||--o{ fact_journal_line : ""
    dim_branch ||--o{ fact_journal_line : ""
    dim_currency ||--o{ fact_account_transaction : ""
```

### Ölçülər

| Ölçü | Tip | Açar atributlar |
|---|---|---|
| `dim_date` | Təqvim | 2014–2030; iş günü, bayram (adı ilə), ay sonu; Azərbaycan dilində ay və gün adları |
| `dim_customer` | **SCD2** | seqment, status, AML risk səviyyəsi, şəhər, məşğulluq, gəlir/dövriyyə qrupu, PEP |
| `dim_account` | **SCD2** | status, bağlanma tarixi, filial, məhsul |
| `dim_card` | **SCD2** | status (aktivləşmə, bloklama, itki, müddətin bitməsi), bitmə tarixi |
| `dim_loan` | SCD1 | növ, məhsul, məbləğ, dərəcə, müddət, status |
| `dim_product`, `dim_branch`, `dim_channel`, `dim_currency`, `dim_transaction_type`, `dim_merchant`, `dim_gl_account` | SCD1 | kataloq atributları |

**SCD2 qaydası.** İzlənən atributların `md5` heşi cari versiya ilə müqayisə olunur. Fərq varsa cari versiya bağlanır
(`valid_to` = mənbədəki dəyişiklik anı, biznes vaxtı ilə) və yeni versiya açılır. İlk versiya `1900-01-01`-dən
başlayır, ona görə tarixi faktlar da həmişə uyğun versiyaya bağlanır. Tarixçə ETL ilk dəfə işə düşəndən sonra
toplanır: ilk yükləmədə hər obyekt üçün cari vəziyyət götürülür.

Faktlar SCD2 açarını **as-of** prinsipi ilə alır: `posted_at` (və ya gün sonu) anında qüvvədə olan versiya.

### Faktlar

| Fakt | Qranul | Yüklənmə | Ölçülər |
|---|---|---|---|
| `fact_account_transaction` | bir hesab əməliyyatı | delta upsert (storno statusu yenilənir) | məbləğ, AZN ekvivalenti, işarəli axın, `balance_after` |
| `fact_account_balance_daily` | hesab × gün (bütün açıq hesablar) | dəyişən gündən etibarən yenidən hesablanır | qalıq, AZN qalıq, debet/kredit dövriyyəsi |
| `fact_card_authorization` | bir avtorizasiya | delta upsert | məbləğ, AZN, qərar, cavab kodu, saat |
| `fact_payment_order` | bir ödəniş tapşırığı (yığılan snapshot) | delta upsert | məbləğ, icra müddəti (dəq.), qaytarılma |
| `fact_loan_snapshot` | kredit × (ay sonu + son biznes günü) | hər işləmədə tam yenidən qurulur | qalıq, gecikmiş əsas borc/faiz, DPD, DPD qrupu, NPL |
| `fact_journal_line` | bir mühasibat yazılışı sətri | delta upsert | debet/kredit, AZN |

AZN ekvivalentləri `dw.fx_rate_daily` köməkçi cədvəli ilə hesablanır. Bu cədvəldə AMB-nin rəsmi məzənnəsi hər
təqvim günü üçün yazılır: həftə sonu və bayram günlərinə əvvəlki iş gününün məzənnəsi keçir.

## Vitrinlər (`mart`)

| Görünüş | Sual |
|---|---|
| `mart.daily_transactions` | Gün, əməliyyat növü və kanal üzrə əməliyyat sayı, həcmi və xalis axın |
| `mart.deposit_portfolio` | Müştəri vəsaitləri gün, məhsul xətti, seqment və valyuta üzrə |
| `mart.loan_portfolio` | Kredit portfeli DPD qrupları üzrə, NPL məbləği və payı |
| `mart.card_approval` | Kart avtorizasiyalarının təsdiq faizi |
| `mart.trial_balance` | Ay və baş kitab hesabı üzrə sınaq balansı |
| `mart.customer_360` | Müştərinin cari profili, qalıqları və kredit vəziyyəti |

## Uzlaşdırma

`etl.reconciliation` görünüşü anbarı mənbə replikası ilə müqayisə edir. Hər işləmənin sonunda yoxlanılır, CI-da
da məcburidir:

- əməliyyat sayı və hesab valyutasında xalis məbləğ;
- son bağlanmış gün üzrə: əməliyyatların cəmi = anbardakı qalıqların cəmi (müstəqil iki mənbə);
- mühasibat: debet = kredit (AZN);
- kart avtorizasiyası və ödəniş tapşırığı sayları;
- hər müştərinin tam bir cari SCD2 versiyası.

## İstifadə

```powershell
uv run bankmodel etl          # inkremental (ilk dəfə tam)
uv run bankmodel etl --full   # anbarı sıfırdan qur
```

Nümunə sorğu: son 3 ayın kredit portfeli və NPL payı.

```sql
SELECT snapshot_date, sum(loans) AS loans, round(sum(outstanding_azn)) AS outstanding_azn,
       round(100 * sum(coalesce(npl_azn, 0)) / sum(outstanding_azn), 2) AS npl_pct
FROM mart.loan_portfolio
GROUP BY snapshot_date ORDER BY snapshot_date DESC LIMIT 3;
```

İşləmə tarixçəsi: `SELECT * FROM etl.run ORDER BY run_id DESC;` və addımların müddəti üçün `etl.run_step`.
