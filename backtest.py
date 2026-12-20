import os
import time
import pandas as pd
import numpy as np
from datetime import datetime, timedelta, timezone
from bot_engine import (
    INDEX_CONFIG,
    MAX_VWAP_DIST_PCT,
    get_smart_api,
    calc_rsi,
    calc_adx,
    send_telegram_alert,
)

IST = timezone(timedelta(hours=5, minutes=30))
BACKTEST_DAYS = 365                 # Poora 1 saal
CHUNK_DAYS = 90                     # Angel One SmartAPI safe chunk size
TOP_INDICES = ["NIFTY", "SENSEX"]
MAX_TRADES_PER_DAY = 4              # Overtrading rokne ke liye max 4 trades/day
DAILY_MAX_LOSS = 1600.0             # Daily kill-switch (2 SL max)
TARGET_RS = 2000.0
SL_RS = 800.0
BE_TRIGGER_RS = 900.0               # ₹900 profit par BE activate
BE_BUFFER_RS = 100.0                # ₹100 buffer (~₹60 charges cover)
EST_CHARGE_PER_TRADE = 60.0
START_CANDLE_IDX = 6                # 9:45 AM se entry
COOLDOWN_CANDLES = 2                # 10 min cooldown
MIN_ADX = 20.0
ENABLE_TRAILING_BE = True
DELTA_EST = 0.52


def fetch_angel_candles_chunked(exchange, symbol_token, interval="FIVE_MINUTE", total_days=BACKTEST_DAYS, chunk_days=CHUNK_DAYS):
    """Fetch 1 year of 5-minute candles using 90-day chunks."""
    smart = get_smart_api()
    if smart is None:
        return pd.DataFrame()

    now_ist = datetime.now(IST)
    end_dt = now_ist
    start_limit = now_ist - timedelta(days=total_days)
    all_frames = []

    while end_dt > start_limit:
        chunk_start = max(start_limit, end_dt - timedelta(days=chunk_days))
        params = {
            "exchange": exchange,
            "symboltoken": str(symbol_token),
            "interval": interval,
            "fromdate": chunk_start.strftime("%Y-%m-%d 09:15"),
            "todate": end_dt.strftime("%Y-%m-%d %H:%M"),
        }
        try:
            resp = smart.getCandleData(params)
            if resp and resp.get("status") and resp.get("data"):
                df_c = pd.DataFrame(
                    resp["data"],
                    columns=["Timestamp", "Open", "High", "Low", "Close", "Volume"],
                )
                df_c["Timestamp"] = pd.to_datetime(df_c["Timestamp"])
                all_frames.append(df_c)
        except Exception as e:
            print(f"Chunk fetch error ({symbol_token}): {e}")

        end_dt = chunk_start - timedelta(minutes=1)
        time.sleep(0.4)

    if not all_frames:
        return pd.DataFrame()

    df = pd.concat(all_frames, ignore_index=True)
    df.drop_duplicates(subset=["Timestamp"], inplace=True)
    df.sort_values("Timestamp", inplace=True)
    df.set_index("Timestamp", inplace=True)
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df.dropna(subset=["Open", "High", "Low", "Close"], inplace=True)
    return df


