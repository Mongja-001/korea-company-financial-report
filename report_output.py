from html import escape
from urllib.parse import urlsplit


CHAPTERS = (
    ("financial-highlights", "주요 재무지표"),
    ("company-profile", "기업개요"),
    ("financial-review", "재무평가"),
    ("business-review", "영업 등 사업 평가"),
)
FINANCIAL_SUBSECTIONS = (
    ("financial-summary", "요약"),
    ("income-statement", "손익계산서"),
    ("balance-sheet", "재무상태표"),
    ("financial-ratios", "재무비율"),
)


def html_paragraph(text, link=None):
    source = ""
    if link:
        title, url = link
        try:
            valid = urlsplit(url).scheme == "https" and urlsplit(url).hostname == "n.news.naver.com"
        except ValueError:
            valid = False
        if valid:
            source = f' <a href="{escape(url, quote=True)}">{escape(title)}</a>'
    lines = "<br>".join(escape(line) for line in text.splitlines())
    return f"<p>{lines}{source}</p>"


def html_report(title, metadata, scope, overview, tables, assessments, business, notices):
    def chapter(index):
        anchor, name = CHAPTERS[index - 1]
        return f'<h2 id="{anchor}">{index}. {name}</h2>'

    def subsection(name, paragraphs):
        return f"<h3>{escape(name)}</h3>" + "".join(html_paragraph(text, link) for text, link in paragraphs)

    toc = []
    for index, (anchor, name) in enumerate(CHAPTERS, 1):
        subsections = ""
        if index == 1:
            links = "".join(f'<li><a href="#{key}">{label}</a></li>' for key, label in FINANCIAL_SUBSECTIONS)
            subsections = f"<ul>{links}</ul>"
        toc.append(f'<li><a href="#{anchor}">{name}</a>{subsections}</li>')
    financial_tables = []
    for index, (anchor, name) in enumerate(FINANCIAL_SUBSECTIONS, 1):
        frame = tables.get(anchor)
        financial_tables.append(f'<h3 id="{anchor}">1.{index} {name}</h3>')
        if frame is None:
            financial_tables.append("<p>선택한 기간에 제공된 자료가 없습니다.</p>")
        else:
            financial_tables.append(frame.to_html(index=False, escape=True, na_rep="—",
                                                 float_format=lambda value: f"{value:,.2f}", border=0))
    if (cash := tables.get("cash-flow")) is not None:
        financial_tables.append("<h3>참고 자료 · 연간 현금흐름표</h3>")
        financial_tables.append(cash.to_html(index=False, escape=True, na_rep="—",
                                             float_format=lambda value: f"{value:,.2f}", border=0))

    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;background:#f3f6fb;color:#15283d;font:16px/1.7 system-ui,sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:40px clamp(18px,5vw,64px);background:#fff}}
h1,h2,h3{{line-height:1.3;margin:1.3em 0 .45em}}h1{{margin-top:0}}
h2{{border-bottom:2px solid #d6e0ed;padding-bottom:.35em}}a{{color:#1458c4}}
nav{{padding:6px 20px;background:#edf4ff;border-radius:8px}}
p{{margin:.6em 0 1em}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
th,td{{text-align:right;padding:8px;border-bottom:1px solid #e0e8f2}}th{{background:#eef4fb}}
th:first-child,td:first-child{{text-align:left}}.tables{{overflow-x:auto}}
footer{{margin-top:32px;color:#435b74}}
@media print{{main{{padding:0}}body{{background:#fff}}h2,h3{{break-after:avoid}}tr{{break-inside:avoid}}}}
</style></head><body><main>
<header><h1>{escape(title)}</h1>{html_paragraph(metadata)}{html_paragraph(scope) if scope else ""}</header>
<nav aria-label="목차"><ol>{"".join(toc)}</ol></nav>
{chapter(1)}<div class="tables">{"".join(financial_tables)}</div>
{chapter(2)}{"".join(html_paragraph(text) for text in overview)}
{chapter(3)}{"".join(subsection(name, paragraphs) for name, paragraphs in assessments)}
<p>비교 가능한 계정의 전년 대비 변동입니다. 전년 금액이 0 이하이면 증감액만, 재무비율은 퍼센트포인트(%p)로 표시합니다.</p>
{chapter(4)}{"".join(subsection(name, paragraphs) for name, paragraphs in business)}
<footer>{"".join(html_paragraph(text) for text in notices)}
<p>자료 출처 · <a href="https://www.data.go.kr/data/15043184/openapi.do">금융위원회 기업기본정보</a> ·
<a href="https://www.data.go.kr/data/15043459/openapi.do">금융위원회 기업 재무정보</a> ·
<a href="https://opendart.fss.or.kr/">금융감독원 OpenDART</a> · <a href="https://news.naver.com/">네이버 뉴스</a></p>
</footer></main></body></html>"""
