"""หน้าเว็บในเครื่องสำหรับ make_video.py   รัน: streamlit run app.py"""
import contextlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

import make_video as mv

KINDS = {"story": "เล่าเรื่อง", "teach": "สอน", "news": "ข่าว", "product": "สินค้า (product)"}
FORMATS = {"short": "แนวตั้ง 9:16 (Shorts)", "long": "แนวนอน 16:9 (YouTube ปกติ)"}

st.set_page_config(page_title="AI Video Maker", page_icon="🎬")
st.title("🎬 AI Video Maker")

with st.sidebar:
    st.header("API keys")
    st.caption("ใส่ครั้งเดียวต่อการเปิดโปรแกรม (ถ้าตั้ง environment variable ไว้แล้วไม่ต้องใส่)")
    for name in ("GEMINI_API_KEY", "PIXABAY_API_KEY"):
        v = st.text_input(name, type="password", placeholder="ตั้งไว้แล้ว" if os.getenv(name) else "")
        if v:
            os.environ[name] = v.strip()

topic = st.text_input("หัวข้อ", placeholder="เช่น ทำไมแมวถึงชอบนอนกล่อง")
c1, c2 = st.columns(2)
kind = c1.selectbox("ประเภทเนื้อหา", list(KINDS), format_func=KINDS.get)
lang = c2.radio("ภาษา", list(mv.VOICES), format_func=lambda x: {"th": "ไทย", "en": "English"}[x], horizontal=True)
fmt = st.radio("รูปแบบ", list(FORMATS), format_func=FORMATS.get, horizontal=True)
duration = st.slider("ความยาวโดยประมาณ (วินาที)", 15, 600, 45, step=15)
if duration > 120:
    st.caption("คลิปเกิน 2 นาทีจะเขียนทีละบท ใช้เวลานานขึ้น (หลายนาทีถึงหลายสิบนาที) และเรียก Gemini หลายครั้ง")
source = ""
if kind == "news":
    source = st.text_area("เนื้อหาข่าวต้นทาง (จำเป็น ไม่งั้น AI จะแต่งข้อเท็จจริงเอง)", height=150)
resume = st.checkbox("ทำต่อจากงานที่ค้างไว้ (ถ้าครั้งก่อนล้มกลางทาง และตั้งค่าทุกอย่างเหมือนเดิม)")

if st.button("สร้างวิดีโอ", type="primary", disabled=not topic.strip()):
    st.session_state.pop("result", None)
    log, lines = st.empty(), []

    class Log:  # แสดงข้อความที่ build() print ออกมาบนหน้าเว็บ
        def write(self, s):
            if s.strip():
                lines.append(s.strip())
                log.code("\n".join(lines[-25:]))
            return len(s)

        def flush(self):
            pass

    out = mv.BASE / "out" / f"{int(time.time())}.mp4"
    src = None
    if source.strip():
        src = mv.BASE / "source.txt"
        src.write_text(source, encoding="utf-8")
    args = SimpleNamespace(topic=topic.strip(), type=kind, lang=lang, format=fmt, duration=duration,
                           source=str(src) if src else None, out=str(out), resume=resume)
    try:
        with st.spinner("กำลังสร้างวิดีโอ อาจใช้เวลาหลายนาที..."), contextlib.redirect_stdout(Log()):
            mv.build(args)
        st.session_state["result"] = str(out)
    except SystemExit as e:  # make_video ใช้ sys.exit(ข้อความ) แจ้งข้อผิดพลาด
        st.error(str(e.code))
        st.info("ถ้างานล้มกลางทาง ติ๊ก 'ทำต่อจากงานที่ค้างไว้' แล้วกดสร้างอีกครั้งโดยไม่เปลี่ยนการตั้งค่า")
    except Exception as e:
        st.error(f"{type(e).__name__}: {e}")

result = st.session_state.get("result")
if result and Path(result).exists():
    st.success("เสร็จแล้ว")
    st.video(result)
    with open(result, "rb") as fh:
        st.download_button("ดาวน์โหลด .mp4", fh, file_name=Path(result).name, mime="video/mp4")
