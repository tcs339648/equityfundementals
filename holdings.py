"""Read broker holdings files, match them to stocks, and suggest one action per holding."""
from __future__ import annotations

import csv
import io
import re

import numpy as np
import pandas as pd

import scoring as sc
from db import norm_name

COLUMNS = ["raw_name", "isin", "qty", "avg_price", "broker_cmp"]


def _number(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(r"[₹,\s]", "", regex=True), errors="coerce")


def read_holdings(name: str, data: bytes) -> pd.DataFrame:
    """Find the header row (brokers put notes above it) and return tidy holdings. Empty if not recognised."""
    if name.lower().endswith(".csv"):
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))))
        width = max((len(r) for r in rows), default=0)
        raw = pd.DataFrame([r + [None] * (width - len(r)) for r in rows])
    else:
        raw = pd.read_excel(io.BytesIO(data), header=None)

    names = ["stock name", "symbol", "instrument", "scrip", "ticker", "company"]
    for i, row in raw.iterrows():
        head = [str(v).strip().lower() if pd.notna(v) else "" for v in row]
        if any(n in h for h in head for n in names) and any("qty" in h or "quantity" in h for h in head):
            break
    else:
        return pd.DataFrame(columns=COLUMNS)

    def find(words):
        return next((j for w in words for j, h in enumerate(head) if w in h), None)

    body = raw.iloc[i + 1:].reset_index(drop=True)
    col_name, col_qty, col_isin = find(names), find(["quantity available", "qty", "quantity"]), find(["isin"])
    col_avg, col_cmp = find(["average", "avg", "buy price", "cost"]), find(["closing price", "ltp", "current price", "market price", "previous closing"])
    out = pd.DataFrame({
        "raw_name": body[col_name].astype(str).str.strip(),
        "isin": body[col_isin].astype(str).str.strip().str.upper() if col_isin is not None else "",
        "qty": _number(body[col_qty]),
        "avg_price": _number(body[col_avg]) if col_avg is not None else np.nan,
        "broker_cmp": _number(body[col_cmp]) if col_cmp is not None else np.nan,
    })
    return out[(out["qty"] > 0) & ~out["raw_name"].str.lower().isin(["", "nan", "none", "total"])].reset_index(drop=True)


def match_symbol(raw: str, isin: str, master: pd.DataFrame) -> str:
    """Exact matches only (ISIN, NSE symbol, full name), plus a unique 'starts with'. '' when unsure: never guess."""
    if isin:
        hit = master.loc[master["isin"] == isin, "symbol"]
        if len(hit):
            return hit.iloc[0]
    token = re.sub(r"[- ](EQ|BE)$", "", raw.strip().upper())
    known = set(master["symbol"])
    for s in (token, f"{token}.NS"):
        if s in known:
            return s
    wanted = norm_name(token)
    names = master["name"].map(norm_name)
    hit = master.loc[names == wanted, "symbol"]
    if len(hit) == 1:
        return hit.iloc[0]
    if len(wanted) >= 8 and " " in wanted:  # Brokers shorten long names
        hit = master.loc[names.str.startswith(wanted), "symbol"]
        if len(hit) == 1:
            return hit.iloc[0]
    if token.endswith((".NS", ".BO")):
        return token
    return f"{token}.NS" if re.fullmatch(r"[A-Z0-9&\-]{2,15}", token) else ""


def combine(df: pd.DataFrame) -> pd.DataFrame:
    """Merge repeated holdings; the average price is weighted by quantity."""
    df = df.copy()
    df["cost"] = df["qty"] * df["avg_price"]
    out = df.groupby("symbol", as_index=False).agg(raw_name=("raw_name", "first"), qty=("qty", "sum"),
                                                   cost=("cost", lambda s: s.sum(skipna=False)), broker_cmp=("broker_cmp", "first"))
    out["avg_price"] = out["cost"] / out["qty"]
    return out.drop(columns="cost")


def advice(r: dict) -> tuple[str, str]:
    """One action and one reason, so advice can never contradict itself. Worst problem wins."""
    signal, w = r.get("verdict"), sc.num(r.get("weight_pct"))
    if not isinstance(signal, str):
        return "⚪ No data", "We could not find results for this holding"
    flags = str(r.get("veto_reasons") or "")
    pat, sales = sc.num(r.get("pat_growth_yoy")), sc.num(r.get("sales_growth_yoy"))
    if signal == sc.AVOID and re.search("surveillance|Wild price|Hype", flags):
        return "🔴 Consider exiting", flags.split(" | ")[0]
    if sales < -5 and pat < -10:
        return "🔴 Review now", f"Sales ({sales:.0f}%) and profit ({pat:.0f}%) are both falling"
    if signal == sc.AVOID:
        return "🟠 Review, don't add", flags.split(" | ")[0]
    if w > 25:
        return "🟠 Consider trimming", f"It is {w:.0f}% of your money: too much in one stock"
    if signal == sc.WAIT and sc.num(r.get("upside_pct")) < -50:
        return "🟡 Hold, don't add", "Good business, but the price is far above our fair estimate"
    if signal in (sc.BUY, sc.BUY_PARTS):
        return "🟢 Hold / can add", "Good business at a fair price"
    if signal == sc.WAIT:
        return "🟢 Hold", "Good business; add only if the price dips"
    if signal == sc.CHECK:
        return "⚪ Hold, read up", str(r.get("model_note") or "Our estimate is not reliable here")
    return "🟢 Hold", "Average numbers; review after the next results"
