"""Latest prices for the app: fetched from Yahoo when the page is opened."""
from __future__ import annotations

from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
INDEX = {"^NSEI": "Nifty 50", "^BSESN": "Sensex"}
LIVE_COLUMNS = ["symbol", "live_price", "session", "prev_session", "base_session", "ret_1d", "ret_prev", "ret_2d",
                "sma50", "volume_x"]


def summarise(symbol: str, closes: pd.Series, volumes: pd.Series | None = None) -> dict | None:
    """Last price and the move over the last two sessions. Needs three closes."""
    closes = pd.to_numeric(closes, errors="coerce").dropna()
    closes = closes[closes > 0].sort_index()
    if len(closes) < 3:
        return None
    a, b, c = (float(x) for x in closes.iloc[-3:])
    vol_x = None
    if volumes is not None:
        v = pd.to_numeric(volumes, errors="coerce").reindex(closes.index)
        usual = v.iloc[-22:-2].mean()
        if len(v) >= 12 and usual > 0:
            vol_x = float(v.iloc[-2:].max() / usual)
    days = [pd.Timestamp(d).date() for d in closes.index[-3:]]
    return {
        "symbol": symbol, "live_price": round(c, 2), "session": days[2], "prev_session": days[1], "base_session": days[0],
        "ret_1d": (c / b - 1) * 100, "ret_prev": (b / a - 1) * 100, "ret_2d": (c / a - 1) * 100,
        "sma50": float(closes.iloc[-50:].mean()) if len(closes) >= 50 else None, "volume_x": vol_x,
    }


def fetch_live(symbols: list[str], batch: int = 120) -> pd.DataFrame:
    """One bulk download per batch. Stocks that fail are simply missing from the result."""
    import yfinance as yf

    rows = []
    # A tiny first request: if Yahoo is down, use saved prices at once instead of retrying 500 stocks.
    chunks = [symbols[:3]] + [symbols[i : i + batch] for i in range(3, len(symbols), batch)]
    for n, chunk in enumerate(chunks):
        if n == 1 and not any(rows):
            break
        try:
            data = yf.download(chunk, period="4mo", interval="1d", group_by="ticker", auto_adjust=True,
                               threads=True, progress=False)
        except Exception as exc:  # Yahoo can refuse a request; the app then uses saved prices
            print(f"Live price batch failed: {exc}")
            continue
        if data is None or data.empty:
            continue
        found = set(data.columns.get_level_values(0)) if isinstance(data.columns, pd.MultiIndex) else set()
        for sym in chunk:
            if sym in found:
                rows.append(summarise(sym, data[sym]["Close"], data[sym].get("Volume")))
            elif len(chunk) == 1 and "Close" in data:
                rows.append(summarise(sym, data["Close"], data.get("Volume")))
    return finish([r for r in rows if r])


def from_history(history: pd.DataFrame) -> pd.DataFrame:
    """Same result from the closes saved by the daily update."""
    rows = [summarise(s, d.set_index("date")["close"], d.set_index("date")["volume"]) for s, d in history.groupby("symbol")]
    return finish([r for r in rows if r])


def finish(rows: list[dict]) -> pd.DataFrame:
    """Drop stocks whose last trade is older than the market's latest session, so old moves never look new."""
    if not rows:
        return pd.DataFrame(columns=LIVE_COLUMNS)
    df = pd.DataFrame(rows)[LIVE_COLUMNS]
    stocks = df[~df["symbol"].isin(INDEX)]
    # Early in the day a few stocks trade first: use the newest date that at least 20% of stocks have reached.
    share = (stocks if len(stocks) else df)["session"].value_counts(normalize=True)
    latest = max(share[share >= 0.2].index)
    return df[df["session"] >= latest].reset_index(drop=True)


def price_label(session, now: datetime | None = None) -> str:
    now = now or datetime.now(IST)
    is_open = now.weekday() < 5 and dtime(9, 15) <= now.time() <= dtime(15, 30) and session == now.date()
    day = f"{session:%a %d %b %Y}"
    return f"Live, {day} at {now:%I:%M %p} IST" if is_open else f"Closing prices of {day}"
