import os, json, time, asyncio, threading, logging
from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
from google import genai
from google.genai import types
from telegram import Update
from telegram.ext import Application, MessageHandler, filters, ContextTypes

logging.basicConfig(level=logging.INFO)

OWNER = int(os.environ["OWNER_ID"])
MODEL = os.environ.get("MODEL", "gemini-2.5-flash")
PRO = os.environ.get("PRO_MODEL", "gemini-2.5-pro")
TZ = ZoneInfo(os.environ.get("TZ", "Asia/Riyadh"))
DATA = os.environ.get("DATA_DIR", "/data")  # Railway Volume mount path
PC_KEY = os.environ.get("PUSHCUT_KEY")
PC_NOTIF = os.environ.get("PUSHCUT_NOTIF", "ai")
PC_SHORTCUT = os.environ.get("PUSHCUT_SHORTCUT", "AI")
PC_AUTO = os.environ.get("PUSHCUT_AUTO") == "1"  # needs Pushcut Automation Server

os.makedirs(DATA, exist_ok=True)
DB = os.path.join(DATA, "mem.json")
LOCK = threading.Lock()
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
import contextvars
ACTIONS = contextvars.ContextVar("actions", default=None)  # set by server.py per request
PENDING_IMAGES: list = []
CHAT_ID = {"id": OWNER}


# ---------- storage ----------
def load():
    with LOCK:
        try:
            return json.load(open(DB, encoding="utf-8"))
        except Exception:
            return {"facts": [], "hist": [], "rem": [], "n": 0}


def save(d):
    with LOCK:
        json.dump(d, open(DB, "w", encoding="utf-8"), ensure_ascii=False)


def now():
    return datetime.now(TZ)


# ---------- tools (Gemini calls these itself) ----------
def remember(fact: str) -> str:
    """Save a durable fact/preference about the user to long-term memory."""
    d = load(); d["facts"].append(fact); save(d)
    return "saved"


def forget(keyword: str) -> str:
    """Delete saved facts containing keyword."""
    d = load(); b = len(d["facts"])
    d["facts"] = [f for f in d["facts"] if keyword not in f]
    save(d)
    return f"deleted {b - len(d['facts'])}"


def web_search(query: str) -> str:
    """Search the live web (Google) and return an answer with sources/links."""
    r = client.models.generate_content(
        model=MODEL, contents=query,
        config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]))
    out = r.text or ""
    try:
        ch = r.candidates[0].grounding_metadata.grounding_chunks or []
        out += "\n" + "\n".join(c.web.uri for c in ch[:5] if c.web)
    except Exception:
        pass
    return out


def deep_think(question: str) -> str:
    """Use the strongest model with deep reasoning for hard problems, math, code, planning."""
    r = client.models.generate_content(
        model=PRO, contents=question,
        config=types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_budget=8192)))
    return r.text or ""


def remind(text: str, when_iso: str) -> str:
    """Schedule a Telegram reminder. when_iso = local datetime like 2026-11-27T18:30:00."""
    t = datetime.fromisoformat(when_iso)
    if t.tzinfo is None:
        t = t.replace(tzinfo=TZ)
    d = load(); d["n"] += 1
    d["rem"].append({"id": d["n"], "text": text, "ts": t.timestamp()})
    save(d)
    return f"reminder {d['n']} set for {t.isoformat()}"


def list_reminders() -> str:
    """List pending reminders."""
    return json.dumps(load()["rem"], ensure_ascii=False)


def cancel_reminder(id: int) -> str:
    """Cancel a reminder by id."""
    d = load(); d["rem"] = [r for r in d["rem"] if r["id"] != id]; save(d)
    return "cancelled"


def iphone(action: str, arg: str = "") -> str:
    """Control the user's iPhone through the Shortcuts router. action is one of:
    call(arg=number or contact), sms(arg='number|text'), open_app(arg=name), open_url(arg=url),
    alarm(arg='HH:MM'), timer(arg=minutes), flashlight(arg=on/off), volume(arg=0-100),
    brightness(arg=0-100), focus(arg=on/off), note(arg=text), delete_last_photo, custom(arg=free text)."""
    acts = ACTIONS.get()
    if acts is not None:
        acts.append({"action": action, "arg": arg})
        return "queued: the phone executes it right now"
    if not PC_KEY:
        return "PUSHCUT_KEY not set"
    payload = json.dumps({"action": action, "arg": arg}, ensure_ascii=False)
    h = {"API-Key": PC_KEY}
    if PC_AUTO:
        r = httpx.post("https://api.pushcut.io/v1/execute",
                       params={"shortcut": PC_SHORTCUT, "input": payload}, headers=h, timeout=20)
    else:
        r = httpx.post(f"https://api.pushcut.io/v1/notifications/{PC_NOTIF}", headers=h, timeout=20,
                       json={"title": "AI", "text": f"{action} {arg}"[:100],
                             "input": payload,
                             "defaultAction": {"shortcut": PC_SHORTCUT, "input": payload}})
    return f"sent to iPhone: {r.status_code}"


