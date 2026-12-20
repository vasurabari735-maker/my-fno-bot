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
TRADE_TARGET_RS = float(os.environ.get("DAILY_TARGET", "2000"))   # 1:2.5 RR Target
TRADE_SL_RS = 800.0                                              # Fixed SL ₹800
DAILY_MAX_LOSS = float(os.environ.get("DAILY_MAX_LOSS", "1600")) # 2 SL max kill-switch
MAX_TRADES = int(os.environ.get("MAX_TRADES_DAY", "10"))
COOLDOWN_MINUTES = 10
ACTIVE_INDICES = ["NIFTY", "SENSEX"]                             # Setup 4.1 winners

IST = timezone(timedelta(hours=5, minutes=30))
bot_running = True
last_update_id = None
taken_contracts_today = {}
last_exit_time = None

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

def is_scan_window(now_ist):
    if now_ist.weekday() >= 5:
        return False
    mins = now_ist.hour * 60 + now_ist.minute
    return (9 * 60 + 45) <= mins <= (15 * 60 + 25)

def can_take_new_entry(now_ist):
    global last_exit_time
    mins = now_ist.hour * 60 + now_ist.minute
    if not ((9 * 60 + 45) <= mins <= (15 * 60 + 0)):
        return False
    if last_exit_time is not None:
        elapsed_mins = (now_ist - last_exit_time).total_seconds() / 60.0
        if elapsed_mins < COOLDOWN_MINUTES:
            return False
    return True

def check_telegram_commands():
    global bot_running, last_update_id, last_exit_time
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
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "▶️ *Bot STARTED!* (Setup 4.1: NIFTY+SENSEX | ADX>=20 | BE @₹900 (+₹100) | 1:2.5 RR)")
            elif text == "/stopbot":
                bot_running = False
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "🛑 *Bot STOPPED!*")
            elif text == "/exitall":
                df = load_trades()
                if not df.empty and "OPEN" in df["Status"].values:
                    df.loc[df["Status"] == "OPEN", "Status"] = "MANUAL EXIT"
                    save_trades(df)
                    last_exit_time = get_ist_now()
                    send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "🔴 *Sabhi OPEN trades close kar diye gaye hain!*")
                else:
                    send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "ℹ️ Abhi koi OPEN trade nahi hai.")
            elif text == "/status":
                df = load_trades()
                today_s = get_ist_now().strftime("%Y-%m-%d")
                t_df = df[df["Date"] == today_s] if not df.empty else pd.DataFrame()
                t_pnl = round(float(pd.to_numeric(t_df["PnL_Rs"], errors="coerce").sum()), 2) if not t_df.empty else 0.0
                open_n = len(t_df[t_df["Status"] == "OPEN"]) if not t_df.empty else 0
                status_txt = (
                    f"📊 *F&O Bot Live Status (Setup 4.1)*\n"
                    f"State: *{'🟢 ACTIVE' if bot_running else '🔴 PAUSED'}*\n"
                    f"Rules: *NIFTY+SENSEX | 9:45 AM | ADX>=20 | BE @₹900 (+₹100)*\n"
                    f"Target/SL: *₹{int(TRADE_TARGET_RS)} / ₹{int(TRADE_SL_RS)} (1:2.5 RR)*\n"
                    f"Today's P&L: *₹{t_pnl:+,.0f}*\n"
                    f"Today's Trades: *{len(t_df)} / {MAX_TRADES}* (Open: {open_n})"
                )
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, status_txt)
            elif text == "/backtest":
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, "⏳ Backtest chal raha hai (last 60 days)... 15-20 sec rukein.")
                import backtest
                threading.Thread(target=backtest.main, daemon=True).start()
    except Exception:
        pass

