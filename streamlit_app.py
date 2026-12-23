import math
import os
import sqlite3
from datetime import datetime

import pandas as pd
import streamlit as st

import holdings as hd
import market
import scoring as sc
from db import DB_PATH, get_meta, init_db, rescore

st.set_page_config(page_title="Indian Stock Guide for Beginners", page_icon="📈", layout="wide")

ICON = {sc.BUY: "🟢 Buy", sc.BUY_PARTS: "🟢 Buy in parts", sc.WAIT: "🟡 Wait for dip", sc.HOLD: "⚪ Hold",
        sc.CHECK: "🔵 Check yourself", sc.AVOID: "🔴 Avoid"}
MEANING = {
    sc.BUY: "Good business, and our fair estimate is at least 15% above the price.",
    sc.BUY_PARTS: "Good business at a fair price. Spread your buying over a few months.",
    sc.WAIT: "Good business, but it costs more than our fair estimate.",
    sc.HOLD: "Average numbers. Nothing special to act on.",
    sc.CHECK: "Our fair price is not reliable for this company. Read more before deciding.",
    sc.AVOID: "Failed a safety check, or the business numbers are weak.",
}
STYLES = {"Steady: 100 biggest companies": ["Large-Cap"], "Balanced: big + medium": ["Large-Cap", "Mid-Cap"],
          "Growth: all sizes, bigger ups and downs": ["Large-Cap", "Mid-Cap", "Small-Cap"]}


# --- Data ------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def load_database(modified: float):
    conn = sqlite3.connect(DB_PATH, timeout=30)
    init_db(conn)
    master = pd.read_sql_query("SELECT * FROM stocks_master", conn)
    quarters = pd.read_sql_query("SELECT * FROM quarterly_financials", conn)
    history = pd.read_sql_query("SELECT * FROM price_history", conn, parse_dates=["date"])
    meta = get_meta(conn)
    conn.close()
    return master, quarters, history, meta


@st.cache_data(ttl=300, show_spinner="Getting the latest prices…")
def live_prices(symbols: tuple):
    return market.fetch_live(list(symbols)), datetime.now(market.IST)


def with_latest_prices(master, history):
    """Overlay the newest prices, then re-rate every stock at those prices."""
    prices, fetched = live_prices(tuple(market.INDEX) + tuple(sorted(master["symbol"])))
    is_live = len(prices[~prices["symbol"].isin(market.INDEX)]) > 0
    if not is_live:
        prices = market.from_history(history)
    df = master.merge(prices.drop(columns="sma50"), on="symbol", how="left")
    fresh_avg = df["symbol"].map(prices.set_index("symbol")["sma50"])
    df["sma50"] = pd.to_numeric(fresh_avg).fillna(pd.to_numeric(df["sma50"]))
    df["has_latest"] = df["live_price"].notna()
    new_price = pd.to_numeric(df["live_price"]).fillna(df["price"])
    df["market_cap_cr"] = df["market_cap_cr"] * new_price / df["price"]
    df["price"] = new_price
    return rescore(df), prices, fetched, is_live


def add_stock(symbol: str) -> bool:
    from update_data import fetch_and_store_symbol, load_asm

    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        init_db(conn)
        return fetch_and_store_symbol(symbol, conn, load_asm(conn), force_include=True)
    except Exception as exc:
        print(f"Could not add {symbol}: {exc}")
        return False
    finally:
        conn.close()


# --- Small helpers ---------------------------------------------------------

def rs(x, digits=None) -> str:
    """₹ with Indian commas: 1,23,456."""
    v = sc.num(x)
    if math.isnan(v):
        return "–"
    digits = (2 if abs(v) < 1000 else 0) if digits is None else digits
    whole, _, frac = f"{abs(v):.{digits}f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    while head:
        tail, head = head[-2:] + "," + tail, head[:-2]
    return f"{'-' if v < 0 else ''}₹{tail}{'.' + frac if frac else ''}"


def show(x, suffix="", digits=1) -> str:
    return "–" if math.isnan(sc.num(x)) else f"{sc.num(x):,.{digits}f}{suffix}"


def fair_range(r) -> str:
    """The estimate is rough, so show a band rather than one exact number."""
    fv = sc.num(r["fair_value"])
    return "–" if math.isnan(fv) else f"{rs(fv * 0.85, 0)} – {rs(fv * 1.15, 0)}"


