"""Static vocabulary for the seed: Azerbaijani names and places, reference lists, products, chart of accounts.

Bank names in the directory are real Azerbaijani banks; every code (BIC, AMB code, VÖEN, account)
next to them is synthetic. Companies, merchants and people are fictional.
"""

OWN_BANK = {"name": "Demo Universal Bank ASC", "code": "DEMO", "bic": "DEMOAZ22", "cbar": "509999", "domain": "demobank.az"}

MALE = (
    "Əli", "Vüqar", "Rəşad", "Elvin", "Orxan", "Tural", "Kamran", "Ramin", "Fərid", "Nicat", "Elşən", "Səbuhi", "Anar",
    "Rauf", "Murad", "Emin", "Cavid", "Ülvi", "Fuad", "Zaur", "Rövşən", "İlqar", "Nail", "Elçin", "Həsən", "Hüseyn",
    "Məhəmməd", "Kənan", "Toğrul", "Samir", "Vüsal", "Rasim", "Namiq", "Əkbər", "Teymur", "Aqil", "Elnur", "Azər",
    "Ruslan", "Sənan", "Mirzə", "Ceyhun", "Pərviz", "Şahin", "Yusif", "İbrahim", "Mehman", "Vahid",
)
FEMALE = (
    "Aysel", "Günay", "Leyla", "Nərmin", "Səbinə", "Aynur", "Lalə", "Könül", "Nigar", "Ülviyyə", "Fidan", "Gülnar",
    "Səadət", "Aytən", "Nərgiz", "Zəhra", "Mələk", "Aygün", "Şəbnəm", "Kəmalə", "Sevinc", "Rəna", "Elnarə", "Türkan",
    "Arzu", "Xədicə", "Fatimə", "Lamiyə", "Aidə", "Nurlana", "Səma", "Jalə", "Vəfa", "Röya", "Sevda", "İlahə",
)
SURNAMES = (
    "Məmmədov", "Əliyev", "Həsənov", "Hüseynov", "Quliyev", "İsmayılov", "Abbasov", "Rzayev", "Babayev", "Cəfərov",
    "Nəsirov", "Kərimov", "Süleymanov", "Əhmədov", "Mustafayev", "Sadıqov", "Qasımov", "Vəliyev", "Musayev", "Orucov",
    "Rəhimov", "Bağırov", "Novruzov", "Zeynalov", "Allahverdiyev", "Paşayev", "Hacıyev", "Salmanov", "Tağıyev",
    "Səfərov", "İbrahimov", "Məlikov", "Əsgərov", "Şükürov", "Bayramov", "Əfəndiyev", "Kazımov", "Yusifov",
)

# (city, weight, districts)
CITIES = (
    ("Bakı", 58, ("Nəsimi", "Yasamal", "Nərimanov", "Səbail", "Xətai", "Binəqədi", "Nizami", "Sabunçu", "Suraxanı", "Xəzər", "Qaradağ")),
    ("Sumqayıt", 8, ("1-ci mikrorayon", "9-cu mikrorayon", "17-ci mikrorayon")),
    ("Xırdalan", 5, ("Abşeron",)),
    ("Gəncə", 7, ("Kəpəz", "Nizami")),
    ("Lənkəran", 3, ("Lənkəran",)),
    ("Mingəçevir", 3, ("Mingəçevir",)),
    ("Şəki", 3, ("Şəki",)),
    ("Quba", 3, ("Quba",)),
    ("Naxçıvan", 3, ("Naxçıvan",)),
    ("Şirvan", 2, ("Şirvan",)),
    ("Şamaxı", 2, ("Şamaxı",)),
    ("Qəbələ", 2, ("Qəbələ",)),
)
STREETS = (
    "Nizami küç.", "Füzuli küç.", "Azadlıq pr.", "Neftçilər pr.", "Atatürk pr.", "Tbilisi pr.", "Babək pr.",
    "Bülbül pr.", "Şərifzadə küç.", "İnşaatçılar pr.", "Moskva pr.", "Qara Qarayev pr.", "Xocalı pr.",
    "Səməd Vurğun küç.", "Üzeyir Hacıbəyov küç.", "Cəfər Cabbarlı küç.", "Mətbuat pr.", "Heydər Əliyev pr.",
    "Zərdabi pr.", "Yusif Səfərov küç.", "Rəsul Rza küç.", "Nəriman Nərimanov pr.", "Koroğlu Rəhimov küç.", "İstiqlaliyyət küç.",
)
MOBILE_PREFIXES = ("50", "51", "55", "70", "77", "99", "10")

