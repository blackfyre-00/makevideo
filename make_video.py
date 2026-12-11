#!/usr/bin/env python3
"""หัวข้อ -> สคริปต์ (Gemini) -> เสียง (edge-tts) -> ฟุตเทจ (Pixabay) -> วิดีโอ 1 คลิป (ffmpeg)

ติดตั้ง:  pip install -r requirements.txt   (ต้องมี ffmpeg + ffprobe ใน PATH; ฟอนต์ไทย Kanit โหลดให้เองครั้งแรก)
ตั้งค่า:  GEMINI_API_KEY, PIXABAY_API_KEY  (ฟรีทั้งคู่)  / ถ้าจะเปลี่ยนโมเดล: GEMINI_MODEL
ตัวอย่าง: python make_video.py "ทำไมแมวถึงชอบนอนกล่อง" --type story --duration 45
          python make_video.py "ข่าวสั้น" --type news --source news.txt --format long
          python make_video.py "หัวข้อเดิม" --duration 600 --format long --resume   (ทำต่อจากงานที่ค้าง)
ทดสอบ:    python make_video.py --selftest
"""
import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent  # work/ cache/ fonts/ out/ อยู่ข้างไฟล์นี้ ไม่ว่าจะรันจากโฟลเดอร์ไหน
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
FONT = os.getenv("FONT", "Kanit")
FONT_FILE = "Kanit-Bold.ttf"
FONT_URL = "https://raw.githubusercontent.com/google/fonts/main/ofl/kanit/Kanit-Bold.ttf"
VOICES = {"th": "th-TH-PremwadeeNeural", "en": "en-US-AriaNeural"}
SIZES = {"short": (1080, 1920), "long": (1920, 1080)}
STYLES = {
    "news": "neutral news anchor. Use ONLY facts from the source text and say where they come from. No speculation.",
    "teach": "clear step-by-step tutorial: hook first, then the steps in order, finish with a one-line recap.",
    "story": "storytelling: strong hook, rising tension, a payoff in the last scene.",
    "product": "product explainer: problem, benefit, how it works, call to action. Never invent specs or prices.",
}
PAUSE = 0.35  # วินาทีเว้นท้ายแต่ละฉาก
CHAPTER = 90  # วินาทีต่อบท: คลิปยาวกว่า 120 วินาทีจะเขียนทีละบท
UA = {"User-Agent": "Mozilla/5.0 (make_video)"}


def need(name):
    if not os.getenv(name):
        sys.exit(f"ยังไม่ได้ตั้งค่า environment variable {name}")
    return os.environ[name]


def clean(text):
    """ล้างสัญลักษณ์ markdown / ขึ้นบรรทัดใหม่ที่ LLM ชอบแถมมา ก่อนส่งเข้า TTS และซับ"""
    return re.sub(r"\s+", " ", re.sub(r"[*`]+", "", str(text))).strip()


# ---------- 1) สคริปต์ ----------
_model = None  # โมเดลที่ใช้ได้จริง (อาจถูกสลับอัตโนมัติถ้าโมเดลเริ่มต้นถูกปิด)


def parse_reply(data):
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip()))


