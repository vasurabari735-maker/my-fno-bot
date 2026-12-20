import os
import requests
import pyotp
import pandas as pd
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# Angel One Index Spot Symbol Tokens (NSE / BSE)
INDEX_CONFIG = {
    "NIFTY":      {"exch_spot": "NSE", "token": "99926000", "lot": 65,  "step": 50,  "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "BANKNIFTY":  {"exch_spot": "NSE", "token": "99926009", "lot": 30,  "step": 100, "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "FINNIFTY":   {"exch_spot": "NSE", "token": "99926037", "lot": 60,  "step": 50,  "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "MIDCPNIFTY": {"exch_spot": "NSE", "token": "99926074", "lot": 120, "step": 25,  "target_rs": 1600, "sl_rs": 800, "exch": "NFO"},
    "SENSEX":     {"exch_spot": "BSE", "token": "99919000", "lot": 20,  "step": 100, "target_rs": 1600, "sl_rs": 800, "exch": "BFO"},
}

LOG_FILE = "trades_log.csv"
MAX_VWAP_DIST_PCT = 0.40  # Spot agar VWAP se 0.40% se zyada door ho toh entry skip

# In-memory caches (Render free tier par fast chalne ke liye)
_ANGEL_SESSION = {"headers": None, "date": None}
_SCRIP_CACHE = {"df": pd.DataFrame(), "date": None}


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


def send_telegram_document(token, chat_id, file_path=LOG_FILE, caption="📊 Paper Trades Backup CSV"):
    """Telegram par trades_log.csv file directly bhejne ke liye."""
    if not token or not chat_id or not os.path.exists(file_path):
        return False
    url = f"https://api.telegram.org/bot{token.strip()}/sendDocument"
    try:
        with open(file_path, "rb") as f:
            r = requests.post(
                url,
                data={"chat_id": str(chat_id).strip(), "caption": caption},
                files={"document": (os.path.basename(file_path), f)},
                timeout=12,
            )
        return r.status_code == 200
    except Exception:
        return False


def angel_login(api_key, client_id, pin, totp_secret):
    if not all([api_key, client_id, pin, totp_secret]):
        return None
    try:
        totp = pyotp.TOTP(totp_secret.strip()).now()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1",
            "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00",
            "X-PrivateKey": api_key.strip(),
        }
        url = "https://apiconnect.angelone.in/rest/auth/angelbroking/user/v1/loginByPassword"
        res = requests.post(
            url,
            json={"clientcode": client_id.strip(), "password": pin.strip(), "totp": totp},
            headers=headers,
            timeout=8,
        ).json()
        if res.get("status") and res.get("data", {}).get("jwtToken"):
            headers["Authorization"] = f"Bearer {res['data']['jwtToken']}"
            return headers
    except Exception:
        pass
    return None


def get_angel_headers():
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if _ANGEL_SESSION["headers"] and _ANGEL_SESSION["date"] == today:
        return _ANGEL_SESSION["headers"]

    headers = angel_login(
        os.getenv("ANGEL_API_KEY", ""),
        os.getenv("ANGEL_CLIENT_ID", ""),
        os.getenv("ANGEL_PIN", ""),
        os.getenv("ANGEL_TOTP_SECRET", ""),
    )
    if headers:
        _ANGEL_SESSION["headers"] = headers
        _ANGEL_SESSION["date"] = today
    return headers


def load_option_scrip_master():
    """Din mein 1 baar Angel One OpenAPIScripMaster se sirf active index options cache karta hai."""
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if not _SCRIP_CACHE["df"].empty and _SCRIP_CACHE["date"] == today:
        return _SCRIP_CACHE["df"]

    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    try:
        res = requests.get(url, timeout=20).json()
        df = pd.DataFrame(res)
        # Filter sirf OPTIDX (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX) taaki memory light rahe
        df = df[(df["instrumenttype"] == "OPTIDX") & (df["name"].isin(INDEX_CONFIG.keys()))].copy()
        df["strike_num"] = pd.to_numeric(df["strike"], errors="coerce") / 100.0
        df["expiry_dt"] = pd.to_datetime(df["expiry"], format="%d%b%Y", errors="coerce")
        today_dt = pd.Timestamp(datetime.now(IST).date())
        df = df[df["expiry_dt"] >= today_dt].copy()
        _SCRIP_CACHE["df"] = df
        _SCRIP_CACHE["date"] = today
        return df
    except Exception:
        return pd.DataFrame()


def find_nearest_option_contract(index_name, strike, side):
    """Nearest expiry ka exact Angel One tradingsymbol aur token return karta hai."""
    df = load_option_scrip_master()
    if df.empty or not side:
        return None, None
    sub = df[
        (df["name"] == index_name)
        & (df["strike_num"] == float(strike))
        & (df["symbol"].str.endswith(side))
    ].sort_values("expiry_dt")
    if sub.empty:
        return None, None
    row = sub.iloc[0]
    return str(row["symbol"]), str(row["token"])


def fetch_angel_ltp(exchange, tradingsymbol, symbol_token):
    headers = get_angel_headers()
    if not headers or not tradingsymbol or not symbol_token:
        return None
    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/order/v1/getLtpData"
    payload = {
        "exchange": exchange,
        "tradingsymbol": tradingsymbol,
        "symboltoken": str(symbol_token),
    }
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=6).json()
        if res.get("status") and res.get("data"):
            return float(res["data"]["ltp"])
    except Exception:
        pass
    return None


