import base64, time, requests
from .config import ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET, ZOOM_REDIRECT_URL
from .token_store import save_zoom_tokens, get_zoom_tokens

def auth_url(state: str):
    return (
        "https://zoom.us/oauth/authorize"
        f"?response_type=code&client_id={ZOOM_CLIENT_ID}"
        f"&redirect_uri={ZOOM_REDIRECT_URL}"
        f"&state={state}"
    )

def _basic_auth_header():
    creds = f"{ZOOM_CLIENT_ID}:{ZOOM_CLIENT_SECRET}".encode()
    return {"Authorization": "Basic " + base64.b64encode(creds).decode()}

def exchange_code_for_tokens(code: str):
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": ZOOM_REDIRECT_URL,
    }
    r = requests.post("https://zoom.us/oauth/token", data=data, headers=_basic_auth_header())
    r.raise_for_status()
    tokens = r.json()  # access_token, refresh_token, expires_in, scope, token_type
    tokens["expires_at"] = int(time.time()) + int(tokens.get("expires_in", 3500))
    save_zoom_tokens(tokens)
    return tokens

def refresh_tokens_if_needed():
    tok = get_zoom_tokens()
    if not tok: return None
    if tok.get("expires_at", 0) - 60 > time.time():
        return tok
    data = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
    r = requests.post("https://zoom.us/oauth/token", data=data, headers=_basic_auth_header())
    r.raise_for_status()
    newt = r.json()
    newt["expires_at"] = int(time.time()) + int(newt.get("expires_in", 3500))
    save_zoom_tokens(newt)
    return newt
