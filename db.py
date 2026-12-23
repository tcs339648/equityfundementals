"""Database layout, upgrades and shared read helpers."""
from __future__ import annotations

import math
import re
import sqlite3
from pathlib import Path

import pandas as pd

import scoring as sc

DB_PATH = str(Path(__file__).with_name("stocks.db"))

MASTER_COLUMNS = {
    "symbol": "TEXT PRIMARY KEY", "name": "TEXT", "sector": "TEXT", "regulator": "TEXT", "notes": "TEXT",
    "last_updated": "TEXT", "price": "REAL", "market_cap_cr": "REAL", "cap_category": "TEXT", "pe": "REAL",
    "peg": "REAL", "pb": "REAL", "roe": "REAL", "roce": "REAL", "debt_to_equity": "REAL",
    "sales_growth_yoy": "REAL", "pat_growth_yoy": "REAL", "price_return_1y": "REAL", "ocf_to_pat_ratio": "REAL",
    "fii_dii_pct": "REAL", "split_bonus_18m": "INTEGER", "auto_hype_flag": "INTEGER", "auto_asm_flag": "INTEGER",
    "fair_value": "REAL", "upside_pct": "REAL", "score": "INTEGER", "verdict": "TEXT", "veto_reasons": "TEXT",
    # Added in version 2
    "industry": "TEXT", "isin": "TEXT", "eps": "REAL", "bvps": "REAL", "fair_pe": "REAL", "pat_ttm_cr": "REAL",
    "pat_3y_avg_cr": "REAL", "onetime_4q_pct": "REAL", "circuit_days": "INTEGER", "analyst_target": "REAL",
    "analyst_count": "INTEGER", "sma50": "REAL", "sma200": "REAL", "high_52w": "REAL", "low_52w": "REAL",
    "model_note": "TEXT",
}
CALCULATED = ["pe", "peg", "fair_pe", "fair_value", "upside_pct", "score", "verdict", "veto_reasons", "model_note"]
QUARTER_COLUMNS = ["symbol", "quarter_date", "sales_cr", "ebitda_cr", "pat_cr", "net_profit_margin_pct",
                   "onetime_cash_cr", "onetime_to_pat_pct"]


def clean(v):
    """nan -> NULL, numpy -> plain Python, floats rounded for storage."""
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float):
        return round(v, 4) if math.isfinite(v) else None
    return v


def upsert(conn: sqlite3.Connection, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0])
    conn.executemany(
        f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [[clean(r.get(c)) for c in cols] for r in rows],
    )


def set_meta(conn, **values) -> None:
    conn.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in values.items()])


