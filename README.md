# sp500-data

Free daily data for the "התיק שלי" portfolio app: every S&P 500 member with price, analyst mean target, buy/hold/sell counts, 52-week high and 50/200-day moving averages.

- `scan.py` pulls it from Yahoo Finance (yfinance) and writes `data/sp500.csv`.
- GitHub Actions runs a full scan five times every US trading day (GitHub often starts scheduled runs late) and refreshes prices every 30 minutes during the session (see `.github/workflows/scan.yml`); you can also run it by hand from the Actions tab.
- A Google Sheet imports the CSV with `IMPORTDATA` and adds live prices with `GOOGLEFINANCE`; the app reads the sheet through the Google Sheets connector.

Public market data only. Not investment advice.

## Small-cap radar

`smallcaps.py` scans US small caps (market cap $50M-$3B, price $1-$50, $2M+ average daily dollar volume) for short-term setups and writes the best 200 to `data/smallcaps.csv`: trend, momentum, relative volume, distance from the 20-day high, RSI, daily range (ATR), insider buys (openinsider.com), analyst ratings and the latest headline, with a volatility-based stop and target. It runs with every scan. See the docstring for the scoring.
