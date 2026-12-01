from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import re
from time import monotonic

from bs4 import BeautifulSoup
import requests

from finance_api import dart_name


SEARCH_URL = "https://search.naver.com/search.naver"
ARTICLE_URL = re.compile(r"https://n\.news\.naver\.com/mnews/article/(\d{3}/\d{6,14})(?=[?#\"'&\s<]|$)")
KST = timezone(timedelta(hours=9))
SEARCH_TERMS = ("수주", "출하", "신제품", "투자", "증설", "사업 재편", "수출 통제", "원가 부담", "생산 차질")
NEWS_BUDGET_SECONDS = 165
ASPECTS = {
    "주요 사업 동향": {
        "수주·납품": r"수주|공급\s*계약|납품|계약을\s*체결|공급을\s*시작",
        "판매·수출": r"판매량|판매를|출하량|출하를|출하\s*시작|수출량|수출을|시장\s*점유율",
        "제품 출시·사업 운영": r"출시|사업을\s*시작|사업\s*재편|가동에\s*들어|서비스를\s*시작",
    },
    "성장 요인": {
        "생산능력 확대": r"증설|생산능력.{0,16}확대|공장.{0,15}(착공|준공)|생산\s*확대|설비\s*투자",
        "신규 수요·판로": r"수요.{0,16}(증가|확대|급증)|신규\s*고객|신시장|판로\s*확대|공급처\s*확대",
        "기술·사업 투자": r"연구개발.{0,10}투자|개발에.{0,16}투자|신사업.{0,16}투자|양산에\s*성공|상용화에\s*성공|투자.{0,12}확대|투자하겠|투자할\s*계획",
    },
    "리스크": {
        "공급·가동 차질": r"공급\s*차질|가동\s*중단|생산\s*차질|출하\s*중단|계약\s*해지|리콜|파업",
        "비용·수요 부담": r"비용\s*부담|원가\s*상승|수요\s*둔화|수익성\s*악화|실적\s*부진|영업\s*손실|환율\s*부담",
        "규제·분쟁": r"소송|제재|규제\s*강화|과징금|관세\s*부담|수출\s*(?:제한|통제)",
    },
}
COMPILED_ASPECTS = {
    section: {label: re.compile(pattern) for label, pattern in aspects.items()}
    for section, aspects in ASPECTS.items()
}
FINANCIAL_TOPICS = {
    "재무상태표": {
        "자산총계": r"자산총계|총자산|자산 규모", "유동자산": r"(?<!비)유동\s*자산",
        "비유동자산": r"비유동\s*자산", "재고자산": r"재고\s*자산",
        "부채총계": r"부채총계|총부채|부채 규모", "유동부채": r"(?<!비)유동\s*부채",
        "비유동부채": r"비유동\s*부채", "자본총계": r"자본총계|자기자본|총자본",
        "지배주주지분": r"(?<!비)지배주주\s*지분", "비지배주주지분": r"비지배주주\s*지분",
        "자본금": r"자본금",
    },
    "손익계산서": {
        "매출액": r"매출액(?!\s*(?:증가율|감소율))|매출은|매출이|매출을|매출(?=\s*(?:증가(?!율)|감소(?!율)|성장|변동))",
        "영업손익": r"영업이익(?!률|\s*증가율)|영업손실",
        "당기순손익": r"당기순이익(?!률)|순이익(?!률)|순손실", "총포괄손익": r"총포괄손익|총포괄이익|총포괄손실",
    },
    "재무비율": {
        "부채비율": r"부채비율", "유동비율": r"유동비율", "당좌비율": r"당좌비율",
        "매출액증가율": r"매출(?:액)?\s*증가율", "영업이익증가율": r"영업이익\s*증가율",
        "EPS증가율": r"EPS\s*증가율|주당순이익\s*증가율",
        "영업이익률": r"영업이익률", "순이익률": r"순이익률",
        "ROA": r"총자산수익률|\bROA\b", "ROE": r"자기자본이익률|\bROE\b",
    },
}
FINANCIAL_PATTERN = re.compile(
    "|".join(f"(?:{pattern})" for accounts in FINANCIAL_TOPICS.values() for pattern in accounts.values()),
    flags=re.IGNORECASE,
)
QUANTITY = re.compile(
    r"(?<!\d)\d[\d,]*(?:\.\d+)?\s*(?:조\s*\d[\d,.]*\s*억\s*원|조\s*원|억\s*원|만\s*원|원|"
    r"억\s*달러|만\s*달러|달러|%\s*[pP]|%|퍼센트포인트|개|대|톤|기가와트)(?![A-Za-z])"
)
REPORTED_MOVEMENT = {
    "증가": r"늘었|늘어|증가|상승|확대|개선",
    "감소": r"줄었|줄어|감소|하락|축소|둔화",
    "흑자 전환": r"흑자\s*전환",
    "적자 전환": r"적자\s*전환",
}
REPORTED_BACKGROUND = {
    "수요 변화": r"수요\s*(?:증가|회복|확대|둔화|감소|부진)",
    "판매량 변화": r"(?:판매량|출하량)\s*(?:증가|회복|확대|둔화|감소|부진)",
    "판매가격 변화": r"(?:판매가격|판가|가격)\s*(?:상승|하락|인상|인하)",
    "환율 영향": r"(?:환율|원화\s*(?:강세|약세)|달러\s*(?:강세|약세))",
    "원가·비용 변화": r"(?:원가|비용)\s*(?:상승|증가|절감|감소|확대)|일회성\s*비용",
    "투자·설비 확대": r"(?:설비|생산능력|연구개발)\s*(?:투자|증설|확대)",
    "주력 사업 실적 변화": r"(?:사업|부문|제품)\s*(?:의\s*)?(?:판매|실적|매출)\s*(?:호조|부진|증가|감소)|판매\s*호조",
}
BUSINESS_DEVELOPMENTS = {
    "공급 계약 체결": r"(?:공급|납품)\s*계약.{0,18}체결|수주에\s*성공|수주했",
    "출하·판매 개시": r"(?:양산|출하|판매|납품|공급)(?:을|를|이|가)?\s*(?:시작|개시)",
    "제품·서비스 출시": r"(?:제품|서비스|모델).{0,24}출시|신제품을?\s*공개",
    "생산설비 확충": r"(?:공장|생산시설|라인|설비).{0,18}(?:증설|착공|준공|확대)|생산능력.{0,12}확대",
    "신규 고객·시장 확보": r"신규\s*(?:고객|공급처).{0,18}(?:확보|계약)|(?:신시장|현지\s*시장).{0,16}진출",
    "연구개발·기술 투자": r"연구개발.{0,18}투자|기술\s*개발.{0,14}투자|상용화에\s*성공",
    "사업 재편": r"사업\s*재편|사업부.{0,12}(?:통합|매각)|투자\s*계획.{0,14}변경",
    "공급·생산 일정 차질": r"(?:공급|출하|가동|생산).{0,10}(?:차질|정지|중단|지연)|계약\s*해지|리콜",
    "비용·수익성 부담": r"원가\s*상승|비용\s*부담|수익성\s*악화|환율\s*부담",
    "규제·분쟁 진행": r"수출\s*(?:통제|제한)|규제\s*강화|관세\s*부담|과징금|소송|제재",
    "인력·노사 이슈": r"파업|노사\s*협상|인력\s*감축",
}
BUSINESS_CONTEXT = {
    "반도체·전자부품": r"반도체|메모리|파운드리|HBM|전자부품",
    "가전·모바일": r"가전|스마트폰|모바일|디스플레이",
    "자동차·배터리": r"자동차|전기차|배터리|이차전지|완성차",
    "소프트웨어·디지털 서비스": r"소프트웨어|클라우드|데이터센터|디지털\s*서비스",
    "에너지·화학": r"에너지|석유화학|태양광|수소|발전소",
    "건설·산업 인프라": r"건설|인프라|플랜트|산업단지",
    "바이오·의약품": r"바이오|의약품|임상시험|의료기기",
    "물류·유통": r"물류|유통망|운송|배송",
    "국내 시장": r"국내\s*시장|내수\s*시장|국내\s*고객",
    "해외 시장": r"해외\s*시장|현지\s*시장|해외\s*고객|수출",
}
FIGURE_LABEL = re.compile(
    r"시장\s*점유율|점유율|계약\s*(?:금액|규모)|투자\s*(?:금액|규모|비용)|"
    r"판매량|수출량|출하량|생산량|생산\s*능력|연구개발비|설비\s*투자|"
    r"매출액|매출|영업이익률|영업이익|영업손실|순이익|원가|비용|관세"
)
NAMED_CONTEXT = re.compile(
    r"\b(?:HBM[0-9]*[A-Z]?|DRAM|NAND|OLED|LCD|ESS|LNG|EV|AI\s*서버)\b|"
    r"\d+(?:\.\d+)?\s*나노|고대역폭\s*메모리|차량용\s*반도체|전고체\s*배터리|미국\s*시장|중국\s*시장|유럽\s*시장",
    flags=re.IGNORECASE,
)
CAUSAL = re.compile(r"영향으로|때문에|덕분에|힘입어|기인했|원인으로|배경(?:으로|은)|주요\s*요인|영향이\s*컸|결과다|기여했")
QUALIFIED = re.compile(r"전망|추정|예상|계획|가능성|목표|전망치")
UNCERTAIN = re.compile(r"미확정|확정되지\s*않|부인했|사실이\s*아니|발생하지\s*않|차질이\s*없|중단하지\s*않|하지\s*않겠")
ROUNDUP_HEADLINE = re.compile(r"나란히|동반\s*(?:상승|하락)|맞대결|업종별|업계\s*전반|시장\s*전체|[23]\s*사\s*비교|\bvs\.?\b", re.I)


