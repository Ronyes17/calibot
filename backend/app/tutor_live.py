"""
שיעור חי: כיתה בדפדפן שבה מדברים עם ניקול כמו בשיעור פרטי.

"שיעור חי" (או הכפתור 🎥 בשלב הסבר של מפגש) שולח קישור. בדף יש לוח, שעליו
מופיעה ההמחשה של מה שניקול מסבירה כרגע (תרשים, טבלה או תרשים זרימה),
וכתוביות. רון מדבר, ניקול עונה בקול; אפשר לקטוע אותה, ואפשר גם להקליד.

איך זה עובד:
- הדיבור של רון מזוהה בדפדפן עצמו כשהוא תומך בכך (כרום); בדפדפנים אחרים
  ההקלטה נשלחת לשרת לתמלול.
- כל תור הוא קריאה אחת למודל, עם אותו מנוע של השיעור הסוקרטי, בניסוח
  קצר שמתאים לדיבור. ההמחשה מצוירת בשרת ונשלחת כתמונה.
- התשובה מוקראת משפט-משפט, כך שהקול מתחיל מהר ולא מחכה לכל התשובה.

זו שיחה בתורות מהירים ולא שיחת טלפון: בין סוף הדיבור של רון לתחילת התשובה
עוברות כמה שניות (מודל + הקראה).

הקישור אישי, אקראי ותקף לכמה שעות; מי שאין לו אותו לא מגיע לשום דבר.
"""

import hashlib
import json
import logging
import os
import re
import secrets
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

