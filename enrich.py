#!/usr/bin/env python3
"""Bullopedia Volume Screener - Additional Important Information enrichment.

Adds per-stock info for stocks already in screener results ONLY.
Does NOT touch screener conditions, counts or ordering.

Per stock:
- FII / DII shareholding % latest quarter vs previous quarter (Screener.in)
- Sector + Industry (Screener.in breadcrumb)
- Main Catalyst: latest real driver news (Bing News RSS), date + source,
  Positive/Negative/Neutral tag only as headline supports. Never invented.
- Sector RSI: Monthly RSI + Daily RSI (14-period) of the stock's sector
  index (Upstox public index candles). Above 60 strong, below 40 weak.

Fail-graceful: any missing piece becomes None -> UI shows N/A.
Cache: enrich_cache.json (shareholding/sector refresh weekly, news daily).
Education/study only. Not a buy/sell signal.
"""
import html, json, os, re, sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(ROOT, "enrich_cache.json")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
     "Accept-Language": "en-IN,en;q=0.9"}

# Screener sector keyword -> (Nifty sector index display name, Upstox key)
SECTOR_INDEX = [
    (("pharmaceutical", "biotechnology", "healthcare", "hospital", "diagnostic", "life science"),
     ("Nifty Pharma", "NSE_INDEX|Nifty Pharma")),
    (("information technology", "software", "it services", "computer"),
     ("Nifty IT", "NSE_INDEX|Nifty IT")),
    (("bank",), ("Nifty Bank", "NSE_INDEX|Nifty Bank")),
    (("financial", "finance", "insurance", "capital market", "nbfc", "asset management", "broking"),
     ("Nifty Financial Services", "NSE_INDEX|Nifty Fin Service")),
    (("automobile", "auto ancillaries", "auto components", "tyres", "two wheeler", "passenger car", "commercial vehicle"),
     ("Nifty Auto", "NSE_INDEX|Nifty Auto")),
    (("fast moving consumer", "fmcg", "food products", "beverages", "personal products", "household", "tobacco", "dairy", "sugar", "tea", "coffee"),
     ("Nifty FMCG", "NSE_INDEX|Nifty FMCG")),
    (("consumer durables", "consumer electronics", "white goods", "jewellery", "gems", "watches", "footwear", "leisure", "hotels", "tourism", "retail", "textiles & apparels", "garments", "apparels"),
     ("Nifty Consumer Durables", "NSE_INDEX|NIFTY CONSR DURBL")),
    (("metals", "mining", "steel", "aluminium", "copper", "zinc", "iron"),
     ("Nifty Metal", "NSE_INDEX|Nifty Metal")),
    (("oil", "gas", "petroleum", "refineries", "energy", "power", "utilities", "electric"),
     ("Nifty Energy", "NSE_INDEX|Nifty Energy")),
    (("realty", "real estate", "construction", "cement", "building materials", "paints"),
     ("Nifty Realty", "NSE_INDEX|Nifty Realty")),
    (("media", "entertainment", "broadcasting", "publishing", "advertising"),
     ("Nifty Media", "NSE_INDEX|Nifty Media")),
    (("chemical", "fertilizer", "agrochemical", "pesticide", "dyes", "petrochemical"),
     ("Nifty Chemicals", "NSE_INDEX|Nifty Chemicals")),
    (("capital goods", "engineering", "defence", "defense", "industrial", "machinery", "electrical equipment", "shipbuilding", "aerospace"),
     ("Nifty India Defence / Capital Goods", "NSE_INDEX|Nifty Ind Defence")),
    (("telecom", "communication"), ("Nifty IT", "NSE_INDEX|Nifty IT")),
    (("transport", "logistics", "shipping", "ports", "airlines", "railways", "aviation"),
     ("Nifty Transportation & Logistics", "NSE_INDEX|Nifty Trans Logis")),
    (("infrastructure", "roads", "highways"), ("Nifty Infrastructure", "NSE_INDEX|Nifty Infra")),
]

