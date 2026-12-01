from collections.abc import Iterator
from io import BytesIO
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import re

import requests


BASE = "https://apis.data.go.kr/1160100/service"
OUTLINE = "GetCorpBasicInfoService_V2/getCorpOutline_V2"
STATEMENTS = {
    "summary": "GetFinaStatInfoService_V2/getSummFinaStat_V2",
    "balance": "GetFinaStatInfoService_V2/getBs_V2",
    "income": "GetFinaStatInfoService_V2/getIncoStat_V2",
}
DART_BASE = "https://opendart.fss.or.kr/api"
TIMEOUT = (5, 30)


class ApiError(Exception):
    pass


def digits(value):
    return re.sub(r"[\s-]", "", str(value or ""))


def decode_fsc(response):
    try:
        payload = response.json()
    except ValueError:
        try:
            root = ET.fromstring(response.content)
        except ET.ParseError:
            return "", [], 0
        gateway = root.find("cmmMsgHeader")
        if gateway is not None:
            return gateway.findtext("returnReasonCode", ""), [], 0
        code = root.findtext("header/resultCode", "")
        rows = [{field.tag: field.text for field in item} for item in root.findall("body/items/item")]
        return code, rows, root.findtext("body/totalCount", str(len(rows)))

    gateway = payload.get("OpenAPI_ServiceResponse", {}).get("cmmMsgHeader", {})
    if gateway:
        return gateway.get("returnReasonCode", ""), [], 0
    document = payload.get("response", {})
    code = document.get("header", {}).get("resultCode", "")
    body = document.get("body") or {}
    items = body.get("items")
    rows = items.get("item") if isinstance(items, dict) else items
    if isinstance(rows, dict):
        rows = [rows]
    rows = rows if isinstance(rows, list) else []
    return code, rows, body.get("totalCount", len(rows))


def fsc_page(session, key, operation, page, size, filters, label):
    params = {
        "serviceKey": unquote(key.strip()),
        "pageNo": page,
        "numOfRows": size,
        "resultType": "json",
        **filters,
    }
    try:
        response = session.get(f"{BASE}/{operation}", params=params, timeout=TIMEOUT)
    except requests.RequestException:
        raise ApiError(f"{label} API에 연결할 수 없습니다. 네트워크를 확인하고 다시 조회해 주세요.") from None

    try:
        code, rows, total = decode_fsc(response)
        code = str(code).zfill(2)
        total = int(total or 0)
    except (AttributeError, TypeError, ValueError):
        raise ApiError(f"{label} API 응답 형식을 읽을 수 없습니다.") from None
    if response.ok and code == "00":
        return rows, total
    if response.ok and code == "03":
        return [], 0
    if response.status_code in (401, 403) or code in {"20", "21", "30", "31", "32"}:
        raise ApiError(f"{label} API의 인증키와 공공데이터포털 활용 신청 승인 상태를 확인해 주세요.")
    if response.status_code == 429 or code == "22":
        raise ApiError(f"{label} API 호출 한도에 도달했습니다. 잠시 후 다시 조회해 주세요.")
    status = f"HTTP {response.status_code}" if not response.ok else f"코드 {code}"
    raise ApiError(f"{label} API에서 정상 응답을 받지 못했습니다 ({status}).")


def fsc_pages(session, key, operation, filters, label, size=1000) -> Iterator:
    fetched = 0
    page = 1
    while True:
        rows, total = fsc_page(session, key, operation, page, size, filters, label)
        if not rows:
            if fetched < total:
                raise ApiError(f"{label} API에서 남은 조회 결과를 받지 못했습니다. 다시 조회해 주세요.")
            return
        fetched += len(rows)
        yield rows, fetched, total
        if fetched >= total:
            return
        page += 1


def find_company(key, company_number, business_number=""):
    found_company = False
    with requests.Session() as session:
        for rows, _, _ in fsc_pages(session, key, OUTLINE, {"crno": company_number}, "기업개요"):
            for row in rows:
                if digits(row.get("crno")) != company_number:
                    continue
                found_company = True
                if not business_number or digits(row.get("bzno")) == business_number:
                    return row
    if found_company:
        raise ApiError("입력한 사업자등록번호가 기업개요의 등록번호와 일치하지 않습니다.")
    return None


