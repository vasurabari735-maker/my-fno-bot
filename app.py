import streamlit as st
import pandas as pd
from datetime import datetime
from bot_engine import (
    INDEX_CONFIG, scan_index_momentum, load_trades, save_trades,
    update_open_paper_trades, angel_login, fetch_angel_positions_and_trades, send_telegram_alert
)

st.set_page_config(page_title="F&O Auto-Bot & P&L Ledger", page_icon="🤖", layout="centered")

if "bot_active" not in st.session_state:
    st.session_state.bot_active = False

default_tg_token = st.secrets.get("TELEGRAM_BOT_TOKEN", "").strip()
default_tg_chat = str(st.secrets.get("TELEGRAM_CHAT_ID", "")).strip()

with st.sidebar:
    st.header("⚙️ Bot Risk & Alerts Setup")
    daily_target = st.number_input("Daily Profit Target (₹):", value=1600, step=200)
    daily_max_loss = st.number_input("Daily Max Loss Kill-Switch (₹):", value=1200, step=200)
    max_trades_day = st.number_input("Max Trades Per Day:", min_value=1, max_value=10, value=3, step=1)
    allow_parallel = st.checkbox("Ek saath multiple trades allow karein", value=True)
    trade_mode = st.radio("Execution Mode:", ["🧪 Paper Trading", "⚡ Live Angel One"])

    st.divider()
    st.subheader("📲 Telegram Alerts")
    tg_token = st.text_input("Bot Token:", value=default_tg_token, type="password").strip()
    tg_chat = st.text_input("Chat ID:", value=default_tg_chat).strip()
    if st.button("🔔 Send Test Telegram Alert", use_container_width=True):
        ok = send_telegram_alert(tg_token, tg_chat, "✅ *F&O Auto-Bot Connected!*\nTelegram alerts ab active hain.")
        if ok:
            st.success("Telegram par test message bhej diya gaya!")
        else:
            st.error("❌ Failed! Bot Token, Chat ID check karein aur apne bot ko /start bhejein.")

    st.divider()
    st.subheader("🔑 Angel One SmartAPI")
    angel_key = st.text_input("SmartAPI Key:", type="password")
    angel_id = st.text_input("Client ID:")
    angel_pin = st.text_input("MPIN:", type="password")
    angel_totp = st.text_input("TOTP Secret:", type="password")

st.title("🤖 F&O Auto-Bot & P&L Tracker")

scan_results, active_signals, spot_map = [], [], {}
for idx_name in ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"]:
    res = scan_index_momentum(idx_name, target_rs=daily_target, sl_rs=int(daily_target / 2))
    if res:
        spot_map[idx_name] = res["spot"]
        scan_results.append({
            "Index": res["index"], "Spot": res["spot"], "ATM": res["atm_strike"],
            "RSI": res["rsi"], "Target Pts": f"+{res['req_pts']}", "Signal": res["signal"]
        })
        if res["side"]:
            active_signals.append(res)

trades_df = update_open_paper_trades(spot_map, tg_token, tg_chat)

today_str = datetime.now().strftime("%Y-%m-%d")
today_df = trades_df[trades_df["Date"] == today_str] if not trades_df.empty else pd.DataFrame()
today_pnl = round(float(today_df["PnL_Rs"].sum()), 2) if not today_df.empty else 0.0
total_pnl = round(float(trades_df["PnL_Rs"].sum()), 2) if not trades_df.empty else 0.0
wins = len(trades_df[trades_df["PnL_Rs"] > 0]) if not trades_df.empty else 0
losses = len(trades_df[trades_df["PnL_Rs"] < 0]) if not trades_df.empty else 0

m1, m2, m3, m4 = st.columns(4)
m1.metric("Today's P&L", f"₹{today_pnl:+,.0f}", "Target Hit" if today_pnl >= daily_target else "Active", delta_color="normal" if today_pnl >= 0 else "inverse")
m2.metric("Overall P&L", f"₹{total_pnl:+,.0f}")
m3.metric("Win / Loss", f"{wins}W / {losses}L")
m4.metric("Total Trades", f"{len(trades_df)}")

tab_bot, tab_hist, tab_angel = st.tabs(["📡 Live Scanner & Bot", "📒 Trading History & P&L", "💼 Angel One Live P&L"])

