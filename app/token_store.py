import json, os, time
from .config import TOKENS_JSON

def _read():
    if not os.path.exists(TOKENS_JSON): return {}
    with open(TOKENS_JSON, "r", encoding="utf-8") as f:
        try: return json.load(f)
        except: return {}

def _write(obj):
    with open(TOKENS_JSON, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)

def save_zoom_tokens(tokens: dict):
    # tokens should contain access_token, refresh_token, expires_in
    data = _read()
    tokens["saved_at"] = int(time.time())
    data["zoom"] = tokens
    _write(data)

def get_zoom_tokens():
    data = _read()
    return data.get("zoom")
