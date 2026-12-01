from concurrent.futures import ThreadPoolExecutor
from os import environ
from pathlib import Path
import re

import altair as alt
from dotenv import dotenv_values
import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from business_news import business_paragraphs, search_company_news
from company_picker import company_picker
from company_profile import company_description, load_employees
from finance_api import ApiError, digits, find_company
from financial_review import change_paragraphs
from financials import (
    BALANCE, CASH, INCOME_LABELS, SCOPES, SUMMARY, currency_for, detail_values,
    growth, income_values, load_annual_cash, load_financials, ratios, raw_accounts, report_periods, shift_period,
    summary_values,
)
from report_output import CHAPTERS, FINANCIAL_SUBSECTIONS, html_report


st.set_page_config(page_title="기업 재무 대시보드", page_icon=":material/monitoring:", layout="wide")
st.session_state.setdefault("company_report_v3", None)


def configured_api_keys():
    names = ("DATA_GO_KR_API_KEY", "OPENDART_API_KEY")
    try:
        secrets = {name: st.secrets.get(name) for name in names}
    except StreamlitSecretNotFoundError:
        secrets = {}
    config = dotenv_values(Path(__file__).with_name(".env"), encoding="utf-8-sig", interpolate=False)
    return tuple(
        next((value.strip() for value in (environ.get(name), secrets.get(name), config.get(name))
              if isinstance(value, str) and value.strip()), "")
        for name in names
    )


@st.cache_data(ttl=3600, max_entries=128, show_spinner=False)
def cached_search(key, company_number, business_number):
    company = find_company(key, company_number, business_number)
    if company is None:
        raise CompanyNotFound
    return company


@st.cache_data(ttl=1800, max_entries=32, show_spinner=False)
def cached_company_report(key, company, company_number, dart_key, dart_code):
    ends = report_periods(company)
    counts = dict.fromkeys(ends[-3:])
    staff_errors = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        news = pool.submit(search_company_news, company, ends[1:])
        staff = pool.submit(load_employees, dart_key, company, dart_code, ends[-3:]) if dart_key else None
        periods, history, errors = load_financials(key, company, company_number)
        if staff is not None:
            try:
                counts, staff_errors = staff.result()
            except ApiError as error:
                staff_errors = [str(error)]
        coverage = news.result()
    result = (periods, history, errors, coverage, counts, staff_errors)
    if errors or staff_errors or coverage.unavailable or coverage.limited:
        raise PartialResult(result)
    return result


@st.cache_data(ttl=1800, max_entries=32, show_spinner=False)
def cached_cash(key, company, code, scope, dates):
    result = load_annual_cash(key, company, code, scope, dates)
    if result[1]:
        raise PartialResult(result)
    return result


class CompanyNotFound(Exception):
    pass


class PartialResult(Exception):
    def __init__(self, result):
        self.result = result


def scaled(value, currency):
    if value is None:
        return None
    return float(value / 100_000_000) if currency == "KRW" else float(value)


def unit(currency):
    return {"KRW": "억원", "%": "%"}.get(currency, currency or "통화 미제공")


def formatted(value, currency):
    return "—" if value is None else f"{scaled(value, currency):,.2f} {unit(currency)}"


def chart(title, metrics, values, currencies, labels, *, line=False):
    with st.container(border=True):
        st.markdown(f"**{title}**")
        data = [
            {"기간": labels[end], "항목": metric, "값": scaled(items.get(metric), currencies[end])}
            for end, items in values.items()
            for metric in metrics
        ]
        active = {currencies[end] for end, items in values.items() if any(items.get(m) is not None for m in metrics)}
        if not active:
            st.caption("표시할 데이터가 없습니다.")
            return
        if len(active) > 1 or None in active:
            st.caption("결산기별 통화가 다르거나 미제공 상태입니다. 금액은 아래 표에서 확인할 수 있습니다.")
            return
        currency = next(iter(active))
        base = alt.Chart(pd.DataFrame(data)).encode(
            x=alt.X("기간:N", title=None, sort=list(labels.values()), axis=alt.Axis(labelAngle=0)),
            y=alt.Y("값:Q", title=unit(currency), axis=alt.Axis(format=",.3~s"), scale=alt.Scale(zero=True)),
            color=alt.Color("항목:N", sort=list(metrics), legend=alt.Legend(title=None, orient="bottom")),
            tooltip=[
                alt.Tooltip("기간:N"), alt.Tooltip("항목:N"),
                alt.Tooltip("값:Q", title=unit(currency), format=",.2f"),
            ],
        )
        graph = (
            base.mark_line(point=True, invalid="break-paths-show-domains")
            if line else base.mark_bar(cornerRadiusEnd=3).encode(xOffset=alt.XOffset("항목:N", sort=list(metrics)))
        )
        st.altair_chart(graph.properties(height=245), alt=f"{title} 기간별 비교")


