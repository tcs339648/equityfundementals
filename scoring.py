"""All stock-rating rules live here, so the daily updater and the app always agree.

No network or database access. Every figure in the tables below is a rule of
thumb, not a proven forecast: edit it here and both the app and updater follow.
"""
from __future__ import annotations

import math
import re

BUY = "BUY"
BUY_PARTS = "BUY IN PARTS"
WAIT = "WAIT FOR DIP"
HOLD = "HOLD"
CHECK = "CHECK MANUALLY"
AVOID = "AVOID"
SIGNALS = [BUY, BUY_PARTS, WAIT, HOLD, CHECK, AVOID]

MAX_BELIEVABLE_UPSIDE = 60.0  # Above this, the estimate is more likely wrong than the market
STRONG_UPSIDE = 15.0

LENDERS = {"banks - regional", "banks - diversified", "credit services", "mortgage finance",
           "insurance - reinsurance", "insurance - diversified", "financial conglomerates"}
LIFE_INSURERS = {"insurance - life"}
CYCLICAL = {"steel", "aluminum", "copper", "other industrial metals & mining", "thermal coal", "coking coal",
            "oil & gas refining & marketing", "oil & gas integrated", "oil & gas e&p", "marine shipping"}

# Yahoo files Reliance under refining, but most of its value is telecom + retail.
INDUSTRY_OVERRIDE = {"RELIANCE.NS": "Conglomerates"}

# The market has long valued state-owned lenders below private ones.
STATE_LENDERS = {f"{s}.NS" for s in (
    "SBIN BANKBARODA PNB CANBK UNIONBANK INDIANB BANKINDIA IOB UCOBANK CENTRALBK MAHABANK PSB "
    "PFC RECLTD IRFC HUDCO IREDA").split()}

INDUSTRY_PE = {
    "asset management": 28, "capital markets": 20, "financial data & stock exchanges": 35, "insurance brokers": 32,
    "credit services": 16, "mortgage finance": 11,
    "packaged foods": 34, "household & personal products": 38, "tobacco": 22, "confectioners": 38,
    "beverages - non-alcoholic": 38, "beverages - brewers": 38, "beverages - wineries & distilleries": 38,
    "discount stores": 42, "department stores": 34, "apparel retail": 42, "luxury goods": 38,
    "auto manufacturers": 23, "auto parts": 25, "textile manufacturing": 18, "agricultural inputs": 18,
    "medical care facilities": 36, "diagnostics & research": 34,
    "engineering & construction": 20, "aerospace & defense": 32, "electrical equipment & parts": 32,
    "specialty industrial machinery": 32, "railroads": 24, "airlines": 18, "conglomerates": 23,
    "specialty chemicals": 30, "building materials": 26, "solar": 18,
    "software - application": 28, "software - infrastructure": 28, "information technology services": 22,
    "telecom services": 26, "utilities - regulated gas": 15, "utilities - regulated electric": 14,
    "utilities - independent power producers": 16, "utilities - renewable": 20,
}
SECTOR_PE = {
    "financial services": 15, "consumer defensive": 32, "consumer cyclical": 27, "healthcare": 28,
    "technology": 24, "industrials": 26, "basic materials": 20, "communication services": 24,
    "real estate": 24, "utilities": 16, "energy": 14,
}
CYCLICAL_PE = 9.0
DEFAULT_PE = 20.0

HYPE_RE = re.compile(r"\b(bollywood|film star|celebrity|glamou?r|bouncers?|crypto\w*|metaverse|web3|nfts?)\b", re.I)