def discover_models():
    """ถามรายชื่อโมเดลจาก Google แล้วจัดอันดับ flash ที่เสถียรและใหม่สุดก่อน (รุ่น lite มาก่อน เพราะประหยัดโควตา)"""
    r = requests.get(GEMINI_URL, headers={"x-goog-api-key": need("GEMINI_API_KEY")},
                     params={"pageSize": 200}, timeout=30)
    if r.status_code != 200:
        return []
    skip = ("image", "tts", "live", "audio", "embedding", "robotics", "computer", "native", "vision")
    names = [m.get("name", "").removeprefix("models/") for m in r.json().get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    names = [n for n in names if n.startswith("gemini-") and "flash" in n and not any(x in n for x in skip)]

    def rank(n):
        v = re.match(r"gemini-(\d+(?:\.\d+)?)", n)
        return (not ("preview" in n or "exp" in n), float(v.group(1)) if v else 0.0)

    return sorted([n for n in names if "lite" in n], key=rank, reverse=True) + \
        sorted([n for n in names if "lite" not in n], key=rank, reverse=True)


def ask_gemini(prompt):
    global _model
    model, tried, waits, bad = _model or GEMINI_MODEL, set(), 0, 0
    while True:
        r = requests.post(
            f"{GEMINI_URL}/{model}:generateContent",
            headers={"x-goog-api-key": need("GEMINI_API_KEY")},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"responseMimeType": "application/json"}},
            timeout=180,
        )
        if r.status_code == 200:
            try:
                _model = model
                return parse_reply(r.json())
            except (KeyError, IndexError, TypeError, ValueError):  # ถูกบล็อก / JSON เสีย -> ลองใหม่
                bad += 1
                if bad > 2:
                    sys.exit(f"Gemini ตอบกลับมาในรูปแบบที่อ่านไม่ได้: {r.text[:300]}")
                print("Gemini ตอบกลับไม่เป็น JSON ที่ใช้ได้ ลองใหม่...")
                continue
        no_quota = r.status_code == 429 and re.search(r"limit:\s*0\b", r.text)  # โมเดลนี้ไม่มีโควตาฟรีเลย
        if r.status_code == 429 and not no_quota and waits < 3:  # โควตาต่อนาทีเต็ม รอแล้วลองใหม่
            waits += 1
            print("Gemini โควตาเต็มชั่วคราว รอ 30 วินาที...")
            time.sleep(30)
            continue
        if r.status_code in (403, 404) or no_quota:  # โมเดลถูกปิด/ไม่มีสิทธิ์/ไม่มีโควตา -> ลองโมเดลอื่นที่ใช้ได้
            tried.add(model)
            alt = next((n for n in discover_models()[:6] if n not in tried), None)
            if alt:
                print(f"โมเดล {model} ใช้ไม่ได้ ({r.status_code}) เปลี่ยนไปใช้ {alt}")
                model = alt
                continue
        sys.exit(f"Gemini error {r.status_code} (โมเดล {model}): {r.text[:300]}")


def write_scenes(topic, kind, lang, seconds, source, ctx):
    n = max(3, round(seconds / 6))
    src = f"Base facts ONLY on this source text:\n{source}\n" if source else ""
    prompt = (
        f"You write narration for a {seconds}-second {kind} video.\n"
        f"Style: {STYLES[kind]}\n"
        f"Narration language: {'Thai' if lang == 'th' else 'English'}.\n"
        f"Topic: {topic}\n{ctx}{src}"
        'Return JSON only: {"scenes":[{"narration":"...","keywords":"2-3 English words to search stock video"}]}\n'
        f"Exactly {n} scenes. Each narration is 1-2 short sentences (about 6 seconds spoken). "
        "Keywords must be plain English nouns. No emojis, no markdown."
    )
    data = ask_gemini(prompt)
    items = data.get("scenes", []) if isinstance(data, dict) else data
    scenes = [{"narration": clean(s["narration"]), "keywords": clean(s["keywords"])}
              for s in items if isinstance(s, dict) and clean(s.get("narration", "")) and clean(s.get("keywords", ""))]
    if not scenes:
        sys.exit("LLM ไม่ส่งฉากที่ใช้ได้กลับมา ลองรันใหม่")
    return scenes