COMPANY_ROOTS = (
    "Xəzər", "Qafqaz", "Araz", "Kür", "Şirvan", "Abşeron", "Göygöl", "Şahdağ", "Talış", "Murov", "Ulduz", "Günəş",
    "Bulaq", "Səhər", "Dalğa", "İnci", "Ləman", "Zirvə", "Mərcan", "Vüsət", "Nur", "Yaşıl Vadi", "Karvan", "Ağ Şəhər",
)
# (business word, economic activity code, typical turnover multiplier)
COMPANY_TRADES = (
    ("Tikinti", "41.20", 3.0), ("İnşaat", "42.11", 3.5), ("Logistika", "49.41", 2.0), ("Ticarət", "46.90", 2.5),
    ("Aqro", "01.11", 1.2), ("Texnologiya", "62.01", 1.8), ("Servis", "33.12", 1.0), ("Trans", "49.41", 1.6),
    ("Energetika", "35.11", 4.0), ("Qida", "10.89", 1.5), ("Konsaltinq", "70.22", 0.8), ("Med", "86.21", 1.1),
    ("Market", "47.11", 2.2), ("Mebel", "31.09", 0.9), ("Tekstil", "13.92", 0.9), ("Turizm", "79.11", 0.8),
    ("Restoran", "56.10", 0.7), ("Avto", "45.20", 1.0), ("Aptek", "47.73", 1.3), ("Dizayn", "74.10", 0.5),
)

ECONOMIC_ACTIVITIES = (
    # (code, name, level, parent)
    ("A", "Kənd təsərrüfatı, meşə təsərrüfatı və balıqçılıq", 1, None),
    ("01.11", "Taxıl, paxlalı və yağlı bitkilərin becərilməsi", 2, "A"),
    ("C", "Emal sənayesi", 1, None),
    ("10.89", "Digər qida məhsullarının istehsalı", 2, "C"),
    ("13.92", "Hazır tekstil məmulatlarının istehsalı", 2, "C"),
    ("31.09", "Digər mebellərin istehsalı", 2, "C"),
    ("33.12", "Maşın və avadanlıqların təmiri", 2, "C"),
    ("D", "Elektrik enerjisi, qaz və buxar təchizatı", 1, None),
    ("35.11", "Elektrik enerjisinin istehsalı", 2, "D"),
    ("F", "Tikinti", 1, None),
    ("41.20", "Yaşayış və qeyri-yaşayış binalarının tikintisi", 2, "F"),
    ("42.11", "Avtomobil yollarının tikintisi", 2, "F"),
    ("G", "Topdan və pərakəndə ticarət; avtomobillərin təmiri", 1, None),
    ("45.20", "Avtomobillərə texniki xidmət və təmir", 2, "G"),
    ("46.90", "İxtisaslaşdırılmamış topdan ticarət", 2, "G"),
    ("47.11", "Ərzaq üstünlük təşkil edən pərakəndə ticarət", 2, "G"),
    ("47.73", "Əczaçılıq məhsullarının pərakəndə ticarəti", 2, "G"),
    ("H", "Nəqliyyat və anbar təsərrüfatı", 1, None),
    ("49.41", "Avtomobil nəqliyyatı ilə yük daşınması", 2, "H"),
    ("I", "Turistlərin yerləşdirilməsi və ictimai iaşə", 1, None),
    ("56.10", "Restoranların fəaliyyəti", 2, "I"),
    ("J", "İnformasiya və rabitə", 1, None),
    ("62.01", "Kompüter proqramlaşdırması", 2, "J"),
    ("M", "Peşə, elmi və texniki fəaliyyət", 1, None),
    ("70.22", "Biznes və idarəetmə üzrə məsləhət", 2, "M"),
    ("74.10", "İxtisaslaşdırılmış dizayn fəaliyyəti", 2, "M"),
    ("N", "İnzibati və yardımçı xidmətlər", 1, None),
    ("79.11", "Turizm agentliklərinin fəaliyyəti", 2, "N"),
    ("Q", "Səhiyyə və sosial xidmətlər", 1, None),
    ("86.21", "Ümumi tibbi praktika", 2, "Q"),
)

