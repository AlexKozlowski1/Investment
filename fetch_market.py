#!/usr/bin/env python3
"""
Market journal updater.

Runs once per trading day (via GitHub Actions) and adds a row to
data/market_journal.csv with:
  - index levels and daily changes (S&P 500, Nasdaq, Dow, VIX, 10-yr yield, oil, gold, bitcoin)
  - S&P 500 sector moves (via the SPDR sector ETFs)
  - prices for the tickers in watchlist.txt
  - the day's top market headlines, tagged by topic and tone

The CSV opens in Excel and imports directly into the Market Journal dashboard.

Usage:
  python fetch_market.py                 # update the latest trading day (normal daily run)
  python fetch_market.py --backfill 365  # also fill in prices for the past 365 days
  python fetch_market.py --no-news       # prices only
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "market_journal.csv"
WATCHLIST_FILE = ROOT / "watchlist.txt"

# Column names match the Market Journal dashboard's import format.
INDICES = {
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "dow": "^DJI",
    "vix": "^VIX",
    "us10y": "^TNX",
    "wti": "CL=F",
    "gold": "GC=F",
    "bitcoin": "BTC-USD",
}
SECTORS = {
    "Technology": "XLK",
    "Communication": "XLC",
    "Consumer Disc.": "XLY",
    "Consumer Staples": "XLP",
    "Health Care": "XLV",
    "Financials": "XLF",
    "Industrials": "XLI",
    "Energy": "XLE",
    "Materials": "XLB",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
}
COLUMNS = (
    ["date"]
    + list(INDICES)
    + [f"{k}_chg" for k in INDICES]
    + ["news_sentiment", "summary", "themes", "headlines", "news_json", "sectors_json", "watch_json"]
)

# Free RSS feeds. If one is down, the others still work.
FEEDS = [
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069",   # CNBC markets
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",  # CNBC top news
    "https://feeds.content.dowjones.io/public/rss/mw_topstories",                           # MarketWatch
    "https://news.google.com/rss/search?q=stock+market+when:1d&hl=en-US&gl=US&ceid=US:en",   # Google News
]
MAX_HEADLINES = 8

# Topic rules: the first matching topic wins, so more specific topics come first.
CATEGORY_RULES = [
    ("Crypto", ["bitcoin", "crypto", "ether", "ethereum", "stablecoin"]),
    ("Fed & rates", ["fed", "fomc", "warsh", "powell", "rate hike", "rate cut", "interest rate", "treasury",
                     "yield", "yields", "inflation", "cpi", "pce", "bond"]),
    ("Energy", ["oil", "crude", "opec", "brent", "natural gas", "gasoline", "exxon", "chevron", "hormuz", "energy"]),
    ("Healthcare", ["fda", "drug", "pharma", "biotech", "lilly", "novo", "health", "vaccine", "unitedhealth",
                    "medicare", "glp-1"]),
    ("AI & tech", ["ai", "nvidia", "chip", "chips", "semiconductor", "openai", "anthropic", "microsoft", "apple",
                   "google", "alphabet", "meta", "amazon", "tesla", "broadcom", "software", "tech", "data center"]),
    ("Geopolitics", ["iran", "china", "tariff", "tariffs", "war", "sanction", "sanctions", "ukraine", "russia",
                     "israel", "houthi", "shutdown"]),
    ("Economy", ["jobs", "payrolls", "unemployment", "gdp", "retail sales", "consumer", "housing", "recession",
                 "economy", "manufacturing", "spending"]),
    ("Earnings", ["earnings", "revenue", "profit", "quarter", "guidance", "forecast", "results"]),
    ("Industrials", ["boeing", "caterpillar", "industrial", "airline", "airlines", "ge vernova", "defense"]),
]
POSITIVE = ["rally", "rallies", "surge", "surges", "jump", "jumps", "gain", "gains", "rise", "rises", "soar",
            "soars", "beat", "beats", "record high", "upgrade", "rebound", "rebounds", "climb", "climbs", "higher",
            "boost", "eases", "cools"]
NEGATIVE = ["fall", "falls", "drop", "drops", "slide", "slides", "plunge", "plunges", "tumble", "tumbles", "sink",
            "sinks", "miss", "misses", "downgrade", "selloff", "sell-off", "slump", "fear", "fears", "warn",
            "warns", "loss", "losses", "recession", "lower", "hike", "worst", "crash"]
COMPANY_NAMES = {
    "nvidia": "NVDA", "apple": "AAPL", "microsoft": "MSFT", "alphabet": "GOOGL", "google": "GOOGL",
    "amazon": "AMZN", "meta": "META", "tesla": "TSLA", "broadcom": "AVGO", "eli lilly": "LLY", "lilly": "LLY",
    "johnson & johnson": "JNJ", "unitedhealth": "UNH", "exxon": "XOM", "chevron": "CVX", "ge vernova": "GEV",
    "caterpillar": "CAT", "ge aerospace": "GE", "anthropic": "ANT", "spacex": "SPCX", "micron": "MU",
}


# ---------- helpers ----------

def log(msg: str) -> None:
    print(f"[market-journal] {msg}", flush=True)


def clean_num(x, digits=4):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, digits)


def load_watchlist() -> list[str]:
    if not WATCHLIST_FILE.exists():
        return ["NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META"]
    tickers = []
    for line in WATCHLIST_FILE.read_text().splitlines():
        line = line.split("#")[0].strip().upper()
        if line:
            tickers.append(line)
    return list(dict.fromkeys(tickers))


def download_closes(tickers: list[str], days: int, attempts: int = 3) -> pd.DataFrame:
    """Daily closing prices, one column per ticker. Retries because Yahoo occasionally rate-limits."""
    start = (datetime.now(timezone.utc) - timedelta(days=days + 10)).strftime("%Y-%m-%d")
    last_err = None
    for i in range(attempts):
        try:
            df = yf.download(tickers, start=start, interval="1d", auto_adjust=False,
                             progress=False, group_by="column", threads=True)
            if df is None or df.empty:
                raise RuntimeError("no rows returned")
            closes = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": tickers[0]})
            closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
            return closes
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"Price download attempt {i + 1} failed: {e}")
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"Could not download prices after {attempts} attempts: {last_err}")


def build_price_rows(closes: pd.DataFrame, watch: list[str], keep_days: int | None) -> dict[str, dict]:
    """One row per S&P 500 trading day."""
    if "^GSPC" not in closes.columns:
        raise RuntimeError("S&P 500 data missing from download")
    # Use the S&P's trading days as the calendar. Bitcoin trades on weekends and
    # futures can have odd holiday hours, so carry their last value forward a few days.
    filled = closes.ffill(limit=4)
    trading = filled[closes["^GSPC"].notna()]
    if keep_days:
        trading = trading.iloc[-(keep_days + 1):]  # +1 so the first kept day has a prior day for changes

    rows = {}
    prev = None
    for ts, rec in trading.iterrows():
        if prev is not None:
            date = ts.strftime("%Y-%m-%d")
            row = {"date": date}
            for col, tk in INDICES.items():
                v, pv = rec.get(tk), prev.get(tk)
                if tk == "^TNX":
                    # Yahoo quotes the 10-yr yield in percent; older data was sometimes 10x.
                    v = v / 10 if v and v > 20 else v
                    pv = pv / 10 if pv and pv > 20 else pv
                    chg = (v - pv) if pd.notna(v) and pd.notna(pv) else None  # percentage points
                else:
                    chg = ((v - pv) / pv * 100) if pd.notna(v) and pd.notna(pv) and pv else None
                row[col] = clean_num(v, 4)
                row[f"{col}_chg"] = clean_num(chg, 4)
            sectors = {}
            for name, tk in SECTORS.items():
                v, pv = rec.get(tk), prev.get(tk)
                if pd.notna(v) and pd.notna(pv) and pv:
                    sectors[name] = round((v - pv) / pv * 100, 2)
            watch_out = {}
            for tk in watch:
                v, pv = rec.get(tk), prev.get(tk)
                if pd.notna(v):
                    pct = round((v - pv) / pv * 100, 2) if pd.notna(pv) and pv else None
                    watch_out[tk] = [round(float(v), 2), pct]
            row["sectors_json"] = json.dumps(sectors, separators=(",", ":"))
            row["watch_json"] = json.dumps(watch_out, separators=(",", ":"))
            rows[date] = row
        prev = rec
    return rows


# ---------- news ----------

def _has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None


def categorize(title: str) -> str:
    t = title.lower()
    for cat, words in CATEGORY_RULES:
        if any(_has_word(t, w) for w in words):
            return cat
    return "Other"


def tone(title: str) -> int:
    t = title.lower()
    score = sum(_has_word(t, w) for w in POSITIVE) - sum(_has_word(t, w) for w in NEGATIVE)
    return 1 if score > 0 else -1 if score < 0 else 0


def tickers_in(title: str, watch: list[str]) -> list[str]:
    found = [tk for tk in watch if re.search(rf"\b{re.escape(tk)}\b", title)]
    low = title.lower()
    found += [tk for name, tk in COMPANY_NAMES.items() if _has_word(low, name)]
    return list(dict.fromkeys(found))


def fetch_headlines(watch: list[str]) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=36)
    seen, items = set(), []
    for url in FEEDS:
        try:
            feed = feedparser.parse(url, agent="Mozilla/5.0 (market-journal)")
        except Exception as e:  # noqa: BLE001
            log(f"Feed failed ({url}): {e}")
            continue
        source = feed.feed.get("title", "").split(" - ")[0].strip() or "News"
        for entry in feed.entries[:25]:
            title = re.sub(r"\s+", " ", entry.get("title", "")).strip()
            if not title:
                continue
            src = source
            if "news.google.com" in url and " - " in title:  # Google News appends " - Publisher"
                title, src = title.rsplit(" - ", 1)
            published = entry.get("published_parsed") or entry.get("updated_parsed")
            if published and datetime(*published[:6], tzinfo=timezone.utc) < cutoff:
                continue
            key = re.sub(r"[^a-z0-9]", "", re.sub(r"\s+-\s+[^-]{2,40}$", "", title).lower())[:60]
            if key in seen:
                continue
            seen.add(key)
            items.append({"t": title, "src": src, "link": entry.get("link", "")})
    log(f"Collected {len(items)} recent headlines from {len(FEEDS)} feeds")

    # Rank: market-related topics first, then keep feed order (feeds list most important first).
    for it in items:
        it["cat"] = categorize(it["t"])
        it["s"] = tone(it["t"])
        it["tk"] = tickers_in(it["t"], watch)
    market = [it for it in items if it["cat"] != "Other"]
    if len(market) >= 5:  # plenty of market news, so drop unrelated stories
        items = market
    items.sort(key=lambda it: it["cat"] == "Other")
    return items[:MAX_HEADLINES]


def enrich_with_claude(headlines: list[dict], day_row: dict) -> tuple[list[dict], str, list[str]] | None:
    """Optional: if ANTHROPIC_API_KEY is set, ask Claude for better topic/tone tags and a plain-English summary."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not headlines:
        return None
    try:
        import anthropic
    except ImportError:
        log("anthropic package not installed; using keyword tagging")
        return None
    model = os.environ.get("ANTHROPIC_MODEL") or "claude-haiku-5-5"
    moves = ", ".join(
        f"{k} {day_row.get(k)} ({day_row.get(k + '_chg')})" for k in INDICES if day_row.get(k) is not None
    )
    listing = "\n".join(f"{i}. {h['t']} ({h['src']})" for i, h in enumerate(headlines))
    prompt = f"""Market data for {day_row['date']} (level and daily % change; us10y change is in percentage points): {moves}

Headlines:
{listing}

Return ONLY a JSON object, no prose:
{{"summary":"2-3 plain-English sentences for a beginner on what moved markets and why, based only on the data and headlines above",
"themes":["up to 4 short themes"],
"tags":[{{"i":0,"cat":"one of: Fed & rates | AI & tech | Energy | Healthcare | Industrials | Earnings | Economy | Geopolitics | Crypto | Other","s":-1 or 0 or 1,"tk":["TICKER"]}}]}}
"s" is the headline's likely effect on stocks. Include one tag per headline."""
    try:
        client = anthropic.Anthropic(api_key=key)
        msg = client.messages.create(model=model, max_tokens=1200,
                                     messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        text = re.sub(r"```(json)?", "", text)
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
        for tag in data.get("tags", []):
            i = tag.get("i")
            if isinstance(i, int) and 0 <= i < len(headlines):
                headlines[i]["cat"] = tag.get("cat", headlines[i]["cat"])
                headlines[i]["s"] = tag.get("s", headlines[i]["s"])
                if tag.get("tk"):
                    headlines[i]["tk"] = tag["tk"]
        log(f"Claude ({model}) tagged headlines and wrote the summary")
        return headlines, data.get("summary", ""), data.get("themes", [])[:4]
    except Exception as e:  # noqa: BLE001
        log(f"Claude enrichment skipped: {e}")
        return None


def basic_summary(row: dict) -> str:
    parts = []
    for col, label in [("sp500", "S&P 500"), ("nasdaq", "Nasdaq"), ("dow", "Dow")]:
        c = row.get(f"{col}_chg")
        if c is not None:
            parts.append(f"the {label} {'rose' if c > 0 else 'fell' if c < 0 else 'was flat'} {abs(c):.2f}%")
    text = ("On this day " + ", ".join(parts) + ".") if parts else ""
    sectors = json.loads(row.get("sectors_json") or "{}")
    if sectors:
        best = max(sectors, key=sectors.get)
        worst = min(sectors, key=sectors.get)
        text += f" {best} was the strongest sector ({sectors[best]:+.2f}%) and {worst} the weakest ({sectors[worst]:+.2f}%)."
    return text.strip()


def attach_news(row: dict, watch: list[str]) -> None:
    headlines = fetch_headlines(watch)
    summary, themes = "", []
    enriched = enrich_with_claude(headlines, row)
    if enriched:
        headlines, summary, themes = enriched
    if not summary:
        summary = basic_summary(row)
    if not themes:
        counts = {}
        for h in headlines:
            if h["cat"] != "Other":
                counts[h["cat"]] = counts.get(h["cat"], 0) + 1
        themes = sorted(counts, key=counts.get, reverse=True)[:4]
    scores = [h["s"] for h in headlines if isinstance(h.get("s"), (int, float))]
    row["news_sentiment"] = round(sum(scores) / len(scores), 2) if scores else None
    row["summary"] = summary
    row["themes"] = " | ".join(themes)
    row["headlines"] = " | ".join(h["t"] for h in headlines)
    row["news_json"] = json.dumps(
        [{"t": h["t"], "src": h["src"], "cat": h["cat"], "s": h["s"], "tk": h["tk"]} for h in headlines],
        separators=(",", ":"), ensure_ascii=False,
    )


# ---------- CSV storage ----------

def read_existing() -> dict[str, dict]:
    if not DATA_FILE.exists():
        return {}
    with DATA_FILE.open(newline="", encoding="utf-8") as f:
        return {r["date"]: r for r in csv.DictReader(f) if r.get("date")}


def write_all(rows: dict[str, dict]) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for date in sorted(rows):
            w.writerow({c: ("" if rows[date].get(c) is None else rows[date].get(c)) for c in COLUMNS})
    tmp.replace(DATA_FILE)


def merge(existing: dict, new: dict) -> dict:
    """New price fields win; existing news is kept unless new news was fetched."""
    out = dict(existing)
    for k, v in new.items():
        if v in (None, ""):
            continue
        if k in ("summary", "themes", "headlines", "news_json", "news_sentiment") and existing.get(k) and not new.get("news_json"):
            continue
        out[k] = v
    return out


# ---------- main ----------

def main() -> int:
    ap = argparse.ArgumentParser(description="Update the market journal CSV")
    ap.add_argument("--backfill", type=int, default=0, help="also fill in prices for this many past days")
    ap.add_argument("--no-news", action="store_true", help="skip headlines")
    args = ap.parse_args()

    watch = load_watchlist()
    log(f"Watchlist: {', '.join(watch)}")
    tickers = list(INDICES.values()) + list(SECTORS.values()) + watch
    lookback = max(args.backfill, 10) + 10
    closes = download_closes(list(dict.fromkeys(tickers)), lookback)

    price_rows = build_price_rows(closes, watch, keep_days=args.backfill or 1)
    if not price_rows:
        log("No complete trading day found; nothing to write.")
        return 1
    latest = max(price_rows)
    log(f"Prices ready for {len(price_rows)} day(s); latest trading day {latest}")

    # Only attach news to the latest day, and only if that day is recent
    # (headlines are "now"; they shouldn't be pinned to an old date).
    age_days = (datetime.now(timezone.utc).date() - datetime.strptime(latest, "%Y-%m-%d").date()).days
    if not args.no_news and age_days <= 3:
        try:
            attach_news(price_rows[latest], watch)
        except Exception as e:  # noqa: BLE001
            log(f"News step failed, saving prices only: {e}")

    existing = read_existing()
    for date, row in price_rows.items():
        existing[date] = merge(existing.get(date, {}), row)
    write_all(existing)
    log(f"Saved {DATA_FILE.relative_to(ROOT)} ({len(existing)} days total)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
