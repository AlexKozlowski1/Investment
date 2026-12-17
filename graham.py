#!/usr/bin/env python3
"""
Benjamin Graham value check for every ticker in watchlist.txt.

For each stock it calculates:
  1. Graham's intrinsic value formula (revised 1974 version):
         V = EPS x (8.5 + 2g) x 4.4 / Y
     EPS = trailing 12-month earnings per share
     g   = expected annual earnings growth over the next 7-10 years, in percent
     Y   = current yield on AAA-rated corporate bonds, in percent
     8.5 = the P/E Graham thought fair for a company with no growth
     4.4 = the AAA bond yield when Graham published the formula
  2. The Graham Number: sqrt(22.5 x EPS x book value per share), the most a
     defensive investor should pay (P/E of 15 x P/B of 1.5 = 22.5).
  3. Margin of safety for both: how far the price is below the value.
  4. The seven tests for a "defensive investor" from The Intelligent Investor (ch. 14).

Results go to:
  data/graham_valuation.csv   latest snapshot (one row per ticker); open in Excel or import into the dashboard
  data/graham_history.csv     one row per ticker per run, to track how value vs. price changes

Earnings history comes from the SEC's free EDGAR database (official 10-K filings,
usually 10+ years) when SEC_CONTACT_EMAIL is set, and from Yahoo Finance (about
4 years) otherwise. Prices, dividends and balance-sheet data come from Yahoo.

Optional: put your own growth estimates in graham_inputs.csv (columns: ticker,growth_pct).
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
WATCHLIST_FILE = ROOT / "watchlist.txt"
INPUTS_FILE = ROOT / "graham_inputs.csv"
SNAPSHOT_FILE = ROOT / "data" / "graham_valuation.csv"
HISTORY_FILE = ROOT / "data" / "graham_history.csv"

GROWTH_CAP = 15.0          # the formula overstates value for very high growth; Graham warned about this
DEFAULT_GROWTH = 5.0       # used only when no estimate is available
MIN_REVENUE = 2e9          # "adequate size": Graham's $100M (1971) is roughly $2B in today's dollars
NO_CURRENT_RATIO_SECTORS = {"Financial Services", "Utilities", "Real Estate"}  # Graham exempted these

COLUMNS = [
    "date", "ticker", "name", "sector", "price", "eps_ttm", "book_value_ps",
    "growth_pct", "growth_source", "aaa_yield", "graham_value", "graham_value_mos_pct",
    "graham_number", "graham_number_mos_pct", "pe_ttm", "pe_3yr_avg", "pb", "pe_x_pb",
    "current_ratio", "eps_years", "eps_source", "eps_history", "criteria_passed", "criteria_tested",
    "c_size", "c_financial", "c_stability", "c_dividends", "c_growth", "c_pe", "c_pb", "notes",
]
HISTORY_COLUMNS = ["date", "ticker", "price", "graham_value", "graham_value_mos_pct",
                   "graham_number", "graham_number_mos_pct", "criteria_passed", "criteria_tested"]


def log(msg: str) -> None:
    print(f"[graham] {msg}", flush=True)


def num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


def rnd(x, d=2):
    return None if x is None else round(x, d)


def load_watchlist() -> list[str]:
    if not WATCHLIST_FILE.exists():
        return []
    out = []
    for line in WATCHLIST_FILE.read_text().splitlines():
        line = line.split("#")[0].strip().upper()
        if line:
            out.append(line)
    return list(dict.fromkeys(out))


def load_overrides() -> dict[str, float]:
    if not INPUTS_FILE.exists():
        return {}
    out = {}
    with INPUTS_FILE.open(newline="") as f:
        for r in csv.DictReader(f):
            tk = (r.get("ticker") or "").strip().upper()
            g = num(r.get("growth_pct"))
            if tk and g is not None:
                out[tk] = g
    return out


# ---------- AAA bond yield ----------

def aaa_yield() -> tuple[float, str]:
    """Moody's Seasoned AAA corporate bond yield from FRED (free, no key needed)."""
    manual = num(os.environ.get("GRAHAM_AAA_YIELD"))
    if manual:
        return manual, "set manually"
    try:
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=AAA"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (market-journal)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            rows = list(csv.reader(io.StringIO(r.read().decode())))
        for row in reversed(rows[1:]):
            v = num(row[1]) if len(row) > 1 else None
            if v:
                return v, f"Moody's AAA, FRED ({row[0]})"
    except Exception as e:  # noqa: BLE001
        log(f"FRED AAA yield unavailable: {e}")
    try:  # fallback: 10-yr Treasury plus a typical AAA spread
        tnx = yf.Ticker("^TNX").history(period="5d")["Close"].dropna()
        v = float(tnx.iloc[-1])
        v = v / 10 if v > 20 else v
        return round(v + 0.75, 2), "estimated: 10-yr Treasury + 0.75"
    except Exception as e:  # noqa: BLE001
        log(f"Treasury fallback failed: {e}")
    return 5.5, "default 5.5 (no live data)"


