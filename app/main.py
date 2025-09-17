# app/main.py
import os, io, json, time, base64, hmac, hashlib, datetime as dt, secrets
from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import RedirectResponse, PlainTextResponse, JSONResponse
import requests

# --------- Config (from .env if present)
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
SENDER_EMAIL = os.getenv("SENDER_EMAIL", "")
SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY", "")
ZOOM_CLIENT_ID = os.getenv("ZOOM_CLIENT_ID", "")
ZOOM_CLIENT_SECRET = os.getenv("ZOOM_CLIENT_SECRET", "")
ZOOM_REDIRECT_URL = os.getenv("ZOOM_REDIRECT_URL", "")
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN", "")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "./out")
TOKENS_JSON = os.getenv("TOKENS_JSON", "./zoom_tokens.json")
os.makedirs(OUTPUT_DIR, exist_ok=True)

# --------- tiny token store (dev)
def save_zoom_tokens(tokens: dict):
    tokens = dict(tokens)
    tokens["saved_at"] = int(time.time())
    with open(TOKENS_JSON, "w", encoding="utf-8") as f:
        json.dump({"zoom": tokens}, f, indent=2)

def get_zoom_tokens():
    if not os.path.exists(TOKENS_JSON):
        return None
    with open(TOKENS_JSON, "r", encoding="utf-8") as f:
        return json.load(f).get("zoom")

def refresh_tokens_if_needed():
    tok = get_zoom_tokens()
    if not tok:
        return None
    if tok.get("expires_at", 0) - 60 > time.time():
        return tok
    data = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
    creds = f"{ZOOM_CLIENT_ID}:{ZOOM_CLIENT_SECRET}".encode()
    headers = {"Authorization": "Basic " + base64.b64encode(creds).decode()}
    r = requests.post("https://zoom.us/oauth/token", data=data, headers=headers)
    r.raise_for_status()
    newt = r.json()
    newt["expires_at"] = int(time.time()) + int(newt.get("expires_in", 3500))
    save_zoom_tokens(newt)
    return newt

# --------- OAuth helpers
def zoom_auth_url(state: str):
    return (
        "https://zoom.us/oauth/authorize"
        f"?response_type=code&client_id={ZOOM_CLIENT_ID}"
        f"&redirect_uri={ZOOM_REDIRECT_URL}"
        f"&state={state}"
    )

def exchange_code_for_tokens(code: str):
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": ZOOM_REDIRECT_URL,
    }
    creds = f"{ZOOM_CLIENT_ID}:{ZOOM_CLIENT_SECRET}".encode()
    headers = {"Authorization": "Basic " + base64.b64encode(creds).decode()}
    r = requests.post("https://zoom.us/oauth/token", data=data, headers=headers)
    r.raise_for_status()
    tokens = r.json()
    tokens["expires_at"] = int(time.time()) + int(tokens.get("expires_in", 3500))
    save_zoom_tokens(tokens)
    return tokens

# --------- Webhook verify
def verify_zoom_signature(raw_body: bytes, timestamp: str, signature: str) -> bool:
    base = f"v0:{timestamp}:{raw_body.decode('utf-8')}".encode("utf-8")
    digest = hmac.new(WEBHOOK_SECRET_TOKEN.encode("utf-8"), base, hashlib.sha256).hexdigest()
    expected = "v0=" + digest
    if abs(int(time.time()) - int(timestamp)) > 300:
        return False
    return hmac.compare_digest(expected, signature)

# --------- Pipeline
def fetch_zoom_audio(download_url: str) -> bytes:
    tokens = refresh_tokens_if_needed()
    if not tokens:
        raise RuntimeError("No Zoom OAuth tokens available. Visit /auth/zoom to connect.")
    url = f"{download_url}?access_token={tokens['access_token']}"
    r = requests.get(url)
    r.raise_for_status()
    return r.content

def transcribe_audio(audio_bytes: bytes) -> str:
    files = {"file": ("meeting.m4a", audio_bytes, "audio/m4a"), "model": (None, "whisper-1")}
    r = requests.post("https://api.openai.com/v1/audio/transcriptions",
                      headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
                      files=files)
    r.raise_for_status()
    return r.json()["text"]

SYSTEM_PROMPT = """You convert meeting transcripts into STRICT JSON.
Use keys: meeting{title,started_at,ended_at,participants[{name,email,role}]},
summary[], decisions[], action_items[{owner,task,due}], risks[], next_steps[].
If unknown, use null. Dates ISO (YYYY-MM-DD). Return ONLY JSON."""
def extract_highlights(transcript: str) -> dict:
    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": transcript}
        ],
        "response_format": {"type": "json_object"}
    }
    r = requests.post("https://api.openai.com/v1/chat/completions",
                      headers={"Authorization": f"Bearer {OPENAI_API_KEY}",
                               "Content-Type":"application/json"},
                      data=json.dumps(payload))
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])