with tab_bot:
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("▶️ Start Bot", use_container_width=True):
            st.session_state.bot_active = True
            send_telegram_alert(tg_token, tg_chat, f"▶️ *Bot Started* ({trade_mode})\nTarget: ₹{daily_target} | Max Loss: ₹{daily_max_loss}")
    with c2:
        if st.button("🛑 Stop Bot", use_container_width=True):
            st.session_state.bot_active = False
            send_telegram_alert(tg_token, tg_chat, "🛑 *Bot Stopped Manually.*")
    with c3:
        if st.button("🔄 Refresh P&L", use_container_width=True):
            st.rerun()

    if today_pnl <= -daily_max_loss:
        st.session_state.bot_active = False
        st.error(f"🚨 Daily Max Loss Limit (-₹{daily_max_loss}) hit! Bot band kar diya gaya hai.")
    elif today_pnl >= daily_target:
        st.session_state.bot_active = False
        st.success(f"🎉 Daily Profit Target (+₹{daily_target}) achieved! Bot lock ho gaya hai.")

    if st.session_state.bot_active:
        st.success(f"🟢 Bot Active ({trade_mode}) • Max {max_trades_day} trades/day")
        open_df = today_df[today_df["Status"] == "OPEN"] if not today_df.empty else pd.DataFrame()
        open_indices = set(open_df["Index"].tolist()) if not open_df.empty else set()
        can_enter = (len(open_df) == 0) if not allow_parallel else True

        if active_signals and can_enter and len(today_df) < max_trades_day:
            for sig in active_signals:
                if sig["index"] not in open_indices and len(today_df) < max_trades_day:
                    mode_tag = "Paper" if "Paper" in trade_mode else "Live"
                    new_row = pd.DataFrame([{
                        "Date": today_str, "Time": datetime.now().strftime("%H:%M:%S"),
                        "Mode": mode_tag, "Index": sig["index"],
                        "Contract": f"{sig['atm_strike']} {sig['side']}",
                        "Side": sig["side"], "Qty": sig["lot"],
                        "Entry_Spot": sig["spot"], "Exit_Spot": sig["spot"],
                        "Target_Pts": sig["req_pts"], "SL_Pts": sig["sl_pts"],
                        "PnL_Rs": 0.0, "Status": "OPEN"
                    }])
                    trades_df = pd.concat([trades_df, new_row], ignore_index=True)
                    today_df = trades_df[trades_df["Date"] == today_str]
                    save_trades(trades_df)

                    alert_msg = (
                        f"⚡ *NEW TRADE ENTRY ({mode_tag})*\n"
                        f"Index: *{sig['index']} {sig['atm_strike']} {sig['side']}*\n"
                        f"Spot: `{sig['spot']}` | Lot: `{sig['lot']}`\n"
                        f"🎯 Target: `+{sig['req_pts']} pts` (₹{daily_target})\n"
                        f"🛡️ SL: `-{sig['sl_pts']} pts` (₹{int(daily_target/2)})"
                    )
                    send_telegram_alert(tg_token, tg_chat, alert_msg)
                    st.rerun()

    st.subheader("Live Multi-Index Scanner")
    if scan_results:
        st.dataframe(pd.DataFrame(scan_results), use_container_width=True, hide_index=True)

with tab_hist:
    st.subheader("📒 Complete Trading History")
    if trades_df.empty:
        st.info("Abhi tak koi trade record nahi hui hai.")
    else:
        st.dataframe(trades_df.iloc[::-1], use_container_width=True, hide_index=True)
        if "OPEN" in trades_df["Status"].values:
            if st.button("🔴 Close / Exit All Open Trades Now", use_container_width=True):
                trades_df.loc[trades_df["Status"] == "OPEN", "Status"] = "MANUAL EXIT"
                save_trades(trades_df)
                send_telegram_alert(tg_token, tg_chat, f"🔴 *Manual Square-Off!* Today's P&L: ₹{today_pnl:+,.0f}")
                st.rerun()

    if not trades_df.empty and st.button("🗑️ Clear History Log"):
        save_trades(pd.DataFrame(columns=trades_df.columns))
        st.rerun()

with tab_angel:
    st.subheader("💼 Angel One Real F&O Positions & P&L")
    if not all([angel_key, angel_id, angel_pin, angel_totp]):
        st.info("👈 Left sidebar (`>>`) mein Angel One credentials dalein.")
    else:
        if st.button("Sync Live Angel One Positions 🔄", use_container_width=True):
            headers = angel_login(angel_key, angel_id, angel_pin, angel_totp)
            if not headers:
                st.error("❌ Angel One Login Failed!")
            else:
                positions, err = fetch_angel_positions_and_trades(headers)
                if err:
                    st.warning(err)
                elif positions:
                    pos_rows = []
                    net_angel_pnl = 0.0
                    for p in positions:
                        pnl = round(float(p.get("pnl", 0)), 2)
                        net_angel_pnl += pnl
                        pos_rows.append({"Symbol": p.get("tradingsymbol"), "Net Qty": p.get("netqty"), "Buy Avg": p.get("buyavgprice"), "LTP": p.get("ltp"), "P&L (₹)": pnl})
                    st.metric("Angel One Net P&L", f"₹{net_angel_pnl:+,.2f}")
                    st.dataframe(pd.DataFrame(pos_rows), use_container_width=True, hide_index=True)