CURRENCIES = (
    # (code, numeric, name, minor units)
    ("AZN", "944", "Azərbaycan manatı", 2),
    ("USD", "840", "ABŞ dolları", 2),
    ("EUR", "978", "Avro", 2),
    ("RUB", "643", "Rusiya rublu", 2),
    ("GBP", "826", "İngilis funt sterlinqi", 2),
    ("TRY", "949", "Türkiyə lirəsi", 2),
    ("GEL", "981", "Gürcüstan larisi", 2),
)
# Approximate CBAR official rate per `nominal` units, used as the start of a gentle random walk.
FX_START = {"USD": (1, 1.7000), "EUR": (1, 1.9650), "RUB": (100, 2.0850), "GBP": (1, 2.2700), "TRY": (1, 0.0415), "GEL": (1, 0.6300)}

COUNTRIES = (
    # (alpha2, alpha3, name, high risk)
    ("AZ", "AZE", "Azərbaycan", False), ("TR", "TUR", "Türkiyə", False), ("RU", "RUS", "Rusiya", False),
    ("GE", "GEO", "Gürcüstan", False), ("KZ", "KAZ", "Qazaxıstan", False), ("UZ", "UZB", "Özbəkistan", False),
    ("UA", "UKR", "Ukrayna", False), ("DE", "DEU", "Almaniya", False), ("GB", "GBR", "Birləşmiş Krallıq", False),
    ("US", "USA", "Amerika Birləşmiş Ştatları", False), ("AE", "ARE", "Birləşmiş Ərəb Əmirlikləri", False),
    ("CN", "CHN", "Çin", False), ("FR", "FRA", "Fransa", False), ("IT", "ITA", "İtaliya", False),
    ("NL", "NLD", "Niderland", False), ("IL", "ISR", "İsrail", False), ("KR", "KOR", "Cənubi Koreya", False),
    ("IR", "IRN", "İran", True), ("KP", "PRK", "Şimali Koreya", True), ("MM", "MMR", "Myanma", True),
    ("SY", "SYR", "Suriya", True), ("AF", "AFG", "Əfqanıstan", True),
)

HOLIDAYS_2026 = (
    ("2026-01-01", "Yeni il", "PUBLIC_HOLIDAY"), ("2026-01-02", "Yeni il", "PUBLIC_HOLIDAY"),
    ("2026-01-20", "Ümumxalq Hüzn Günü", "PUBLIC_HOLIDAY"), ("2026-03-08", "Qadınlar günü", "PUBLIC_HOLIDAY"),
    ("2026-03-09", "Qadınlar günü (köçürülmüş istirahət)", "TRANSFERRED_DAY_OFF"),
    ("2026-03-20", "Novruz bayramı", "PUBLIC_HOLIDAY"), ("2026-03-21", "Novruz bayramı", "PUBLIC_HOLIDAY"),
    ("2026-03-22", "Novruz bayramı", "PUBLIC_HOLIDAY"), ("2026-03-23", "Novruz bayramı", "PUBLIC_HOLIDAY"),
    ("2026-03-24", "Novruz bayramı", "PUBLIC_HOLIDAY"), ("2026-03-25", "Ramazan bayramı (köçürülmüş)", "TRANSFERRED_DAY_OFF"),
    ("2026-05-09", "Faşizm üzərində qələbə günü", "PUBLIC_HOLIDAY"), ("2026-05-27", "Qurban bayramı", "PUBLIC_HOLIDAY"),
    ("2026-05-28", "Müstəqillik günü", "PUBLIC_HOLIDAY"), ("2026-06-15", "Milli Qurtuluş günü", "PUBLIC_HOLIDAY"),
    ("2026-06-26", "Silahlı Qüvvələr günü", "PUBLIC_HOLIDAY"), ("2026-11-08", "Zəfər günü", "PUBLIC_HOLIDAY"),
    ("2026-11-09", "Dövlət Bayrağı günü", "PUBLIC_HOLIDAY"), ("2026-11-10", "Zəfər günü (köçürülmüş)", "TRANSFERRED_DAY_OFF"),
    ("2026-12-31", "Dünya azərbaycanlılarının həmrəyliyi günü", "PUBLIC_HOLIDAY"),
)

