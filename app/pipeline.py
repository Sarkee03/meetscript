import os, io, json, datetime as dt, requests, hashlib, hmac, time
from fastapi import BackgroundTasks
from .config import (
    OPENAI_API_KEY, OUTPUT_DIR, SENDGRID_API_KEY, SENDER_EMAIL, WEBHOOK_SECRET_TOKEN
)
from .zoom_oauth import refresh_tokens_if_needed
# ---------- Helpers

def verify_zoom_signature(raw_body: bytes, timestamp: str, signature: str) -> bool:
    # v0:{timestamp}:{raw_body}
    base = f"v0:{timestamp}:{raw_body.decode('utf-8')}".encode("utf-8")
    digest = hmac.new(WEBHOOK_SECRET_TOKEN.encode("utf-8"), base, hashlib.sha256).hexdigest()
    expected = "v0=" + digest
    # reject if older than 5 minutes
    if abs(int(time.time()) - int(timestamp)) > 60*5: 
        return False
    return hmac.compare_digest(expected, signature)

def fetch_zoom_audio(download_url: str) -> bytes:
    # Use OAuth access token from our store
    tokens = refresh_tokens_if_needed()
    if not tokens: 
        raise RuntimeError("No Zoom OAuth tokens available. Connect Zoom first.")
    url = f"{download_url}?access_token={tokens['access_token']}"
    r = requests.get(url)
    r.raise_for_status()
    return r.content

def transcribe_audio(audio_bytes: bytes) -> str:
    files = {
        "file": ("meeting.m4a", audio_bytes, "audio/m4a"),
        "model": (None, "whisper-1"),
    }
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

def save_file(path: str, content: str):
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
    # 1) get audio
    audio = fetch_zoom_audio(download_url)
    # 2) transcribe
    transcript = transcribe_audio(audio)
    # 3) summarize/extract
    hi = extract_highlights(transcript)
    # 4) save two files
    ts = dt.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(OUTPUT_DIR, f"{ts}-{(meeting_topic or 'Meeting').replace(' ','_')}")
    full_path = base + "-Full.md"
    hl_path = base + "-Highlights.md"
    save_file(full_path, md_full_transcript(meeting_topic, transcript))
    save_file(hl_path, md_highlights(hi))
    # 5) notify
    body = f"Your files are ready:\n\nFull: {os.path.abspath(full_path)}\nHighlights: {os.path.abspath(hl_path)}"
    if notify_email:
        send_email(notify_email, f"Meeting files: {meeting_topic}", body)
    print(body)

# Exposed helper for main.py
def handle_zoom_webhook(raw_body: bytes, headers: dict, background: BackgroundTasks, notify_email: str):
    ts = headers.get("x-zm-request-timestamp") or headers.get("X-Zm-Request-Timestamp")
    sig = headers.get("x-zm-signature") or headers.get("X-Zm-Signature")
    if not ts or not sig or not verify_zoom_signature(raw_body, ts, sig):
        return False, "Invalid signature"
    payload = json.loads(raw_body.decode("utf-8"))
    if payload.get("event") != "recording.completed":
        return True, "Ignored non-recording event"
    obj = payload["payload"]["object"]
    topic = obj.get("topic", "Zoom Meeting")
    # Prefer an audio file; fall back to MP4
    files = obj.get("recording_files", [])
    pick = next((f for f in files if f.get("file_type") in ("M4A","MP4")), None)
    if not pick: 
        return False, "No audio/MP4 in recording_files"
    download_url = pick["download_url"]
    background.add_task(process_recording, topic, download_url, notify_email)
    return True, "Queued"