@dataclass(frozen=True)
class Article:
    title: str
    publisher: str
    url: str
    published: datetime


@dataclass(frozen=True)
class Finding:
    aspect: str
    article: Article
    quantities: tuple[str, ...] = ()
    movement: str = ""
    background: tuple[str, ...] = ()
    qualified: bool = False
    scope: str = ""
    developments: tuple[str, ...] = ()
    contexts: tuple[str, ...] = ()
    uncertain: bool = False
    figures: tuple[tuple[str, str], ...] = ()
    named_topics: tuple[str, ...] = ()
    comparison: tuple[str, ...] = ()
    company_focus: int = 0


@dataclass(frozen=True)
class NewsCoverage:
    business: dict
    financial: dict
    since: datetime
    until: datetime
    limited: bool = False
    unavailable: bool = False


def normalized(text):
    return re.sub(r"[\W_]+", "", text.casefold())


def company_focus(title, body, names):
    headline = normalized(title)
    parts = re.split(r"(?<=[.!?。])\s+|\n+", body, maxsplit=10)
    lead = tuple(normalized(part) for part in parts[:3])
    mentions_title = any(name in headline for name in names)
    mentions_lead = any(name in part for part in lead for name in names)
    heads = re.split(r"[·ㆍ]", title, maxsplit=1)
    shared_headline = (
        len(heads) > 1 and normalized(heads[0]) in names and bool(normalized(heads[1]))
    ) or any(headline.startswith((f"{name}와", f"{name}과")) for name in names)
    if ROUNDUP_HEADLINE.search(title) or shared_headline:
        return int(mentions_title or mentions_lead)
    if mentions_title and mentions_lead:
        return 3
    if mentions_title or any(
        sum(name in normalized(part) for part in parts[:8]) >= 2 for name in names
    ):
        return 2
    return int(mentions_lead)


