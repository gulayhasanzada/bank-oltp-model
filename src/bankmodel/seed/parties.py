"""Parties and customers: individuals, companies, sole proprietors, their documents, contacts, KYC and screening."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from bankmodel.seed import data
from bankmodel.seed.core import END, START, add_months, at, days, money
from bankmodel.seed.reference import Ctx, translit


@dataclass
class Cust:
    kind: str  # IND | LE | IE
    party: dict
    customer: dict | None = None
    person: dict | None = None  # individual_profile
    org: dict | None = None  # organization_profile
    city: str = "Bakı"
    branch: dict | None = None
    income: Decimal = Decimal(0)  # individuals: monthly net income; business: monthly turnover
    employment: str | None = None
    segment: str = "MASS"
    risk: str = "LOW"
    since: date = START
    trade: str | None = None
    employer: "Cust | None" = None
    salary_day: int = 5
    distress: bool = False  # will miss loan payments
    accounts: list = field(default_factory=list)
    beneficiaries: list = field(default_factory=list)
    staff: list = field(default_factory=list)  # business: individual customers on its payroll
    spouse: "Cust | None" = None
    officers: list = field(default_factory=list)  # business: (party, role)
    main: object = None  # main operating account (Acct)
    credit_card: object = None  # credit card account (Acct)
    closed: bool = False
    loans: list = field(default_factory=list)

    @property
    def party_id(self):
        return self.party["party_id"]

    @property
    def name(self) -> str:
        return self.party["display_name"]


N_INDIVIDUAL, N_LEGAL, N_IE = 850, 100, 50


class People:
    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.fins: set[str] = set()
        self.voens: set[str] = set()
        self.doc_numbers: set[str] = set()
        self.cif = iter(range(100001, 999999))

    def fin(self) -> str:
        alphabet = "0123456789ABCDEFGHJKLMNPRSTUVXYZ"
        while True:
            v = "".join(self.ctx.rng.pick(alphabet) for _ in range(7))
            if v not in self.fins:
                self.fins.add(v)
                return v

    def voen(self, individual: bool) -> str:
        while True:
            v = self.ctx.rng.digits(9) + ("2" if individual else "1")
            if v[0] != "0" and v not in self.voens:
                self.voens.add(v)
                return v


def build(ctx: Ctx) -> list[Cust]:
    ppl = People(ctx)
    ctx.people = ppl
    customers: list[Cust] = []
    for _ in range(N_INDIVIDUAL):
        customers.append(_individual_customer(ctx, ppl))
    for i in range(N_LEGAL + N_IE):
        customers.append(_business_customer(ctx, ppl, "LE" if i < N_LEGAL else "IE"))
    _relationships(ctx, ppl, customers)
    _special_parties(ctx, ppl)
    return customers


# ---------------------------------------------------------------------------------------------------------------
def _person(ctx: Ctx, ppl: People, moment, status="ACTIVE", foreign=False, min_age=18, max_age=78):
    rng, db = ctx.rng, ctx.db
    male = rng.chance(0.5)
    first = rng.pick(data.MALE if male else data.FEMALE)
    root = rng.pick(data.SURNAMES)
    last = root if male else root + "a"
    father = rng.pick(data.MALE)
    patronymic = f"{father} {'oğlu' if male else 'qızı'}"
    citizenship = rng.weighted({"TR": 35, "RU": 30, "GE": 15, "UA": 10, "DE": 5, "IR": 5}) if foreign else "AZ"
    age = min(max(int(rng.triangular(min_age, max_age, 36)), min_age), max_age)
    birth = date(END.year - age, rng.randint(1, 12), rng.randint(1, 28))
    city = rng.weighted({c: w for c, w, _ in data.CITIES})
    display = f"{last} {first} {patronymic}" if not foreign else f"{translit(last)} {translit(first)}"
    party = db.add("party", moment, residence_country_id=ctx.country["AZ"]["country_id"], party_type="INDIVIDUAL",
                   display_name=display, is_resident=True, status=status)
    employment = rng.weighted({"EMPLOYED": 64, "SELF_EMPLOYED": 9, "UNEMPLOYED": 5, "RETIRED": 14 if age < 62 else 80, "STUDENT": 8 if age < 25 else 0})
    if age >= 63 and employment != "RETIRED" and rng.chance(0.7):
        employment = "RETIRED"
    income = {
        "EMPLOYED": rng.lognormvariate(6.95, 0.55), "SELF_EMPLOYED": rng.lognormvariate(7.1, 0.7), "UNEMPLOYED": rng.uniform(0, 250),
        "RETIRED": rng.uniform(320, 900), "STUDENT": rng.uniform(0, 400),
    }[employment]
    income = money(max(income, 0))
    if employment == "EMPLOYED":
        income = max(income, money(400))  # 2026 minimum wage area
    person = db.add(
        "individual_profile", moment, party_id=party["party_id"], citizenship_country_id=ctx.country[citizenship]["country_id"],
        last_name=last, first_name=first, patronymic=patronymic if citizenship == "AZ" else None, birth_date=birth,
        birth_place=city if citizenship == "AZ" else None, gender="MALE" if male else "FEMALE",
        fin=ppl.fin() if citizenship == "AZ" else None, is_pep=rng.chance(0.008),
        marital_status=rng.weighted({"SINGLE": 30 if age < 30 else 10, "MARRIED": 60, "DIVORCED": 8, "WIDOWED": 2 if age < 60 else 15}),
        employment_status=employment, monthly_income_azn=income if income > 0 else None)
    return party, person, city, employment, income


def _identity_docs(ctx: Ctx, ppl: People, party, person, moment) -> None:
    rng, db = ctx.rng, ctx.db
    az = person["citizenship_country_id"] == ctx.country["AZ"]["country_id"]
    if az:
        issued = rng.date_between(max(add_months(person["birth_date"], 12 * 16), date(2014, 1, 1)), min(moment.date(), END))
        if issued >= date(2018, 9, 1):
            series, number = "AZE", rng.digits(8)
        else:
            series, number = "AA", rng.digits(7)
        while series + number in ppl.doc_numbers:
            number = rng.digits(len(number))
        ppl.doc_numbers.add(series + number)
        expiry = add_months(issued, 120)
        db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["ID_CARD"]["document_type_id"],
               issuing_country_id=ctx.country["AZ"]["country_id"], document_series=series, document_number=number, issue_date=issued,
               expiry_date=expiry, issuing_authority="Azərbaycan Respublikası Daxili İşlər Nazirliyi", is_primary=True,
               is_verified=True)
        if rng.chance(0.25):
            p_issued = rng.date_between(issued, min(moment.date(), END))
            num = rng.digits(8)
            db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["PASSPORT"]["document_type_id"],
                   issuing_country_id=ctx.country["AZ"]["country_id"], document_series="C", document_number=num, issue_date=p_issued,
                   expiry_date=add_months(p_issued, 120), issuing_authority="Dövlət Miqrasiya Xidməti", is_verified=rng.chance(0.8))
    else:
        cc = person["citizenship_country_id"]
        issued = rng.date_between(date(2017, 1, 1), min(moment.date(), END))
        db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["FOREIGN_PASSPORT"]["document_type_id"],
               issuing_country_id=cc, document_series=None, document_number=f"U{rng.digits(8)}", issue_date=issued,
               expiry_date=add_months(issued, 120), is_primary=True, is_verified=True)
        r_issued = rng.date_between(date(2020, 1, 1), min(moment.date(), END))
        db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["RESIDENCE_PERMIT"]["document_type_id"],
               issuing_country_id=ctx.country["AZ"]["country_id"], document_series="DY", document_number=rng.digits(7), issue_date=r_issued,
               expiry_date=add_months(r_issued, 60), issuing_authority="Dövlət Miqrasiya Xidməti", is_verified=True)


def _address(ctx: Ctx, party_id, city, kind, moment, primary=True, frm=None, to=None) -> None:
    rng = ctx.rng
    districts = next(d for c, _, d in data.CITIES if c == city)
    line = f"{rng.pick(data.STREETS)} {rng.randint(1, 250)}" + (f", m. {rng.randint(1, 180)}" if kind in ("REGISTRATION", "ACTUAL") and rng.chance(0.7) else "")
    postal = f"AZ{1000 + rng.randint(0, 150) if city == 'Bakı' else rng.randint(2000, 6900)}"
    ctx.db.add("party_address", moment, party_id=party_id, country_id=ctx.country["AZ"]["country_id"], address_type=kind,
               address_line=line, city=city, district=rng.pick(districts), postal_code=postal, effective_from=frm or moment.date(),
               effective_to=to, is_primary=primary)


def _contacts(ctx: Ctx, party_id, name_hint: str, moment, business=False) -> None:
    rng, db = ctx.rng, ctx.db
    mobile = f"+994{rng.pick(data.MOBILE_PREFIXES)}{rng.digits(7)}"
    db.add("party_contact", moment, party_id=party_id, contact_type="WORK_PHONE" if business else "MOBILE_PHONE", contact_value=mobile,
           is_primary=True, is_verified=True, verified_at=moment)
    if business or rng.chance(0.6):
        slug = translit(name_hint).lower().replace(" ", ".").replace('"', "")[:24]
        domain = rng.pick(("gmail.com", "mail.ru", "yahoo.com", "outlook.com", "box.az")) if not business else f"{slug.split('.')[0]}.az"
        db.add("party_contact", moment, party_id=party_id, contact_type="EMAIL",
               contact_value=f"{'info' if business else slug}{'' if business else rng.randint(1, 99)}@{domain}",
               is_primary=False, is_verified=rng.chance(0.7))
    if not business and rng.chance(0.15):
        db.add("party_contact", moment, party_id=party_id, contact_type="HOME_PHONE", contact_value=f"+99412{rng.digits(7)}")
    if business and rng.chance(0.05):
        db.add("party_contact", moment, party_id=party_id, contact_type="FAX", contact_value=f"+99412{rng.digits(7)}")
    if business:
        db.add("party_contact", moment, party_id=party_id, contact_type="MOBILE_PHONE",
               contact_value=f"+994{rng.pick(data.MOBILE_PREFIXES)}{rng.digits(7)}", is_verified=True, verified_at=moment)


def _since(ctx: Ctx) -> date:
    rng = ctx.rng
    year = rng.weighted({2014: 3, 2015: 4, 2016: 4, 2017: 5, 2018: 6, 2019: 7, 2020: 7, 2021: 9, 2022: 10, 2023: 12, 2024: 13, 2025: 12, 2026: 8})
    d = date(year, rng.randint(1, 12), rng.randint(1, 28))
    return min(d, days(END, -20))


def _branch_for(ctx: Ctx, city: str):
    options = ctx.branch_by_city.get(city) or ctx.branch_by_city["Bakı"]
    return ctx.rng.pick(options)


def _onboard(ctx: Ctx, ppl: People, cust: Cust, since: date, rm_role: str | None) -> None:
    """customer row, status history, KYC, consents and onboarding screening."""
    rng, db = ctx.rng, ctx.db
    moment = rng.moment(since, 9, 18)
    cust.since = since
    cust.branch = ctx.corporate_division if cust.segment == "CORPORATE" else _branch_for(ctx, cust.city)
    rm = rng.pick(ctx.staff[rm_role]) if rm_role else None
    cust.customer = db.add("customer", moment, party_id=cust.party_id, segment_id=ctx.segment[cust.segment]["segment_id"],
                           home_branch_id=cust.branch["branch_id"], relationship_manager_id=rm["employee_id"] if rm else None,
                           cif_number=f"{next(ppl.cif):08d}", customer_since=since,
                           preferred_language=rng.weighted({"AZ": 82, "RU": 13, "EN": 5}), status="ACTIVE")
    db.add("party_status_history", moment, party_id=cust.party_id, from_status=None, to_status="PROSPECT", changed_at=moment,
           reason_code="ONBOARDING_STARTED")
    db.add("party_status_history", moment, party_id=cust.party_id, from_status="PROSPECT", to_status="ACTIVE",
           changed_at=days_at(moment, 0, 30), reason_code="KYC_APPROVED")
    pep = bool(cust.person and cust.person["is_pep"])
    cust.risk = "HIGH" if pep else rng.weighted({"LOW": 70, "MEDIUM": 25, "HIGH": 5})
    level = "ENHANCED" if cust.risk == "HIGH" else rng.weighted({"SIMPLIFIED": 15, "STANDARD": 85}) if cust.kind == "IND" else "STANDARD"
    officer = _branch_staff(ctx, cust.branch)
    sources = {"IND": ("Əmək haqqı", "Pensiya", "Sahibkarlıq gəliri", "Əmanət faizləri", "Daşınmaz əmlakın icarəsi"),
               "LE": ("Əsas fəaliyyətdən gəlir",), "IE": ("Sahibkarlıq gəliri",)}[cust.kind]
    review = since
    first = True
    cycle = {"LOW": 36, "MEDIUM": 24, "HIGH": 12}[cust.risk]
    while review <= END:
        nxt = add_months(review, cycle)
        db.add("kyc_review", at(review, 11), customer_id=cust.customer["customer_id"],
               reviewed_by_employee_id=officer["employee_id"] if officer else None, review_type="ONBOARDING" if first else "PERIODIC",
               due_diligence_level=level, risk_level=cust.risk, outcome="APPROVED", review_date=review, next_review_date=nxt,
               source_of_funds=rng.pick(sources), comment="PEP statuslu müştəri – rəhbərliyin razılığı alınıb" if pep and first else None)
        first = False
        # some periodic reviews are late, a few are still overdue at the end
        review = days(nxt, rng.randint(0, 45))
        if review <= END and review > days(END, -60) and rng.chance(0.3):
            break
    consents = [("PERSONAL_DATA_PROCESSING", 1.0), ("ELECTRONIC_COMMUNICATION", 0.7), ("MARKETING", 0.4), ("CREDIT_BUREAU_INQUIRY", 0.35)]
    for kind, p in consents:
        if rng.chance(p):
            revoked = at(rng.date_between(days(since, 30), END), 15) if kind == "MARKETING" and rng.chance(0.2) and days(since, 30) < END else None
            db.add("consent", moment, party_id=cust.party_id, consent_type=kind, granted_at=moment, revoked_at=revoked,
                   document_reference=f"RAZ-{since.year}-{rng.digits(6)}")
    screen_party(ctx, cust.party_id, cust.name, moment, lists=("UN", "EU", "LOCAL") + (("PEP",) if cust.kind == "IND" else ()), pep=pep)


def days_at(moment, d: int, minutes: int = 0):
    from datetime import timedelta

    return moment + timedelta(days=d, minutes=minutes)


def _branch_staff(ctx: Ctx, branch) -> dict | None:
    code = branch["branch_code"]
    pool = [e for e in ctx.staff.get("branch_staff", []) + ctx.staff.get("rm", []) if e.get("_branch_code") == code]
    if not pool:
        pool = ctx.staff.get("corporate_rm", [])
    return ctx.rng.pick(pool) if pool else None


def screen_party(ctx: Ctx, party_id, name, moment, lists=("UN", "EU", "LOCAL"), pep=False, force_hit=None) -> list[dict]:
    rng, out = ctx.rng, []
    for lst in lists:
        if force_hit == lst:
            result, score, decided = "TRUE_MATCH", Decimal("97.50"), days_at(moment, 1)
        elif lst == "PEP" and pep:
            result, score, decided = "TRUE_MATCH", Decimal("100.00"), days_at(moment, 0, 40)
        elif rng.chance(0.015):
            result, score, decided = "FALSE_POSITIVE", money(rng.uniform(72, 91)), days_at(moment, rng.randint(0, 2), 90)
        else:
            result, score, decided = "NO_MATCH", None, None
        out.append(ctx.db.add("screening_check", moment, party_id=party_id, screened_at=moment, list_name=lst, screened_name=name,
                              match_score=score, result=result, decided_at=decided))
    return out


# ---------------------------------------------------------------------------------------------------------------
def _individual_customer(ctx: Ctx, ppl: People) -> Cust:
    rng = ctx.rng
    since = _since(ctx)
    moment = rng.moment(since, 9, 18)
    foreign = rng.chance(0.03)
    party, person, city, employment, income = _person(ctx, ppl, moment, foreign=foreign)
    if foreign:
        party["is_resident"] = rng.chance(0.6)
    cust = Cust("IND", party, person=person, city=city, income=income, employment=employment)
    cust.segment = "PRIVATE" if income > 9000 else "PREMIUM" if income > 4000 else "AFFLUENT" if income > 1800 else "MASS"
    cust.salary_day = rng.randint(1, 10) if employment == "EMPLOYED" else rng.randint(10, 20)
    cust.distress = rng.chance(0.07)
    _identity_docs(ctx, ppl, party, person, moment)
    _address(ctx, party["party_id"], city, "REGISTRATION", moment, primary=True, frm=since)
    if rng.chance(0.35):
        _address(ctx, party["party_id"], city, "ACTUAL", moment, primary=False, frm=since)
    if rng.chance(0.08) and since < date(2024, 1, 1):  # moved: old actual address closed
        moved = rng.date_between(days(since, 60), END)
        _address(ctx, party["party_id"], city, "POSTAL", moment, primary=False, frm=since, to=moved)
    _contacts(ctx, party["party_id"], f"{person['first_name']}.{person['last_name']}", moment)
    _onboard(ctx, ppl, cust, since, "rm" if cust.segment in ("PREMIUM", "PRIVATE") else None)
    return cust


def _org_name(ctx: Ctx, kind: str, person=None):
    rng = ctx.rng
    root = rng.pick(data.COMPANY_ROOTS)
    trade, eac, mult = rng.pick(data.COMPANY_TRADES)
    if kind == "IE":
        return f"Fərdi sahibkar {person['last_name']} {person['first_name']}", None, "INDIVIDUAL_ENTREPRENEUR", trade, eac, mult
    form = rng.weighted({"LLC": 78, "OJSC": 5, "CJSC": 8, "NON_PROFIT": 3, "FOREIGN_BRANCH": 3, "LIMITED_PARTNERSHIP": 2, "COOPERATIVE": 1})
    suffix = {"LLC": "MMC", "OJSC": "ASC", "CJSC": "QSC", "NON_PROFIT": "İctimai Birliyi", "FOREIGN_BRANCH": "Azərbaycan filialı",
              "LIMITED_PARTNERSHIP": "Kommandit Ortaqlığı", "COOPERATIVE": "Kooperativi"}[form]
    legal = f'"{root} {trade}" {suffix}'
    return legal, f"{root} {trade}", form, trade, eac, mult


def _business_customer(ctx: Ctx, ppl: People, kind: str) -> Cust:
    rng, db = ctx.rng, ctx.db
    since = _since(ctx)
    moment = rng.moment(since, 9, 18)
    if kind == "IE":
        party, person, city, _, _ = _person(ctx, ppl, moment, min_age=24, max_age=65)
        party["party_type"] = "INDIVIDUAL_ENTREPRENEUR"
        person["employment_status"] = "SELF_EMPLOYED"
        legal, short, form, trade, eac, mult = _org_name(ctx, "IE", person)
        party["display_name"] = legal
        _identity_docs(ctx, ppl, party, person, moment)
    else:
        person = None
        legal, short, form, trade, eac, mult = _org_name(ctx, "LE")
        city = rng.weighted({c: w for c, w, _ in data.CITIES})
        party = db.add("party", moment, residence_country_id=ctx.country["AZ"]["country_id"], party_type="LEGAL_ENTITY",
                       display_name=legal, is_resident=form != "FOREIGN_BRANCH" or rng.chance(0.5), status="ACTIVE")
    size = rng.weighted({"MICRO": 45, "SME": 45, "CORPORATE": 10}) if kind == "LE" else rng.weighted({"MICRO": 85, "SME": 15})
    turnover_year = {"MICRO": rng.uniform(40e3, 400e3), "SME": rng.uniform(400e3, 6e6), "CORPORATE": rng.uniform(6e6, 60e6)}[size] * mult
    reg_date = rng.date_between(date(2003, 1, 1), min(since, date(2025, 12, 31)))
    voen = ppl.voen(kind == "IE")
    org = db.add(
        "organization_profile", moment, party_id=party["party_id"], economic_activity_code_id=ctx.eac[eac]["economic_activity_code_id"],
        registration_country_id=ctx.country["AZ" if form != "FOREIGN_BRANCH" else rng.pick(("TR", "GB", "DE", "AE"))]["country_id"],
        legal_name=legal, short_name=short, voen=voen, legal_form=form,
        registration_number=f"{reg_date.year}{rng.digits(6)}" if kind == "LE" else None, registration_date=reg_date,
        registration_authority="Dövlət Vergi Xidməti", authorized_capital=money(rng.choice((100, 1000, 5000, 50000, 500000))) if kind == "LE" else None,
        employee_count={"MICRO": rng.randint(1, 9), "SME": rng.randint(10, 249), "CORPORATE": rng.randint(250, 2500)}[size],
        annual_turnover_azn=money(turnover_year), website=f"www.{translit(short).lower().replace(' ', '')}.az" if short and rng.chance(0.5) else None)
    cust = Cust(kind, party, person=person, org=org, city=city, income=money(turnover_year / 12), trade=trade)
    cust.segment = size
    db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["TAX_CERTIFICATE"]["document_type_id"],
           issuing_country_id=ctx.country["AZ"]["country_id"], document_number=voen, issue_date=reg_date,
           issuing_authority="Dövlət Vergi Xidməti", is_primary=kind == "LE", is_verified=True)
    if kind == "LE":
        db.add("party_identifier", moment, party_id=party["party_id"], document_type_id=ctx.doc_type["STATE_REGISTRATION"]["document_type_id"],
               issuing_country_id=ctx.country["AZ"]["country_id"], document_number=org["registration_number"], issue_date=reg_date,
               issuing_authority="Dövlət Vergi Xidməti", is_verified=True)
    _address(ctx, party["party_id"], city, "LEGAL" if kind == "LE" else "REGISTRATION", moment, primary=True, frm=since)
    if rng.chance(0.5):
        _address(ctx, party["party_id"], city, "ACTUAL", moment, primary=False, frm=since)
    _contacts(ctx, party["party_id"], short or legal, moment, business=True)
    rm_role = "corporate_rm" if size == "CORPORATE" else "rm" if size == "SME" else None
    _onboard(ctx, ppl, cust, since, rm_role)
    return cust


def _relationships(ctx: Ctx, ppl: People, customers: list[Cust]) -> None:
    """Directors, founders/UBOs and chief accountants of companies; spouses and parent/child links among individuals."""
    rng, db = ctx.rng, ctx.db
    individuals = [c for c in customers if c.kind == "IND"]
    for biz in (c for c in customers if c.kind == "LE"):
        moment = at(biz.since, 10)
        owners = rng.randint(1, 3)
        shares = _split(rng, 100, owners)
        people = []
        for i in range(owners + 1):
            if rng.chance(0.55):
                cand = rng.pick(individuals)
                party = cand.party
            else:
                party, person, city, _, _ = _person(ctx, ppl, moment, status="PROSPECT", min_age=28, max_age=70)
                _identity_docs(ctx, ppl, party, person, moment)
                _address(ctx, party["party_id"], city, "REGISTRATION", moment)
                _contacts(ctx, party["party_id"], person["first_name"], moment)
                screen_party(ctx, party["party_id"], party["display_name"], moment)
            people.append(party)
        start = biz.org["registration_date"]
        director = people[0]
        rel = lambda frm, kind, pct=None, eff=start, to=None: db.add(  # noqa: E731
            "party_relationship", moment, from_party_id=frm["party_id"], to_party_id=biz.party_id, relationship_type=kind,
            ownership_percent=pct, effective_from=eff, effective_to=to)
        rel(director, "DIRECTOR")
        rel(director, "AUTHORIZED_SIGNATORY")
        biz.officers.append((director, "DIRECTOR"))
        for party, pct in zip(people[:owners], shares):
            rel(party, "FOUNDER", money(pct))
            if pct >= 25:
                rel(party, "UBO", money(pct))
        accountant = people[owners]
        if accountant["party_id"] != director["party_id"]:
            rel(accountant, "CHIEF_ACCOUNTANT")
            biz.officers.append((accountant, "CHIEF_ACCOUNTANT"))
        if rng.chance(0.15):  # former director
            old, *_ = _person(ctx, ppl, moment, status="INACTIVE", min_age=35, max_age=75)
            changed = rng.date_between(start, END)
            if changed > start:
                rel(old, "DIRECTOR", eff=start, to=days(changed, -1))
    married = [c for c in individuals if c.person["marital_status"] == "MARRIED"]
    rng.shuffle(married)
    for a, b in zip(married[0::2][:90], married[1::2][:90]):
        if a.person["gender"] == b.person["gender"]:
            continue
        eff = max(a.since, b.since)
        a.spouse, b.spouse = b, a
        db.add("party_relationship", at(eff, 10), from_party_id=a.party_id, to_party_id=b.party_id, relationship_type="SPOUSE", effective_from=eff)
        db.add("party_relationship", at(eff, 10), from_party_id=b.party_id, to_party_id=a.party_id, relationship_type="SPOUSE", effective_from=eff)
    seniors = [c for c in individuals if c.person["birth_date"] < date(1972, 1, 1)]
    juniors = [c for c in individuals if c.person["birth_date"] > date(1994, 1, 1)]
    for _ in range(40):
        p, ch = rng.pick(seniors), rng.pick(juniors)
        eff = max(p.since, ch.since)
        db.add("party_relationship", at(eff, 10), from_party_id=p.party_id, to_party_id=ch.party_id, relationship_type="PARENT", effective_from=eff)
        db.add("party_relationship", at(eff, 10), from_party_id=ch.party_id, to_party_id=p.party_id, relationship_type="CHILD", effective_from=eff)


def _split(rng, total: int, n: int) -> list[int]:
    if n == 1:
        return [total]
    cuts = sorted(rng.sample(range(5, total - 4), n - 1))
    parts = [b - a for a, b in zip([0] + cuts, cuts + [total])]
    return parts


def _special_parties(ctx: Ctx, ppl: People) -> None:
    """A rejected prospect hit by a sanctions list."""
    db = ctx.db
    moment = at(date(2026, 4, 14), 11, 20)
    party, person, city, *_ = _person(ctx, ppl, moment, status="PROSPECT", foreign=True)
    db.add("party_status_history", moment, party_id=party["party_id"], from_status=None, to_status="PROSPECT", changed_at=moment,
           reason_code="ONBOARDING_STARTED")
    checks = screen_party(ctx, party["party_id"], party["display_name"], moment, lists=("UN", "EU", "OFAC"), force_hit="OFAC")
    party["status"] = "BLOCKED"
    db.add("party_status_history", moment, party_id=party["party_id"], from_status="PROSPECT", to_status="BLOCKED",
           changed_at=days_at(moment, 1), reason_code="SANCTIONS_HIT", comment="OFAC siyahısı ilə tam uyğunluq")
    ctx.sanction_hit = (party, [c for c in checks if c["result"] == "TRUE_MATCH"][0])
