"""Daily S&P 500 scan for the "התיק שלי" app. Free: Yahoo Finance via yfinance, run by GitHub Actions.

Writes data/sp500.csv, one row per S&P 500 member:
  sym, name, sector, price, chg_pct, target, buy, hold, sell, high52, ma50, ma200, n_target, updated
  - target  : mean analyst price target
  - buy/hold/sell : current-month analyst recommendation counts (strong buy + buy / hold / sell + strong sell)
  - high52, ma50, ma200 : 52-week high, 50- and 200-day moving averages
  - updated : UTC time the analyst fields were last fetched; price_at : UTC time of the price
Set MODE=prices for a light run that only refreshes prices (one batched download).
A stock whose fetch fails keeps its previous row, so one bad run never wipes data.
"""
import csv, io, os, sys, time, random, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests
import yfinance as yf

OUT = "data/sp500.csv"
COLS = ["sym", "name", "sector", "price", "chg_pct", "target", "buy", "hold", "sell", "high52", "ma50", "ma200", "n_target", "updated", "price_at"]
LIST_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"


def members():
    rows = list(csv.DictReader(io.StringIO(requests.get(LIST_URL, timeout=30).text)))
    return [{"sym": r["Symbol"].replace(".", "-"), "name": r["Security"], "sector": r["GICS Sector"]} for r in rows]


def num(v, nd=4):
    try:
        x = float(v)
        return "" if x != x else round(x, nd)
    except (TypeError, ValueError):
        return ""


def fetch(m, tries=4):
    s = m["sym"]
    for i in range(tries):
        try:
            t = yf.Ticker(s)
            info = t.get_info() or {}
            rec = t.get_recommendations()
            b = h = sl = ""
            if rec is not None and len(rec):
                r0 = rec[rec["period"] == "0m"].iloc[0] if "period" in rec and (rec["period"] == "0m").any() else rec.iloc[0]
                b = int(r0.get("strongBuy", 0)) + int(r0.get("buy", 0))
                h = int(r0.get("hold", 0))
                sl = int(r0.get("sell", 0)) + int(r0.get("strongSell", 0))
            price = info.get("currentPrice") or info.get("regularMarketPrice")
            if not price:
                raise ValueError("no price")
            return {**m, "price": num(price, 2), "chg_pct": num(info.get("regularMarketChangePercent"), 3),
                    "target": num(info.get("targetMeanPrice"), 2), "buy": b, "hold": h, "sell": sl,
                    "high52": num(info.get("fiftyTwoWeekHigh"), 2), "ma50": num(info.get("fiftyDayAverage"), 2),
                    "ma200": num(info.get("twoHundredDayAverage"), 2), "n_target": info.get("numberOfAnalystOpinions") or "",
                    "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "price_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        except Exception as e:  # rate limit or a hiccup: back off and retry
            wait = (2 ** i) * 5 + random.random() * 3
            print(f"{s}: try {i + 1} failed ({type(e).__name__}: {str(e)[:80]}), waiting {wait:.0f}s", file=sys.stderr)
            time.sleep(wait)
    return None


def prices_only(prev):
    """Light run: latest price and daily change for every stock in one batched download; analyst fields kept."""
    syms = list(prev)
    df = yf.download(syms, period="5d", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok = 0
    for s in syms:
        try:
            c = df[s]["Close"].dropna()
            if len(c) >= 2:
                prev[s]["price"] = num(c.iloc[-1], 2)
                prev[s]["chg_pct"] = num((c.iloc[-1] / c.iloc[-2] - 1) * 100, 3)
                prev[s]["price_at"] = now
                ok += 1
        except Exception:
            pass
    return ok


def main():
    prev = {}
    if os.path.exists(OUT):
        prev = {r["sym"]: r for r in csv.DictReader(open(OUT, encoding="utf-8"))}
    if os.environ.get("MODE") == "prices" and prev:
        ok = prices_only(prev)
        with open(OUT, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
            w.writeheader()
            w.writerows(prev.values())
        print(f"prices refreshed for {ok}/{len(prev)}")
        return
    ms = members()
    t0 = time.time()
    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(fetch, ms))
    rows, ok = [], 0
    for m, g in zip(ms, got):
        if g:
            ok += 1
            rows.append(g)
        elif m["sym"] in prev:
            rows.append({**prev[m["sym"]], "name": m["name"], "sector": m["sector"]})
        else:
            rows.append({**m})
    os.makedirs("data", exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    with_t = sum(1 for r in rows if r.get("target") not in ("", None))
    print(f"fetched {ok}/{len(ms)} in {time.time() - t0:.0f}s; {with_t} with analyst targets")
    if ok < len(ms) * 0.5:
        sys.exit("fewer than half the stocks were fetched; kept previous data where possible")


if __name__ == "__main__":
    main()