def search_results(name, term, *, after=None, before=None):
    params = {"where": "news", "query": f'"{name}" {term}', "pd": "5"}
    if after and before:
        params.update(pd="3", ds=f"{after:%Y.%m.%d}", de=f"{before:%Y.%m.%d}",
                      nso=f"so:r,p:from{after:%Y%m%d}to{before:%Y%m%d},a:all")
    try:
        response = requests.get(
            SEARCH_URL, params=params,
            timeout=(3, 5), allow_redirects=False,
        )
        if response.status_code != 200:
            return None
    except requests.RequestException:
        return None
    return list(dict.fromkeys(
        "https://n.news.naver.com/mnews/article/" + identifier
        for identifier in ARTICLE_URL.findall(response.text)
    ))[:4]


def read_article(url, now, after=None):
    if not ARTICLE_URL.fullmatch(url):
        return None
    try:
        response = requests.get(url, timeout=(3, 5), allow_redirects=False)
        if response.status_code != 200 or len(response.content) > 2_000_000:
            return None
    except requests.RequestException:
        return None

    soup = BeautifulSoup(response.content, "html.parser", from_encoding=response.encoding or "utf-8")
    body = soup.select_one("#dic_area")
    title = soup.select_one("#title_area")
    logo = soup.select_one(".media_end_head_top_logo img[alt]")
    stamped = soup.select_one("[data-date-time]")
    if not (body and title and logo and stamped):
        return None
    try:
        published = datetime.fromisoformat(stamped["data-date-time"])
        published = published.astimezone(KST) if published.tzinfo else published.replace(tzinfo=KST)
    except (TypeError, ValueError):
        return None
    if not (after or three_year_start(now)) <= published <= now:
        return None
    if len(body.get_text(strip=True)) < 90:
        return None
    for node in body.select("script, style, .end_photo_org, figure, .img_desc, .ad, .copyright"):
        node.decompose()

    source = Article(title.get_text(" ", strip=True), logo["alt"].strip(), url, published)
    for line_break in body.select("br"):
        line_break.replace_with("\n")
    text = "\n".join(p.strip() for p in body.get_text().splitlines() if p.strip())
    return source, text


