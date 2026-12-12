import os
import json
import smtplib
import imaplib
import email
from email.mime.text import MIMEText
from datetime import datetime
from typing import Optional, Dict, Any, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from google import genai
from google.genai import types
import yfinance as yf
from apscheduler.schedulers.background import BackgroundScheduler

# ==========================================
# 1. CONFIGURATION & ENVIRONMENT VARIABLES
# ==========================================
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GMAIL_USER = os.getenv("GMAIL_USER", "")          # Aapka Gmail ID
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASS", "")  # Google App Password (16-digit)

# Gemini Client Setup
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
MODEL_ID = "gemini-3.1-flash-lite"

# In-memory storage (Future mein isko SQLite/PostgreSQL se replace kar sakte hain)
ALERTS_FILE = "active_alerts.json"
TRIGGERED_LOGS: List[Dict[str, Any]] = []

app = FastAPI(title="Kishore Personal AI Agent Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# 2. DATA MODELS (JSON SCHEMA)
# ==========================================
class CommandRequest(BaseModel):
    command: str
    mode: Optional[str] = "ONLINE"  # ONLINE or OFFLINE_SYNC

class AgentDecision(BaseModel):
    action: str
    params: Dict[str, Any]
    voice_reply: str

# ==========================================
# 3. HELPER FUNCTIONS (STOCK & ALERTS)
# ==========================================
def load_alerts() -> List[Dict[str, Any]]:
    if os.path.exists(ALERTS_FILE):
        try:
            with open(ALERTS_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return []
    return []

def save_alerts(alerts: List[Dict[str, Any]]):
    with open(ALERTS_FILE, "w") as f:
        json.dump(alerts, f, indent=2)

def get_live_price(symbol: str) -> Optional[float]:
    try:
        ticker = yf.Ticker(symbol)
        data = ticker.history(period="1d", interval="1m")
        if not data.empty:
            return round(float(data["Close"].iloc[-1]), 2)
        fast = ticker.fast_info
        return round(float(fast["last_price"]), 2)
    except Exception as e:
        print(f"Price fetch error for {symbol}: {e}")
        return None

def register_price_alert(symbol: str, target_percent: float) -> str:
    if not symbol.endswith(".NS") and not symbol.endswith(".BO"):
        symbol = f"{symbol.upper()}.NS"

    current_price = get_live_price(symbol)
    if current_price is None:
        return f"Maaf kijiye Kishore, {symbol} ka live price abhi fetch nahi ho paaya."

    target_price = round(current_price * (1 + (target_percent / 100.0)), 2)
    alerts = load_alerts()
    alerts.append({
        "symbol": symbol,
        "base_price": current_price,
        "target_percent": target_percent,
        "target_price": target_price,
        "created_at": datetime.now().isoformat(),
        "triggered": False
    })
    save_alerts(alerts)
    return f"Thik hai Kishore, {symbol} abhi ₹{current_price} par hai. ₹{target_price} ({target_percent}% upar) jaate hi alert mil jayega."

def check_all_price_alerts():
    """Background Job: Har 5 minute mein active alerts check karta hai"""
    alerts = load_alerts()
    updated = False
    for alert in alerts:
        if alert.get("triggered"):
            continue
        live_price = get_live_price(alert["symbol"])
        if live_price and live_price >= alert["target_price"]:
            alert["triggered"] = True
            alert["triggered_price"] = live_price
            alert["triggered_at"] = datetime.now().isoformat()
            updated = True
            msg = f"ALERT: {alert['symbol']} {alert['target_percent']}% upar bhag kar ₹{live_price} par pahunch gaya hai!"
            TRIGGERED_LOGS.append({"message": msg, "time": datetime.now().isoformat()})
            print(msg)
    if updated:
        save_alerts(alerts)

# ==========================================
# 4. HELPER FUNCTIONS (GMAIL)
# ==========================================
def execute_send_gmail(to_email: str, subject: str, body: str) -> str:
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        return "Gmail credentials server par set nahi hain."
    try:
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = GMAIL_USER
        msg["To"] = to_email

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.send_message(msg)
        return f"Email {to_email} ko bhej diya gaya hai."
    except Exception as e:
        return f"Email bhejne mein error aaya: {str(e)}"

def execute_check_gmail(query: str = "UNSEEN") -> str:
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        return "Gmail credentials server par set nahi hain."
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com")
        mail.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        mail.select("inbox")
        status, messages = mail.search(None, "UNSEEN")
        mail_ids = messages[0].split()
        if not mail_ids:
            return "Aapke inbox mein koi naya unread email nahi hai."
        
        latest_ids = mail_ids[-3:]  # Aakhiri 3 unread emails
        summaries = []
        for m_id in reversed(latest_ids):
            _, msg_data = mail.fetch(m_id, "(RFC822)")
            raw_email = msg_data[0][1]
            msg = email.message_from_bytes(raw_email)
            sender = msg.get("From", "Unknown")
            subject = msg.get("Subject", "No Subject")
            summaries.append(f"{sender} se: {subject}")
        mail.logout()
        return "Aapke naye emails hain: " + " | ".join(summaries)
    except Exception as e:
        return f"Gmail check karne mein error aaya: {str(e)}"

# ==========================================
# 5. GEMINI BRAIN PARSER
# ==========================================
SYSTEM_INSTRUCTION = """
You are a Zero-Touch Personal Voice AI Agent for Kishore.
Analyze the user's Hindi, Hinglish, or English voice command and extract the exact structured JSON action without asking unnecessary questions.

Supported Actions:
1. "check_gmail": Read or search emails. Params: {"query": "unread or search keyword"}
2. "send_gmail": Compose and send email. Params: {"to_email": "email address if given else empty", "recipient_name": "name", "subject": "short subject", "body": "clean message"}
3. "auto_type": Type text on the active phone screen. Params: {"text": "clean text to type", "auto_send": true/false} (Set auto_send=true ONLY if user explicitly says "bhej do" or "send karo").
4. "set_price_alert": Monitor stock/ETF price. Params: {"symbol": "NSE ticker like TATASTEEL.NS", "target_percent": float}

Always respond ONLY in valid JSON format with keys: "action", "params", and "voice_reply" (a short confirmation in natural Hinglish).
"""

def parse_command_with_gemini(user_text: str) -> Dict[str, Any]:
    if not client:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY server par set nahi hai.")

    response = client.models.generate_content(
        model=MODEL_ID,
        contents=user_text,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    return json.loads(response.text)
from datetime import datetime
import pytz

def ask_live_web(user_text: str) -> str:
    ist_now = datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%A, %d %B %Y, %I:%M %p IST")
    response = client.models.generate_content(
        model=MODEL_ID,
        contents=f"Current date and time in India: {ist_now}.\nUser question: {user_text}",
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are Nova, Kishore's personal voice assistant. "
                "Answer in natural, conversational Hindi/Hinglish in 2-4 crisp sentences suitable for voice output. "
                "Use Google Search for live news, stock market prices, company data, or current events. "
                "Do not use markdown bullet symbols (* or #)."
            ),
            tools=[{"google_search": {}}],
            temperature=0.3,
        ),
    )
    return response.text
    
# ==========================================
# 6. API ENDPOINTS (ANDROID APK CONNECTS HERE)
# ==========================================
@app.on_event("startup")
def start_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(check_all_price_alerts, "interval", minutes=5)
    scheduler.start()

@app.get("/")
def health_check():
    return {
        "status": "online",
        "agent": "Kishore Personal AI Agent",
        "model": MODEL_ID,
        "active_alerts_count": len([a for a in load_alerts() if not a.get("triggered")])
    }

@app.post("/execute")
def execute_voice_command(req: CommandRequest):
    """Android APK voice command yahan bhejega"""
    decision = parse_command_with_gemini(req.command)
    action = decision.get("action")
    params = decision.get("params", {})
    voice_reply = decision.get("voice_reply", "Command process ho gaya hai.")

    execution_result = None

    if action == "set_price_alert":
        symbol = params.get("symbol", "")
        target_percent = float(params.get("target_percent", 2.0))
        voice_reply = register_price_alert(symbol, target_percent)
        execution_result = "alert_registered"

    elif action == "check_gmail":
        voice_reply = execute_check_gmail(params.get("query", "UNSEEN"))
        execution_result = "gmail_checked"

    elif action == "send_gmail":
        to_email = params.get("to_email", "")
        if to_email and "@" in to_email:
            voice_reply = execute_send_gmail(
                to_email,
                params.get("subject", "Message from Kishore"),
                params.get("body", "")
            )
            execution_result = "gmail_sent"
        else:
            voice_reply = f"{params.get('recipient_name', 'Recipient')} ka email address bataiye ya contacts sync kijiye."
            execution_result = "missing_email"

    elif action == "auto_type":
        # Yeh action Android APK ki Accessibility Service khud execute karegi
        execution_result = "ready_for_android_accessibility"
    else:
        voice_reply = ask_live_web(req.command)
        execution_result = "live_web_answered"
    
    return {
        "status": "success",
        "action": action,
        "params": params,
        "voice_reply": voice_reply,
        "execution_result": execution_result
    }

@app.get("/alerts/pending")
def get_pending_notifications():
    """Android APK har kuch der mein yahan check karke triggered alerts bol sakta hai"""
    global TRIGGERED_LOGS
    logs_to_send = list(TRIGGERED_LOGS)
    TRIGGERED_LOGS.clear()
    return {"notifications": logs_to_send}
      
