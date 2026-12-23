import math
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import holdings as hd
import market
import scoring as sc
import update_data as ud
from db import last_four

GOOD = dict(symbol="X.NS", name="X", sector="Technology", industry="Information Technology Services", price=100.0, eps=5.0,
            roe=25, roce=30, debt_to_equity=0.1, sales_growth_yoy=12, pat_growth_yoy=15, ocf_to_pat_ratio=1.0,
            fii_dii_pct=30, pat_ttm_cr=100, onetime_4q_pct=5)


def rate(**kw):
    return sc.evaluate({**GOOD, **kw})


def test_good_company_is_buy_and_expensive_one_waits():
    assert rate()["verdict"] == sc.BUY
    assert rate(price=400.0)["verdict"] == sc.WAIT


def test_buy_signals_never_above_fair_value():
    for price in range(60, 400, 5):
        r = rate(price=float(price))
        if r["verdict"] in (sc.BUY, sc.BUY_PARTS):
            assert 0 <= r["upside_pct"] <= sc.MAX_BELIEVABLE_UPSIDE


def test_too_cheap_to_be_true_is_not_a_buy():
    assert rate(price=20.0)["verdict"] == sc.CHECK


def test_bank_not_blocked_for_cash_flow_but_factory_is():
    assert not sc.risk_flags({**GOOD, "sector": "Financial Services", "industry": "Banks - Regional", "ocf_to_pat_ratio": -4})
    assert rate(ocf_to_pat_ratio=0.2)["verdict"] == sc.AVOID


def test_hype_words_ignore_big_tech():
    assert not sc.is_hype("metaverse and web3 services", "Technology", 450000, 15, 30)
    assert sc.is_hype("supplies bouncers to celebrity events", "Industrials", 1000, 20, 5)


def test_utilities_and_credit_do_not_get_it_multiple():
    flat = dict(sales_growth_yoy=12, pat_growth_yoy=12, roce=15, roe=15)
    assert sc.fair_pe({"sector": "Utilities", "industry": "Utilities - Regulated Electric", **flat}) == 14
    assert sc.fair_pe({"sector": "Financial Services", "industry": "Credit Services", **flat}) == 16


def test_peak_cycle_profit_is_reduced():
    r = {"industry": "Steel", "eps": 100, "pat_ttm_cr": 200, "pat_3y_avg_cr": 100}
    assert sc.normal_eps(r) == 50


def test_missing_data_never_crashes_or_buys():
    r = sc.evaluate({"symbol": "Y.NS", "price": 10})
    assert r["verdict"] == sc.AVOID or r["verdict"] == sc.CHECK
    assert sc.evaluate({})["verdict"] not in (sc.BUY, sc.BUY_PARTS)


def test_eps_after_split_uses_quarters():
    assert sc.reliable_eps(100, 100, 1000, 50) == pytest.approx(5)   # Yahoo said 1, the quarters say 5
    assert sc.reliable_eps(100, 20, 1000, 50) == pytest.approx(5)


def test_pick_block():
    assert "chase" in sc.pick_block({"ret_2d": 6})
    assert "settle" in sc.pick_block({"ret_2d": -6})
    assert sc.pick_block({"ret_2d": 1, "price": 100, "analyst_target": 120, "analyst_count": 9}) == ""


def series(values, end="2026-12-23"):
    return pd.Series(values, index=pd.bdate_range(end=end, periods=len(values)), dtype=float)


def test_two_session_move_is_cumulative():
    r = market.summarise("A.NS", series([90, 100, 103, 106.09]))
    assert r["ret_2d"] == pytest.approx(6.09)
    assert r["session"] == date(2026, 12, 23) and r["base_session"] == date(2026, 12, 21)
    assert market.summarise("A.NS", series([100, 101])) is None


def test_stocks_that_did_not_trade_are_left_out():
    rows = [market.summarise(s, series([1, 2, 3])) for s in "ABC"] + [market.summarise("OLD", series([1, 2, 3], "2026-12-18"))]
    assert set(market.finish(rows)["symbol"]) == set("ABC")


def test_price_label():
    d = date(2026, 12, 23)
    assert market.price_label(d, datetime(2026, 12, 23, 11, 0, tzinfo=market.IST)).startswith("Live")
    assert market.price_label(d, datetime(2026, 12, 23, 18, 0, tzinfo=market.IST)).startswith("Closing")


MASTER = pd.DataFrame({"symbol": ["ITC.NS", "NTPC.NS", "SBIN.NS", "INFY.NS"], "isin": [None, None, None, "INE009A01021"],
                       "name": ["ITC Limited", "NTPC Limited", "State Bank of India", "Infosys Limited"]})


@pytest.mark.parametrize("name,isin,expected", [
    ("ITC HOTELS LTD", "", ""), ("NTPC GREEN ENERGY LTD", "", ""), ("STATE BANK OF INDIA", "", "SBIN.NS"),
    ("ITC-EQ", "", "ITC.NS"), ("anything", "INE009A01021", "INFY.NS"), ("ITC LTD", "", "ITC.NS"), ("ROSSARI", "", "ROSSARI.NS")])
def test_matching_never_guesses(name, isin, expected):
    assert hd.match_symbol(name, isin, MASTER) == expected


def test_groww_style_file_and_weighted_average():
    text = "Name,Someone\nHoldings as on 23 Dec\n\nStock Name,ISIN,Quantity,Average buy price,Closing price\nITC LTD,,10,\"1,000\",300\nITC LTD,,30,200,300\nTotal,,40,,\n"
    df = hd.read_holdings("h.csv", text.encode())
    assert len(df) == 2
    df["symbol"] = "ITC.NS"
    out = hd.combine(df)
    assert out.loc[0, "qty"] == 40 and out.loc[0, "avg_price"] == 400


def test_zerodha_style_file():
    df = hd.read_holdings("h.csv", b'"Instrument","Qty.","Avg. cost","LTP","Cur. val"\n"ITC",5,300.5,301,1505\n')
    assert df.loc[0, "avg_price"] == 300.5 and df.loc[0, "broker_cmp"] == 301


def test_asm_json_and_failure():
    payload = {"longterm": {"data": [{"symbol": "ABC", "x": 1}]}, "shortterm": {"data": [{"symbol": "M&M"}]}}
    assert ud.parse_asm(payload) == {"ABC.NS", "M&M.NS"}


def test_regulator_words():
    assert ud.infer_regulator("Utilities", "Utilities - Regulated Electric") == "CERC / SERC"
    assert ud.infer_regulator("Industrials", "Security & Protection Services") == "SEBI"


def test_dollar_results_are_converted():
    q = ud.build_quarters("INFY.NS", pd.DataFrame({pd.Timestamp("2026-09-30"): {"Total Revenue": 5e9, "Net Income": 8e8}}), 90.0)
    assert q[0]["sales_cr"] == pytest.approx(45000) and q[0]["pat_cr"] == pytest.approx(7200)


def test_last_four_needs_a_full_year():
    q = pd.DataFrame({"quarter_date": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"], "pat_cr": [1, 1, 1, 1.0], "onetime_cash_cr": 0.5})
    assert last_four(q) == (4.0, 50.0)
    assert math.isnan(last_four(q.head(3))[0])


def test_split_money():
    prices = [7260.0, 2500.0, 84.0]
    shares = sc.split_money(25000, prices)
    assert all(shares) and sum(n * p for n, p in zip(shares, prices)) <= 25000
    assert all(n * p <= 10000 for n, p in zip(shares, prices))
    assert sc.split_money(1000, [5000.0]) == [0]