def table(df, columns: dict, **kwargs):
    """columns: source column -> (heading, format or None)."""
    config = {}
    for col, (label, fmt) in columns.items():
        if fmt == "score":
            config[col] = st.column_config.ProgressColumn(label, min_value=0, max_value=100, format="%d")
        elif fmt:
            config[col] = st.column_config.NumberColumn(label, format=fmt)
        else:
            config[col] = st.column_config.TextColumn(label)
    out = df[list(columns)].copy()
    if "verdict" in out:
        out["verdict"] = out["verdict"].map(ICON).fillna("–")
    return st.dataframe(out, column_config=config, hide_index=True, width="stretch", **kwargs)


def points(r, limit=None):
    good, bad = sc.reasons(r), sc.cautions(r)
    lines = [f"✅ {g}" for g in good[:limit]] + [f"⚠️ {b}" for b in bad[:limit]]
    if lines:
        st.markdown("  \n".join(lines))


# --- Load ------------------------------------------------------------------

if not os.path.exists(DB_PATH):
    st.error("The file stocks.db is missing. Run the 'Daily stock update' action on GitHub, or run `python update_data.py`.")
    st.stop()

master, quarters, history, meta = load_database(os.path.getmtime(DB_PATH))
if master.empty:
    st.error("stocks.db has no stocks yet. Run the 'Daily stock update' action on GitHub.")
    st.stop()
stocks, prices, fetched, is_live = with_latest_prices(master, history)
have_moves = stocks["has_latest"].any()
session = stocks["session"].dropna().max() if have_moves else None
asm_ok = meta.get("asm_status") == "ok"


# --- Header: how fresh is everything? --------------------------------------

title, button = st.columns([5, 1], vertical_alignment="bottom")
title.title("📈 Indian Stock Guide")
if button.button("🔄 Refresh prices", width="stretch"):
    live_prices.clear()
    st.rerun()

results_day = pd.to_datetime(meta.get("last_full_update", "").replace(" UTC", ""), errors="coerce", utc=True)
results_text = f"{results_day.tz_convert(market.IST):%d %b %Y, %I:%M %p}" if pd.notna(results_day) else "unknown"
if have_moves:
    st.markdown(f"**Prices:** {market.price_label(session, fetched)}  ·  **Company results updated:** {results_text}")
else:
    st.markdown(f"**Prices and company results updated:** {results_text}")
if not is_live:
    st.warning("Yahoo's latest prices could not be loaded just now, so you are seeing saved prices. Try 'Refresh prices' in a few minutes.")
if pd.notna(results_day) and (pd.Timestamp.now(tz="UTC") - results_day).days >= 5:
    st.warning("Company results are more than 5 days old. Check that the daily update is running on GitHub.")
if not asm_ok:
    st.warning("The exchange's surveillance (ASM) list could not be checked. Before buying, look the stock up at "
               "[nseindia.com/reports/asm](https://www.nseindia.com/reports/asm).")

if have_moves:
    idx, bits = prices.set_index("symbol"), []
    for sym, label in market.INDEX.items():
        if sym in idx.index:
            change = idx.loc[sym, "ret_1d"]
            bits.append(f"**{label}** {idx.loc[sym, 'live_price']:,.0f} :{'green' if change >= 0 else 'red'}[{change:+.2f}%]")
    moved = pd.to_numeric(stocks.loc[stocks["has_latest"], "ret_1d"])
    bits.append(f"**{(moved > 0).sum()}** stocks up, **{(moved < 0).sum()}** down")
    st.markdown("  ·  ".join(bits))

today_tab, move_tab, all_tab, port_tab, check_tab = st.tabs(
    ["⭐ Best today", "🚀 Big movers", "📋 All stocks", "💼 My holdings", "🔍 Check a stock"])


# --- Best today ------------------------------------------------------------