def table(title, names, values, currencies, labels):
    st.markdown(f"**{title}**")
    columns = {
        end: f"{labels[end]} ({unit(currencies[end])})" if currencies[end] else labels[end]
        for end in values
    }
    df = pd.DataFrame({
        "계정과목": list(names),
        **{columns[end]: [scaled(items.get(metric), currencies[end]) for metric in names] for end, items in values.items()},
    })
    numeric_columns = list(columns.values())
    style = df.style.format("{:,.2f}", subset=numeric_columns, na_rep="—").map(
        lambda value: "color: #AD271C" if pd.notna(value) and value < 0 else "",
        subset=numeric_columns,
    )
    st.dataframe(
        style, hide_index=True, placeholder="—",
        column_config={"계정과목": st.column_config.TextColumn(pinned=True, width="medium")},
        height=min(440, 42 + 35 * len(df)), alt=f"{title} 5개 기간 비교",
    )
    return df


def statement_table(title, section, names, records, labels):
    detail = {end: detail_values(record, section) for end, record in records.items()}
    currencies = {end: currency_for(record, section) for end, record in records.items()}
    if any(record.get(section) for record in records.values()):
        df = table(title, names, detail, currencies, labels)
        with st.expander("공시 계정과목 전체 보기"):
            rows = [
                {"계정과목": label, "통화": currency or "—", **{
                    labels[end]: f"{values[end]:,f}" if values.get(end) is not None else "—"
                    for end in records
                }}
                for label, currency, values in raw_accounts(records, section)
            ]
            st.caption("공시 원단위 금액")
            st.dataframe(pd.DataFrame(rows), hide_index=True, alt=f"{title} 공시 계정 전체")
        return df
    st.info("선택한 기준과 기간에 제공된 계정과목이 없습니다.")
    return None


def escaped(text):
    return re.sub(r"([\\*_\x60\[\]<>$])", r"\\\1", text)


def show_paragraphs(paragraphs):
    for text, source in paragraphs:
        cite = f" [기사 원문](<{source[1]}>)" if source else ""
        lines = "  \n".join(escaped(line) for line in text.splitlines())
        st.markdown(lines + cite)


