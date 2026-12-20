import os
import pandas as pd
from datetime import datetime, timedelta, timezone
from bot_engine import (
    INDEX_CONFIG,
    MAX_VWAP_DIST_PCT,
    fetch_angel_candles,
    calc_rsi,
    send_telegram_alert,
)

IST = timezone(timedelta(hours=5, minutes=30))
BACKTEST_DAYS = 60  # Angel One 5-min data: lagbhag 60-90 din tak mil jata hai


def run_backtest(index_name, days=BACKTEST_DAYS, max_trades_day=10):
    cfg = INDEX_CONFIG[index_name]
    lot = cfg["lot"]
    target_pts = round(cfg["target_rs"] / lot, 2)
    sl_pts = round(cfg["sl_rs"] / lot, 2)

    df = fetch_angel_candles(cfg["exch_spot"], cfg["token"], interval="FIVE_MINUTE", days=days)
    if df.empty or len(df) < 30:
        return {"index": index_name, "trades": 0, "wins": 0, "losses": 0, "pnl": 0, "win_rate": 0}

    df["RSI"] = calc_rsi(df["Close"], 14)
    df["EMA_9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA_21"] = df["Close"].ewm(span=21, adjust=False).mean()
    df["Date"] = df.index.strftime("%Y-%m-%d")

    trades = []

    for date_str, day_df in df.groupby("Date"):
        if len(day_df) < 6:
            continue

        # 15-min ORB (pehli 3 five-minute candles)
        orb_df = day_df.iloc[:3]
        orb_high = float(orb_df["High"].max())
        orb_low = float(orb_df["Low"].min())

        # Intraday VWAP series
        tp = (day_df["High"] + day_df["Low"] + day_df["Close"]) / 3.0
        vol_sum = day_df["Volume"].sum() if "Volume" in day_df.columns else 0
        if vol_sum > 0:
            vwap_s = (tp * day_df["Volume"]).cumsum() / day_df["Volume"].cumsum()
        else:
            vwap_s = tp.expanding().mean()

        day_trades = 0
        open_trade = None

        for i in range(3, len(day_df)):
            row = day_df.iloc[i]
            curr_price = float(row["Close"])
            curr_high = float(row["High"])
            curr_low = float(row["Low"])
            vwap = float(vwap_s.iloc[i])
            ema9 = float(row["EMA_9"])
            ema21 = float(row["EMA_21"])
            rsi = float(row["RSI"]) if pd.notna(row["RSI"]) else 50.0

            # Open trade exit check (0.52 delta estimate)
            if open_trade:
                if open_trade["side"] == "CE":
                    fav_move = (curr_high - open_trade["entry"]) * 0.52
                    adv_move = (curr_low - open_trade["entry"]) * 0.52
                else:
                    fav_move = (open_trade["entry"] - curr_low) * 0.52
                    adv_move = (open_trade["entry"] - curr_high) * 0.52

                if adv_move <= -sl_pts:
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "LOSS", "pnl": -cfg["sl_rs"]})
                    open_trade = None
                elif fav_move >= target_pts:
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "WIN", "pnl": cfg["target_rs"]})
                    open_trade = None
                elif i == len(day_df) - 1:
                    # EOD square-off
                    close_move = (curr_price - open_trade["entry"]) if open_trade["side"] == "CE" else (open_trade["entry"] - curr_price)
                    pnl = round(close_move * 0.52 * lot, 2)
                    trades.append({"date": date_str, "side": open_trade["side"], "result": "WIN" if pnl > 0 else "LOSS", "pnl": pnl})
                    open_trade = None
                continue

            if day_trades >= max_trades_day:
                continue

            # VWAP distance & ORB range filters
            vwap_dist_pct = abs(curr_price - vwap) / vwap * 100 if vwap > 0 else 0
            orb_range_pct = ((orb_high - orb_low) / curr_price) * 100 if curr_price > 0 else 0
            if vwap_dist_pct > MAX_VWAP_DIST_PCT or not (0.08 <= orb_range_pct <= 0.65):
                continue

            # Entry check (Setup 1: 15m ORB+VWAP, Setup 2: Fresh EMA+VWAP)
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
    pnl = round(sum(t["pnl"] for t in trades), 2)
    win_rate = round((wins / total) * 100, 1) if total > 0 else 0.0

    return {
        "index": index_name,
        "trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "pnl": pnl,
    }


def main():
    lines = [f"📊 *Backtest Report (Last {BACKTEST_DAYS} Days)*\n"]
    grand_trades = 0
    grand_wins = 0
    grand_pnl = 0.0

    for idx in INDEX_CONFIG.keys():
        res = run_backtest(idx)
        grand_trades += res["trades"]
        grand_wins += res["wins"]
        grand_pnl += res["pnl"]
        lines.append(
            f"*{idx}*: {res['trades']} trades | "
            f"Win: {res['wins']} | Loss: {res['losses']} | "
            f"WR: *{res['win_rate']}%* | P&L: *₹{res['pnl']}*"
        )

    overall_wr = round((grand_wins / grand_trades) * 100, 1) if grand_trades > 0 else 0.0
    lines.append(f"\n*TOTAL*: {grand_trades} trades | WR: *{overall_wr}%* | Net P&L: *₹{round(grand_pnl, 2)}*")
    report = "\n".join(lines)
    print(report)

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")
    if tg_token and tg_chat:
        send_telegram_alert(tg_token, tg_chat, report)


if __name__ == "__main__":
    main()
