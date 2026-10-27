import sys
import os
from datetime import datetime, timezone, timedelta

# Ensure UTF-8 output
sys.stdout.reconfigure(encoding="utf-8")

# Add project root to sys.path
sys.path.insert(0, os.path.abspath("."))

from exchange.binance_client import BinanceFuturesClient

def main():
    client = BinanceFuturesClient()
    
    # Start of day UTC (2026-10-27 00:00:00 UTC = 07:00:00 VN)
    now_utc = datetime.now(timezone.utc)
    start_of_day_utc = datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=timezone.utc)
    start_ts = int(start_of_day_utc.timestamp() * 1000)

    print(f"============================================================")
    print(f"AUDITING BINANCE FUTURES TRADES FOR TODAY: {start_of_day_utc.strftime('%Y-%m-%d')} UTC")
    print(f"Current local time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"============================================================")

    # 1. Open Positions
    positions = client.get_open_positions()
    print("\n--- 1. ACTIVE POSITIONS ---")
    active_count = 0
    total_upnl = 0.0
    for p in positions:
        amt = float(p.get("positionAmt", 0))
        if abs(amt) > 1e-6:
            active_count += 1
            upnl = float(p.get("unRealizedProfit", 0))
            total_upnl += upnl
            entry = float(p.get("entryPrice", 0))
            mark = float(p.get("markPrice", 0))
            lev = float(p.get("leverage", 1))
            side = "LONG" if amt > 0 else "SHORT"
            margin = (abs(amt) * mark) / lev
            roe = (upnl / margin * 100) if margin > 0 else 0
            print(f"• {p.get('symbol')} | {side} {lev:.0f}x | Amt: {amt} | Entry: {entry:.4f} | Mark: {mark:.4f} | uPnL: {upnl:+.2f} USDT ({roe:+.1f}% ROE) | Margin: {margin:.2f} USDT")

    print(f"-> Total Active Positions: {active_count} | Total uPnL: {total_upnl:+.2f} USDT")

    # 2. Open Orders (ALGO / STOP / TAKE_PROFIT)
    open_orders = client.client.futures_get_open_orders()
    print(f"\n--- 2. OPEN ORDERS ({len(open_orders)} orders) ---")
    for o in open_orders:
        print(f"• {o.get('symbol')} | OrderId: {o.get('orderId')} | Type: {o.get('type')} | Side: {o.get('side')} | Price: {o.get('price')} | StopPrice: {o.get('stopPrice')} | OrigQty: {o.get('origQty')}")

    # 3. Income history today (PnL, Commission, Funding)
    income = client.client.futures_income_history(startTime=start_ts, limit=100)
    print(f"\n--- 3. INCOME HISTORY ({len(income)} items) ---")
    by_symbol = {}
    total_realized = 0.0
    total_comm = 0.0
    total_funding = 0.0

    for inc in income:
        sym = inc.get("symbol", "UNKNOWN")
        itype = inc.get("incomeType")
        val = float(inc.get("income", 0))
        if sym not in by_symbol:
            by_symbol[sym] = {"REALIZED_PNL": 0.0, "COMMISSION": 0.0, "FUNDING_FEE": 0.0, "fills": 0}
        
        if itype == "REALIZED_PNL":
            by_symbol[sym]["REALIZED_PNL"] += val
            by_symbol[sym]["fills"] += 1
            total_realized += val
        elif itype == "COMMISSION":
            by_symbol[sym]["COMMISSION"] += val
            total_comm += val
        elif itype == "FUNDING_FEE":
            by_symbol[sym]["FUNDING_FEE"] += val
            total_funding += val

    net_total = total_realized + total_comm + total_funding
    print(f"Total Realized: {total_realized:+.4f} USDT | Commission: {total_comm:+.4f} USDT | Funding: {total_funding:+.4f} USDT")
    print(f"-> NET REALIZED TODAY: {net_total:+.4f} USDT")

    print("\nBreakdown by Symbol:")
    for sym, d in sorted(by_symbol.items()):
        net = d["REALIZED_PNL"] + d["COMMISSION"] + d["FUNDING_FEE"]
        print(f"• {sym:10s} | Realized: {d['REALIZED_PNL']:+7.4f} | Comm: {d['COMMISSION']:+7.4f} | Fund: {d['FUNDING_FEE']:+7.4f} | Net: {net:+7.4f} | Fills: {d['fills']}")

    # 4. Account Trades today
    trades = client.client.futures_account_trades(startTime=start_ts, limit=100)
    print(f"\n--- 4. ACCOUNT TRADES TODAY ({len(trades)} fills) ---")
    for t in trades:
        dt = datetime.fromtimestamp(t["time"] / 1000, tz=timezone(timedelta(hours=7)))
        pnl = float(t.get("realizedPnl", 0))
        print(f"• {dt.strftime('%H:%M:%S')} | {t['symbol']:10s} | Side: {t['side']:4s} | Price: {float(t['price']):.4f} | Qty: {float(t['qty'])} | PnL: {pnl:+7.4f} | Comm: {float(t['commission']):.4f}")

if __name__ == "__main__":
    main()