def company_passages(body, names, title):
    sentences = [" ".join(sentence.split()) for sentence in re.split(r"(?<=[.!?。])\s+|\n+", body)]
    sentences = [sentence for sentence in sentences if sentence]
    follow_up_budget = 0
    other_context = ("이 회사", "회사는", "회사 측", "같은 회사", "지난해", "전년도", "작년", "연간",
                     "이 같은", "이는", "이러한", "그 배경", "또한", "이에 따라", "이번")
    for index, sentence in enumerate(sentences):
        if len(sentence) < 14 or sentence.startswith(("※", "ⓒ", "무단", "▶")):
            follow_up_budget = 0
            continue
        comparable = normalized(sentence)
        about_company = any(name in comparable for name in names)
        follow_up = follow_up_budget > 0 and sentence.startswith(other_context)
        follow_up_budget = 2 if about_company else follow_up_budget - 1 if follow_up else 0
        if comparable != normalized(title) and (about_company or follow_up):
            following = sentences[index + 1] if index + 1 < len(sentences) else ""
            if not following.startswith(other_context):
                following = ""
            yield sentence, following


def company_names(company):
    return list(dict.fromkeys(
        name for field in ("enpPbanCmpyNm", "corpNm")
        if (name := dart_name(company.get(field))) not in {"null", "none", "na"} and len(name) >= 2
    ))


def three_year_start(now):
    year = now.year - 3
    try:
        return now.replace(year=year, hour=0, minute=0, second=0, microsecond=0)
    except ValueError:
        return now.replace(year=year, day=28, hour=0, minute=0, second=0, microsecond=0)


