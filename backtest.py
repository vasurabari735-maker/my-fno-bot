import os
import pandas as pd
from datetime import timedelta, timezone
from bot_engine import (
    INDEX_CONFIG,
    MAX_VWAP_DIST_PCT,
    fetch_angel_candles,
    calc_rsi,
    send_telegram_alert,
)

IST = timezone(timedelta(hours=5, minutes=30))
BACKTEST_DAYS = 60
TOP_INDICES = ["NIFTY", "SENSEX"]   # Best consistent net performers
MAX_TRADES_PER_DAY = 10             # Limit hata di taaki trending moves miss na hon
TARGET_RS = 2000.0                  # 1:2.5 Risk:Reward (SL ₹800, Target ₹2,000)
SL_RS = 800.0
EST_CHARGE_PER_TRADE = 60.0         # ~₹60 brokerage + STT + GST estimate
START_CANDLE_IDX = 6                # 9:45 AM se entry (pehli 6 five-min candles skip)
COOLDOWN_CANDLES = 2                # 10 min cooldown


def run_backtest(index_name, days=BACKTEST_DAYS, max_trades_day=MAX_TRADES_PER_DAY):
    cfg = INDEX_CONFIG[index_name]
    lot = cfg["lot"]
    target_pts = round(TARGET_RS / lot, 2)
    sl_pts = round(SL_RS / lot, 2)

    df = fetch_angel_candles(cfg["exch_spot"], cfg["token"], interval="FIVE_MINUTE", days=days)
    if df.empty or len(df) < 30:
        return {"index": index_name, "trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "gross_pnl": 0.0, "charges": 0.0, "net_pnl": 0.0}

    df["RSI"] = calc_rsi(df["Close"], 14)
    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()
    df["Date"] = df.index.strftime("%Y-%m-%d")

    trades = []

    for date_str, day_df in df.groupby("Date"):
        if len(day_df) <= START_CANDLE_IDX + 2:
            continue

        # 15-min ORB (9:15 - 9:30 AM)
        orb_df = day_df.iloc[:3]
        orb_high = float(orb_df["High"].max())
        orb_low = float(orb_df["Low"].min())

        # Intraday VWAP
        tp = (day_df["High"] + day_df["Low"] + day_df["Close"]) / 3.0
        vol_sum = day_df["Volume"].sum() if "Volume" in day_df.columns else 0
        if vol_sum > 0:
            vwap_s = (tp * day_df["Volume"]).cumsum() / day_df["Volume"].cumsum()
        else:
            vwap_s = tp.expanding().mean()

        day_trades = 0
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

            if open_trade:
                if open_trade["side"] == "CE":
                    fav_move = (curr_high - open_trade["entry"]) * 0.52
                    adv_move = (curr_low - open_trade["entry"]) * 0.52
                else:
                    fav_move = (open_trade["entry"] - curr_low) * 0.52
                    adv_move = (open_trade["entry"] - curr_high) * 0.52

                if adv_move <= -sl_pts:
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "LOSS", "pnl": -SL_RS})
                    open_trade = None
                    last_exit_idx = i
                elif fav_move >= target_pts:
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "WIN", "pnl": TARGET_RS})
                    open_trade = None
                    last_exit_idx = i
                elif i == len(day_df) - 1:
                    close_move = (curr_price - open_trade["entry"]) if open_trade["side"] == "CE" else (open_trade["entry"] - curr_price)
                    pnl = round(close_move * 0.52 * lot, 2)
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "WIN" if pnl > 0 else "LOSS", "pnl": pnl})
                    open_trade = None
                    last_exit_idx = i
                continue

            if day_trades >= max_trades_day:
                continue
            if (i - last_exit_idx) < COOLDOWN_CANDLES:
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
                open_trade = {"entry": curr_price, "side": side}
                day_trades += 1

    total = len(trades)
    wins = sum(1 for t in trades if t["result"] == "WIN")
    losses = total - wins
    gross_pnl = round(sum(t["pnl"] for t in trades), 2)
    charges = round(total * EST_CHARGE_PER_TRADE, 2)
    net_pnl = round(gross_pnl - charges, 2)
    win_rate = round((wins / total) * 100, 1) if total > 0 else 0.0

    return {
        "index": index_name,
        "trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "gross_pnl": gross_pnl,
        "charges": charges,
        "net_pnl": net_pnl,
    }


def main():
    lines = [
        f"📊 *1:2.5 RR Backtest ({BACKTEST_DAYS} Days)*",
        f"Rules: NIFTY+SENSEX | Start 9:45 AM | SL ₹{int(SL_RS)} / TGT ₹{int(TARGET_RS)} | ~₹{int(EST_CHARGE_PER_TRADE)} chg\n",
    ]
    g_trades = g_wins = 0
    g_gross = g_charges = g_net = 0.0

    for idx in TOP_INDICES:
        res = run_backtest(idx)
        g_trades += res["trades"]
        g_wins += res["wins"]
        g_gross += res["gross_pnl"]
        g_charges += res["charges"]
        g_net += res["net_pnl"]
        lines.append(
            f"*{idx}*: {res['trades']} trades | W:{res['wins']} L:{res['losses']} | "
            f"WR: *{res['win_rate']}%*\n"
            f"   Gross: ₹{res['gross_pnl']:,.0f} | Chg: -₹{res['charges']:,.0f} | *Net: ₹{res['net_pnl']:,.0f}*"
        )

    overall_wr = round((g_wins / g_trades) * 100, 1) if g_trades > 0 else 0.0
    lines.append(
        f"\n*TOTAL*: {g_trades} trades | WR: *{overall_wr}%*\n"
        f"Gross: ₹{g_gross:,.0f} | Chg: -₹{g_charges:,.0f}\n"
        f"*NET P&L: ₹{g_net:,.0f}*"
    )
    report = "\n".join(lines)
    print(report)

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")
    if tg_token and tg_chat:
        send_telegram_alert(tg_token, tg_chat, report)


if __name__ == "__main__":
    main()
