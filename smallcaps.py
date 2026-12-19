"""Small-cap radar for short-term (day / weekly) trading. Free: Nasdaq's public screener + Yahoo Finance (yfinance).

Writes data/smallcaps.csv: the 200 best short-term setups among US small caps, plus data/smallcaps_status.json.

Universe: US-listed common stocks, market cap $30M-$5B, price $1-$50, average daily dollar volume of $2M+
(enough to get in and out). Each stock gets indicators from 6 months of daily bars and a setup score (0-100):
  trend (30)      close above its 20- and 50-day averages, and the 20-day above the 50-day
  momentum (20)   5-day and 20-day gains (capped, so a spike doesn't dominate)
  volume (20)     relative volume: the last session's volume against the 20-day average
  breakout (15)   how close the close is to its 20-day high
  insiders (10)   an officer or director bought $25k+ of stock in the last 30 days (openinsider.com)
  analysts (5)    70%+ buy ratings among 3+ analysts
  penalties       a 25%+ jump in the last session (chasing jumps lost money in our 2023-2026 backtest),
                  RSI over 80, daily range (ATR) over 15%, price under $2
Each row gets a plan sized to its volatility: stop 1.5 ATR below the price, target 3 ATR above (risk:reward 1:2).
Not investment advice.
"""
import csv, io, json, math, os, re, sys, time, datetime as dt
import requests
import pandas as pd
import yfinance as yf

OUT, STATUS = "data/smallcaps.csv", "data/smallcaps_status.json"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
COLS = ["sym", "name", "sector", "industry", "mcap_m", "price", "chg1", "chg5", "chg20", "rv", "atr_pct", "rsi", "ma20", "ma50",
        "high20", "from_high20", "dvol_m", "score", "tags", "stop", "target", "insider", "ins_date", "ins_value_k",
        "buy", "hold", "sell", "tgt_mean", "news", "updated"]
status = {"started": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "steps": {}}


def step(name, **kw):
    status["steps"][name] = kw
    print(name, kw, flush=True)


def money(s):
    try:
        return float(str(s).replace("$", "").replace(",", "").strip() or "nan")
    except ValueError:
        return float("nan")