# ---------- data helpers ----------

def annual_row(df: pd.DataFrame | None, names: list[str]) -> list[float]:
    """Values for the first matching row name, oldest year first."""
    if df is None or getattr(df, "empty", True):
        return []
    for n in names:
        if n in df.index:
            s = df.loc[n]
            s = s[sorted(s.index)] if hasattr(s, "index") else s
            return [v for v in (num(x) for x in s.tolist()) if v is not None]
    return []


def latest(df, names):
    vals = annual_row(df, names)
    return vals[-1] if vals else None


def growth_estimate(t: yf.Ticker, info: dict, override: float | None) -> tuple[float, str]:
    if override is not None:
        return override, "your estimate"
    try:  # analysts' 5-year growth estimate, when Yahoo provides it
        ge = t.growth_estimates
        if ge is not None and not ge.empty:
            for key in ("+5y", "LTG"):
                if key in ge.index:
                    row = ge.loc[key]
                    v = num(row.iloc[0] if hasattr(row, "iloc") else row)
                    if v is not None:
                        return v * 100 if abs(v) < 2 else v, "analyst 5-yr estimate"
    except Exception:  # noqa: BLE001
        pass
    eg = num(info.get("earningsGrowth"))
    if eg is not None:
        return eg * 100, "last year's earnings growth"
    return DEFAULT_GROWTH, "default (no estimate found)"


def dividend_years(t: yf.Ticker) -> tuple[int, int]:
    """(consecutive recent full years with a dividend, how far back the data goes)."""
    try:
        d = t.dividends
    except Exception:  # noqa: BLE001
        return 0, 0
    if d is None or d.empty:
        return 0, 0
    years = set(pd.to_datetime(d.index).year)
    this_year = datetime.now(timezone.utc).year
    streak = 0
    y = this_year - 1
    while y in years:
        streak += 1
        y -= 1
    return streak, this_year - min(years)


# ---------- SEC EDGAR: 10+ years of official earnings history ----------

SEC_EPS_CONCEPTS = ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"]
_last_sec_call = [0.0]


def sec_user_agent() -> str | None:
    email = (os.environ.get("SEC_CONTACT_EMAIL") or "").strip()
    return f"MarketJournal {email}" if "@" in email else None


def sec_get(url: str):
    """GET JSON from the SEC, identifying ourselves and staying well under their 10 requests/second limit."""
    ua = sec_user_agent()
    wait = 0.15 - (time.time() - _last_sec_call[0])
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    finally:
        _last_sec_call[0] = time.time()


def sec_ticker_map() -> dict[str, int]:
    if not sec_user_agent():
        return {}
    try:
        data = sec_get("https://www.sec.gov/files/company_tickers.json")
        out = {}
        for row in data.values():
            tk = str(row.get("ticker", "")).upper()
            out[tk] = int(row["cik_str"])
            out[tk.replace(".", "-")] = int(row["cik_str"])  # Yahoo writes BRK.B as BRK-B
        log(f"SEC ticker list loaded ({len(data)} companies)")
        return out
    except Exception as e:  # noqa: BLE001
        log(f"SEC ticker list unavailable, using Yahoo for earnings history: {e}")
        return {}