def num(x) -> float:
    """None / text / inf -> nan, so rules below only deal with floats."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return math.nan
    return v if math.isfinite(v) else math.nan


def has(x) -> bool:
    return not math.isnan(num(x))


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _industry(r: dict) -> str:
    return str(INDUSTRY_OVERRIDE.get(r.get("symbol"), r.get("industry") or "")).strip().lower()


def is_financial(r: dict) -> bool:
    return str(r.get("sector") or "").strip().lower() == "financial services" or _industry(r) in LENDERS | LIFE_INSURERS


def is_cyclical(r: dict) -> bool:
    return _industry(r) in CYCLICAL


def is_hype(summary: str, sector: str, mcap_cr: float, pe: float, inst_pct: float) -> bool:
    """Hype words only count for smaller, non-tech companies: Infosys may mention the metaverse."""
    wordy = bool(HYPE_RE.search(summary or "")) and (sector or "").lower() != "technology" and num(mcap_cr) < 20000
    unloved = num(pe) > 40 and num(inst_pct) < 2 and num(mcap_cr) < 10000
    return wordy or unloved


def cap_category(mcap_cr: float, large_min: float, mid_min: float) -> str:
    m = num(mcap_cr)
    if math.isnan(m):
        return "Unknown"
    return "Large-Cap" if m >= large_min else "Mid-Cap" if m >= mid_min else "Small-Cap"


def cap_cutoffs(all_mcaps) -> tuple[float, float]:
    """SEBI style: 100 biggest = large, next 150 = mid, the rest = small."""
    s = sorted((num(x) for x in all_mcaps if has(x)), reverse=True)
    if len(s) < 250:
        return 100000.0, 33000.0
    return s[99], s[249]


def reliable_eps(price, pe, mcap_cr, pat_ttm_cr) -> float:
    """Yahoo's EPS is sometimes stale after a split. If four quarters of profit disagree by >2.5x, trust the quarters."""
    price, pe, mcap, pat = map(num, (price, pe, mcap_cr, pat_ttm_cr))
    eps = price / pe if pe > 0 else math.nan
    if pat > 0 and mcap > 0:
        from_quarters = price * pat / mcap
        if math.isnan(eps) or not 0.4 <= eps / from_quarters <= 2.5:
            return from_quarters
    return eps


def normal_eps(r: dict) -> float:
    """For cyclical companies use an average-year profit, never a peak-year one."""
    eps = num(r.get("eps"))
    if not is_cyclical(r):
        return eps
    ttm, avg3, g = num(r.get("pat_ttm_cr")), num(r.get("pat_3y_avg_cr")), num(r.get("pat_growth_yoy"))
    if ttm > 0 and avg3 > 0:
        return eps * clamp(avg3 / ttm, 0.35, 1.0)
    if g > 25:
        return eps / (1 + min(g, 150) / 200)
    return eps


def fair_pe(r: dict) -> float:
    ind, sec = _industry(r), str(r.get("sector") or "").strip().lower()
    if ind in CYCLICAL:
        return CYCLICAL_PE
    pe = float(INDUSTRY_PE.get(ind, SECTOR_PE.get(sec, DEFAULT_PE)))

    # One quarter's growth is noisy: clip it, and lean on sales more than profit.
    sg, pg = num(r.get("sales_growth_yoy")), num(r.get("pat_growth_yoy"))
    parts = [(clamp(v, -10, 35), w) for v, w in ((sg, 0.6), (pg, 0.4)) if has(v)]
    growth = sum(v * w for v, w in parts) / sum(w for _, w in parts) if parts else 12.0
    pe *= clamp(1 + (growth - 12) * 0.015, 0.75, 1.30)

    if is_financial(r):
        return round(clamp(pe, 6, 45), 1)
    ret = num(r.get("roce")) if has(r.get("roce")) else num(r.get("roe"))
    if has(ret):
        pe *= 1.20 if ret >= 30 else 1.10 if ret >= 20 else 1.0 if ret >= 12 else 0.80
    de, ocf = num(r.get("debt_to_equity")), num(r.get("ocf_to_pat_ratio"))
    if de > 1.5:
        pe *= 0.88
    if ocf < 0.6:
        pe *= 0.88
    return round(clamp(pe, 8, 55), 1)


def fair_value(r: dict) -> float:
    ind = _industry(r)
    if ind in LIFE_INSURERS:
        return math.nan
    eps, bv, roe = normal_eps(r), num(r.get("bvps")), num(r.get("roe"))
    earn = eps * fair_pe(r) if eps > 0 else math.nan
    if ind in LENDERS:
        # Lenders: justified price-to-book = (ROE - growth) / (cost of equity - growth), using 12% and 8%.
        book = bv * clamp((roe - 8) / 4, 0.6, 3.5) if bv > 0 and has(roe) else math.nan
        both = [v for v in (earn, book) if has(v)]
        value = sum(both) / len(both) if both else math.nan
        return value * (0.70 if r.get("symbol") in STATE_LENDERS else 1.0)
    return earn


def peg_ratio(r: dict) -> float:
    pe, g = num(r.get("pe")), num(r.get("pat_growth_yoy"))
    return pe / min(g, 40.0) if pe > 0 and g > 3 and not is_cyclical(r) else math.nan


