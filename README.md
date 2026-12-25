# 2026-12-25 - Hybrid TP + Positions Dashboard Fix
- Default exit is now **BOTH**: fixed price-target TP plus confirmed opposite 15m EMA cross (primary) / 30m EMA cross (fallback). Default RR is 1:1.5.
- New database migration changes the saved cross-only `reverse` mode to `both` once. Existing open positions are not rewritten; the hybrid exchange TP applies to new entries.
- Futures > Positions now displays actual exchange positions and paper positions together, deduplicating bot-tracked live positions and clearly marking exchange-only positions awaiting adoption.
- Entry trigger, SL rules, leverage and sizing are unchanged. See `HYBRID_TP_AND_POSITIONS_FIX.txt`.

# v26 (2026-12-22) - audit fix: exchange positions the bot did not track are now ADOPTED

- **Found in the audit**: a real position on the exchange that is missing from the bot's own list was never managed (no 5m/15m/30m cross exit, no profit lock, no local SL). The Home screenshot showed "No open positions yet" while HyroTrader showed 2 open, no SL, no TP.
- **Fix**: the position guard thread (same 10 s loop as the SL watchdog) now adopts such positions: entry, size, leverage and margin come from the exchange, the exchange SL (or a freshly attached one) becomes the local SL, and every normal exit rule applies. Only exit crosses that happen after adoption count. Switch off with `ADOPT_EXCHANGE_POSITIONS=false`.
- Test: `python test_exit_lifecycle.py` (orphan -> adopted -> SL attached -> 5m / 15m cross closes it on the exchange -> local SL still works).

# v25 (2026-12-22) - 1m SMC reversal exception

- Second way to let a counter-4H entry through (besides the 4H meter reversal): a **1m reversal** on closed 1m candles. BUY needs (all after the swing point): fast EMA below slow at the swing low (prior down move), a **liquidity sweep** (the swing low takes out the lowest low of the previous 15 candles and price closes back above that level within 3 candles), a **CHoCH** (a close above the last lower-high pivot) and a fresh **1m EMA2/4 cross up** (at most `ONE_MIN_REV_FRESH`=10 candles old and still in force). SELL is the mirror image. It only runs when the 4H filter would otherwise block the entry; the 5m EMA2/4 cross is still the trigger, SL and the 5m exit are unchanged. Switch off with `ONE_MIN_REVERSAL=false`; `ONE_MIN_REV_LOOKBACK` (90) sets how many 1m candles are scanned.
- This is a simplified, rule-based version of the 9/15 EMA reversal picture, using the strategy's EMA 2/4 as chosen. The BOS leg of the picture is not coded separately: the EMA cross after the CHoCH stands in for it.
- Test: `python test_1m_reversal.py`.

# v24 (2026-12-22) - 4H meter reversal rule

- **Reversal exception to the 4H filter**: if the 4H meter touched an extreme (green <= `TREND_REVERSAL_PCT`, default 10, or >= 90) within the last `TREND_REVERSAL_LOOKBACK` (6) 4H candles and is now turning back (live meter value moved away from the extreme vs the last closed candle), the counter-trend entry is allowed: **BUY while closed 4H is still bearish**, **SELL while closed 4H is still bullish**. No data from the meter = stays blocked. Switch off with `TREND_REVERSAL=false`.
- The Home meter shows a "Reversal" line when this is active, and its BUY/SELL allowed flags include it.

# v21 (2026-12-21) - SL watchdog + 4H EMA trend filter