def fetch_angel_candles(exchange, symbol_token, interval="FIVE_MINUTE", days=4):
    headers = get_angel_headers()
    if not headers:
        return pd.DataFrame()

    now_ist = datetime.now(IST)
    from_dt = (now_ist - timedelta(days=days)).replace(hour=9, minute=15, second=0, microsecond=0)

    payload = {
        "exchange": exchange,
        "symboltoken": symbol_token,
        "interval": interval,
        "fromdate": from_dt.strftime("%Y-%m-%d %H:%M"),
        "todate": now_ist.strftime("%Y-%m-%d %H:%M"),
    }

    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/historical/v1/getCandleData"
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=10).json()
        if not res.get("status"):
            _ANGEL_SESSION["headers"] = None
            headers = get_angel_headers()
            if headers:
                res = requests.post(url, json=payload, headers=headers, timeout=10).json()

        data = res.get("data")
        if not res.get("status") or not data:
            return pd.DataFrame()

        df = pd.DataFrame(data, columns=["Timestamp", "Open", "High", "Low", "Close", "Volume"])
        df["Timestamp"] = pd.to_datetime(df["Timestamp"])
        df.set_index("Timestamp", inplace=True)
        for col in ["Open", "High", "Low", "Close", "Volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.dropna()
    except Exception:
        return pd.DataFrame()


def calc_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))


def calc_intraday_vwap(today_df):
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

    df = fetch_angel_candles(cfg["exch_spot"], cfg["token"], interval="FIVE_MINUTE", days=4)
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
    vwap_dist_pct = abs(curr_price - vwap) / vwap * 100 if vwap > 0 else 0
    not_overextended = vwap_dist_pct <= MAX_VWAP_DIST_PCT

    orb_range_pct = ((orb_high - orb_low) / curr_price) * 100 if curr_price > 0 else 0
    valid_orb_range = orb_ready and (0.08 <= orb_range_pct <= 0.65)

    atm_strike = round(curr_price / cfg["step"]) * cfg["step"]

    signal = "WAIT"
    side = None

    # Setup 1: 15-Min ORB + VWAP + 9/21 EMA + Tight RSI + VWAP Distance Filter
    if not_overextended and valid_orb_range and curr_price > orb_high and curr_price > vwap and ema9 > ema21 and 55 <= rsi <= 67:
        signal = f"BUY {atm_strike} CE (15m ORB+VWAP)"
        side = "CE"
    elif not_overextended and valid_orb_range and curr_price < orb_low and curr_price < vwap and ema9 < ema21 and 33 <= rsi <= 45:
        signal = f"BUY {atm_strike} PE (15m ORB+VWAP)"
        side = "PE"
    # Setup 2: Fresh 9/21 EMA Crossover + 15-Min Breakout + VWAP + Tight RSI + VWAP Distance Filter
    elif not_overextended and ema9_3ago <= ema21_3ago and ema9 > ema21 and curr_price > recent_high and curr_price > vwap and 56 <= rsi <= 67:
        signal = f"BUY {atm_strike} CE (EMA+VWAP)"
        side = "CE"
    elif not_overextended and ema9_3ago >= ema21_3ago and ema9 < ema21 and curr_price < recent_low and curr_price < vwap and 33 <= rsi <= 44:
        signal = f"BUY {atm_strike} PE (EMA+VWAP)"
        side = "PE"

    # Agar signal aaye toh exact live option LTP & capital calculate karo
    opt_symbol, opt_token, opt_ltp, req_capital = None, None, None, None
    if side:
        opt_symbol, opt_token = find_nearest_option_contract(index_name, atm_strike, side)
        if opt_symbol and opt_token:
            opt_ltp = fetch_angel_ltp(cfg["exch"], opt_symbol, opt_token)
            if opt_ltp:
                req_capital = round(opt_ltp * lot, 2)

    return {
        "index": index_name, "spot": curr_price, "lot": lot,
        "req_pts": req_pts, "sl_pts": sl_pts,
        "orb_high": orb_high, "orb_low": orb_low, "vwap": vwap,
        "vwap_dist_pct": round(vwap_dist_pct, 2),
        "rsi": rsi, "atm_strike": atm_strike,
        "signal": signal, "side": side, "exch": cfg["exch"],
        "opt_symbol": opt_symbol, "opt_token": opt_token,
        "opt_ltp": opt_ltp, "req_capital": req_capital,
    }


