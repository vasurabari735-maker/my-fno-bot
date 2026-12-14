import time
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

def calc_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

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
    rsi = round(float(df["RSI"].iloc[-1]), 2)

    # First 5-min candle range of today
    today_str = df.index[-1].strftime("%Y-%m-%d")
    today_df = df[df.index.strftime("%Y-%m-%d") == today_str]
    orb_high = round(float(today_df["High"].iloc[0]), 2) if not today_df.empty else curr_price
    orb_low = round(float(today_df["Low"].iloc[0]), 2) if not today_df.empty else curr_price

    atm_strike = round(curr_price / cfg["step"]) * cfg["step"]

    signal = "WAIT (No Clear Trend)"
    side = None
    if curr_price > orb_high and ema9 > ema21 and 55 <= rsi <= 72:
        signal = f"BUY {atm_strike} CE"
        side = "CE"
    elif curr_price < orb_low and ema9 < ema21 and 28 <= rsi <= 45:
        signal = f"BUY {atm_strike} PE"
        side = "PE"

    return {
        "index": index_name, "spot": curr_price, "lot": lot,
        "req_pts": req_pts, "sl_pts": sl_pts,
        "orb_high": orb_high, "orb_low": orb_low,
        "rsi": rsi, "atm_strike": atm_strike,
        "signal": signal, "side": side, "exch": cfg["exch"]
    }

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

def place_angel_option_order(headers, exch, trading_symbol, symbol_token, qty, txn_type="BUY"):
    """Angel One SmartAPI par live market order place karta hai."""
    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/order/v1/placeOrder"
    payload = {
        "variety": "NORMAL",
        "tradingsymbol": trading_symbol,
        "symboltoken": symbol_token,
        "transactiontype": txn_type,
        "exchange": exch,
        "ordertype": "MARKET",
        "producttype": "INTRADAY",
        "duration": "DAY",
        "quantity": str(qty)
    }
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=8).json()
        return res
    except Exception as e:
        return {"status": False, "message": str(e)}