with today_tab:
    a, b = st.columns(2)
    amount = a.number_input("How much do you want to invest today? (₹)", min_value=1000, value=25000, step=1000)
    style = b.selectbox("What kind of companies?", list(STYLES), index=1)

    pool = stocks[(stocks["verdict"] == sc.BUY) & stocks["cap_category"].isin(STYLES[style])].copy()
    pool["block"] = [sc.pick_block(r) for r in pool.to_dict("records")]
    skipped = pool[pool["block"] != ""]
    pool = pool[pool["block"] == ""].copy()
    pool["rank"] = [sc.pick_score(r) for r in pool.to_dict("records")]
    # One per sector, so the list is spread out
    picks = pool.sort_values(["rank", "score", "symbol"], ascending=[False, False, True]).drop_duplicates("sector").head(5).to_dict("records")

    if not picks:
        st.info("**No stock passes every check at today's prices.** Waiting is a perfectly good choice. "
                "You can try another company size above.")
    else:
        top = picks[0]
        day = f"{session:%d %b %Y}" if have_moves else f"saved prices, {results_text}"
        with st.container(border=True):
            st.caption(f"TOP RANKED FOR {day.upper()}")
            st.subheader(f"{top['name']}  ({top['symbol'][:-3]})")
            c = st.columns(4)
            c[0].metric("Price now", rs(top["price"]), f"{top['ret_1d']:.2f}%" if sc.has(top["ret_1d"]) else None)
            c[1].metric("Our fair estimate", fair_range(top), help="A rough range from profit, growth and the usual price for this type of business.")
            c[2].metric("Quality score", f"{top['score']} / 100")
            c[3].metric("Company size", top["cap_category"].replace("-Cap", ""), top["sector"], delta_color="off", delta_arrow="off")
            points(top)
            if sc.num(top.get("analyst_count")) >= 3:
                st.caption(f"Second opinion: {int(top['analyst_count'])} analysts have an average target of {rs(top['analyst_target'])} (Yahoo Finance).")

        if len(picks) > 1:
            st.markdown("#### Next best, each from a different sector")
            for r, cell in zip(picks[1:], st.columns(len(picks) - 1)):
                with cell.container(border=True, height="stretch"):
                    st.markdown(f"**{r['name']}**  \n{r['sector']}")
                    st.metric("Price now", rs(r["price"]), f"{r['ret_1d']:.2f}%" if sc.has(r["ret_1d"]) else None)
                    st.markdown(f"Fair estimate: {fair_range(r)}  \nQuality: **{r['score']}/100**")
                    points(r, limit=2)

        st.markdown(f"#### Splitting {rs(amount, 0)} across these {len(picks)}")
        plan = pd.DataFrame(picks)
        plan["shares"] = sc.split_money(amount, plan["price"].tolist())
        plan["cost"] = plan["shares"] * plan["price"]
        table(plan, {"name": ("Company", None), "sector": ("Sector", None), "price": ("Price (₹)", "%.2f"),
                     "shares": ("Shares", "%d"), "cost": ("Cost (₹)", "%.0f")})
        note = f"Uses {rs(plan['cost'].sum(), 0)}; {rs(amount - plan['cost'].sum(), 0)} is left over. Brokerage and taxes are extra."
        if (plan["shares"] == 0).any():
            note += " A stock showing 0 shares is too costly for this amount: one share would take too much of your money."
        st.caption(note)

    if len(skipped):
        with st.expander(f"Rated Buy, but skipped today ({len(skipped)})"):
            table(skipped, {"name": ("Company", None), "price": ("Price (₹)", "%.2f"), "block": ("Why skipped", None)})
    st.info("**Before you buy:** keep 6 months of expenses aside, and only use money you won't need for 3 to 5 years. "
            "This ranking is a starting point for your own reading. It is not investment advice, and it can be wrong.")


# --- Big movers ------------------------------------------------------------

def mover_meaning(r) -> str:
    up = sc.num(r["ret_2d"]) > 0
    if r["verdict"] == sc.AVOID:
        return "Failed our checks: stay away" if up else "Failed our checks: a fall doesn't make it cheap"
    if up:
        return "Still below fair estimate, but wait for it to settle" if r["verdict"] in (sc.BUY, sc.BUY_PARTS) else "Don't chase the rise"
    if r["verdict"] in (sc.BUY, sc.BUY_PARTS):
        return "Good business now cheaper: read the news first"
    return "Good business, still above fair estimate" if r["verdict"] == sc.WAIT else "Find out why it fell first"