def run_backtest(index_name, days=BACKTEST_DAYS, max_trades_day=MAX_TRADES_PER_DAY):
    cfg = INDEX_CONFIG[index_name]
    lot = cfg["lot"]
    target_pts = round(TARGET_RS / lot, 2)
    sl_pts = round(SL_RS / lot, 2)
    be_trigger_pts = round(BE_TRIGGER_RS / lot, 2)
    be_buffer_pts = round(BE_BUFFER_RS / lot, 2)

    df = fetch_angel_candles_chunked(cfg["exch_spot"], cfg["token"], interval="FIVE_MINUTE", total_days=days)
    if df.empty or len(df) < 30:
        return {
            "index": index_name, "trades": 0, "wins": 0, "losses": 0, "be": 0,
            "win_rate": 0.0, "gross_pnl": 0.0, "charges": 0.0, "net_pnl": 0.0,
            "raw_trades": [],
        }

    df["RSI"] = calc_rsi(df["Close"], 14)
    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()
    df["ADX"] = calc_adx(df, 14)
    df["Date"] = df.index.strftime("%Y-%m-%d")

    trades = []

    for date_str, day_df in df.groupby("Date"):
        if len(day_df) <= START_CANDLE_IDX + 2:
            continue

        orb_df = day_df.iloc[:3]
        orb_high = float(orb_df["High"].max())
        orb_low = float(orb_df["Low"].min())

        tp = (day_df["High"] + day_df["Low"] + day_df["Close"]) / 3.0
        vol_sum = day_df["Volume"].sum() if "Volume" in day_df.columns else 0
        if vol_sum > 0:
            vwap_s = (tp * day_df["Volume"]).cumsum() / day_df["Volume"].cumsum()
        else:
            vwap_s = tp.expanding().mean()

        day_trades = 0
        day_pnl = 0.0
        open_trade = None
        last_exit_idx = -99

        for i in range(START_CANDLE_IDX, len(day_df)):
            row = day_df.iloc[i]
            curr_price = float(row["Close"])
            curr_high = float(row["High"])
            curr_low = float(row["Low"])
            vwap = float(vwap_s.iloc[i])
            ema9 = float(row["EMA_9"])
            ema21 = float(row["EMA_21"])
            rsi = float(row["RSI"]) if pd.notna(row["RSI"]) else 50.0
            adx = float(row["ADX"]) if pd.notna(row["ADX"]) else 0.0

            if open_trade:
                if open_trade["side"] == "CE":
                    fav_move = (curr_high - open_trade["entry"]) * DELTA_EST
                    adv_move = (curr_low - open_trade["entry"]) * DELTA_EST
                else:
                    fav_move = (open_trade["entry"] - curr_low) * DELTA_EST
                    adv_move = (open_trade["entry"] - curr_high) * DELTA_EST

                curr_sl_pts = be_buffer_pts if open_trade["be_active"] else -sl_pts

                if adv_move <= curr_sl_pts:
                    if open_trade["be_active"]:
                        pnl = BE_BUFFER_RS
                        trades.append({"date": date_str, "index": index_name, "side": open_trade["side"], "result": "BE", "pnl": pnl})
                    else:
                        pnl = -SL_RS
                        trades.append({"date": date_str, "index": index_name, "side": open_trade["side"], "result": "LOSS", "pnl": pnl})
                    day_pnl += pnl
                    open_trade = None
                    last_exit_idx = i
                elif fav_move >= target_pts:
                    pnl = TARGET_RS
                    trades.append({"date": date_str, "index": index_name, "side": open_trade["side"], "result": "WIN", "pnl": pnl})
                    day_pnl += pnl
                    open_trade = None
                    last_exit_idx = i
                elif ENABLE_TRAILING_BE and not open_trade["be_active"] and fav_move >= be_trigger_pts:
                    open_trade["be_active"] = True
                elif i == len(day_df) - 1:
                    close_move = (curr_price - open_trade["entry"]) if open_trade["side"] == "CE" else (open_trade["entry"] - curr_price)
                    pnl = round(close_move * DELTA_EST * lot, 2)
                    res_lbl = "WIN" if pnl > 0 else ("BE" if pnl == 0 else "LOSS")
                    trades.append({"date": date_str, "index": index_name, "side": open_trade["side"], "result": res_lbl, "pnl": pnl})
                    day_pnl += pnl
                    open_trade = None
                    last_exit_idx = i
                continue

            # Daily Risk Guards
            if day_trades >= max_trades_day:
                continue
            if day_pnl <= -DAILY_MAX_LOSS:
                continue
            if (i - last_exit_idx) < COOLDOWN_CANDLES:
                continue
            if adx < MIN_ADX:
                continue

            vwap_dist_pct = abs(curr_price - vwap) / vwap * 100 if vwap > 0 else 0
            orb_range_pct = ((orb_high - orb_low) / curr_price) * 100 if curr_price > 0 else 0
            if vwap_dist_pct > MAX_VWAP_DIST_PCT or not (0.08 <= orb_range_pct <= 0.65):
                continue

            ema9_3ago = float(day_df["EMA_9"].iloc[i - 3]) if i >= 3 else ema9
            ema21_3ago = float(day_df["EMA_21"].iloc[i - 3]) if i >= 3 else ema21
            recent_high = float(day_df["High"].iloc[max(0, i - 3):i].max())
            recent_low = float(day_df["Low"].iloc[max(0, i - 3):i].min())

            side = None
            if curr_price > orb_high and curr_price > vwap and ema9 > ema21 and 55 <= rsi <= 67:
                side = "CE"
            elif curr_price < orb_low and curr_price < vwap and ema9 < ema21 and 33 <= rsi <= 45:
                side = "PE"
            elif ema9_3ago <= ema21_3ago and ema9 > ema21 and curr_price > recent_high and curr_price > vwap and 56 <= rsi <= 67:
                side = "CE"
            elif ema9_3ago >= ema21_3ago and ema9 < ema21 and curr_price < recent_low and curr_price < vwap and 33 <= rsi <= 44:
                side = "PE"

            if side:
                open_trade = {"entry": curr_price, "side": side, "be_active": False}
                day_trades += 1

    total = len(trades)
    wins = sum(1 for t in trades if t["result"] == "WIN")
    losses = sum(1 for t in trades if t["result"] == "LOSS")
    be_cnt = sum(1 for t in trades if t["result"] == "BE")
    gross_pnl = round(sum(t["pnl"] for t in trades), 2)
    charges = round(total * EST_CHARGE_PER_TRADE, 2)
    net_pnl = round(gross_pnl - charges, 2)
    win_rate = round((wins / total) * 100, 1) if total > 0 else 0.0

    return {
        "index": index_name,
        "trades": total,
        "wins": wins,
        "losses": losses,
        "be": be_cnt,
        "win_rate": win_rate,
        "gross_pnl": gross_pnl,
        "charges": charges,
        "net_pnl": net_pnl,
        "raw_trades": trades,
    }