def make_finding(aspect, sentence, match, article, *, financial=False, continuation=""):
    detail = sentence
    if financial:
        following = FINANCIAL_PATTERN.search(sentence, match.end())
        stop = following.start() if following else min(len(sentence), match.end() + 90)
        detail = sentence[match.end():stop]
    found_amounts = list(QUANTITY.finditer(detail))
    amounts = [re.sub(r"\s+", "", item.group()) for item in found_amounts]
    quantities = tuple(dict.fromkeys(amounts))[:4]
    figures = []
    comparison = ()
    if financial and len(found_amounts) >= 2:
        first, second = found_amounts[:2]
        if re.match(r"\s*(?:에서|였으나|이었으나)", detail[first.end():second.start()]) and re.match(
            r"\s*(?:으로|로)", detail[second.end():]
        ):
            comparison = tuple(amounts[:2])
    elif not financial:
        for found, amount in zip(found_amounts, amounts):
            labels = list(FIGURE_LABEL.finditer(detail[max(0, found.start() - 26):found.start()]))
            if labels:
                figures.append((labels[-1].group(), amount))
    motions = [name for name, pattern in REPORTED_MOVEMENT.items() if re.search(pattern, detail)]
    if UNCERTAIN.search(detail):
        motions = []
    transition = next((name for name in motions if name in {"흑자 전환", "적자 전환"}), "")
    background_text = sentence
    if continuation:
        background_text += " " + continuation
    background = tuple(
        name for name, pattern in REPORTED_BACKGROUND.items()
        if any(re.search(pattern, background_text[max(0, marker.start() - 42):marker.end() + 42])
               for marker in CAUSAL.finditer(background_text))
    )
    scope = ""
    if financial:
        explicit_scopes = set(re.findall(r"(연결|별도)\s*(?:재무제표|기준)", sentence))
        if len(explicit_scopes) == 1:
            scope = explicit_scopes.pop()
    return Finding(
        aspect=aspect, article=article, quantities=quantities,
        movement=transition or (motions[0] if len(motions) == 1 else ""), background=background,
        qualified=bool(QUALIFIED.search(detail if financial else sentence)), scope=scope,
        developments=tuple(label for label, pattern in BUSINESS_DEVELOPMENTS.items()
                           if re.search(pattern, background_text, flags=re.IGNORECASE)),
        contexts=tuple(label for label, pattern in BUSINESS_CONTEXT.items()
                       if re.search(pattern, background_text, flags=re.IGNORECASE)),
        uncertain=bool(UNCERTAIN.search(background_text)),
        figures=tuple(dict.fromkeys(figures))[:4],
        named_topics=tuple(dict.fromkeys(match.group() for match in NAMED_CONTEXT.finditer(background_text)))[:4],
        comparison=comparison,
    )


def finding_rank(item):
    return (
        bool(item.background), bool(item.comparison), bool(item.developments), bool(item.figures),
        bool(item.quantities), bool(item.movement), len(item.named_topics), len(item.contexts),
    )


def merge_finding(previous, current):
    if previous is None:
        return current
    strongest = max((previous, current), key=finding_rank)
    movements = {item.movement for item in (previous, current) if item.movement}
    return replace(
        strongest,
        quantities=max((previous.quantities, current.quantities), key=len),
        movement=movements.pop() if len(movements) == 1 else "",
        background=tuple(dict.fromkeys((*previous.background, *current.background)))[:4],
        developments=tuple(dict.fromkeys((*previous.developments, *current.developments)))[:4],
        contexts=tuple(dict.fromkeys((*previous.contexts, *current.contexts)))[:4],
        figures=tuple(dict.fromkeys((*previous.figures, *current.figures)))[:4],
        named_topics=tuple(dict.fromkeys((*previous.named_topics, *current.named_topics)))[:4],
        comparison=previous.comparison or current.comparison,
        qualified=previous.qualified or current.qualified,
        uncertain=previous.uncertain or current.uncertain,
    )


def evidence_details(item, *, financial=False):
    sentences = []
    if item.developments and not financial:
        sentences.append(f"보도의 주요 내용은 {', '.join(item.developments)}입니다.")
    if item.contexts:
        sentences.append(f"기사에서 함께 다룬 분야는 {', '.join(item.contexts)}입니다.")
    if item.named_topics:
        sentences.append(f"보도가 구체적으로 다룬 대상은 {', '.join(item.named_topics)}입니다.")
    if item.comparison:
        before, after = item.comparison
        sentences.append(f"기사에 제시된 변동 전 수치는 {before}, 변동 후 수치는 {after}입니다.")
    elif financial and item.quantities:
        values = ", ".join(item.quantities)
        sentences.append(f"보도에 제시된 관련 수치는 {values}입니다.")
    elif item.figures:
        figures = ", ".join(f"{label} {number}" for label, number in item.figures)
        sentences.append(f"보도에 제시된 수치는 {figures}입니다.")
    if item.movement:
        sentences.append(f"보도에 나타난 변동 방향은 {item.movement}입니다.")
    if item.qualified:
        sentences.append("전망 또는 계획이 포함된 보도입니다.")
    if item.background:
        sentences.append(f"기사는 배경으로 {', '.join(item.background)} 등을 설명했습니다.")
    if item.uncertain:
        sentences.append("기사에는 미확정 사항이나 사실관계에 대한 해명도 포함돼 있습니다.")
    return sentences