with move_tab:
    if not have_moves:
        st.info("This list needs the latest prices, which could not be loaded. Press 'Refresh prices' in a few minutes.")
    else:
        moves = stocks[stocks["has_latest"]].copy()
        for col in ("ret_1d", "ret_prev", "ret_2d", "volume_x"):
            moves[col] = pd.to_numeric(moves[col])
        base, prev = moves["base_session"].mode()[0], moves["prev_session"].mode()[0]
        limit = st.slider("Show moves beyond (%)", 3, 20, 5)
        st.caption(f"Total change over the last 2 sessions ({prev:%a %d %b} and {session:%a %d %b}), compared with the close on {base:%a %d %b}.")
        moves["meaning"] = [mover_meaning(r) for r in moves.to_dict("records")]
        up = moves[moves["ret_2d"] > limit].sort_values("ret_2d", ascending=False)
        down = moves[moves["ret_2d"] < -limit].sort_values("ret_2d")
        cols = {"name": ("Company", None), "price": ("Price (₹)", "%.2f"), "ret_2d": ("2 sessions", "%+.1f%%"),
                "ret_prev": (f"{prev:%d %b}", "%+.1f%%"), "ret_1d": (f"{session:%d %b}", "%+.1f%%"),
                "volume_x": ("Volume vs usual", "%.1fx"), "verdict": ("Our rating", None), "meaning": ("What it means", None),
                "sector": ("Sector", None)}
        for heading, part, word in ((f"📈 Up more than {limit}%", up, "rose"), (f"📉 Down more than {limit}%", down, "fell")):
            st.markdown(f"#### {heading}: {len(part)}")
            if part.empty:
                st.write(f"No stock {word} more than {limit}% in the last 2 sessions.")
            else:
                table(part, cols)
        st.caption("'Volume vs usual' is the busier of the two sessions compared with the previous month. "
                   "A big move on high volume usually has news behind it.")


# --- All stocks ------------------------------------------------------------

with all_tab:
    f1, f2, f3, f4 = st.columns([2, 2, 2, 2])
    text = f1.text_input("Search", placeholder="Name or symbol")
    ratings = f2.multiselect("Rating", sc.SIGNALS, format_func=ICON.get, placeholder="All ratings")
    sectors = f3.multiselect("Sector", sorted(stocks["sector"].dropna().unique()), placeholder="All sectors")
    sizes = f4.multiselect("Company size", ["Large-Cap", "Mid-Cap", "Small-Cap"], placeholder="All sizes")
    view = stocks
    if text.strip():
        view = view[view["name"].str.contains(text.strip(), case=False, regex=False, na=False)
                    | view["symbol"].str.contains(text.strip(), case=False, regex=False)]
    if ratings:
        view = view[view["verdict"].isin(ratings)]
    if sectors:
        view = view[view["sector"].isin(sectors)]
    if sizes:
        view = view[view["cap_category"].isin(sizes)]
    view = view.assign(order=view["verdict"].map({s: i for i, s in enumerate(sc.SIGNALS)})).sort_values(
        ["order", "score", "symbol"], ascending=[True, False, True])
    st.caption(f"{len(view)} stocks")
    table(view, {"verdict": ("Rating", None), "name": ("Company", None), "symbol": ("Symbol", None), "price": ("Price (₹)", "%.2f"),
                 "fair_value": ("Fair estimate (₹)", "%.0f"), "upside_pct": ("Gap to fair", "%+.0f%%"),
                 "score": ("Quality", "score"), "pe": ("P/E", "%.1f"), "sector": ("Sector", None), "cap_category": ("Size", None)}, height=560)
    with st.expander("What do these words mean?"):
        st.markdown("\n".join(f"- **{ICON[s]}**: {MEANING[s]}" for s in sc.SIGNALS))
        st.markdown(f"""
- **Fair estimate**: what the shares might be worth, based on profit, growth and the usual price for that type of business. It is a rough guide.
- **Gap to fair**: +20% means the price would need to rise 20% to reach our estimate. A gap above {sc.MAX_BELIEVABLE_UPSIDE:.0f}% is usually an error or a hidden problem, so we mark it 'Check yourself'.
- **P/E**: rupees you pay for ₹1 of yearly profit.
- **Quality**: score out of 100 for returns, growth, debt, cash and price.
- **Size**: Large is the 100 biggest companies here, Medium the next 150, Small the rest.""")