def show_finances(company, dates, all_scopes, errors, credentials):
    if errors:
        with st.expander(f"금융위원회 API 조회 오류 {len(errors)}건"):
            for error in errors:
                st.warning(error)
    options = [label for scope, label in SCOPES.items() if any(all_scopes[scope][end] for end in dates)]
    if not options:
        for index, (anchor, title) in enumerate(FINANCIAL_SUBSECTIONS, 1):
            st.subheader(f"1.{index} {title}", anchor=anchor)
            st.caption("선택한 기간에 제공된 자료가 없습니다.")
        return None, {}, ""

    tables = {}
    selection = st.segmented_control("재무제표 기준", options, default=options[0], key="annual_scope")
    scope = next(item for item, label in SCOPES.items() if label == (selection or options[0]))
    history = all_scopes[scope]
    records = {end: history[end] for end in dates}
    labels = {end: f"{end:%Y/%m}" for end in dates}
    pairs = {end: summary_values(record) for end, record in records.items()}
    summaries = {end: pair[0] for end, pair in pairs.items()}
    currencies = {end: pair[1] for end, pair in pairs.items()}
    income_pairs = {end: income_values(record) for end, record in records.items()}
    income = {end: pair[0] for end, pair in income_pairs.items()}
    income_currencies = {end: pair[1] for end, pair in income_pairs.items()}
    ratio_values = {
        end: ratios(record, history[shift_period(end, -12)], history[shift_period(end, -12)])
        for end, record in records.items()
    }
    ratio_units = dict.fromkeys(dates, "%")
    reported = [end for end in dates if summaries[end]]
    st.subheader("1.1 요약", anchor="financial-summary")
    if reported:
        latest = reported[-1]
        prior_summary, prior_currency = summary_values(history[shift_period(latest, -12)])
        st.caption(f"{labels[latest]} 결산 주요 지표")
        for col, metric in zip(st.columns(4), ("매출액", "영업이익", "당기순이익", "자산총계")):
            value = summaries[latest].get(metric)
            change = growth(value, prior_summary.get(metric)) if currencies[latest] and currencies[latest] == prior_currency else None
            col.metric(
                metric, formatted(value, currencies[latest]),
                delta=f"{change:+,.1f}%" if change is not None else None,
                delta_description="전년 대비" if change is not None else None, border=True,
            )
    missing = [labels[end] for end, record in records.items() if not record]
    if missing:
        st.caption(f"연간 데이터 미제공 · {', '.join(missing)}")
    first, second = st.columns(2)
    with first:
        chart("매출 및 이익", ("매출액", "영업이익", "당기순이익"), summaries, currencies, labels)
    with second:
        chart("자산 · 부채 · 자본", ("자산총계", "부채총계", "자본총계"), summaries, currencies, labels)
    tables["financial-summary"] = table("주요 재무 항목", SUMMARY, summaries, currencies, labels)

    st.subheader("1.2 손익계산서", anchor="income-statement")
    tables["income-statement"] = table("연간 손익", INCOME_LABELS.values(), income, income_currencies, labels)

    st.subheader("1.3 재무상태표", anchor="balance-sheet")
    tables["balance-sheet"] = statement_table("연간 재무상태", "balance", BALANCE, records, labels)

    st.subheader("1.4 재무비율", anchor="financial-ratios")
    first, second = st.columns(2)
    with first:
        chart("성장성", ("매출액증가율", "영업이익증가율", "EPS증가율"), ratio_values, ratio_units, labels, line=True)
    with second:
        chart("수익성", ("영업이익률", "순이익률", "ROA", "ROE"), ratio_values, ratio_units, labels, line=True)
    tables["financial-ratios"] = table("성장성 · 수익성 · 안정성", next(iter(ratio_values.values())), ratio_values, ratio_units, labels)
    st.caption("ROA와 ROE는 기간 시작·종료 평균 자산과 자본으로 계산합니다.")

    dart_key, dart_code = credentials
    if dart_key and scope != "UNKNOWN":
        cash = st.expander("참고 자료 · 연간 현금흐름표", key="annual_cash", on_change="rerun")
        if cash.open:
            with cash, st.spinner("연간 현금흐름표를 불러오는 중입니다."):
                try:
                    cash_records, cash_errors = cached_cash(dart_key, company, dart_code, scope, dates)
                except PartialResult as partial:
                    cash_records, cash_errors = partial.result
                except ApiError as error:
                    cash_records, cash_errors = {}, [str(error)]
                for error in cash_errors:
                    st.warning(error)
                if cash_records:
                    cash_data = {end: detail_values(record, "cash") for end, record in cash_records.items()}
                    cash_units = {end: currency_for(record, "cash") for end, record in cash_records.items()}
                    chart("활동별 현금흐름", tuple(CASH)[:3], cash_data, cash_units, labels)
                    tables["cash-flow"] = statement_table("현금흐름표", "cash", CASH, cash_records, labels)

    balance = {}
    balance_currencies = {}
    for end, record in records.items():
        details = detail_values(record, "balance")
        balance_currency = currency_for(record, "balance") or currencies[end]
        if balance_currency == currencies[end]:
            details = {**{name: value for name, value in summaries[end].items() if name in BALANCE}, **details}
        balance[end] = details
        balance_currencies[end] = balance_currency

    evaluation = (balance, balance_currencies), (income, income_currencies), (ratio_values, ratio_units)
    return evaluation, tables, SCOPES[scope]


