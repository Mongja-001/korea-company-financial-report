from calendar import monthrange
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from finance_api import ApiError, fetch_cashflow, fetch_statement, resolve_dart_company


SCOPES = {"CFS": "연결", "OFS": "별도", "UNKNOWN": "구분 미제공"}
SUMMARY = {
    "매출액": "enpSaleAmt",
    "영업이익": "enpBzopPft",
    "당기순이익": "enpCrtmNpf",
    "자산총계": "enpTastAmt",
    "부채총계": "enpTdbtAmt",
    "자본총계": "enpTcptAmt",
    "자본금": "enpCptlAmt",
}
INCOME = {
    "매출액": ("Revenue", "수익(매출액)", "매출액(수익)", "영업수익"),
    "영업이익": ("OperatingIncomeLoss", "영업이익(손실)", "영업손익", "영업손실"),
    "당기순이익": ("ProfitLoss", "당기순이익(손실)", "당기순손익"),
    "총포괄손익": ("ComprehensiveIncome", "총포괄이익", "총포괄손실", "당기총포괄손익", "당기총포괄이익", "당기총포괄손실", "포괄손익"),
    "기본주당이익": ("BasicEarningsLossPerShare", "기본주당이익(손실)"),
}
INCOME_LABELS = {
    "매출액": "매출액", "영업이익": "영업손익",
    "당기순이익": "당기순손익", "총포괄손익": "총포괄손익",
}
BALANCE = {
    "자산총계": ("Assets", "자산합계"),
    "유동자산": ("CurrentAssets",),
    "비유동자산": ("NoncurrentAssets",),
    "재고자산": ("Inventories",),
    "부채총계": ("Liabilities", "부채합계"),
    "유동부채": ("CurrentLiabilities",),
    "비유동부채": ("NoncurrentLiabilities",),
    "자본총계": ("Equity", "자본합계"),
    "지배주주지분": ("EquityAttributableToOwnersOfParent", "지배기업 소유주지분"),
    "비지배주주지분": ("NoncontrollingInterests", "비지배지분"),
    "자본금": ("IssuedCapital",),
}
CASH = {
    "영업활동현금흐름": ("CashFlowsFromUsedInOperatingActivities", "영업활동으로 인한 현금흐름"),
    "투자활동현금흐름": ("CashFlowsFromUsedInInvestingActivities", "투자활동으로 인한 현금흐름"),
    "재무활동현금흐름": ("CashFlowsFromUsedInFinancingActivities", "재무활동으로 인한 현금흐름"),
    "기말 현금및현금성자산": ("CashAndCashEquivalents", "기말현금및현금성자산"),
}


def amount(value):
    if value is None:
        return None
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def scope_of(row):
    name = str(row.get("fnclDcdNm", ""))
    code = str(row.get("fnclDcd", "")).lower()
    if "연결" in name or "consolidatedmember" in code or code == "110":
        return "CFS"
    if "별도" in name or "개별" in name or "separatemember" in code:
        return "OFS"
    return "UNKNOWN"


def close_month(company):
    raw = str(company.get("enpStacMm") or "")
    return int(raw) if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 12 else 12


def month_end(year, month):
    return date(year, month, monthrange(year, month)[1])


def shift_period(end, months):
    year, month = divmod(end.year * 12 + end.month - 1 + months, 12)
    return month_end(year, month + 1)


def report_periods(company, today=None):
    today = today or datetime.now(timezone(timedelta(hours=9))).date()
    closing_day = month_end(today.year, close_month(company))
    annual_end = closing_day if today > closing_day else shift_period(closing_day, -12)
    return tuple(shift_period(annual_end, offset) for offset in range(-48, 1, 12))


def load_financials(key, company, company_number):
    periods = report_periods(company)
    requested = (shift_period(periods[0], -12), *periods)
    records = {scope: {end: {} for end in requested} for scope in SCOPES}
    errors = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        tasks = {
            (end, section): pool.submit(fetch_statement, key, company_number, end.year, section)
            for end in reversed(requested)
            for section in ("summary", "balance", "income")
        }
        for (end, section), future in tasks.items():
            try:
                rows = future.result()
            except ApiError as error:
                errors.append(f"{end:%Y}년 · {error}")
                continue
            closing_date = end.strftime("%Y%m%d")
            for row in rows:
                if str(row.get("basDt", "")).replace("-", "") == closing_date:
                    scope = scope_of(row)
                    records[scope][end].setdefault(section, []).append(row)
    return periods, records, errors


def load_annual_cash(key, company, corp_code, scope, periods):
    corp_code = resolve_dart_company(key, company, corp_code)
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {
            end: pool.submit(fetch_cashflow, key, corp_code, end.year, scope)
            for end in periods
        }
        records = {end: {} for end in periods}
        errors = []
        for end, future in tasks.items():
            try:
                rows = future.result()
            except ApiError as error:
                errors.append(f"{end:%Y}년 · {error}")
            else:
                if rows:
                    records[end]["cash"] = rows
    return records, errors


def normalize(value):
    return "".join(character.lower() for character in str(value) if character.isalnum())


def metric_for(row, names, dart=False):
    code = row.get("account_id" if dart else "acitId") or ""
    code = code.rsplit("_", 1)[-1].rsplit(":", 1)[-1]
    title = normalize(row.get("account_nm" if dart else "acitNm") or "")
    for label, aliases in names.items():
        if code in aliases or title in {normalize(item) for item in (label, *aliases)}:
            return label
    return None