def evidence_text(item, *, financial=False):
    article = item.article
    source = f"{article.publisher}({article.published:%Y-%m-%d})"
    if financial:
        scope_label = f"연간 {item.scope} 기준" if item.scope else "연간"
        opening = f"{source}는 {scope_label} {item.aspect}의 변동을 다뤘습니다."
    else:
        opening = f"{source}는 회사의 {item.aspect} 관련 동향을 다뤘습니다."
    return "\n".join([opening, *evidence_details(item, financial=financial)])


def fiscal_period_in_sentence(sentence, published, end):
    if re.search(r"[1-4]\s*분기|상반기|하반기", sentence) and not re.search(r"연간|사업연도|결산", sentence):
        return False
    if re.search(rf"(?<!\d){end.year}\s*년(?:도)?\s*(?:연간|결산|한\s*해|사업연도|말|기말|실적|전체)", sentence):
        return True
    years = {int(year) for year in re.findall(r"(?<!\d)(20\d{2})\s*년", sentence)}
    if years:
        return years == {end.year}
    return published.year == end.year + 1 and bool(re.search(r"지난해|전년도|작년", sentence))


def scan_findings(articles, names, periods, deadline):
    business = {heading: [] for heading in ASPECTS}
    financial = {}
    candidates = {heading: [] for heading in ASPECTS}
    seen_titles = set()
    for article, body in sorted(articles, key=lambda item: item[0].published, reverse=True):
        title_key = normalized(article.title)
        if monotonic() >= deadline:
            break
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)
        focus = company_focus(article.title, body, names)
        article_business = {}
        article_financial = {}
        for sentence, continuation in company_passages(body, names, article.title):
            if monotonic() >= deadline:
                break
            for heading, aspects in COMPILED_ASPECTS.items():
                for aspect, pattern in aspects.items():
                    if found := pattern.search(sentence):
                        key = heading, aspect
                        item = make_finding(aspect, sentence, found, article, continuation=continuation)
                        article_business[key] = merge_finding(article_business.get(key), item)

            for end in periods:
                elapsed = (article.published.date() - end).days
                if not 0 <= elapsed <= 155 or not fiscal_period_in_sentence(sentence, article.published, end):
                    continue
                for section, accounts in FINANCIAL_TOPICS.items():
                    for account, pattern in accounts.items():
                        if found := re.search(pattern, sentence, flags=re.IGNORECASE):
                            item = make_finding(
                                account, sentence, found, article, financial=True, continuation=continuation,
                            )
                            if item.qualified:
                                continue
                            key = end, section, item.aspect, item.scope
                            article_financial[key] = merge_finding(article_financial.get(key), item)

        if monotonic() >= deadline:
            break
        qualified_financial = [
            (key, item) for key, item in article_financial.items() if evidence_details(item, financial=True)
        ]
        for (end, section, _, _), item in sorted(
            qualified_financial, key=lambda pair: finding_rank(pair[1]), reverse=True
        )[:5]:
            financial.setdefault((end, section), []).append(replace(item, company_focus=focus))
        for (heading, _), finding in article_business.items():
            if evidence_details(finding):
                candidates[heading].append(replace(finding, company_focus=focus))

    for heading, options in candidates.items():
        selected = business[heading]
        ordered = sorted(
            options, key=lambda item: (item.company_focus, finding_rank(item), item.article.published), reverse=True,
        )
        preferred = {}
        for item in ordered:
            preferred.setdefault(item.aspect, item.company_focus)
        for prefer_new_topic in (True, False):
            for item in ordered:
                if len(selected) >= 4:
                    break
                if item.company_focus < preferred[item.aspect]:
                    continue
                if any(
                    other.article.url == item.article.url for other in selected
                ):
                    continue
                previous = [other for other in selected if other.aspect == item.aspect]
                if previous and (prefer_new_topic or any(
                    abs((item.article.published - other.article.published).days) < 180 for other in previous
                )):
                    continue
                selected.append(item)
        selected.sort(key=lambda item: item.article.published)
    for key, items in financial.items():
        financial[key] = sorted(items, key=lambda item: (item.company_focus, finding_rank(item)), reverse=True)[:12]
    return business, financial