def generate_image(prompt: str, aspect: str = "square") -> str:
    """Generate an image. aspect: square, portrait or landscape. Result is sent to the user automatically."""
    img = cf_image(prompt, aspect)
    PENDING_IMAGES.append(img)
    return "image generated and will be sent"


def cf_image(prompt: str, aspect: str) -> bytes:
    # >>> ضع هنا دالة Cloudflare اللي عندك الحين (FLUX) وترجع bytes <<<
    acc, tok = os.environ["CF_ACCOUNT_ID"], os.environ["CF_API_TOKEN"]
    w, h = {"square": (1024, 1024), "portrait": (768, 1024), "landscape": (1024, 768)}.get(aspect, (1024, 1024))
    r = httpx.post(
        f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/@cf/black-forest-labs/flux-1-schnell",
        headers={"Authorization": f"Bearer {tok}"}, json={"prompt": prompt, "steps": 6}, timeout=90)
    import base64
    return base64.b64decode(r.json()["result"]["image"])


TOOLS = [remember, forget, web_search, deep_think, remind, list_reminders,
         cancel_reminder, iphone, generate_image]


# ---------- brain ----------
def run(user_parts: list, user_text: str) -> str:
    d = load()
    try:
        base = open("prompt.txt", encoding="utf-8").read()
    except Exception:
        base = "أنت مساعد شخصي ذكي بالعربي."
    sys = (base + f"\n\nالوقت الآن: {now().strftime('%Y-%m-%d %H:%M %A')} ({TZ.key})"
           + "\nأنت وكيل: استخدم الأدوات مباشرة وبدون سؤال لما الطلب واضح. اسأل فقط قبل الحذف/الاتصال/الإرسال لو في غموض."
           + "\nاحفظ أي معلومة شخصية دائمة بأداة remember."
           + "\nمعلومات عن المستخدم:\n" + "\n".join("- " + f for f in d["facts"]))
    contents = [types.Content(role=h["role"], parts=[types.Part.from_text(text=h["text"])])
                for h in d["hist"][-24:]]
    contents.append(types.Content(role="user", parts=user_parts))
    r = client.models.generate_content(
        model=MODEL, contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=sys, tools=TOOLS,
            thinking_config=types.ThinkingConfig(thinking_budget=1024)))
    text = r.text or "تم."
    d = load()
    d["hist"] += [{"role": "user", "text": user_text or "[ملف]"}, {"role": "model", "text": text}]
    d["hist"] = d["hist"][-60:]
    save(d)
    return text


async def on_msg(u: Update, c: ContextTypes.DEFAULT_TYPE):
    m = u.message
    if not m or m.from_user.id != OWNER:
        return
    CHAT_ID["id"] = m.chat_id
    text = m.text or m.caption or ""
    parts = [types.Part.from_text(text=text)] if text else []
    f, mime = None, None
    if m.photo:
        f, mime = await m.photo[-1].get_file(), "image/jpeg"
    elif m.voice:
        f, mime = await m.voice.get_file(), "audio/ogg"
    elif m.audio:
        f, mime = await m.audio.get_file(), m.audio.mime_type or "audio/mpeg"
    elif m.video:
        f, mime = await m.video.get_file(), m.video.mime_type or "video/mp4"
    elif m.document:
        f, mime = await m.document.get_file(), m.document.mime_type or "application/octet-stream"
    if f:
        data = bytes(await f.download_as_bytearray())
        parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        if not text:
            parts.insert(0, types.Part.from_text(text="حلل/نفّذ حسب المحتوى المرسل."))
    if not parts:
        return
    await c.bot.send_chat_action(m.chat_id, "typing")
    try:
        reply = await asyncio.to_thread(run, parts, text)
    except Exception as e:
        reply = f"خطأ: {e}"
    while PENDING_IMAGES:
        await c.bot.send_photo(m.chat_id, PENDING_IMAGES.pop(0))
    for i in range(0, len(reply), 4000):
        await m.reply_text(reply[i:i + 4000])


async def ticker(app: Application):
    while True:
        try:
            d = load(); t = time.time()
            due = [r for r in d["rem"] if r["ts"] <= t]
            if due:
                d["rem"] = [r for r in d["rem"] if r["ts"] > t]
                save(d)
                for r in due:
                    await app.bot.send_message(CHAT_ID["id"], "⏰ " + r["text"])
        except Exception:
            logging.exception("ticker")
        await asyncio.sleep(20)


async def post_init(app: Application):
    asyncio.create_task(ticker(app))


def main():
    app = Application.builder().token(os.environ["BOT_TOKEN"]).post_init(post_init).build()
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_msg))
    app.run_polling()


if __name__ == "__main__":
    main()