def clean_sym(sym):
    sym = (sym or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{1,5}", sym) or (len(sym) == 5 and sym[-1] in "WRUZ"):
        return None  # skips preferreds, warrants, rights and units
    return sym


def universe_nasdaq():
    h = {**UA, "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
    r = requests.get("https://api.nasdaq.com/api/screener/stocks", params={"tableonly": "true", "limit": "10000", "download": "true"},
                     headers=h, timeout=25)
    r.raise_for_status()
    out = []
    for x in r.json()["data"]["rows"]:
        sym = clean_sym(x.get("symbol"))
        price, mcap, vol = money(x.get("lastsale")), money(x.get("marketCap")), money(x.get("volume"))
        if sym and 1 <= price <= 50 and 50e6 <= mcap <= 3e9 and vol >= 50_000:
            out.append({"sym": sym, "name": x.get("name", "").replace(" Common Stock", "")[:60], "sector": x.get("sector") or "",
                        "industry": x.get("industry") or "", "mcap_m": round(mcap / 1e6)})
    return out


ISHARES = {"IWM": "239710/ishares-russell-2000-etf/1467271812596.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund",
           "IWC": "239716/ishares-microcap-etf/1467271812596.ajax?fileType=csv&fileName=IWC_holdings&dataType=fund"}


def universe_ishares():
    """Russell 2000 + Russell Microcap members from iShares' public holdings files (small caps by construction)."""
    out, seen = [], set()
    for fund, path in ISHARES.items():
        r = requests.get("https://www.ishares.com/us/products/" + path, headers={"User-Agent": UA["User-Agent"]}, timeout=40)
        r.raise_for_status()
        lines = r.text.splitlines()
        start = next(i for i, l in enumerate(lines) if l.startswith("Ticker"))
        for row in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
            if (row.get("Asset Class") or "") != "Equity":
                continue
            sym = clean_sym(row.get("Ticker"))
            if sym and sym not in seen:
                seen.add(sym)
                out.append({"sym": sym, "name": (row.get("Name") or "").title()[:60], "sector": row.get("Sector") or "", "industry": "", "mcap_m": ""})
    return out


def universe_symdir():
    """Every Nasdaq / NYSE / NYSE American common stock from the Nasdaq Trader symbol directory (no market cap)."""
    out = []
    for f, col in (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol")):
        r = requests.get("https://www.nasdaqtrader.com/dynamic/SymDir/" + f, headers={"User-Agent": UA["User-Agent"]}, timeout=40)
        r.raise_for_status()
        for row in csv.DictReader(io.StringIO(r.text), delimiter="|"):
            sym = clean_sym(row.get(col))
            name = row.get("Security Name") or ""
            if sym and row.get("ETF") != "Y" and row.get("Test Issue") != "Y" and not re.search(r"warrant|right|unit|preferred|depositary|notes", name, re.I):
                nm = re.sub(r"\s*(Class [A-Z] )?(Common Stock|Ordinary Shares|Common Shares|American Depositary Shares).*$", "", name.split(" - ")[0], flags=re.I)
                out.append({"sym": sym, "name": nm.strip(" ,")[:60], "sector": "", "industry": "", "mcap_m": ""})
    return out


def universe():
    for name, fn in (("nasdaq", universe_nasdaq), ("ishares", universe_ishares), ("symdir", universe_symdir)):
        try:
            u = fn()
            if len(u) > 300:
                status["universe_source"] = name
                return u
            status.setdefault("universe_errors", {})[name] = f"only {len(u)} stocks"
        except Exception as e:
            status.setdefault("universe_errors", {})[name] = f"{type(e).__name__}: {str(e)[:150]}"
    raise RuntimeError("no universe source worked")


def insiders():
    """Officer/director open-market buys of $25k+ in the last 30 days, from openinsider.com (free, public SEC Form 4 data)."""
    url = "http://openinsider.com/screener?s=&o=&pl=&ph=&ll=&lh=&fd=30&fdr=&td=0&tdr=&fdlyl=&fdlyh=&daysago=&xp=1&vl=25&vh=&ocl=&och=&sic1=-1&sicl=100&sich=9999&isofficer=1&iscob=1&isceo=1&ispres=1&iscoo=1&iscfo=1&isgc=1&isvp=1&isdirector=1&grp=0&nfl=&nfh=&nil=&nih=&nol=&noh=&v2l=&v2h=&oc2l=&oc2h=&sortcol=0&cnt=1000&page=1"
    r = requests.get(url, headers={"User-Agent": UA["User-Agent"]}, timeout=60)
    r.raise_for_status()
    t = [x for x in pd.read_html(io.StringIO(r.text)) if any("Ticker" in str(c) for c in x.columns)][0]
    t.columns = [re.sub(r"\s+", " ", str(c)).strip() for c in t.columns]
    best = {}
    for _, row in t.iterrows():
        sym = str(row.get("Ticker", "")).strip().upper()
        val = money(row.get("Value", "0")) / 1000
        date = str(row.get("Trade Date", ""))[:10]
        who = str(row.get("Title", ""))[:30]
        if sym and (sym not in best or val > best[sym][2]):
            best[sym] = (who, date, round(val))
    return best


def rsi(c, n=14):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, float("nan")))


def indicators(df):
    df = df.dropna(subset=["Close"])
    if len(df) < 55:
        return None
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    p = float(c.iloc[-1])
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1])
    vavg = float(v.iloc[-21:-1].mean())
    high20 = float(h.iloc[-20:].max())
    return {"price": round(p, 3), "chg1": round((p / c.iloc[-2] - 1) * 100, 2), "chg5": round((p / c.iloc[-6] - 1) * 100, 2),
            "chg20": round((p / c.iloc[-21] - 1) * 100, 2), "rv": round(float(v.iloc[-1]) / vavg, 2) if vavg else None,
            "atr_pct": round(atr / p * 100, 2), "rsi": round(float(rsi(c).iloc[-1]), 1), "ma20": round(float(c.iloc[-20:].mean()), 3),
            "ma50": round(float(c.iloc[-50:].mean()), 3), "high20": round(high20, 3), "from_high20": round((p / high20 - 1) * 100, 2),
            "dvol_m": round(float((c.iloc[-20:] * v.iloc[-20:]).mean()) / 1e6, 2), "atr": atr}


def score(x):
    tags, s = [], 0.0
    up20, up50, stack = x["price"] > x["ma20"], x["price"] > x["ma50"], x["ma20"] > x["ma50"]
    s += 10 * up20 + 10 * up50 + 10 * stack
    s += max(0, min(x["chg5"], 20)) / 20 * 12 + max(0, min(x["chg20"], 40)) / 40 * 8
    rv = x["rv"] or 0
    s += max(0, min((rv - 1) / 2, 1)) * 20
    s += max(0, 1 - abs(x["from_high20"]) / 10) * 15
    if x.get("insider"):
        s += 10; tags.append("קניית מנהלים")
    if x.get("buy") != "" and x.get("buy") is not None:
        n = x["buy"] + x["hold"] + x["sell"]
        if n >= 3 and x["buy"] / n >= 0.7:
            s += 5; tags.append("אנליסטים חיוביים")
    if up20 and up50 and stack and x["chg5"] > 5:
        tags.append("מומנטום")
    if x["from_high20"] >= -1.5 and rv >= 1.5:
        tags.append("פריצה")
    if rv >= 3:
        tags.append("מחזור חריג")
    if x["chg1"] >= 25:
        s -= 15; tags.append("כבר זינקה")
    if x["rsi"] and x["rsi"] > 80:
        s -= 10; tags.append("קנויה יתר")
    if x["atr_pct"] > 15:
        s -= 5; tags.append("תנודתית מאוד")
    if x["price"] < 2:
        s -= 5
    x["score"] = max(0, round(s))
    x["tags"] = "|".join(tags)
    x["stop"] = round(max(0.01, x["price"] - 1.5 * x["atr"]), 3)
    x["target"] = round(x["price"] + 3 * x["atr"], 3)
    return x