def news_queries(since, now, periods):
    for period in periods:
        closing = datetime.combine(period, datetime.min.time(), tzinfo=KST)
        for offset, span, terms in (
            (0, 36, "연간 실적 매출"), (12, 64, "영업이익 순이익"),
            (35, 105, "사업보고서 자산 부채"), (36, 119, "부채비율 수익성"),
        ):
            start = max(closing + timedelta(days=offset), since)
            end = min(closing + timedelta(days=span), now)
            if start <= end:
                yield f"{period.year}년 {terms}", start, end
    # Spread searches across the whole window so recent stories do not crowd out older ones.
    for offset in range(6):
        start = since + (now - since) * offset / 6
        end = since + (now - since) * (offset + 1) / 6
        for term in SEARCH_TERMS:
            yield term, start, end


def search_company_news(company, periods, *, now=None, budget=NEWS_BUDGET_SECONDS):
    now = now or datetime.now(KST)
    since = three_year_start(now)
    names = company_names(company)
    empty = {heading: [] for heading in ASPECTS}
    if not names:
        return NewsCoverage(empty, {}, since, now)

    started = monotonic()
    deadline = started + budget
    pool = ThreadPoolExecutor(max_workers=8)
    limited = False
    results = []
    articles = []
    searches = {
        pool.submit(search_results, names[0], term, after=start, before=end): index
        for index, (term, start, end) in enumerate(news_queries(since, now, periods))
    }
    try:
        try:
            for job in as_completed(searches, timeout=max(0, started + budget * 0.42 - monotonic())):
                urls = job.result()
                if urls is not None:
                    results.append((searches[job], urls))
        except TimeoutError:
            limited = True
            for job in searches:
                job.cancel()

        ordered = [urls for _, urls in sorted(results)]
        candidates = list(dict.fromkeys(
            urls[rank] for rank in range(4) for urls in ordered if rank < len(urls)
        ))[:96]
        documents = [pool.submit(read_article, url, now, since) for url in candidates]
        try:
            for job in as_completed(documents, timeout=max(0, started + budget * 0.92 - monotonic())):
                if item := job.result():
                    articles.append(item)
        except TimeoutError:
            limited = True
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    business, financial = scan_findings(articles, {normalized(name) for name in names}, periods, deadline)
    return NewsCoverage(business, financial, since, now, limited or monotonic() >= deadline, not results)


def business_paragraphs(findings):
    for heading in ASPECTS:
        items = findings.get(heading, [])
        if not items:
            yield heading, "확인한 기사 본문에서 이 항목을 뒷받침하는 내용을 찾지 못했습니다.", []
            continue
        topics = ", ".join(dict.fromkeys(item.aspect for item in items))
        lead = {
            "주요 사업 동향": f"기사에서 보도한 주요 사업 활동은 {topics}입니다.",
            "성장 요인": f"기사에서 성장에 영향을 줄 수 있는 요인으로 다룬 내용은 {topics}입니다.",
            "리스크": f"기사에서 다룬 사업상 위험은 {topics}입니다.",
        }[heading]
        if items[0].article.published.date() != items[-1].article.published.date():
            lead += f" 아래 근거 기사의 게재 시기는 {items[0].article.published:%Y년 %m월}부터 {items[-1].article.published:%Y년 %m월}까지입니다."
        evidence = [(evidence_text(item), item.article.title, item.article.url) for item in items]
        yield heading, lead, evidence
