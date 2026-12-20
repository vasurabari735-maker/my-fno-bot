import os
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta, timezone

from bot_engine import (
    INDEX_CONFIG,
    scan_index_momentum,
    load_trades,
    update_open_paper_trades,
)

IST = timezone(timedelta(hours=5, minutes=30))

st.set_page_config(
    page_title="My FnO Terminal",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# Streamlit Secrets ko os.environ mein sync karein (taaki Angel One keys load hon)
for key in ["ANGEL_API_KEY", "ANGEL_CLIENT_ID", "ANGEL_PIN", "ANGEL_TOTP_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]:
    if key not in os.environ and key in st.secrets:
        os.environ[key] = str(st.secrets[key])

# Custom Dark Trading Terminal CSS
st.markdown(
    """
    <style>
    .stApp {
        background-color: #0b0e14;
        color: #e6edf3;
    }
    .kpi-card {
        background: #131823;
        border: 1px solid #222938;
        border-radius: 12px;
        padding: 16px 18px;
        margin-bottom: 12px;
    }
    .kpi-label {
        font-size: 0.78rem;
        color: #8b949e;
        text-transform: uppercase;
        letter-spacing: 0.5px;
        margin-bottom: 4px;
    }
    .kpi-value {
        font-size: 1.55rem;
        font-weight: 700;
        color: #f0f6fc;
    }
    .idx-card {
        background: #131823;
        border: 1px solid #222938;
        border-radius: 12px;
        padding: 14px 16px;
        margin-bottom: 12px;
    }
    .idx-title {
        font-size: 1.05rem;
        font-weight: 700;
        color: #f0f6fc;
        display: flex;
        justify-content: space-between;
        align-items: center;
    }
    .badge-wait {
        background: #21262d;
        color: #8b949e;
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 0.72rem;
        font-weight: 600;
    }
    .badge-ce {
        background: rgba(16, 185, 129, 0.15);
        color: #10b981;
        border: 1px solid rgba(16, 185, 129, 0.4);
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 0.72rem;
        font-weight: 700;
    }
    .badge-pe {
        background: rgba(239, 68, 68, 0.15);
        color: #ef4444;
        border: 1px solid rgba(239, 68, 68, 0.4);
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 0.72rem;
        font-weight: 700;
    }
    .idx-meta {
        display: flex;
        justify-content: space-between;
        font-size: 0.82rem;
        color: #9ca3af;
        margin-top: 8px;
        padding-top: 8px;
        border-top: 1px solid #1f2633;
    }
    .green { color: #10b981 !important; }
    .red { color: #ef4444 !important; }
    </style>
    """,
    unsafe_allow_html=True,
)

# Header Bar
h_col1, h_col2 = st.columns([4, 1])
with h_col1:
    st.markdown(
        f"""
        <div style="padding: 4px 0 12px 0;">
            <span style="font-size: 1.5rem; font-weight: 800; color: #f0f6fc;">⚡ My FnO Terminal</span>
            <span style="margin-left: 10px; background: rgba(16,185,129,0.15); color: #10b981; padding: 3px 9px; border-radius: 6px; font-size: 0.72rem; font-weight: 700;">PAPER MODE</span>
            <div style="font-size: 0.8rem; color: #8b949e; margin-top: 2px;">
                15m ORB + VWAP (0.40% Filter) + 9/21 EMA + RSI &nbsp;•&nbsp; Updated {datetime.now(IST).strftime('%d %b %Y, %I:%M %p IST')}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with h_col2:
    if st.button("🔄 Refresh", use_container_width=True):
        st.rerun()

# Scan all indices
results = []
spot_map = {}
with st.spinner("Angel One se live data load ho raha hai..."):
    for idx_name, cfg in INDEX_CONFIG.items():
        res = scan_index_momentum(idx_name, target_rs=cfg["target_rs"], sl_rs=cfg["sl_rs"])
        if res:
            results.append(res)
            spot_map[idx_name] = res["spot"]

# Update open paper trades safely (tuple unpack bug fixed)
tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")
raw_trades = update_open_paper_trades(spot_map, tg_token, tg_chat)
trades_df = raw_trades[0] if isinstance(raw_trades, tuple) else raw_trades
if not isinstance(trades_df, pd.DataFrame):
    trades_df = load_trades()

# KPI Calculations
today_str = datetime.now(IST).strftime("%Y-%m-%d")
today_df = trades_df[trades_df["Date"] == today_str] if not trades_df.empty and "Date" in trades_df.columns else pd.DataFrame()
total_pnl = float(pd.to_numeric(today_df["PnL_Rs"], errors="coerce").sum()) if not today_df.empty and "PnL_Rs" in today_df.columns else 0.0
total_trades = len(today_df)
wins = len(today_df[today_df["Status"].astype(str).str.contains("TARGET", na=False)]) if not today_df.empty else 0
closed = len(today_df[today_df["Status"].astype(str).str.contains("HIT", na=False)]) if not today_df.empty else 0
win_rate = round((wins / closed) * 100, 1) if closed > 0 else 0.0
active_signals = sum(1 for r in results if r["side"] in ("CE", "PE"))

pnl_cls = "green" if total_pnl >= 0 else "red"
pnl_sign = "+" if total_pnl > 0 else ""

# Top KPI Cards
k1, k2, k3, k4 = st.columns(4)
with k1:
    st.markdown(f'<div class="kpi-card"><div class="kpi-label">Today\'s P&amp;L</div><div class="kpi-value {pnl_cls}">{pnl_sign}₹{total_pnl:,.2f}</div></div>', unsafe_allow_html=True)
with k2:
    st.markdown(f'<div class="kpi-card"><div class="kpi-label">Trades Today</div><div class="kpi-value">{total_trades} / 10</div></div>', unsafe_allow_html=True)
with k3:
    st.markdown(f'<div class="kpi-card"><div class="kpi-label">Win Rate</div><div class="kpi-value">{win_rate}%</div></div>', unsafe_allow_html=True)
with k4:
    st.markdown(f'<div class="kpi-card"><div class="kpi-label">Active Signals</div><div class="kpi-value">{active_signals}</div></div>', unsafe_allow_html=True)

# Live Multi-Index Scanner Grid
st.markdown("### 📡 Live Multi-Index Scanner")
if not results:
    st.warning("Market data abhi load nahi hua. Streamlit Secrets mein Angel One keys check karein ya market hours mein Refresh dabayein.")
else:
    cols = st.columns(2)
    for i, r in enumerate(results):
        with cols[i % 2]:
            if r["side"] == "CE":
                badge = f'<span class="badge-ce">BUY {r["atm_strike"]} CE</span>'
            elif r["side"] == "PE":
                badge = f'<span class="badge-pe">BUY {r["atm_strike"]} PE</span>'
            else:
                badge = '<span class="badge-wait">WAIT</span>'

            vwap_dist = r.get("vwap_dist_pct", 0.0)
            ltp_line = ""
            if r.get("opt_ltp") and r.get("req_capital"):
                ltp_line = f'<div style="margin-top:6px; font-size:0.8rem; color:#10b981;">Live Opt LTP: ₹{r["opt_ltp"]} &nbsp;|&nbsp; Capital: ₹{r["req_capital"]:,.0f}</div>'

            st.markdown(
                f"""
                <div class="idx-card">
                    <div class="idx-title">
                        <span>{r["index"]} &nbsp;<span style="color:#8b949e; font-weight:500; font-size:0.9rem;">{r["spot"]:,.2f}</span></span>
                        {badge}
                    </div>
                    <div class="idx-meta">
                        <span>VWAP: <b style="color:#e6edf3;">{r["vwap"]:,.2f}</b> ({vwap_dist}%)</span>
                        <span>RSI: <b style="color:#e6edf3;">{r["rsi"]}</b></span>
                        <span>Lot: <b style="color:#e6edf3;">{r["lot"]}</b></span>
                    </div>
                    <div class="idx-meta" style="margin-top:4px; padding-top:4px; border-top:none;">
                        <span>ORB H: {r["orb_high"]:,.2f}</span>
                        <span>ORB L: {r["orb_low"]:,.2f}</span>
                        <span>ATM: {r["atm_strike"]}</span>
                    </div>
                    {ltp_line}
                </div>
                """,
                unsafe_allow_html=True,
            )

# Paper Trade Log Table
st.markdown("### 📒 Paper Trade Log")
if not trades_df.empty:
    st.dataframe(trades_df, use_container_width=True, hide_index=True)
else:
    st.info("Abhi tak koi paper trade record nahi hua hai.")