def split_factor_after(splits: pd.Series | None, filed: str) -> float:
    """Product of all stock splits that happened after a filing date."""
    if splits is None or len(splits) == 0:
        return 1.0
    when = pd.Timestamp(filed)
    factor = 1.0
    for d, ratio in splits.items():
        d = pd.Timestamp(d).tz_localize(None) if pd.Timestamp(d).tzinfo else pd.Timestamp(d)
        if d > when and ratio and ratio > 0:
            factor *= float(ratio)
    return factor


def sec_eps_history(cik: int, splits: pd.Series | None, years: int = 10) -> list[tuple[int, float]]:
    """Annual diluted EPS from 10-K filings, newest filing wins (it includes restatements), adjusted for later stock splits.
    Returns [(fiscal_year_end_year, eps), ...] oldest first."""
    facts = sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
    gaap = facts.get("facts", {}).get("us-gaap", {})
    best: dict[str, tuple[str, float]] = {}  # period end date -> (filed, eps as of that filing)
    for concept in SEC_EPS_CONCEPTS:
        for f in gaap.get(concept, {}).get("units", {}).get("USD/shares", []):
            if not str(f.get("form", "")).startswith("10-K") or not f.get("start") or not f.get("end"):
                continue
            days = (pd.Timestamp(f["end"]) - pd.Timestamp(f["start"])).days
            if not 330 <= days <= 400:  # full fiscal years only (not quarters)
                continue
            end, filed, val = f["end"], f.get("filed", f["end"]), num(f.get("val"))
            if val is None:
                continue
            # Earlier concepts in the list are preferred; within a concept the newest filing wins.
            if end not in best or (concept == best[end][2] and filed > best[end][0]):
                best[end] = (filed, val, concept)
    rows = []
    for end in sorted(best):
        filed, val, _ = best[end]
        rows.append((int(end[:4]), round(val / split_factor_after(splits, filed), 4)))
    # one value per fiscal year (keep the later period end if two fall in the same calendar year)
    by_year = {}
    for y, v in rows:
        by_year[y] = v
    return sorted(by_year.items())[-years:]


# ---------- per-ticker analysis ----------