def main():
    lines = [
        f"📊 *Setup 4.1 (Risk-Capped) — 1 Year Backtest*",
        f"Rules: NIFTY+SENSEX | ADX>={int(MIN_ADX)} | BE @₹{int(BE_TRIGGER_RS)} (+₹{int(BE_BUFFER_RS)}) | Max {MAX_TRADES_PER_DAY}/day | Max Loss -₹{int(DAILY_MAX_LOSS)}\n",
    ]
    g_trades = g_wins = g_be = 0
    g_gross = g_charges = g_net = 0.0
    all_trades = []

    for idx in TOP_INDICES:
        res = run_backtest(idx)
        g_trades += res["trades"]
        g_wins += res["wins"]
        g_be += res["be"]
        g_gross += res["gross_pnl"]
        g_charges += res["charges"]
        g_net += res["net_pnl"]
        all_trades.extend(res["raw_trades"])
        lines.append(
            f"*{idx}*: {res['trades']} trades | W:{res['wins']} L:{res['losses']} BE:{res['be']} | "
            f"WR: *{res['win_rate']}%*\n"
            f"   Gross: ₹{res['gross_pnl']:,.0f} | Chg: -₹{res['charges']:,.0f} | *Net: ₹{res['net_pnl']:,.0f}*"
        )

    overall_wr = round((g_wins / g_trades) * 100, 1) if g_trades > 0 else 0.0
    lines.append(
        f"\n*TOTAL (1 Yr)*: {g_trades} trades | BE:{g_be} | WR: *{overall_wr}%*\n"
        f"Gross: ₹{g_gross:,.0f} | Chg: -₹{g_charges:,.0f}\n"
        f"*NET P&L: ₹{g_net:,.0f}*"
    )

    if all_trades:
        t_df = pd.DataFrame(all_trades)
        t_df["net_pnl"] = t_df["pnl"] - EST_CHARGE_PER_TRADE
        daily = t_df.groupby("date").agg(
            trades=("pnl", "count"),
            net_pnl=("net_pnl", "sum"),
        ).reset_index().sort_values("date")

        daily["cum_pnl"] = daily["net_pnl"].cumsum()
        daily["peak"] = daily["cum_pnl"].cummax()
        daily["drawdown"] = daily["cum_pnl"] - daily["peak"]

        prof_days = int((daily["net_pnl"] > 0).sum())
        loss_days = int((daily["net_pnl"] < 0).sum())
        best_row = daily.loc[daily["net_pnl"].idxmax()]
        worst_row = daily.loc[daily["net_pnl"].idxmin()]
        max_dd = float(daily["drawdown"].min())
        avg_trades_day = round(float(daily["trades"].mean()), 1)

        lines.append(
            f"\n📅 *Daily Summary ({len(daily)} Active Days)*\n"
            f"Avg Trades/Day: *{avg_trades_day}*\n"
            f"Green Days: *{prof_days}* | Red Days: *{loss_days}*\n"
            f"Best Day: *{best_row['date']}* (+₹{best_row['net_pnl']:,.0f})\n"
            f"Worst Day: *{worst_row['date']}* (₹{worst_row['net_pnl']:,.0f})\n"
            f"Max Drawdown: *₹{max_dd:,.0f}*\n"
            f"\n*Last 10 Days (Net P&L):*"
        )
        for _, r in daily.tail(10).iterrows():
            lines.append(f"`{r['date']}` | {int(r['trades'])} trd | *₹{r['net_pnl']:+,.0f}*")

    report = "\n".join(lines)
    print(report)

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")
    if tg_token and tg_chat:
        send_telegram_alert(tg_token, tg_chat, report)


if __name__ == "__main__":
    main()