def run_worker():
    global bot_running, last_exit_time
    threading.Thread(target=start_health_server, daemon=True).start()
    print("🚀 24/7 Telegram F&O Worker (Setup 4.1: ADX>=20 + BE @₹900/+₹100) Started...")

    while True:
        check_telegram_commands()
        now_ist = get_ist_now()
        today_str = now_ist.strftime("%Y-%m-%d")
        if today_str not in taken_contracts_today:
            taken_contracts_today.clear()
            taken_contracts_today[today_str] = set()
            last_exit_time = None

        if bot_running and is_scan_window(now_ist):
            spot_map, active_signals = {}, []
            for idx_name in ACTIVE_INDICES:
                res = scan_index_momentum(idx_name, target_rs=TRADE_TARGET_RS, sl_rs=TRADE_SL_RS)
                if res:
                    spot_map[idx_name] = res["spot"]
                    if res["side"]:
                        active_signals.append(res)

            trades_df, just_closed = update_open_paper_trades(spot_map, TG_TOKEN, TG_CHAT_ID)
            if just_closed:
                last_exit_time = now_ist

            today_df = trades_df[trades_df["Date"] == today_str] if not trades_df.empty else pd.DataFrame()
            today_pnl = round(float(pd.to_numeric(today_df["PnL_Rs"], errors="coerce").sum()), 2) if not today_df.empty else 0.0
            open_count = len(today_df[today_df["Status"] == "OPEN"]) if not today_df.empty else 0

            if now_ist.hour == 15 and now_ist.minute >= 20 and open_count > 0:
                trades_df.loc[(trades_df["Date"] == today_str) & (trades_df["Status"] == "OPEN"), "Status"] = "EOD EXIT 🕒"
                save_trades(trades_df)
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, f"🕒 *3:20 PM EOD AUTO-EXIT!* Aaj ka final P&L: *₹{today_pnl:+,.0f}*")
            elif today_pnl <= -DAILY_MAX_LOSS:
                bot_running = False
                send_telegram_alert(TG_TOKEN, TG_CHAT_ID, f"🚨 *MAX LOSS KILL-SWITCH!* Loss ₹{today_pnl} hit. Bot aaj ke liye band.")
            elif can_take_new_entry(now_ist) and active_signals and open_count == 0 and len(today_df) < MAX_TRADES:
                for sig in active_signals:
                    contract_key = f"{sig['index']} {sig['atm_strike']} {sig['side']}"
                    if contract_key not in taken_contracts_today[today_str]:
                        taken_contracts_today[today_str].add(contract_key)
                        new_row = pd.DataFrame([{
                            "Date": today_str, "Time": now_ist.strftime("%H:%M:%S"),
                            "Mode": "Paper-BG", "Index": sig["index"],
                            "Contract": f"{sig['atm_strike']} {sig['side']}",
                            "Side": sig["side"], "Qty": sig["lot"],
                            "Entry_Spot": sig["spot"], "Exit_Spot": sig["spot"],
                            "Entry_Opt_LTP": sig.get("opt_ltp") or "",
                            "Exit_Opt_LTP": sig.get("opt_ltp") or "",
                            "Capital_Rs": sig.get("req_capital") or "",
                            "Target_Pts": sig["req_pts"], "SL_Pts": sig["sl_pts"],
                            "BE_Active": False,
                            "PnL_Rs": 0.0, "Status": "OPEN"
                        }])
                        trades_df = pd.concat([trades_df, new_row], ignore_index=True)
                        save_trades(trades_df)

                        opt_line = f"Opt LTP: `₹{sig['opt_ltp']}` | Capital: `₹{sig['req_capital']:,.0f}`\n" if sig.get("opt_ltp") and sig.get("req_capital") else ""
                        msg = (
                            f"⚡ *AUTO TRADE ENTRY (Setup 4.1 Paper)*\n"
                            f"Index: *{sig['index']}* | *{sig['signal']}*\n"
                            f"Spot: `{sig['spot']}` | VWAP: `{sig['vwap']}` ({sig.get('vwap_dist_pct', 0)}%)\n"
                            f"{opt_line}"
                            f"Lot: `{sig['lot']}` | RSI: `{sig['rsi']}` | ADX: `{sig.get('adx', '-')}`\n"
                            f"🎯 Target: `+{sig['req_pts']} pts` (₹{int(TRADE_TARGET_RS)})\n"
                            f"🛡️ SL: `-{sig['sl_pts']} pts` (₹{int(TRADE_SL_RS)}) | BE @₹900 (+₹100)"
                        )
                        send_telegram_alert(TG_TOKEN, TG_CHAT_ID, msg)
                        break

        time.sleep(45)

if __name__ == "__main__":
    run_worker()
