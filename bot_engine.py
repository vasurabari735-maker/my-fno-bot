import os
import time
import requests
import pyotp
import numpy as np
import pandas as pd
from datetime import datetime, timedelta, timezone
from SmartApi import SmartConnect

IST = timezone(timedelta(hours=5, minutes=30))
TRADES_FILE = "paper_trades.csv"

# Angel One SmartAPI credentials (Render Environment Variables)
API_KEY = os.environ.get("ANGEL_API_KEY", "").strip()
CLIENT_CODE = os.environ.get("ANGEL_CLIENT_ID", os.environ.get("ANGEL_CLIENT_CODE", "")).strip()
PIN = os.environ.get("ANGEL_PIN", "").strip()
TOTP_SECRET = os.environ.get("ANGEL_TOTP_SECRET", "").strip()

# Setup 4.1 Global Parameters
MAX_VWAP_DIST_PCT = 0.40
MIN_ADX = 20.0
BE_TRIGGER_RS = 900.0
BE_BUFFER_RS = 100.0
DELTA_EST = 0.52

INDEX_CONFIG = {
    "NIFTY": {
        "exch_spot": "NSE",
        "token": "99926000",
        "lot": 75,
        "step": 50,
        "target_rs": 2000.0,
        "sl_rs": 800.0,
    },
    "SENSEX": {
        "exch_spot": "BSE",
        "token": "99919000",
        "lot": 20,
        "step": 100,
        "target_rs": 2000.0,
        "sl_rs": 800.0,
    },
    "BANKNIFTY": {
        "exch_spot": "NSE",
        "token": "99926009",
        "lot": 30,
        "step": 100,
        "target_rs": 2000.0,
        "sl_rs": 800.0,
    },
    "FINNIFTY": {
        "exch_spot": "NSE",
        "token": "99926037",
        "lot": 65,
        "step": 50,
        "target_rs": 2000.0,
        "sl_rs": 800.0,
    },
    "MIDCPNIFTY": {
        "exch_spot": "NSE",
        "token": "99926074",
        "lot": 120,
        "step": 25,
        "target_rs": 2000.0,
        "sl_rs": 800.0,
    },
}

_smart_api = None
_last_login_ts = 0


def get_smart_api():
    """Login to Angel One SmartAPI and cache session."""
    global _smart_api, _last_login_ts
    now = time.time()
    if _smart_api is not None and (now - _last_login_ts) < 3600 * 6:
        return _smart_api

    if not (API_KEY and CLIENT_CODE and PIN and TOTP_SECRET):
        print("Angel One env variables missing! Check ANGEL_API_KEY, ANGEL_CLIENT_ID, ANGEL_PIN, ANGEL_TOTP_SECRET.")
        return None

    try:
        smart = SmartConnect(api_key=API_KEY)
        totp = pyotp.TOTP(TOTP_SECRET).now()
        data = smart.generateSession(CLIENT_CODE, PIN, totp)
        if data and data.get("status"):
            _smart_api = smart
            _last_login_ts = now
            return _smart_api
        else:
            print(f"Angel One login failed: {data}")
    except Exception as e:
        print(f"Angel One login error: {e}")
    return None


def send_telegram_alert(token, chat_id, message):
    """Send Telegram markdown message safely."""
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": str(chat_id),
        "text": message,
        "parse_mode": "Markdown",
    }
    try:
        res = requests.post(url, json=payload, timeout=10)
        return res.status_code == 200
    except Exception as e:
        print(f"Telegram send error: {e}")
        return False


def calc_rsi(series, period=14):
    """Wilder's RSI calculation."""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return (100 - (100 / (1 + rs))).fillna(50.0)


def calc_adx(df, period=14):
    """Calculate ADX(14) for trend strength filtering."""
    high = df["High"]
    low = df["Low"]
    close = df["Close"]

    plus_dm = high.diff()
    minus_dm = -low.diff()
    plus_dm = np.where((plus_dm > minus_dm) & (plus_dm > 0), plus_dm, 0.0)
    minus_dm = np.where((minus_dm > plus_dm) & (minus_dm > 0), minus_dm, 0.0)

    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * (
        pd.Series(plus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean()
        / atr.replace(0, np.nan)
    )
    minus_di = 100 * (
        pd.Series(minus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean()
        / atr.replace(0, np.nan)
    )

    dx = 100 * ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan))
    return dx.ewm(alpha=1 / period, adjust=False).mean().fillna(0.0)


