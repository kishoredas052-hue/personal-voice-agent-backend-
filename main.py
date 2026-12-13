import os
import json
import imaplib
import smtplib
import email
from email.mime.text import MIMEText
from datetime import datetime
from typing import Dict, Any, List, Optional

import pytz
import yfinance as yf
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from apscheduler.schedulers.background import BackgroundScheduler
from google import genai
from google.genai import types

# ==========================================
# 1. CONFIGURATION & CLIENT SETUP
# ==========================================
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GMAIL_USER = os.getenv("GMAIL_USER", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")
MODEL_ID = os.getenv("MODEL_ID", "gemini-2.5-flash")

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

app = FastAPI(title="Kishore Personal AI Agent")

ALERTS_FILE = "price_alerts.json"
TRIGGERED_LOGS: List[Dict[str, str]] = []


class CommandRequest(BaseModel):
    command: str
    user: Optional[str] = "Kishore"


# ==========================================
# 2. STOCK / ETF PRICE ALERT HELPERS
# ==========================================
def load_alerts() -> List[Dict[str, Any]]:
    if not os.path.exists(ALERTS_FILE):
        return []
    try:
        with open(ALERTS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_alerts(alerts: List[Dict[str, Any]]) -> None:
    try:
        with open(ALERTS_FILE, "w", encoding="utf-8") as f:
            json.dump(alerts, f, indent=2)
    except Exception:
        pass


def normalize_symbol(raw_symbol: str) -> str:
    sym = raw_symbol.strip().upper().replace(" ", "")
    aliases = {
        "NIFTY": "^NSEI",
        "NIFTY50": "^NSEI",
        "BANKNIFTY": "^NSEBANK",
        "SENSEX": "^BSESN",
        "NIFTYBEES": "NIFTYBEES.NS",
        "RELIANCE": "RELIANCE.NS",
        "TCS": "TCS.NS",
        "INFY": "INFY.NS",
        "HDFCBANK": "HDFCBANK.NS",
        "TATAMOTORS": "TATAMOTORS.NS",
        "TATASTEEL": "TATASTEEL.NS",
        "ADANIENT": "ADANIENT.NS",
        "PRIMEFOCUS": "PFOCUS.NS",
    }
    if sym in aliases:
        return aliases[sym]
    if not sym.endswith(".NS") and not sym.endswith(".BO") and not sym.startswith("^"):
        return f"{sym}.NS"
    return sym


def get_current_price(symbol: str) -> Optional[float]:
    try:
        ticker = yf.Ticker(symbol)
        hist = ticker.history(period="1d")
        if not hist.empty:
            return float(hist["Close"].iloc[-1])
    except Exception:
        pass
    return None


def register_price_alert(raw_symbol: str, target_percent: float = 2.0) -> str:
    if not raw_symbol:
        return "Stock ya ETF ka naam clear nahi mila, kripya phir se bolein."
    symbol = normalize_symbol(raw_symbol)
    base_price = get_current_price(symbol)
    if base_price is None:
        return f"{symbol} ka current price nahi mil paya, symbol check karein."

    alerts = load_alerts()
    alerts.append({
        "symbol": symbol,
        "base_price": round(base_price, 2),
        "target_percent": abs(float(target_percent)),
        "triggered": False,
        "created_at": datetime.now(pytz.timezone("Asia/Kolkata")).isoformat(),
    })
    save_alerts(alerts)
    return (
        f"Theek hai Kishore, {symbol} par {abs(target_percent)} percent movement ka alert set kar diya hai. "
        f"Abhi iska price {round(base_price, 2)} rupaye hai."
    )


def check_all_price_alerts() -> None:
    alerts = load_alerts()
    updated = False
    for alert in alerts:
        if alert.get("triggered"):
            continue
        symbol = alert["symbol"]
        base_price = float(alert["base_price"])
        target_pct = float(alert["target_percent"])
        curr_price = get_current_price(symbol)
        if curr_price is None or base_price <= 0:
            continue

        change_pct = ((curr_price - base_price) / base_price) * 100.0
        if abs(change_pct) >= target_pct:
            direction = "badh" if change_pct > 0 else "gir"
            msg = (
                f"Alert Kishore! {symbol} {abs(round(change_pct, 2))} percent {direction} kar "
                f"{round(curr_price, 2)} par aa gaya hai."
            )
            TRIGGERED_LOGS.append({"symbol": symbol, "message": msg})
            alert["triggered"] = True
            updated = True

    if updated:
        save_alerts(alerts)


# ==========================================
# 3. GMAIL HELPERS
# ==========================================
def execute_check_gmail(query: str = "UNSEEN") -> str:
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        return "Server par Gmail credentials set nahi hain."
    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com")
        mail.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        mail.select("inbox")
        criteria = "UNSEEN" if "unread" in query.lower() or "unseen" in query.lower() else "ALL"
        _, data = mail.search(None, criteria)
        mail_ids = data[0].split()
        if not mail_ids:
            mail.logout()
            return "Aapke inbox mein koi naya unread email nahi hai."

        latest_ids = mail_ids[-3:]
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


def execute_send_gmail(to_email: str, subject: str, body: str) -> str:
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        return "Server par Gmail credentials set nahi hain."
    try:
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = GMAIL_USER
        msg["To"] = to_email

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.send_message(msg)
        return f"Theek hai Kishore, {to_email} ko email bhej diya hai."
    except Exception as e:
        return f"Email bhejne mein error aaya: {str(e)}"


# ==========================================
# 4. GEMINI BRAIN PARSER & LIVE WEB SEARCH
# ==========================================
SYSTEM_INSTRUCTION = """
You are a Zero-Touch Personal Voice AI Agent for Kishore.
Analyze the user's Hindi, Hinglish, or English voice command and extract the intent.

Supported Actions:
1. "set_price_alert": Monitor stock/ETF price. Params: {"symbol": "NSE ticker or stock name", "target_percent": 2.0}
2. "check_gmail": Read or search emails. Params: {"query": "unread or search term"}
3. "send_gmail": Compose and send email. Params: {"to_email": "email address", "subject": "subject", "body": "message body"}
4. "auto_type": Type or send text on active phone screen (like WhatsApp). Params: {"text": "message to type", "auto_send": true}
5. "open_app": Open an Android app on phone. Params: {"text": "app name"}
6. "live_search": For general questions, today's date/time, news, stock market status, or company data. Params: {}

Always respond ONLY in valid JSON format with keys: "action", "params", "voice_reply".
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


def ask_live_web(user_text: str) -> str:
    try:
        if not client:
            return "Gemini API key server par set nahi hai."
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
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.3,
            ),
        )
        return response.text or "Is sawal ka jawab nahi mil paya."
    except Exception as e:
        return f"Live search error: {str(e)}"


# ==========================================
# 5. API ENDPOINTS (ANDROID APK CONNECTS HERE)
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
        "active_alerts_count": len([a for a in load_alerts() if not a.get("triggered")]),
    }


@app.post("/execute")
def execute_voice_command(req: CommandRequest):
    """Android APK voice command yahan bhejega"""
    try:
        decision = parse_command_with_gemini(req.command)
    except Exception:
        decision = {"action": "live_search", "params": {}, "voice_reply": ""}

    action = decision.get("action", "live_search")
    params = decision.get("params", {})
    voice_reply = decision.get("voice_reply", "")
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
                params.get("body", ""),
            )
            execution_result = "gmail_sent"
        else:
            voice_reply = f"{params.get('recipient_name', 'Recipient')} ka email address nahi mila."
            execution_result = "missing_email"

    elif action == "auto_type":
        execution_result = "ready_for_android_accessibility"

    elif action == "open_app":
        execution_result = "ready_for_android_launcher"

    else:
        voice_reply = ask_live_web(req.command)
        execution_result = "live_web_answered"

    return {
        "status": "success",
        "action": action,
        "params": params,
        "voice_reply": voice_reply,
        "execution_result": execution_result,
    }


@app.get("/alerts")
@app.get("/alerts/pending")
def get_pending_notifications():
    """Android APK har kuch der mein yahan check karega"""
    global TRIGGERED_LOGS
    logs_to_send = list(TRIGGERED_LOGS)
    TRIGGERED_LOGS.clear()
    return {"notifications": logs_to_send}
    