def get_meta(conn) -> dict:
    return dict(conn.execute("SELECT key, value FROM meta").fetchall())


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables, or upgrade a version 1 stocks.db in place."""
    conn.execute(f"CREATE TABLE IF NOT EXISTS stocks_master ({', '.join(f'{k} {t}' for k, t in MASTER_COLUMNS.items())})")
    conn.execute("""CREATE TABLE IF NOT EXISTS quarterly_financials (
        symbol TEXT, quarter_date TEXT, sales_cr REAL, ebitda_cr REAL, pat_cr REAL, net_profit_margin_pct REAL,
        onetime_cash_cr REAL, onetime_to_pat_pct REAL, PRIMARY KEY (symbol, quarter_date))""")
    conn.execute("CREATE TABLE IF NOT EXISTS price_history (symbol TEXT, date TEXT, close REAL, volume REAL, PRIMARY KEY (symbol, date))")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    have = {row[1] for row in conn.execute("PRAGMA table_info(stocks_master)")}
    missing = [c for c in MASTER_COLUMNS if c not in have]
    for col in missing:
        conn.execute(f"ALTER TABLE stocks_master ADD COLUMN {col} {MASTER_COLUMNS[col]}")
    if missing:
        _upgrade_v1(conn)
    conn.commit()


def fix_quarters(q: pd.DataFrame) -> pd.DataFrame:
    """Blank out figures that are clearly in the wrong unit (50x away from the company's usual quarter)."""
    q = q.copy()
    for col in ("sales_cr", "ebitda_cr"):
        usual = q.groupby("symbol")[col].transform("median").abs()
        ratio = q[col].abs() / usual
        q.loc[(usual > 0) & ((ratio > 50) | (ratio < 1 / 50)), col] = float("nan")
    q["net_profit_margin_pct"] = (q["pat_cr"] / q["sales_cr"].where(q["sales_cr"] > 0) * 100).round(2)
    return q


def last_four(q: pd.DataFrame) -> tuple[float, float]:
    """(profit over the last four quarters, other income as % of it). nan unless four quarters exist."""
    d = q.sort_values("quarter_date").dropna(subset=["pat_cr"]).tail(4)
    if len(d) < 4:
        return math.nan, math.nan
    span = (pd.Timestamp(d["quarter_date"].iloc[-1]) - pd.Timestamp(d["quarter_date"].iloc[0])).days
    if span > 300:  # A quarter is missing in between
        return math.nan, math.nan
    pat = float(d["pat_cr"].sum())
    return pat, float(d["onetime_cash_cr"].fillna(0).sum() / pat * 100) if pat > 0 else math.nan


def _upgrade_v1(conn) -> None:
    m = pd.read_sql_query("SELECT * FROM stocks_master", conn)
    if m.empty:
        return
    q = pd.read_sql_query("SELECT * FROM quarterly_financials", conn)

    # Version 1 saved dollar results as rupees. Spot them (profit 40x+ too small) and drop them; the next update refills.
    for sym, d in q.groupby("symbol"):
        row = m.loc[m["symbol"] == sym]
        pat, _ = last_four(d)
        if row.empty or not pat > 0:
            continue
        implied = sc.num(row["market_cap_cr"].iloc[0]) / sc.num(row["pe"].iloc[0])
        if 40 <= implied / pat <= 150:
            q = q[q["symbol"] != sym]
    q = fix_quarters(q)

    records = []
    for r in m.to_dict("records"):
        r["industry"] = r.get("industry") or str(r.get("notes") or "").split(" | ")[0]
        found = re.search(r"Circuit Days \(1Y\): (\d+)", str(r.get("notes") or ""))
        r["circuit_days"] = int(found.group(1)) if found else 0
        r["pat_ttm_cr"], r["onetime_4q_pct"] = last_four(q[q["symbol"] == r["symbol"]])
        r["eps"] = sc.reliable_eps(r["price"], r["pe"], r["market_cap_cr"], r["pat_ttm_cr"])
        pb = sc.num(r["pb"])
        r["bvps"] = r["price"] / pb if pb > 0 else math.nan
        if sc.num(r["market_cap_cr"]) >= 20000 or r["sector"] == "Technology":
            r["auto_hype_flag"] = 0
        r["notes"] = ""
        records.append(r)
    conn.execute("DELETE FROM quarterly_financials")
    upsert(conn, "quarterly_financials", q[QUARTER_COLUMNS].to_dict("records"))
    upsert(conn, "stocks_master", [{k: r.get(k) for k in MASTER_COLUMNS} for r in records])
    set_meta(conn, asm_status="not checked", last_full_update=m["last_updated"].max() + " UTC")
    rescore_all(conn)


def rescore(df: pd.DataFrame) -> pd.DataFrame:
    """Re-rate every row at its current price column."""
    if df.empty:
        return df
    df = df.copy()
    large, mid = sc.cap_cutoffs(df["market_cap_cr"])
    df["cap_category"] = [sc.cap_category(x, large, mid) for x in df["market_cap_cr"]]
    results = pd.DataFrame([sc.evaluate(r) for r in df.to_dict("records")], index=df.index)
    df[CALCULATED] = results[CALCULATED].astype(object)
    for c in ("pe", "peg", "fair_pe", "fair_value", "upside_pct", "score"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def rescore_all(conn) -> None:
    df = rescore(pd.read_sql_query("SELECT * FROM stocks_master", conn))
    upsert(conn, "stocks_master", df[list(MASTER_COLUMNS)].astype(object).where(df.notna(), None).to_dict("records"))
    conn.commit()


def norm_name(s: str) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", str(s).upper().replace("&", " AND "))
    s = re.sub(r"\b(LIMITED|LTD|THE|COMPANY|CO|INDIA|EQ|CORPORATION|CORP)\b", " ", s)
    return " ".join(s.split())