DOMESTIC_BANKS = (
    "Kapital Bank ASC", "Azərbaycan Beynəlxalq Bankı ASC", "PAŞA Bank ASC", "Xalq Bank ASC", "Bank Respublika ASC",
    "AccessBank QSC", "Yelo Bank ASC", "Unibank KB ASC", "Rabitəbank ASC", "Bank of Baku ASC", "Expressbank ASC",
    "Ziraat Bank Azərbaycan ASC", "Yapı Kredi Bank Azərbaycan QSC", "Premium Bank ASC", "AFB Bank ASC",
)
FOREIGN_BANKS = (
    ("TR", "Türkiye İş Bankası A.Ş."), ("TR", "Akbank T.A.Ş."), ("DE", "Commerzbank AG"), ("DE", "Deutsche Bank AG"),
    ("GB", "Barclays Bank PLC"), ("US", "Citibank N.A."), ("AE", "Emirates NBD Bank PJSC"), ("GE", "TBC Bank JSC"),
    ("RU", "Bank VTB PAO"), ("KZ", "Halyk Bank JSC"), ("CN", "Bank of China Ltd"), ("IT", "UniCredit S.p.A."),
)

DOCUMENT_TYPES = (
    # (code, name, applies_to, requires_expiry)
    ("ID_CARD", "Azərbaycan Respublikası vətəndaşının şəxsiyyət vəsiqəsi", "INDIVIDUAL", True),
    ("PASSPORT", "Ümumvətəndaş pasportu", "INDIVIDUAL", True),
    ("FOREIGN_PASSPORT", "Xarici ölkə pasportu", "INDIVIDUAL", True),
    ("RESIDENCE_PERMIT", "Daimi yaşamaq icazəsi", "INDIVIDUAL", True),
    ("TAX_CERTIFICATE", "VÖEN şəhadətnaməsi", "ANY", False),
    ("STATE_REGISTRATION", "Dövlət qeydiyyatı haqqında çıxarış", "ORGANIZATION", False),
    ("CHARTER", "Nizamnamə", "ORGANIZATION", False),
)

