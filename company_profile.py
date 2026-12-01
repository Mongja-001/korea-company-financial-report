from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from finance_api import ApiError, fetch_employee_rows, resolve_dart_company


MISSING = "미제공"
MARKETS = {
    "거래소": ("enpXchgLstgDt", "enpXchgLstgAbolDt"),
    "코스닥": ("enpKosdaqLstgDt", "enpKosdaqLstgAbolDt"),
    "코넥스": ("enpKrxLstgDt", "enpKrxLstgAbolDt"),
}


def field(company, name):
    value = company.get(name)
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.upper() in {"NULL", "NONE", "N/A", "-", "—"} else text


def format_date(value):
    value = value.replace(".", "-").replace("/", "-")
    if len(value) == 8 and value.isascii() and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return ""


def with_unit(value, unit, *, retain_text=False):
    try:
        number = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return value if value and retain_text else MISSING
    if not number.is_finite():
        return MISSING
    return f"{number:,f}{unit}"


def employee_total(rows, end):
    totals = {"전체", "합계", "총계", "계", "총인원", "전사"}
    counts = {}
    for row in rows:
        closing = format_date(field(row, "stlm_dt"))
        if field(row, "stlm_dt") and closing != end.isoformat():
            continue
        division = re.sub(r"\s+", "", field(row, "fo_bbm"))
        sex = re.sub(r"\s+", "", field(row, "sexdstn"))
        if division in totals or not division:
            division = ""
        sex = {"남성": "남", "여성": "여", "남자": "남", "여자": "여"}.get(sex, sex)
        if sex in totals or not sex:
            sex = ""
        count = field(row, "sm").replace(",", "")
        values = counts.setdefault(division, {}).setdefault(sex, set())
        if re.fullmatch(r"[0-9]+", count):
            values.add(int(count))

    def subtotal(by_sex):
        if by_sex.get(""):
            return next(iter(by_sex[""])) if len(by_sex[""]) == 1 else None
        components = [values for sex, values in by_sex.items() if sex]
        if components and all(len(values) == 1 for values in components):
            return sum(next(iter(values)) for values in components)
        return None

    if "" in counts:
        aggregate = counts.pop("")
        # Prefer the disclosed company total to any overlapping division totals.
        if aggregate.get("") or {"남", "여"} <= aggregate.keys() or not counts:
            return subtotal(aggregate)
    subtotals = [subtotal(by_sex) for by_sex in counts.values()]
    if subtotals and all(value is not None for value in subtotals):
        return sum(subtotals)
    return None


def load_employees(key, company, corp_code, years):
    verified_code = resolve_dart_company(key, company, corp_code)
    counts = dict.fromkeys(years)
    errors = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {end: pool.submit(fetch_employee_rows, key, verified_code, end.year) for end in years}
        for end, job in jobs.items():
            try:
                counts[end] = employee_total(job.result(), end)
            except ApiError as error:
                errors.append(f"{end:%Y}년 종업원 수 · {error}")
    return counts, errors


def employee_description(counts, *, has_dart=False):
    if not has_dart:
        return "최근 3개년 종업원 수는 조회 옵션에 OpenDART 인증키를 입력하면 확인할 수 있습니다."
    if not counts:
        return "사업보고서 기준 최근 3개년 종업원 수는 미제공입니다."
    figures = [f"{end:%Y}년 {value:,}명" if value is not None else f"{end:%Y}년 {MISSING}" for end, value in counts.items()]
    return "사업보고서 기준 최근 3개년 종업원 수는 " + ", ".join(figures) + "입니다."


def company_description(company, counts=None, *, has_dart=False):
    name = field(company, "corpNm") or MISSING
    english = field(company, "corpEnsnNm") or MISSING
    ceo = field(company, "enpRprFnm") or MISSING
    disclosure_name = field(company, "enpPbanCmpyNm") or MISSING
    founded = format_date(field(company, "enpEstbDt")) or MISSING
    phone = field(company, "enpTlno") or MISSING
    base = field(company, "enpBsadr")
    detail = field(company, "enpDtadr")
    if base and detail and not detail.startswith(base):
        address = f"{base}{detail}" if detail.startswith(",") else f"{base} {detail}"
    else:
        address = detail or base or MISSING

    listing_groups = []
    for market, (listing_field, delisting_field) in MARKETS.items():
        listed = format_date(field(company, listing_field))
        delisted = format_date(field(company, delisting_field))
        if listed or delisted:
            listing_groups.append(f"{market} 상장일은 {listed or MISSING}, 상장폐지일은 {delisted or MISSING}입니다.")
    listing = " ".join(listing_groups) or "상장일과 상장폐지일은 모두 미제공입니다."

    employees = with_unit(field(company, "enpEmpeCnt"), "명")
    tenure = with_unit(field(company, "empeAvgCnwkTermCtt"), "년", retain_text=True)
    salary = with_unit(field(company, "enpPn1AvgSlryAmt"), "원")
    return (
        f"법인명은 {name}(영문명 {english})이며, 대표자는 {ceo}입니다. "
        f"공시회사명은 {disclosure_name}입니다. 설립일은 {founded}입니다.",
        f"상세주소는 {address}이며, 전화번호는 {phone}입니다. {listing}",
        f"기업개요에 제공된 종업원 수는 {employees}, 평균 근속기간은 {tenure}, 1인 평균 급여는 {salary}입니다.",
        employee_description(counts or {}, has_dart=has_dart),
    )