def risk_flags(r: dict) -> list[str]:
    out = []
    if num(r.get("auto_asm_flag")) == 1:
        out.append("On the exchange surveillance (ASM) list")
    if num(r.get("circuit_days")) >= 12:
        out.append(f"Wild price swings: moved about 10% or more on {int(r['circuit_days'])} days in a year")
    if num(r.get("auto_hype_flag")) == 1:
        out.append("Hype risk: more promotion than proven business")
    if num(r.get("split_bonus_18m")) >= 2:
        out.append("Several splits/bonuses in 18 months can make a share look cheap")
    ret, g = num(r.get("price_return_1y")), num(r.get("pat_growth_yoy"))
    if ret > 150 and ret > 3 * max(g if has(g) else 0, 10):
        out.append(f"Price up {ret:.0f}% in a year, far ahead of profit")
    if num(r.get("pat_ttm_cr")) <= 0:
        out.append("Loss-making over the last four quarters")
    if not is_financial(r):  # Lending counts as cash going out, so these two tests do not suit financial companies
        if num(r.get("ocf_to_pat_ratio")) < 0.5:
            out.append("Profit is not turning into cash (under half over 3 years)")
        if num(r.get("onetime_4q_pct")) > 50:
            out.append("Over half of the last year's profit is other/one-time income")
    return out


def quality_score(r: dict) -> int:
    """0-100. Quality 80, valuation 20."""
    fin = is_financial(r)
    roe = num(r.get("roe")) if has(r.get("roe")) else 0.0
    roce = num(r.get("roce")) if has(r.get("roce")) else roe
    s = clamp(roe / 20 * 13, 0, 13) + clamp((roe if fin else roce) / 20 * 12, 0, 12)
    sg, pg = num(r.get("sales_growth_yoy")), num(r.get("pat_growth_yoy"))
    s += clamp(sg / 18 * 8, 0, 8) if has(sg) else 0
    s += clamp(pg / 20 * 9, 0, 9) if has(pg) else 0
    ocf = num(r.get("ocf_to_pat_ratio"))
    s += 6 if fin or not has(ocf) else clamp(ocf * 8, 0, 8)
    de = num(r.get("debt_to_equity"))
    s += 10 if fin or not has(de) else 15 if de <= 0.3 else 10 if de <= 0.8 else 5 if de <= 1.5 else 0
    inst = num(r.get("fii_dii_pct"))
    s += 15 if inst >= 20 else 10 if inst >= 5 else 5 if inst >= 1 else 0
    up = num(r.get("upside_pct"))
    s += 20 if up >= 15 else 14 if up >= 0 else 7 if up >= -20 else 0
    return int(round(clamp(s, 0, 100)))


def evaluate(rec: dict) -> dict:
    """Rate one stock at rec['price']. Returns only the calculated fields."""
    r = dict(rec)
    price, eps = num(r.get("price")), num(r.get("eps"))
    r["pe"] = price / eps if eps > 0 and price > 0 else math.nan
    fv = fair_value(r)
    r["upside_pct"] = (fv / price - 1) * 100 if fv > 0 and price > 0 else math.nan
    up, flags, score = r["upside_pct"], risk_flags(r), quality_score(r)
    growth = num(r.get("pat_growth_yoy"))

    note = ""
    ind = _industry(r)
    is_holding = is_financial(r) and re.search(r"\bholdings?\b|\binvestment corporation\b", str(r.get("name") or ""), re.I)
    if ind in LIFE_INSURERS:
        note = "Life and health insurers need special measures (such as embedded value) that this app does not have"
    elif is_holding:
        note = "Holding company: its worth depends on the shares it owns"
    elif math.isnan(up):
        note = "Not enough profit data to estimate a fair price"
    elif up > MAX_BELIEVABLE_UPSIDE:
        note = f"Looks {up:.0f}% too cheap. That usually means a hidden problem or peak profits, not a bargain"
    elif is_cyclical(r):
        note = "Profits swing with commodity prices, so the fair price is less certain"

    if flags:
        signal, score = AVOID, min(score, 39)
    elif score < 45:
        signal = AVOID
    elif math.isnan(up) or up > MAX_BELIEVABLE_UPSIDE or ind in LIFE_INSURERS or is_holding:
        signal = CHECK
    elif score >= 60 and up < 0:
        signal = WAIT
    elif score >= 70 and up >= STRONG_UPSIDE and not is_cyclical(r) and not growth < -10:
        signal = BUY
    elif score >= 60:
        signal = BUY_PARTS
    else:
        signal = HOLD
    if signal == AVOID and not flags:
        flags = ["Weak business numbers (low returns, growth or safety)"]
    return {
        "pe": r["pe"], "peg": peg_ratio(r), "fair_pe": fair_pe(r), "fair_value": fv, "upside_pct": up,
        "score": score, "verdict": signal, "veto_reasons": " | ".join(flags), "model_note": note,
    }


