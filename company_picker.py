import json
import re
from uuid import uuid4

import streamlit as st

from finance_api import digits


PRESET_COMPANIES = {
    "1301110006246": "삼성전자",
    "1344110001387": "SK하이닉스",
    "1101110085450": "현대차",
    "1101111707178": "네이버",
    "1101113471036": "아모레퍼시픽",
    "1101110543169": "현대케피코",
    "1101110393134": "LG디스플레이",
    "1101111598379": "에코프로",
}
STORE_KEY = "company_picker_browser_store"

_BROWSER_STORE = st.components.v2.component(
    "company_picker_store",
    js="""
export default function ({ data, setStateValue }) {
  const prefix = "korea-company-financial-report.company.v1:";
  let lastSnapshot = data?.snapshot;
  let write = data?.write;
  const sync = () => {
    const companies = [];
    const ack = write?.id ?? null;
    let outcome = null;
    try {
      const storage = window.localStorage;
      if (write) {
        const storageKey = prefix + write.number;
        if (storage.getItem(storageKey) === null) {
          storage.setItem(storageKey, write.name);
          outcome = "saved";
        } else {
          outcome = "exists";
        }
      }
      for (let index = 0; index < storage.length; index++) {
        const key = storage.key(index);
        if (!key?.startsWith(prefix)) continue;
        const number = key.slice(prefix.length);
        const name = storage.getItem(key)?.trim();
        if (/^[0-9]{13}$/.test(number) && name && name.length <= 80) {
          companies.push([number, name]);
        }
      }
    } catch {
      outcome = "unavailable";
    }
    companies.sort(([a], [b]) => a.localeCompare(b));
    const snapshot = JSON.stringify({companies, ack, outcome});
    write = null;
    if (snapshot !== lastSnapshot) {
      lastSnapshot = snapshot;
      setStateValue("snapshot", snapshot);
    }
  };
  const refresh = event => {
    if (event.key === null || event.key.startsWith(prefix)) sync();
  };
  sync();
  window.addEventListener("storage", refresh);
  return () => window.removeEventListener("storage", refresh);
}
""",
)


def browser_companies():
    raw = st.session_state.get(STORE_KEY, {}).get("snapshot")
    try:
        snapshot = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        snapshot = {}
    if not isinstance(snapshot, dict):
        return {}, {}, raw

    stored = {}
    entries = snapshot.get("companies", [])
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != 2:
                continue
            number, name = entry
            if (isinstance(number, str) and re.fullmatch(r"[0-9]{13}", number)
                and isinstance(name, str) and 0 < len(name.strip()) <= 80):
                stored[number] = name.strip()
    return stored, snapshot, raw


def company_picker():
    stored, snapshot, raw = browser_companies()
    temporary = st.session_state.setdefault("company_picker_temporary", {})
    pending = st.session_state.get("company_picker_pending")
    message = st.session_state.get("company_picker_notice")
    if pending and snapshot.get("ack") == pending["id"]:
        number = pending["number"]
        outcome = snapshot.get("outcome")
        if outcome in {"saved", "exists"} and number in stored:
            message = ("success", "기업을 저장했습니다." if outcome == "saved" else "이미 저장된 기업입니다.")
        else:
            temporary[number] = pending["name"]
            message = ("warning", "이 브라우저에 저장할 수 없어 현재 접속에서만 목록에 추가했습니다.")
        st.session_state.company_selection = number
        st.session_state.company_picker_pending = None
        pending = None

    custom = dict(sorted((temporary | stored).items(), key=lambda item: item[1].casefold()))
    companies = PRESET_COMPANIES | {number: name for number, name in custom.items() if number not in PRESET_COMPANIES}
    selection = st.selectbox(
        "조회 기업",
        ["", *companies],
        format_func=lambda number: f"{companies[number]} · {number}" if number else "법인등록번호 직접 입력",
        key="company_selection",
    )
    with st.expander("기업 추가"):
        with st.form("add_company", clear_on_submit=True, border=False):
            name_col, number_col = st.columns(2)
            name = name_col.text_input("기업명", max_chars=80)
            number = number_col.text_input("저장할 법인등록번호", max_chars=24, placeholder="13자리 숫자")
            save = st.form_submit_button("기업 저장", icon=":material/bookmark_add:", disabled=pending is not None)
        st.caption("저장한 기업은 이 브라우저에서 다시 선택할 수 있습니다.")
    if save:
        clean_number = digits(number)
        if not name.strip() or not re.fullmatch(r"[0-9]{13}", clean_number):
            message = ("error", "기업명과 법인등록번호 숫자 13자리를 입력해 주세요.")
        elif clean_number in companies:
            message = ("info", "이미 목록에 있는 법인등록번호입니다.")
        else:
            pending = {"id": uuid4().hex, "name": name.strip(), "number": clean_number}
            st.session_state.company_picker_pending = pending
            message = None

    st.session_state.company_picker_notice = message
    if message:
        severity, text = message
        getattr(st, severity)(text)
    _BROWSER_STORE(
        key=STORE_KEY, data={"write": pending, "snapshot": raw},
        on_snapshot_change=lambda: None,
    )
    return selection