def sector_index(sector, industry):
    text = f"{sector or ''} {industry or ''}".lower()
    for keys, val in SECTOR_INDEX:
        if any(k in text for k in keys):
            return val
    return (None, None)

def get(url, timeout=15):
    try:
        r = requests.get(url, headers=H, timeout=timeout)
        return r if r.status_code == 200 else None
    except Exception:
        return None

# ---------- Screener.in: name, sector, industry, FII/DII ----------
def parse_screener(sym):
    r = get(f"https://www.screener.in/company/{sym}/")
    if not r or "Shareholding Pattern" not in r.text:
        # try search API for correct slug
        s = get(f"https://www.screener.in/api/company/search/?q={sym}")
        if s:
            try:
                hits = s.json()
                if hits and hits[0].get("url"):
                    r = get("https://www.screener.in" + hits[0]["url"])
            except Exception:
                pass
    if not r:
        return None
    t = r.text
    out = {"name": None, "sector": None, "industry": None, "fii": None, "dii": None}
    m = re.search(r"<title>([^<|]+)", t)
    if m:
        name = html.unescape(m.group(1)).strip()
        name = re.sub(r"\s+share price.*$", "", name, flags=re.I)
        name = re.sub(r"\s+(Ltd|Limited)\.?$", "", name, flags=re.I).strip()
        out["name"] = name or None
    crumbs = re.findall(r'href="/market/[^"]+"[^>]*>([^<]+)<', t)
    crumbs = [html.unescape(c).strip() for c in crumbs]
    if len(crumbs) >= 1: out["sector"] = crumbs[0]
    if len(crumbs) >= 2: out["industry"] = crumbs[1]
    # shareholding table: quarters header + FIIs/DIIs rows
    i = t.find("Shareholding Pattern")
    if i >= 0:
        seg = t[i:i + 60000]
        quarters = re.findall(r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4}", seg)
        # first occurrence block is the quarterly header (12 cols typically)
        qhead = quarters[:12]
        for label, key in (("FIIs", "fii"), ("DIIs", "dii")):
            row = re.search(re.escape(label) + r"(?:&nbsp;|\s|\+|</[^>]+>)*((?:\s*<td[^>]*>[^<]*</td>)+)", seg)
            if not row:
                # looser: find label then next 14 percentage values
                j = seg.find(label)
                if j < 0: continue
                vals = re.findall(r"([\d.]+)%", seg[j:j + 4000])[:14]
            else:
                vals = re.findall(r"([\d.]+)%", row.group(1))
            nums = []
            for v in vals:
                try: nums.append(float(v))
                except Exception: pass
            if len(nums) >= 2 and len(qhead) >= 2:
                n = min(len(nums), len(qhead))
                nums, qs = nums[-n:], qhead[-n:]
                out[key] = {"latest_q": qs[-1], "latest": nums[-1],
                            "prev_q": qs[-2], "prev": nums[-2],
                            "change": round(nums[-1] - nums[-2], 2)}
    return out

# ---------- Bing News RSS: Main Catalyst ----------
CATALYST_WORDS = ["order", "contract", "wins", "bagged", "deal", "acquisition", "acquires",
                  "expansion", "expand", "plant", "capacity", "approval", "approved", "launch",
                  "results", "profit", "revenue", "earnings", "q1", "q2", "q3", "q4",
                  "stake", "investment", "partnership", "agreement", "licence", "license",
                  "usfda", "fda", "regulatory", "merger", "demerger", "fundraise", "qip",
                  "bonus", "split", "dividend", "buyback", "joint venture", "export",
                  "recall", "penalty", "fine", "raid", "probe", "default", "loss",
                  "surge", "jump", "rally", "soar", "skyrocket", "zoom", "gain", "rise",
                  "fall", "drop", "slump", "crash", "decline"]