def enrich(x, with_news):
    """Market cap, sector and industry, analyst ratings and target; the latest headline (last 3 weeks) for the top names."""
    try:
        t = yf.Ticker(x["sym"])
        info = t.get_info() or {}
        if info.get("marketCap"):
            x["mcap_m"] = round(info["marketCap"] / 1e6)
        x["sector"] = x["sector"] or info.get("sector") or ""
        x["industry"] = x["industry"] or info.get("industry") or ""
        x["tgt_mean"] = info.get("targetMeanPrice") or ""
        rec = t.get_recommendations()
        if rec is not None and len(rec):
            r0 = rec.iloc[0]
            x["buy"] = int(r0.get("strongBuy", 0)) + int(r0.get("buy", 0))
            x["hold"] = int(r0.get("hold", 0))
            x["sell"] = int(r0.get("sell", 0)) + int(r0.get("strongSell", 0))
        if with_news:
            cutoff = (dt.date.today() - dt.timedelta(days=21)).isoformat()
            for n in t.get_news(count=5) or []:
                c = n.get("content", n)
                title, when = c.get("title") or "", (c.get("pubDate") or c.get("displayTime") or "")[:10]
                if title and when >= cutoff:
                    x["news"] = (when + " " + title)[:160].replace("\n", " ")
                    break
    except Exception as e:
        print(x["sym"], "enrich failed:", type(e).__name__, str(e)[:80], file=sys.stderr)
    return x


def main():
    os.makedirs("data", exist_ok=True)
    t0 = time.time()
    try:
        uni = universe()
        step("universe", count=len(uni))
    except Exception as e:
        step("universe", error=f"{type(e).__name__}: {str(e)[:200]}")
        json.dump(status, open(STATUS, "w"), indent=1)
        sys.exit(1)
    try:
        ins = insiders()
        step("insiders", count=len(ins))
    except Exception as e:
        ins = {}
        step("insiders", error=f"{type(e).__name__}: {str(e)[:200]}")

    rows, syms = [], [u["sym"] for u in uni]
    by = {u["sym"]: u for u in uni}
    for i in range(0, len(syms), 200):
        batch = syms[i:i + 200]
        try:
            df = yf.download(batch, period="6mo", interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)
        except Exception as e:
            print("download failed", type(e).__name__, str(e)[:100], file=sys.stderr)
            continue
        for s in batch:
            try:
                ind = indicators(df[s] if len(batch) > 1 else df)
            except Exception:
                ind = None
            if not ind or not (2 <= ind["dvol_m"] <= 300) or not (1 <= ind["price"] <= 50):
                continue
            x = {**by[s], **ind, "buy": "", "hold": "", "sell": "", "tgt_mean": "", "news": "", "insider": "", "ins_date": "", "ins_value_k": ""}
            if s in ins:
                x["insider"], x["ins_date"], x["ins_value_k"] = ins[s]
            rows.append(x)
    step("history", liquid=len(rows), seconds=round(time.time() - t0), source=status.get("universe_source"))

    rows = sorted((score(x) for x in rows), key=lambda x: -x["score"])
    cand = rows[:240]
    cand += [x for x in rows[240:] if x["insider"]][:30]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        cand = list(ex.map(lambda ix: enrich(ix[1], ix[0] < 110), enumerate(cand)))
    known = [x for x in cand if x["mcap_m"] != ""]
    step("enrich", candidates=len(cand), with_mcap=len(known), seconds=round(time.time() - t0))
    small = [x for x in cand if x["mcap_m"] == "" or 30 <= x["mcap_m"] <= 5000]  # $30M-$5B; unknown caps stay
    final = sorted((score(x) for x in small), key=lambda x: -x["score"])[:200]
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for x in final:
            w.writerow({**x, "updated": now})
    step("done", rows=len(final), seconds=round(time.time() - t0), top=[x["sym"] for x in final[:10]])
    json.dump(status, open(STATUS, "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