# (code, name, product line)
PRODUCT_CATEGORIES = (
    ("CUR", "Cari hesablar", "CURRENT_ACCOUNT"), ("SAV", "Əmanət hesabları", "SAVINGS"),
    ("TD", "Müddətli əmanətlər", "TERM_DEPOSIT"), ("DEBIT", "Debet kartlar", "DEBIT_CARD"),
    ("CREDIT", "Kredit kartları", "CREDIT_CARD"), ("CONS", "İstehlak kreditləri", "CONSUMER_LOAN"),
    ("MORT", "İpoteka kreditləri", "MORTGAGE"), ("BIZ", "Biznes kreditləri", "BUSINESS_LOAN"),
    ("CRL", "Kredit xətləri", "CREDIT_LINE"), ("OVD", "Overdraftlar", "OVERDRAFT"),
)
# (code, name, category, customer type, min/max term months, min/max amount, launch, withdrawal, status)
PRODUCTS = (
    ("CA_IND", "Fərdi cari hesab", "CUR", "INDIVIDUAL", None, None, None, None, "2015-01-01", None, "ACTIVE"),
    ("CA_BIZ", "Biznes cari hesab", "CUR", "LEGAL_ENTITY", None, None, None, None, "2015-01-01", None, "ACTIVE"),
    ("CA_IE", "Fərdi sahibkar cari hesabı", "CUR", "INDIVIDUAL_ENTREPRENEUR", None, None, None, None, "2016-03-01", None, "ACTIVE"),
    ("SAV_FLEX", "Çevik əmanət hesabı", "SAV", "INDIVIDUAL", None, None, 10, None, "2018-06-01", None, "ACTIVE"),
    ("TD_CLASSIC", "Klassik müddətli əmanət", "TD", "INDIVIDUAL", 3, 36, 100, 1000000, "2015-01-01", None, "ACTIVE"),
    ("TD_BIZ", "Biznes depoziti", "TD", "LEGAL_ENTITY", 1, 24, 10000, 10000000, "2016-01-01", None, "ACTIVE"),
    ("DC_CLASSIC", "Debet kart Classic", "DEBIT", "INDIVIDUAL", 36, 36, None, None, "2015-01-01", None, "ACTIVE"),
    ("DC_GOLD", "Debet kart Gold", "DEBIT", "INDIVIDUAL", 36, 36, None, None, "2017-01-01", None, "ACTIVE"),
    ("DC_BIZ", "Biznes debet kart", "DEBIT", "ANY", 36, 36, None, None, "2016-01-01", None, "ACTIVE"),
    ("CC_CLASSIC", "Kredit kartı Classic", "CREDIT", "INDIVIDUAL", 36, 36, 300, 10000, "2018-01-01", None, "ACTIVE"),
    ("CC_PLATINUM", "Kredit kartı Platinum", "CREDIT", "INDIVIDUAL", 36, 36, 3000, 30000, "2020-05-01", None, "ACTIVE"),
    ("CL_CASH", "Nağd kredit", "CONS", "INDIVIDUAL", 6, 60, 300, 50000, "2015-01-01", None, "ACTIVE"),
    ("CL_EXPRESS", "Ekspress kredit", "CONS", "INDIVIDUAL", 3, 24, 100, 5000, "2017-01-01", "2025-06-30", "WITHDRAWN"),
    ("MORT_STD", "İpoteka krediti", "MORT", "INDIVIDUAL", 60, 300, 20000, 500000, "2015-01-01", None, "ACTIVE"),
    ("BL_SME", "KOB krediti", "BIZ", "ANY", 6, 60, 5000, 1000000, "2015-01-01", None, "ACTIVE"),
    ("BL_INVEST", "İnvestisiya krediti", "BIZ", "LEGAL_ENTITY", 24, 84, 100000, 5000000, "2019-01-01", None, "ACTIVE"),
    ("CRL_BIZ", "Biznes kredit xətti", "CRL", "LEGAL_ENTITY", 12, 36, 50000, 3000000, "2016-01-01", None, "ACTIVE"),
    ("OVD_BIZ", "Biznes overdraft", "OVD", "ANY", 12, 12, 1000, 200000, "2016-01-01", None, "ACTIVE"),
)

FEE_TYPES = (
    # (code, name, category)
    ("ACC_MAINT", "Hesaba aylıq xidmət haqqı", "ACCOUNT_SERVICE"), ("CARD_ANNUAL", "Kartın illik xidmət haqqı", "CARD"),
    ("CARD_MONTHLY", "Kartın aylıq xidmət haqqı", "CARD"), ("SWIFT_FEE", "SWIFT köçürmə komissiyası", "TRANSFER"),
    ("DOMESTIC_FEE", "Ölkədaxili köçürmə komissiyası", "TRANSFER"), ("CASH_OUT_FEE", "Nağd vəsaitin çıxarılması komissiyası", "CASH"),
    ("LOAN_ISSUE_FEE", "Kreditin verilməsi komissiyası", "LOAN"), ("STATEMENT_FEE", "Hesab çıxarışı haqqı", "OTHER"),
)

