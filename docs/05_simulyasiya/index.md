# Bank simulyasiyası

[Konseptual model](../01_konseptual/index.md) · [Məntiqi model](../02_mentiqi/index.md) · [Fiziki model](../03_fiziki/index.md) · [Anbar və ETL](../04_anbar/index.md) · **Simulyasiya**

`bankmodel seed` 2026-cı ilin tarixçəsini (01.01–11.12) bir dəfəyə yaradır. `bankmodel simulate` isə bankın
fəaliyyətini həmin andan **gün-gün davam etdirir**. Bütün vəziyyəti OLTP bazasından oxuyur və yeni məlumatı ora yazır
(`src/bankmodel/sim/`).

```powershell
uv run bankmodel simulate                      # növbəti 1 gün
uv run bankmodel simulate --days 30            # 30 gün
uv run bankmodel simulate --until 2027-03-31   # göstərilən tarixə qədər
uv run bankmodel simulate --live               # canlı: 1 real saniyə = 60 simulyasiya saniyəsi
uv run bankmodel simulate --live --speed 600   # daha sürətli saat
```

## Necə işləyir

```mermaid
flowchart TB
    LOAD[Vəziyyəti bazadan yüklə<br/>müştərilər, hesablar, qalıqlar, kartlar,<br/>kreditlər, açıq bloklamalar, gözləyən ödənişlər] --> PLAN
    PLAN[Günün planı<br/>təsadüfi ədədlər: seed + tarix] --> Q[Hadisə növbəsi<br/>vaxta görə sıralı]
    Q --> EXEC[Hadisəni icra et<br/>posting mühərriki]
    EXEC -->|canlı rejim: hər hadisə commit| DB[(bank)]
    EXEC --> Q
    Q -->|gün bitdi| EOD[Gün sonu<br/>gündəlik qalıqlar, account_balance]
    EOD -->|toplu rejim: gün commit| DB
    EOD --> PLAN
```

- **Vəziyyət bazadadır.** Bir neçə gün çəkən iş yaddaşda saxlanmır. Hər səhər həmin iş bazadakı vəziyyətdən yenidən
  götürülür: açıq kart bloklamaları 1–3 gün sonra klirinq olunur, ödəniş tapşırıqları valyutalaşma tarixində icra
  olunur, kredit ödənişlərinin vaxtı çatır, kart çıxarışlarının ödəmə tarixi gəlir, kartların müddəti bitir.
- **Profil bazadan oxunur.** Gəlir (`monthly_income_azn`), məşğulluq, dövriyyə, seqment, faiz dərəcələri, limitlər,
  posting qaydaları bazadan gəlir. Maaş günü və məbləği, eləcə də şirkətlərin əmək haqqı siyahısı keçmiş
  əməliyyatlardan çıxarılır.
- **Eyni invariantlar.** Simulyator seed ilə eyni biznes qaydalarını saxlayır: hesab qalığı əməliyyatların cəminə
  bərabərdir, `balance_after` ardıcıldır, hər əməliyyatın balanslaşdırılmış mühasibat yazılışı var (`ledger.posting_rule`
  üzrə), bloklanmış məbləğ aktiv bloklamaların cəmidir, kredit qalığı ödənişlərin bölüşdürülməsindən hesablanır.
- **Deterministik.** Hər günün təsadüfi ədədləri `(seed, tarix)` cütündən alınır. Eyni başlanğıc baza və eyni `--seed`
  hər dəfə eyni nəticəni verir.

## Bir gündə nə baş verir

| Sahə | Hadisələr |
|---|---|
| Fiziki şəxslər | maaş və pensiya (öz günündə), maaşdan sonra bankomat, POS və internet ödənişləri, kommunal və digər köçürmələr, əmanət hesabına köçürmə, valyuta mübadiləsi, nağd əməliyyatlar |
| Biznes | daxil olan köçürmələr, pərakəndə satışın nağd mədaxili, təchizatçılara ödənişlər, SWIFT mədaxil və məxaric, büdcə ödənişləri (18-i), əmək haqqı (26-sı), biznes kartı ilə xərclər |
| Kartlar | avtorizasiya (limit, vəsait, PIN yoxlaması, imtina kodları), bloklama → klirinq → hesab əməliyyatı, qaytarmalar, kart müddətinin bitməsindən 20 gün əvvəl yeni kart, aktivləşmə, itki/oğurluq |
| Ödənişlər | status axını (CREATED → PENDING_APPROVAL → SCREENING → SENT → EXECUTED), cut-off saatı, sanksiya yoxlaması, qaytarılmalar, komissiyalar |
| Kreditlər | yeni istehlak krediti müraciətləri (Kredit Bürosu yoxlaması, qərar, ödəniş qrafiki, ertəsi gün kreditin verilməsi), hissə ödənişləri, gecikmə və dəbbə, DPD, vaxtından əvvəl ödəmə, bağlanma (girov və zaminliyin azad edilməsi) |
| Kredit kartları | hesablaşma günü çıxarış, gecikmiş borca faiz, ödəmə davranışı (tam, minimum, qismən, ödəməmə), ödəmə tarixində status |
| Əmanətlər | ay sonu faiz hesablanması və kapitallaşma, müddətli əmanətlərdə faiz ödənişi (aylıq, rüblük, müddət sonunda), müddətin bitməsi, avtomatik uzadılma, yeni əmanətlər |
| Ay sonu | overdraft faizi, hesaba xidmət haqqı, kart haqları; ayın 1-i hesab çıxarışları; mühasibat dövrünün CLOSING → CLOSED keçidi |
| Müştərilər | yeni fiziki və hüquqi şəxslər (KYC, razılıqlar, sanksiya yoxlaması, hesab, kart), dövri KYC yoxlamaları, seqment dəyişikliyi, ünvan dəyişikliyi, gəlirin artması, məhkəmə həbsi və hesabın dondurulması |
| AML | 20 000 AZN-dən böyük nağd mədaxil üzrə siqnal |
| Təqvim | iş günləri və bayramlar (2027 bayramları əlavə olunur), AMB məzənnələri hər iş günü 09:30-da |

Yeni müştərilər, statusu dəyişən hesablar və kartlar, seqment və ünvan dəyişiklikləri anbarda SCD2 versiyalarını
yaradır. ETL bunları [anbarda](../04_anbar/index.md) izləyir.

## Canlı rejim

`--live` rejimində gün sürətləndirilmiş saatla oynanılır (`--speed`, standart 60: bir gün 24 dəqiqə çəkir). Hər
hadisə ayrıca tranzaksiyada commit olunur, ona görə paralel işləyən ETL yeni sətirləri dərhal görür:

```powershell
# 1-ci terminal
uv run bankmodel simulate --live --speed 600
# 2-ci terminal (istənilən vaxt)
uv run bankmodel etl
```

`Ctrl+C` ilə dayandırmaq təhlükəsizdir. Commit olunmuş hadisələr qalır, növbəti `simulate` yarımçıq günü həmin
andan davam etdirir və gün sonunu düzgün hesablayır.

## Məhdudiyyətlər

- Davam etdirilən gün bayt-bayt deterministik deyil (kəsilmə anı təsadüfidir). Tam günlər deterministikdir.
- 2027-ci il bayramlarında dini bayramların tarixləri təxminidir (Nazirlər Kabineti elan edənə qədər).
- Yeni kredit məhsulu kimi yalnız istehlak krediti (`CL_CASH`) verilir. İpoteka və biznes kreditləri seed-dən gəlir
  və simulyasiyada ödənilməyə davam edir.