def make_script(topic, kind, lang, duration, source):
    if duration <= 120:
        return write_scenes(topic, kind, lang, duration, source, "")
    # คลิปยาว: วางโครงบทก่อน แล้วเขียนทีละบท โดยส่งโครงทั้งหมด + ประโยคท้ายบทก่อนหน้าไปด้วยเพื่อไม่ให้เนื้อหาซ้ำ/หลุดเรื่อง
    n = -(-duration // CHAPTER)
    data = ask_gemini(
        f"Plan a {duration}-second {kind} video about: {topic}\n"
        f'Split it into {n} chapters in order. Return JSON only: {{"chapters":[{{"title":"...","summary":"one sentence"}}]}}'
    )
    plan = [c for c in (data.get("chapters", []) if isinstance(data, dict) else data)
            if isinstance(c, dict) and clean(c.get("title", ""))]
    if not plan:
        sys.exit("LLM ไม่ส่งโครงบทที่ใช้ได้กลับมา ลองรันใหม่")
    outline = "\n".join(f"{i + 1}. {clean(c['title'])}: {clean(c.get('summary', ''))}" for i, c in enumerate(plan))
    scenes, prev = [], ""
    for i, c in enumerate(plan):
        print(f"เขียนบท {i + 1}/{len(plan)}: {clean(c['title'])}")
        role = "Open with a hook. " if i == 0 else ""
        role += "End with a conclusion. " if i == len(plan) - 1 else ""
        ctx = (f"This is chapter {i + 1} of {len(plan)}: \"{clean(c['title'])}\". Full outline:\n{outline}\n"
               f"{role}Do not repeat other chapters. "
               + (f"The previous chapter ended with: {prev}\n" if prev else ""))
        part = write_scenes(topic, kind, lang, max(30, duration // len(plan)), source, ctx)
        scenes += part
        prev = part[-1]["narration"]
    return scenes


# ---------- 2) เสียง ----------
async def _tts(text, voice, path):
    import edge_tts

    await edge_tts.Communicate(text, voice).save(str(path))


def tts(text, voice, path):
    last = "ไฟล์เสียงว่าง"
    for _ in range(3):  # edge-tts เป็นบริการไม่เป็นทางการ ล้มเป็นครั้งคราวได้
        try:
            asyncio.run(_tts(text, voice, path))
            if Path(path).exists() and Path(path).stat().st_size > 0:
                return
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(2)
    sys.exit(f"สร้างเสียงไม่สำเร็จ ({last})\nลอง pip install -U edge-tts หรือรันใหม่ด้วย --resume")


def audio_seconds(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return float(out)


# ---------- 3) ฟุตเทจ (Pixabay) ----------
def search_videos(q, cache):
    """Pixabay ขอให้แคชผลค้นหา 24 ชม. จึงเก็บเป็นไฟล์ใน cache/"""
    f = cache / f"q_{hashlib.md5(q.encode()).hexdigest()}.json"
    try:
        if f.exists() and time.time() - f.stat().st_mtime < 86400:
            return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        pass  # ไฟล์แคชเสีย -> ค้นใหม่
    for attempt in range(2):
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": need("PIXABAY_API_KEY"), "q": q[:100], "per_page": 30, "safesearch": "true"},
            headers=UA, timeout=30,
        )
        if r.status_code == 429 and attempt == 0:  # Pixabay จำกัด ~100 คำขอ/นาที
            print("Pixabay จำกัดความถี่ รอ 60 วินาที...")
            time.sleep(60)
            continue
        if r.status_code != 200:
            sys.exit(f"Pixabay error {r.status_code}: {r.text[:200]}")
        hits = r.json().get("hits", [])
        f.write_text(json.dumps(hits), encoding="utf-8")
        return hits
    return []


def pick_file(videos, size):
    """เลือกไฟล์ที่เล็กที่สุดที่ด้านสั้นไม่น้อยกว่าด้านสั้นของวิดีโอปลายทาง (1080p ก็พอ ไม่โหลด 4K) ไม่งั้นเอาอันที่ใหญ่สุด"""
    files = [v for v in videos.values() if v.get("url") and v.get("width") and v.get("height")]
    if not files:
        return None
    short = lambda v: min(v["width"], v["height"])
    ok = [v for v in files if short(v) >= min(size)]
    return min(ok, key=lambda v: v["width"] * v["height"]) if ok else max(files, key=short)


def is_portrait(hit):
    for v in hit.get("videos", {}).values():
        if v.get("width") and v.get("height"):
            return v["height"] > v["width"]
    return False


def download(url, path):
    tmp = path.with_suffix(".part")
    last = None
    for _ in range(3):
        try:
            with requests.get(url, stream=True, headers=UA, timeout=60) as d:
                d.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk_ in d.iter_content(1 << 20):
                        fh.write(chunk_)
            tmp.replace(path)  # เปลี่ยนชื่อหลังโหลดครบเท่านั้น ไฟล์ครึ่งๆ กลางๆ จะไม่ถูกเอาไปใช้
            return
        except requests.RequestException as e:
            last = e
            time.sleep(2)
    sys.exit(f"ดาวน์โหลดฟุตเทจไม่สำเร็จ: {last}")


# shortcut: เลือกคลิปที่ถูกใช้น้อยที่สุด (ให้แนวตรงสัดส่วนก่อน) ไม่ได้จัดอันดับความตรงเรื่อง,
# อัปเกรดเป็น CLIP rerank เมื่อภาพไม่ตรงบ่อย
def get_footage(keywords, size, used, cache):
    cache.mkdir(parents=True, exist_ok=True)
    portrait = size[1] > size[0]
    kw = keywords.strip()
    queries = ([kw] if kw and kw.isascii() else []) + ["abstract background"]
    best = None
    for q in queries:
        hits = sorted(search_videos(q, cache), key=lambda h: is_portrait(h) != portrait)  # sort เสถียร: แนวตรงมาก่อน
        for h in hits:
            f = pick_file(h.get("videos", {}), size)
            if f and (best is None or used[h["id"]] < best[0]):
                best = (used[h["id"]], h, f)
        if best and best[0] == 0:
            break  # เจอคลิปที่ยังไม่เคยใช้แล้ว ไม่ต้องค้นคำสำรอง
    if not best:
        sys.exit(f"หาฟุตเทจไม่เจอสำหรับ '{keywords}'")
    _, h, f = best
    path = cache / f"{h['id']}_{f['width']}.mp4"
    if not path.exists():
        download(f["url"], path)
    used[h["id"]] += 1
    return path


# ---------- 4) ซับไตเติล ----------
def sub_style(size):
    """(ขนาดฟอนต์, จำนวนตัวอักษรสูงสุดต่อบรรทัด) ให้พอดีความกว้างจอ เผื่อสระ/วรรณยุกต์ไว้"""
    W, H = size
    fs = int(min(W, H) / 11)
    return fs, max(8, int((W - 120) / (fs * 0.42)))


def chunk(text, lang, max_chars=28):
    """ตัดข้อความเป็นบรรทัดซับ ไม่ตัดกลางคำ (ไทยใช้ pythainlp)"""
    if lang == "th":
        from pythainlp.tokenize import word_tokenize

        tokens = word_tokenize(text.strip(), engine="newmm", keep_whitespace=True)
    else:
        tokens = [w + " " for w in text.split()]
    lines, cur = [], ""
    for t in tokens:
        if cur.strip() and len((cur + t).strip()) > max_chars:
            lines.append(cur.strip())
            cur = t.lstrip()
        else:
            cur += t
    if cur.strip():
        lines.append(cur.strip())
    return lines


def ass_time(t):
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


# shortcut: เวลาซับแบ่งตามสัดส่วนจำนวนตัวอักษร ไม่ใช่ timestamp จริงรายคำ, อัปเกรดเป็น Whisper เมื่อซับเหลื่อมเสียง
def write_ass(lines, seconds, size, path):
    W, H = size
    total = sum(len(l) for l in lines) or 1
    t, events = 0.0, []
    for l in lines:
        end = t + seconds * len(l) / total
        safe = l.replace("{", "(").replace("}", ")")
        events.append(f"Dialogue: 0,{ass_time(t)},{ass_time(end)},D,,0,0,0,,{safe}")
        t = end
    head = (
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding\n"
        f"Style: D,{FONT},{sub_style(size)[0]},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        f"1,0,0,0,100,100,0,0,1,4,1,2,60,60,{int(H * 0.12)},1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    Path(path).write_text(head + "\n".join(events) + "\n", encoding="utf-8")


def ensure_font(workdir):
    """ใส่ฟอนต์ไทยไว้ข้างไฟล์ซับ (fontsdir=fonts) เพื่อไม่ต้องพึ่งฟอนต์ที่ติดตั้งในเครื่อง"""
    f = BASE / "fonts" / FONT_FILE
    if not f.exists():
        try:
            f.parent.mkdir(exist_ok=True)
            r = requests.get(FONT_URL, headers=UA, timeout=60)
            r.raise_for_status()
            f.write_bytes(r.content)
        except Exception as e:
            print(f"โหลดฟอนต์ {FONT} ไม่ได้ ({e}) จะใช้ฟอนต์ในเครื่องแทน (ถ้าไม่มีฟอนต์ไทย ซับจะเป็นกล่องสี่เหลี่ยม)")
            return
    (workdir / "fonts").mkdir(exist_ok=True)
    shutil.copy(f, workdir / "fonts" / FONT_FILE)


# ---------- 5) ตัดต่อ ----------
def run(cmd, cwd=None):
    try:
        subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)
    except FileNotFoundError:
        sys.exit(f"ไม่พบโปรแกรม {cmd[0]} ในเครื่อง ติดตั้ง ffmpeg แล้วเปิดเทอร์มินัลใหม่")
    except subprocess.CalledProcessError as e:
        sys.exit(f"{cmd[0]} ล้มเหลว:\n{e.stderr.decode(errors='replace')[-800:]}")


def render_scene(footage, voice, ass_name, seconds, size, out_name, workdir):
    W, H = size
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
          f"fps=30,subtitles={ass_name}:fontsdir=fonts,format=yuv420p")
    part = out_name.replace(".mp4", ".part.mp4")  # เขียนเป็นไฟล์ชั่วคราวก่อน ถูกตัดกลางคันจะไม่เหลือฉากเสีย
    run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(Path(footage).resolve()), "-i", voice,
         "-t", f"{seconds:.3f}", "-vf", vf, "-af", "apad", "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-c:a", "aac", "-ar", "44100", "-ac", "2", part], cwd=workdir)
    (Path(workdir) / part).replace(Path(workdir) / out_name)