- **SL watchdog (live)**: a background thread reads the REAL exchange positions every `SL_WATCHDOG_INTERVAL` s (default 10) and makes sure each one has a stop-loss. A position with none gets a position-level SL (the bot's stored stop, else `STOP_LOSS_PCT` from entry clamped inside 80% of the liquidation distance) and it is verified on the exchange. If the stop cannot be attached after `SL_WATCHDOG_MAX_FAILS` (3) tries, or the price is already past where the stop would be, the position is closed at market (`SL_WATCHDOG_BEYOND=rescue` keeps it and puts an emergency stop `SL_WATCHDOG_RESCUE_PCT` % beyond the mark instead). Entries in flight are skipped, and an unreadable exchange never triggers any action. Switch off with `SL_WATCHDOG=false`. State is in `/api/status` > `watchdog`.
- **Pure 5M entry**: confirmed closed 5M EMA2/4 crossover is the sole entry trigger. The existing 4H EMA2/4 major-trend gate remains ON; 1M/3M/1H are monitor-only and do not gate entries.
- **15M / 30M TP exits only**: first confirmed closed opposite 15M EMA2/4 cross closes the position (primary); if 15M has not crossed, a confirmed opposite 30M cross closes it (fallback). A 5M opposite cross never closes an open position (`EXIT_5M_CROSS=false`). Exit checks refresh closed candles each scan and log the exact timeframe/candle that triggered the close.
- **Home: 4H trend LED meter** (green/red split with %, like a depth bar). It follows the live 4H EMA spread, so the green side shrinks as the market turns bearish and the red side shrinks as it turns bullish. The BULLISH/BEARISH pill and the BUY/SELL allowed lines show what the entry filter uses (closed 4H candle). Chips switch coin (BTC/ETH/SOL + coins you hold). API: `/api/trend4h?symbol=`; `TREND_METER_SCALE_PCT` (default 0.6) sets how sensitive the bar is.
- **Open positions + LIVE exchange positions moved from Home to the Trade tab.**
- Tests: `python test_trend4h_meter.py`, `python test_sl_watchdog.py`, `python test_4h_ema_filter.py`, `python test_5m_exit.py`.

# EEYHYDRO TERMINAL v20 (2026-12-21)

- **Brand**: EEYHYDRO everywhere (app, login, manifest, service worker, render.yaml). New original logo: hexagon vault + "E" made of order-book bars + a water drop (`eeyhydro-logo.svg`, all PWA icons regenerated). Remove the old home-screen app and install again to see the new icon.
- **Look**: hydro-cyan terminal skin on deep ocean (accent cyan/blue, buy green, sell red). Fonts: Space Grotesk (UI), Chakra Petch (brand and headings), IBM Plex Mono (prices and numbers).
- **Chart**: fully built-in EEYHYDRO chart (TradingView widget mode removed). Terminal ticker above it (price, 24h change, high, low, volume, funding). Everything extra is hidden by default and lives in **fx Indicators**: EMA fast/slow, Volume, Buy/Sell banners, Wyckoff range, Wyckoff phase.
- **AI**: small **AI** button at the bottom side of the chart. Tap it for a bottom sheet with coin info (price, 24h range, turnover, funding, listing date) plus the Wyckoff read.
- Backend change: `/api/contracts` also returns the coin name (`nm`). Cache bumped for the 1H/5M/15M master-monitor release (service worker v68).

# EEYHYDRO — final release notes (2026-12-19)

- **Recommended setup = INTRADAY** (pure 5M setup · 15M primary / 30M fallback exit · EMA 2/4 · TP 1:1.5 · Smart profit lock ON · trailing OFF · 10x · system scanner top 50 by turnover). It is preselected in Settings > Quick setup and is the default on a fresh install. Every setting stays editable.
- **Icons**: the Android maskable icons still contained the old green "T"; replaced with the diamond logo. Cache versions bumped (`?v=54`, service worker v55). Android keeps the old icon on an installed PWA: remove the home-screen app and install it again.
- **Chart**: one height rule that measures the screen (phone toolbars, rotation) instead of four conflicting ones.
- **Scanner selector**: source buttons are no longer rebuilt on every tap and no longer flip back during a poll.
- **Live trading (Bybit / Bitget) safety update**: Bybit position-level SL/TP is now verified against the actual exchange position before the bot records a trade. If the exchange does not report the requested protection, the entry is failed closed and an emergency close is attempted. TP rejection is no longer silently ignored on Bitget. Bybit/Bitget hedge mode is rejected until the account is switched to one-way mode. Live sizing now keeps a 20% free-margin buffer. Home equity/free margin and open PnL use real exchange balance/position data when LIVE is active; the dashboard no longer labels the paper seed as live equity. Offline test: `python test_live_adapters.py`. Read-only readiness check: `GET /api/live/preflight`.
- Before real money: set `LIVE_EXCHANGE=bybit` or `bitget`, add the API key/secret (+ `BITGET_API_PASSPHRASE`), no withdrawal permission, keep `LIVE_MARGIN_USDT` small, open `/api/live/preflight`, then test one position and confirm the stop-loss appears in the exchange app. Bitget: use one-way position mode.

# IMPORTANT — current active strategy (updated 2026-12-21)

**Fixed EMA2/EMA4 strategy:** a fully closed 5M EMA2/EMA4 crossover is the sole market-direction entry trigger; there are no 1M, 3M or 1H entry filters; a fully closed 15M opposite EMA2/EMA4 crossover is the primary exit, with 30M as fallback; no fixed TP target is enabled by default. The chart opens on 1M by default, but 1M is monitoring/display only and never triggers an entry or exit. No 3M direction gate or 3M entry synchronization is used. Wyckoff and other market-structure observations remain warning-only. Existing SL/TP, smart profit lock, exchange-side protection verification, position sync, and risk controls remain independent protections.

The sections below that describe 1M entry triggers, 3M synchronization, selectable MTF strategy cascades, or Wyckoff entry gates are historical documentation and do not describe the current fixed cascade.

## EEYHYDRO pure 5M EMA2/EMA4 entry → 15M primary / 30M fallback exit

- **5M = sole actual entry trigger:** enter on a confirmed, fully closed 5M EMA2/EMA4 crossover. No 1M, 3M or 1H market-direction filter is applied.
- **1H = context monitor only:** its EMA relationship may be displayed, but it never blocks a 5M entry.
- **15M = primary EMA exit:** a confirmed opposite EMA2/EMA4 crossover closes the open position.
- **1M = display/monitor chart:** shows 1H context, 5M entry state, 15M exit state, active position, entry/SL/TP price lines and live P/L. A 1M cross is display-only.
- **No 1M or 3M gate and no 3M synchronization.** Wyckoff remains warning-only and does not veto EMA entries.
- **Wall Cross / Sideways Cross:** advisory warnings only; they never block entries. News Cross and Sweep Cross are not wired as automated detectors in this release and must not be treated as active filters.
- 5M entry and 15M/30M exit confirmations use fully closed candles; 1H is monitor-only.

## Bug-fix update (scanner / timeframe / market data)
- **Scanner log crash fixed**: the `Scanner updated [...]` line was missing its timeframe argument (`TypeError: %d format`). It now logs the active timeframe label and can never fail or mark a scan as failed.
- **Dashboard timeframe selector**: the chart display selector includes 1m, 3m, 5m, 15m, 30m, 1h, 4h, 1d, 1w and 1M. It affects chart display only; the scanner entry timeframe is fixed at 5m.
- **MEXC market data**: ticker failures now show a readable reason (HTTP 403/429/5xx, timeout, DNS/proxy, bad JSON, empty list) in the dashboard and Top Gainers instead of an empty list. During a short outage the dashboard shows cached prices (max `TICKER_STALE_MAX_SECONDS`, default 120) with a warning; the scanner and orders never use stale prices. Failed polls back off 3 s (30 s on rate limit).
- **S&R anti-wall no longer blocks everything**: it used to check every higher timeframe at once. It now checks ONE filter timeframe per entry timeframe: 1m→5m, 3m→5m, 5m→15m, 15m→30m, 30m→1h, 1h→4h, 4h→1d, 1d→1w, 1w→1M (`SR_FILTER_TF` in app.py).
- **Supertrend info in skipped signals**: when S&R blocks an entry, the Supertrend filter (if ON) is still evaluated and both verdicts are logged, e.g. `S&R anti-wall: ... | supertrend 15m UP OK (not blocking)` or both blockers together. Passed entries also show the Supertrend direction.
- **Win rate** card on Home: win rate, W/L, closed trades, profit factor, LONG vs SHORT (a win = closed round trip with net PnL > 0 after both fees).
- **Multi-timeframe bias** card on the Chart tab (`/api/bias?symbol=`): Supertrend UP/DOWN on 1m, 5m, 15m, 1h, 4h, 1d for the selected coin with the same ATR period / multiplier as the filter; BULLISH / BEARISH when at least 2/3 agree, else MIXED. Cached 2 minutes, 6 candle requests per coin.
- **Bias badge in Favorites**: each favorite shows `▲ BULLISH 5/6`, `▼ BEARISH` or `◆ MIXED`. A background thread refreshes ONE favorite at a time through the scanner's rate gate (6 candle requests per coin, each coin at most every `BIAS_FAVORITES_REFRESH_SECONDS` = 600 s, pause `BIAS_FAVORITES_PAUSE_SECONDS` = 2 s, never during a MEXC rate-limit cooldown). 50 favorites take about 10 minutes for a full round.
- Tests: `python test_regressions.py` (offline). `test_sr_crypto.py` needs live access to MEXC.

## What's new (this update)
- **ON/OFF pill switches** for the Trend EMA, Chop and Volume filters (Settings). A tap saves instantly; the threshold numbers still use *Save filter settings*.
- **New exit mode "Both"** (Settings > Exit / take profit): *Auto close on Cross OR TP hit*. The trade closes at the TP target (1:0.9 or 1:1.8) or at the opposite crossover, whichever comes first (the cross can still reverse if the filters pass). `EXIT_MODE` may now be `reverse`, `tp` or `both`. Stop loss and liquidation always stay active.
- **Trading panel under the chart** (Chart tab): leverage slider 1x-125x with 5/10/20/50/100x buttons (saved in the database, used by manual orders AND the bot; `LEVERAGE` is only the first-start default), margin input with 10/25/50/100% quick buttons, live position size / quantity / estimated liquidation, big **Buy / Long** and **Sell / Short** market buttons (`POST /api/order`), and an **Active position** card with entry, mark price, PnL ($ and ROI %), SL, TP, liquidation and **Close position (market)** (`POST /api/close`). Close buttons are also in Trades > Positions.
- Manual orders are paper only, fill at the live MEXC price, pay the same taker fee, ignore the bot's `MAX_OPEN_POSITIONS` cap, and are protected by the same stop loss / liquidation. Each position keeps the leverage it was opened with. The bot treats a manual position like any other (an opposite cross closes it in `reverse` / `both` mode).
- **Trailing stop** (Settings > Exit / take profit > Optional trailing stop loss, ON/OFF): once a trade is `Activate at` % in profit (price move), a stop follows the best price `Trail distance` % behind it and only moves in the trade's favour. Closes with reason `TRAILING STOP`; fills at the trail level or worse. Works for bot and manual trades, shows as "Trail stop" on the position card and a TRAIL line on the chart. The TP target (TP / Both modes) is checked first, and the normal stop loss and liquidation stay active. Env defaults: `TRAILING_STOP`, `TRAIL_ACTIVATE_PCT`, `TRAIL_DISTANCE_PCT`.
- Tests: `python test_execution.py` now runs everything (execution engine, filters, exit modes, leverage, manual orders). `test_filters.py` was merged into it.

## Earlier update
- **Phone-first UI**: one column, no horizontal scrolling, list rows instead of wide tables, big tap targets and a 6-button bottom bar (Home, Favorites, Markets, Chart, Trades, Settings). Positions, Signals, History and Activity are now sub-tabs of **Trades**.
- **Multi-Timeframe Supertrend filter (Settings > Signal filters)**: optional ON/OFF entry validator for EMA crosses only. Defaults: 1m→3m, 3m→5m, 5m→15m, 30m→1h, 1h→4h, 4h→1d, 1d→1w, 1w→1M. Configure ATR period, multiplier, and a custom higher timeframe for the active trading timeframe. It uses only fully closed HTF candles (never the currently forming candle); missing/unconfirmed HTF data blocks entry. It does not generate independent signals.
- **System scanner source (Settings)**: in SYSTEM SCANNER MODE choose what to scan: **Top gainers, Top losers, Highest turnover or New listings**. Up to **500** (`SYSTEM_TOP_N`, configurable in Settings from 1–500) of that list are selected for scanning; the list refreshes every scan. An open position on a coin that left the list is still managed.
- **Configurable EMA crossover (Settings)**: fast and slow EMA periods (default 5 / 10, allowed 2 to 100, fast < slow) with quick presets (5/10, 9/21, 12/26, 20/50). The chart, banners and signal log follow your values.
- **Timeframe (Settings)**: 1m, 3m, 5m, 15m, 30m, 1h, 4h, 1d, 1w or 1M.
- **Exit logic (Settings)**: **Auto reverse** (the opposite crossover closes the trade and reverses, the old behavior) or **Target TP 1:0.9 / 1:1.8**. TP distance = stop-loss distance x ratio (default SL 2% -> TP 1.8% or 3.6% of price). In TP mode the opposite crossover is NOT an exit: the trade stays open until TP, stop loss or liquidation, and the signal is logged as `IGNORED`. The TP fills at the target price.

## Earlier changes
- **Coin logos** everywhere (MEXC's own coin icons from `/contract/detail`; letters are the fallback). Brand-new listings get a `NEW` tag.
- **All MEXC futures market data**: *Markets* tab lists every USDT contract (price, 24h change, turnover, 24h high/low, funding) with search, sorting (gainers / losers / turnover / new listings / A-Z), a favorites filter and a ☆ on every row. Served by `/api/markets`.
- **50 favorites** (`WATCH_MAX`, default 50).
- **Faster chart**: opens instantly from memory cache, charts are prefetched when you hover/touch a coin, the server answers from cache while refreshing in the background, chart requests skip the scanner's request queue, identical requests share one MEXC call, responses are gzip-compressed, the chart library is cached by the service worker, and fonts no longer block rendering.
- **BUY / SELL banners** on the chart at every EMA 5/10 cross (confirmed on a closed candle, exactly the rule the bot trades), each showing the **date and time** (candle close, your device time) and a `✓ PAPER TRADE` line when the bot opened a position on it. `▲▼ BANNERS` button turns them on/off.
- **Settings tab (⚙) > Scanner Mode**: **FAVORITE MODE** (only your favorites) or **SYSTEM SCANNER MODE** (every MEXC futures contract; a coin MEXC lists later is picked up automatically once it has ~12 closed candles). Only the list of scanned coins changes; the EMA 5/10 strategy, entries, exits, SL, liquidation and fees are untouched.
- `tests/test_execution.py`: offline self-test of the paper order execution (see "Check order execution").

## Strategy
- **Favorites** (FAVORITE MODE): only the coins you choose are scanned (max 50). Open the **Favorites** tab, type coins (`BTC, ETH, PEPE`), tap ADD, tap ✕ to remove, or tap ☆ on any row in **Markets** / on the chart. The list and timeframe are saved in the database and apply on the next scan. `WATCHLIST` / `SIGNAL_TIMEFRAME` env vars are only the first-start defaults.
- **Timeframe**: 1m, 3m, 5m, 15m (default), 30m, 1h, 4h, 1d, 1w or 1M, chosen in the Settings (or Favorites) tab. It is the only filter by default: the trend / chop / volume entry filters are now OFF (`TREND_FILTER`, `CHOP_FILTER`, `VOLUME_FILTER` = false). Set any of them to `true` to turn it back on.
- The Top Gainers list in the dashboard is now just market info (click a coin to chart it and add it to the watchlist).
- Changing settings: if `DASHBOARD_PASSWORD` is set, you are already logged in. Otherwise set `ADMIN_TOKEN`; the app asks for it once when you first save (stored on the device). With neither set, anyone with the link can edit the watchlist.
- Universe: your watchlist only (plus any open position until it closes). `TOP_GAINERS_COUNT` / `MIN_24H_TURNOVER_USDT` now only affect the info list in the dashboard.
- Signal: fast EMA (default 5) crosses above slow EMA (default 10) -> LONG, below -> SHORT, evaluated only on **closed** candles of the chosen timeframe. Periods are set in Settings.
- 3m candles: MEXC Futures has **no 3-minute interval** (only Min1, Min5, Min15, Min30, Min60, Hour4, Hour8, Day1, Week1, Month1), so the bot downloads 1-minute candles and builds epoch-aligned 3m candles itself (same buckets as TradingView). Asking MEXC for `Min3` made every symbol fail and nothing was scanned.
- Execution reference: the closed candle's close price (not the live price, so up to ~3 min old).
- Entry filters (all must pass; each can be switched off):
  1. **Trend** - LONG only if price > EMA50 on `TREND_TIMEFRAME` (default `Min60` = 1 hour), SHORT only if price < EMA50. Uses closed higher-timeframe candles.
  2. **Chop** - skip if the EMA5/EMA10 gap is below `MIN_EMA_GAP_PCT` of price, or if ADX (3m, `ADX_PERIOD`) is below `ADX_MIN`.
  3. **Volume** - the cross candle's volume must be above `VOLUME_MULT` x the average of the previous `VOLUME_LOOKBACK` candles.
  Skipped signals are still logged in the Signals tab with status `SKIPPED` and the reason.
- Take profit: either the opposite crossover (Auto reverse, **never filtered**: an opposite cross always closes an open position, even when the filters reject the new entry) or a fixed target at risk:reward 1:0.9 / 1:1.8 (Settings > Exit / take profit).
- Stop loss: `STOP_LOSS_PCT` (default 2% price move = 40% of margin at 20x), checked every scan against the live ticker.
- Liquidation (simulated): at `1/LEVERAGE - MAINT_MARGIN_RATE` adverse move (4.5% at 20x). A loss is capped at the margin.
- Fees: `TAKER_FEE_RATE` (default 0.04%) of notional on open and on close. Set it to your real MEXC rate.
- Margin $50 per trade (or whatever balance is left if lower, minimum `MIN_MARGIN`), max `MAX_OPEN_POSITIONS` (default 5), starting balance $1,000.

## Environment variables
| Variable | Default | Notes |
|---|---|---|
| `LEVERAGE` | 20 | first-start default (1-125); change it in the Chart tab |
| `MARGIN_PER_TRADE` | 50 | USDT |
| `MIN_MARGIN` | 1 | if balance < `MARGIN_PER_TRADE`, the bot enters with what is left, but not below this |
| `MAX_OPEN_POSITIONS` | 5 | |
| `STOP_LOSS_PCT` | 2 | % of entry price; 0 disables |
| `TAKER_FEE_RATE` | 0.0004 | fraction (0.0004 = 0.04%) |
| `MAINT_MARGIN_RATE` | 0.005 | simplified liquidation model |
| `WATCHLIST` | BTC_USDT,ETH_USDT,SOL_USDT | first-start default, then edit in the dashboard |
| `WATCH_MAX` | 50 | max favorites |
| `SCAN_MODE` | favorites | first-start default: `favorites` or `system` (then change it in Settings) |
| `SYSTEM_TOP_N` | 500 | maximum coins selected by SYSTEM SCANNER MODE (dashboard setting: 1–500) |
| `SYSTEM_SOURCE` | gainers | first-start default: `gainers`, `losers`, `turnover` or `new` (then change it in Settings) |
| `EMA_FAST` / `EMA_SLOW` | 2 / 4 | first-start defaults, then change them in Settings |
| `EXIT_MODE` / `TP_RR` | reverse / 1.5 | first-start defaults: `reverse`, `tp` or `both`; TP ratio (Settings offers 0.9 and 1.8) |
| `SYSTEM_KLINE_BUDGET_PER_SCAN` | 80 | candle requests per scan in SYSTEM SCANNER MODE |
| `FETCH_WORKERS` | 4 | parallel candle downloads (all still pass the rate gate) |
| `SIGNAL_TIMEFRAME` | Min1 | Chart display preference only; the scanner entry timeframe is fixed at confirmed 5M |
| `TREND_FILTER` / `CHOP_FILTER` / `VOLUME_FILTER` | false | switch each filter on/off |
| `TREND_TIMEFRAME` | Min60 | `Min60` = 1 hour (also `Min15`, `Min5`, `Min30`, `Hour4`) |
| `TREND_EMA_PERIOD` | 50 | |
| `MIN_EMA_GAP_PCT` | 0.05 | min EMA5-EMA10 gap, % of price |
| `ADX_PERIOD` / `ADX_MIN` | 14 / 20 | |
| `VOLUME_LOOKBACK` / `VOLUME_MULT` | 20 / 1.0 | |
| `TOP_GAINERS_COUNT` | 50 | |
| `MIN_24H_TURNOVER_USDT` | 0 | 0 = same list as the MEXC app |
| `SCAN_INTERVAL_SECONDS` | 15 | |
| `KLINE_MIN_INTERVAL_MS` | 200 | minimum gap between candle requests to MEXC |
| `KLINE_BUDGET_PER_SCAN` | 25 | max candle requests per scan (the rest continue on the next scan) |
| `CANDLE_SETTLE_SECONDS` | 8 | wait after a 3m candle closes before it is trusted |
| `PAPER_START_BALANCE` | 1000 | |
| `DB_PATH` | `data/paper.db` | use the Render disk path in production |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | admin / *(empty)* | if the password is set, the whole app needs HTTP Basic auth |
| `ADMIN_TOKEN` | *(empty)* | `/api/reset` is disabled unless set; send it as header `X-Admin-Token` |

## File layout
Both layouts work: put the front-end files (`index.html`, `sw.js`, `manifest.webmanifest`, 4 icons) either in a
`static/` folder or directly next to `app.py`. Only those 7 file names are served.

## Run locally
```bash
pip install -r requirements.txt
uvicorn app:app --reload
```
Open http://127.0.0.1:8000

## Deploy on Render
1. Push this folder to GitHub, then create a Blueprint from `render.yaml`.
2. When prompted, enter `DASHBOARD_PASSWORD` and `ADMIN_TOKEN`.
3. Keep **one instance and one worker**. The scanner runs inside the web process (a lock file stops a second
   worker from scanning, but one worker is still the supported setup).
4. Health check is `/health`; it does not call MEXC, so a MEXC outage will not restart the service.
5. `plan: starter` with a persistent disk is a paid Render plan. The disk is what keeps the SQLite data between deploys.

## Scanner modes and MEXC limits
SYSTEM SCANNER MODE selects up to the configured **top 500** coins of the ranking chosen in Settings (gainers / losers / turnover / new listings), with a configurable limit from 1 to 500; candle downloads are rate-budgeted across scan cycles. Order of work: open positions first, then the ranking. Offline/delivered contracts never take a slot; contracts without candle data are skipped for an hour and the next coin takes the slot. A coin that just entered the list is evaluated on its latest closed candle.

## Check order execution
Orders are **paper only**: the bot never talks to MEXC's trading API. Run the offline self-test (no internet needed, uses a temporary database):
```bash
pip install -r requirements.txt
python test_execution.py   # (or python tests/test_execution.py if you keep it in tests/)
```
It verifies LONG/SHORT entries on a confirmed cross (closed-candle price, $50 margin, fee, balance), no double execution (also after a restart), reversal on the opposite cross with correct PnL, stop loss, simulated liquidation (loss capped at margin), the 5-position cap, low-balance entries, that the still-forming candle is ignored, that FAVORITE MODE scans only favorites while SYSTEM MODE scans everything including a new listing, that MEXC errors never crash a scan, and that balance + margin always equals start balance + realized PnL.

## Dashboard
- Every coin on your watchlist shows its scan state: `SCANNING` (candles downloaded and evaluated), `QUEUED` (waiting for its turn) or `NO CANDLES` (MEXC has no candle data for that contract, e.g. some Pre-IPO contracts; retried after 1 hour).
- The top bar and the red banner show real problems (MEXC feed error, scanner stopped, no completed scan for 90s). The page refreshes every 5 seconds and again when you return to the app.
- **Chart tab** (or tap any coin / position / trade row): TradingView Lightweight Charts candles for any contract and timeframe (1m, 3m, 5m, 15m, 1h, 4h) with EMA 5 / EMA 10, volume, BUY/SELL banners with date + time at every cross, your paper entries/closes as markers, and entry / stop loss / liquidation lines for open positions. `TRADINGVIEW PRO` switches to the full TradingView chart (`MEXC:<COIN>USDT.P`).
- `/api/klines?symbol=BTC_USDT&interval=Min3` serves the chart candles (2 s fresh cache, then stale-while-revalidate, so viewers cannot exhaust the MEXC rate limit). `/api/markets` = all contracts, `/api/contracts` = logos / new-listing flags.

## Reset the paper account
```bash
curl -X POST https://YOUR-APP.onrender.com/api/reset -u admin:YOUR_PASSWORD -H "X-Admin-Token: YOUR_ADMIN_TOKEN"
```

## PWA notes
- Bump `CACHE_VERSION` in `static/sw.js` whenever you change `index.html` or other shell files.
- Separate `maskable` icons are included so Android does not crop the logo.
- If the installed app does not show the password prompt, open the site once in the browser, sign in, then reopen the app.

## MEXC rate limits
MEXC futures REST allows roughly 20 requests per 2 seconds per IP (shared IPs on free hosting count together).
The bot therefore downloads each symbol's candles only once per closed 3-minute candle, spaces requests
`KLINE_MIN_INTERVAL_MS` apart, and pauses when MEXC answers with code 510 / HTTP 429. Contracts for which MEXC
returns code 600 (parameter error) are skipped for 1 hour. Open positions are always fetched first, and the stop
loss uses the ticker price, so it keeps working during a pause. `/health` shows fetched / cached / errors / rate_limited.

## Hosting note
A Render **free** web service sleeps after ~15 minutes without incoming web requests, and its disk is erased when it
restarts. While asleep the scanner does not run, and without a persistent disk the paper balance and trades reset.
Keep it awake with an uptime pinger on `/health` (public, no password), and attach a disk (`DB_PATH=/var/data/paper.db`)
if you want the data to survive restarts. Both need a paid plan for full reliability.

## Tuning the filters
The default values are starting points, not optimized numbers. Watch the Signals tab: if almost every signal is
`SKIPPED`, loosen the filter named in the reason; if too many trades hit the stop loss, tighten it.
Note that a trend filter on Top Gainers means SHORT entries only appear after price has already fallen below the
higher-timeframe EMA50 (later, but safer). Use `TREND_TIMEFRAME=Min15` or `TREND_FILTER=false` to change that. EMA50 on 1h needs 50 hourly candles (about 2 days of history), so very new listings are skipped.

## Known limits (paper simulation)
- Funding, order-book slippage and partial fills are not simulated; liquidation is a simplified model.
- The stop loss is checked each scan (default 15s), so a fast wick can overshoot it; the fill uses the worse of the SL level and the current price.
- High leverage amplifies simulated losses. Past paper results do not predict real results.

## Crypto-only coin list + Support & Resistance (added)

**Crypto-only universe.** MEXC lists stock / forex / commodity / index perpetuals next to the crypto ones. They are now removed from
the scanner (System + Favorites), `/api/markets` and `/api/contracts`. Detection uses MEXC's own contract fields (`typeLabel`,
`conceptPlate` sector tags) plus a small blocklist of unambiguous tickers. Open positions are still managed.
* `CRYPTO_ONLY=true` (default) - set `false` to turn the filter off.
* `NON_CRYPTO_BLOCK=TICKER1,TICKER2` - extra tickers to remove. `CRYPTO_ALLOW=TICKER` - force a coin to stay.
* `GET /api/universe-check` - lists every contract removed and why (use it to spot a stock that slipped through).

**Support & Resistance filter** (Settings > Filters; default OFF - switch it ON there, or `SR_FILTER=true`).
* Entry rule on the EMA cross: BUY near support = execute, BUY near resistance = skip; SELL near resistance = execute, SELL near support = skip.
  A confirmed breakout/breakdown + retest of a level (last 12 closed candles) also executes. Open space executes as before.
* Every timeframe has its own S&R: pivots P, S1-S3, R1-R3 from the last closed candle of the SAME timeframe + swing highs/lows. No repaint.
* "Near" = within N x ATR (default 0.3). Source: Both / Pivot / Swing.
* Chart tab: S&R lines + room strip (button "S&R"). Tests: `python test_sr_crypto.py`, `python test_execution.py`.

## Risk update: ATR stop loss, working R:R, same-side cap
- **Why**: the old setup had a fixed 2% SL but a TP of only ~0.7% (5m ATR), so the bot needed ~75% win rate just to break even, and the "1:0.9 / 1:1.8" toggle did nothing in 3m mode.
- **`SL_MODE=atr` (default)**: for 1m/3m/5m entries SL = `SL_ATR_MULT` (1.2) x closed 5m ATR(14), clamped between `SL_MIN_PCT` (0.5%) and `STOP_LOSS_PCT` (2%) and always inside 80% of the liquidation distance. TP = SL distance x the Settings ratio (0.9 / 1.8) x TP Multiplier. Both levels are fixed when the trade opens and shown on the position card / chart. `SL_MODE=pct` restores the old behaviour. Open positions from before the update keep the fixed `STOP_LOSS_PCT`.
- **Legacy risk-mode note:** `SL_MODE=structure` is still accepted for backwards compatibility, but the active entry path does not call `structure_trade_levels()`; it currently calculates ATR-based levels. Use `atr` or `pct` rather than expecting a Wyckoff-anchored stop.
- **`MAX_SAME_SIDE=3` (default)**: at most 3 bot positions on the same side at once (0 = off). Manual orders ignore it.
- Tests: `python test_risk_atr.py`.

## Historical strategy notes (not active)

The older configurable timeframe, EMA trend-filter, 1M-trigger, 3M synchronization, and Wyckoff-gated strategy descriptions below this release note are retired. They are retained only as historical context and are not part of the active strategy.

## Current EMA 2/4 MTF strategy

- **EMA default:** EMA 2/4 is the default shared pair on every timeframe used by the strategy. It remains user-configurable in Settings.
- **Entry:** only a confirmed, fully closed 5M EMA2/EMA4 crossover can open a position. No 1M, 3M, or 1H direction filter; no pullback requirement; no 1M/3M synchronization.
- **Primary exit:** confirmed opposite EMA2/EMA4 crossover on 15M.
- **Fallback exit:** confirmed opposite EMA2/EMA4 crossover on 30M if the 15M exit has not already closed the position.
- **Reverse:** after exit, a new position requires a fresh opposite 5M cross while flat. A 5M opposite cross does not close an already-open position.
- **Warnings:** Wall Cross uses the nearest 15M support/resistance obstacle in the 1H context direction; Sideways Cross counts EMA2/EMA4 crosses over the last 30 completed 5M candles and warns at 3+. Both are advisory only and never block entries. Wyckoff and 1H are monitor-only. News Cross and Sweep Cross detectors are not implemented in this release; do not treat them as active automated filters. The Disappearing Cross safeguard is the confirmed closed-5M-candle requirement.
- **Risk:** stop loss remains independent of EMA exits. For Bybit-family accounts, the adapter sends a position-level exchange trading-stop request and verifies the actual position reports the requested SL. If verification fails, it attempts an emergency close and raises a hard error rather than silently accepting an unprotected trade.

Focused offline check: `python test_final_mtf_strategy.py`.

## Universal exchange account registry (read-only)

The Universal Exchanges panel supports encrypted API account records, read-only private API validation, and public USDT linear perpetual market discovery for supported venues. Set a persistent `EXCHANGE_ENCRYPTION_KEY` before storing encrypted credentials; keep it across deploys and backups. This registry is separate from the live order executor: live orders use the selected `LIVE_EXCHANGE` and that venue's process environment credentials.

## Environment-driven multi-exchange live execution

Live execution remains OFF by default. Set `LIVE_TRADING=true` and choose exactly one venue with `LIVE_EXCHANGE=mexc|bybit|binance|okx|kucoin|bingx|bitget|gateio`. Provide that venue's `*_API_KEY` and `*_API_SECRET`; OKX, KuCoin Futures and Bitget also require `*_API_PASSPHRASE`. Keep withdrawal permission disabled and protect the dashboard with `DASHBOARD_PASSWORD`.

`LIVE_MARGIN_USDT`, `LIVE_MAX_LEVERAGE`, and `LIVE_MAX_POSITIONS` retain the existing live risk caps. Non-MEXC venues use CCXT USDT linear perpetual markets, actual fills and position reconciliation. The adapter requires isolated margin and attempts to place an exchange-side reduce-only stop immediately after entry; if the venue rejects the stop it attempts to flatten the just-opened position and reports a hard error. Exchange-specific order/trigger support still must be verified on that venue's demo/test environment before enabling live funds. The legacy MEXC executor remains the MEXC path.

The universal dashboard account registry remains optional/read-only; live execution credentials are loaded from process environment variables, not from that registry. The selected `LIVE_EXCHANGE` controls execution; the existing legacy market-data/scanner pipeline is not fully migrated to every venue by this change.


## Live account fail-closed / startup gate patch (2026-12-19)
- When LIVE_TRADING is enabled, a failed balance or position sync now reports `LIVE DATA UNAVAILABLE`; it does not substitute the PAPER $1,000 seed.
- Live balance/position payloads include sync timestamps and last-success timestamps on failed reads.
- `LIVE_STARTUP_SYNC_SECONDS` (default 30) gates live entries after deployment/restart. Each symbol's latest completed candle is baselined and cannot be replayed as a new signal. Existing signal uniqueness remains in place.
- The patch retains the current EMA 2/4 pure-5M strategy and risk calculations.