JUNK = ["share price today", "stock price", "share price |", "dividend stock",
        "should you buy", "price target", "52-week", "52 week", "live updates",
        "stock to watch", "stocks to watch", "multibagger", "penny stock"]
POS = ["order", "wins", "bagged", "approval", "approved", "expansion", "launch", "deal",
       "acquisition", "profit rises", "profit jumps", "revenue rises", "growth", "surge",
       "jump", "rally", "soar", "skyrocket", "zoom", "gain", "rise", "record", "strong",
       "beats", "upgrade", "partnership", "investment", "bonus", "buyback"]
NEG = ["recall", "penalty", "fine", "raid", "probe", "default", "loss", "fall", "drop",
       "slump", "crash", "decline", "downgrade", "resign", "fraud", "ban", "warning",
       "weak", "misses", "plunge", "tumble"]

def fetch_catalyst(name, symbol):
    if not name:
        return None
    q = f'"{name}" stock'
    r = get("https://www.bing.com/news/search?format=rss&q=" + requests.utils.quote(q))
    if not r:
        return None
    try:
        root = ET.fromstring(r.content)
    except Exception:
        return None
    today = date.today()
    best = None
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        desc = html.unescape(re.sub(r"<[^>]+>", "", it.findtext("description") or "")).strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        if not title or not pub:
            continue
        try:
            d = parsedate_to_datetime(pub).date()
        except Exception:
            continue
        age = (today - d).days
        if age < 0 or age > 90:
            continue
        low = title.lower()
        if any(j in low for j in JUNK):
            continue
        # company relevance: first word of name in title/desc
        first = name.split()[0].lower()
        if first not in low and first not in desc.lower():
            continue
        hits = sum(1 for w in CATALYST_WORDS if w in low)
        if hits == 0:
            continue
        score = hits * 10 - age * 0.15
        if best is None or score > best[0]:
            src = ""
            m = re.search(r"https?://(?:www\.)?([^/]+)", link)
            if m: src = m.group(1)
            # Bing source element if present
            for child in it:
                if child.tag.endswith("Source") and child.text:
                    src = child.text.strip()
            tag = "Neutral"
            if any(w in low for w in NEG) and not any(w in low for w in POS):
                tag = "Negative"
            elif any(w in low for w in POS):
                tag = "Positive"
            best = (score, {"headline": title, "summary": desc[:280],
                            "date": d.isoformat(), "source": src,
                            "url": link, "tag": tag})
    return best[1] if best else None

# ---------- Upstox index candles: Sector RSI (Monthly + Daily) ----------
def index_daily(key, days_back=1500):
    """Returns [(date, close), ...] ascending, ~4 years for monthly RSI."""
    end = date.today()
    start = end - timedelta(days=days_back)
    url = (f"https://api.upstox.com/v3/historical-candle/"
           f"{requests.utils.quote(key, safe='')}/days/1/{end.isoformat()}/{start.isoformat()}")
    r = get(url, timeout=25)
    if not r:
        return None
    try:
        candles = r.json()["data"]["candles"]
    except Exception:
        return None
    rows = []
    for c in reversed(candles):
        try:
            rows.append((c[0][:10], float(c[4])))
        except Exception:
            pass
    return rows if len(rows) >= 40 else None

def rsi14(closes):
    """Standard Wilder RSI(14). Needs at least 15 closes."""
    if not closes or len(closes) < 15:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0)); losses.append(max(-d, 0.0))
    avg_g = sum(gains[:14]) / 14
    avg_l = sum(losses[:14]) / 14
    for i in range(14, len(gains)):
        avg_g = (avg_g * 13 + gains[i]) / 14
        avg_l = (avg_l * 13 + losses[i]) / 14
    if avg_l == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_g / avg_l), 2)

def rsi_reading(v):
    if v is None: return None
    return "Strong" if v > 60 else ("Weak" if v < 40 else "Neutral")

