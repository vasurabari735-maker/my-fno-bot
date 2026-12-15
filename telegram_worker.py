import os
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import pandas as pd
from datetime import datetime, timezone, timedelta
from bot_engine import (
    INDEX_CONFIG, scan_index_momentum, load_trades, save_trades,
    update_open_paper_trades, send_telegram_alert
)

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
DAILY_TARGET = float(os.environ.get("DAILY_TARGET", "1600"))
DAILY_MAX_LOSS = float(os.environ.get("DAILY_MAX_LOSS", "1200"))
MAX_TRADES = int(os.environ.get("MAX_TRADES_DAY", "3"))

IST = timezone(timedelta(hours=5, minutes=30))
bot_running = True
last_update_id = None

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()

    def log_message(self, format, *args):
        pass

def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()

def get_ist_now():
    return datetime.now(IST)

def is_market_open(now_ist):
    if now_ist.weekday() >= 5:
        return False
    mins = now_ist.hour * 60 + now_ist.minute
    return (9 * 60 + 20) <= mins <= (15 * 60 + 15)

def check_telegram_commands():
    global bot_running, last_update_id
    if not TG_TOKEN:
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates"
    params = {"timeout": 2}
    if last_update_id is not None:
        params["offset"] = last_update_id + 1
    try:
        res = requests.get(url, params=params, timeout=5).json()
        for item in res.get("result", []):
            last_update_id = item["update_id"]
            msg = item.get("message", {})
            chat_id = str(msg.get("chat", {}).get("id", ""))
            text = msg.get("text", "").strip().lower()

            if chat_id != TG_CHAT_ID:
                continue

            if text == "/startbot":
                bot_running = True
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "▶️ *Background Bot STARTED!* (1 Trade at a time mode)")
            elif text == "/stopbot":
                bot_running = False
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "🛑 *Background Bot STOPPED!*")
            elif text == "/exitall":
                df = load_trades()
                if not df.empty and "OPEN" in df["Status"].values:
                    df.loc[df["Status"] == "OPEN", "Status"] = "MANUAL EXIT"
                    save_trades(df)
                    send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "🔴 *Sabhi OPEN trades close kar diye gaye hain!*")
                else:
                    send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "ℹ️ Abhi koi OPEN trade nahi hai.")
            elif text == "/status":
                df = load_trades()
                today_s = get_ist_now().strftime("%Y-%m-%d")
                t_df = df[df["Date"] == today_s] if not df.empty else pd.DataFrame()
                t_pnl = round(float(t_df["PnL_Rs"].sum()), 2) if not t_df.empty else 0.0
                open_n = len(t_df[t_df["Status"] == "OPEN"]) if not t_df.empty else 0
                status_txt = (
                    f"📊 *F&O Bot Live Status*\n"
                    f"State: *{'🟢 ACTIVE' if bot_running else '🔴 PAUSED'}*\n"
                    f"Today's P&L: *₹{t_pnl:+,.0f}*\n"
                    f"Today's Trades: *{len(t_df)} / {MAX_TRADES}* (Open: {open_n})"
                )
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, status_txt)
    except Exception:
        pass

def run_worker():
    global bot_running
    threading.Thread(target=start_health_server, daemon=True).start()
    print("🚀 24/7 Telegram F&O Background Worker Started...")
    send_telegram_alert(
        TG_TOKEN, TG_CHAT_ID,
        "🤖 *24/7 Background Bot Online!*\nCommands:\n`/status` - Live P&L dekhein\n`/stopbot` - Bot rokein\n`/startbot` - Bot chalu karein\n`/exitall` - Open trade close karein"
    )

    while True:
        check_telegram_commands()
        now_ist = get_ist_now()
        today_str = now_ist.strftime("%Y-%m-%d")

        if bot_running and is_market_open(now_ist):
            spot_map, active_signals = {}, []
            for idx_name in ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"]:
                res = scan_index_momentum(idx_name, target_rs=DAILY_TARGET, sl_rs=int(DAILY_TARGET / 2))
                if res:
                    spot_map[idx_name] = res["spot"]
                    if res["side"]:
                        active_signals.append(res)

            trades_df = update_open_paper_trades(spot_map, TG_TOKEN, TG_CHAT_ID)
            today_df = trades_df[trades_df["Date"] == today_str] if not trades_df.empty else pd.DataFrame()
            today_pnl = round(float(today_df["PnL_Rs"].sum()), 2) if not today_df.empty else 0.0
            open_count = len(today_df[today_df["Status"] == "OPEN"]) if not today_df.empty else 0

            if today_pnl <= -DAILY_MAX_LOSS:
                bot_running = False
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, f"🚨 *MAX LOSS KILL-SWITCH!* Loss ₹{today_pnl} hit. Bot aaj ke liye band.")
            elif today_pnl >= DAILY_TARGET:
                bot_running = False
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, f"🎉 *DAILY TARGET HIT!* Profit +₹{today_pnl}. Bot aaj ke liye lock.")
            elif active_signals and open_count == 0 and len(today_df) < MAX_TRADES:
                best = active_signals[0]
                new_row = pd.DataFrame([{
                    "Date": today_str, "Time": now_ist.strftime("%H:%M:%S"),
                    "Mode": "Paper-BG", "Index": best["index"],
                    "Contract": f"{best['atm_strike']} {best['side']}",
                    "Side": best["side"], "Qty": best["lot"],
                    "Entry_Spot": best["spot"], "Exit_Spot": best["spot"],
                    "Target_Pts": best["req_pts"], "SL_Pts": best["sl_pts"],
                    "PnL_Rs": 0.0, "Status": "OPEN"
                }])
                trades_df = pd.concat([trades_df, new_row], ignore_index=True)
                save_trades(trades_df)

                msg = (
                    f"⚡ *AUTO TRADE ENTRY (Paper)*\n"
                    f"Index: *{best['index']} {best['atm_strike']} {best['side']}*\n"
                    f"Spot: `{best['spot']}` | Lot: `{best['lot']}`\n"
                    f"🎯 Target: `+{best['req_pts']} pts` (₹{int(DAILY_TARGET)})\n"
                    f"🛡️ SL: `-{best['sl_pts']} pts` (₹{int(DAILY_TARGET/2)})"
                )
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, msg)

        time.sleep(45)

if __name__ == "__main__":
    run_worker()