def show_report(company, data, credentials):
    dates, history, errors, coverage, employee_counts, staff_errors = data
    number = digits(company.get("bzno"))
    corporate_number = digits(company.get("crno"))
    title = f"{company.get('corpNm') or '기업'} 연간 보고서"
    st.header(escaped(title), anchor=False)
    metadata = f"법인등록번호 {corporate_number} · {dates[0]:%Y/%m} ~ {dates[-1]:%Y/%m} 결산"
    if re.fullmatch(r"[0-9]{10}", number):
        metadata += f" · 사업자등록번호 {number[:3]}-{number[3:5]}-{number[5:]}"
    st.caption(metadata)
    download = st.empty()
    with st.container(border=True):
        st.subheader("목차", anchor=False)
        toc = []
        for index, (anchor, section) in enumerate(CHAPTERS, 1):
            toc.append(f"{index}. [{section}](#{anchor})")
            if index == 1:
                toc.append("   - " + " · ".join(f"[{label}](#{link})" for link, label in FINANCIAL_SUBSECTIONS))
        st.markdown("\n".join(toc))

    st.header("1. 주요 재무지표", anchor="financial-highlights", divider="blue")
    evaluation, tables, scope = show_finances(company, dates, history, errors, credentials)

    st.header("2. 기업개요", anchor="company-profile", divider="blue")
    overview = company_description(company, employee_counts, has_dart=bool(credentials[0])) + tuple(staff_errors)
    show_paragraphs((text, None) for text in overview)

    st.header("3. 재무평가", anchor="financial-review", divider="blue")
    assessments = []
    if evaluation:
        balance, income, ratio_data = evaluation
        for section, accounts, (values, units) in (
            ("재무상태표", BALANCE, balance),
            ("손익계산서", INCOME_LABELS.values(), income),
            ("재무비율", next(iter(ratio_data[0].values())), ratio_data),
        ):
            paragraphs = change_paragraphs(section, accounts, values, units, dates, coverage.financial, scope)
            assessments.append((section, paragraphs))
            st.subheader(section, anchor=False)
            show_paragraphs(paragraphs)
        st.caption("비교 가능한 계정의 전년 대비 변동입니다. 전년 금액이 0 이하이면 증감액만, 재무비율은 퍼센트포인트(%p)로 표시합니다.")
    else:
        message = "연도별 증감을 비교할 재무정보가 없습니다."
        assessments.append(("재무평가 자료", [(message, None)]))
        st.info(message)

    st.header("4. 영업 등 사업 평가", anchor="business-review", divider="blue")
    business = []
    coverage_text = f"기사 검색 기간 {coverage.since:%Y-%m-%d} ~ {coverage.until:%Y-%m-%d}"
    st.caption(coverage_text)
    business.append(("기사 검색 범위", [(coverage_text, None)]))
    if coverage.limited:
        notice = "뉴스 조회 시간 제한에 도달해 확인한 기사까지만 반영했습니다."
        st.info(notice)
        business[-1][1].append((notice, None))
    if coverage.unavailable:
        notice = "공개 뉴스 검색 페이지에 연결하지 못했습니다. 잠시 후 다시 조회해 주세요."
        st.warning(notice)
        business[-1][1].append((notice, None))
    else:
        for section, lead, evidence in business_paragraphs(coverage.business):
            paragraphs = [(lead, None), *((text, (source_title, url)) for text, source_title, url in evidence)]
            business.append((section, paragraphs))
            st.subheader(section, anchor=False)
            show_paragraphs(paragraphs)
        st.caption("최근 3년의 공개 기사 본문 전체를 검토해 회사 관련 사실과 배경을 요약했습니다.")

    output = html_report(title, metadata, f"재무제표 기준 {scope}" if scope else "", overview, tables, assessments, business, errors)
    download.download_button(
        "보고서 HTML 내려받기", data=output.encode("utf-8"),
        file_name=f"기업재무보고서_{corporate_number}_{dates[-1]:%Y}.html",
        mime="text/html", icon=":material/download:", on_click="ignore",
    )


