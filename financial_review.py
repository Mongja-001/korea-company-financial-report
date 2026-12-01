from decimal import Decimal

from business_news import evidence_text
from financials import growth


def change_paragraphs(section, names, values, currencies, periods, news, scope=""):
    paragraphs = []
    for previous, current in zip(periods, periods[1:]):
        currency = currencies[current]
        changes = []
        for name in names:
            before, after = values[previous].get(name), values[current].get(name)
            if before is None or after is None or not currency or currency != currencies[previous]:
                continue
            difference = after - before
            if difference == 0:
                changes.append((name, "변동 없음"))
                continue
            direction = "증가" if difference > 0 else "감소"
            if currency == "%":
                magnitude, units = abs(difference), "%p"
            else:
                magnitude, units = abs(difference), currency
                if currency == "KRW":
                    magnitude, units = magnitude / 100_000_000, "억원"
            display = f"0.01 미만 {units}" if magnitude < Decimal("0.01") else f"{magnitude:,.2f}{units}"
            rate = growth(after, before) if currency != "%" else None
            suffix = f"({rate:+,.2f}%)" if rate is not None else ""
            changes.append((name, f"{display} {direction}{suffix}"))
        if not changes:
            paragraphs.append((f"{current:%Y}년에는 전년과 비교할 수 있는 {section} 자료가 없습니다.", None))
            continue
        sentences = []
        for index in range(0, len(changes), 3):
            group = changes[index:index + 3]
            prefix = f"{current:%Y}년의 전년 대비 증감은 " if index == 0 else "같은 기간 그 외 항목은 "
            sentences.append(prefix + ", ".join(f"{name} {change}" for name, change in group) + "입니다.")
        paragraphs.append((" ".join(sentences), None))
        changed_accounts = {name for name, change in changes if change != "변동 없음"}
        relevant = [
            finding for finding in news.get((current, section), [])
            if finding.aspect in changed_accounts and (not finding.scope or not scope or finding.scope == scope)
        ]
        preferred_focus = {}
        for finding in relevant:
            preferred_focus[finding.aspect] = max(finding.company_focus, preferred_focus.get(finding.aspect, 0))
        cited_accounts = {}
        cited_count = 0
        for finding in relevant:
            if finding.company_focus < preferred_focus[finding.aspect]:
                continue
            earlier = cited_accounts.setdefault(finding.aspect, [])
            if len(earlier) >= 2 or any(
                item.article.url == finding.article.url
                or (item.quantities, item.movement, item.background, item.contexts)
                == (finding.quantities, finding.movement, finding.background, finding.contexts)
                for item in earlier
            ):
                continue
            article = finding.article
            paragraphs.append((evidence_text(finding, financial=True), (article.title, article.url)))
            earlier.append(finding)
            cited_count += 1
            if cited_count == 4:
                break
    return paragraphs