def sector_rsi(sector, industry, idx_cache):
    label, key = sector_index(sector, industry)
    if not key:
        return None
    if key not in idx_cache:
        idx_cache[key] = index_daily(key)
    rows = idx_cache[key]
    if not rows:
        return None
    daily = rsi14([c for _, c in rows])
    monthly_map = {}
    for d, c in rows:
        monthly_map[d[:7]] = c  # last close of each month wins
    monthly = rsi14([monthly_map[k] for k in sorted(monthly_map)])
    if daily is None and monthly is None:
        return None
    return {"index": label, "daily_rsi": daily, "monthly_rsi": monthly,
            "daily_reading": rsi_reading(daily),
            "monthly_reading": rsi_reading(monthly)}

# ---------- main enrichment ----------
def load_cache():
    try:
        return json.load(open(CACHE_PATH))
    except Exception:
        return {}

def enrich(data):
    symbols = sorted({r["symbol"] for s in data["screeners"].values()
                      for sec in ("exact", "near_miss") for r in s.get(sec, [])})
    cache = load_cache()
    today = date.today().isoformat()
    def fresh(entry, days):
        if not entry or not entry.get("fetched"):
            return False
        try:
            return (date.today() - date.fromisoformat(entry["fetched"])).days < days
        except Exception:
            return False
    # 1) Screener (weekly cache)
    todo = [s for s in symbols if not fresh(cache.get(s, {}).get("screener_entry"), 7)]
    if todo:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sym, res in zip(todo, ex.map(parse_screener, todo)):
                cache.setdefault(sym, {})["screener_entry"] = {"fetched": today, "data": res}
    # 2) Catalyst news (daily cache)
    todo = [s for s in symbols if not fresh(cache.get(s, {}).get("news_entry"), 1)]
    def news_for(sym):
        entry = cache.get(sym, {}).get("screener_entry", {}).get("data") or {}
        return fetch_catalyst(entry.get("name"), sym)
    if todo:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sym, res in zip(todo, ex.map(news_for, todo)):
                cache.setdefault(sym, {})["news_entry"] = {"fetched": today, "data": res}
    # 3) Sector RSI (Monthly + Daily)
    idx_cache = {}
    info = {}
    for sym in symbols:
        sc = (cache.get(sym, {}).get("screener_entry", {}).get("data")) or {}
        news = (cache.get(sym, {}).get("news_entry", {}).get("data"))
        info[sym] = {
            "name": sc.get("name"),
            "sector": sc.get("sector"),
            "industry": sc.get("industry"),
            "fii": sc.get("fii"),
            "dii": sc.get("dii"),
            "catalyst": news,
            "sector_rsi": sector_rsi(sc.get("sector"), sc.get("industry"), idx_cache),
        }
    try:
        json.dump(cache, open(CACHE_PATH, "w"), indent=1)
    except Exception:
        pass
    data["info"] = info
    data["info_as_of"] = today
    data["info_note"] = ("FII/DII = latest quarterly shareholding vs previous quarter (Screener.in). "
                         "Main Catalyst = latest driver news (Bing News). "
                         "Sector RSI = Monthly + Daily RSI(14) of the sector index (Upstox). "
                         "Study only, not a buy/sell signal.")
    return data

if __name__ == "__main__":
    path = os.path.join(ROOT, "data.json")
    data = json.load(open(path))
    before = {k: (v["exact_count"], v["near_miss_count"]) for k, v in data["screeners"].items()}
    data = enrich(data)
    after = {k: (v["exact_count"], v["near_miss_count"]) for k, v in data["screeners"].items()}
    assert before == after, (before, after)
    json.dump(data, open(path, "w"), indent=1)
    info = data["info"]
    cov = {f: sum(1 for v in info.values() if v.get(f)) for f in
           ("name", "sector", "industry", "fii", "dii", "catalyst", "sector_rsi")}
    print("symbols", len(info), "coverage", cov)
    print("counts unchanged", before)