st.title("기업 재무 보고서", anchor=False)
st.caption("법인등록번호로 기업을 찾아 연간 재무 실적과 사업 동향을 확인하세요.")

configured_key, configured_dart_key = configured_api_keys()
selected_company = company_picker()
connection_status = None
with st.form("company_search"):
    key_col, company_col = st.columns(2) if not selected_company else (st.container(), None)
    if configured_key:
        key = configured_key
        connection_status = key_col.empty()
        connection_status.success("공공데이터포털 인증키 설정됨 · 자동 사용", icon=":material/check_circle:")
    else:
        key = key_col.text_input(
            "공공데이터포털 인증키", type="password", key="fsc_key", placeholder="발급받은 인증키 입력",
        ).strip()
    if company_col is None:
        corporation = selected_company
    else:
        corporation = company_col.text_input(
            "법인등록번호 (필수)", key="corporation", placeholder="13자리 숫자", max_chars=24,
        )
    business = st.text_input(
        "사업자등록번호 (선택)", key="business", placeholder="10자리 숫자",
        max_chars=24, help="입력하면 법인등록번호로 찾은 기업의 사업자등록번호와 대조합니다.",
    )
    with st.expander("종업원 3개년 · 연간 현금흐름표 조회 옵션"):
        dart_col, code_col = st.columns(2)
        if configured_dart_key:
            dart_key = configured_dart_key
            dart_col.success("OpenDART 인증키 설정됨 · 자동 사용", icon=":material/check_circle:")
        else:
            dart_key = dart_col.text_input("OpenDART 인증키 (선택)", type="password", key="dart_key").strip()
        dart_code = code_col.text_input("OpenDART 기업 고유번호 (선택)", key="dart_code", max_chars=8)
        st.caption("OpenDART 인증키를 입력하면 최근 3개년 사업보고서의 종업원 수와 연간 현금흐름표를 조회합니다.")
    submitted = st.form_submit_button("보고서 생성", type="primary", icon=":material/search:", key="search_submit")

if submitted:
    st.session_state.company_report_v3 = None
    st.session_state.pop("annual_scope", None)
    st.session_state.pop("annual_cash", None)
    number = digits(corporation)
    business_number = digits(business)
    if not key:
        st.error("공공데이터포털 인증키를 입력해 주세요.")
    elif not re.fullmatch(r"[0-9]{13}", number):
        st.error("법인등록번호 숫자 13자리를 입력해 주세요.")
    elif business.strip() and not re.fullmatch(r"[0-9]{10}", business_number):
        st.error("사업자등록번호를 입력하는 경우 숫자 10자리를 입력해 주세요.")
    elif dart_code and not (dart_key and re.fullmatch(r"[0-9]{8}", dart_code)):
        st.error("OpenDART 기업 고유번호를 지정하려면 인증키와 고유번호 숫자 8자리를 입력해 주세요.")
    else:
        try:
            with st.spinner("법인등록번호로 기업개요를 불러오는 중입니다."):
                company = cached_search(key, number, business_number)
        except CompanyNotFound:
            st.warning("입력한 법인등록번호와 일치하는 법인을 찾지 못했습니다.")
        except ApiError as error:
            st.error(str(error))
        else:
            if connection_status is not None:
                connection_status.success("공공데이터포털 연결됨", icon=":material/check_circle:")
            with st.spinner("연간 재무정보를 조회하고 관련 기사 본문을 확인하는 중입니다."):
                try:
                    data = cached_company_report(key, company, number, dart_key, dart_code)
                except PartialResult as partial:
                    data = partial.result
                st.session_state.company_report_v3 = (company, data, (dart_key, dart_code))

if st.session_state.company_report_v3:
    show_report(*st.session_state.company_report_v3)
elif not submitted and not configured_key:
    st.info("기업기본정보와 기업 재무정보 API 활용이 승인된 인증키를 입력해 주세요.")

st.divider()
st.caption(
    "자료 출처 · [금융위원회 기업기본정보](https://www.data.go.kr/data/15043184/openapi.do)"
    " · [금융위원회 기업 재무정보](https://www.data.go.kr/data/15043459/openapi.do)"
    " · [금융감독원 OpenDART](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019020)"
)
