# Indian Stock Guide for Beginners

A Streamlit app that rates about 500 NSE companies in plain English, using the latest prices each time it is opened.

| Screen | What it shows |
|---|---|
| Best today | The top-ranked stock right now, up to four more from other sectors, and how to split your money |
| Big movers | Stocks up or down more than 5% in total over the last 2 trading sessions |
| All stocks | Search and filter every company |
| My holdings | Upload a broker file; one clear suggestion per holding |
| Check a stock | Reasons for and against any company, with recent quarters |

## How it stays current
- **Prices:** fetched from Yahoo Finance when the page opens, and kept for 5 minutes. Every rating is recalculated at those prices.
- **Company results:** `.github/workflows/daily_update.yml` refreshes `stocks.db` at about 5 PM IST, Monday to Friday. If fewer than 250 stocks load, it fails and keeps the previous database.
- If Yahoo is unavailable, the app says so and uses the prices saved by the last update.

## How a stock becomes "Best today"
1. Rated **Buy**: quality score of 70+, fair estimate 15% to 60% above the price, no safety flag, not a commodity-type company.
2. Not up or down 5% or more in the last 2 sessions, and not above the average analyst target (when 5+ analysts cover it).
3. Ranked by quality (55%), room to fair estimate (30%) and price trend (15%). One stock per sector.

The fair estimate is a rule of thumb, not a tested forecast. All rules and numbers are in `scoring.py`.

## Files
`streamlit_app.py` screens · `scoring.py` rating rules · `market.py` latest prices · `holdings.py` broker files ·
`db.py` database · `update_data.py` daily update · `tests/` checks

## Put it online
1. Copy everything into the GitHub repository, including the `.github` and `.streamlit` folders.
2. GitHub > Actions > **Daily stock update** > **Run workflow**.
3. On [share.streamlit.io](https://share.streamlit.io), deploy `streamlit_app.py`.

Run on your computer: `pip install -r requirements.txt`, then `streamlit run streamlit_app.py`.

For learning only. This is not investment advice.