def load_trades():
    cols = [
        "Date", "Time", "Mode", "Index", "Contract", "Side", "Qty",
        "Entry_Spot", "Exit_Spot", "Entry_Opt_LTP", "Exit_Opt_LTP",
        "Capital_Rs", "Target_Pts", "SL_Pts", "PnL_Rs", "Status"
    ]
    if os.path.exists(LOG_FILE):
        try:
            df = pd.read_csv(LOG_FILE)
            for c in cols:
                if c not in df.columns:
                    df[c] = ""
            return df
        except Exception:
            pass
    return pd.DataFrame(columns=cols)


def save_trades(df):
    df.to_csv(LOG_FILE, index=False)


def update_open_paper_trades(spot_map, tg_token="", tg_chat=""):
    df = load_trades()
    if df.empty:
        return df, False
    changed = False
    just_closed = False
    for i, row in df.iterrows():
        if row["Status"] == "OPEN":
            idx_name = row["Index"]
            curr_spot = spot_map.get(idx_name)
            if not curr_spot:
                continue

            # Real Option LTP check (agar Entry_Opt_LTP aur Contract available ho)
            opt_pts_move = None
            entry_ltp = row.get("Entry_Opt_LTP")
            if pd.notna(entry_ltp) and str(entry_ltp).strip() != "":
                try:
                    entry_ltp_val = float(entry_ltp)
                    exch = INDEX_CONFIG[idx_name]["exch"]
                    contract = str(row["Contract"])
                    # Simple contract lookup agar symbol format matches
                    strike = int(''.join(filter(str.isdigit, contract))) if any(c.isdigit() for c in contract) else None
                    if strike:
                        sym, tok = find_nearest_option_contract(idx_name, strike, row["Side"])
                        if sym and tok:
                            curr_ltp = fetch_angel_ltp(exch, sym, tok)
                            if curr_ltp:
                                opt_pts_move = round(curr_ltp - entry_ltp_val, 2)
                                df.at[i, "Exit_Opt_LTP"] = curr_ltp
                except Exception:
                    opt_pts_move = None

            # Fallback: agar live LTP na mile toh delta estimate
            if opt_pts_move is None:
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
                just_closed = True
                send_telegram_alert(tg_token, tg_chat, f"🎯 *TARGET HIT!* ✅\nIndex: *{idx_name} {row['Contract']}*\nProfit: *+₹{final_pnl}*")
            elif opt_pts_move <= -float(row["SL_Pts"]):
                final_loss = round(-float(row["SL_Pts"]) * int(row["Qty"]), 2)
                df.at[i, "Status"] = "SL HIT ❌"
                df.at[i, "PnL_Rs"] = final_loss
                just_closed = True
                send_telegram_alert(tg_token, tg_chat, f"🛑 *STOP-LOSS HIT!* ❌\nIndex: *{idx_name} {row['Contract']}*\nLoss: *₹{final_loss}*")
            changed = True
    if changed:
        save_trades(df)
    return df, just_closed


def fetch_angel_positions_and_trades(headers):
    try:
        pos_url = "https://apiconnect.angelone.in/rest/secure/angelbroking/order/v1/getPosition"
        res = requests.get(pos_url, headers=headers, timeout=8).json()
        if res.get("status") and res.get("data"):
            return res["data"], None
        return [], "Aaj Angel One mein koi F&O position nahi hai."
    except Exception as e:
        return None, str(e)