def concat(names, out, workdir):
    (workdir / "list.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy",
         "-movflags", "+faststart", str(out)], cwd=workdir)


def job_dir(args, source):
    key = json.dumps([args.topic, args.type, args.lang, args.format, args.duration, source], ensure_ascii=False)
    return BASE / "work" / hashlib.md5(key.encode("utf-8")).hexdigest()[:10]


def build(args):
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"ไม่พบ {tool} ใน PATH ติดตั้ง ffmpeg (Windows: winget install Gyan.FFmpeg) แล้วเปิดเทอร์มินัลใหม่")
    need("GEMINI_API_KEY")
    need("PIXABAY_API_KEY")
    source = Path(args.source).read_text(encoding="utf-8")[:8000] if args.source else ""
    if args.type == "news" and not source.strip():
        sys.exit("--type news ต้องใส่ --source (ไฟล์ข้อความข่าว) ไม่งั้น AI จะแต่งข้อเท็จจริงเอง")
    args.duration = max(10, int(args.duration))
    resume = getattr(args, "resume", False)
    size = SIZES[args.format]
    out = Path(args.out).resolve()
    work, cache, used = job_dir(args, source), BASE / "cache", Counter()
    if work.exists() and not resume:
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    script_file = work / "script.json"
    if resume and script_file.exists():
        print("ทำต่อจากงานเดิม ใช้สคริปต์เดิม")
        scenes = json.loads(script_file.read_text(encoding="utf-8"))
    else:
        print("เขียนสคริปต์...")
        scenes = make_script(args.topic, args.type, args.lang, args.duration, source)
        script_file.write_text(json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
    ensure_font(work)

    names = []
    for i, s in enumerate(scenes):
        name = f"s{i:03d}"
        names.append(f"{name}.mp4")
        if (work / f"{name}.mp4").exists():
            print(f"ฉาก {i + 1}/{len(scenes)}: ทำเสร็จแล้ว ข้าม")
            continue
        print(f"ฉาก {i + 1}/{len(scenes)}: {s['keywords']}")
        voice = work / f"{name}.mp3"
        tts(s["narration"], VOICES[args.lang], voice)
        secs = audio_seconds(voice) + PAUSE
        footage = get_footage(s["keywords"], size, used, cache)
        write_ass(chunk(s["narration"], args.lang, sub_style(size)[1]), secs, size, work / f"{name}.ass")
        render_scene(footage, voice.name, f"{name}.ass", secs, size, f"{name}.mp4", work)
    print("ต่อทุกฉากเข้าด้วยกัน...")
    concat(names, out, work)
    shutil.rmtree(work, ignore_errors=True)  # สำเร็จแล้วลบไฟล์ชั่วคราว (ถ้าล้มกลางทางจะเหลือไว้ให้ --resume)
    print(f"เสร็จ: {out}")


# ---------- self-check ----------
def selftest():
    global ask_gemini
    assert ass_time(3661.5) == "1:01:01.50" and ass_time(0.004) == "0:00:00.00"
    th = "แมวชอบนอนในกล่องเพราะมันรู้สึกปลอดภัยและอบอุ่น"
    lines = chunk(th, "th", 12)
    assert len(lines) > 1 and "".join(lines).replace(" ", "") == th
    en = "Cats love boxes because they feel safe and warm"
    lines = chunk(en, "en", 15)
    assert " ".join(lines) == en and all(len(l) <= 15 for l in lines)
    assert sub_style(SIZES["short"]) == (98, 23) and sub_style(SIZES["long"]) == (98, 43)
    assert clean("**สวัสดี**\n\n  โลก C# `x`") == "สวัสดี โลก C# x"

    vids = {"large": {"url": "u4k", "width": 3840, "height": 2160}, "medium": {"url": "u1080", "width": 1920, "height": 1080},
            "small": {"url": "u720", "width": 1280, "height": 720}, "tiny": {"url": "", "width": 0, "height": 0}}
    assert pick_file(vids, (1080, 1920))["url"] == "u1080"   # แนวตั้ง: 1080p ยังเต็มกรอบพอ ไม่ต้องโหลด 4K
    assert pick_file(vids, (1920, 1080))["url"] == "u1080"
    assert pick_file({"small": vids["small"]}, (1920, 1080))["url"] == "u720"   # มีแค่ 720p ก็ใช้เท่าที่มี
    assert pick_file({"tiny": {"url": "", "width": 0, "height": 0}}, (1080, 1920)) is None
    assert is_portrait({"videos": {"a": {"width": 720, "height": 1280}}}) and not is_portrait({"videos": {}})

    ok = {"candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": '```json\n{"a": 1}\n```'}]}}]}
    assert parse_reply(ok) == {"a": 1}
    try:
        parse_reply({"candidates": []})
        raise AssertionError("ควรโยน error")
    except (KeyError, IndexError):
        pass

    real_get = requests.get

    class R:
        status_code = 200

        def json(self):
            g = ["generateContent"]
            return {"models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": g},
                {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": g},
                {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": g},
                {"name": "models/gemini-3.9-flash-lite-preview", "supportedGenerationMethods": g},
                {"name": "models/gemini-4.0-flash-image", "supportedGenerationMethods": g},
                {"name": "models/gemini-4.0-flash-lite", "supportedGenerationMethods": ["embedContent"]},
                {"name": "models/text-embedding-9", "supportedGenerationMethods": g}]}

    os.environ.setdefault("GEMINI_API_KEY", "test")
    requests.get = lambda *a, **k: R()
    try:
        assert discover_models() == ["gemini-3.5-flash-lite", "gemini-3.9-flash-lite-preview", "gemini-3.8-flash", "gemini-2.5-flash"]
        # lite ก่อน, เสถียรก่อน preview, ใหม่ก่อนเก่า, ตัด image/embedding/ตัวที่ generateContent ไม่ได้
    finally:
        requests.get = real_get

    # คลิปยาว: ต้องได้ฉากครบทุกบทตามลำดับ และบทที่ 2 ต้องเห็นประโยคท้ายของบทที่ 1
    real, prompts, k = ask_gemini, [], [0]

    def fake(prompt):
        prompts.append(prompt)
        if '"chapters"' in prompt:
            return {"chapters": [{"title": f"c{i}", "summary": "s"} for i in range(3)]}
        k[0] += 1
        return {"scenes": [{"narration": f"line{k[0]}-{j}", "keywords": "k"} for j in range(3)]}

    ask_gemini = fake
    try:
        sc = make_script("t", "story", "en", 270, "")
    finally:
        ask_gemini = real
    assert [x["narration"] for x in sc][:2] == ["line1-0", "line1-1"] and len(sc) == 9
    assert "line1-2" in prompts[2] and "line1-2" not in prompts[1]
    print("selftest ผ่าน")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")  # กันคอนโซล Windows พังตอน print ภาษาไทย
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("topic", nargs="?")
    ap.add_argument("--type", choices=STYLES, default="story")
    ap.add_argument("--lang", choices=VOICES, default="th")
    ap.add_argument("--format", choices=SIZES, default="short", help="short=9:16, long=16:9")
    ap.add_argument("--duration", type=int, default=45, help="วินาทีโดยประมาณ")
    ap.add_argument("--source", help="ไฟล์ข้อความต้นทาง (บังคับสำหรับ news)")
    ap.add_argument("--out", default="out.mp4")
    ap.add_argument("--resume", action="store_true", help="ทำต่อจากงานที่ค้าง (ต้องตั้งค่าเหมือนครั้งก่อนทุกอย่าง)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
    elif a.topic:
        build(a)
    else:
        ap.print_help()
