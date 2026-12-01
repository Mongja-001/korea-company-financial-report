from pathlib import Path

import streamlit as st


introduction = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
introduction = introduction.replace("http://localhost:8501/report", "./report")
introduction = introduction.replace("</body>", """
<script>
document.querySelectorAll(".report-link").forEach(link => {
  link.addEventListener("click", event => {
    const navigation = window.parent.document.querySelector('a[href$="/report"]');
    if (navigation) {
      event.preventDefault();
      navigation.click();
    }
  });
});
</script>
</body>""")
st.iframe(introduction, height=1950, alt="기업 재무 보고서 서비스 소개")