def md_full_transcript(title: str, transcript: str) -> str:
    return f"# {title or 'Meeting Transcript'}\n\n{transcript}\n"

def md_highlights(data: dict) -> str:
    lines = [f"# {data.get('meeting',{}).get('title') or 'Meeting Highlights'}", ""]
    lines += ["## Summary"] + ([f"- {b}" for b in data.get("summary", [])] or ["- (none)"])
    lines += ["", "## Decisions"] + ([f"- {d}" for d in data.get("decisions", [])] or ["- (none)"])
    ais = data.get("action_items", [])
    lines += ["", "## Action Items"] + ([f"- {ai.get('owner')}: {ai.get('task')} (due {ai.get('due')})" for ai in ais] or ["- (none)"])
    lines += ["", "## Risks"] + ([f"- {r}" for r in data.get("risks", [])] or ["- (none)"])
    lines += ["", "## Next Steps"] + ([f"- {n}" for n in data.get("next_steps", [])] or ["- (none)"])
    return "\n".join(lines) + "\n"

def save_text(path: str, content: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)

def send_email(to_email: str, subject: str, text: str):
    if not SENDGRID_API_KEY or not SENDER_EMAIL:
        print("SendGrid not configured; skipping email.")
        return
    url = "https://api.sendgrid.com/v3/mail/send"
    data = {
      "personalizations": [{"to": [{"email": to_email}]}],
      "from": {"email": SENDER_EMAIL},
      "subject": subject,
      "content": [{"type": "text/plain", "value": text}]
    }
    r = requests.post(url, headers={"Authorization": f"Bearer {SENDGRID_API_KEY}",
                                    "Content-Type":"application/json"}, data=json.dumps(data))
    if r.status_code >= 400:
        print("SendGrid error:", r.text)

def process_recording(meeting_topic: str, download_url: str, notify_email: str):
    audio = fetch_zoom_audio(download_url)
    transcript = transcribe_audio(audio)
    hi = extract_highlights(transcript)
    ts = dt.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(OUTPUT_DIR, f"{ts}-{(meeting_topic or 'Meeting').replace(' ','_')}")
    full_path = base + "-Full.md"
    hl_path = base + "-Highlights.md"
    save_text(full_path, md_full_transcript(meeting_topic, transcript))
    save_text(hl_path, md_highlights(hi))
    body = f"Your files are ready:\n\nFull: {os.path.abspath(full_path)}\nHighlights: {os.path.abspath(hl_path)}"
    if notify_email:
        send_email(notify_email, f"Meeting files: {meeting_topic}", body)
    print(body)

# --------- FastAPI app
app = FastAPI()

@app.get("/")
def ok():
    return {"ok": True}

@app.get("/auth/zoom")
def start_oauth():
    state = secrets.token_urlsafe(16)
    return RedirectResponse(zoom_auth_url(state))

@app.get("/oauth/zoom/callback")
def oauth_cb(code: str, state: str = ""):
    exchange_code_for_tokens(code)
    return PlainTextResponse("Zoom connected! You can close this tab.")

@app.post("/webhooks/zoom")
async def zoom_webhook(request: Request, background: BackgroundTasks, email: str = ""):
    raw = await request.body()
    ts = request.headers.get("x-zm-request-timestamp") or request.headers.get("X-Zm-Request-Timestamp")
    sig = request.headers.get("x-zm-signature") or request.headers.get("X-Zm-Signature")
    if not ts or not sig or not verify_zoom_signature(raw, ts, sig):
        return JSONResponse({"ok": False, "msg": "Invalid signature"}, status_code=400)
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("event") != "recording.completed":
        return {"ok": True, "msg": "ignored"}
    obj = payload["payload"]["object"]
    topic = obj.get("topic", "Zoom Meeting")
    files = obj.get("recording_files", [])
    pick = next((f for f in files if f.get("file_type") in ("M4A","MP4")), None)
    if not pick:
        return JSONResponse({"ok": False, "msg": "no audio in recording"}, status_code=400)
    background.add_task(process_recording, topic, pick["download_url"], email or "")
    return {"ok": True, "msg": "queued"}

# Helpful debug:
@app.get("/_debug")
def debug():
    return {
        "file": __file__,
        "routes": [r.path for r in app.routes],
        "env": {
            "ZOOM_REDIRECT_URL": ZOOM_REDIRECT_URL,
            "OUTPUT_DIR": OUTPUT_DIR
        }
    }
