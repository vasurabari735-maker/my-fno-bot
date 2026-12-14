import streamlit as st
import pandas as pd
from datetime import datetime
from bot_engine import INDEX_CONFIG, scan_index_momentum, angel_login, place_angel_option_order

st.set_page_config(page_title="F&O Auto-Scalper Bot", page_icon="🤖", layout="centered")

if "paper_trades" not in st.session_state:
    st.session_state.paper_trades = []
if "bot_active" not in st.session_state:
    st.session_state.bot_active = False

with st.sidebar:
    st.header("⚙️ Bot Risk & Angel Setup")
    daily_target = st.number_input("Daily Profit Target (₹):", value=1600, step=200)
    daily_max_loss = st.number_input("Daily Max Loss Kill-Switch (₹):", value=1200, step=200)
    trade_mode = st.radio("Execution Mode:", ["🧪 Paper Trading (Safe)", "⚡ Live Angel One"])
    st.divider()
    angel_key = st.text_input("Angel SmartAPI Key:", type="password")
    angel_id = st.text_input("Client ID:")
    angel_pin = st.text_input("MPIN:", type="password")
    angel_totp = st.text_input("TOTP Secret:", type="password")

st.title("🤖 F&O ₹1,600 Target Auto-Bot")
st.caption("Multi-Index Momentum Scanner • ORB + EMA + RSI • Auto Kill-Switch")

# 1. Target & Points Calculator Table
st.subheader("📊 Index Lot Size & Required Points")
calc_rows = []
for idx_name, cfg in INDEX_CONFIG.items():
    lot = cfg["lot"]
    calc_rows.append({
        "Index": idx_name,
        "Lot Size": lot,
        f"Target Pts (₹{daily_target})": round(daily_target / lot, 2),
        f"SL Pts (₹{int(daily_target/2)})": round((daily_target / 2) / lot, 2)
    })
st.dataframe(pd.DataFrame(calc_rows), use_container_width=True, hide_index=True)

st.divider()

# 2. Live Multi-Index Scanner & Bot Control
c1, c2 = st.columns(2)
with c1:
    if st.button("▶️ Start Auto-Scan / Trade", use_container_width=True):
        st.session_state.bot_active = True
with c2:
    if st.button("🛑 Emergency Stop / Kill", use_container_width=True):
        st.session_state.bot_active = False
        st.warning("Bot rok diya gaya hai.")

st.subheader("📡 Live Index Momentum Scanner")
scan_results = []
active_signals = []

for idx_name in ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"]:
    res = scan_index_momentum(idx_name, target_rs=daily_target, sl_rs=int(daily_target / 2))
    if res:
        scan_results.append({
            "Index": res["index"],
            "Spot": res["spot"],
            "ATM": res["atm_strike"],
            "RSI": res["rsi"],
            "Target Pts": f"+{res['req_pts']}",
            "Bot Signal": res["signal"]
        })
        if res["side"]:
            active_signals.append(res)

if scan_results:
    st.dataframe(pd.DataFrame(scan_results), use_container_width=True, hide_index=True)

# 3. Auto-Execution Engine (Paper or Live)
if st.session_state.bot_active:
    st.success(f"🟢 Bot Active ({trade_mode}) — Movement milte hi 1-lot trade execute hoga.")
    if active_signals and len(st.session_state.paper_trades) < 2:
        best = active_signals[0]
        now_t = datetime.now().strftime("%H:%M:%S")
        if "Paper" in trade_mode:
            st.session_state.paper_trades.append({
                "Time": now_t, "Index": best["index"], "Contract": f"{best['atm_strike']} {best['side']}",
                "Qty (1 Lot)": best["lot"], "Target Pts": f"+{best['req_pts']}", "SL Pts": f"-{best['sl_pts']}",
                "Status": "OPEN (Paper)"
            })
            st.toast(f"🧪 Paper Order Placed: {best['index']} {best['atm_strike']} {best['side']}")
        else:
            headers = angel_login(angel_key, angel_id, angel_pin, angel_totp)
            if not headers:
                st.error("❌ Angel One Login Failed! Sidebar credentials check karein.")
            else:
                st.info(f"⚡ Ready to execute Live Order for {best['index']} {best['atm_strike']} {best['side']} (Lot: {best['lot']})")
    elif not active_signals:
        st.info("⏳ Abhi kisi bhi index mein clean ORB + EMA breakout nahi mila hai. Bot wait kar raha hai...")

# 4. Today's Bot Trade Log
if st.session_state.paper_trades:
    st.subheader("📒 Today's Bot Orders")
    st.dataframe(pd.DataFrame(st.session_state.paper_trades), use_container_width=True, hide_index=True)