# (code, name, direction, category, reversible)
TRANSACTION_TYPES = (
    ("OPENING_BALANCE", "İlkin qalıq (köçürülmüş)", "BOTH", "ADJUSTMENT", False),
    ("SALARY_IN", "Əmək haqqı mədaxili", "CREDIT", "TRANSFER", True),
    ("TRANSFER_IN", "Daxil olan köçürmə", "CREDIT", "TRANSFER", True),
    ("TRANSFER_OUT", "Ölkədaxili köçürmə", "DEBIT", "TRANSFER", True),
    ("SWIFT_OUT", "Beynəlxalq köçürmə (SWIFT)", "DEBIT", "TRANSFER", True),
    ("SWIFT_IN", "Daxil olan beynəlxalq köçürmə (SWIFT)", "CREDIT", "TRANSFER", True),
    ("INTERNAL_TRANSFER", "Bank daxili köçürmə", "BOTH", "TRANSFER", True),
    ("BUDGET_PAYMENT", "Büdcə ödənişi", "DEBIT", "TRANSFER", False),
    ("PAYMENT_RETURN", "Ödənişin geri qaytarılması", "CREDIT", "TRANSFER", False),
    ("CASH_DEPOSIT", "Nağd mədaxil", "CREDIT", "CASH", True),
    ("CASH_WITHDRAWAL", "Nağd məxaric (filial)", "DEBIT", "CASH", True),
    ("ATM_WITHDRAWAL", "Bankomatdan nağd çıxarış", "DEBIT", "CARD", True),
    ("CARD_PURCHASE", "Kartla ödəniş (POS)", "DEBIT", "CARD", True),
    ("ECOM_PURCHASE", "İnternetdə kartla ödəniş", "DEBIT", "CARD", True),
    ("CARD_REFUND", "Kart əməliyyatının qaytarılması", "CREDIT", "CARD", False),
    ("INTEREST_CREDIT", "Faiz ödənişi", "CREDIT", "INTEREST", True),
    ("INTEREST_CHARGE", "Faiz tutulması", "DEBIT", "INTEREST", True),
    ("TAX_WITHHOLDING", "Ödəmə mənbəyində vergi", "DEBIT", "ADJUSTMENT", False),
    ("FEE_CHARGE", "Komissiya tutulması", "DEBIT", "FEE", True),
    ("FX_SELL", "Valyuta satışı", "DEBIT", "FX", False),
    ("FX_BUY", "Valyuta alışı", "CREDIT", "FX", False),
    ("LOAN_DISBURSEMENT", "Kreditin verilməsi", "CREDIT", "LOAN", False),
    ("LOAN_REPAYMENT", "Kreditin ödənilməsi", "DEBIT", "LOAN", True),
    ("REVERSAL", "Əməliyyatın ləğvi (storno)", "BOTH", "ADJUSTMENT", False),
)

COLLATERAL_TYPES = (
    # (code, name, haircut %, registration)
    ("REAL_ESTATE_RES", "Yaşayış daşınmaz əmlakı", 30, True), ("REAL_ESTATE_COM", "Kommersiya daşınmaz əmlakı", 40, True),
    ("VEHICLE", "Nəqliyyat vasitəsi", 45, True), ("EQUIPMENT", "Avadanlıq", 50, False),
    ("GOODS_IN_TURNOVER", "Dövriyyədəki mallar", 60, False), ("DEPOSIT", "Əmanət (depozit) girovu", 5, False),
    ("GOLD", "Qızıl məmulatlar", 20, False), ("LAND", "Torpaq sahəsi", 50, True),
)

# (mcc, description, high risk, merchant name stems)
MCCS = (
    ("5411", "Ərzaq mağazaları, supermarketlər", False, ("Market", "Supermarket", "Ərzaq")),
    ("5499", "Müxtəlif ərzaq mağazaları", False, ("Delikates", "Bazarça")),
    ("5812", "Restoranlar", False, ("Restoran", "Ləzzət Evi", "Kabab Evi")),
    ("5814", "Fast-food restoranları", False, ("Burger", "Dönər", "Pizza")),
    ("5541", "Yanacaqdoldurma məntəqələri", False, ("Petrol", "YDM")),
    ("5912", "Apteklər", False, ("Aptek", "Farma")),
    ("5651", "Ailə geyim mağazaları", False, ("Geyim", "Moda")),
    ("5732", "Elektronika mağazaları", False, ("Elektronika", "Texno")),
    ("5311", "Univermaqlar", False, ("Univermaq", "Mall")),
    ("4111", "Şəhər daxili sərnişin daşınması", False, ("Metro", "Bakı Kart")),
    ("4121", "Taksi xidmətləri", False, ("Taksi",)),
    ("4814", "Telekommunikasiya xidmətləri", False, ("Mobil", "Telekom")),
    ("4900", "Kommunal xidmətlər", False, ("Kommunal",)),
    ("5200", "Ev əşyaları və tikinti materialları", False, ("Tikinti Materialları", "Ev Dünyası")),
    ("5945", "Oyuncaq və hobbi mağazaları", False, ("Oyuncaq",)),
    ("5977", "Kosmetika mağazaları", False, ("Kosmetika", "Gözəllik")),
    ("7011", "Otellər", False, ("Otel", "Resort")),
    ("4511", "Aviaşirkətlər", False, ("Air", "Avia")),
    ("7832", "Kinoteatrlar", False, ("Kino",)),
    ("8062", "Xəstəxanalar", False, ("Klinika", "Med")),
    ("8220", "Universitetlər, kolleclər", False, ("Akademiya", "Kollec")),
    ("5999", "Digər pərakəndə ticarət", False, ("Mağaza",)),
    ("5968", "Abunə xidmətləri (onlayn)", False, ("Stream", "Online")),
    ("5815", "Rəqəmsal məhsullar", False, ("Digital", "Apps")),
    ("4829", "Pul köçürmələri", True, ("Money Transfer",)),
    ("6051", "Kvazi-nağd (kriptovalyuta, çiplər)", True, ("Crypto Exchange",)),
    ("7995", "Mərc oyunları", True, ("Bet",)),
    ("6011", "Bankomatlar (nağd vəsait)", False, ()),
)

