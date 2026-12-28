#!/usr/bin/env python3
"""Bullopedia Volume Screener - daily data update (GitHub Actions friendly).
Rules (final, Bharat approved):
- Universe: total NSE listed stocks (EQ/SM/BE/ST/BZ), ETFs/bonds/REIT/InvIT out.
- Windows 5/10/20 trading days: today volume lowest + candle range tightest = exact;
  one rank1 + other rank<=3 = near miss.
- IPO History: listed last ~90 days, from 2nd trading day, today volume lowest ever
  (within available history) = exact, rank 2-3 = near miss. QIB shown from ipo-qib.csv.
- Non-IPO: close > 50 EMA and > 200 EMA. IPO exempt.
- Today turnover < Rs 10 lakh excluded. Lower AND upper circuit (5/10/20%) excluded.
Data: NSE official bhavcopy. Education/study only, not a buy/sell signal.
"""
import io, json, os, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta, datetime, timezone
import requests, pandas as pd

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
     "Accept": "text/html,application/xhtml+xml,application/json,*/*",
     "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}
SESSION = requests.Session(); SESSION.headers.update(H)
try: SESSION.get("https://www.nseindia.com", timeout=15)
except Exception: pass
ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "cache"); os.makedirs(CACHE, exist_ok=True)
SERIES_OK = {"EQ", "SM", "BE", "ST", "BZ"}
SME_SERIES = {"SM", "ST"}

def fetch(url, name):
    p = os.path.join(CACHE, name)
    if os.path.exists(p) and os.path.getsize(p) > 500:
        return open(p, "rb").read()
    try:
        r = SESSION.get(url, timeout=30)
    except Exception:
        return None
    if r.status_code != 200 or len(r.content) < 500:
        return None
    open(p, "wb").write(r.content); return r.content

def bhav(d):
    raw = fetch(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv",
                f"bhav_{d:%Y%m%d}.csv")
    if not raw: return None
    try: df = pd.read_csv(io.BytesIO(raw))
    except Exception: return None
    df.columns = [c.strip() for c in df.columns]
    if "DATE1" not in df.columns: return None
    # holiday guard: file ke andar wali date match honi chahiye
    inner = str(df["DATE1"].iloc[0]).strip()
    if inner != d.strftime("%d-%b-%Y"): return None
    df["SERIES"] = df["SERIES"].astype(str).str.strip()
    df = df[df["SERIES"].isin(SERIES_OK)].copy()
    df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip()
    df["DATE"] = d
    return df

def trading_days(n, max_back=420):
    cands = [date.today() - timedelta(days=i) for i in range(max_back)]
    cands = [d for d in cands if d.weekday() < 5]
    with ThreadPoolExecutor(max_workers=16) as ex:
        got = list(ex.map(bhav, cands))
    days = [df for df in got if df is not None and len(df)]
    days.sort(key=lambda df: df["DATE"].iloc[0])
    return days[-n:]

def ema(series, span):
    return series.ewm(span=span, adjust=False).mean().iloc[-1]

def circuit(row):
    """5/10/20% band par close = circuit. Returns 'lower'/'upper'/None."""
    prev, close, hi, lo = row.PREV_CLOSE, row.CLOSE_PRICE, row.HIGH_PRICE, row.LOW_PRICE
    if not prev or prev <= 0: return None
    chg = (close - prev) / prev * 100
    for band in (5, 10, 20):
        if chg <= -(band - 0.15) and close <= lo * 1.001: return "lower"
        if chg >= (band - 0.15) and close >= hi * 0.999: return "upper"
    return None

