import os
from dotenv import load_dotenv
load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
SENDER_EMAIL = os.getenv("SENDER_EMAIL", "")          # your SendGrid verified sender
SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY", "")

# Zoom OAuth
ZOOM_CLIENT_ID = os.getenv("ZOOM_CLIENT_ID", "")
ZOOM_CLIENT_SECRET = os.getenv("ZOOM_CLIENT_SECRET", "")
ZOOM_REDIRECT_URL = os.getenv("ZOOM_REDIRECT_URL", "")  # e.g. https://xxxx.ngrok.io/oauth/zoom/callback

# Zoom webhook verify
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN", "")

# Storage (local for dev; we’ll add S3 later)
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "./out")
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Very simple token “store” for dev
TOKENS_JSON = os.getenv("TOKENS_JSON", "./zoom_tokens.json")
