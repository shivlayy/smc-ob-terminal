# SMC Order Block Terminal

A TradingView-style web terminal that plots **Bull OB / Bear OB** zones on a live candlestick chart.
Detection is done by **your own `engine.py` (`TMFEngine`), running unmodified on the server**.
The browser only draws what the engine reports.

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
python run.py                     # open http://localhost:8000
```

* **NSE via Yahoo Finance (free, no account)**: choose it in the top bar. `^NSEI` is the NIFTY 50 index (aliases `NIFTY`,
  `NIFTY50`), `^NSEBANK` is Bank Nifty, and NIFTY 50 stocks work by name (`RELIANCE` becomes `RELIANCE.NS`). Unofficial and
  possibly delayed; "live" means polling every 5 s (`YAHOO_POLL_SECONDS`). Needs no key.
* **Crypto (Binance)** works immediately, no key. It trades 24/7, so it is the easiest way to see live updates.
* **NSE / NIFTY 50 stocks (Dhan)**: needs Dhan's paid Data API plan (the free plan returns error DH-902). Pick it in the top bar and click **Connect Dhan**, or put
  `DHAN_CLIENT_ID` / `DHAN_ACCESS_TOKEN` in `.env` (copy `.env.example`). Tokens expire daily.
  NSE trades Mon-Fri 09:15-15:30 IST; outside those hours you see the latest sessions but no live ticks.

## How your source code is integrated

| Your file | What happens |
|---|---|
| `engine.py` | Copied **byte-for-byte** (`SOURCE_SHA256.txt` + a test enforce this). Every detection rule (±0.3 % open-to-open[4] trigger, offsets 4-15 opposite-colour candle search, overlap de-dupe, Broken rule, max-zone trimming) is exactly yours. |
| `scanner_service.py` | Copied unchanged. The Dhan provider imports its `NIFTY50` list, instrument-master parser and `_normalize_candles`, and follows the same MarketFeed pattern. |
| `app.py` (Streamlit) | Replaced by the website. |

**What I added around the engine (plumbing only, no detection logic):**

* `server/ob_tracker.py` watches the engine's zone list after each candle to record *when* a zone was
  created, *when* the engine marked it Broken (mitigated) and when the engine's own cap removed it, so zones can be drawn
  from their origin candle to their mitigation candle.
* **Closed candles only.** The engine receives a candle once, when it closes. Your Streamlit service rebuilt the engine
  every 2 s *including the forming candle*, which lets zones appear and vanish. The forming candle is drawn on the chart
  but never fed to the engine, so zones don't repaint.
* Timeframes: your README says 1m only. The website offers several. The engine is unchanged; Dhan 1m candles are
  aggregated (anchored at 09:15 IST), Binance supplies native candles. The ±0.3 % trigger is a fixed percentage, so it
  behaves differently on 1m vs 1h. That is a property of your rules, not something I changed.

## Features

Candlesticks with zoom (wheel / pinch / buttons), scroll, fit and jump-to-live · timeframe selector · green/red zones
extending right until mitigated (mitigated zones are dashed and end at the break) · Bull OB / Bear OB labels with price
levels · toggles for bull, bear, labels, mitigated · zone colours, opacity, max OBs per side · dashboard (total / active
per side, latest OB, timeframe, candles analysed) · clickable OB list · engine inputs (OB threshold %, max zones) ·
dark, responsive layout (desktop, tablet, mobile bottom-sheet).
Settings persist in your browser.

## Things worth knowing about the engine (kept as-is)

1. `left_bars` / `right_bars` only affect support/resistance pivots, **not** order blocks, so they are not in the UI.
   The engine's S/R zones are computed but not drawn (not requested).
2. When a new OB overlaps an older zone of the same type, it is skipped, even if that older zone is already *Broken*
   (`_add_ob` ignores state). That can hide a fresh OB near an old broken one. Changing it needs your permission.
3. A Bear OB flips to Broken the moment a wick reaches its top (Bull OB: its bottom). A zone can be created and
   broken on the same candle; it then shows as mitigated.

## Honest limits

* **Live Binance and Dhan connections were not tested end-to-end**: my build sandbox has no access to either service.
  Tested: your engine through the wrapper, the WebSocket pipeline, session/candle maths, error handling, and the real UI in
  headless Chromium with a stand-in feed. The Dhan code reuses your helpers and the `dhanhq` 2.3.0 API I inspected, but
  your first run against Dhan is the real test.
* Dhan ticker packets are event-based, not tick-by-tick, and (as in your service) candle times use the server clock.
  Higher Dhan timeframes only have as much history as the 7 days of 1m candles your service already requested.
* Display-only: no order placement. Keep the server on localhost unless you secure it (Dhan credentials are held in memory).

## Tests

```bash
python -m pytest -q tests            # engine wrapper, WebSocket pipeline, Dhan candle maths
python tests/ui_smoke.py             # optional: headless-browser check (needs `pip install playwright`)
```
The synthetic candles in `tests/` exist only to verify plumbing; the app contains no sample or hardcoded signals.

## Licences

Your original script's MPL-2.0 note is in `LICENSE-NOTE.txt`. The chart is TradingView Lightweight Charts
(Apache-2.0), shown with its required attribution logo at the bottom-left of the chart; please keep it.
