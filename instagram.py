"""Instagram Messaging webhook; run separately with uvicorn instagram:app."""
import hashlib, hmac, json, logging, os, sqlite3, time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from db import DB_PATH, init_db
from llm import chat

load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)
WINDOW, HOUR, HOURLY_CAP = 86400, 3600, 200

@contextmanager
def _connection():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        yield conn
    finally:
        conn.close()

def init_instagram_storage():
    init_db()
    with _connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS instagram_users (
                user_id TEXT PRIMARY KEY, last_user_message_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS instagram_outbound (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, sent_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_ig_outbound_time ON instagram_outbound(sent_at);
            CREATE TABLE IF NOT EXISTS instagram_events (
                message_id TEXT PRIMARY KEY, received_at REAL NOT NULL);
        """)

def _record_user_message(user_id, stamp):
    with _connection() as conn:
        conn.execute("INSERT INTO instagram_users VALUES (?, ?) ON CONFLICT(user_id) "
                     "DO UPDATE SET last_user_message_at=MAX(last_user_message_at, excluded.last_user_message_at)",
                     (user_id, stamp))
        conn.commit()

def _claim_event(message_id):
    with _connection() as conn:
        conn.execute("DELETE FROM instagram_events WHERE received_at < ?", (time.time() - 172800,))
        claimed = conn.execute("INSERT OR IGNORE INTO instagram_events VALUES (?, ?)",
                               (message_id, time.time())).rowcount == 1
        conn.commit()
        return claimed

def _reserve_outbound(user_id, now):
    """Atomically enforce the 24-hour window and global hourly cap."""
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT last_user_message_at FROM instagram_users WHERE user_id=?",
                           (user_id,)).fetchone()
        if row is None or now - row[0] > WINDOW:
            return "پنجرهٔ ۲۴ساعتهٔ پیام‌رسانی بسته است."
        count = conn.execute("SELECT COUNT(*) FROM instagram_outbound WHERE sent_at > ?",
                             (now - HOUR,)).fetchone()[0]
        if count >= HOURLY_CAP:
            return "سقف ۲۰۰ پیام در ساعت پر شده است."
        conn.execute("INSERT INTO instagram_outbound(user_id, sent_at) VALUES (?, ?)",
                     (user_id, now))
        conn.commit()
        return None

def _timestamp(value):
    try:
        stamp = float(value)
        return stamp / 1000 if stamp > 10**12 else stamp
    except (TypeError, ValueError):
        return time.time()

def _valid_signature(body, signature):
    secret = os.getenv("META_APP_SECRET", "")
    if not secret or not signature or not signature.startswith("sha256="):
        return False
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + digest, signature)

async def _send_message(recipient_id, text):
    token = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")
    account = os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID", "")
    version = os.getenv("META_GRAPH_API_VERSION", "").strip()
    if not token or not account or not version:
        raise RuntimeError("Instagram API credentials/account/version are not configured")
    url = f"https://graph.instagram.com/{version}/{account}/messages"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {token}"},
            json={"recipient": {"id": recipient_id}, "message": {"text": text}})
        response.raise_for_status()

async def _process_message(sender_id, text, event_time):
    user_id = f"instagram:{sender_id}"
    try:
        _record_user_message(user_id, event_time)
        if time.time() - event_time > WINDOW:
            logging.info("Instagram 24-hour window expired for %s", user_id)
            return
        reply = await chat(user_id, text)
        reason = _reserve_outbound(user_id, time.time())
        if reason:
            logging.info("Instagram reply refused for %s: %s", user_id, reason)
            return
        await _send_message(sender_id, reply)
    except Exception:
        logging.exception("Instagram message processing failed for %s", user_id)

@asynccontextmanager
async def _lifespan(app):
    init_instagram_storage()
    yield

app = FastAPI(title="Instagram Commerce Webhook", lifespan=_lifespan)

@app.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(mode: str = Query("", alias="hub.mode"),
                         verify_token: str = Query("", alias="hub.verify_token"),
                         challenge: str = Query("", alias="hub.challenge")):
    expected = os.getenv("META_VERIFY_TOKEN", "")
    if mode == "subscribe" and expected and hmac.compare_digest(verify_token, expected):
        return challenge
    raise HTTPException(status_code=403, detail="تأیید وب‌هوک ناموفق بود.")

@app.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    body = await request.body()
    if not os.getenv("META_APP_SECRET"):
        raise HTTPException(status_code=503, detail="تنظیمات وب‌هوک کامل نیست.")
    if not _valid_signature(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=403, detail="امضای وب‌هوک نامعتبر است.")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="بدنهٔ وب‌هوک معتبر نیست.")
    for entry in payload.get("entry", []):
        for event in entry.get("messaging", []):
            message, sender = event.get("message", {}), event.get("sender", {}).get("id")
            text, message_id = message.get("text"), message.get("mid")
            if not sender or not text or message.get("is_echo"):
                continue
            if message_id and not _claim_event(str(message_id)):
                continue
            background_tasks.add_task(_process_message, str(sender), text,
                                      _timestamp(event.get("timestamp")))
    return {"status": "received"}
