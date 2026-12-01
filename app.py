from pathlib import Path

import streamlit as st


st.set_page_config(page_title="기업 재무 보고서", page_icon=":material/monitoring:", layout="wide")
root = Path(__file__).parent
page = st.navigation(
    [
        st.Page(
            root / "home_page.py", title="서비스 소개", icon=":material/home:",
            default=True, help="기업 재무 보고서의 주요 기능과 이용 방법을 확인합니다.",
        ),
        st.Page(
            root / "report_page.py", title="보고서 만들기", url_path="report",
            icon=":material/description:", help="기업을 선택하고 연간 재무 보고서를 생성합니다.",
        ),
    ],
    position="top",
)
page.run()