SEGMENTS = (
    ("MASS", "Kütləvi", "RETAIL"), ("AFFLUENT", "Varlı", "RETAIL"), ("PREMIUM", "Premium", "RETAIL"),
    ("PRIVATE", "Özəl bankçılıq", "RETAIL"), ("MICRO", "Mikro biznes", "BUSINESS"), ("SME", "Kiçik və orta biznes", "BUSINESS"),
    ("CORPORATE", "Korporativ", "BUSINESS"),
)

CHANNELS = (
    ("BRANCH", "Filial", "BRANCH"), ("ATM", "Bankomat", "ATM"), ("IB", "İnternet bankçılıq", "INTERNET_BANKING"),
    ("MB", "Mobil bankçılıq", "MOBILE_BANKING"), ("POS", "POS-terminal", "POS"), ("CC", "Çağrı mərkəzi", "CALL_CENTER"),
    ("API", "Açıq bankçılıq API", "API"), ("USSD", "USSD xidməti (dayandırılıb)", "MOBILE_BANKING"),
)

BRANCHES = (
    # (code, name, type, city, district, parent code)
    ("000", "Baş ofis", "HEAD_OFFICE", "Bakı", "Səbail", None),
    ("100", "Korporativ bankçılıq departamenti", "DIVISION", "Bakı", "Səbail", "000"),
    ("001", "Nəsimi filialı", "BRANCH", "Bakı", "Nəsimi", "000"), ("002", "Yasamal filialı", "BRANCH", "Bakı", "Yasamal", "000"),
    ("003", "Nərimanov filialı", "BRANCH", "Bakı", "Nərimanov", "000"), ("004", "Xətai filialı", "BRANCH", "Bakı", "Xətai", "000"),
    ("005", "Binəqədi filialı", "BRANCH", "Bakı", "Binəqədi", "000"), ("006", "Gənclik filialı", "BRANCH", "Bakı", "Nərimanov", "000"),
    ("007", "Sumqayıt filialı", "BRANCH", "Sumqayıt", "1-ci mikrorayon", "000"), ("008", "Xırdalan filialı", "BRANCH", "Xırdalan", "Abşeron", "000"),
    ("009", "Gəncə filialı", "BRANCH", "Gəncə", "Kəpəz", "000"), ("010", "Lənkəran filialı", "BRANCH", "Lənkəran", "Lənkəran", "000"),
    ("011", "Mingəçevir filialı", "BRANCH", "Mingəçevir", "Mingəçevir", "000"), ("012", "Şəki filialı", "BRANCH", "Şəki", "Şəki", "000"),
    ("013", "Quba filialı", "BRANCH", "Quba", "Quba", "000"), ("014", "Naxçıvan filialı", "BRANCH", "Naxçıvan", "Naxçıvan", "000"),
    ("015", "Şirvan filialı", "BRANCH", "Şirvan", "Şirvan", "000"), ("016", "Qəbələ filialı", "BRANCH", "Qəbələ", "Qəbələ", "000"),
    ("017", "Köhnə Sabunçu filialı", "BRANCH", "Bakı", "Sabunçu", "000"),
)

