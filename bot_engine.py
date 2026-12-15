import os
import requests
import pyotp
import yfinance as yf
import pandas as pd

INDEX_CONFIG = {
    "NIFTY": {"yf": "^NSEI", "lot": 65, "step": 50, "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "BANKNIFTY": {"yf": "^NSEBANK", "lot": 30, "step": 100, "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "FINNIFTY": {"yf": "NIFTY_FIN_SERVICE.NS", "lot": 60, "step": 50, "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "MIDCPNIFTY": {"yf": "^NSEMDCP50", "lot": 120, "step": 25, "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "SENSEX": {"yf": "^BSESN", "lot": 20, "step": 100, "target_rs": 1600, "sl_rs": 800, "exch": "BFO"},
}

LOG_FILE = "trades_log.csv"

def send_telegram_alert(token, chat_id, message):
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token.strip()}/sendMessage"
    payload = {"chat_id": str(chat_id).strip(), "text": message, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=6)
        return r.status_code == 200
    except Exception:
        return False

def calc_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def calc_intraday_vwap(today_df):
    """Aaj ke intraday session ka VWAP nikalta hai (Volume 0 hone par Typical Price mean fallback)."""
    tp = (today_df["High"] + today_df["Low"] + today_df["Close"]) / 3.0
    vol_sum = today_df["Volume"].sum() if "Volume" in today_df.columns else 0
    if vol_sum > 0:
        vwap_series = (tp * today_df["Volume"]).cumsum() / today_df["Volume"].cumsum()
    else:
        vwap_series = tp.expanding().mean()
    return round(float(vwap_series.iloc[-1]), 2)

def scan_index_momentum(index_name, target_rs=1600, sl_rs=800):
    cfg = INDEX_CONFIG[index_name]
    lot = cfg["lot"]
    req_pts = round(target_rs / lot, 2)
    sl_pts = round(sl_rs / lot, 2)

    df = yf.Ticker(cfg["yf"]).history(period="2d", interval="5m")
    if df.empty or len(df) < 15:
        return None

    df["RSI"] = calc_rsi(df["Close"], 14)
    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()

    curr_price = round(float(df["Close"].iloc[-1]), 2)
    ema9 = float(df["EMA_9"].iloc[-1])
    ema21 = float(df["EMA_21"].iloc[-1])
    ema9_3ago = float(df["EMA_9"].iloc[-4])
    ema21_3ago = float(df["EMA_21"].iloc[-4])
    rsi = round(float(df["RSI"].iloc[-1]), 2)

    recent_high = round(float(df["High"].iloc[-4:-1].max()), 2)
    recent_low = round(float(df["Low"].iloc[-4:-1].min()), 2)

    today_str = df.index[-1].strftime("%Y-%m-%d")
    today_df = df[df.index.strftime("%Y-%m-%d") == today_str]

    # 15-Minute ORB (9:15 AM - 9:30 AM ki pehli 3 candles)
    if len(today_df) >= 3:
        orb_df = today_df.iloc[:3]
        orb_high = round(float(orb_df["High"].max()), 2)
        orb_low = round(float(orb_df["Low"].min()), 2)
        orb_ready = True
    else:
        orb_high = round(float(today_df["High"].max()), 2) if not today_df.empty else curr_price
        orb_low = round(float(today_df["Low"].min()), 2) if not today_df.empty else curr_price
        orb_ready = False

    vwap = calc_intraday_vwap(today_df) if not today_df.empty else curr_price

    # Dead-range check (0.08% se 0.65% ke beech valid ORB range)
    orb_range_pct = ((orb_high - orb_low) / curr_price) * 100 if curr_price > 0 else 0
    valid_orb_range = orb_ready and (0.08 <= orb_range_pct <= 0.65)

    atm_strike = round(curr_price / cfg["step"]) * cfg["step"]

    signal = "WAIT"
    side = None

    # Setup 1: 15-Min ORB Breakout + VWAP + 9/21 EMA + RSI
    if valid_orb_range and curr_price > orb_high and curr_price > vwap and ema9 > ema21 and 55 <= rsi <= 72:
        signal = f"BUY {atm_strike} CE (15m ORB+VWAP)"
        side = "CE"
    elif valid_orb_range and curr_price < orb_low and curr_price < vwap and ema9 < ema21 and 28 <= rsi <= 45:
        signal = f"BUY {atm_strike} PE (15m ORB+VWAP)"
        side = "PE"
    # Setup 2: Fresh 9/21 EMA Crossover + 15-Min Breakout + VWAP
    elif ema9_3ago <= ema21_3ago and ema9 > ema21 and curr_price > recent_high and curr_price > vwap and 56 <= rsi <= 70:
        signal = f"BUY {atm_strike} CE (EMA+VWAP)"
        side = "CE"
    elif ema9_3ago >= ema21_3ago and ema9 < ema21 and curr_price < recent_low and curr_price < vwap and 30 <= rsi <= 44:
        signal = f"BUY {atm_strike} PE (EMA+VWAP)"
        side = "PE"

    return {
        "index": index_name, "spot": curr_price, "lot": lot,
        "req_pts": req_pts, "sl_pts": sl_pts,
        "orb_high": orb_high, "orb_low": orb_low, "vwap": vwap,
        "rsi": rsi, "atm_strike": atm_strike,
        "signal": signal, "side": side, "exch": cfg["exch"]
    }

def load_trades():
    cols = ["Date", "Time", "Mode", "Index", "Contract", "Side", "Qty", "Entry_Spot", "Exit_Spot", "Target_Pts", "SL_Pts", "PnL_Rs", "Status"]
    if os.path.exists(LOG_FILE):
        try:
            return pd.read_csv(LOG_FILE)
        except Exception:
            pass
    return pd.DataFrame(columns=cols)

def save_trades(df):
    df.to_csv(LOG_FILE, index=False)

def update_open_paper_trades(spot_map, tg_token="", tg_chat=""):
    df = load_trades()
    if df.empty:
        return df
    changed = False
    for i, row in df.iterrows():
        if row["Status"] == "OPEN":
            idx_name = row["Index"]
            curr_spot = spot_map.get(idx_name)
            if not curr_spot:
                continue
            entry_spot = float(row["Entry_Spot"])
            spot_move = (curr_spot - entry_spot) if row["Side"] == "CE" else (entry_spot - curr_spot)
            opt_pts_move = round(spot_move * 0.52, 2)
            pnl = round(opt_pts_move * int(row["Qty"]), 2)
            df.at[i, "Exit_Spot"] = curr_spot
            df.at[i, "PnL_Rs"] = pnl

            if opt_pts_move >= float(row["Target_Pts"]):
                final_pnl = round(float(row["Target_Pts"]) * int(row["Qty"]), 2)
                df.at[i, "Status"] = "TARGET HIT ✅"
                df.at[i, "PnL_Rs"] = final_pnl
                send_telegram_alert(tg_token, tg_chat, f"🎯 *TARGET HIT!* ✅\nIndex: *{idx_name} {row['Contract']}*\nProfit: *+₹{final_pnl}*")
            elif opt_pts_move <= -float(row["SL_Pts"]):
                final_loss = round(-float(row["SL_Pts"]) * int(row["Qty"]), 2)
                df.at[i, "Status"] = "SL HIT ❌"
                df.at[i, "PnL_Rs"] = final_loss
                send_telegram_alert(tg_token, tg_chat, f"🛑 *STOP-LOSS HIT!* ❌\nIndex: *{idx_name} {row['Contract']}*\nLoss: *₹{final_loss}*")
            changed = True
    if changed:
        save_trades(df)
    return df

def angel_login(api_key, client_id, pin, totp_secret):
    if not all([api_key, client_id, pin, totp_secret]):
        return None
    try:
        totp = pyotp.TOTP(totp_secret.strip()).now()
        headers = {
            "Content-Type": "application/json", "Accept": "application/json",
            "X-UserType": "USER", "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00", "X-PrivateKey": api_key.strip()
        }
        url = "https://apiconnect.angelone.in/rest/auth/angelbroking/user/v1/loginByPassword"
        res = requests.post(url, json={"clientcode": client_id.strip(), "password": pin.strip(), "totp": totp}, headers=headers, timeout=6).json()
        if res.get("status"):
            headers["Authorization"] = f"Bearer {res['data']['jwtToken']}"
            return headers
    except Exception:
        pass
    return None

def fetch_angel_positions_and_trades(headers):
    try:
        pos_url = "https://apiconnect.angelone.in/rest/secure/angelbroking/order/v1/getPosition"
        res = requests.get(pos_url, headers=headers, timeout=8).json()
        if res.get("status") and res.get("data"):
            return res["data"], None
        return [], "Aaj Angel One mein koi F&O position nahi hai."
    except Exception as e:
        return None, str(e)