# --- My holdings -----------------------------------------------------------

with port_tab:
    st.write("Upload the holdings file from Groww, Zerodha, Upstox or Angel One. It is used only while this page is open and is not saved.")
    upload = st.file_uploader("Holdings file", type=["csv", "xlsx"])
    sample = upload is None and st.toggle("Show me an example")
    mine = pd.DataFrame()
    if upload is not None:
        try:
            mine = hd.read_holdings(upload.name, upload.getvalue())
        except Exception as exc:
            print(f"Holdings file error: {exc}")
        if mine.empty:
            st.error("We could not find the stock name and quantity columns in this file. Please upload the holdings report as downloaded.")
    elif sample:
        mine = pd.DataFrame({"raw_name": ["TCS", "HDFCBANK", "ITC", "TRENT", "CUPID"], "isin": "", "qty": [10, 25, 80, 3, 50],
                             "avg_price": [2900.0, 810.0, 340.0, 3900.0, 180.0], "broker_cmp": float("nan")})

    if not mine.empty:
        mine["symbol"] = [hd.match_symbol(n, i, stocks) for n, i in zip(mine["raw_name"], mine["isin"])]
        unmatched = mine[mine["symbol"] == ""]
        if len(unmatched):
            st.warning("Not matched to a stock, so left out: " + ", ".join(unmatched["raw_name"]))
        mine = hd.combine(mine[mine["symbol"] != ""])
        tried = st.session_state.setdefault("tried", set())
        new = [s for s in mine["symbol"] if s not in set(stocks["symbol"]) and s not in tried]
        if new:
            with st.spinner(f"Looking up {len(new)} more of your stocks…"):
                tried.update(new)
                if any([add_stock(s) for s in new]):
                    st.rerun()

    if not mine.empty:
        p = mine.merge(stocks, on="symbol", how="left")
        p["price"] = p["price"].fillna(p["broker_cmp"]).fillna(p["avg_price"])
        p["value"], p["cost"] = p["qty"] * p["price"], p["qty"] * p["avg_price"]
        p["profit"] = p["value"] - p["cost"]
        p["profit_pct"] = p["profit"] / p["cost"].where(p["cost"] > 0) * 100
        p["weight_pct"] = p["value"] / p["value"].sum() * 100
        p["display"] = p["name"].fillna(p["raw_name"])
        p[["action", "why"]] = [hd.advice(r) for r in p.to_dict("records")]
        earning = p[p["pe"] > 0]
        pe = earning["value"].sum() / (earning["value"] / earning["pe"]).sum() if len(earning) else math.nan
        c = st.columns(4)
        c[0].metric("Worth now", rs(p["value"].sum(), 0))
        known = p.dropna(subset=["cost"])
        paid = known["cost"].sum()
        c[1].metric("Profit / loss", rs(known["profit"].sum(), 0) if paid > 0 else "–", f"{known['profit'].sum() / paid * 100:.1f}%" if paid > 0 else None)
        c[2].metric("Overall P/E", show(pe), help="Rupees you are paying for ₹1 of yearly profit across profitable holdings.")
        c[3].metric("Need a look", int(p["action"].str.startswith(("🔴", "🟠")).sum()), f"of {len(p)} holdings", delta_color="off", delta_arrow="off")
        p["order"] = p["action"].str[0].map({"🔴": 0, "🟠": 1, "🟡": 2, "⚪": 3, "🟢": 4})
        table(p.sort_values(["order", "weight_pct"], ascending=[True, False]),
              {"display": ("Company", None), "action": ("Suggestion", None), "why": ("Why", None), "value": ("Worth (₹)", "%.0f"),
               "profit_pct": ("Profit / loss", "%+.1f%%"), "weight_pct": ("Share of money", "%.0f%%"), "score": ("Quality", "score"), "sector": ("Sector", None)})
        by_sector = p.assign(sector=p["sector"].fillna("Unknown")).groupby("sector", as_index=False)["weight_pct"].sum()
        st.markdown("#### Where your money is (% by sector)")
        st.bar_chart(by_sector, x="sector", y="weight_pct", horizontal=True, x_label="", y_label="", color="#0F6B5C", sort="-weight_pct")


