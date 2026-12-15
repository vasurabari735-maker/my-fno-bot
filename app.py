import streamlit as st
import pandas as pd
from datetime import datetime
from bot_engine import (
    INDEX_CONFIG, scan_index_momentum, load_trades, save_trades,
    update_open_paper_trades, angel_login, fetch_angel_positions_and_trades
)

st.set_page_config(page_title="My F&O Scalper Dashboard", page_icon="📈", layout="wide")
st.title("📈 F&O Momentum & 15-Min ORB + VWAP Dashboard")

st.info("ℹ️ Aapka 24/7 Telegram Background Bot Render par automatic chal raha hai. Duplicate trades se bachne ke liye yahan se sirf Live Scanner aur Angel One P&L dekhein.")

# Sidebar: Angel One Live P&L & Settings
with st.sidebar:
    st.header("⚙️ Settings & Angel One")
    target_rs = st.number_input("Target per Trade (₹)", value=1600, step=100)
    sl_rs = st.number_input("Stop-Loss per Trade (₹)", value=800, step=100)
    
    st.divider()
    st.subheader("🔐 Angel One Live Account")
    api_key = st.text_input("API Key", type="password")
    client_id = st.text_input("Client ID")
    pin = st.text_input("MPIN", type="password")
    totp_secret = st.text_input("TOTP Secret", type="password")
    fetch_live = st.button("🔄 Fetch Angel One Positions")

if st.button("🔄 Refresh Market Scanner"):
    st.rerun()

# Live Multi-Index Scanner (15m ORB + VWAP)
st.subheader("🔍 Live Multi-Index Scanner (15-Min ORB + VWAP + RSI)")
scan_rows = []
spot_map = {}

for idx_name in ["NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]:
    res = scan_index_momentum(idx_name, target_rs=target_rs, sl_rs=sl_rs)
    if res:
        spot_map[idx_name] = res["spot"]
        scan_rows.append({
            "Index": res["index"],
            "Spot": res["spot"],
            "15m ORB High": res["orb_high"],
            "15m ORB Low": res["orb_low"],
            "VWAP": res["vwap"],
            "RSI (14)": res["rsi"],
            "ATM Strike": res["atm_strike"],
            "Signal": res["signal"]
        })

if scan_rows:
    st.dataframe(pd.DataFrame(scan_rows), use_container_width=True, hide_index=True)
else:
    st.warning("Market data abhi load nahi hua. Thodi der baad Refresh dabayein.")

# Angel One Live Positions
if fetch_live:
    headers = angel_login(api_key, client_id, pin, totp_secret)
    if headers:
        positions, err = fetch_angel_positions_and_trades(headers)
        if positions:
            st.subheader("💼 Angel One Live Positions")
            st.dataframe(pd.DataFrame(positions), use_container_width=True, hide_index=True)
        else:
            st.info(err or "Koi active position nahi mili.")
    else:
        st.error("Angel One login fail hua—apni API Key, Client ID, MPIN aur TOTP Secret check karein.")

# Local Paper Trade Log (if any)
st.subheader("📒 Paper Trade Log")
trades_df = update_open_paper_trades(spot_map)
if not trades_df.empty:
    st.dataframe(trades_df, use_container_width=True, hide_index=True)
else:
    st.caption("Yahan abhi koi local trade record nahi hai (24/7 bot ke trades Telegram par `/status` se dekhein).")
