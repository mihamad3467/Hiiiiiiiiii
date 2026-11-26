import os, base64, asyncio, time, logging
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse
from google.genai import types
import main as B  # reuses brain, tools, memory

TOKEN = os.environ["API_TOKEN"]
NTFY = os.environ.get("NTFY_TOPIC")  # secret topic name, subscribe in the ntfy iOS app
app = FastAPI()


def auth(req: Request):
    if req.headers.get("x-token") != TOKEN:
        raise HTTPException(401, "bad token")


@app.post("/chat")
async def chat(req: Request):
    auth(req)
    b = await req.json()
    text = b.get("text", "")
    parts = [types.Part.from_text(text=text)] if text else []
    if b.get("file_b64"):
        parts.append(types.Part.from_bytes(
            data=base64.b64decode(b["file_b64"]), mime_type=b.get("mime", "image/jpeg")))
        if not text:
            parts.insert(0, types.Part.from_text(text="حلل المرفق ونفذ المطلوب."))
    if not parts:
        raise HTTPException(400, "empty")
    acts: list = []

    def job():
        B.ACTIONS.set(acts)  # iphone() tool appends here
        return B.run(parts, text)

    try:
        reply = await asyncio.to_thread(job)
    except Exception as e:
        reply = f"خطأ: {e}"
    imgs = []
    while B.PENDING_IMAGES:
        imgs.append(base64.b64encode(B.PENDING_IMAGES.pop(0)).decode())
    return {"reply": reply, "actions": acts, "images": imgs}


async def notify(title: str, text: str):
    if not NTFY:
        return
    async with httpx.AsyncClient() as c:
        await c.post(f"https://ntfy.sh/{NTFY}", content=text.encode("utf-8"),
                     headers={"Title": title.encode("utf-8"), "Priority": "high", "Tags": "alarm_clock"},
                     timeout=20)


async def ticker():
    while True:
        try:
            d = B.load(); t = time.time()
            due = [r for r in d["rem"] if r["ts"] <= t]
            if due:
                d["rem"] = [r for r in d["rem"] if r["ts"] > t]
                B.save(d)
                for r in due:
                    await notify("⏰ تذكير", r["text"])
        except Exception:
            logging.exception("ticker")
        await asyncio.sleep(20)


@app.on_event("startup")
async def startup():
    asyncio.create_task(ticker())


@app.get("/", response_class=HTMLResponse)
async def ui():
    return PAGE


PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="AI">
<meta name="theme-color" content="#0b0b0f"><title>AI</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:#0b0b0f;color:#eee;font:16px -apple-system,system-ui;height:100dvh;display:flex;flex-direction:column;padding-top:env(safe-area-inset-top)}
#log{flex:1;overflow-y:auto;padding:12px}
.m{max-width:88%;margin:6px 0;padding:10px 12px;border-radius:14px;white-space:pre-wrap;word-break:break-word}
.u{background:#2b5cff;margin-inline-start:auto}.a{background:#1c1c24}
img{max-width:100%;border-radius:10px;margin-top:6px}
.act{display:inline-block;margin:6px 4px 0 0;padding:6px 10px;background:#33334a;border-radius:10px;color:#9cf;text-decoration:none}
form{display:flex;gap:8px;padding:10px;padding-bottom:calc(10px + env(safe-area-inset-bottom));background:#111118}
input{flex:1;font-size:16px;padding:12px;border-radius:12px;border:0;background:#1c1c24;color:#eee}
button{border:0;border-radius:12px;padding:0 16px;background:#2b5cff;color:#fff;font-size:16px}
</style></head><body><div id="log"></div>
<form id="f"><input id="t" placeholder="اكتب أو اضغط المايك في الكيبورد" autocomplete="off"><button>إرسال</button></form>
<script>
const log=document.getElementById('log'),t=document.getElementById('t');
let tok=localStorage.getItem('tok');if(!tok){tok=prompt('Token');localStorage.setItem('tok',tok)}
function add(c,h){const d=document.createElement('div');d.className='m '+c;d.textContent=h;log.appendChild(d);log.scrollTop=1e9;return d}
function link(a){const x=a.action,r=a.arg||'';
 if(x=='call')return 'tel:'+r.replace(/\\s/g,'');
 if(x=='sms'){const p=r.split('|');return 'sms:'+p[0]+'&body='+encodeURIComponent(p[1]||'')}
 if(x=='open_url')return r;
 if(x=='open_app'||x=='alarm'||x=='timer'||x=='flashlight'||x=='volume'||x=='brightness'||x=='focus'||x=='note'||x=='custom'||x=='delete_last_photo')
  return 'shortcuts://run-shortcut?name=AI&input=text&text='+encodeURIComponent(JSON.stringify(a));
 return null}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const q=t.value.trim();if(!q)return;t.value='';
 add('u',q);const w=add('a','...');
 try{const r=await fetch('/chat',{method:'POST',headers:{'x-token':tok,'content-type':'application/json'},body:JSON.stringify({text:q})});
  if(r.status==401){localStorage.removeItem('tok');w.textContent='Token غلط، حدّث الصفحة';return}
  const j=await r.json();w.textContent=j.reply;
  (j.images||[]).forEach(b=>{const i=document.createElement('img');i.src='data:image/png;base64,'+b;w.appendChild(i)});
  (j.actions||[]).forEach(a=>{const h=link(a);if(!h)return;const l=document.createElement('a');l.className='act';l.href=h;l.textContent='▶ '+a.action+' '+(a.arg||'');w.appendChild(document.createElement('br'));w.appendChild(l)})
 }catch(err){w.textContent='خطأ: '+err}};
</script></body></html>"""