# --- Check a stock ---------------------------------------------------------

with check_tab:
    labels = dict(zip(stocks["symbol"], stocks["name"] + " (" + stocks["symbol"].str[:-3] + ")"))
    options = sorted(labels, key=lambda s: labels[s].lower())
    if st.session_state.get("added") in labels:
        st.session_state["chosen"] = st.session_state.pop("added")
    s1, s2 = st.columns([3, 2], vertical_alignment="bottom")
    chosen = s1.selectbox("Pick a company (type to search)", options, format_func=labels.get, key="chosen")
    with s2.popover("Not in the list? Add it", width="stretch"):
        extra = st.text_input("NSE symbol", placeholder="e.g. ROSSARI")
        if st.button("Look it up") and extra.strip():
            sym = extra.strip().upper()
            sym = sym if sym.endswith((".NS", ".BO")) else f"{sym}.NS"
            with st.spinner("Fetching results…"):
                ok = sym in labels or add_stock(sym)
            if ok:
                st.session_state["added"] = sym
                st.rerun()
            st.error("Yahoo Finance did not return this symbol. Check it on nseindia.com, or try again later.")

    r = stocks[stocks["symbol"] == chosen].iloc[0].to_dict()
    st.subheader(f"{ICON[r['verdict']]}: {r['name']}")
    st.write(MEANING[r["verdict"]])
    c = st.columns(4)
    c[0].metric("Price now", rs(r["price"]), f"{r['ret_1d']:.2f}% last session" if sc.has(r["ret_1d"]) else None)
    c[1].metric("Our fair estimate", fair_range(r))
    c[2].metric("Quality score", f"{r['score']} / 100")
    c[3].metric("P/E", show(r["pe"]), f"we'd call {show(r['fair_pe'])} fair" if sc.has(r["pe"]) and r["verdict"] != sc.CHECK else None, delta_color="off", delta_arrow="off")
    points(r)
    if not sc.reasons(r) and not sc.cautions(r):
        st.write("Nothing stands out, good or bad.")
    if sc.num(r.get("analyst_count")) >= 3:
        st.caption(f"Second opinion: {int(r['analyst_count'])} analysts have an average target of {rs(r['analyst_target'])} (Yahoo Finance).")

    q = quarters[quarters["symbol"] == chosen].sort_values("quarter_date").dropna(subset=["sales_cr", "pat_cr"], how="all")
    st.markdown("#### Last few quarters (₹ crore)")
    if q.empty:
        st.info("No quarterly figures saved for this company yet. They fill in at the next daily update.")
    else:
        q = q.assign(Quarter=pd.to_datetime(q["quarter_date"]).dt.strftime("%b %Y"))
        g1, g2 = st.columns(2)
        g1.markdown("**Sales**")
        g1.bar_chart(q, x="Quarter", y="sales_cr", x_label="", y_label="", color="#7FA9A0", sort=False, height=240)
        g2.markdown("**Profit**")
        g2.bar_chart(q, x="Quarter", y="pat_cr", x_label="", y_label="", color="#0F6B5C", sort=False, height=240)
    with st.expander("More numbers"):
        details = {"Return on equity": show(r["roe"], "%"), "Return on all capital (ROCE)": show(r["roce"], "%"),
                   "Debt for every ₹1 of own money": rs(r["debt_to_equity"]), "Sales growth (latest quarter, yearly)": show(r["sales_growth_yoy"], "%"),
                   "Profit growth (latest quarter, yearly)": show(r["pat_growth_yoy"], "%"), "Held by institutions": show(r["fii_dii_pct"], "%"),
                   "Price change in 1 year": show(r["price_return_1y"], "%"), "Market value (₹ crore)": rs(r["market_cap_cr"], 0),
                   "Company size": r["cap_category"], "Regulator": r["regulator"] or "–", "Results last updated": r["last_updated"] + " UTC"}
        st.dataframe(pd.DataFrame(details.items(), columns=["Measure", "Value"]), hide_index=True, width="stretch")

st.divider()
st.caption("Data: Yahoo Finance, which can be delayed or wrong. Ratings are automatic estimates for learning, not investment advice.")