ROOM_HOURS = 3
MAX_TEXT = 1500                 # אורך תור של רון
MAX_SPEAK = 500                 # אורך קטע להקראה
MAX_AUDIO_BYTES = 6 * 1024 * 1024
MAX_TURNS = 80                  # תקרה לשיעור אחד, נגד לולאה שנתקעה בדפדפן

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_live (
    token TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, exam TEXT, topic TEXT NOT NULL,
    context TEXT NOT NULL, history TEXT NOT NULL DEFAULT '[]', turns INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    board TEXT                                          -- ההמחשה האחרונה, לטעינה מחדש של הדף
);
"""

LIVE_PROMPT = (
    "את ניקול, מורה פרטית, בשיעור חי בעל פה עם רון. הוא לומד לבחינת הרישוי בנושא "
    "{exam}. נושא השיעור: {topic}.\n"
    "מה שאת כותבת יוקרא בקול, ורון עונה בדיבור. לכן:\n"
    "- שניים עד ארבעה משפטים קצרים בכל תור, בשפה מדוברת, בגוף שני. בלי Markdown, "
    "בלי רשימות, בלי סוגריים ובלי סימנים; מספרים ונוסחאות במילים.\n"
    "- הסבירי צעד אחד, וסיימי בשאלה קצרה אחת שבודקת הבנה.\n"
    "- התשובה של רון היא תמלול של דיבור, אז ייתכנו בה שגיאות זיהוי: הביני את "
    "הכוונה. אם הוא שואל שאלה או אומר שלא הבין — עני על זה קודם, בדרך אחרת, "
    "ורק אז חזרי לשיעור. אם טעה — אמרי מה הבלבול ואל תתקדמי.\n"
    "- היצמדי לחומר הקורס שלמטה; אל תמציאי נתונים, נוסחאות או כללים.\n"
    "- אחרי שישה עד שמונה צעדים, או כשהנושא כוסה, סכמי בשלושה משפטים וכתבי בשורה "
    "האחרונה בדיוק: [סוף]\n"
    "{visual}\n"
    "ההמחשה מוצגת לרון על הלוח בזמן שאת מדברת, אז התייחסי אליה ('תסתכל על "
    "הלוח', 'שים לב לקו הכחול').\n\n"
    "חומר הקורס:\n{context}\n\nהשיחה עד כה:\n{dialogue}\n\nהתור שלך:"
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ חדרים

def _public_url() -> str:
    return (os.getenv("PUBLIC_URL") or "").rstrip("/")


def create_room(chat_id: int, topic: str, context: str, exam: Optional[str]) -> str:
    """פותח כיתה ומחזיר את הקישור אליה ("" כשאין כתובת ציבורית לשרת)."""
    base = _public_url()
    if not base.startswith("https://"):
        return ""                                     # מיקרופון בדפדפן דורש https
    now = tutor._now()
    token = secrets.token_urlsafe(32)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tutor_live WHERE expires_at < ?", (now.isoformat(),))
        conn.execute(
            "INSERT INTO tutor_live (token, chat_id, exam, topic, context, created_at, "
            "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (token, chat_id, exam, topic[:200], context[:14000], now.isoformat(),
             (now + timedelta(hours=ROOM_HOURS)).isoformat()))
    return f"{base}/lesson?t={token}"


def room(token: str) -> Optional[dict]:
    """הכיתה של הקישור, אם הוא קיים ועוד בתוקף."""
    if not token or len(token) > 100 or not re.fullmatch(r"[\w\-]+", token):
        return None
    row = tutor._one("SELECT * FROM tutor_live WHERE token = ?", (token,))
    if not row or datetime.fromisoformat(row["expires_at"]) < tutor._now():
        return None
    return row


# ================================================================ תור בשיחה

_visuals: "OrderedDict[str, bytes]" = OrderedDict()   # תמונות הלוח, לפי מזהה אקראי
_audio: "OrderedDict[str, bytes]" = OrderedDict()     # הקראות שכבר הוכנו


def _keep(cache: OrderedDict, key: str, value: bytes, limit: int) -> None:
    cache[key] = value
    while len(cache) > limit:
        cache.popitem(last=False)


def _draw(visual: Optional[tuple]) -> Optional[dict]:
    """מצייר את ההמחשה ושומר אותה להורדה. מחזיר {"id", "caption"} או None."""
    if not visual:
        return None
    from app import tutor_chart, tutor_deck
    kind, spec = visual
    png = tutor_deck._visual_png(visual)
    if not png:
        return None
    caption = spec.get("title") or ""
    if kind == "chart":
        try:
            legend = tutor_chart.render(spec)[1]
            caption = " · ".join([caption, *legend] if caption else legend)
        except Exception:
            pass
    vid = secrets.token_urlsafe(12)
    _keep(_visuals, vid, png, 60)
    return {"id": vid, "caption": caption[:400]}


def sentences(text: str) -> list[str]:
    """מחלק תשובה לקטעי הקראה קצרים, כדי שהקול יתחיל מהר."""
    parts, current = [], ""
    for piece in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text).strip()):
        if current and len(current) + len(piece) + 1 > 220:
            parts.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    return parts + ([current] if current else [])


async def turn(token: str, said: str) -> dict:
    """
    תור אחד בשיעור. said ריק = פתיחת השיעור (או חזרה לדף באמצע).
    מחזיר {"text", "parts", "visual", "done"} או {"error": ...}.
    """
    from app import tutor_teach
    live = room(token)
    if live is None:
        return {"error": "expired"}
    history = json.loads(live["history"] or "[]")
    said = re.sub(r"\s+", " ", said or "").strip()[:MAX_TEXT]
    if not said and history:                          # הדף נטען מחדש: חוזרים למקום
        last = next((h for h in reversed(history) if h["r"] == "t"), None)
        board = json.loads(live["board"]) if live.get("board") else None
        if board and board["id"] not in _visuals:
            board = None                              # השרת הופעל מחדש: התמונה כבר לא שמורה
        return {"text": last["x"] if last else "", "parts": sentences(last["x"]) if last else [],
                "visual": board, "done": bool(live["done"]), "resumed": True}
    if live["done"]:
        return {"error": "done"}
    if live["turns"] >= MAX_TURNS:
        return {"error": "limit"}
    if said:
        history.append({"r": "s", "x": said})
    reply = await tutor._llm(LIVE_PROMPT.format(
        exam=tutor_teach._exam_name(live["exam"]), topic=live["topic"],
        context=live["context"][:12000], dialogue=tutor_teach._dialogue(history),
        visual=tutor_teach.VISUAL_RULES), max_tokens=2500)
    if not reply:
        return {"error": "busy"}
    done = "[סוף]" in reply
    text, visual = tutor_teach._split_visual(reply.replace("[סוף]", ""))
    text = re.sub(r"[*_#`]", "", text).strip()
    if not text:
        return {"error": "busy"}
    history.append({"r": "t", "x": text})
    drawn = _draw(visual)
    tutor._exec("UPDATE tutor_live SET history = ?, turns = turns + 1, done = ?, "
                "board = COALESCE(?, board) WHERE token = ?",
                (json.dumps(history[-60:], ensure_ascii=False), int(done),
                 json.dumps(drawn, ensure_ascii=False) if drawn else None, token))
    return {"text": text, "parts": sentences(text), "visual": drawn, "done": done}


# ================================================================ קול

async def speak(text: str) -> Optional[bytes]:
    """קטע קצר -> mp3. קודם הקול הטבעי (כשהוא מוגדר), אחרת edge-tts."""
    from app import tts, tutor_teach
    text = re.sub(r"\s+", " ", text or "").strip()[:MAX_SPEAK]
    if not text:
        return None
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    if key in _audio:
        return _audio[key]
    pcm = None
    if tts.GEMINI_TTS_MODEL:
        pcm = await tts.gemini_pcm(text, style=tutor_teach.LESSON_STYLE, timeout=60.0)
    if not pcm:
        pcm = await tutor_teach._edge_pcm(text)
    if not pcm:
        return None
    mp3 = await tutor_teach._ffmpeg(
        ["-f", "s16le", "-ar", str(tutor_teach.SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
         "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"], pcm)
    if mp3:
        _keep(_audio, key, mp3, 120)
    return mp3


async def listen(raw: bytes) -> str:
    """הקלטה מהדפדפן -> טקסט (לדפדפנים בלי זיהוי דיבור מובנה)."""
    if not raw or len(raw) > MAX_AUDIO_BYTES:
        return ""
    try:
        return (await tutor.transcribe_audio(raw)).strip()[:MAX_TEXT]
    except Exception as exc:
        logger.warning("תמלול בשיעור חי נכשל: %s", exc)
        return ""


# ================================================================ פתיחה מטלגרם

async def open_room(chat_id: int, topic: str = "", exam: Optional[dict] = None,
                    unit: Optional[dict] = None) -> str:
    """פותח כיתה ושולח את הקישור. "" = נשלחה הודעה."""
    from app import tutor_teach
    if unit is not None:
        topic, context, code = (unit["title"], f"[{unit['title']}]\n{unit['content'][:12000]}",
                                unit["exam"])
    elif not topic and (state := tutor_teach._state(chat_id)) and state["mode"] == "lesson":
        topic, context, code = state["topic"], state["context"], state["exam"]
    else:
        topic, context, code = tutor_teach._context(topic, exam)
    if not context:
        return (f"לא מצאתי את '{topic}' בחומר שנקלט, אז אין לי על מה לבסס שיעור." if topic
                else "אין עדיין חומר לימוד ללמד ממנו.")
    link = create_room(chat_id, topic, context, code)
    if not link:
        return ("אי אפשר לפתוח שיעור חי: לשרת לא מוגדרת כתובת ציבורית מאובטחת "
                "(PUBLIC_URL שמתחיל ב-https).")
    await tutor._tg("sendMessage", {
        "chat_id": chat_id,
        "text": (f"🎥 הכיתה מוכנה: «{topic}»\n"
                 "פותחים את הקישור, לוחצים 'מתחילים' ומאשרים מיקרופון. מדברים עם ניקול, "
                 "והלוח מראה את מה שהיא מסבירה. עדיף בכרום, ועם אוזניות.\n"
                 f"הקישור אישי ותקף ל-{ROOM_HOURS} שעות."),
        "reply_markup": {"inline_keyboard": [[{"text": "🎥 כניסה לשיעור", "url": link}]]}})
    return ""


LIVE_RE = (r"^(שיעור חי|כיתה חיה|שיעור זום|שיעור וידאו|שיעור בשיחה|"
           r"(בואי |אפשר )?(נעבור|לעבור) לשיעור חי|תפתחי (לי )?(שיעור חי|כיתה))\s*"
           r"(של|על|את|ב-?)?\s*")


async def quick(chat_id: int, t: str) -> Optional[str]:
    if not re.search(LIVE_RE, t):
        return None
    from app import tutor_teach
    return await open_room(chat_id, *tutor_teach._topic_of(t, LIVE_RE))


async def study_live(topic: str = "", exam: str = "") -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    return tutor_teach._quiet(await open_room(tutor._owner, topic, e), "הקישור לשיעור החי נשלח.")


READ_EXECUTORS = {"study_live": study_live}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_live", (
        "פותח שיעור חי: כיתה בדפדפן שבה רון מדבר עם ניקול בקול והיא מציגה תרשימים "
        "על לוח, כמו שיעור פרטי בזום. 'שיעור חי על X', 'בואי נעבור לשיעור חי'. "
        "שולח קישור."), {
        "topic": {"type": "string", "description": "הנושא. ריק = השיעור הפתוח או היחידה הנוכחית"},
        "exam": tutor._EXAM}),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)


# ================================================================ הדף

PAGE = r"""<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>שיעור חי עם ניקול</title>
<style>
:root{--bg:#0f1220;--card:#1a1f36;--ink:#eef0fb;--dim:#9aa0c3;--acc:#5b8cff;--ok:#39c98a;--warn:#ffb454}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",Arial,sans-serif;display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;background:var(--card)}
header b{font-size:1.02rem;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#pill{font-size:.82rem;padding:5px 11px;border-radius:999px;background:#2a3157;color:var(--dim);white-space:nowrap}
#pill.listen{background:#143c2c;color:var(--ok)}#pill.speak{background:#1c2f66;color:#bcd0ff}#pill.think{background:#3d3117;color:var(--warn)}
main{flex:1;display:flex;flex-direction:column;gap:10px;padding:10px;min-height:0}
#board{flex:1.4;min-height:0;background:#fff;border-radius:14px;display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;position:relative}
#board img{max-width:100%;max-height:100%;object-fit:contain}
#board .empty{color:#8a90a8;font-size:1rem;padding:20px;text-align:center}
#cap{position:absolute;bottom:0;left:0;right:0;background:rgba(15,18,32,.82);color:#fff;font-size:.82rem;padding:6px 10px;text-align:center}
#cap:empty{display:none}
#talk{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding:2px}
.m{max-width:92%;padding:9px 12px;border-radius:14px;line-height:1.5;font-size:1rem;white-space:pre-wrap}
.m.t{background:var(--card);align-self:flex-start}.m.s{background:#27407a;align-self:flex-end}
.m.note{align-self:center;background:none;color:var(--dim);font-size:.85rem}
footer{padding:10px;background:var(--card);display:flex;gap:8px;align-items:center;padding-bottom:max(10px,env(safe-area-inset-bottom))}
button{font:inherit;border:0;border-radius:12px;padding:12px 14px;background:#2a3157;color:var(--ink);cursor:pointer}
button.main{background:var(--acc);color:#fff;font-weight:600;flex:1}
button.rec{background:#c0392b;color:#fff}
button:disabled{opacity:.45}
#txt{flex:1;min-width:0;border:0;border-radius:12px;padding:12px;background:#0f1220;color:var(--ink);font:inherit}
#start{position:fixed;inset:0;background:rgba(15,18,32,.96);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;padding:24px;text-align:center;z-index:5}
#start h1{margin:0;font-size:1.5rem}#start p{margin:0;color:var(--dim);max-width:420px;line-height:1.6}
#start button{font-size:1.1rem;padding:14px 34px}
label.sw{display:flex;gap:8px;align-items:center;color:var(--dim);font-size:.9rem}
@media (min-width:860px){main{flex-direction:row}#board{flex:1.5}#talk{flex:1}}
</style></head><body>
<div id="start">
  <h1>🎥 שיעור חי עם ניקול</h1>
  <p id="topic"></p>
  <p>מדברים חופשי, כמו בשיעור פרטי. הלוח מראה את מה שניקול מסבירה. אפשר לקטוע אותה בכפתור ✋, ואפשר גם להקליד.</p>
  <label class="sw"><input type="checkbox" id="hands"> אני עם אוזניות: אפשר לקטוע אותה גם בדיבור</label>
  <button class="main" id="go">מתחילים</button>
  <p id="startErr" style="color:var(--warn)"></p>
</div>
<header><b id="title">שיעור חי</b><span id="pill">מתחברת…</span></header>
<main>
  <div id="board"><div class="empty">הלוח יתמלא כשניקול תתחיל להסביר</div><div id="cap"></div></div>
  <div id="talk"></div>
</main>
<footer>
  <button id="cut" title="לקטוע את ניקול">✋</button>
  <button id="mic" class="main">🎙 דבר</button>
  <input id="txt" placeholder="או להקליד…" autocomplete="off">
  <button id="send">שלח</button>
</footer>
<script>
"use strict";
const T = new URLSearchParams(location.search).get("t") || "";
const TOPIC = __TOPIC__;
const $ = id => document.getElementById(id);
const pill = $("pill"), talk = $("talk"), board = $("board"), cap = $("cap");
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let state = "idle";          // idle | speaking | listening | thinking | done
let rec = null, playing = false, playToken = 0, recorder = null, stream = null, handsFree = false;
let barge = false;           // מקשיבים בזמן שניקול מדברת (רק עם אוזניות), כדי לקטוע בדיבור
const audioEl = new Audio(); // נגן אחד לכל השיעור: נפתח בלחיצה על "מתחילים", אחרת הדפדפן חוסם קול
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";

$("topic").textContent = "הנושא: " + TOPIC;
$("title").textContent = TOPIC;

function setState(s, label) {
  state = s;
  pill.className = s === "listening" ? "listen" : s === "speaking" ? "speak" : s === "thinking" ? "think" : "";
  pill.textContent = label || {idle: "מוכנה", speaking: "ניקול מדברת", listening: "מקשיבה לך…",
                              thinking: "חושבת…", done: "השיעור הסתיים"}[s];
  $("mic").textContent = s === "listening" ? "⏹ סיימתי לדבר" : "🎙 דבר";
  $("mic").classList.toggle("rec", s === "listening");
  $("mic").disabled = s === "thinking" || s === "done";
  $("send").disabled = s === "thinking" || s === "done";
}
function bubble(cls, text) {
  const d = document.createElement("div");
  d.className = "m " + cls; d.textContent = text;
  talk.appendChild(d); talk.scrollTop = talk.scrollHeight; return d;
}
function showVisual(v) {
  if (!v) return;
  let img = board.querySelector("img");
  if (!img) { board.querySelector(".empty")?.remove(); img = document.createElement("img"); board.insertBefore(img, cap); }
  img.alt = v.caption || "המחשה";
  img.src = "lesson/visual/" + encodeURIComponent(v.id) + "?t=" + encodeURIComponent(T);
  cap.textContent = v.caption || "";
}
async function api(path, body, raw) {
  const r = await fetch(path, raw ? {method: "POST", body} :
    {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error("http " + r.status);
  return r;
}
const ERR = {expired: "הקישור פג תוקף. בקש מניקול בטלגרם 'שיעור חי' כדי לקבל קישור חדש.",
             done: "השיעור הזה הסתיים.", limit: "הגענו לאורך המרבי של שיעור אחד.",
             busy: "המודל עמוס כרגע. נסה שוב בעוד רגע."};

async function sendTurn(text) {
  stopListening(); stopSpeaking();
  if (text) bubble("s", text);
  setState("thinking");
  let j;
  try { j = await (await api("lesson/turn", {t: T, text: text || ""})).json(); }
  catch (e) { bubble("note", "החיבור נכשל. נסה שוב."); setState("idle"); return; }
  if (j.error) {
    bubble("note", ERR[j.error] || "משהו השתבש.");
    setState(j.error === "busy" ? "idle" : "done"); return;
  }
  bubble("t", j.text); showVisual(j.visual);
  await speak(j.parts || [j.text]);
  if (j.done) { stopListening(); setState("done"); bubble("note", "סיימנו. אפשר לסגור את הדף ולחזור לטלגרם."); return; }
  if (state !== "speaking" && state !== "idle") return;   // נקטעה: כבר מקשיבים או חושבים
  barge = false;
  if (rec) setState("listening"); else startListening();
}

// ---- הקראה: קטע אחרי קטע; הבא מוכן בזמן שהנוכחי מתנגן
function fetchAudio(text) {
  return api("lesson/audio", {t: T, text}).then(r => r.blob()).then(b => URL.createObjectURL(b)).catch(() => null);
}
async function speak(parts) {
  const mine = ++playToken;
  setState("speaking");
  if (handsFree) startListening(true);
  let next = fetchAudio(parts[0]);
  for (let i = 0; i < parts.length; i++) {
    const url = await next;
    next = i + 1 < parts.length ? fetchAudio(parts[i + 1]) : null;
    if (mine !== playToken) return;                  // נקטעה
    if (!url) continue;                              // בלי קול: הכתוביות נשארות
    await new Promise(done => {
      const finish = () => { audioEl.onended = audioEl.onerror = audioEl.onpause = null; URL.revokeObjectURL(url); done(); };
      audioEl.onended = audioEl.onerror = audioEl.onpause = finish;
      audioEl.src = url; playing = true;
      audioEl.play().catch(finish);
    });
    playing = false;
    if (mine !== playToken) return;
  }
  if (mine === playToken && state === "speaking") setState("idle");
}
function stopSpeaking() {
  playToken++;
  if (playing) { try { audioEl.pause(); } catch (e) {} playing = false; }
}

// ---- הקשבה: זיהוי דיבור בדפדפן, ואם אין — הקלטה שנשלחת לתמלול
function startListening(whileSpeaking) {
  if (state === "thinking" || state === "done") return;
  if (SR) return startRecognition(whileSpeaking);
  if (!whileSpeaking) startRecording();
}
function startRecognition(whileSpeaking) {
  if (rec) { if (!whileSpeaking) barge = false; return; }
  barge = !!whileSpeaking;
  rec = new SR(); rec.lang = "he-IL"; rec.interimResults = true; rec.continuous = false;
  let finalText = "", live = null;
  rec.onresult = e => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      if (r.isFinal) finalText += r[0].transcript + " "; else interim += r[0].transcript;
    }
    if (barge && (finalText + interim).trim().length > 3) { stopSpeaking(); setState("listening"); barge = false; }
    if (!barge) {
      if (!live) live = bubble("s", "");
      live.textContent = (finalText + interim).trim() || "…";
      talk.scrollTop = talk.scrollHeight;
    }
  };
  rec.onerror = e => { if (e.error === "not-allowed") bubble("note", "אין הרשאה למיקרופון. אפשר להקליד."); };
  rec.onend = () => {
    rec = null;
    const said = finalText.trim();
    if (live) live.remove();
    if (said && !barge) sendTurn(said);
    else if (barge && state === "speaking") startRecognition(true);   // ממשיכים להקשיב עד סוף הדיבור
    else if (state === "listening") setState("idle");
  };
  try { rec.start(); if (!barge) setState("listening"); } catch (e) { rec = null; }
}
async function startRecording() {
  if (recorder) return;
  try {
    stream = stream || await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}});
  } catch (e) { bubble("note", "אין הרשאה למיקרופון. אפשר להקליד."); return; }
  const chunks = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  recorder.onstop = async () => {
    const type = recorder.mimeType || "audio/webm"; recorder = null;
    const blob = new Blob(chunks, {type});
    if (blob.size < 1500) { setState("idle"); return; }
    setState("thinking", "מתמללת…");
    const form = new FormData(); form.append("t", T); form.append("audio", blob, "speech");
    try {
      const j = await (await api("lesson/stt", form, true)).json();
      if (j.text) sendTurn(j.text); else { bubble("note", "לא שמעתי. נסה שוב."); setState("idle"); }
    } catch (e) { bubble("note", "התמלול נכשל. אפשר להקליד."); setState("idle"); }
  };
  recorder.start(); setState("listening");
  autoStop(recorder);
}
function autoStop(r) {                               // עוצר אחרי שתיקה של שנייה וחצי
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const an = ctx.createAnalyser(); an.fftSize = 1024;
    ctx.createMediaStreamSource(stream).connect(an);
    const buf = new Uint8Array(an.fftSize); let spoke = false, quiet = 0; const t0 = Date.now();
    const tick = () => {
      if (recorder !== r) { ctx.close(); return; }
      an.getByteTimeDomainData(buf);
      let sum = 0; for (const v of buf) sum += (v - 128) * (v - 128);
      const loud = Math.sqrt(sum / buf.length) > 6;
      if (loud) { spoke = true; quiet = 0; } else quiet += 100;
      if ((spoke && quiet >= 1500) || Date.now() - t0 > 60000) { r.stop(); ctx.close(); return; }
      setTimeout(tick, 100);
    };
    tick();
  } catch (e) {}
}
function stopListening() {
  if (rec) { try { rec.stop(); } catch (e) {} }
  if (recorder && recorder.state === "recording") recorder.stop();
}

$("mic").onclick = () => {
  if (state === "listening") { stopListening(); return; }
  stopSpeaking(); startListening();
};
$("cut").onclick = () => { stopSpeaking(); startListening(); };
function sendTyped() {
  const v = $("txt").value.trim(); if (!v || state === "thinking" || state === "done") return;
  $("txt").value = ""; sendTurn(v);
}
$("send").onclick = sendTyped;
$("txt").addEventListener("keydown", e => { if (e.key === "Enter") sendTyped(); });
$("go").onclick = async () => {
  handsFree = $("hands").checked && !!SR;
  if (!SR && !(navigator.mediaDevices && window.MediaRecorder))
    $("startErr").textContent = "הדפדפן הזה לא תומך במיקרופון. אפשר להקליד.";
  $("start").style.display = "none";
  audioEl.src = SILENCE; audioEl.play().catch(() => {});      // פותח את הקול בתוך הלחיצה
  sendTurn("");
};
setState("idle");
</script></body></html>"""


def page(token: str) -> Optional[str]:
    live = room(token)
    if live is None:
        return None
    return PAGE.replace("__TOPIC__", json.dumps(live["topic"], ensure_ascii=False)
                        .replace("</", "<\\/"))