def fetch_statement(key, company_number, year, section):
    labels = {"summary": "요약재무제표", "balance": "재무상태표", "income": "손익계산서"}
    with requests.Session() as session:
        return [
            row
            for rows, _, _ in fsc_pages(
                session,
                key,
                STATEMENTS[section],
                {"crno": company_number, "bizYear": year},
                labels[section],
            )
            for row in rows
            if digits(row.get("crno")) == company_number and str(row.get("bizYear")) == str(year)
        ]


def dart_request(key, endpoint, **params):
    try:
        response = requests.get(
            f"{DART_BASE}/{endpoint}.json",
            params={"crtfc_key": key.strip(), **params},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError):
        raise ApiError("OpenDART API 응답을 받지 못했습니다. 잠시 후 다시 조회해 주세요.") from None

    code = data.get("status")
    if code == "013":
        return {}
    if code in {"010", "011", "012", "901"}:
        raise ApiError("OpenDART 인증키와 접근 권한을 확인해 주세요.")
    if code == "020":
        raise ApiError("OpenDART API 호출 한도에 도달했습니다.")
    if code != "000":
        raise ApiError("OpenDART에서 정상 응답을 받지 못했습니다.")
    return data


def dart_company_matches(key, corp_code, company):
    data = dart_request(key, "company", corp_code=corp_code)
    corporate_number = digits(company.get("crno"))
    business_number = digits(company.get("bzno"))
    return bool(corporate_number) and digits(data.get("jurir_no")) == corporate_number and (
        not re.fullmatch(r"[0-9]{10}", business_number)
        or digits(data.get("bizr_no")) == business_number
    )


def dart_name(name):
    value = re.sub(r"[\s㈜]", "", str(name or ""))
    affix = r"(?:주식회사|유한회사|유한책임회사|\(주\)|\(유\))"
    return re.sub(rf"^{affix}|{affix}$", "", value).casefold()


def resolve_dart_company(key, company, corp_code=""):
    if corp_code:
        if not dart_company_matches(key, corp_code, company):
            raise ApiError("OpenDART 고유번호가 조회한 기업의 등록번호와 일치하지 않습니다.")
        return corp_code

    try:
        response = requests.get(f"{DART_BASE}/corpCode.xml", params={"crtfc_key": key.strip()}, timeout=TIMEOUT)
        response.raise_for_status()
        with ZipFile(BytesIO(response.content)) as archive:
            with archive.open("CORPCODE.xml") as xml:
                names = {dart_name(company.get(field)) for field in ("corpNm", "enpPbanCmpyNm")}
                names -= {"", "null"}
                candidates = []
                for _, item in ET.iterparse(xml, events=("end",)):
                    if item.tag == "list":
                        code = item.findtext("corp_code", "")
                        if dart_name(item.findtext("corp_name")) in names and re.fullmatch(r"[0-9]{8}", code):
                            candidates.append(code)
                        item.clear()
    except (requests.RequestException, BadZipFile, KeyError, ET.ParseError):
        raise ApiError("OpenDART 기업 목록을 불러오지 못했습니다. 인증키 또는 기업 고유번호를 확인해 주세요.") from None

    for code in dict.fromkeys(candidates):
        if dart_company_matches(key, code, company):
            return code
    raise ApiError("OpenDART에서 기업을 자동으로 확인하지 못했습니다. 조회 옵션에서 기업 고유번호 8자리를 입력해 주세요.")


def fetch_cashflow(key, corp_code, year, scope, report_code="11011"):
    data = dart_request(
        key, "fnlttSinglAcntAll", corp_code=corp_code,
        bsns_year=year, reprt_code=report_code, fs_div=scope,
    )
    return [row for row in data.get("list", []) if row.get("sj_div") == "CF"]


def fetch_employee_rows(key, corp_code, year):
    data = dart_request(
        key, "empSttus", corp_code=corp_code, bsns_year=year, reprt_code="11011",
    )
    return [row for row in data.get("list", []) if row.get("corp_code", corp_code) == corp_code]