def fetch_angel_candles(exchange, symbol_token, interval="FIVE_MINUTE", days=5):
    """Fetch OHLCV historical candles from Angel One SmartAPI."""
    smart = get_smart_api()
    if smart is None:
        return pd.DataFrame()

    now_ist = datetime.now(IST)
    from_dt = (now_ist - timedelta(days=days)).strftime("%Y-%m-%d 09:15")
    to_dt = now_ist.strftime("%Y-%m-%d %H:%M")

    params = {
        "exchange": exchange,
        "symboltoken": str(symbol_token),
        "interval": interval,
        "fromdate": from_dt,
        "todate": to_dt,
    }
    try:
        resp = smart.getCandleData(params)
        if not resp or not resp.get("status") or not resp.get("data"):
            return pd.DataFrame()

        df = pd.DataFrame(
            resp["data"],
            columns=["Timestamp", "Open", "High", "Low", "Close", "Volume"],
        )
        df["Timestamp"] = pd.to_datetime(df["Timestamp"])
        df.set_index("Timestamp", inplace=True)
        for col in ["Open", "High", "Low", "Close", "Volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df.dropna(subset=["Open", "High", "Low", "Close"], inplace=True)
        return df
    except Exception as e:
        print(f"Candle fetch error ({symbol_token}): {e}")
        return pd.DataFrame()


def load_trades():
    """Load paper trades CSV with required Setup 4.1 columns."""
    cols = [
        "Date", "Time", "Mode", "Index", "Contract", "Side", "Qty",
        "Entry_Spot", "Exit_Spot", "Entry_Opt_LTP", "Exit_Opt_LTP",
        "Capital_Rs", "Target_Pts", "SL_Pts", "BE_Active", "PnL_Rs", "Status",
    ]
    if os.path.exists(TRADES_FILE):
        try:
            df = pd.read_csv(TRADES_FILE)
            for c in cols:
                if c not in df.columns:
                    df[c] = False if c == "BE_Active" else ""
            return df
        except Exception:
            pass
    return pd.DataFrame(columns=cols)


def save_trades(df):
    """Save paper trades CSV."""
    try:
        df.to_csv(TRADES_FILE, index=False)
    except Exception as e:
        print(f"Save trades error: {e}")


def scan_index_momentum(index_name, target_rs=2000.0, sl_rs=800.0):
    """
    Scan index for Setup 4.1 entry signal:
    15m ORB + VWAP (0.40% dist) + 9/21 EMA + RSI + ADX >= 20
    """
    cfg = INDEX_CONFIG.get(index_name)
    if not cfg:
        return None

    df = fetch_angel_candles(cfg["exch_spot"], cfg["token"], interval="FIVE_MINUTE", days=5)
    if df.empty or len(df) < 25:
        return None

    df["RSI"] = calc_rsi(df["Close"], 14)
    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()
    df["ADX"] = calc_adx(df, 14)
    df["Date"] = df.index.strftime("%Y-%m-%d")

    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    day_df = df[df["Date"] == today_str]
    if len(day_df) < 6:
        last_date = df["Date"].iloc[-1]
        day_df = df[df["Date"] == last_date]
        if len(day_df) < 6:
            return None

    orb_df = day_df.iloc[:3]
    orb_high = float(orb_df["High"].max())
    orb_low = float(orb_df["Low"].min())

    tp = (day_df["High"] + day_df["Low"] + day_df["Close"]) / 3.0
    vol_sum = day_df["Volume"].sum() if "Volume" in day_df.columns else 0
    if vol_sum > 0:
        vwap_s = (tp * day_df["Volume"]).cumsum() / day_df["Volume"].cumsum()
    else:
        vwap_s = tp.expanding().mean()

    row = day_df.iloc[-1]
    curr_price = float(row["Close"])
    vwap = float(vwap_s.iloc[-1])
    ema9 = float(row["EMA_9"])
    ema21 = float(row["EMA_21"])
    rsi = float(row["RSI"]) if pd.notna(row["RSI"]) else 50.0
    adx = float(row["ADX"]) if pd.notna(row["ADX"]) else 0.0

    lot = cfg["lot"]
    step = cfg["step"]
    atm_strike = int(round(curr_price / step) * step)
    req_pts = round(float(target_rs) / lot, 2)
    sl_pts = round(float(sl_rs) / lot, 2)
    vwap_dist_pct = abs(curr_price - vwap) / vwap * 100 if vwap > 0 else 0.0
    orb_range_pct = ((orb_high - orb_low) / curr_price) * 100 if curr_price > 0 else 0.0

    result = {
        "index": index_name,
        "spot": round(curr_price, 2),
        "vwap": round(vwap, 2),
        "vwap_dist_pct": round(vwap_dist_pct, 2),
        "rsi": round(rsi, 1),
        "adx": round(adx, 1),
        "lot": lot,
        "atm_strike": atm_strike,
        "req_pts": req_pts,
        "sl_pts": sl_pts,
        "opt_ltp": None,
        "req_capital": None,
        "side": None,
        "signal": None,
    }

    if adx < MIN_ADX:
        return result
    if vwap_dist_pct > MAX_VWAP_DIST_PCT or not (0.08 <= orb_range_pct <= 0.65):
        return result

    ema9_3ago = float(day_df["EMA_9"].iloc[-4]) if len(day_df) >= 4 else ema9
    ema21_3ago = float(day_df["EMA_21"].iloc[-4]) if len(day_df) >= 4 else ema21
    recent_high = float(day_df["High"].iloc[-4:-1].max())
    recent_low = float(day_df["Low"].iloc[-4:-1].min())

    if curr_price > orb_high and curr_price > vwap and ema9 > ema21 and 55 <= rsi <= 67:
        result["side"] = "CE"
        result["signal"] = "15m ORB + VWAP + EMA Bullish (CE)"
    elif curr_price < orb_low and curr_price < vwap and ema9 < ema21 and 33 <= rsi <= 45:
        result["side"] = "PE"
        result["signal"] = "15m ORB + VWAP + EMA Bearish (PE)"
    elif ema9_3ago <= ema21_3ago and ema9 > ema21 and curr_price > recent_high and curr_price > vwap and 56 <= rsi <= 67:
        result["side"] = "CE"
        result["signal"] = "Fresh EMA Cross + Breakout (CE)"
    elif ema9_3ago >= ema21_3ago and ema9 < ema21 and curr_price < recent_low and curr_price < vwap and 33 <= rsi <= 44:
        result["side"] = "PE"
        result["signal"] = "Fresh EMA Cross + Breakdown (PE)"

    return result


def update_open_paper_trades(spot_map, tg_token="", tg_chat=""):
    """
    Update open paper trades using spot_map and delta estimate (0.52).
    Includes Setup 4.1 Trailing BE @ ₹900 profit (+₹100 charge buffer).
    """
    df = load_trades()
    if df.empty or "OPEN" not in df["Status"].values:
        return df, False

    just_closed = False
    changed = False

    for i, row in df.iterrows():
        if row["Status"] != "OPEN":
            continue

        idx = row["Index"]
        if idx not in spot_map:
            continue

        curr_spot = float(spot_map[idx])
        entry_spot = float(row["Entry_Spot"])
        side = str(row["Side"])
        lot = float(row["Qty"])
        target_pts = float(row["Target_Pts"])
        sl_pts = float(row["SL_Pts"])

        raw_be = row.get("BE_Active", False)
        be_active = str(raw_be).strip().lower() == "true"

        spot_move = (curr_spot - entry_spot) if side == "CE" else (entry_spot - curr_spot)
        move_pts = round(spot_move * DELTA_EST, 2)
        curr_pnl = round(move_pts * lot, 2)

        be_trigger_pts = round(BE_TRIGGER_RS / lot, 2)
        be_buffer_pts = round(BE_BUFFER_RS / lot, 2)

        df.at[i, "Exit_Spot"] = round(curr_spot, 2)
        df.at[i, "PnL_Rs"] = curr_pnl
        changed = True

        # 1. Activate BE @ ₹900 profit (shift SL to Entry + ₹100 buffer)
        if not be_active and move_pts >= be_trigger_pts:
            df.at[i, "BE_Active"] = True
            be_active = True
            send_telegram_alert(
                tg_token,
                tg_chat,
                f"🛡️ *BE ACTIVATED (₹900+ Profit)*\n"
                f"{idx} `{row['Contract']}` ka SL ab *Entry + ₹100* par shift ho gaya hai!",
            )

        # 2. Check Target Hit
        if move_pts >= target_pts:
            final_pnl = round(target_pts * lot, 2)
            df.at[i, "PnL_Rs"] = final_pnl
            df.at[i, "Status"] = "TARGET HIT 🎯"
            just_closed = True
            send_telegram_alert(
                tg_token,
                tg_chat,
                f"🎯 *TARGET HIT! (Setup 4.1)*\n"
                f"{idx} `{row['Contract']}`\n"
                f"Profit: *+₹{final_pnl:,.0f}*",
            )
            continue

        # 3. Check SL / BE Buffer Exit
        eff_sl_pts = be_buffer_pts if be_active else -sl_pts
        if move_pts <= eff_sl_pts:
            if be_active:
                df.at[i, "PnL_Rs"] = BE_BUFFER_RS
                df.at[i, "Status"] = "BE EXIT 🛡️"
                send_telegram_alert(
                    tg_token,
                    tg_chat,
                    f"🛡️ *BE EXIT (Charges Covered)*\n"
                    f"{idx} `{row['Contract']}`\n"
                    f"Exit P&L: *+₹{int(BE_BUFFER_RS)}* (Brokerage cover!)",
                )
            else:
                final_loss = -round(sl_pts * lot, 2)
                df.at[i, "PnL_Rs"] = final_loss
                df.at[i, "Status"] = "SL HIT 🔴"
                send_telegram_alert(
                    tg_token,
                    tg_chat,
                    f"🔴 *SL HIT*\n"
                    f"{idx} `{row['Contract']}`\n"
                    f"Loss: *₹{final_loss:,.0f}*",
                )
            just_closed = True

    if changed:
        save_trades(df)

    return df, just_closed
