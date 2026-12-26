# Bullopedia Volume Screener

After-market study screener — lowest volume + tightest candle over 5 / 10 / 20
trading days, plus IPO History (lowest volume ever). Total NSE listed stocks
scanned (Large / Mid / Small / IPO are labels only).

**Rules**
- Exact: today volume = lowest in window AND candle range = tightest in window.
  Near miss: one rank 1, other rank 2–3.
- Non-IPO: close above 50 EMA and 200 EMA. IPO exempt, QIB multiple shown
  (highlighted above 50x; N/A for demerger/migration listings).
- Excluded everywhere: lower-circuit and upper-circuit (5/10/20%) closes,
  and stocks with today's turnover below ₹10 lakh.
- Data: NSE official bhavcopy, refreshed Mon–Fri 19:15 IST by GitHub Actions.

Education/study only. Not a buy/sell signal. Not SEBI-registered.

## Publish (one time)
1. Create a public repo, e.g. `bullopedia-volume-screener`, under
   **bullopedia-stack** and push this folder to `main`.
2. Repo → Settings → Pages → Source: **Deploy from a branch**, branch `main`,
   folder `/ (root)`. Save.
3. Site goes live at
   `https://bullopedia-stack.github.io/bullopedia-volume-screener/`
4. Repo → Settings → Actions → General → Workflow permissions:
   **Read and write permissions** (so the daily job can commit `data.json`).

Daily data then updates itself; nothing manual.