def currency_for(record, section):
    rows = record.get(section, [])
    field = "currency" if section == "cash" else "curCd"
    unique = {str(row[field]).upper() for row in rows if row.get(field) not in {None, "", "NULL"}}
    if len(unique) == 1:
        return unique.pop()
    return None


def detail_values(record, section):
    names = {"balance": BALANCE, "income": INCOME, "cash": CASH}[section]
    dart = section == "cash"
    default_field = "thstrm_amount" if dart else "crtmAcitAmt"
    currency = currency_for(record, section)
    values = {}
    rows = record.get(section, [])
    field = "currency" if dart else "curCd"
    for row in rows:
        row_currency = str(row.get(field) or "").upper()
        if row_currency not in {"", "NULL", currency}:
            continue
        label = metric_for(row, names, dart)
        value = amount(row.get(default_field))
        if label and value is not None:
            values.setdefault(label, set()).add(value)
    return {label: values[label].copy().pop() for label in names if len(values.get(label, ())) == 1}


def summary_values(record):
    currency = currency_for(record, "summary")
    values = {}
    for row in record.get("summary", []):
        row_currency = str(row.get("curCd") or "").upper()
        if row_currency not in {"", "NULL", currency}:
            continue
        for label, field in SUMMARY.items():
            value = amount(row.get(field))
            if value is not None:
                values.setdefault(label, set()).add(value)
    summary = {label: values[label].copy().pop() for label in SUMMARY if len(values.get(label, ())) == 1}
    for section in ("income", "balance"):
        detail_currency = currency_for(record, section)
        if not summary and detail_currency:
            currency = detail_currency
        if detail_currency == currency:
            for label, value in detail_values(record, section).items():
                if label in SUMMARY:
                    summary.setdefault(label, value)
    return summary, currency


def income_values(record):
    details = detail_values(record, "income")
    summary, summary_currency = summary_values(record)
    currency = currency_for(record, "income")
    if not details and summary:
        currency = summary_currency
    fallback = summary if summary_currency == currency else {}
    return {
        label: details.get(metric, fallback.get(metric))
        for metric, label in INCOME_LABELS.items()
    }, currency


def ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator * 100 / denominator


def growth(current, previous):
    if current is None or previous is None or previous <= 0:
        return None
    return ratio(current - previous, previous)


def ratios(record, previous, prior_balance):
    current, currency = summary_values(record)
    prior, previous_currency = summary_values(previous)
    starting, starting_currency = summary_values(prior_balance)
    balance = detail_values(record, "balance")
    income = detail_values(record, "income")
    prior_income = detail_values(previous, "income")
    prior_assets = starting.get("자산총계")
    assets = current.get("자산총계")
    avg_assets = (assets + prior_assets) / 2 if assets is not None and prior_assets is not None else None
    prior_equity = starting.get("자본총계")
    equity = current.get("자본총계")
    avg_equity = (equity + prior_equity) / 2 if equity is not None and prior_equity is not None else None
    liquid = balance.get("유동자산")
    inventory = balance.get("재고자산")
    current_liabilities = balance.get("유동부채")
    comparable = currency is not None and currency == previous_currency
    comparable_balance = currency is not None and currency == starting_currency
    comparable_eps = currency_for(record, "income")
    if comparable_eps != currency_for(previous, "income"):
        comparable_eps = None
    return {
        "유동비율": ratio(liquid, current_liabilities),
        "당좌비율": ratio(liquid - inventory, current_liabilities) if liquid is not None and inventory is not None else None,
        "부채비율": ratio(current.get("부채총계"), equity),
        "매출액증가율": growth(current.get("매출액"), prior.get("매출액")) if comparable else None,
        "영업이익증가율": growth(current.get("영업이익"), prior.get("영업이익")) if comparable else None,
        "EPS증가율": growth(income.get("기본주당이익"), prior_income.get("기본주당이익")) if comparable_eps else None,
        "영업이익률": ratio(current.get("영업이익"), current.get("매출액")),
        "순이익률": ratio(current.get("당기순이익"), current.get("매출액")),
        "ROA": ratio(current.get("당기순이익"), avg_assets) if comparable_balance else None,
        "ROE": ratio(current.get("당기순이익"), avg_equity) if comparable_balance else None,
    }


def raw_accounts(records, section):
    dart = section == "cash"
    id_field, name_field = ("account_id", "account_nm") if dart else ("acitId", "acitNm")
    value_field, currency_field = ("thstrm_amount", "currency") if dart else ("crtmAcitAmt", "curCd")
    accounts = {}
    for year, record in records.items():
        occurrences = Counter()
        for row in record.get(section, []):
            label = str(row.get(name_field) or row.get(id_field) or "미분류")
            identifier = str(row.get(id_field) or "")
            currency = str(row.get(currency_field) or "").upper()
            base = (identifier, label, currency)
            occurrences[base] += 1
            key = (*base, occurrences[base])
            accounts.setdefault(key, {})[year] = amount(row.get(value_field))
    return [
        (label if index == 1 else f"{label} ({index})", currency, values)
        for (_, label, currency, index), values in accounts.items()
    ]