def pick_block(r: dict) -> str:
    """Why a BUY-rated stock should still not be bought today. Empty = fine."""
    move, target, n = num(r.get("ret_2d")), num(r.get("analyst_target")), num(r.get("analyst_count"))
    if move >= 5:
        return f"Already up {move:.1f}% in 2 sessions: don't chase"
    if move <= -5:
        return f"Down {abs(move):.1f}% in 2 sessions: check the news and let it settle"
    if n >= 5 and target < num(r.get("price")):
        return "Analysts' average target is below today's price"
    return ""


def pick_score(r: dict) -> float:
    """Ranking for 'best today': 55% quality, 30% discount to fair price, 15% price trend."""
    trend = 50.0
    price, avg = num(r.get("price")), num(r.get("sma50"))
    if price > 0 and avg > 0:
        trend = clamp(50 + (price / avg - 1) * 500, 0, 100)
    return round(0.55 * num(r["score"]) + 0.30 * clamp(num(r["upside_pct"]), 0, 40) / 40 * 100 + 0.15 * trend, 1)


def reasons(r: dict) -> list[str]:
    """Plain-English points in favour."""
    out = []
    up, pe, roe, roce, pg, sg, de, inst = (num(r.get(k)) for k in (
        "upside_pct", "pe", "roe", "roce", "pat_growth_yoy", "sales_growth_yoy", "debt_to_equity", "fii_dii_pct"))
    if up >= 5:
        out.append(f"Price is below our fair estimate (room of about {up:.0f}%)")
    ret, label = (roe, "shareholders' money") if is_financial(r) or not has(roce) else (roce, "money used in the business")
    if ret >= 15:
        out.append(f"Earns ₹{ret:.0f} a year on every ₹100 of {label}")
    if pg >= 10:
        out.append(f"Latest quarter's profit up {pg:.0f}% on last year")
    elif sg >= 10:
        out.append(f"Latest quarter's sales up {sg:.0f}% on last year")
    if de <= 0.3 and not is_financial(r):
        out.append("Little or no debt")
    if inst >= 20:
        out.append(f"Large institutions own {inst:.0f}%")
    return out


def cautions(r: dict) -> list[str]:
    out = [x for x in str(r.get("veto_reasons") or "").split(" | ") if x]
    if r.get("model_note"):
        out.append(r["model_note"])
    if 30 < num(r.get("onetime_4q_pct")) <= 50 and not is_financial(r):
        out.append(f"{num(r['onetime_4q_pct']):.0f}% of the last year's profit is other income, not the main business")
    up, pg, sg, avg, price = (num(r.get(k)) for k in (
        "upside_pct", "pat_growth_yoy", "sales_growth_yoy", "sma50", "price"))
    if up < 0:
        out.append(f"Costs about {price / num(r.get('fair_value')) * 100 - 100:.0f}% more than our fair estimate")
    if pg < 0:
        out.append(f"Latest quarter's profit fell {abs(pg):.0f}% on last year")
    if sg < 0:
        out.append(f"Latest quarter's sales fell {abs(sg):.0f}% on last year")
    if price > 0 and avg > 0 and price < avg * 0.97:
        out.append("Trading below its 50-day average, so the trend is weak")
    return out


def split_money(amount: float, prices: list[float], max_share: float = 0.4) -> list[int]:
    """Whole shares, as evenly as possible, best-ranked first. No stock gets over 40% unless it is the only one."""
    cap = amount if len(prices) == 1 else amount * max_share
    shares, left = [0] * len(prices), amount
    while True:
        options = [i for i, p in enumerate(prices) if p > 0 and p <= left and (shares[i] + 1) * p <= cap]
        if not options:
            return shares
        i = min(options, key=lambda j: shares[j] * prices[j])
        shares[i] += 1
        left -= prices[i]