POSITIONS_HEAD = (
    "İdarə Heyətinin sədri", "Risklərin idarə edilməsi departamentinin direktoru", "Komplayens departamentinin direktoru",
    "Maliyyə departamentinin direktoru", "Pərakəndə bankçılıq departamentinin direktoru", "İT departamentinin direktoru",
)
POSITIONS_BRANCH = (
    "Müştəri xidmətləri üzrə mütəxəssis", "Kassir", "Kredit mütəxəssisi", "Müştəri münasibətləri meneceri",
    "Əməliyyat mütəxəssisi", "Baş mühasib",
)

# Chart of accounts: (code, name, class, normal balance, parent, postable)
GL_ACCOUNTS = (
    ("1000", "Aktivlər", "ASSET", "DEBIT", None, False),
    ("1010", "Kassa – nağd vəsait", "ASSET", "DEBIT", "1000", True),
    ("1020", "Bankomatlardakı nağd vəsait", "ASSET", "DEBIT", "1000", True),
    ("1100", "AMB-dəki müxbir hesab (AZİPS/XÖHKS)", "ASSET", "DEBIT", "1000", True),
    ("1110", "Xarici banklardakı nostro hesablar", "ASSET", "DEBIT", "1000", True),
    ("1300", "Fiziki şəxslərə verilmiş kreditlər", "ASSET", "DEBIT", "1000", True),
    ("1310", "Hüquqi şəxslərə və sahibkarlara verilmiş kreditlər", "ASSET", "DEBIT", "1000", True),
    ("1400", "Kart sistemləri ilə hesablaşmalar", "ASSET", "DEBIT", "1000", True),
    ("2000", "Öhdəliklər", "LIABILITY", "CREDIT", None, False),
    ("2100", "Fiziki şəxslərin cari hesabları", "LIABILITY", "CREDIT", "2000", True),
    ("2110", "Hüquqi şəxslərin və sahibkarların cari hesabları", "LIABILITY", "CREDIT", "2000", True),
    ("2120", "Kart hesabları", "LIABILITY", "CREDIT", "2000", True),
    ("2200", "Əmanət hesabları", "LIABILITY", "CREDIT", "2000", True),
    ("2210", "Fiziki şəxslərin müddətli əmanətləri", "LIABILITY", "CREDIT", "2000", True),
    ("2220", "Hüquqi şəxslərin müddətli depozitləri", "LIABILITY", "CREDIT", "2000", True),
    ("2410", "Büdcə ilə hesablaşmalar və ödənilməli vergilər", "LIABILITY", "CREDIT", "2000", True),
    ("2500", "Tranzit hesablaşmalar", "LIABILITY", "CREDIT", "2000", True),
    ("2600", "Valyuta mövqeyi", "LIABILITY", "CREDIT", "2000", True),
    ("3000", "Kapital", "EQUITY", "CREDIT", None, False),
    ("3100", "Nizamnamə kapitalı", "EQUITY", "CREDIT", "3000", True),
    ("4000", "Gəlirlər", "INCOME", "CREDIT", None, False),
    ("4100", "Kreditlər üzrə faiz gəlirləri", "INCOME", "CREDIT", "4000", True),
    ("4110", "Kredit kartları üzrə faiz gəlirləri", "INCOME", "CREDIT", "4000", True),
    ("4200", "Komissiya gəlirləri", "INCOME", "CREDIT", "4000", True),
    ("4400", "Cərimə və dəbbə pulu gəlirləri", "INCOME", "CREDIT", "4000", True),
    ("5000", "Xərclər", "EXPENSE", "DEBIT", None, False),
    ("5100", "Əmanətlər üzrə faiz xərcləri", "EXPENSE", "DEBIT", "5000", True),
    ("9000", "Balansdankənar hesablar", "OFF_BALANCE", "DEBIT", None, False),
    ("9100", "Alınmış girovlar", "OFF_BALANCE", "DEBIT", "9000", True),
    ("9200", "İstifadə olunmamış kredit xətləri", "OFF_BALANCE", "DEBIT", "9000", True),
)