def analyze(sym: str, aaa: float, overrides: dict[str, float], ciks: dict[str, int] | None = None) -> dict:
    t = yf.Ticker(sym)
    info = t.info or {}
    notes = []

    price = num(info.get("currentPrice")) or num(info.get("regularMarketPrice"))
    eps = num(info.get("trailingEps"))
    bvps = num(info.get("bookValue"))
    sector = info.get("sector") or ""
    revenue = num(info.get("totalRevenue"))

    try:
        inc = t.income_stmt
    except Exception:  # noqa: BLE001
        inc = None
    try:
        bal = t.balance_sheet
    except Exception:  # noqa: BLE001
        bal = None
    eps_pairs: list[tuple[int, float]] = []
    eps_source = "Yahoo Finance"
    cik = (ciks or {}).get(sym)
    if cik:
        try:
            try:
                splits = t.splits
            except Exception:  # noqa: BLE001
                splits = None
            eps_pairs = sec_eps_history(cik, splits)
            if eps_pairs:
                eps_source = "SEC 10-K filings"
        except Exception as e:  # noqa: BLE001
            log(f"{sym}: SEC earnings history unavailable ({e}); using Yahoo")
    if not eps_pairs:
        try:
            s_eps = None
            for n in ("Diluted EPS", "Basic EPS"):
                if inc is not None and not inc.empty and n in inc.index:
                    s_eps = inc.loc[n].dropna()
                    break
            if s_eps is not None:
                eps_pairs = sorted((pd.Timestamp(d).year, float(v)) for d, v in s_eps.items())
        except Exception:  # noqa: BLE001
            eps_pairs = []
        if not eps_pairs:
            eps_source = "none found"
    eps_hist = [v for _, v in eps_pairs]
    if not revenue:
        revenue = latest(inc, ["Total Revenue", "Operating Revenue"])

    # --- Graham formula ---
    g_raw, g_src = growth_estimate(t, info, overrides.get(sym))
    g = max(0.0, min(g_raw, GROWTH_CAP))
    if g != g_raw:
        notes.append(f"growth {g_raw:.1f}% capped to {g:.1f}%")
    value = eps * (8.5 + 2 * g) * 4.4 / aaa if eps and eps > 0 else None
    if eps is not None and eps <= 0:
        notes.append("negative earnings: Graham's formulas don't apply")
    gnum = math.sqrt(22.5 * eps * bvps) if eps and bvps and eps > 0 and bvps > 0 else None
    if bvps is not None and bvps <= 0:
        notes.append("negative book value: no Graham Number")

    mos = lambda v: ((v - price) / v * 100) if v and price else None  # noqa: E731

    # --- the seven defensive-investor tests ---
    c = {}
    # 1. Adequate size
    c["c_size"] = "unknown" if revenue is None else ("pass" if revenue >= MIN_REVENUE else "fail")

    # 2. Strong financial condition
    cur_ratio = num(info.get("currentRatio"))
    if sector in NO_CURRENT_RATIO_SECTORS:
        c["c_financial"] = "n/a"
    else:
        ca = latest(bal, ["Current Assets"])
        cl = latest(bal, ["Current Liabilities"])
        ltd = latest(bal, ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"]) or 0.0
        if cur_ratio is None and ca and cl:
            cur_ratio = ca / cl
        if cur_ratio is None:
            c["c_financial"] = "unknown"
        else:
            nca = (ca - cl) if ca is not None and cl is not None else None
            debt_ok = True if nca is None else ltd <= nca
            c["c_financial"] = "pass" if cur_ratio >= 2 and debt_ok else "fail"
            if nca is None:
                notes.append("debt test skipped (no balance sheet data)")

    # 3. Earnings stability: positive EPS every year (Graham: 10 years)
    if eps_hist:
        c["c_stability"] = "pass" if all(e > 0 for e in eps_hist) else "fail"
        if len(eps_hist) < 10:
            notes.append(f"only {len(eps_hist)} years of earnings available (Graham used 10)")
    else:
        c["c_stability"] = "unknown"

    # 4. Dividend record: 20 straight years
    streak, span = dividend_years(t)
    c["c_dividends"] = "pass" if streak >= 20 else "fail"
    if 0 < streak < 20:
        notes.append(f"dividends paid {streak} straight years")

    # 5. Earnings growth: Graham compared the average of the first 3 years with the
    #    average of the last 3 years and wanted at least a one-third increase over 10 years.
    if len(eps_hist) >= 6:
        start_avg, end_avg = sum(eps_hist[:3]) / 3, sum(eps_hist[-3:]) / 3
        needed = (4 / 3) ** ((len(eps_hist) - 3) / 7) - 1  # one-third over 10 years, scaled if fewer years
        if start_avg > 0:
            c["c_growth"] = "pass" if end_avg / start_avg - 1 >= needed else "fail"
        else:
            c["c_growth"] = "pass" if end_avg > 0 and end_avg > start_avg else "fail"
    elif len(eps_hist) >= 3 and eps_hist[0] > 0 and eps_hist[-1] > 0:
        cagr = (eps_hist[-1] / eps_hist[0]) ** (1 / (len(eps_hist) - 1)) - 1
        c["c_growth"] = "pass" if cagr >= 0.029 else "fail"
    else:
        c["c_growth"] = "unknown" if not eps_hist else "fail"

    # 6. Moderate P/E: price <= 15x average EPS of the past 3 years
    pe3 = None
    if len(eps_hist) >= 3 and price:
        avg3 = sum(eps_hist[-3:]) / 3
        pe3 = price / avg3 if avg3 > 0 else None
    c["c_pe"] = "unknown" if not eps_hist or not price else ("pass" if pe3 is not None and pe3 <= 15 else "fail")

    # 7. Moderate price-to-book: P/B <= 1.5, or P/E x P/B <= 22.5
    pb = price / bvps if price and bvps and bvps > 0 else None
    pe_for_product = pe3 or (price / eps if price and eps and eps > 0 else None)
    product = pe_for_product * pb if pe_for_product and pb else None
    if pb is None:
        c["c_pb"] = "unknown" if bvps is None else "fail"
    else:
        c["c_pb"] = "pass" if pb <= 1.5 or (product is not None and product <= 22.5) else "fail"

    tested = [v for v in c.values() if v in ("pass", "fail")]
    return {
        "ticker": sym,
        "name": info.get("shortName") or info.get("longName") or sym,
        "sector": sector,
        "price": rnd(price),
        "eps_ttm": rnd(eps),
        "book_value_ps": rnd(bvps),
        "growth_pct": rnd(g, 1),
        "growth_source": g_src,
        "aaa_yield": aaa,
        "graham_value": rnd(value),
        "graham_value_mos_pct": rnd(mos(value), 1),
        "graham_number": rnd(gnum),
        "graham_number_mos_pct": rnd(mos(gnum), 1),
        "pe_ttm": rnd(price / eps if price and eps and eps > 0 else None, 1),
        "pe_3yr_avg": rnd(pe3, 1),
        "pb": rnd(pb, 2),
        "pe_x_pb": rnd(product, 1),
        "current_ratio": rnd(cur_ratio, 2),
        "eps_years": len(eps_hist),
        "eps_source": eps_source,
        "eps_history": json.dumps([[y, round(v, 2)] for y, v in eps_pairs], separators=(",", ":")),
        "criteria_passed": sum(v == "pass" for v in tested),
        "criteria_tested": len(tested),
        **c,
        "notes": "; ".join(notes),
    }


# ---------- output ----------

def write_csv(path: Path, rows: list[dict], cols: list[str], append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists() and path.stat().st_size > 0
    mode = "a" if append and exists else "w"
    with path.open(mode, newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if mode == "w":
            w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})


def main() -> int:
    watch = load_watchlist()
    if not watch:
        log("watchlist.txt is empty")
        return 1
    overrides = load_overrides()
    ciks = sec_ticker_map()
    if not ciks:
        log("SEC_CONTACT_EMAIL not set or SEC unavailable: earnings history will come from Yahoo (about 4 years)")
    aaa, aaa_src = aaa_yield()
    log(f"AAA bond yield {aaa}% ({aaa_src})")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    rows = []
    for sym in watch:
        for attempt in range(3):
            try:
                r = analyze(sym, aaa, overrides, ciks)
                r["date"] = today
                rows.append(r)
                v = r["graham_value"]
                log(f"{sym}: price {r['price']}, Graham value {v}, passes {r['criteria_passed']}/{r['criteria_tested']}, "
                    f"{r['eps_years']} yrs of earnings from {r['eps_source']}")
                break
            except Exception as e:  # noqa: BLE001
                log(f"{sym} attempt {attempt + 1} failed: {e}")
                time.sleep(3 * (attempt + 1))
        time.sleep(1)  # be gentle with Yahoo

    if not rows:
        log("No tickers could be analyzed")
        return 1
    for r in rows:
        r["notes"] = "; ".join(x for x in [r["notes"], f"AAA yield source: {aaa_src}"] if x)
    write_csv(SNAPSHOT_FILE, rows, COLUMNS)
    write_csv(HISTORY_FILE, rows, HISTORY_COLUMNS, append=True)
    log(f"Saved {len(rows)} tickers to data/{SNAPSHOT_FILE.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