def main():
    # EMA ke liye lambi history, screener ke liye last 20 din
    hist = trading_days(260)
    if len(hist) < 25:
        print("Not enough bhavcopy days:", len(hist)); sys.exit(1)
    latest = hist[-1]["DATE"].iloc[0]
    closes = pd.concat([d[["DATE", "SYMBOL", "CLOSE_PRICE"]] for d in hist])
    ema_map = {}
    for sym, g in closes.sort_values("DATE").groupby("SYMBOL"):
        s = g["CLOSE_PRICE"].astype(float)
        if len(s) >= 50:
            ema_map[sym] = (round(float(ema(s, 50)), 2),
                            round(float(ema(s, 200)), 2) if len(s) >= 100 else None)
    # listing dates + categories
    listed, cat = {}, {}
    eq_raw = fetch("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", "EQUITY_L.csv")
    if eq_raw:
        eq = pd.read_csv(io.BytesIO(eq_raw)); eq.columns = [c.strip() for c in eq.columns]
        for _, r in eq.iterrows():
            try: listed[str(r["SYMBOL"]).strip()] = datetime.strptime(str(r["DATE OF LISTING"]).strip(), "%d-%b-%Y").date()
            except Exception: pass
    for name, fn in [("large", "ind_nifty100list.csv"), ("mid", "ind_niftymidcap150list.csv")]:
        raw = fetch(f"https://nsearchives.nseindia.com/content/indices/{fn}", fn)
        if raw:
            idx = pd.read_csv(io.BytesIO(raw)); idx.columns = [c.strip() for c in idx.columns]
            for s in idx["Symbol"].astype(str).str.strip(): cat[s] = name
    qib = {}
    qp = os.path.join(ROOT, "ipo-qib.csv")
    if os.path.exists(qp):
        for _, r in pd.read_csv(qp).iterrows():
            qib[str(r["symbol"]).strip()] = {
                "qib_x": None if pd.isna(r.get("qib_x_ex_anchor_final")) else float(r["qib_x_ex_anchor_final"]),
                "note": "" if pd.isna(r.get("note")) else str(r["note"])}
    # ETF/REIT/InvIT/bond naam se bahar (series EQ me bhi aa jate hain)
    bad = set()
    if eq_raw:
        eq2 = pd.read_csv(io.BytesIO(eq_raw)); eq2.columns = [c.strip() for c in eq2.columns]
        for _, r in eq2.iterrows():
            nm = str(r.get("NAME OF COMPANY", "")).upper()
            if any(k in nm for k in ("ETF", "EXCHANGE TRADED", "REIT", "INVIT", "INFRASTRUCTURE INVESTMENT TRUST")):
                bad.add(str(r["SYMBOL"]).strip())
    hist = [d[~d["SYMBOL"].isin(bad) & ~d["SYMBOL"].str.endswith("ETF")] for d in hist]
    today_df = hist[-1].sort_values("TURNOVER_LACS").drop_duplicates("SYMBOL", keep="last")
    today = today_df.set_index("SYMBOL")
    def is_ipo(sym):
        ld = listed.get(sym)
        return bool(ld and (latest - ld).days <= 100)
    def category(sym, series):
        if is_ipo(sym): return "IPO"
        if sym in cat: return "Large Cap" if cat[sym] == "large" else "Mid Cap"
        return "Small Cap"
    def base_row(sym, r):
        e50, e200 = ema_map.get(sym, (None, None))
        q = qib.get(sym, {})
        return {"symbol": sym, "close": float(r.CLOSE_PRICE),
                "change_pct": round((r.CLOSE_PRICE - r.PREV_CLOSE) / r.PREV_CLOSE * 100, 2) if r.PREV_CLOSE else None,
                "volume": int(r.TTL_TRD_QNTY), "turnover_lakh": round(float(r.TURNOVER_LACS), 2),
                "range_pct": round((r.HIGH_PRICE - r.LOW_PRICE) / r.CLOSE_PRICE * 100, 2) if r.CLOSE_PRICE else None,
                "category": category(sym, r.SERIES), "sme": r.SERIES in SME_SERIES,
                "series": r.SERIES, "ema50": e50, "ema200": e200,
                "listed": listed[sym].isoformat() if sym in listed else None,
                "qib_x": q.get("qib_x"), "qib_note": q.get("note", "")}
    def passes(sym, r):
        if float(r.TURNOVER_LACS) < 10: return False, "turnover"
        c = circuit(r)
        if c: return False, c + "_circuit"
        if not is_ipo(sym):
            e50, e200 = ema_map.get(sym, (None, None))
            if e50 is None or e200 is None or not (r.CLOSE_PRICE > e50 and r.CLOSE_PRICE > e200):
                return False, "ema"
        return True, ""
    out = {"generated_at": datetime.now(timezone.utc).isoformat(),
           "latest_trading_day": latest.isoformat(),
           "data_source": "NSE official bhavcopy (sec_bhavdata_full)",
           "disclaimer": "Education/study only. Not a buy/sell signal. Not SEBI-registered.",
           "total_listed": int(len(today)), "screeners": {}}
    for w in (5, 10, 20):
        win = hist[-w:]
        vol = pd.concat([d.set_index("SYMBOL")["TTL_TRD_QNTY"] for d in win], axis=1)
        rng = pd.concat([((d.set_index("SYMBOL")["HIGH_PRICE"] - d.set_index("SYMBOL")["LOW_PRICE"])
                          / d.set_index("SYMBOL")["CLOSE_PRICE"] * 100) for d in win], axis=1)
        exact, near, removed = [], [], {"turnover": 0, "lower_circuit": 0, "upper_circuit": 0, "ema": 0}
        for sym, r in today.iterrows():
            if sym not in vol.index or vol.loc[sym].isna().sum() > 0: continue
            v_rank = int((vol.loc[sym] < vol.loc[sym].iloc[-1]).sum()) + 1
            r_rank = int((rng.loc[sym] < rng.loc[sym].iloc[-1] - 1e-9).sum()) + 1
            is_exact = v_rank == 1 and r_rank == 1
            is_near = (v_rank == 1 and r_rank <= 3) or (r_rank == 1 and v_rank <= 3)
            if not (is_exact or is_near): continue
            ok, why = passes(sym, r)
            if not ok:
                if why in removed: removed[why] += 1
                continue
            row = base_row(sym, r)
            row.update({"vol_rank": v_rank, "range_rank": r_rank,
                        "vol_vs_avg_pct": round(float(vol.loc[sym].iloc[-1] / vol.loc[sym].mean() * 100))})
            (exact if is_exact else near).append(row)
        exact.sort(key=lambda x: x["vol_vs_avg_pct"]); near.sort(key=lambda x: x["vol_vs_avg_pct"])
        out["screeners"][f"{w}d"] = {"label": f"{w} Days", "window": w,
            "exact_count": len(exact), "near_miss_count": len(near),
            "exact": exact, "near_miss": near, "removed": removed}
    # IPO History
    ipo_exact, ipo_near, ipo_removed = [], [], {"turnover": 0, "lower_circuit": 0, "upper_circuit": 0}
    for sym, r in today.iterrows():
        if not is_ipo(sym): continue
        series = [(d["DATE"].iloc[0], d.set_index("SYMBOL").loc[sym, "TTL_TRD_QNTY"])
                  for d in hist if sym in set(d["SYMBOL"])]
        if len(series) < 2: continue
        vols = [float(v) for _, v in series]
        rank = sum(1 for v in vols if v < vols[-1]) + 1
        if rank > 3: continue
        ok, why = passes(sym, r)
        if not ok:
            if why in ipo_removed: ipo_removed[why] += 1
            continue
        row = base_row(sym, r)
        prev_low = min(vols[:-1]); prev_date = series[vols.index(prev_low)][0]
        row.update({"vol_rank": rank, "trading_days": len(series),
                    "vol_vs_avg_pct": round(vols[-1] / (sum(vols) / len(vols)) * 100),
                    "prev_lowest_volume": int(prev_low), "prev_lowest_date": prev_date.isoformat()})
        (ipo_exact if rank == 1 else ipo_near).append(row)
    ipo_exact.sort(key=lambda x: x["vol_vs_avg_pct"]); ipo_near.sort(key=lambda x: x["vol_vs_avg_pct"])
    out["screeners"]["ipo_history"] = {"label": "IPO History — Lowest Ever",
        "exact_count": len(ipo_exact), "near_miss_count": len(ipo_near),
        "exact": ipo_exact, "near_miss": ipo_near, "removed": ipo_removed}
    # Additional Important Information enrichment (FII/DII, catalyst,
    # sector/industry, sector RSI). Never blocks the screener update.
    try:
        import enrich
        out = enrich.enrich(out)
    except Exception as e:
        print("enrichment skipped:", e)
    with open(os.path.join(ROOT, "data.json"), "w") as f:
        json.dump(out, f, indent=1)
    print(latest, {k: (v["exact_count"], v["near_miss_count"]) for k, v in out["screeners"].items()})

if __name__ == "__main__":
    main()
