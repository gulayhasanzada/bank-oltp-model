# Bank OLTP verilənlər modeli, simulyasiya və DWH (PostgreSQL 18, Azərbaycan)

[![CI](https://github.com/gulayhasanzada/bank-oltp-model/actions/workflows/ci.yml/badge.svg)](https://github.com/gulayhasanzada/bank-oltp-model/actions/workflows/ci.yml)

Universal bankın əsas bank sistemi üçün uçdan-uca verilənlər platforması:

1. **OLTP modeli.** Normallaşdırılmış model: konseptual, məntiqi və fiziki sənədlər (Markdown + Mermaid) və
   PostgreSQL 18 DDL skripti (9 sxem, 86 cədvəl).
2. **Test məlumatları.** 2026-cı ilin deterministik tarixçəsi: ~1 000 müştəri, ~70 000 əməliyyat.
3. **Simulyasiya.** Bank fəaliyyəti gün-gün, toplu və ya canlı rejimdə davam edir.
4. **ETL və anbar.** `dwh` bazasında ulduz sxemi qurulur: SCD2 ölçülər, faktlar, vitrinlər və inkremental yükləmə.

Model `src/bankmodel/model/` qovluğunda təsvir olunur və yeganə həqiqət mənbəyidir. Sənədlər, OLTP DDL-i və anbarın
ODS qatı eyni modeldən **deterministik** şəkildə generasiya olunur.

```mermaid
flowchart LR
    M[model<br/>src/bankmodel/model] -->|generate| D[docs + DDL]
    D -->|apply| B[(bank<br/>OLTP)]
    S[seed<br/>2026 tarixçəsi] --> B
    SIM[simulate<br/>gün-gün / canlı] --> B
    B -->|etl<br/>inkremental| W[(dwh<br/>stg → ods → dw → mart)]
```

## Struktur

| Yol | Təyinat |
|---|---|
| `src/bankmodel/model/` | Model: hər domen üçün bir modul (obyektlər, əlaqələr, atributlar) |
| `src/bankmodel/meta.py`, `types.py`, `validate.py` | Metamodel, məntiqi tiplər, modelin bütövlük qaydaları |
| `src/bankmodel/render/` | Sənəd və DDL generatorları |
| `src/bankmodel/seed/` | Test məlumatlarının generatoru (`bankmodel seed`) |
| `src/bankmodel/sim/` | Simulyator (`bankmodel simulate`): vəziyyət yükləyicisi, posting mühərriki, gündəlik plan |
| `src/bankmodel/etl/` | ETL (`bankmodel etl`): çıxarış və replika, SQL transformasiyaları (`etl/sql/`) |
| `src/bankmodel/db.py` | Bazaya qoşulma (`.env` və mühit dəyişənləri) |
| `docs/01_konseptual/`, `02_mentiqi/`, `03_fiziki/` | OLTP modelinin sənədləri (yaradılır) |
| `docs/04_anbar/` | [Anbar və ETL](docs/04_anbar/index.md): arxitektura, ulduz sxemi, SCD2, uzlaşdırma |
| `docs/05_simulyasiya/` | [Simulyasiya](docs/05_simulyasiya/index.md): necə işləyir, gündəlik hadisələr, canlı rejim |
| `ddl/banking_oltp_pg18.sql` | PostgreSQL 18 DDL (yaradılır) |
| `.github/workflows/ci.yml` | CI: model yoxlaması, testlər, PostgreSQL ilə tam axın |

## Başlanğıc

Tələblər: [uv](https://docs.astral.sh/uv/), Docker Desktop.

```powershell
uv sync                                   # mühiti hazırla
Copy-Item .env.example .env               # şifrəni dəyiş
docker compose up -d                      # PostgreSQL 18
uv run bankmodel apply                    # OLTP DDL-i bazada icra et
uv run bankmodel seed                     # 2026 tarixçəsini yüklə (~1,5 dəq.)
uv run bankmodel simulate --days 30       # növbəti 30 günü simulyasiya et
uv run bankmodel etl                      # anbarı yüklə (ilk dəfə tam, sonra inkremental)
```

5432 portu başqa xidmət tərəfindən istifadə olunursa, `.env`-də `POSTGRES_PORT` dəyərini dəyişin (məs. `5433`).

## Əmrlər

| Əmr | Nə edir |
|---|---|
| `uv run bankmodel generate` | Sənədləri və DDL-i modeldən yaradır |
| `uv run bankmodel check` | Model düzgündür və yaradılmış fayllar aktualdır? |
| `uv run bankmodel apply` | DDL-i OLTP bazasında icra edir (mövcud sxemləri silir) |
| `uv run bankmodel seed [--seed N] [--output fayl.sql]` | Test məlumatlarını yükləyir və ya yalnız SQL faylını yazır |
| `uv run bankmodel simulate [--days N \| --until YYYY-MM-DD] [--seed N]` | Bankın fəaliyyətini son gündən davam etdirir |
| `uv run bankmodel simulate --live [--speed 60] [--quiet]` | Canlı rejim: sürətləndirilmiş saat, hər hadisə dərhal commit olunur |
| `uv run bankmodel etl [--full]` | `dwh` bazasını yükləyir (inkremental və ya sıfırdan) |
| `uv run python -m unittest discover tests` | Testlər (bazalı test üçün `BANKMODEL_DB_TESTS=1`) |

### Test məlumatları (`seed`)

`bankmodel seed` 2026-cı ilin (01.01–11.12) bank fəaliyyətini simulyasiya edib bütün 86 cədvəli doldurur:
~1 000 müştəri (fiziki şəxslər, hüquqi şəxslər, fərdi sahibkarlar), ~2 200 hesab, ~2 000 kart, ~330 kredit,
~70 000 hesab əməliyyatı. Əvvəlki məlumatlar silinir (`TRUNCATE`), sonra hər şey bir tranzaksiyada `COPY` ilə yüklənir.

- Deterministikdir: eyni `--seed` hər dəfə bayt-bayt eyni məlumat verir (`--seed 42` ilə başqa variant).
- Biznes ardıcıllığı: hesab qalığı = əməliyyatların cəmi, `balance_after` ardıcıl, hər əməliyyatın balanslaşdırılmış
  mühasibat yazılışı var, bloklama = aktiv hold-lar, kredit qalığı = ödəniş qrafiki, çıxarışlar bir-birinin davamıdır.
- Adlar, şirkətlər, merchant-lar uydurmadır. Bank kataloqundakı banklar realdır, amma onların BIC/VÖEN/hesab kodları sintetikdir.

### Simulyasiya (`simulate`)

Simulyator vəziyyəti (qalıqlar, kartlar, kreditlər, açıq bloklamalar, gözləyən ödənişlər, maaş günləri) bazadan
oxuyur və günləri bir-bir hesablayır. Gün ərzində maaşlar, kart ödənişləri, köçürmələr, kredit ödənişləri, yeni
müştərilər və kreditlər yaranır. Ay sonunda faizlər, komissiyalar, çıxarışlar və kart hesablaşmaları işləyir. Seed-in
bütün biznes invariantları qorunur. Toplu rejimdə hər gün bir tranzaksiyadır. Canlı rejimdə hər hadisə ayrıca commit
olunur və paralel ETL yeni sətirləri dərhal görür. `Ctrl+C`-dən sonra növbəti işə salma qaldığı yerdən davam edir.
Ətraflı: [docs/05_simulyasiya](docs/05_simulyasiya/index.md).

### ETL və anbar (`etl`)

Eyni serverdə `dwh` bazası avtomatik yaradılır. Axın `stg` (delta) → `ods` (OLTP replikası) → `dw` (ulduz sxemi) →
`mart` (vitrinlər) qatlarından keçir. Çıxarış `created_at/updated_at` watermark-ı ilə inkrementaldır (`COPY`), yükləmə
idempotent upsert-dir.

- Ölçülər: müştəri, hesab və kart SCD2-dir, qalan kataloqlar SCD1.
- Faktlar: əməliyyatlar, gündəlik qalıqlar, kart avtorizasiyaları, ödəniş tapşırıqları, kredit portfeli (DPD/NPL)
  snapshot-u, mühasibat yazılışları.
- Hər işləmədən sonra `etl.reconciliation` anbarı mənbə ilə uzlaşdırır.

Ətraflı: [docs/04_anbar](docs/04_anbar/index.md).

## Testlər və CI

- `tests/test_validate.py`, `test_determinism.py`: model qaydaları, generasiyanın bayt-bayt təkrarlanması.
- `tests/test_seed.py`: test məlumatlarının biznes invariantları.
- `tests/test_sim_etl_unit.py`: ODS DDL-in modeli tam əhatə etməsi, yazıcı, təqvim.
- `tests/test_pipeline.py` (`BANKMODEL_DB_TESTS=1`): ayrıca test bazalarında `apply → seed → simulate → etl → simulate → etl`.
  Simulyasiyadan sonra biznes invariantları, anbarın uzlaşdırılması, inkremental rejim və SCD2 versiyalanması yoxlanılır.

GitHub Actions hər push və pull request-də modeli yoxlayır, testləri işlədir və PostgreSQL 18 servis konteyneri ilə tam
axını, o cümlədən canlı rejimin kəsilib davam etdirilməsini, sınayır.

`docs/01–03` və `ddl/` altındakı faylları əl ilə redaktə etməyin: dəyişiklikləri modeldə edin və yenidən yaradın.
