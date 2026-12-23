"""Daily job: refresh company results, risk checks and saved prices in stocks.db."""
from __future__ import annotations

import io
import math
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import numpy as np
import pandas as pd
import requests
import yfinance as yf

import scoring as sc
from db import (DB_PATH, MASTER_COLUMNS, fix_quarters, get_meta, init_db, last_four, rescore_all, set_meta, upsert)

UNIVERSE_CSV = "universe.csv"
MIN_MCAP_CR = 5000.0
MIN_SUCCESS = 250  # Fewer stocks than this means Yahoo/NSE had a problem: do not publish
SESSIONS_TO_KEEP = 8
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept": "application/json,text/csv,*/*", "Accept-Language": "en-US,en;q=0.9"}
INDEX_URLS = ["https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
              "https://www.niftyindices.com/IndexConstituent/ind_niftymidsmallcap400list.csv"]

REGULATORS = [
    (r"\bbanks?\b|mortgage|credit services", "RBI"), (r"\binsurance\b", "IRDAI"), (r"\btelecom\b", "TRAI"),
    (r"\bdrug|pharma|biotech", "CDSCO / USFDA"), (r"\bhealthcare\b", "CDSCO / State Health"),
    (r"\bdefen[sc]e\b", "Ministry of Defence"), (r"\bairlines?\b|\bairports?\b", "DGCA"),
    (r"\butilities\b|\bpower\b", "CERC / SERC"), (r"\bcoal\b", "Ministry of Coal"),
    (r"\boil\b|\bgas\b|\benergy\b", "PNGRB / MoPNG"), (r"\breal estate\b", "RERA"),
]


def infer_regulator(sector: str, industry: str) -> str:
    text = f"{industry} {sector}".lower()
    return next((reg for pattern, reg in REGULATORS if re.search(pattern, text)), "SEBI")


# --- NSE lists -------------------------------------------------------------

def parse_asm(payload) -> set[str]:
    """Collect every 'symbol' value anywhere in NSE's JSON."""
    found = set()
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k.lower() == "symbol" and isinstance(v, str) and re.fullmatch(r"[A-Z0-9&\-]{1,20}", v.strip().upper()):
                found.add(v.strip().upper() + ".NS")
            else:
                found |= parse_asm(v)
    elif isinstance(payload, list):
        for item in payload:
            found |= parse_asm(item)
    return found


def fetch_nse_asm_symbols() -> set[str] | None:
    """Surveillance list, or None when NSE could not be read. None must never be treated as 'no stocks'."""
    session = requests.Session()
    session.headers.update(UA)
    try:
        session.get("https://www.nseindia.com/reports/asm", timeout=10)  # NSE sets cookies here first
    except requests.RequestException:
        pass
    for url in ("https://www.nseindia.com/api/reportASM", "https://www.nseindia.com/api/report-asm?index=equities"):
        try:
            resp = session.get(url, timeout=10)
            symbols = parse_asm(resp.json()) if resp.ok else set()
            if symbols:
                return symbols
        except (requests.RequestException, ValueError):
            continue
    return None


def load_asm(conn) -> set[str]:
    """Today's list; else the last good one for up to 7 days; else empty and marked 'not checked'."""
    symbols, now = fetch_nse_asm_symbols(), datetime.now(timezone.utc)
    if symbols:
        set_meta(conn, asm_status="ok", asm_checked_at=now.isoformat(), asm_symbols=",".join(sorted(symbols)))
        return symbols
    meta = get_meta(conn)
    if meta.get("asm_checked_at") and now - datetime.fromisoformat(meta["asm_checked_at"]) < timedelta(days=7):
        return set(meta.get("asm_symbols", "").split(",")) - {""}
    set_meta(conn, asm_status="not checked")
    return set()


def fetch_all_nse_candidates() -> pd.DataFrame:
    frames = []
    for url in INDEX_URLS:
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            if "Series" in df:
                df = df[df["Series"] == "EQ"]
            frames.append(pd.DataFrame({
                "symbol": df["Symbol"].astype(str).str.strip().str.upper() + ".NS", "name": df["Company Name"],
                "sector": df["Industry"], "isin": df["ISIN Code"] if "ISIN Code" in df else None}))
        except Exception as exc:
            print(f"Warning: could not read {url}: {exc}")
    try:
        frames.append(pd.read_csv(UNIVERSE_CSV)[["symbol", "name", "sector"]])
    except Exception as exc:
        print(f"Warning: could not read {UNIVERSE_CSV}: {exc}")
    if not frames:
        return pd.DataFrame(columns=["symbol", "name", "sector", "isin"])
    out = pd.concat(frames, ignore_index=True)
    # Index files carry DUMMY placeholder rows during demergers
    out = out[out["symbol"].str.endswith(".NS") & ~out["symbol"].str.startswith("DUMMY")]
    return out.drop_duplicates("symbol").reset_index(drop=True)


# --- One stock -------------------------------------------------------------

@lru_cache(maxsize=None)
def inr_rate(currency: str) -> float:
    if currency == "INR":
        return 1.0
    try:
        return float(yf.Ticker(f"{currency}INR=X").history(period="5d")["Close"].dropna().iloc[-1])
    except Exception:
        return math.nan


def pick(df, keys: list[str], col) -> float:
    if df is None or df.empty or col not in df.columns:
        return math.nan
    for key in keys:
        if key in df.index and sc.has(df.loc[key, col]):
            return float(df.loc[key, col])
    return math.nan


def pct(x) -> float:
    return sc.num(x) * 100


def build_quarters(symbol: str, stmt, rate: float) -> list[dict]:
    if stmt is None or stmt.empty or math.isnan(rate):
        return []
    rows = []
    for col in sorted(stmt.columns, reverse=True)[:6]:
        scale = rate / 1e7
        pat = pick(stmt, ["Net Income", "Net Income Common Stockholders"], col) * scale
        sales = pick(stmt, ["Total Revenue", "Operating Revenue"], col) * scale
        if math.isnan(pat) and math.isnan(sales):
            continue
        other = pick(stmt, ["Other Non Operating Income Expenses", "Other Income Expense", "Special Income Charges"], col) * scale
        rows.append({
            "symbol": symbol, "quarter_date": pd.Timestamp(col).strftime("%Y-%m-%d"), "sales_cr": sales,
            "ebitda_cr": pick(stmt, ["EBITDA", "Normalized EBITDA", "Operating Income"], col) * scale, "pat_cr": pat,
            "net_profit_margin_pct": math.nan, "onetime_cash_cr": 0.0 if math.isnan(other) else other,
            "onetime_to_pat_pct": other / pat * 100 if pat > 0 and not math.isnan(other) else 0.0,
        })
    return fix_quarters(pd.DataFrame(rows)).to_dict("records") if rows else []


def yearly_ratios(tk) -> dict:
    inc, cf, bs = tk.income_stmt, tk.cashflow, tk.balance_sheet
    out = {"roce": math.nan, "ocf_to_pat_ratio": math.nan, "pat_3y_avg": math.nan}
    if inc is None or inc.empty:
        return out
    if bs is not None and not bs.empty:
        employed = pick(bs, ["Total Assets"], bs.columns[0]) - pick(bs, ["Current Liabilities"], bs.columns[0])
        ebit = pick(inc, ["EBIT", "Operating Income"], inc.columns[0])
        if employed > 0:
            out["roce"] = ebit / employed * 100
    pats = [(c, pick(inc, ["Net Income"], c)) for c in inc.columns[:3]]
    pats = [(c, p) for c, p in pats if not math.isnan(p)]
    if len(pats) >= 2:
        out["pat_3y_avg"] = float(np.mean([p for _, p in pats]))
    # Only compare years where both cash flow and profit are known
    pairs = [(pick(cf, ["Operating Cash Flow", "Total Cash From Operating Activities"], c), p) for c, p in pats]
    pairs = [(o, p) for o, p in pairs if not math.isnan(o)]
    if pairs and sum(p for _, p in pairs) > 0:
        out["ocf_to_pat_ratio"] = sum(o for o, _ in pairs) / sum(p for _, p in pairs)
    return out


def fetch_and_store_symbol(symbol: str, conn, asm_set: set[str], fallback_name="", fallback_sector="", isin=None,
                           min_mcap_cr: float = MIN_MCAP_CR, force_include: bool = False) -> bool:
    """Returns False if Yahoo does not know the stock, or it is below the size limit (unless force_include)."""
    symbol = symbol.strip().upper()
    if not symbol.endswith((".NS", ".BO")):
        symbol += ".NS"
    tk = yf.Ticker(symbol)
    info = tk.info or {}
    price = sc.num(info.get("currentPrice") or info.get("regularMarketPrice"))
    mcap_cr = sc.num(info.get("marketCap")) / 1e7
    if math.isnan(price) or (not force_include and not mcap_cr >= min_mcap_cr):
        return False

    sector = info.get("sector") or fallback_sector or "Diversified"
    industry = info.get("industry") or ""
    inst = pct(info.get("heldPercentInstitutions"))
    rate = inr_rate(info.get("financialCurrency") or "INR")  # Infosys and a few others report in dollars

    hist = tk.history(period="1y")
    closes = hist["Close"].dropna() if not hist.empty else pd.Series(dtype=float)
    splits = hist["Stock Splits"] if "Stock Splits" in hist else pd.Series(dtype=float)
    actions = tk.actions
    if actions is not None and not actions.empty and "Stock Splits" in actions:
        splits = actions.loc[actions.index >= pd.Timestamp.now(tz=actions.index.tz) - pd.DateOffset(months=18), "Stock Splits"]

    quarters = build_quarters(symbol, tk.quarterly_income_stmt, rate)
    pat_ttm, onetime = last_four(pd.DataFrame(quarters)) if quarters else (math.nan, math.nan)
    year = yearly_ratios(tk)
    pe = sc.num(info.get("trailingPE"))

    rec = {
        "symbol": symbol, "name": info.get("longName") or info.get("shortName") or fallback_name or symbol[:-3],
        "sector": sector, "industry": industry, "isin": isin if isinstance(isin, str) else None,
        "regulator": infer_regulator(sector, industry), "notes": "",
        "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "price": price, "market_cap_cr": mcap_cr,
        "pb": sc.num(info.get("priceToBook")), "bvps": sc.num(info.get("bookValue")),
        "eps": sc.reliable_eps(price, pe, mcap_cr, pat_ttm), "roe": pct(info.get("returnOnEquity")),
        "roce": year["roce"], "ocf_to_pat_ratio": year["ocf_to_pat_ratio"], "pat_ttm_cr": pat_ttm,
        "pat_3y_avg_cr": year["pat_3y_avg"] * rate / 1e7, "onetime_4q_pct": onetime,
        "debt_to_equity": sc.num(info.get("debtToEquity")) / 100, "sales_growth_yoy": pct(info.get("revenueGrowth")),
        "pat_growth_yoy": pct(info.get("earningsGrowth")), "fii_dii_pct": inst,
        "price_return_1y": (closes.iloc[-1] / closes.iloc[0] - 1) * 100 if len(closes) > 200 else math.nan,
        "circuit_days": int((closes.pct_change().abs() >= 0.095).sum()),
        "split_bonus_18m": int((splits > 0).sum()), "auto_asm_flag": int(symbol in asm_set),
        "auto_hype_flag": int(sc.is_hype(str(info.get("longBusinessSummary") or ""), sector, mcap_cr, pe, inst)),
        "analyst_target": sc.num(info.get("targetMeanPrice")), "analyst_count": sc.num(info.get("numberOfAnalystOpinions")),
        "sma50": closes.iloc[-50:].mean() if len(closes) >= 50 else math.nan,
        "sma200": closes.iloc[-200:].mean() if len(closes) >= 200 else math.nan,
        "high_52w": closes.max() if len(closes) else math.nan, "low_52w": closes.min() if len(closes) else math.nan,
    }
    rec.update(sc.evaluate(rec))
    upsert(conn, "stocks_master", [{k: rec.get(k) for k in MASTER_COLUMNS}])
    upsert(conn, "quarterly_financials", quarters)
    recent = hist.loc[closes.index].tail(SESSIONS_TO_KEEP) if len(closes) else pd.DataFrame()
    conn.execute("DELETE FROM price_history WHERE symbol = ?", (symbol,))
    upsert(conn, "price_history", [{"symbol": symbol, "date": f"{d:%Y-%m-%d}", "close": float(r["Close"]), "volume": float(r["Volume"])}
                                   for d, r in recent.iterrows()])
    conn.commit()
    return True


# --- Everything ------------------------------------------------------------

def main() -> int:
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    asm = load_asm(conn)
    todo = fetch_all_nse_candidates()
    print(f"Surveillance list: {get_meta(conn).get('asm_status')} ({len(asm)} stocks). Scanning {len(todo)} stocks...")

    saved = 0
    for i, row in enumerate(todo.to_dict("records"), 1):
        for attempt in (1, 2):
            try:
                saved += fetch_and_store_symbol(row["symbol"], conn, asm, row.get("name") or "", row.get("sector") or "", row.get("isin"))
                break
            except Exception as exc:
                conn.rollback()
                print(f"{row['symbol']} attempt {attempt}: {exc}")
                time.sleep(5)
        if i % 50 == 0:
            print(f"{i}/{len(todo)} scanned, {saved} saved")
        time.sleep(0.25)

    if saved < MIN_SUCCESS:
        conn.close()
        print(f"Only {saved} stocks updated: something is wrong, so this run is marked as failed and will not be published.")
        return 1

    stale = (datetime.now(timezone.utc) - timedelta(days=15)).strftime("%Y-%m-%d")
    conn.execute("DELETE FROM stocks_master WHERE market_cap_cr < ? OR last_updated < ?", (MIN_MCAP_CR, stale))
    for table in ("quarterly_financials", "price_history"):
        conn.execute(f"DELETE FROM {table} WHERE symbol NOT IN (SELECT symbol FROM stocks_master)")
    set_meta(conn, last_full_update=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), stocks_saved=saved)
    rescore_all(conn)
    conn.execute("VACUUM")
    conn.close()
    print(f"Done: {saved} stocks saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
