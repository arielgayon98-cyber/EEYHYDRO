import os, re, time, sqlite3, threading, logging, hmac, base64, json, calendar, math
import hashlib
import uuid
from html import escape as _html_escape
from urllib.parse import parse_qs
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, asynccontextmanager
import requests
import mexc_live
import live_exchanges
import universal_exchanges
from fastapi import FastAPI, Request, Header
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response, RedirectResponse

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(APP_DIR, "data", "paper.db"))
MEXC_BASE = "https://contract.mexc.com"
START_BALANCE = float(os.getenv("PAPER_START_BALANCE", "1000"))
LEVERAGE_MAX = 125
try:
    LEVERAGE = int(os.getenv("LEVERAGE", "20"))      # first-start default; the live value is set in the dashboard (Chart tab)
except ValueError:
    LEVERAGE = 20
LEVERAGE = min(LEVERAGE_MAX, max(1, LEVERAGE))
TOP_N = int(os.getenv("TOP_GAINERS_COUNT", "50"))
# 0 = no liquidity filter, so the scanned list is the same ranking you see in MEXC Futures > Gainers.
MIN_TURNOVER = float(os.getenv("MIN_24H_TURNOVER_USDT", "0"))
MARGIN_PER_TRADE = float(os.getenv("MARGIN_PER_TRADE", "50"))
# If the balance is below MARGIN_PER_TRADE the bot still enters using whatever is available,
# but never with less than MIN_MARGIN (prevents dust positions that waste position slots).
MIN_MARGIN = float(os.getenv("MIN_MARGIN", "1"))
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "5"))
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL_SECONDS", "15"))
# MEXC futures has NO "Min3" interval (only Min1, Min5, Min15, Min30, Min60, Hour4, Hour8, Day1, Week1, Month1).
# Asking for Min3 returns a parameter error for every symbol, so nothing was ever scanned. The bot therefore
# downloads 1-minute candles and builds the 3-minute candles itself (epoch-aligned, same as TradingView).
KLINE_INTERVAL = "Min1"
SCAN_CANDLE_SECONDS = 180
SCAN_CANDLE_COUNT = 240          # number of 3m candles kept per symbol (=720 1m candles requested)
CANDLE_SETTLE_SECONDS = int(os.getenv("CANDLE_SETTLE_SECONDS", "8"))   # wait a little after the close before trusting it

# ---- Watchlist: the scanner ONLY watches these coins (max WATCH_MAX). Editable from the dashboard (Watchlist tab);
# the saved list lives in the database. WATCHLIST / SIGNAL_TIMEFRAME are only the first-start defaults.
WATCH_MAX = int(os.getenv("WATCH_MAX", "50"))
DEFAULT_WATCHLIST = os.getenv("WATCHLIST", "BTC_USDT,ETH_USDT,SOL_USDT")
# timeframe key -> (candle seconds, label). Min3 is built from 1m candles (MEXC has no 3m); the others are native.
SIGNAL_TFS = {"Min1": (60, "1m"), "Min3": (180, "3m"), "Min5": (300, "5m"), "Min15": (900, "15m"), "Min30": (1800, "30m"),
              "Min60": (3600, "1h"), "Hour4": (14400, "4h"), "Day1": (86400, "1d"), "Week1": (604800, "1w"), "Month1": (2592000, "1M")}
DEFAULT_TIMEFRAME = os.getenv("SIGNAL_TIMEFRAME", "Min1")
if DEFAULT_TIMEFRAME not in SIGNAL_TFS:
    DEFAULT_TIMEFRAME = "Min1"
# Legacy trading-style definitions are retained only for database migration compatibility.
# Active strategy: pure confirmed 5m EMA2/4 cross entry -> 15m primary / 30m fallback opposite-cross exit; 1m and 1h are monitor-only.
# The 1m chart is monitoring/display only; Wyckoff is warning-only.
TRADE_STYLES = {"scalp": ("Scalp", "Min15", "Min5", "Min1"),
                "intraday": ("Intraday", "Min60", "Min15", "Min1"),
                "swing": ("Swing", "Hour4", "Min60", "Min1")}
# Legacy style cascade retained for migration only; style_cascade() below returns the fixed active hierarchy.
STYLE_CASCADE = {"scalp": ("Min15", "Min5"),
                 "intraday": ("Min60", "Min15", "Min5"),
                 "swing": ("Hour4", "Min60", "Min15")}
def style_cascade():
    # One authoritative cascade for scanner, chart and dashboard.
    return ("Min60", "Min5", "Min15")
def style_main_tf():
    return "Min60"
# Wyckoff mode: "trend" = trade only WITH the Wyckoff trend (Markup / Markdown) of every timeframe, the main timeframe decides;
# Spring / Upthrust are not an entry there. "reversal" = the Reversal Sniper only (Spring / Upthrust / breakout+retest entries).
# "both" (default) = Trend entries AND the Reversal Sniper: the bot follows the trend and is also ready to catch a Spring / Upthrust.
WYCKOFF_MODES = ("both", "trend", "reversal")
WYCKOFF_EVENT_WINDOW = int(os.getenv("WYCKOFF_EVENT_WINDOW", "8"))
WYCKOFF_ARM_MINUTES = int(os.getenv("WYCKOFF_ARM_MINUTES", "45"))
WYCKOFF_MAX_EVENT_ATR = float(os.getenv("WYCKOFF_MAX_EVENT_ATR", "1.0"))
WYCKOFF_VOLUME_MULT = float(os.getenv("WYCKOFF_VOLUME_MULT", "1.0"))
ALLOW_BREAKOUT_SETUP = os.getenv("ALLOW_BREAKOUT_SETUP", "true").strip().lower() not in ("0", "false", "no", "off")
# Breakout/retest strictness (all in setup-timeframe ATR units): the breakout candle must CLOSE at least BREAKOUT_MIN_CLOSE_ATR beyond
# the level, a retest must come within BREAKOUT_RETEST_BUF_ATR of it and close back on the right side, the ARMED setup expires after
# BREAKOUT_ARM_CANDLES setup candles, and at entry the live price must be at least BREAKOUT_ENTRY_BUF_ATR beyond the broken level.
BREAKOUT_MIN_CLOSE_ATR = float(os.getenv("BREAKOUT_MIN_CLOSE_ATR", "0.05"))
BREAKOUT_RETEST_BUF_ATR = float(os.getenv("BREAKOUT_RETEST_BUF_ATR", "0.10"))
BREAKOUT_ENTRY_BUF_ATR = float(os.getenv("BREAKOUT_ENTRY_BUF_ATR", "0.05"))
BREAKOUT_ARM_CANDLES = int(os.getenv("BREAKOUT_ARM_CANDLES", "8"))
_BREAKOUT_EVENTS = ("breakout_retest", "breakdown_retest")
FALLBACK_VOLUME_MULT = float(os.getenv("WYCKOFF_FALLBACK_VOLUME_MULT", "1.2"))
DEFAULT_WYCKOFF_MODE = os.getenv("WYCKOFF_MODE", "both").strip().lower()
if DEFAULT_WYCKOFF_MODE not in WYCKOFF_MODES:
    DEFAULT_WYCKOFF_MODE = "both"
MAIN_TREND_VETO = os.getenv("MAIN_TREND_VETO", "true").strip().lower() not in ("0", "false", "no", "off")
# 1h EMA2/4 is context-only; it never gates a 5m entry.
MACRO_BIAS_TF = "Min60"  # display/monitor context only
MACRO_TF_CHOICES, SETUP_TF_CHOICES, EXIT_TF_CHOICES = ("Min15", "Min60", "Hour4"), ("Min5", "Min15"), ("Min5", "Min15")
if MACRO_BIAS_TF not in MACRO_TF_CHOICES:
    MACRO_BIAS_TF = "Min15"
# Fixed 5m entry timeframe; Wyckoff structure is advisory only and does not gate entries.
SETUP_TF = os.getenv("SETUP_TF", "Min5")
if SETUP_TF not in ("Min5", "Min15"):
    SETUP_TF = "Min5"
# Fixed primary/fallback exit monitors. First confirmed opposite cross on 15m or 30m closes the position.
EXIT_TF = "Min15"  # primary TP cross
EXIT_5M_CROSS = False  # LOCKED OFF: 5m is entry-only; exits are 15m primary / 30m fallback.
EXIT_FALLBACK_TF = "Min30"  # fallback TP cross when 15m has not crossed
MAIN_TREND_TF = os.getenv("MAIN_TREND_TF", "Min60")
if MAIN_TREND_TF not in SIGNAL_TFS:
    MAIN_TREND_TF = "Min60"
# EMA100 break trigger (default ON): the EMA fast/slow cross on the 1m chart only ARMS the signal; the trade opens on the first
# closed 1m candle that closes beyond the 1m EMA100 in the trade direction (above for BUY, below for SELL).
# An armed signal expires after BREAK_MAX_WAIT_CANDLES 1m candles, or is replaced when the opposite cross appears.
BREAK_TF = "Min1"
BREAK_EMA = 100
BREAK_MAX_WAIT_CANDLES = int(os.getenv("EMA100_BREAK_WAIT", "15") or 15)
DEFAULT_EMA100_BREAK = os.getenv("EMA100_BREAK", "0").strip().lower() not in ("0", "false", "no", "off")
DEFAULT_TRADE_STYLE = os.getenv("TRADE_STYLE", "intraday").strip().lower()
if DEFAULT_TRADE_STYLE not in TRADE_STYLES:
    DEFAULT_TRADE_STYLE = "intraday"
# Active entries: pure confirmed 5m EMA2/4 cross. No 1m/3m/1h market-direction entry filters.
LOCK_STRATEGY_TF = os.getenv("LOCK_STRATEGY_TF", "1").strip().lower() not in ("0", "false", "no", "off")
LOCKED_TF, LOCKED_ST_TF = "Min5", "Min5"  # LOCKED_ST_TF retained for legacy DB compatibility; unused
LOCK_ENTRY_TF = False   # trigger timeframe follows the trading style chosen in the dashboard (or can be set manually)
REMOVED_FILTER_FLAGS = ("trend_filter", "chop_filter", "volume_filter", "sr_filter", "btc_filter")
REMOVED_FILTER_KEYS = set(REMOVED_FILTER_FLAGS) | {"trend_timeframe", "trend_ema", "min_ema_gap_pct", "adx_period", "adx_min",
    "volume_mult", "volume_lookback", "sr_mode", "sr_source", "sr_near_atr", "btc_timeframe"}
if LOCK_ENTRY_TF:
    DEFAULT_TIMEFRAME = LOCKED_TF
CURRENT_TF = {"label": SIGNAL_TFS[DEFAULT_TIMEFRAME][1]}
# Snapshot of the strategy settings used by the scan that is running right now (refreshed at the start of every scan).
CURRENT_STRAT = {"fast": 2, "slow": 4, "exit_mode": "reverse", "tp_rr": 0.9, "tp_multiplier": 1.0, "sys_source": "gainers"}
# ---- Scanner mode (changeable in the dashboard > Settings):
#   "favorites" = scan only your favorites (max WATCH_MAX)   |   "system" = scan EVERY MEXC USDT futures contract,
#   including coins that are listed on MEXC later (the contract list is re-read from MEXC all the time).
SCAN_MODES = ("favorites", "system")
DEFAULT_SCAN_MODE = os.getenv("SCAN_MODE", "favorites").strip().lower()
if DEFAULT_SCAN_MODE not in SCAN_MODES:
    DEFAULT_SCAN_MODE = "favorites"
# SYSTEM SCANNER MODE scans only the TOP SYSTEM_TOP_N coins of the ranking chosen in Settings (not every contract):
#   gainers = top 24h gainers | losers = top 24h losers | turnover = highest 24h turnover | new = newest listings
SYS_SOURCES = {"gainers": "Top gainers", "losers": "Top losers", "turnover": "Highest turnover", "new": "New listings"}
SYSTEM_TOP_N = min(500, max(1, int(os.getenv("SYSTEM_TOP_N", "500"))))
DEFAULT_SYS_SOURCE = os.getenv("SYSTEM_SOURCE", "gainers").strip().lower()
if DEFAULT_SYS_SOURCE not in SYS_SOURCES:
    DEFAULT_SYS_SOURCE = "gainers"
# ---- Strategy settings (changeable in Settings; env values are only the first-start defaults)
#   EMA crossover: fast EMA crossing the slow EMA.   Exit logic: "reverse" = opposite crossover closes (and reverses),
#   "tp" = fixed take profit at risk:reward 1:TP_RR measured from the stop-loss distance (opposite cross is NOT an exit),
#   "both" = whichever comes first: the TP target OR the opposite crossover (which can also reverse the position).
EMA_FAST_MIN, EMA_SLOW_MAX = 2, 100
def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default
DEFAULT_EMA_FAST = _env_int("EMA_FAST", 2)
DEFAULT_EMA_SLOW = _env_int("EMA_SLOW", 4)
if not (EMA_FAST_MIN <= DEFAULT_EMA_FAST < DEFAULT_EMA_SLOW <= EMA_SLOW_MAX):
    DEFAULT_EMA_FAST, DEFAULT_EMA_SLOW = 2, 4
EXIT_MODES = ("reverse", "tp", "both", "tp_lock")
#   "tp_lock" = legacy TP-lock mode retained for compatibility. The persistent
#   per-symbol direction lock now applies to every exit mode: after a side closes,
#   that same side cannot re-enter until a confirmed opposite 5m cross while flat.
def _has_tp(mode):
    # Fixed exchange-side price TP is always active; exit_mode only controls EMA/cross behavior.
    return True
def _ignores_opposite_cross(mode): return mode in ("tp", "tp_lock")
DEFAULT_EXIT_MODE = os.getenv("EXIT_MODE", "reverse").strip().lower()   # cross-only: 15m primary / 30m fallback; no fixed TP target
if DEFAULT_EXIT_MODE not in EXIT_MODES:
    DEFAULT_EXIT_MODE = "reverse"
TP_RR_OPTIONS = (0.9, 1.5, 1.8, 2.0, 3.0)          # the two presets shown in Settings: TP at 1:0.9 or 1:1.8 (reward : risk)
try:
    DEFAULT_TP_RR = float(os.getenv("TP_RR", "1.5"))
except ValueError:
    DEFAULT_TP_RR = 0.9
if not (0.1 <= DEFAULT_TP_RR <= 10):
    DEFAULT_TP_RR = 0.9
TP_FALLBACK_RISK_PCT = 2.0          # risk distance used for the TP target when STOP_LOSS_PCT = 0 (SL disabled)
SYSTEM_KLINE_BUDGET = int(os.getenv("SYSTEM_KLINE_BUDGET_PER_SCAN", "80"))   # candle requests per scan in system mode
FETCH_WORKERS = max(1, int(os.getenv("FETCH_WORKERS", "4")))                 # parallel candle downloads (still rate-gated)
CONTRACTS_TTL = 600             # contract list (logos, new listings) is refreshed every 10 minutes
SYMBOL_RE = re.compile(r"^[\w]{1,30}_USDT$")
_cache_tf = None
# MEXC futures REST allows ~20 requests / 2 s per IP (shared on free hosting), so candles are cached per
# 3-minute candle, fetched at most every KLINE_MIN_INTERVAL_MS, and at most KLINE_BUDGET_PER_SCAN per scan.
KLINE_MIN_INTERVAL = float(os.getenv("KLINE_MIN_INTERVAL_MS", "200")) / 1000
KLINE_BUDGET = int(os.getenv("KLINE_BUDGET_PER_SCAN", "25"))
RATE_LIMIT_COOLDOWN = float(os.getenv("RATE_LIMIT_COOLDOWN_SECONDS", "30"))
BAD_SYMBOL_TTL = 3600           # symbols MEXC refuses klines for (code 600) are skipped for 1 hour
HTF_CACHE_TTL = 300             # higher-timeframe candles change slowly; cache 5 minutes
# S&R anti-wall looks at ONE timeframe only: the next higher one (entry 1m -> wall check on 5m, entry 5m -> 15m).
SR_FILTER_TF = {"Min1": "Min5", "Min3": "Min5", "Min5": "Min15", "Min15": "Min30", "Min30": "Min60",
                "Min60": "Hour4", "Hour4": "Day1", "Day1": "Week1", "Week1": "Month1"}
DEFAULT_ST_MAP = {"Min1":"Min3", "Min3":"Min5", "Min5":"Min15", "Min15":"Min60", "Min30":"Min60", "Min60":"Hour4", "Hour4":"Day1", "Day1":"Week1", "Week1":"Month1"}
ST_ATR_PERIOD = 10
ST_MULTIPLIER = 3.0

# Stop loss = % of ENTRY PRICE move against the position (not % of margin).
# At 20x, 2% price move = 40% of margin. 0 disables. Take profit = opposite EMA 5/10 crossover.
STOP_LOSS_PCT = float(os.getenv("STOP_LOSS_PCT", "2"))
# ATR-based risk (1m/3m/5m entries): SL = SL_ATR_MULT x closed 5m ATR(14), clamped between SL_MIN_PCT and STOP_LOSS_PCT (and always
# inside the liquidation distance). TP = SL distance x TP ratio (1:0.9 / 1:1.8) x TP multiplier, so the Settings ratio really works.
# SL_MODE=pct restores the old behaviour (fixed STOP_LOSS_PCT, TP = 5m ATR x multiplier).
# SL_MODE=atr (default) and SL_MODE=pct are the active risk modes. "structure" remains a legacy accepted value,
# but the active process_signal path uses five_minute_levels() for it (ATR behaviour); structure_trade_levels() is not wired into live entries.
SL_MODE = os.getenv("SL_MODE", "atr").strip().lower()
if SL_MODE not in ("structure", "atr", "pct"):
    SL_MODE = "atr"
def _envf(name, default):
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default
SL_ATR_MULT = min(10.0, max(0.1, _envf("SL_ATR_MULT", 1.2)))
SL_MIN_PCT = max(0.05, _envf("SL_MIN_PCT", 0.5))
STRUCT_SL_BUFFER_ATR = max(0.0, _envf("STRUCT_SL_BUFFER_ATR", 0.25))   # extra room beyond the wick, in structure-TF ATR
STRUCT_SL_MAX_PCT = max(0.2, _envf("STRUCT_SL_MAX_PCT", 4.0))          # skip the trade when the structure SL is farther than this
MIN_RR = max(0.0, _envf("MIN_RR", 2.0))                                # skip the trade when range target / SL distance is below this
# Correlation guard: max bot positions on the SAME side at once (alts move with BTC, so 5 shorts = one big bet). 0 = off.
try:
    MAX_SAME_SIDE = max(0, int(os.getenv("MAX_SAME_SIDE", "3")))
except ValueError:
    MAX_SAME_SIDE = 3
# Fee charged on notional at open AND at close. 0.0004 = 0.04%. Set to your real MEXC taker rate.
TAKER_FEE_RATE = float(os.getenv("TAKER_FEE_RATE", "0.0004"))
# Simplified liquidation: position is liquidated at 1/leverage - MAINT_MARGIN_RATE adverse move (leverage = the position's own).
MAINT_MARGIN_RATE = float(os.getenv("MAINT_MARGIN_RATE", "0.005"))

# ---- Signal filters (all apply to ENTRIES only; the opposite cross always closes an open position) ----
def env_bool(name, default):
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")

TF_SECONDS = {"Min5": 300, "Min15": 900, "Min30": 1800, "Min60": 3600, "Hour4": 14400}
# 1) Trend: LONG only if price > EMA(TREND_EMA_PERIOD) on TREND_TIMEFRAME, SHORT only if price < it.
TREND_FILTER = env_bool("TREND_FILTER", "false")
TREND_TIMEFRAME = os.getenv("TREND_TIMEFRAME", "Min60")          # Min60 = 1 hour (also Min15/Min5/Min30/Hour4)
TREND_EMA_PERIOD = int(os.getenv("TREND_EMA_PERIOD", "50"))
# 2) Chop: skip if EMA5/EMA10 gap is too small (% of price) or ADX is below ADX_MIN.
CHOP_FILTER = env_bool("CHOP_FILTER", "false")
MIN_EMA_GAP_PCT = float(os.getenv("MIN_EMA_GAP_PCT", "0.05"))
ADX_PERIOD = int(os.getenv("ADX_PERIOD", "14"))
ADX_MIN = float(os.getenv("ADX_MIN", "20"))
# 3) Volume: cross candle volume must exceed VOLUME_MULT x the average of the previous VOLUME_LOOKBACK candles.
VOLUME_FILTER = env_bool("VOLUME_FILTER", "false")
VOLUME_LOOKBACK = int(os.getenv("VOLUME_LOOKBACK", "20"))
VOLUME_MULT = float(os.getenv("VOLUME_MULT", "1.0"))
# 4) Trailing stop (changeable in Settings): once a trade is TRAIL_ACTIVATE_PCT in profit (price move), a stop follows the
#    best price at TRAIL_DISTANCE_PCT behind it and only ever moves in the trade's favour.
def _env_float(name, default):
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default
TRAILING_STOP = env_bool("TRAILING_STOP", "false")
TRAIL_ACTIVATE_PCT = _env_float("TRAIL_ACTIVATE_PCT", 1.0)
TRAIL_DISTANCE_PCT = _env_float("TRAIL_DISTANCE_PCT", 1.0)
# 5) BTC market direction filter (mandatory gate for every new entry, see "BTC market direction filter" below).
#    BTC_USDT is read on CONFIRMED candles of BTC_FILTER_TIMEFRAME (default 15m): Supertrend (same ATR period / multiplier
#    as the Supertrend filter) AND EMA BTC_EMA_FAST / BTC_EMA_SLOW must agree -> BULLISH / BEARISH, otherwise NEUTRAL.
BTC_SYMBOL = "BTC_USDT"
BTC_TFS = ("Min1", "Min3", "Min5", "Min15", "Min30", "Min60", "Hour4")
DEFAULT_BTC_FILTER = False
DEFAULT_BTC_TF = os.getenv("BTC_FILTER_TIMEFRAME", "Min15")
if DEFAULT_BTC_TF not in BTC_TFS:
    DEFAULT_BTC_TF = "Min15"
BTC_EMA_FAST = _env_int("BTC_EMA_FAST", 9)
BTC_EMA_SLOW = _env_int("BTC_EMA_SLOW", 21)
if not (2 <= BTC_EMA_FAST < BTC_EMA_SLOW <= 200):
    BTC_EMA_FAST, BTC_EMA_SLOW = 9, 21
BTC_MIN_CANDLES = 60                                                   # closed candles needed for a stable Supertrend / EMA
BTC_STALE_GRACE = _env_float("BTC_STALE_GRACE_SECONDS", 90.0)          # extra time MEXC may be late with a newly closed BTC candle
BTC_RETRY_SECONDS = 10.0                                               # minimum gap between two BTC candle requests
if TREND_TIMEFRAME not in TF_SECONDS:
    logging.warning("Unknown TREND_TIMEFRAME %r, falling back to Min60", TREND_TIMEFRAME)
    TREND_TIMEFRAME = "Min60"

# Optional protection. If DASHBOARD_PASSWORD is set, the whole app needs HTTP Basic auth.
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
# /api/reset is disabled unless ADMIN_TOKEN is set and sent as the X-Admin-Token header.
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
live_exchanges.ACCOUNT_DB_PATH = DB_PATH      # HyroTrader API pasted in Settings (encrypted) is usable by live execution
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tbes-mexc")

STARTUP_SYNC_SECONDS = max(0, int(os.getenv("LIVE_STARTUP_SYNC_SECONDS", "30")))
_STARTUP_BOOT_ID = uuid.uuid4().hex[:12]
_STARTUP_STARTED_AT = time.time()
_STARTUP_BASELINED = set()
_STARTUP_EXCHANGE_READY = not live_exchanges.REQUESTED

# ---- SL WATCHDOG (live): every real position on the exchange must carry a stop-loss. If one has none, the watchdog
# attaches one; if it cannot (price already past the stop, or repeated failures) it closes the position at market.
SL_WATCHDOG = os.getenv("SL_WATCHDOG", "true").strip().lower() in ("1", "true", "yes", "on")
SL_WATCHDOG_INTERVAL = max(3.0, float(os.getenv("SL_WATCHDOG_INTERVAL", "10")))     # seconds between exchange checks
SL_WATCHDOG_GRACE = max(0.0, float(os.getenv("SL_WATCHDOG_GRACE", "10")))           # seconds an SL-less position is tolerated
SL_WATCHDOG_MAX_FAILS = max(1, int(os.getenv("SL_WATCHDOG_MAX_FAILS", "3")))        # failed attaches before flattening
# What to do when a position with no SL is ALREADY past the level its stop would have had (price moved against it):
#   "close"  (default) = close at market now, exactly what the missing stop would have done.
#   "rescue" = keep it, but attach an emergency stop SL_WATCHDOG_RESCUE_PCT % beyond the current mark.
SL_WATCHDOG_BEYOND = os.getenv("SL_WATCHDOG_BEYOND", "close").strip().lower()
if SL_WATCHDOG_BEYOND not in ("close", "rescue"):
    SL_WATCHDOG_BEYOND = "close"
SL_WATCHDOG_RESCUE_PCT = max(0.1, float(os.getenv("SL_WATCHDOG_RESCUE_PCT", "1.0")))
# Real exchange positions the bot does not track (opened by hand, or lost from the local DB) are ADOPTED so the normal exits
# (5m/15m/30m cross, profit lock, local SL) manage them. Without this they are never closed by the bot.
ADOPT_EXCHANGE_POSITIONS = os.getenv("ADOPT_EXCHANGE_POSITIONS", "true").strip().lower() in ("1", "true", "yes", "on")
WATCHDOG_STATE = {"enabled": SL_WATCHDOG, "last_check": None, "last_ok": None, "last_error": None,
                  "unprotected": [], "events": []}
_wd_first_seen, _wd_fails = {}, {}

# ---- 4H EMA major-trend filter: active by default; 1H remains context-only.
# 4h bullish (fast > slow) -> SELL blocked. 4h bearish (fast < slow) -> BUY blocked. No 4h data -> entry blocked.
EMA_4H_FILTER = os.getenv("EMA_4H_FILTER", "true").strip().lower() in ("1", "true", "yes", "on")
# 4h REVERSAL EXCEPTION: when the 4h meter hit an extreme (green <= TREND_REVERSAL_PCT, or >= 100-TREND_REVERSAL_PCT) within the last
# TREND_REVERSAL_LOOKBACK 4h candles and is now turning back (live meter value moved away from the extreme vs the last closed
# candle), the counter-trend entry is allowed: BUY while the closed 4h is still bearish, SELL while it is still bullish.
TREND_REVERSAL = os.getenv("TREND_REVERSAL", "true").strip().lower() in ("1", "true", "yes", "on")
TREND_REVERSAL_PCT = min(30.0, max(1.0, float(os.getenv("TREND_REVERSAL_PCT", "10"))))
TREND_REVERSAL_LOOKBACK = max(1, int(os.getenv("TREND_REVERSAL_LOOKBACK", "6")))
# 1m SMC REVERSAL EXCEPTION (second way to allow a counter-4h entry): on closed 1m candles, in this order -
#   prior move against the entry -> liquidity sweep (new swing low/high) -> CHoCH (close beyond the last lower-high/higher-low pivot)
#   and a 1m EMA fast/slow cross in the entry direction (same periods as the strategy) that is still fresh.
ONE_MIN_REVERSAL = os.getenv("ONE_MIN_REVERSAL", "true").strip().lower() in ("1", "true", "yes", "on")
ONE_MIN_REV_LOOKBACK = max(30, int(os.getenv("ONE_MIN_REV_LOOKBACK", "90")))   # 1m candles scanned for the pattern
ONE_MIN_REV_FRESH = max(1, int(os.getenv("ONE_MIN_REV_FRESH", "10")))          # the EMA cross must be at most this many 1m candles old
EMA_4H_FAST = int(os.getenv("EMA_4H_FAST", "0"))     # 0 = same fast period as the strategy EMA (default 2)
EMA_4H_SLOW = int(os.getenv("EMA_4H_SLOW", "0"))     # 0 = same slow period as the strategy EMA (default 4)
SCAN_STATE = {"last_ok": None, "last_error": None, "last_duration": None, "top_count": 0, "running": False,
              "fetched": 0, "errors": 0, "cached": 0, "rate_limited": False, "skipped_symbols": 0,
              "supertrend_timeframe": None, "supertrend_direction": "OFF", "supertrend_last_closed": None}
_scanner_lock_fh = None


# ---------------------------------------------------------------- database
@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()          # an exception skips this -> whole transaction is rolled back
    finally:
        con.close()

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def init_db():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""CREATE TABLE IF NOT EXISTS account (
            id INTEGER PRIMARY KEY CHECK(id=1), balance REAL NOT NULL,
            realized_pnl REAL NOT NULL DEFAULT 0, updated_at TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS positions (
            symbol TEXT PRIMARY KEY, side TEXT NOT NULL, qty REAL NOT NULL,
            entry REAL NOT NULL, margin REAL NOT NULL, leverage INTEGER NOT NULL,
            opened_at TEXT NOT NULL, unrealized_pnl REAL NOT NULL DEFAULT 0,
            tp_price REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, side TEXT,
            action TEXT, price REAL, qty REAL, pnl REAL DEFAULT 0,
            reason TEXT, created_at TEXT)""")
        # Add share-card fields without breaking existing SQLite databases.
        trade_cols = {r[1] for r in c.execute("PRAGMA table_info(trades)").fetchall()}
        for col, typ in (("margin", "REAL"), ("leverage", "INTEGER"), ("entry_price", "REAL"),
                         ("opened_at", "TEXT"), ("duration_seconds", "INTEGER"),
                         ("share_pnl", "REAL"), ("roi_pct", "REAL")):
            if col not in trade_cols:
                c.execute(f"ALTER TABLE trades ADD COLUMN {col} {typ}")
        c.execute("""CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, signal TEXT,
            candle_time INTEGER, ema5 REAL, ema10 REAL, volume REAL,
            created_at TEXT, UNIQUE(symbol,candle_time,signal))""")
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS armed_setups (
            symbol TEXT NOT NULL, side TEXT NOT NULL, setup_type TEXT NOT NULL,
            setup_time INTEGER NOT NULL, expires_at INTEGER NOT NULL, levels_json TEXT NOT NULL,
            PRIMARY KEY(symbol, side))""")
        c.execute("""CREATE TABLE IF NOT EXISTS limit_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL,
            margin REAL NOT NULL, leverage INTEGER NOT NULL, limit_price REAL NOT NULL, created_at TEXT NOT NULL)""")
        # One-time strategy migration: set the original factory default to EMA2/EMA6, then migrate the former factory pair to EMA2/EMA4.
        # Do not touch exit_mode or any position/reversal state.
        migrated = c.execute("SELECT value FROM settings WHERE key='wyckoff_ema26_migrated'").fetchone()
        if not migrated:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ema_fast','2')")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ema_slow','6')")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('wyckoff_ema26_migrated','1')")
        # New default migration: update only the previous factory default 2/6 to 2/4.
        # Any user-customized EMA pair is preserved.
        if not c.execute("SELECT 1 FROM settings WHERE key='ema24_default_migrated'").fetchone():
            old_fast = c.execute("SELECT value FROM settings WHERE key='ema_fast'").fetchone()
            old_slow = c.execute("SELECT value FROM settings WHERE key='ema_slow'").fetchone()
            if old_fast and old_slow and old_fast[0] == '2' and old_slow[0] == '6':
                c.execute("UPDATE settings SET value='4' WHERE key='ema_slow'")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ema24_default_migrated','1')")
        # One-time: move TP reward:risk to 1.5. Runs once, so a value chosen later in Settings is kept.
        if not c.execute("SELECT 1 FROM settings WHERE key='tp_rr_15_migrated'").fetchone():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('tp_rr','1.5')")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('tp_rr_15_migrated','1')")
        # One-time migration to cross-only exits: 15m primary / 30m fallback, no fixed TP target.
        # Convert the old factory default "tp" only; preserve other explicitly selected modes.
        if not c.execute("SELECT 1 FROM settings WHERE key='cross_only_exit_default_migrated'").fetchone():
            old_exit = c.execute("SELECT value FROM settings WHERE key='exit_mode'").fetchone()
            if old_exit and old_exit[0] == 'tp':
                c.execute("UPDATE settings SET value='reverse' WHERE key='exit_mode'")
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('cross_only_exit_default_migrated','1')")
        pos_cols = {r["name"] for r in c.execute("PRAGMA table_info(positions)").fetchall()}
        if "tp_price" not in pos_cols:
            c.execute("ALTER TABLE positions ADD COLUMN tp_price REAL")
        c.execute("INSERT OR IGNORE INTO account(id,balance,realized_pnl,updated_at) VALUES(1,?,?,?)",
                  (START_BALANCE, 0, now_iso()))
        # Migration for databases created before the filters existed.
        cols = {r["name"] for r in c.execute("PRAGMA table_info(signals)").fetchall()}
        if "status" not in cols:
            c.execute("ALTER TABLE signals ADD COLUMN status TEXT DEFAULT 'TAKEN'")
        if "note" not in cols:
            c.execute("ALTER TABLE signals ADD COLUMN note TEXT")
        pcols = {r["name"] for r in c.execute("PRAGMA table_info(positions)").fetchall()}
        if "peak" not in pcols:                                   # best price since entry (for the trailing stop)
            c.execute("ALTER TABLE positions ADD COLUMN peak REAL")
        if "live" not in pcols:                                   # 1 = a real position on MEXC
            c.execute("ALTER TABLE positions ADD COLUMN live INTEGER NOT NULL DEFAULT 0")
        if "sl_level" not in pcols:                               # stop-loss price fixed when the trade opens (ATR mode)
            c.execute("ALTER TABLE positions ADD COLUMN sl_level REAL")
        # Persist exchange execution/protection identifiers without rewriting trade history.
        for col, typ in (("exchange_entry_order_id", "TEXT"), ("exchange_sl_order_id", "TEXT"),
                         ("exchange_tp_order_id", "TEXT"), ("protection_status", "TEXT"),
                         ("protection_mode", "TEXT"), ("exchange_position_id", "TEXT")):
            if col not in pcols:
                c.execute(f"ALTER TABLE positions ADD COLUMN {col} {typ}")


# ---------------------------------------------------------------- MEXC data
_tls = threading.local()

def _session():
    s = getattr(_tls, "s", None)
    if s is None:
        s = _tls.s = requests.Session()
        s.headers.update({"User-Agent": "EEYHYDRO-PaperBot/1.0"})
    return s

class MexcError(RuntimeError):
    def __init__(self, code, message=""):
        super().__init__(f"MEXC API error {code}: {message}")
        self.code = code

class RateLimited(MexcError):
    pass

def get_json(path, params=None, timeout=12):
    r = _session().get(MEXC_BASE + path, params=params, timeout=timeout)
    if r.status_code == 429:
        raise RateLimited(429, "HTTP 429 too many requests")
    r.raise_for_status()
    payload = r.json()
    if payload.get("success") is False:
        code = payload.get("code")
        if code == 510:
            raise RateLimited(code, payload.get("message", ""))
        raise MexcError(code, payload.get("message", ""))
    return payload.get("data")

_ticker_cache = {"t": 0.0, "data": []}
_ticker_lock = threading.Lock()
# Health of the MEXC ticker feed, shown on the dashboard instead of a silent empty list.
_ticker_state = {"error": None, "error_at": 0.0, "fails": 0, "ok_at": 0.0, "next_retry": 0.0}
TICKER_STALE_MAX = float(os.getenv("TICKER_STALE_MAX_SECONDS", "120"))   # dashboard may show cached prices this long during an outage
TICKER_RETRY_BACKOFF = 3.0       # after a failure the dashboard waits this long before hitting MEXC again

class MarketDataError(RuntimeError):
    """The MEXC ticker feed could not be read. The message is safe to show to the user."""

def describe_market_error(exc):
    """Turn a requests / MEXC exception into a short, actionable message."""
    if isinstance(exc, MarketDataError):
        return str(exc)
    if isinstance(exc, RateLimited):
        return f"MEXC rate limit hit (code {exc.code}). Retrying automatically after a short cooldown."
    if isinstance(exc, MexcError):
        return f"MEXC rejected the ticker request: {exc}"
    if isinstance(exc, requests.exceptions.Timeout):
        return "MEXC did not answer in time (timeout). Network is slow or MEXC is overloaded; retrying."
    if isinstance(exc, requests.exceptions.ProxyError):
        return "Cannot reach contract.mexc.com through the proxy (the host may be blocked by the network settings)."
    if isinstance(exc, requests.exceptions.SSLError):
        return "TLS/SSL error while connecting to contract.mexc.com (check the server clock and CA certificates)."
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "Cannot reach contract.mexc.com (network, DNS or firewall problem on the server)."
    if isinstance(exc, requests.exceptions.HTTPError):
        code = getattr(getattr(exc, "response", None), "status_code", None)
        if code in (403, 451):
            return f"MEXC refused the request (HTTP {code}). The hosting IP or region is probably blocked by MEXC; try another host region."
        if code == 429:
            return "MEXC rate limit hit (HTTP 429). Retrying automatically after a short cooldown."
        if code and code >= 500:
            return f"MEXC server error (HTTP {code}). Retrying."
        return f"MEXC returned HTTP {code}."
    if isinstance(exc, ValueError):
        return "MEXC returned a response that is not valid JSON (a block page or proxy error?)."
    return f"Unexpected market data error: {type(exc).__name__}: {exc}"

def _parse_tickers(data):
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise MarketDataError("MEXC returned an empty ticker list (no market data).")
    rows = [t for t in data if isinstance(t, dict) and t.get("symbol")]
    if not rows:
        raise MarketDataError("MEXC ticker response had an unexpected format (no symbols).")
    return rows

def fetch_tickers(max_age=4.0):
    """Shared short-lived cache so dashboard polling does not multiply MEXC requests.
    Raises MarketDataError (readable message) when MEXC cannot be read: it never returns an empty list silently."""
    with _ticker_lock:
        now = time.time()
        if _ticker_cache["data"] and now - _ticker_cache["t"] < max_age:
            return _ticker_cache["data"]
        if max_age > 0 and now < _ticker_state["next_retry"] and _ticker_state["error"]:
            raise MarketDataError(_ticker_state["error"])        # recent failure: do not hammer MEXC on every poll
        try:
            rows = _parse_tickers(get_json("/api/v1/contract/ticker", timeout=8))
        except Exception as e:
            msg = describe_market_error(e)
            _ticker_state.update(error=msg, error_at=now, fails=_ticker_state["fails"] + 1,
                                 next_retry=now + (RATE_LIMIT_COOLDOWN if isinstance(e, RateLimited) else TICKER_RETRY_BACKOFF))
            if _ticker_state["fails"] in (1, 5) or _ticker_state["fails"] % 20 == 0:
                log.warning("MEXC ticker fetch failed (%d in a row): %s [%s]", _ticker_state["fails"], msg, e)
            raise MarketDataError(msg) from e
        _ticker_cache["data"] = rows
        _ticker_cache["t"] = time.time()
        if _ticker_state["fails"]:
            log.info("MEXC ticker feed recovered after %d failed attempt(s).", _ticker_state["fails"])
        _ticker_state.update(error=None, error_at=0.0, fails=0, ok_at=_ticker_cache["t"], next_retry=0.0)
        return _ticker_cache["data"]

def fetch_tickers_for_dashboard():
    """Dashboard only: (tickers, warning). During a short MEXC outage the last good prices (max TICKER_STALE_MAX old)
    are shown together with a visible warning. The scanner and order paths use fetch_tickers() and never trade on stale prices."""
    try:
        return fetch_tickers(), None
    except Exception as e:
        age = time.time() - _ticker_cache["t"]
        if _ticker_cache["data"] and age <= TICKER_STALE_MAX:
            return _ticker_cache["data"], f"Showing cached prices ({int(age)}s old). {describe_market_error(e)}"
        raise

# ---- CRYPTO-ONLY universe: MEXC lists stock / forex / commodity / index perpetuals next to the crypto ones.
# They trade on market hours, gap, and produce fake EMA crosses, so they are removed from EVERY coin list.
CRYPTO_ONLY = env_bool("CRYPTO_ONLY", "true")
NON_CRYPTO_PLATE_TOKENS = {"stock", "stocks", "tradfi", "forex", "fx", "equity", "equities", "commodity", "commodities",
                           "metal", "metals", "etf", "etfs", "traditional"}
# Only unambiguous tickers here (a few stock tickers are also real crypto tickers, e.g. META / GME / COIN / SPX).
# Add more with env NON_CRYPTO_BLOCK="TICKER1,TICKER2"; force a coin to stay with env CRYPTO_ALLOW="TICKER".
NON_CRYPTO_BASES = {
    "TSLA", "NVDA", "AAPL", "MSFT", "GOOGL", "GOOG", "AMZN", "NFLX", "MSTR", "HOOD", "PLTR", "SMCI", "AVGO", "QCOM",
    "BABA", "TSM", "ORCL", "INTC", "CRCL", "SPY", "QQQ", "IWM", "RIOT",
    "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNH", "SGD",
    "XAU", "XAG", "XPT", "XPD", "WTI", "BRENT", "USOIL", "UKOIL", "NATGAS", "COPPER",
    "US500", "US30", "US100", "NAS100", "SPX500", "GER40", "UK100", "JP225", "NDX", "DJI",
}
NON_CRYPTO_BASES |= {x.strip().upper() for x in os.getenv("NON_CRYPTO_BLOCK", "").split(",") if x.strip()}
CRYPTO_ALLOW = {x.strip().upper() for x in os.getenv("CRYPTO_ALLOW", "").split(",") if x.strip()}
_FIAT_PAIR_RE = re.compile(r"^(EUR|GBP|USD|JPY|AUD|CAD|CHF|NZD)(EUR|GBP|USD|JPY|AUD|CAD|CHF|NZD)$")

def non_crypto_reason(sym, meta=None):
    """Why `sym` is NOT a crypto perpetual (stock / forex / commodity / index), or "" when it is crypto."""
    if not CRYPTO_ONLY:
        return ""
    base = (sym[:-5] if str(sym).endswith("_USDT") else str(sym)).upper()
    if base in CRYPTO_ALLOW:
        return ""
    if base in NON_CRYPTO_BASES:
        return "blocklist"
    if _FIAT_PAIR_RE.match(base):
        return "forex pair"
    meta = meta or {}
    if meta.get("type_label") in (1, 2):
        return "MEXC label: TradFi/stock"
    for plate in meta.get("plates") or []:
        if set(re.split(r"[^a-z0-9]+", str(plate).lower())) & NON_CRYPTO_PLATE_TOKENS:
            return f"MEXC sector tag: {plate}"
    return ""

_contracts = {"t": 0.0, "retry": 0.0, "data": {}}
_contracts_lock = threading.Lock()

def fetch_contracts():
    """symbol -> {base, icon, new, created, state, ...} from MEXC /contract/detail (logos, new listings, state).
    Cached CONTRACTS_TTL seconds. Never raises: on an error the last known list (or {}) is returned."""
    now = time.time()
    if _contracts["data"] and now - _contracts["t"] < CONTRACTS_TTL:
        return _contracts["data"]
    if now < _contracts["retry"]:
        return _contracts["data"]
    with _contracts_lock:
        if _contracts["data"] and time.time() - _contracts["t"] < CONTRACTS_TTL:
            return _contracts["data"]
        try:
            raw = get_json("/api/v1/contract/detail")
            if isinstance(raw, dict):
                raw = [raw]
            out = {}
            for c in raw or []:
                sym = str(c.get("symbol") or "")
                if not sym.endswith("_USDT"):
                    continue
                out[sym] = {"base": c.get("baseCoin") or sym[:-5], "icon": c.get("baseCoinIconUrl") or "",
                            "new": bool(c.get("isNew")), "created": int(c.get("createTime") or 0),
                            "state": int(c.get("state") or 0), "name": c.get("baseCoinName") or "",
                            "type_label": c.get("typeLabel"), "plates": c.get("conceptPlate") or [],
                            "display": c.get("displayNameEn") or ""}
            if out:
                _contracts["data"] = out
                _contracts["t"] = time.time()
        except Exception as e:
            _contracts["retry"] = time.time() + 60
            log.warning("Could not refresh the MEXC contract list (logos / new listings): %s", e)
        return _contracts["data"]

_gate_lock = threading.Lock()
_gate_next = 0.0
_cooldown_until = 0.0

def rate_limit_active():
    return time.time() < _cooldown_until

def _gate():
    """Spaces kline requests at least KLINE_MIN_INTERVAL apart (all threads share it)."""
    global _gate_next
    with _gate_lock:
        now = time.time()
        slot = max(now, _gate_next)
        _gate_next = slot + KLINE_MIN_INTERVAL
    if slot > now:
        time.sleep(slot - now)

def fetch_klines(symbol, interval=None, start=None, end=None, priority=False):
    """priority=True is used for the chart a person is looking at: it skips the scanner's request queue
    (_gate) so opening a chart never waits behind a big scan. The rate-limit cooldown still applies."""
    global _cooldown_until
    if rate_limit_active():
        raise RateLimited(510, "cooling down after rate limit")
    if not priority:
        _gate()
    params = {"interval": interval or KLINE_INTERVAL}
    if start is not None:
        params["start"] = int(start)
    if end is not None:
        params["end"] = int(end)
    try:
        return get_json(f"/api/v1/contract/kline/{symbol}", params)
    except RateLimited:
        _cooldown_until = time.time() + RATE_LIMIT_COOLDOWN
        raise

_htf_cache = {}

def fetch_htf(symbol, interval):
    key = (symbol, interval)
    hit = _htf_cache.get(key)
    if hit and time.time() - hit[0] < HTF_CACHE_TTL:
        return hit[1]
    data = fetch_klines(symbol, interval)
    _htf_cache[key] = (time.time(), data)
    return data

def normalize_klines(raw):
    if not raw:
        return []
    # MEXC returns parallel arrays: time, open, close, high, low, vol, amount.
    if isinstance(raw, dict) and "time" in raw:
        keys = ["time", "open", "close", "high", "low", "vol", "amount"]
        n = min(len(raw.get(k, [])) for k in keys if k in raw)
        out = []
        for i in range(n):
            out.append({"time": int(raw["time"][i]), "open": float(raw["open"][i]),
                        "close": float(raw["close"][i]), "high": float(raw["high"][i]),
                        "low": float(raw["low"][i]), "vol": float(raw["vol"][i]),
                        "amount": float(raw.get("amount", [0]*n)[i])})
        return out
    if isinstance(raw, list):
        return [{"time": int(x.get("time", 0)), "open": float(x.get("open", 0)),
                 "close": float(x.get("close", 0)), "high": float(x.get("high", 0)),
                 "low": float(x.get("low", 0)), "vol": float(x.get("vol", 0)),
                 "amount": float(x.get("amount", 0))} for x in raw]
    return []

def aggregate_candles(candles, bucket_sec):
    """Aggregate only complete, gap-free buckets from 1m source candles.

    In particular, a 3m candle is valid only when its 1m constituents are
    timestamped at bucket, bucket+60 and bucket+120. Missing source minutes
    must never be silently treated as a confirmed 3m candle.
    """
    if bucket_sec <= 60:
        return list(candles)
    groups = {}
    for c in sorted(candles, key=lambda x: x["time"]):
        ts = int(c["time"])
        b = ts - ts % bucket_sec
        groups.setdefault(b, {})[ts] = c
    out = []
    for b, parts in sorted(groups.items()):
        expected = list(range(b, b + bucket_sec, 60))
        if bucket_sec % 60 or len(expected) != bucket_sec // 60:
            continue
        if any(ts not in parts for ts in expected):
            continue
        seq = [parts[ts] for ts in expected]
        out.append({"time": b, "open": seq[0]["open"],
                    "high": max(x["high"] for x in seq),
                    "low": min(x["low"] for x in seq),
                    "close": seq[-1]["close"],
                    "vol": sum(x["vol"] for x in seq),
                    "amount": sum(x.get("amount", 0.0) for x in seq)})
    return out

def fetch_candles(symbol, tf, count=SCAN_CANDLE_COUNT):
    """Recent candles for the signal timeframe (the last one may still be forming).
    Min3 is built from 1m candles because MEXC has no 3-minute interval; all others are native."""
    sec = SIGNAL_TFS[tf][0]
    start = int(time.time()) - (count + 2) * sec
    if tf == "Min3":
        one = normalize_klines(fetch_klines(symbol, "Min1", start=start))
        one.sort(key=lambda x: x["time"])
        return aggregate_candles(one, sec)
    raw = normalize_klines(fetch_klines(symbol, tf, start=start))
    raw.sort(key=lambda x: x["time"])
    return raw

def ema(values, period):
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    out = [sum(values[:period]) / period]
    for v in values[period:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def adx(highs, lows, closes, period=14):
    """Wilder's ADX of the last candle. Returns None if there are not enough candles."""
    n = len(closes)
    if n < period * 2 + 1:
        return None
    tr, pdm, ndm = [], [], []
    for i in range(1, n):
        up, dn = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        ndm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    atr, p, m = sum(tr[:period]), sum(pdm[:period]), sum(ndm[:period])

    def dx():
        if atr == 0:
            return 0.0
        pdi, mdi = 100 * p / atr, 100 * m / atr
        return 0.0 if (pdi + mdi) == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)

    dxs = [dx()]
    for i in range(period, len(tr)):
        atr = atr - atr / period + tr[i]
        p = p - p / period + pdm[i]
        m = m - m / period + ndm[i]
        dxs.append(dx())
    if len(dxs) < period:
        return None
    a = sum(dxs[:period]) / period
    for d in dxs[period:]:
        a = (a * (period - 1) + d) / period
    return a

def _candle_end(interval, start):
    if interval == "Month1":
        dt = datetime.fromtimestamp(start, timezone.utc)
        year, month = dt.year + (dt.month == 12), (dt.month % 12) + 1
        return calendar.timegm((year, month, 1, 0, 0, 0))
    return start + SIGNAL_TFS[interval][0]

def fetch_confirmed_htf(symbol, interval):
    """Return only fully closed HTF candles. Min3 is aggregated from closed 1m source candles."""
    if interval == "Min3":
        raw = normalize_klines(fetch_klines(symbol, "Min1"))
        raw.sort(key=lambda x: x["time"])
        candles = aggregate_candles(raw, 180)
    else:
        # Do not use the generic 5-minute HTF cache here: at a timeframe boundary it could
        # hide a newly closed candle and validate a crossover against an older direction.
        candles = normalize_klines(fetch_klines(symbol, interval))
    now = int(time.time())
    return [c for c in sorted(candles, key=lambda x: x["time"]) if _candle_end(interval, c["time"]) + CANDLE_SETTLE_SECONDS <= now]

def supertrend_series(candles, period=10, multiplier=3.0):
    """Return closed-candle Supertrend line points with direction, matching the filter's ATR logic."""
    if len(candles) < period + 2:
        return []
    trs = []
    for i, c in enumerate(candles):
        prev = candles[i-1]["close"] if i else c["close"]
        trs.append(max(c["high"]-c["low"], abs(c["high"]-prev), abs(c["low"]-prev)))
    atr = sum(trs[:period]) / period
    final_upper = final_lower = None
    direction = "UP"
    out = []
    for i in range(period, len(candles)):
        if i > period:
            atr = (atr * (period - 1) + trs[i]) / period
        mid = (candles[i]["high"] + candles[i]["low"]) / 2
        basic_upper, basic_lower = mid + multiplier * atr, mid - multiplier * atr
        final_upper = basic_upper if final_upper is None or basic_upper < final_upper or candles[i-1]["close"] > final_upper else final_upper
        final_lower = basic_lower if final_lower is None or basic_lower > final_lower or candles[i-1]["close"] < final_lower else final_lower
        if direction == "DOWN" and candles[i]["close"] > final_upper:
            direction = "UP"
        elif direction == "UP" and candles[i]["close"] < final_lower:
            direction = "DOWN"
        out.append({"time": candles[i]["time"], "value": final_lower if direction == "UP" else final_upper,
                    "direction": direction})
    return out

def supertrend_direction(candles, period=10, multiplier=3.0):
    """Calculate Supertrend direction over closed candles; returns UP, DOWN, or None."""
    if len(candles) < period + 2:
        return None
    trs = []
    for i, c in enumerate(candles):
        prev = candles[i-1]["close"] if i else c["close"]
        trs.append(max(c["high"]-c["low"], abs(c["high"]-prev), abs(c["low"]-prev)))
    atr = sum(trs[:period]) / period
    upper = lower = None
    final_upper = final_lower = None
    direction = "UP"
    for i in range(period, len(candles)):
        if i > period:
            atr = (atr * (period - 1) + trs[i]) / period
        mid = (candles[i]["high"] + candles[i]["low"]) / 2
        basic_upper, basic_lower = mid + multiplier * atr, mid - multiplier * atr
        final_upper = basic_upper if final_upper is None or basic_upper < final_upper or candles[i-1]["close"] > final_upper else final_upper
        final_lower = basic_lower if final_lower is None or basic_lower > final_lower or candles[i-1]["close"] < final_lower else final_lower
        if direction == "DOWN" and candles[i]["close"] > final_upper:
            direction = "UP"
        elif direction == "UP" and candles[i]["close"] < final_lower:
            direction = "DOWN"
    return direction

def confirmed_supertrend_direction(symbol, interval, period=10, multiplier=3.0):
    """Supertrend from FULLY CLOSED higher-timeframe candles only (never the forming candle, no repainting).
    Returns (direction UP/DOWN/None, time of the last closed candle)."""
    closed = fetch_confirmed_htf(symbol, interval)
    if not closed:
        return None, None
    return supertrend_direction(closed, period, multiplier), closed[-1]["time"]


def configured_supertrend_tf(fs):
    mapping = dict(DEFAULT_ST_MAP)
    if fs.get("supertrend_timeframe"):
        mapping[CURRENT_TF.get("key", "")] = fs["supertrend_timeframe"]
    return mapping.get(CURRENT_TF.get("key", ""))


# ---------------------------------------------------------------- support & resistance (pivot points + swing high/low)
# ---------------------------------------------------------------- BTC market direction filter
# Every new entry (any coin, either side) must agree with the BTC_USDT direction on CONFIRMED candles of the BTC filter
# timeframe (default 15m, Settings > BTC market direction):
#   BULLISH = Supertrend UP and EMA(fast) > EMA(slow)  -> only BUY / LONG entries are allowed
#   BEARISH = Supertrend DOWN and EMA(fast) < EMA(slow) -> only SELL / SHORT entries are allowed
#   NEUTRAL = the two disagree                          -> all new entries are blocked
#   UNAVAILABLE = no data / too few candles / data too old / MEXC error -> all new entries are blocked (fail-safe)
# BTC candles are downloaded ONCE and shared by every coin: a new request is only made when a new BTC candle can exist
# (and at most every BTC_RETRY_SECONDS). The filter blocks ENTRIES only; an opposite cross still closes an open position.
BTC_STATE = {"key": None, "bias": "UNAVAILABLE", "candle": None, "valid_until": 0.0, "checked_at": None, "attempt_at": 0.0,
             "error": "waiting for the first BTC check", "supertrend": None, "ema_fast": None, "ema_slow": None, "close": None}
_btc_lock = threading.Lock()
LAST_DECISION = {"symbol": None, "signal": None, "at": None, "allowed": None, "code": None, "reason": "",
                 "btc_bias": None, "supertrend": None, "supertrend_tf": None, "ema": None}
_EVAL_CTX = {}          # filled by evaluate_filters for the signal that is being evaluated right now (scanner thread only)

def btc_direction(closed, atr_period=10, multiplier=3.0):
    """BTC bias from CONFIRMED candles (sorted, oldest first). Returns (bias, detail)."""
    if len(closed) < BTC_MIN_CANDLES:
        return "UNAVAILABLE", {"why": f"only {len(closed)} closed BTC candles (need {BTC_MIN_CANDLES})"}
    st = supertrend_direction(closed, atr_period, multiplier)
    closes = [c["close"] for c in closed]
    e_fast, e_slow = ema(closes, BTC_EMA_FAST), ema(closes, BTC_EMA_SLOW)
    if st is None or not e_fast or not e_slow:
        return "UNAVAILABLE", {"why": "not enough BTC candles for Supertrend / EMA"}
    f, sl = e_fast[-1], e_slow[-1]
    if st == "UP" and f > sl:
        bias = "BULLISH"
    elif st == "DOWN" and f < sl:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"
    return bias, {"supertrend": st, "ema_fast": f, "ema_slow": sl, "close": closes[-1]}

def refresh_btc_state(fs=None):
    """Keeps BTC_STATE current. Cheap no-op while the stored BTC candle is still the newest one that can exist."""
    fs = fs or get_filter_settings()
    with _btc_lock:
        S = BTC_STATE
        if not fs["btc_filter"]:
            S.update(key=None, bias="OFF", candle=None, valid_until=0.0, error=None, supertrend=None, ema_fast=None, ema_slow=None, close=None)
            return
        tf = fs["btc_timeframe"]
        sec = SIGNAL_TFS[tf][0]
        key = (tf, fs["supertrend_atr_period"], fs["supertrend_multiplier"])
        now = time.time()
        if S["key"] != key:           # timeframe / Supertrend settings changed: never reuse a result computed with other settings
            S.update(key=key, bias="UNAVAILABLE", candle=None, valid_until=0.0, checked_at=None, attempt_at=0.0,
                     error="waiting for BTC candles", supertrend=None, ema_fast=None, ema_slow=None, close=None)
        if S["candle"] is not None and now < S["candle"] + 2 * sec + CANDLE_SETTLE_SECONDS + 1:
            return                    # the next BTC candle has not closed yet: nothing new to download
        if now - S["attempt_at"] < BTC_RETRY_SECONDS:
            return                    # asked a moment ago (e.g. MEXC has not published the new candle yet)
        S["attempt_at"] = now
        try:
            closed = fetch_confirmed_htf(BTC_SYMBOL, tf)       # only fully closed candles (Min3 is built from closed 1m candles)
        except Exception as exc:
            S["error"] = f"BTC candle request failed: {exc}"[:200]
            log.warning("BTC filter: %s", S["error"])
            return
        if not closed:
            S["error"] = "MEXC returned no closed BTC candles"
            return
        last = closed[-1]["time"]
        if S["candle"] == last and S["bias"] in ("BULLISH", "BEARISH", "NEUTRAL"):
            S["checked_at"] = now_iso()                         # same candle as before; MEXC is just not ahead yet
            return
        bias, d = btc_direction(closed, fs["supertrend_atr_period"], fs["supertrend_multiplier"])
        if bias == "UNAVAILABLE":
            S.update(bias=bias, candle=None, valid_until=0.0, error=d.get("why"), checked_at=now_iso())
            return
        S.update(bias=bias, candle=last, valid_until=last + 2 * sec + CANDLE_SETTLE_SECONDS + BTC_STALE_GRACE,
                 checked_at=now_iso(), error=None, supertrend=d["supertrend"], ema_fast=d["ema_fast"],
                 ema_slow=d["ema_slow"], close=d["close"])
        log.info("BTC filter [%s]: %s (Supertrend %s, EMA%d %.2f vs EMA%d %.2f) on candle %s",
                 SIGNAL_TFS[tf][1], bias, d["supertrend"], BTC_EMA_FAST, d["ema_fast"], BTC_EMA_SLOW, d["ema_slow"], last)

def btc_snapshot():
    """Copy of BTC_STATE where an old result is downgraded to UNAVAILABLE (stale data is never trusted)."""
    with _btc_lock:
        s = dict(BTC_STATE)
    if s["bias"] in ("BULLISH", "BEARISH", "NEUTRAL") and time.time() > s["valid_until"]:
        s["bias"] = "UNAVAILABLE"
        s["error"] = "BTC data is stale (no new confirmed BTC candle)" + (f"; last error: {s['error']}" if s.get("error") else "")
    s["allows"] = {"BULLISH": "BUY", "BEARISH": "SELL"}.get(s["bias"], "NONE" if s["bias"] != "OFF" else "ALL")
    return s

def btc_gate(signal, fs):
    """-> (allowed, bias, code, text). Evaluated BEFORE any order is placed."""
    if not fs["btc_filter"]:
        return True, "OFF", "", ""
    refresh_btc_state(fs)
    s = btc_snapshot()
    label = SIGNAL_TFS[fs["btc_timeframe"]][1]
    side = "BUY" if signal == "LONG" else "SELL"
    bias = s["bias"]
    if bias not in ("BULLISH", "BEARISH", "NEUTRAL"):
        return False, "UNAVAILABLE", "BTC_UNAVAILABLE", f"BTC Data Unavailable ({label}): {s.get('error') or 'no data'}; new entries blocked"
    if bias == "NEUTRAL":
        return False, bias, "BTC_NEUTRAL", f"BTC Direction Mismatch: BTC {label} is NEUTRAL, blocks {side}"
    if (signal == "LONG") != (bias == "BULLISH"):
        return False, bias, "BTC_MISMATCH", f"BTC Direction Mismatch: BTC {label} is {bias}, blocks {side}"
    return True, bias, "", f"BTC {label} {bias} OK"

def record_decision(sym, signal, allowed, code="", reason="", btc_bias=None):
    LAST_DECISION.update(symbol=sym, signal="BUY" if signal == "LONG" else "SELL", at=now_iso(), allowed=bool(allowed),
                         code=code or "", reason=reason or "", btc_bias=btc_bias,
                         supertrend=_EVAL_CTX.get("st"), supertrend_tf=_EVAL_CTX.get("st_tf"),
                         ema=f"{CURRENT_STRAT['fast']}/{CURRENT_STRAT['slow']}")


SR_SOURCES = {"both", "pivot", "swing"}
SR_MODES = {"warn", "block", "retest"}

def atr_value(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = [max(c["high"] - c["low"], abs(c["high"] - p["close"]), abs(c["low"] - p["close"]))
           for p, c in zip(candles, candles[1:])]
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a

def pivot_levels(c):
    """Classic pivot points from ONE fully closed candle of the SAME timeframe (1m pivots from the previous 1m candle,
    1h pivots from the previous 1h candle, ...). They reset every new candle and are never mixed between timeframes."""
    h, l, cl = c["high"], c["low"], c["close"]
    p = (h + l + cl) / 3
    rng = h - l
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + rng, "S2": p - rng, "R3": h + 2 * (p - l), "S3": l - 2 * (h - p)}

def swing_levels(candles, left=5, right=5):
    """Fractal swing highs / lows on CLOSED candles only (a swing needs `right` closed candles after it, so it never repaints)."""
    highs, lows = [], []
    for i in range(left, len(candles) - right):
        h, l = candles[i]["high"], candles[i]["low"]
        if all(h > candles[j]["high"] for j in range(i - left, i)) and all(h >= candles[j]["high"] for j in range(i + 1, i + right + 1)):
            highs.append(h)
        if all(l < candles[j]["low"] for j in range(i - left, i)) and all(l <= candles[j]["low"] for j in range(i + 1, i + right + 1)):
            lows.append(l)
    return highs, lows

def sr_levels(closed, source="both"):
    """All S/R levels for the signal timeframe, built ONLY from fully closed candles: [{name, price, type}]."""
    out = []
    if closed and source in ("both", "pivot"):
        for name, v in pivot_levels(closed[-1]).items():
            out.append({"name": name, "price": v, "type": "pivot"})
    if closed and source in ("both", "swing"):
        highs, lows = swing_levels(closed)
        for v in sorted(set(highs[-4:])):
            out.append({"name": "Swing High", "price": v, "type": "swing"})
        for v in sorted(set(lows[-4:])):
            out.append({"name": "Swing Low", "price": v, "type": "swing"})
    return out

def sr_room(closed, price, source="both"):
    """One active support and one active resistance, from fully closed candles only."""
    candidates = sr_levels(closed, source)
    atr = atr_value(closed)
    above = sorted((l for l in candidates if l["price"] > price), key=lambda l: l["price"])
    below = sorted((l for l in candidates if l["price"] <= price), key=lambda l: -l["price"])
    def pack(l, sign):
        if not l:
            return None
        d = (l["price"] - price) * sign
        return {"name": l["name"], "price": l["price"], "pct": d / price * 100,
                "atr": (d / atr if atr else None), "type": l.get("type", "level")}
    resistance, support = pack(above[0] if above else None, 1), pack(below[0] if below else None, -1)
    active = ([{"name": support["name"], "price": support["price"], "type": support["type"]}] if support else [])
    if resistance:
        active.append({"name": resistance["name"], "price": resistance["price"], "type": resistance["type"]})
    return {"levels": active, "atr": atr, "resistance": resistance, "support": support}

def breakout_retest(closed, signal, price, levels, atr, lookback=12):
    """Breakout + retest on CLOSED candles. LONG: a candle closed above level L (previous close <= L), a later candle came back
    to L (low within 0.25 ATR of it) without closing below it, and price is still above L. SHORT is the mirror image.
    Returns the closest confirmed level or None."""
    if not atr or len(closed) < 4:
        return None
    n, buf, best = len(closed), 0.25 * atr, None
    for lv in levels:
        L = lv["price"]
        if (signal == "LONG" and L >= price) or (signal == "SHORT" and L <= price):
            continue
        for b in range(max(1, n - lookback), n - 1):
            if signal == "LONG":
                broke = closed[b]["close"] > L >= closed[b - 1]["close"]
                after = closed[b + 1:]
                held = all(c["close"] >= L for c in after)
                touched = any(c["low"] <= L + buf for c in after)
            else:
                broke = closed[b]["close"] < L <= closed[b - 1]["close"]
                after = closed[b + 1:]
                held = all(c["close"] <= L for c in after)
                touched = any(c["high"] >= L - buf for c in after)
            if broke and held and touched:
                if best is None or abs(price - L) < abs(price - best["price"]):
                    best = lv
                break
    return best

def sr_check(closed, signal, price, fs):
    """Support / resistance entry filter -> ('block' | 'confirm' | 'ok', note). Levels are built from the signal timeframe only.
      1. breakout + retest of a level (broken, retested, held)              -> 'confirm'  (execute)
      2. LONG right under a resistance / SHORT right above a support        -> 'block'    (do not execute)
      3. LONG right above a support  / SHORT right under a resistance       -> 'confirm'  (execute)
      4. anything else (open space)                                         -> 'ok'       (execute)
    "Right" = within sr_near_atr x ATR of the level."""
    try:
        room = sr_room(closed, price, fs["sr_source"])
        atr, res, sup = room["atr"], room["resistance"], room["support"]
        if not atr:
            return "ok", "S&R: not enough candles for ATR"
        lim = fs["sr_near_atr"]
        near = lambda x: x is not None and x["atr"] is not None and x["atr"] <= lim
        desc = lambda x: f"{x['name']} {x['price']:g} ({x['pct']:.2f}% / {x['atr']:.2f} ATR away)"
        rt = breakout_retest(closed, signal, price, room["levels"], atr)
        if rt:
            word = "breakout" if signal == "LONG" else "breakdown"
            return "confirm", f"S&R: {word} + retest of {rt['name']} {rt['price']:g} confirmed"
        if signal == "LONG":
            if near(res):
                return "block", f"S&R: LONG blocked, near resistance {desc(res)}"
            if near(sup):
                return "confirm", f"S&R: LONG near support {desc(sup)}"
            tgt = res
        else:
            if near(sup):
                return "block", f"S&R: SHORT blocked, near support {desc(sup)}"
            if near(res):
                return "confirm", f"S&R: SHORT near resistance {desc(res)}"
            tgt = sup
        if tgt:
            return "ok", f"S&R ok: {tgt['pct']:.2f}% room to {tgt['name']} {tgt['price']:g}"
        return "ok", "S&R ok: no level in the way"
    except Exception as e:
        log.warning("S&R check failed (ignored): %s", e)
        return "ok", ""

FILTER_TFS = {"Min5", "Min15", "Min30", "Min60", "Hour4"}
EMA_FILTER_MODES = ("counter", "with")
FILTER_DEFAULTS = {"trend_filter": TREND_FILTER, "trend_timeframe": TREND_TIMEFRAME, "trend_ema": TREND_EMA_PERIOD,
                   "chop_filter": CHOP_FILTER, "min_ema_gap_pct": MIN_EMA_GAP_PCT, "adx_period": ADX_PERIOD, "adx_min": ADX_MIN,
                   "volume_filter": VOLUME_FILTER, "volume_mult": VOLUME_MULT, "volume_lookback": VOLUME_LOOKBACK,
                   "supertrend_filter": False, "supertrend_atr_period": 10, "supertrend_multiplier": 3.0, "supertrend_timeframe": "", "system_top_n": SYSTEM_TOP_N,
                   "sr_filter": env_bool("SR_FILTER", "false"), "sr_mode": "warn", "sr_source": "both", "sr_near_atr": 0.3,
                   "btc_filter": False, "btc_timeframe": DEFAULT_BTC_TF,
                   "ema_filter": False, "ema_filter_period": 100,
                   "ema_filter_tf": "auto", "ema_filter_mode": "with"}

def get_filter_settings():
    with db() as c:
        rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings").fetchall()}
    out = dict(FILTER_DEFAULTS)
    for key in ("trend_filter", "chop_filter", "volume_filter", "sr_filter"):
        if key in rows: out[key] = rows[key].lower() in ("1", "true", "yes", "on")
    out["supertrend_filter"] = False
    out["btc_filter"] = False
    out["ema_filter"] = False            # EMA100 filter removed
    # Legacy trend/chop/volume/S&R/BTC/Supertrend toggles are retired.
    for key in REMOVED_FILTER_FLAGS:
        out[key] = False
    tf = rows.get("trend_timeframe", out["trend_timeframe"])
    out["trend_timeframe"] = tf if tf in FILTER_TFS else "Min60"
    out["btc_timeframe"] = rows.get("btc_timeframe", out["btc_timeframe"]) if rows.get("btc_timeframe", out["btc_timeframe"]) in BTC_TFS else DEFAULT_BTC_TF
    out["sr_mode"] = rows.get("sr_mode", out["sr_mode"]) if rows.get("sr_mode", out["sr_mode"]) in SR_MODES else "warn"
    out["sr_source"] = rows.get("sr_source", out["sr_source"]) if rows.get("sr_source", out["sr_source"]) in SR_SOURCES else "both"
    try: out["sr_near_atr"] = min(5.0, max(0.05, float(rows.get("sr_near_atr", out["sr_near_atr"]))))
    except (TypeError, ValueError): out["sr_near_atr"] = 0.3
    # Persisted scanner limit must be loaded from SQLite; otherwise the API
    # silently falls back to SYSTEM_TOP_N (500) after every save/refresh.
    try:
        scanner_n = int(rows.get("system_top_n", out["system_top_n"]))
    except (TypeError, ValueError):
        scanner_n = out["system_top_n"]
    out["system_top_n"] = min(500, max(1, scanner_n))
    for key, lo, hi in (("trend_ema", 2, 500), ("adx_period", 2, 100), ("volume_lookback", 2, 200)):
        try: v = int(rows.get(key, out[key]))
        except (TypeError, ValueError): v = out[key]
        out[key] = min(hi, max(lo, v))
    for key, lo, hi in (("min_ema_gap_pct", 0, 10), ("adx_min", 0, 100), ("volume_mult", 0.01, 20)):
        try: v = float(rows.get(key, out[key]))
        except (TypeError, ValueError): v = out[key]
        out[key] = min(hi, max(lo, v))
    out["supertrend_mapping"] = {}
    out["supertrend_timeframe"] = ""
    out["supertrend_atr_period"] = 10
    out["supertrend_multiplier"] = 3.0
    return out

def ema_4h_periods_info():
    st = get_strategy()
    fast = EMA_4H_FAST if EMA_4H_FAST > 0 else st["fast"]
    slow = EMA_4H_SLOW if EMA_4H_SLOW > 0 else st["slow"]
    if fast >= slow:                      # misconfigured override: fall back to the strategy periods
        fast, slow = st["fast"], st["slow"]
    return {"fast": fast, "slow": slow, "timeframe": "4h"}

def ema_4h_trend_from_candles(candles, fast, slow):
    """'BULLISH' (fast EMA > slow EMA), 'BEARISH' (fast < slow), 'NEUTRAL' (equal) or None when there is not enough data.
    Only fully closed 4h candles must be passed in."""
    closes = [c["close"] for c in candles]
    ef, es = ema(closes, fast), ema(closes, slow)
    if not ef or not es:
        return None
    f, sl_ = ef[-1], es[-1]
    return "BULLISH" if f > sl_ else "BEARISH" if f < sl_ else "NEUTRAL"

def detect_1m_reversal(candles, side, fast, slow, lookback=None, fresh=None):
    """SMC-style reversal on CLOSED 1m candles. LONG = sweep of a swing low, (price closes back inside the swept level within 3 candles), then a CHoCH (close above the last lower-high pivot)
    and an EMA fast-over-slow cross, both after the sweep. SHORT is the mirror image. Returns (ok, detail).
    The cross must still be fresh and still in force. (With EMA 2/4 the cross usually fires before the CHoCH close, so the
    order between those two is not enforced; both must have happened after the swing point.)"""
    lookback = lookback or ONE_MIN_REV_LOOKBACK
    fresh = fresh or ONE_MIN_REV_FRESH
    cs = candles[-(lookback + slow + 5):]
    n = len(cs)
    if n < slow + 25:
        return False, "not enough 1m candles"
    long_ = side == "LONG"
    closes = [c["close"] for c in cs]
    ef, es = ema(closes, fast), ema(closes, slow)
    if not ef or not es:
        return False, "not enough 1m candles"
    ef = [None] * (n - len(ef)) + ef
    es = [None] * (n - len(es)) + es
    sign = 1 if long_ else -1
    # extreme (swing low for LONG, swing high for SHORT) inside the window, with room left for CHoCH + cross after it
    lo = slow
    idx = range(lo, n - 3)
    ext_i = min(idx, key=lambda i: cs[i]["low"]) if long_ else max(idx, key=lambda i: cs[i]["high"])
    if ext_i - lo < 6:
        return False, "no room before the swing point"
    # liquidity sweep: the swing point takes out the extreme of the 15 candles before it
    prior = cs[max(lo, ext_i - 15):ext_i]
    if long_ and not cs[ext_i]["low"] < min(c["low"] for c in prior):
        return False, "no liquidity sweep of a swing low"
    if (not long_) and not cs[ext_i]["high"] > max(c["high"] for c in prior):
        return False, "no liquidity sweep of a swing high"
    # reclaim: within 3 candles of the sweep, price closes back inside the swept level (a real sweep, not a plain breakdown)
    swept = min(c["low"] for c in prior) if long_ else max(c["high"] for c in prior)
    after = cs[ext_i:ext_i + 4]
    if not any((c["close"] > swept) if long_ else (c["close"] < swept) for c in after):
        return False, "price did not reclaim the swept level (breakdown, not a sweep)"
    # prior move against the entry: fast EMA on the wrong side of slow at the swing point
    if ef[ext_i] is None or es[ext_i] is None or sign * (ef[ext_i] - es[ext_i]) >= 0:
        return False, "no prior move against the entry at the swing point"
    # last pivot (2 left / 2 right) before the swing point = the lower-high (LONG) / higher-low (SHORT) to break
    piv = None
    for j in range(ext_i - 3, lo + 1, -1):
        k = "high" if long_ else "low"
        v = cs[j][k]
        nb = [cs[j + d][k] for d in (-2, -1, 1, 2)]
        if (v > max(nb)) if long_ else (v < min(nb)):
            piv = v
            break
    if piv is None:
        return False, "no pivot to break (CHoCH)"
    choch = next((i for i in range(ext_i + 1, n) if (cs[i]["close"] > piv if long_ else cs[i]["close"] < piv)), None)
    if choch is None:
        return False, "no CHoCH (no close beyond the last pivot yet)"
    cross = None
    for i in range(n - 1, max(ext_i + 1, 1), -1):
        if ef[i] is None or es[i] is None or ef[i - 1] is None or es[i - 1] is None:
            continue
        if sign * (ef[i - 1] - es[i - 1]) <= 0 and sign * (ef[i] - es[i]) > 0:
            cross = i
            break
    if cross is None:
        return False, f"no 1m EMA{fast}/{slow} cross after the sweep"
    if n - 1 - cross > fresh:
        return False, f"1m EMA cross is {n - 1 - cross} candles old (> {fresh})"
    if sign * (ef[-1] - es[-1]) <= 0 or sign * (closes[-1] - es[-1]) <= 0:
        return False, "1m EMA cross is no longer in force"
    return True, f"1m {'bullish' if long_ else 'bearish'} reversal: sweep -> CHoCH -> EMA{fast}/{slow} cross ({n - 1 - cross} candles ago)"

def _one_min_reversal(sym, signal):
    if not ONE_MIN_REVERSAL:
        return False, ""
    st = get_strategy()
    try:
        cs = fetch_confirmed_htf(sym, "Min1")
    except RateLimited:
        raise
    except Exception:
        return False, ""
    try:
        return detect_1m_reversal(cs, signal, st["fast"], st["slow"])
    except (KeyError, TypeError, ValueError, IndexError):
        return False, ""                      # malformed candle data never crashes the scan; the entry simply stays blocked

def _reversal_state(sym):
    """Reversal flags from the live 4h meter, or None (feature off / data unavailable -> stay blocked). Rate limits re-raise."""
    if not TREND_REVERSAL:
        return None
    try:
        return get_trend4h(sym).get("reversal")
    except RateLimited:
        raise
    except Exception:
        return None

def ema_4h_check(sym, signal):
    """4h trend gate (EMA cross state on the last CLOSED 4h candle): no BUY while 4h is bearish, no SELL while 4h is bullish.
    Returns (allowed, note). Missing / insufficient 4h data blocks the entry (fail closed); a rate limit is re-raised so the
    scanner retries the same candle later."""
    if not EMA_4H_FILTER:
        return True, "4h EMA filter OFF"
    info = ema_4h_periods_info()
    fast, slow = info["fast"], info["slow"]
    try:
        candles = fetch_confirmed_htf(sym, "Hour4")
    except RateLimited:
        raise
    except Exception as e:
        return False, f"4h EMA{fast}/{slow} filter: 4h data unavailable ({type(e).__name__}); entry blocked"
    trend = ema_4h_trend_from_candles(candles, fast, slow)
    if trend is None:
        return False, f"4h EMA{fast}/{slow} filter: not enough closed 4h candles ({len(candles)}); entry blocked"
    if (signal == "LONG" and trend == "BEARISH") or (signal == "SHORT" and trend == "BULLISH"):
        rev = _reversal_state(sym)
        if rev and rev.get("buy" if signal == "LONG" else "sell"):
            ser = rev.get("series") or []
            return True, (f"4h EMA{fast}/{slow} still {trend} but the 4h meter turned from its extreme "
                          f"({ser[-(rev.get('lookback', 6) + 1):]}): reversal {'BUY' if signal == 'LONG' else 'SELL'} allowed")
        ok1, why1 = _one_min_reversal(sym, signal)
        if ok1:
            return True, f"4h EMA{fast}/{slow} still {trend} but {why1}: reversal {'BUY' if signal == 'LONG' else 'SELL'} allowed"
        if signal == "LONG":
            return False, f"4h EMA{fast}/{slow} is BEARISH: BUY not allowed against the 4h trend"
        return False, f"4h EMA{fast}/{slow} is BULLISH: SELL not allowed against the 4h trend"
    return True, f"4h EMA{fast}/{slow} {trend}: {'BUY' if signal == 'LONG' else 'SELL'} allowed"

def evaluate_filters(sym, signal, closed, curr5, curr10, price):
    """Entry = a confirmed closed 5m EMA cross AND the 4h EMA trend agrees (no BUY if 4h bearish, no SELL if 4h bullish).

    1m, 3m and 1h are not entry filters or synchronization gates. 4h is the only trend filter.
    Position limits, direction lock, data integrity, and SL/risk checks remain
    execution-safety controls and are not market-direction filters.
    """
    _EVAL_CTX.clear()
    fast, slow = get_strategy()["fast"], get_strategy()["slow"]
    ok4, note4 = ema_4h_check(sym, signal)
    if not ok4:
        record_decision(sym, signal, False, "EMA_4H_TREND", note4, None)
        return False, note4
    note = f"5m EMA{fast}/{slow} confirmed crossover | {note4}"
    record_decision(sym, signal, True, "", "", None)
    return True, note

_ema_cache = {}
_live_1h_cache = {}  # short TTL so the live 1h master direction stays responsive without refetching every scan

def fetch_live_1h_candles(symbol, count=120):
    now = time.time()
    hit = _live_1h_cache.get(symbol)
    if hit and now - hit[0] < 5.0:
        return hit[1]
    candles = fetch_candles(symbol, "Min60", count)
    _live_1h_cache[symbol] = (now, candles)
    return candles

def fetch_closed_candles(symbol, tf, count, as_of=None):
    """Return fully closed candles. When as_of is supplied, never include candles closing after that signal timestamp."""
    sec = SIGNAL_TFS[tf][0]
    cutoff = int(as_of) if as_of is not None else None
    key = (symbol, tf, count, cutoff)
    hit = _ema_cache.get(key)
    if hit and time.time() - hit[0] < min(120.0, max(10.0, sec / 10)):
        return hit[1]
    start = int(time.time()) - (count + 2) * sec
    if tf == "Min3":
        one = normalize_klines(fetch_klines(symbol, "Min1", start=start))
        one.sort(key=lambda x: x["time"])
        candles = aggregate_candles(one, sec)
    else:
        candles = normalize_klines(fetch_klines(symbol, tf, start=start))
        candles.sort(key=lambda x: x["time"])
    now = int(time.time()) if cutoff is None else cutoff
    out = [c for c in candles if _candle_end(tf, c["time"]) <= now]
    _ema_cache[key] = (time.time(), out)
    return out

def wyckoff_confirm(closed, signal, lookback=24, event_window=None):
    """15m Spring/Upthrust using closed candles; event volume is measured on the event candle."""
    event_window = max(4, min(12, int(event_window or WYCKOFF_EVENT_WINDOW)))
    if len(closed) < lookback + event_window:
        return False, f"Wyckoff: insufficient {tf_lbl(setup_tf())} history ({len(closed)}/{lookback + event_window})"
    base = closed[-(lookback + event_window):-event_window]
    recent = closed[-event_window:]
    support, resistance = min(c["low"] for c in base), max(c["high"] for c in base)
    atr = atr_value(base + recent, 14)
    if not atr or resistance <= support:
        return False, "Wyckoff failed: range/ATR unavailable"
    if resistance - support > 8.0 * atr:
        return False, "Wyckoff failed: base range too wide (>8 ATR)"
    volumes = [float(c.get("volume", c.get("vol", 0)) or 0) for c in base]
    base_vol = sum(volumes) / len(volumes) if volumes else 0
    if signal == "LONG":
        event = next((c for c in reversed(recent) if c["low"] < support - 0.05 * atr and c["close"] > support), None)
        label = "Spring"
        if event is None:
            return False, f"Wyckoff failed: no Spring in last {event_window} closed {tf_lbl(setup_tf())} candles"
        if event["time"] != recent[-1]["time"] and recent[-1]["close"] - support > WYCKOFF_MAX_EVENT_ATR * atr:
            return False, f"Wyckoff failed: Spring stale/price >{WYCKOFF_MAX_EVENT_ATR:g} ATR from support"
        if recent[-1]["close"] < support:
            return False, "Wyckoff failed: Spring support lost on a closed candle"
    else:
        event = next((c for c in reversed(recent) if c["high"] > resistance + 0.05 * atr and c["close"] < resistance), None)
        label = "Upthrust"
        if event is None:
            return False, f"Wyckoff failed: no Upthrust in last {event_window} closed {tf_lbl(setup_tf())} candles"
        if event["time"] != recent[-1]["time"] and resistance - recent[-1]["close"] > WYCKOFF_MAX_EVENT_ATR * atr:
            return False, f"Wyckoff failed: Upthrust stale/price >{WYCKOFF_MAX_EVENT_ATR:g} ATR from resistance"
        if recent[-1]["close"] > resistance:
            return False, "Wyckoff failed: Upthrust resistance reclaimed on a closed candle"
    event_vol = float(event.get("volume", event.get("vol", 0)) or 0)
    if base_vol <= 0 or event_vol < WYCKOFF_VOLUME_MULT * base_vol:
        return False, f"Wyckoff failed: {label} event-candle volume {event_vol:g} < {WYCKOFF_VOLUME_MULT:g}x base avg {base_vol:g}"
    return True, f"Wyckoff {label} confirmed: event volume {event_vol / base_vol:.2f}x, window {event_window} candles"


def breakout_retest_confirm(closed, signal, range_lookback=24, event_window=12):
    """15m closed-candle range breakout/breakdown followed by a successful retest."""
    if len(closed) < range_lookback + 3:
        return None
    n, best = len(closed), None
    first = max(range_lookback, n - event_window - 1)
    for b in range(first, n - 1):
        base = closed[b - range_lookback:b]
        resistance = max(c["high"] for c in base)
        support = min(c["low"] for c in base)
        atr = atr_value(base + closed[b:b + 1], 14)
        if not atr:
            continue
        after = closed[b + 1:]
        if signal == "LONG":
            level = resistance
            broke = closed[b]["close"] > level + BREAKOUT_MIN_CLOSE_ATR * atr
            held = all(c["close"] >= level for c in after)
            retests = [c for c in after if c["low"] <= level + BREAKOUT_RETEST_BUF_ATR * atr and c["close"] >= level]
            if not (broke and held and retests):
                continue
            candidate = {"event": "breakout_retest", "support": level,
                         "resistance": level + (resistance - support),
                         "extreme": min(c["low"] for c in [closed[b]] + retests), "atr": atr,
                         "event_time": int(retests[-1]["time"])}
        else:
            level = support
            broke = closed[b]["close"] < level - BREAKOUT_MIN_CLOSE_ATR * atr
            held = all(c["close"] <= level for c in after)
            retests = [c for c in after if c["high"] >= level - BREAKOUT_RETEST_BUF_ATR * atr and c["close"] <= level]
            if not (broke and held and retests):
                continue
            candidate = {"event": "breakdown_retest", "support": level - (resistance - support),
                         "resistance": level,
                         "extreme": max(c["high"] for c in [closed[b]] + retests), "atr": atr,
                         "event_time": int(retests[-1]["time"])}
        if best is None or b > best["breakout_index"]:
            candidate["breakout_index"] = b
            best = candidate
    return best


def fallback_15m_confirm(closed, signal, lookback=24):
    """Secondary labeled confluence: liquidity sweep, failed break with volume, or HH/HL / LH/LL."""
    if len(closed) < lookback + 3:
        return None
    base, recent = closed[-(lookback + 3):-3], closed[-3:]
    atr = atr_value(base + recent, 14)
    if not atr:
        return None
    hi, lo = max(c["high"] for c in base), min(c["low"] for c in base)
    avg_vol = sum(float(c.get("volume", c.get("vol", 0)) or 0) for c in base) / max(1, len(base))
    last = recent[-1]
    vol = float(last.get("volume", last.get("vol", 0)) or 0)
    if signal == "LONG":
        failed = next((c for c in reversed(recent) if c["low"] < lo and c["close"] > lo and float(c.get("volume",c.get("vol",0)) or 0) >= FALLBACK_VOLUME_MULT * avg_vol), None)
        if failed:
            return {"event":"fallback_failed_break", "support":lo, "resistance":hi, "extreme":failed["low"], "atr":atr, "event_time":int(failed["time"])}
        sweep = next((c for c in reversed(recent) if c["low"] < lo - .05 * atr and c["close"] > lo), None)
        if sweep:
            return {"event":"fallback_liquidity_sweep", "support":lo, "resistance":hi, "extreme":sweep["low"], "atr":atr, "event_time":int(sweep["time"])}
        if recent[-1]["low"] > recent[-2]["low"] and recent[-1]["high"] > recent[-2]["high"] and recent[-2]["low"] > recent[-3]["low"]:
            return {"event":"fallback_higher_low", "support":recent[-2]["low"], "resistance":hi, "extreme":recent[-2]["low"], "atr":atr}
    else:
        failed = next((c for c in reversed(recent) if c["high"] > hi and c["close"] < hi and float(c.get("volume",c.get("vol",0)) or 0) >= FALLBACK_VOLUME_MULT * avg_vol), None)
        if failed:
            return {"event":"fallback_failed_break", "support":lo, "resistance":hi, "extreme":failed["high"], "atr":atr, "event_time":int(failed["time"])}
        sweep = next((c for c in reversed(recent) if c["high"] > hi + .05 * atr and c["close"] < hi), None)
        if sweep:
            return {"event":"fallback_liquidity_sweep", "support":lo, "resistance":hi, "extreme":sweep["high"], "atr":atr, "event_time":int(sweep["time"])}
        if recent[-1]["high"] < recent[-2]["high"] and recent[-1]["low"] < recent[-2]["low"] and recent[-2]["high"] < recent[-3]["high"]:
            return {"event":"fallback_lower_high", "support":lo, "resistance":recent[-2]["high"], "extreme":recent[-2]["high"], "atr":atr}
    return None


def mtf_15m_setup_confirm(closed, signal):
    """Liquidity-only 15m gate: confirmed Spring/Upthrust or explicit liquidity sweep/failed break."""
    wy_ok, wy_note = wyckoff_confirm(closed, signal)
    if wy_ok:
        levels = wyckoff_levels(closed, signal, event_window=WYCKOFF_EVENT_WINDOW)
        # Locate the actual sweep candle, not the latest scan candle.
        event_window = max(4, min(12, int(WYCKOFF_EVENT_WINDOW)))
        base = closed[-(24 + event_window):-event_window]
        recent = closed[-event_window:]
        if base and recent:
            level = min(c["low"] for c in base) if signal == "LONG" else max(c["high"] for c in base)
            event = next((c for c in reversed(recent)
                if (c["low"] < level and c["close"] > level) if signal == "LONG"), None) if signal == "LONG" else next((c for c in reversed(recent) if c["high"] > level and c["close"] < level), None)
            if event:
                levels["event_time"] = int(event["time"])
                levels["event"] = "wyckoff_spring" if signal == "LONG" else "wyckoff_upthrust"
                return True, wy_note, levels
    fb = fallback_15m_confirm(closed, signal)
    if fb and fb.get("event") in ("fallback_liquidity_sweep", "fallback_failed_break"):
        return True, f"{tf_lbl(setup_tf())} LIQUIDITY fallback confirmed: {fb['event']}", fb
    if ALLOW_BREAKOUT_SETUP:
        bo = breakout_retest_confirm(closed, signal)
        if bo:
            return True, f"{tf_lbl(setup_tf())} {bo['event']} confirmed (trend continuation)", bo
    return False, f"{wy_note}; no fresh confirmed liquidity event (breakout-only/HH-HL setups are not eligible)", None


def _breakout_arm_expired(setup, ref_time):
    """A breakout/retest ARMED setup is only fresh for BREAKOUT_ARM_CANDLES setup-timeframe candles after its retest candle."""
    if (setup or {}).get("event") not in _BREAKOUT_EVENTS or not setup.get("event_time"):
        return False
    return int(ref_time) - int(setup["event_time"]) > BREAKOUT_ARM_CANDLES * SIGNAL_TFS[setup_tf()][0]


def _save_armed_setup(symbol, side, setup, setup_time):
    """Persist a confirmed setup until a completed setup-timeframe candle invalidates it."""
    now = int(time.time())
    event_time = int(setup.get("event_time") or setup_time)
    if event_time > now:
        return None
    if _breakout_arm_expired(setup, now):
        return None                                   # stale breakout/retest: never (re-)arm it
    # Keep the legacy DB column but do not expire a structurally valid setup by time.
    expires = 253402300799
    with db() as c:
        row = c.execute("SELECT setup_time FROM armed_setups WHERE symbol=? AND side=?", (symbol, side)).fetchone()
        if row and int(row["setup_time"]) >= event_time:
            return None
        c.execute("INSERT OR REPLACE INTO armed_setups(symbol,side,setup_type,setup_time,expires_at,levels_json) VALUES(?,?,?,?,?,?)",
                  (symbol, side, setup.get("event", "liquidity_setup"), event_time, expires, json.dumps(setup)))
    return expires


def _get_armed_setup(symbol, side):
    with db() as c:
        row = c.execute("SELECT * FROM armed_setups WHERE symbol=? AND side=?", (symbol, side)).fetchone()
        if not row:
            return None
        return {"setup": json.loads(row["levels_json"]), "setup_type": row["setup_type"],
                "setup_time": row["setup_time"], "expires_at": row["expires_at"]}


def _armed_setup_invalidated(armed, closed_candles, side):
    """Invalidate only when a completed setup-timeframe candle breaks the stored structure."""
    if not armed or not closed_candles:
        return False
    setup = armed.get("setup") or {}
    close = float(closed_candles[-1].get("close") or 0)
    if close <= 0:
        return False
    if _breakout_arm_expired(setup, closed_candles[-1].get("time") or 0):
        return True
    if side == "LONG":
        level = setup.get("support")
        return level is not None and close < float(level)
    level = setup.get("resistance")
    return level is not None and close > float(level)


def _delete_armed_setup(symbol, side):
    with db() as c:
        c.execute("DELETE FROM armed_setups WHERE symbol=? AND side=?", (symbol, side))


def hierarchical_market_check(sym, signal):
    """Balanced mode: only the 1h EMA20/EMA50 direction is checked here (closed candles).
    Entry also needs the multi-timeframe Wyckoff check of the chosen trading style.
    """
    candles = fetch_closed_candles(sym, "Min60", 120)
    closes = [c["close"] for c in candles]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    if len(closes) < 50 or not e20 or not e50:
        return False, "MTF 1h: waiting for 50+ closed candles"
    bullish = closes[-1] > e20[-1] and e20[-1] > e50[-1]
    bearish = closes[-1] < e20[-1] and e20[-1] < e50[-1]
    if signal == "LONG" and not bullish:
        return False, "MTF 1h: LONG blocked; higher-timeframe direction is not bullish"
    if signal == "SHORT" and not bearish:
        return False, "MTF 1h: SHORT blocked; higher-timeframe direction is not bearish"
    return True, f"1h {signal} bias"


def get_ema100_break():
    """Retired legacy filter. The fixed strategy enters on the confirmed 5m EMA cross."""
    return False


def live_cross(prev_rel, candles, fast, slow):
    """EMA fast/slow cross on a timeframe INCLUDING its still-forming last candle (its close = the latest price).
    Returns (rel, cross): rel is "UP"/"DOWN" (fast above/below slow now); cross is "LONG"/"SHORT" when rel just flipped
    versus prev_rel (None on the first look: no signal, only the state is stored)."""
    closes = [x["close"] for x in candles]
    ef, es = ema(closes, fast), ema(closes, slow)
    if not ef or not es or ef[-1] == es[-1]:
        return prev_rel, None
    rel = "UP" if ef[-1] > es[-1] else "DOWN"
    if prev_rel and rel != prev_rel:
        return rel, ("LONG" if rel == "UP" else "SHORT")
    return rel, None


def sync_entry_step(pending, t_close, cross, rel, sync_sec=180):
    """Pure step that syncs a 1m EMA cross entry to the higher-timeframe (3m) candle close.
    pending : None or {"signal": "LONG"|"SHORT", "cross_close": epoch close time of the 1m candle that crossed}
    t_close : epoch close time of the newest CLOSED 1m candle;  cross: "LONG"/"SHORT"/None cross on that candle;
    rel     : "UP"/"DOWN"/None, fast-vs-slow EMA side on that candle.
    A cross never enters on its own candle unless that candle also closes the 3m candle. It waits (pending) and enters only on the
    1m candle that closes the current 3m candle, and only if the cross still holds. A cross older than one 3m window expires.
    Returns (pending, fire) - fire is "LONG"/"SHORT" on the 3m boundary candle, else None."""
    if cross:
        pending = {"signal": cross, "cross_close": t_close}
    if pending:
        holds = (pending["signal"] == "LONG" and rel == "UP") or (pending["signal"] == "SHORT" and rel == "DOWN")
        if not holds:
            return None, None                              # the cross reversed before the 3m close: no entry
        if t_close % sync_sec == 0:                        # this 1m candle closes the 3m candle
            fire = pending["signal"] if pending["cross_close"] > t_close - sync_sec else None
            return None, fire
        if pending["cross_close"] <= t_close - sync_sec:   # stale (missed boundary): drop
            return None, None
    return pending, None


def ema100_break_step(pending, closed, fast, slow, sec=60, max_wait=None, cross_override=False, cross=None):
    """One closed-candle step of the cross -> EMA100-break trigger. Pure function (no I/O).
    pending: None or {"signal": "LONG"|"SHORT", "cross_time": candle start}. Returns (pending, cross, fire):
      cross = "LONG"/"SHORT" when the EMA fast/slow cross arms (or re-arms) the signal,
      fire  = "LONG"/"SHORT" when the last closed 1m candle closes beyond the 1m EMA100 while armed (the entry), else None.
    cross_override=True: the cross comes from the caller (live cross on a higher timeframe) instead of the 1m closed candles."""
    """One closed-candle step of the cross -> EMA100-break trigger. Pure function (no I/O).
    pending: None or {"signal": "LONG"|"SHORT", "cross_time": candle start}. Returns (pending, cross, fire):
      cross = "LONG"/"SHORT" when the last closed candle is a fast/slow EMA cross (arms or re-arms the signal),
      fire  = "LONG"/"SHORT" when the last closed candle closes beyond EMA100 while armed (the entry), else None."""
    max_wait = BREAK_MAX_WAIT_CANDLES if max_wait is None else max_wait
    closes = [x["close"] for x in closed]
    ef, es, e100 = ema(closes, fast), ema(closes, slow), ema(closes, BREAK_EMA)
    if not cross_override:
        cross = None
    if not cross_override and len(ef) >= 2 and len(es) >= 2:
        if ef[-2] <= es[-2] and ef[-1] > es[-1]:
            cross = "LONG"
        elif ef[-2] >= es[-2] and ef[-1] < es[-1]:
            cross = "SHORT"
    last = closed[-1]
    if cross:
        pending = {"signal": cross, "cross_time": last["time"]}
    elif pending and (last["time"] - pending["cross_time"]) > max_wait * sec:
        pending = None                                   # the break did not come in time
    fire = None
    if pending and e100:
        if (pending["signal"] == "LONG" and last["close"] > e100[-1]) or (pending["signal"] == "SHORT" and last["close"] < e100[-1]):
            fire, pending = pending["signal"], None
    return pending, cross, fire


def get_trade_style():
    """Saved trading style (dashboard wins over the TRADE_STYLE environment default): scalp | intraday | swing."""
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key='trade_style'").fetchone()
    v = (r["value"] if r else DEFAULT_TRADE_STYLE).strip().lower()
    return v if v in TRADE_STYLES else DEFAULT_TRADE_STYLE


def wyckoff_state(closed):
    """Automatic Wyckoff read of closed candles: (bias, text). bias is LONG, SHORT, MIXED or None."""
    up, why_up = wyckoff_confirm(closed, "LONG")
    dn, why_dn = wyckoff_confirm(closed, "SHORT")
    if up and dn:
        return "MIXED", f"{why_up} / {why_dn}"
    if up:
        return "LONG", why_up
    if dn:
        return "SHORT", why_dn
    return None, why_up if "need at least" in why_up or "unavailable" in why_up else "Wyckoff: no confirmed Spring/Upthrust or breakout/breakdown + retest"


def get_wyckoff_mode():
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key='wyckoff_mode'").fetchone()
    v = (r["value"] if r else DEFAULT_WYCKOFF_MODE).strip().lower()
    return v if v in WYCKOFF_MODES else DEFAULT_WYCKOFF_MODE


def swing_points(candles, k=2, window=80):
    """Confirmed swing highs / lows (k candles on each side) of the last `window` closed candles: ([(i, price)], [(i, price)])."""
    cs = candles[-window:]
    highs, lows = [], []
    for i in range(k, len(cs) - k):
        seg = cs[i - k:i + k + 1]
        if cs[i]["high"] == max(x["high"] for x in seg) and cs[i]["high"] > cs[i - 1]["high"]:
            highs.append((i, cs[i]["high"]))
        if cs[i]["low"] == min(x["low"] for x in seg) and cs[i]["low"] < cs[i - 1]["low"]:
            lows.append((i, cs[i]["low"]))
    return highs, lows


def wyckoff_trend(closed):
    """Wyckoff trend of one timeframe from closed candles (swing structure).
    Markup   (UP)   : higher swing high AND higher swing low, price still above the last swing low.
    Markdown (DOWN) : lower swing high AND lower swing low, price still below the last swing high.
    Otherwise RANGE (accumulation / distribution): never an entry. Spring / Upthrust are NOT used here.
    Returns (trend, phase, info) - trend is UP / DOWN / RANGE, or None when there are too few candles."""
    if len(closed) < 30:
        return None, "not enough candles", {}
    highs, lows = swing_points(closed)
    atr = atr_value(closed[-80:], 14)
    if len(highs) < 2 or len(lows) < 2 or not atr:
        return "RANGE", "Accumulation/Distribution", {}
    last = closed[-1]["close"]
    info = {"swing_high": highs[-1][1], "swing_low": lows[-1][1], "prev_high": highs[-2][1], "prev_low": lows[-2][1], "atr": atr}
    if highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1] and last > lows[-1][1]:
        return "UP", "Markup", info
    if highs[-1][1] < highs[-2][1] and lows[-1][1] < lows[-2][1] and last < highs[-1][1]:
        return "DOWN", "Markdown", info
    return "RANGE", "Accumulation/Distribution", info


_wyckoff_warning_state = {}
_wyckoff_candle_cache = {}


def wyckoff_mtf_warnings(sym, as_of=None):
    """Warning-only Wyckoff monitor on 5m/15m/1h. Never blocks EMA entries or changes exits."""
    warnings = []
    now_ref = int(as_of) if as_of is not None else int(time.time())
    for tf, label in (("Min5", "5m"), ("Min15", "15m"), ("Min60", "1h")):
        # Closed-candle structure cannot change until this timeframe closes. Reuse its
        # assessment between boundaries to avoid adding repeated exchange requests per scan.
        bucket = now_ref // SIGNAL_TFS[tf][0]
        cache_key = (sym, tf)
        cached = _wyckoff_candle_cache.get(cache_key)
        if cached and cached[0] == bucket:
            warnings.extend(cached[1])
            continue
        tf_warnings = []
        try:
            candles = fetch_closed_candles(sym, tf, 120, as_of=as_of)
            trend, phase, info = wyckoff_trend(candles)
            if trend == "RANGE":
                tf_warnings.append(f"{label} Wyckoff RANGE/CHOP ({phase})")
            if candles and info:
                last = float(candles[-1].get("close") or 0)
                atr = float(info.get("atr") or 0)
                # Flag proximity to the latest confirmed swing extremes; this is context only.
                if last > 0 and atr > 0:
                    high = info.get("swing_high")
                    low = info.get("swing_low")
                    if high is not None and abs(float(high) - last) <= atr * 0.35:
                        tf_warnings.append(f"{label} Wyckoff NEAR HIGH/resistance")
                    if low is not None and abs(last - float(low)) <= atr * 0.35:
                        tf_warnings.append(f"{label} Wyckoff NEAR LOW/support")
        except Exception as exc:
            tf_warnings.append(f"{label} Wyckoff warning data unavailable ({exc})")
        _wyckoff_candle_cache[cache_key] = (bucket, tf_warnings)
        warnings.extend(tf_warnings)
    return warnings


def log_wyckoff_monitor(sym, as_of=None):
    """Continuously report changed Wyckoff conditions during each symbol scan, without log spam."""
    warnings = wyckoff_mtf_warnings(sym, as_of=as_of)
    state = "; ".join(warnings) if warnings else "CLEAR"
    previous = _wyckoff_warning_state.get(sym)
    if state != previous:
        if warnings:
            log.warning("%s WYCKOFF MONITOR: %s (warning only; EMA controls direction/entry/exit)", sym, state)
        elif previous is not None:
            log.info("%s WYCKOFF MONITOR: conditions clear (5m/15m/1h)", sym)
        _wyckoff_warning_state[sym] = state
    return warnings


def mtf_trend_check(sym, signal, as_of=None, price=None):
    """Pure 5m EMA2/EMA4 cross entry permission.

    The caller has already detected the confirmed, fully closed 5m crossover.
    1m and 3m are never consulted; 1h is context/monitoring only and never
    blocks an otherwise valid 5m cross.
    """
    side = "BUY" if signal == "LONG" else "SELL"
    ema_fast, ema_slow = get_strategy()["fast"], get_strategy()["slow"]
    return True, (f"PURE 5m EMA{ema_fast}/{ema_slow} confirmed crossover: {side} entry allowed; "
                  "no 1m/3m/1h entry filter")


def entry_path(sym, signal, as_of=None, price=None):
    """The confirmed 5m EMA2/EMA4 crossover is the sole directional entry trigger."""
    ok, note = mtf_trend_check(sym, signal, as_of=as_of, price=price)
    return ("5m_cross", note) if ok else (None, note)


def mtf_wyckoff_check(sym, signal, as_of=None, price=None):
    """Compatibility wrapper: Wyckoff is warning-only and never gates EMA entries."""
    path, note = entry_path(sym, signal, as_of=as_of, price=price)
    return path is not None, note

def mtf_reversal_check(sym, signal):
    """Reversal mode (older): multi-timeframe Wyckoff Spring / Upthrust / breakout gate. Uses closed candles only.
    1. Structure TF : Wyckoff must confirm the trade direction (Spring or bullish breakout + retest for LONG,
                      Upthrust or bearish breakdown + retest for SHORT). A mixed read blocks the entry.
    2. Check TF     : fast EMA must be on the trade side of slow EMA.
    3. Trigger TF   : the EMA crossover that called this function."""
    name, struct_tf, check_tf, _trigger_tf = TRADE_STYLES[get_trade_style()]
    s_lbl, c_lbl = SIGNAL_TFS[struct_tf][1], SIGNAL_TFS[check_tf][1]
    struct = fetch_closed_candles(sym, struct_tf, 120)
    bias, why = wyckoff_state(struct)
    side = "BUY" if signal == "LONG" else "SELL"
    if bias is None:
        return False, f"{name} {s_lbl} structure blocks {side}: {why}"
    if bias == "MIXED":
        return False, f"{name} {s_lbl} structure blocks {side}: Wyckoff read is mixed (bullish and bearish)"
    if bias != signal:
        return False, f"{name} {s_lbl} structure blocks {side}: Wyckoff is {'bullish' if bias == 'LONG' else 'bearish'} ({why})"
    fast, slow = CURRENT_STRAT["fast"], CURRENT_STRAT["slow"]
    closes = [c["close"] for c in fetch_closed_candles(sym, check_tf, max(120, slow * 4))]
    ef, es = ema(closes, fast), ema(closes, slow)
    if len(closes) < slow + 2 or not ef or not es:
        return False, f"{name} {c_lbl} check: not enough confirmed {c_lbl} candles ({len(closes)})"
    ok = ef[-1] > es[-1] if signal == "LONG" else ef[-1] < es[-1]
    where = "above" if signal == "LONG" else "below"
    if not ok:
        return False, f"{name} {c_lbl} check blocks {side}: EMA{fast} is not {where} EMA{slow}"
    return True, f"{name}: {s_lbl} {why} | {c_lbl} EMA{fast} {where} EMA{slow} confirms {side}"


def wyckoff_levels(closed, signal, lookback=24, event_window=None):
    event_window = max(4, min(12, int(event_window or WYCKOFF_EVENT_WINDOW)))
    """Wyckoff range + the wick/retest extreme of the recent event on `closed` candles (same windows as wyckoff_confirm).
    Returns dict(event, support, resistance, extreme, atr) or None."""
    if len(closed) < lookback + event_window:
        return None
    base, recent = closed[-(lookback + event_window):-event_window], closed[-event_window:]
    support, resistance = min(c["low"] for c in base), max(c["high"] for c in base)
    atr = atr_value(base + recent, 14)
    if not atr or resistance <= support:
        return None
    ok, why = wyckoff_confirm(closed, signal, lookback, event_window)
    if not ok:
        return None
    if signal == "LONG":
        event_candle = next(c for c in reversed(recent)
                            if c["low"] < support - 0.05 * atr and c["close"] > support)
        event, extreme = "spring", event_candle["low"]
    else:
        event_candle = next(c for c in reversed(recent)
                            if c["high"] > resistance + 0.05 * atr and c["close"] < resistance)
        event, extreme = "upthrust", event_candle["high"]
    return {"event": event, "support": support, "resistance": resistance, "extreme": extreme, "atr": atr}


def wyckoff_sr_zones(closed, timeframe, atr_period=14, max_each=6):
    """Confirmed Wyckoff-style supply/demand zones from closed-candle swing points.
    Zones are price bands, not entry signals; pivots require right-side closed candles."""
    if len(closed) < 24:
        return {"timeframe": timeframe, "support": [], "resistance": [], "atr": None}
    atr = atr_value(closed, atr_period)
    if not atr or atr <= 0:
        return {"timeframe": timeframe, "support": [], "resistance": [], "atr": None}
    highs, lows = swing_levels(closed, left=5, right=5)
    width = max(atr * 0.20, 0.0)
    supports = sorted(set(float(x) for x in lows), reverse=True)[:max_each]
    resistances = sorted(set(float(x) for x in highs))[-max_each:]
    def pack(level, kind):
        return {"name": f"Wyckoff {kind}", "timeframe": timeframe, "price": level,
                "low": level - width, "high": level + width, "width": width,
                "type": "wyckoff_demand" if kind == "Low" else "wyckoff_supply"}
    return {"timeframe": timeframe, "support": [pack(x, "Low") for x in supports],
            "resistance": [pack(x, "High") for x in resistances], "atr": atr}

def get_wyckoff_zone_settings():
    """Single persisted source of truth for Wyckoff zone display and TP targeting."""
    defaults = {"wyckoff_1h_zones": True, "wyckoff_15m_zones": True, "wyckoff_tp_map": True, "wyckoff_tp_execution": True}
    with db() as c:
        exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone()
        rows = ({r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings WHERE key IN (?,?,?,?)", tuple(defaults)).fetchall()}
                if exists else {})
    return {k: (rows.get(k, "true").lower() in ("1", "true", "yes", "on")) for k in defaults}

def combined_wyckoff_zones(symbol):
    """Independent closed-candle 1H major and 15M entry zones."""
    out = {}
    for tf, label in (("Min60", "1h"), ("Min15", "15m")):
        candles = fetch_closed_candles(symbol, tf, 160)
        out[label] = wyckoff_sr_zones(candles, label)
    return out

def wyckoff_tp_targets(zones, side, entry, limit=4):
    """Ordered, unique TP candidates beyond entry: nearer 15m zones, then 1h zones."""
    candidates = []
    for tf in ("15m", "1h"):
        z = zones.get(tf) or {}
        key = "resistance" if side == "LONG" else "support"
        for item in z.get(key, []):
            price = float(item["price"])
            if (side == "LONG" and price > entry) or (side == "SHORT" and price < entry):
                candidates.append({**item, "distance": abs(price-entry), "tp_timeframe": tf})
    candidates.sort(key=lambda x: x["distance"])
    unique = []
    for item in candidates:
        if not any(abs(item["price"]-x["price"]) <= max(item.get("width", 0), x.get("width", 0)) for x in unique):
            unique.append(item)
        if len(unique) >= limit:
            break
    return unique

def structure_trade_levels(symbol, side, entry, st=None):
    """Risk levels anchored to confirmed 15m Spring/Upthrust or breakout/retest structure."""
    # The active strategy's Wyckoff event is always detected on 15m; its wick
    # is therefore the structural risk anchor regardless of the legacy style selector.
    struct_tf = setup_tf()
    name, lbl = "TWE MTF", SIGNAL_TFS[struct_tf][1]
    sgn = 1 if side == "LONG" else -1
    try:
        candles = fetch_closed_candles(symbol, struct_tf, 120)
        armed = _get_armed_setup(symbol, side)
        setup_ok, setup_note, lv = mtf_15m_setup_confirm(candles, side)
        if setup_ok and lv:
            _save_armed_setup(symbol, side, lv, candles[-1]["time"])
            armed = _get_armed_setup(symbol, side)
        if armed:
            lv = armed["setup"]
            setup_ok = True
        if not setup_ok or not lv or entry <= 0:
            raise ValueError(f"no active ARMED {tf_lbl(setup_tf())} setup")
        expected = ("spring", "breakout_retest", "fallback_liquidity_sweep", "fallback_failed_break", "fallback_higher_low") if side == "LONG" else ("upthrust", "breakdown_retest", "fallback_liquidity_sweep", "fallback_failed_break", "fallback_lower_high")
        if lv["event"] not in expected:
            raise ValueError(f"{tf_lbl(setup_tf())} setup does not match requested side")
        atr, extreme, label = lv["atr"], lv["extreme"], f"{lbl} {lv['event']} structure"
        # TP zones are independent 15m/1h confirmed Wyckoff swing zones.
        # Only levels beyond entry are eligible; never target a zone behind the trade.
        zones = combined_wyckoff_zones(symbol)
        zone_cfg = get_wyckoff_zone_settings()
        targets = wyckoff_tp_targets(zones, side, entry, limit=4) if zone_cfg["wyckoff_tp_execution"] else []
        fallback_tp = lv["resistance"] if side == "LONG" else lv["support"]
    except Exception as exc:
        log.warning("Wyckoff levels unavailable for %s; falling back to ATR levels: %s", symbol, exc)
        lv = five_minute_levels(symbol, side, entry, st)
        if lv is not None:
            sl_fb, tp_fb = lv
            return sl_fb, tp_fb, f"ATR fallback SL/TP (Wyckoff bypassed)"
        return None, None, f"{name} {lbl}: ATR levels unavailable, entry skipped"
    sl = extreme - sgn * STRUCT_SL_BUFFER_ATR * atr
    sl = min(sl, entry * (1 - SL_MIN_PCT / 100)) if side == "LONG" else max(sl, entry * (1 + SL_MIN_PCT / 100))
    risk = (entry - sl) * sgn
    if risk <= 0:
        return None, None, f"{name} {lbl}: invalid structural risk, entry skipped"
    # Select the nearest valid zone that also satisfies the configured minimum R:R.
    eligible = [z for z in targets if ((z["price"] - entry) * sgn) / risk >= MIN_RR]
    if eligible:
        chosen = eligible[0]
        tp = chosen["price"]
        target_label = f"{chosen['tp_timeframe']} Wyckoff {'High' if side == 'LONG' else 'Low'}"
    else:
        tp = fallback_tp
        target_label = f"{lbl} setup range target"
    reward = (tp - entry) * sgn
    max_pct = min(STRUCT_SL_MAX_PCT, max(1 / get_leverage() - MAINT_MARGIN_RATE, 0.0005) * 100 * 0.8)
    if risk <= 0 or risk / entry * 100 > max_pct:
        return None, None, f"{name} {lbl}: structure SL too far ({risk / entry * 100:.2f}% > {max_pct:.2f}%), entry skipped"
    if _has_tp(CURRENT_STRAT["exit_mode"]) and (reward <= 0 or reward / risk < MIN_RR):   # R:R only matters when the TP is an exit
        return None, None, f"{name} {lbl}: target too close (R:R {max(reward, 0) / risk:.2f} < {MIN_RR:g}), entry skipped"
    return sl, tp, f"SL {sl:.6g} beyond {label}, TP {tp:.6g} ({target_label}; R:R {reward / risk:.2f})"


def _evaluate_other_filters(sym, signal, closed, curr5, curr10, price, as_of=None):
    """The confirmed 5m EMA crossover is the sole market-direction entry trigger; 1h is monitor-only."""
    return mtf_wyckoff_check(sym, signal, as_of=as_of, price=price)


# ---------------------------------------------------------------- paper account
def trade_stats():
    """Win rate over CLOSED round trips (open fee + close result). A win is a round trip with net PnL > 0."""
    with db() as c:
        rows = c.execute("SELECT symbol, side, action, pnl FROM trades ORDER BY id").fetchall()
    open_fee, res = {}, []
    for r in rows:
        if r["action"] == "OPEN":
            open_fee[r["symbol"]] = float(r["pnl"] or 0)
        elif r["action"] == "CLOSE":
            res.append((r["side"], float(r["pnl"] or 0) + open_fee.pop(r["symbol"], 0.0)))
    def pack(items):
        wins = [x for x in items if x > 0]; losses = [x for x in items if x <= 0]
        n = len(items); gl = -sum(losses)
        return {"trades": n, "wins": len(wins), "losses": len(losses),
                "win_rate": round(len(wins) / n * 100, 1) if n else None,
                "avg_win": round(sum(wins) / len(wins), 4) if wins else 0.0,
                "avg_loss": round(sum(losses) / len(losses), 4) if losses else 0.0,
                "profit_factor": round(sum(wins) / gl, 2) if gl > 0 else None,
                "net": round(sum(items), 4)}
    out = pack([x for _, x in res])
    out["long"] = pack([x for s_, x in res if s_ == "LONG"])
    out["short"] = pack([x for s_, x in res if s_ == "SHORT"])
    return out

def calc_pnl(side, entry, qty, price):
    """Single source of truth for gross PnL."""
    return (price - entry) * qty * (1 if side == "LONG" else -1)

def sl_price(side, entry):
    if STOP_LOSS_PCT <= 0:
        return None
    f = STOP_LOSS_PCT / 100
    return entry * (1 - f) if side == "LONG" else entry * (1 + f)

def tp_distance_pct(st=None):
    """Take-profit distance in % of entry price = risk distance (stop loss) x reward:risk ratio."""
    risk = STOP_LOSS_PCT if STOP_LOSS_PCT > 0 else TP_FALLBACK_RISK_PCT
    return risk * (st or CURRENT_STRAT)["tp_rr"] * (st or CURRENT_STRAT).get("tp_multiplier", 1.0)

RANGE_TP_MIN_RR = max(0.0, _envf("RANGE_TP_MIN_RR", 1.0))     # a range target must pay at least this many R, otherwise the next higher timeframe is used
RANGE_LADDER_ORDER = ("Min5", "Min15", "Min60", "Hour4")
LAST_TP_LABEL = {}                                            # (symbol, side) -> text of the last chosen TP target (shown in the signal note)

def tp_ladder_tfs():
    """Target ladder that follows the active preset: from the setup TF up to the 1H range (or the macro TF when it is higher).
    Scalp / Intraday (setup 5M): 5M -> 15M -> 1H.   Swing (setup 15M, macro 4H): 15M -> 1H -> 4H."""
    sec = {k: SIGNAL_TFS[k][0] for k in RANGE_LADDER_ORDER}
    start = sec.get(setup_tf(), 300)
    end = max(sec.get(macro_tf(), 3600), 3600)
    return [k for k in RANGE_LADDER_ORDER if start <= sec[k] <= end]

def tf_range(symbol, tf, window=80):
    """High / low of the latest `window` completed candles: the same Wyckoff range that /api/wyckoff-range draws on the chart."""
    closed = fetch_closed_candles(symbol, tf, 120)
    if len(closed) < 24:
        return None
    w = closed[-window:]
    lo, hi = min(float(c["low"]) for c in w), max(float(c["high"]) for c in w)
    return (lo, hi) if hi > lo else None

def range_ladder_tp(symbol, side, entry, risk_dist):
    """First range target that is still ahead of the entry and pays >= RANGE_TP_MIN_RR.
    A rung whose range edge price has already broken (or sits too close) is skipped, so the target moves up the ladder.
    Returns (price, label) or None (caller falls back to the ATR R:R target)."""
    if risk_dist <= 0:
        return None
    sgn = 1 if side == "LONG" else -1
    for tf in tp_ladder_tfs():
        try:
            rg = tf_range(symbol, tf)
        except Exception as exc:
            log.warning("range TP: %s range unavailable for %s: %s", tf, symbol, exc)
            continue
        if not rg:
            continue
        level = rg[1] if side == "LONG" else rg[0]
        reward = (level - entry) * sgn
        if reward > 0 and reward / risk_dist >= RANGE_TP_MIN_RR:
            return level, f"{tf_lbl(tf)} range {'high' if side == 'LONG' else 'low'} {level:.6g} (R:R {reward / risk_dist:.2f})"
    return None

def five_minute_levels(symbol, side, entry, st=None):
    """(sl_level, tp_level) fixed at entry for 1m/3m/5m entries, from the closed 5m ATR(14). Returns None if ATR is unavailable.
    SL_MODE=atr : SL = ATR x SL_ATR_MULT (clamped to [SL_MIN_PCT, STOP_LOSS_PCT] and inside liquidation); TP = SL distance x tp_rr x tp_multiplier.
    SL_MODE=pct : legacy - SL stays the fixed STOP_LOSS_PCT (sl_level None), TP = ATR x tp_multiplier."""
    st = st or CURRENT_STRAT
    try:
        atr_tf = setup_tf()     # SL distance follows the preset: ATR of the setup timeframe (Scalp / Intraday 5M, Swing 15M)
        candles = fetch_confirmed_htf(symbol, atr_tf)
        atr = atr_value(candles, 14)
        if not atr or entry <= 0:
            return None
        sgn = 1 if side == "LONG" else -1
        if SL_MODE == "pct":
            return None if not _has_tp(st["exit_mode"]) else (None, entry + sgn * atr * st.get("tp_multiplier", 1.0))
        lo = entry * SL_MIN_PCT / 100
        hi = entry * (STOP_LOSS_PCT / 100 if STOP_LOSS_PCT > 0 else 0.05)
        liq_d = entry * max(1 / get_leverage() - MAINT_MARGIN_RATE, 0.0005)
        hi = min(hi, liq_d * 0.8)
        dist = min(max(atr * SL_ATR_MULT, lo), max(hi, lo * 0.5))
        sl = entry - sgn * dist
        tp = entry + sgn * dist * st["tp_rr"] * st.get("tp_multiplier", 1.0) if _has_tp(st["exit_mode"]) else None
        LAST_TP_LABEL.pop((symbol, side), None)
        if tp is not None and get_wyckoff_zone_settings()["wyckoff_tp_execution"]:
            rt = range_ladder_tp(symbol, side, entry, dist)
            if rt:
                tp = rt[0]
                LAST_TP_LABEL[(symbol, side)] = "TP " + rt[1]
        return sl, tp
    except Exception as exc:
        log.warning("5m ATR risk basis unavailable for %s: %s", symbol, exc)
        return None

def five_minute_tp_target(symbol, side, entry, st=None):
    """Legacy helper (SL_MODE=pct behaviour): TP = closed 5m ATR(14) x multiplier. Kept for tests / callers."""
    st = st or CURRENT_STRAT
    try:
        atr = atr_value(fetch_confirmed_htf(symbol, "Min5"), 14)
        if not atr or entry <= 0:
            return None
        d = atr * st.get("tp_multiplier", 1.0)
        return entry + d if side == "LONG" else entry - d
    except Exception as exc:
        log.warning("5m TP basis unavailable for %s: %s", symbol, exc)
        return None

def tp_price(side, entry, st=None):
    """Target take-profit level, or None when the exit logic is the opposite crossover only (auto reverse).
    Exit modes "tp" and "both" both have a target; they differ only in whether the opposite cross also closes."""
    st = st or CURRENT_STRAT
    if not _has_tp(st["exit_mode"]):
        return None
    f = tp_distance_pct(st) / 100
    return entry * (1 + f) if side == "LONG" else entry * (1 - f)

def get_trail_settings():
    """Saved trailing-stop settings (dashboard wins over env defaults), always valid."""
    with db() as c:
        rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings").fetchall()}
    on = rows["trailing_stop"].lower() in ("1", "true", "yes", "on") if "trailing_stop" in rows else TRAILING_STOP
    out = {"trailing_stop": on}
    for key, default in (("trail_activate_pct", TRAIL_ACTIVATE_PCT), ("trail_distance_pct", TRAIL_DISTANCE_PCT)):
        try:
            v = float(rows.get(key, default))
        except (TypeError, ValueError):
            v = default
        out[key] = min(50.0, max(0.05, v))
    # Smart profit lock is ROI-on-margin based (not raw price movement).
    out["smart_profit_lock"] = rows.get("smart_profit_lock", "true").lower() in ("1", "true", "yes", "on")
    try:
        out["profit_lock_activate_roi"] = min(50.0, max(0.1, float(rows.get("profit_lock_activate_roi", 1.0))))
        out["profit_lock_giveback_roi"] = min(20.0, max(0.1, float(rows.get("profit_lock_giveback_roi", 1.0))))
    except (TypeError, ValueError):
        out["profit_lock_activate_roi"], out["profit_lock_giveback_roi"] = 1.0, 1.0
    # Lock style: "ema" (default) = EMA-led lock in R-multiples; "roi" = legacy net-ROI lock (very tight at high leverage).
    mode = str(rows.get("profit_lock_mode", PROFIT_LOCK_MODE)).strip().lower()
    out["profit_lock_mode"] = mode if mode in ("ema", "roi") else "ema"
    try:
        out["profit_lock_activate_r"] = min(10.0, max(0.1, float(rows.get("profit_lock_activate_r", PROFIT_LOCK_ACTIVATE_R))))
    except (TypeError, ValueError):
        out["profit_lock_activate_r"] = PROFIT_LOCK_ACTIVATE_R
    return out

def trail_status(side, entry, peak, ts=None):
    """Return an explicit UI state without confusing the activation threshold with an active stop."""
    ts = ts or get_trail_settings()
    if not ts["trailing_stop"]:
        return "OFF"
    _, trail = trail_levels(side, entry, peak, ts)
    return "ACTIVE" if trail is not None else "WAITING"


def trail_levels(side, entry, peak, ts=None):
    """(arm_price, trail_stop). trail_stop is None while the trade has not yet reached the activation profit,
    or when trailing is off (arm_price is then None too). The stop sits trail_distance_pct behind the best price."""
    ts = ts or get_trail_settings()
    if not ts["trailing_stop"]:
        return None, None
    a, d = ts["trail_activate_pct"] / 100, ts["trail_distance_pct"] / 100
    peak = peak or entry
    if side == "LONG":
        arm = entry * (1 + a)
        return arm, (peak * (1 - d) if peak >= arm else None)
    arm = entry * (1 - a)
    return arm, (peak * (1 + d) if peak <= arm else None)

def _parse_leverage(raw):
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return LEVERAGE
    return min(LEVERAGE_MAX, max(1, v))

def get_leverage():
    """Leverage used for NEW positions (manual and bot). Saved in the dashboard; LEVERAGE env is the first-start default."""
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key='leverage'").fetchone()
    return _parse_leverage(r["value"]) if r else LEVERAGE

def liq_price(side, entry, lev=None):
    lev = lev or get_leverage()
    d = max(1 / lev - MAINT_MARGIN_RATE, 0.0005)
    return entry * (1 - d) if side == "LONG" else entry * (1 + d)

def get_account():
    with db() as c:
        return dict(c.execute("SELECT * FROM account WHERE id=1").fetchone())

def get_positions():
    with db() as c:
        return [dict(x) for x in c.execute("SELECT * FROM positions ORDER BY opened_at DESC").fetchall()]

def mark_to_market(prices):
    with db() as c:
        for p in c.execute("SELECT * FROM positions").fetchall():
            price = prices.get(p["symbol"])
            if price and p["entry"] > 0:
                # A position cannot lose more than its margin.
                pnl = max(calc_pnl(p["side"], p["entry"], p["qty"], price), -p["margin"])
                c.execute("UPDATE positions SET unrealized_pnl=? WHERE symbol=?", (pnl, p["symbol"]))

def _open(c, symbol, side, price, reason, margin=None, leverage=None, enforce_cap=True, tp_target=None, sl_target=None):
    """Open a paper position inside an existing transaction. Returns True if opened.
    margin / leverage default to MARGIN_PER_TRADE and the saved dashboard leverage (bot entries); manual orders pass
    their own and skip the bot's position cap (enforce_cap=False)."""
    if price <= 0:
        return False
    if c.execute("SELECT 1 FROM positions WHERE symbol=?", (symbol,)).fetchone():
        return False
    open_count = c.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"]
    if enforce_cap and open_count >= MAX_OPEN_POSITIONS:
        log.info("Position cap reached (%s/%s); skipping new entry for %s", open_count, MAX_OPEN_POSITIONS, symbol)
        return False
    if enforce_cap and MAX_SAME_SIDE > 0:
        same = c.execute("SELECT COUNT(*) AS n FROM positions WHERE side=?", (side,)).fetchone()["n"]
        if same >= MAX_SAME_SIDE:
            log.info("Same-side cap reached (%s %s/%s); skipping %s", side, same, MAX_SAME_SIDE, symbol)
            return False
    balance = float(c.execute("SELECT balance FROM account WHERE id=1").fetchone()["balance"])
    # Leave room for the opening fee so balance can never go negative.
    if leverage is None:
        r = c.execute("SELECT value FROM settings WHERE key='leverage'").fetchone()
        leverage = _parse_leverage(r["value"]) if r else LEVERAGE
    max_margin = balance / (1 + leverage * TAKER_FEE_RATE)
    margin = min(MARGIN_PER_TRADE if margin is None else margin, max_margin)
    if margin < MIN_MARGIN:
        log.warning("Available balance %.4f is below MIN_MARGIN %s; skipping %s", balance, MIN_MARGIN, symbol)
        return False
    live = 0
    if live_exchanges.REQUESTED:
        # LIVE_TRADING=true: the entry is a real order or nothing (never a silent paper fallback).
        why = live_exchanges.blocked_reason()
        if why:
            log.error("LIVE entry blocked for %s: %s", symbol, why)
            return False
        n_live = c.execute("SELECT COUNT(*) AS n FROM positions WHERE live=1").fetchone()["n"]
        if n_live >= live_exchanges.MAX_POSITIONS:
            log.info("LIVE position cap reached (%s/%s); skipping %s", n_live, live_exchanges.MAX_POSITIONS, symbol)
            return False
        leverage = min(leverage, live_exchanges.MAX_LEVERAGE)
        margin = min(margin, live_exchanges.MARGIN)
        sgn = 1 if side == "LONG" else -1
        max_dist = price * max(1 / leverage - MAINT_MARGIN_RATE, 0.0005) * 0.8
        dist = abs(price - sl_target) if sl_target is not None else price * (STOP_LOSS_PCT or 2) / 100
        sl_target = price - sgn * min(dist, max_dist)          # a real trade always carries a stop on MEXC itself
        ex_tp = None
        if _has_tp(CURRENT_STRAT["exit_mode"]):
            ex_tp = tp_target if tp_target is not None else tp_price(side, price)
        try:
            qty, price, margin = live_exchanges.open_position(symbol, side, price, margin, leverage, sl_target, ex_tp)
            live_protection = live_exchanges.protection_details(symbol)
        except live_exchanges.LiveError as e:
            log.error("LIVE OPEN FAILED %s %s: %s", side, symbol, e)
            return False
        live = 1
        notional = qty * price
    else:
        notional = margin * leverage
        qty = notional / price
    fee = notional * TAKER_FEE_RATE
    ts = now_iso()
    c.execute("UPDATE account SET balance=balance-?, realized_pnl=realized_pnl-?, updated_at=? WHERE id=1",
              (margin + fee, fee, ts))
    c.execute("""INSERT INTO positions(symbol,side,qty,entry,margin,leverage,opened_at,unrealized_pnl,peak,tp_price,sl_level,live,
                 exchange_entry_order_id,exchange_sl_order_id,exchange_tp_order_id,protection_status,protection_mode,exchange_position_id)
                 VALUES(?,?,?,?,?,?,?,0,?,?,?, ?,?,?,?,?,?,?)""", (symbol, side, qty, price, margin, leverage, ts, price, tp_target, sl_target, live,
                 (live_protection.get("exchange_entry_order_id") if live else None),
                 (live_protection.get("exchange_sl_order_id") if live else None),
                 (live_protection.get("exchange_tp_order_id") if live else None),
                 (live_protection.get("protection_status") if live else None),
                 (live_protection.get("protection_mode") if live else None),
                 (str(live_protection.get("exchange_position_id")) if live and live_protection.get("exchange_position_id") is not None else None)))
    c.execute("""INSERT INTO trades(symbol,side,action,price,qty,pnl,reason,created_at,margin,leverage,entry_price,opened_at)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
              (symbol, side, "OPEN", price, qty, -fee, f"{reason} | fee {fee:.4f}", ts,
               margin, leverage, price, ts))
    log.info(("LIVE" if live else "PAPER") + " OPEN %s %s qty=%s price=%s margin=%s fee=%.4f", side, symbol, qty, price, margin, fee)
    return True

def get_lock(symbol):
    """Persisted per-symbol direction lock: the last closed side whose re-entry is blocked, or None."""
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", ("lock:" + symbol,)).fetchone()
    return r["value"] if r and r["value"] in ("LONG", "SHORT") else None

def clear_lock(symbol):
    with db() as c:
        c.execute("DELETE FROM settings WHERE key IN (?,?)", ("lock:" + symbol, "lockts:" + symbol))

def get_lock_timestamp(symbol):
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", ("lockts:" + symbol,)).fetchone()
    return r["value"] if r else None

def _close(c, symbol, price, reason):
    """Close a paper position inside an existing transaction. Returns True if closed."""
    p = c.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
    if not p or price <= 0:
        return False
    if p["live"]:
        # Real position: the row is only removed after MEXC confirms it is flat (works even if LIVE_TRADING was turned off since).
        try:
            actual_close = live_exchanges.close_position(symbol, p["side"], price)
            if actual_close and float(actual_close) > 0:
                price = float(actual_close)
        except live_exchanges.LiveError as e:
            log.error("LIVE CLOSE FAILED %s %s: %s", p["side"], symbol, e)
            return False
    gross = max(calc_pnl(p["side"], p["entry"], p["qty"], price), -p["margin"])
    fee = p["qty"] * price * TAKER_FEE_RATE
    returned = max(p["margin"] + gross - fee, 0.0)   # never credit a negative amount
    net = returned - p["margin"]                      # realized result of this close (after close fee)
    ts = now_iso()
    c.execute("UPDATE account SET balance=balance+?, realized_pnl=realized_pnl+?, updated_at=? WHERE id=1",
              (returned, net, ts))
    # Include both entry and exit fees in the share-card P&L. The account ledger
    # continues to book the opening fee at OPEN and the closing result at CLOSE.
    opened = c.execute("SELECT * FROM trades WHERE symbol=? AND side=? AND action='OPEN' ORDER BY id DESC LIMIT 1",
                       (symbol, p["side"])).fetchone()
    entry_fee_pnl = float(opened["pnl"] or 0) if opened else 0.0
    share_pnl = net + entry_fee_pnl
    try:
        opened_dt = datetime.fromisoformat(p["opened_at"].replace("Z", "+00:00"))
        closed_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        duration_seconds = max(0, int((closed_dt - opened_dt).total_seconds()))
    except Exception:
        duration_seconds = None
    roi_pct = (share_pnl / float(p["margin"]) * 100.0) if p["margin"] else None
    c.execute("""INSERT INTO trades(symbol,side,action,price,qty,pnl,reason,created_at,margin,leverage,
                 entry_price,opened_at,duration_seconds,share_pnl,roi_pct)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (symbol, p["side"], "CLOSE", price, p["qty"], net, f"{reason} | fee {fee:.4f}", ts,
               p["margin"], p["leverage"], p["entry"], p["opened_at"], duration_seconds, share_pnl, roi_pct))
    c.execute("DELETE FROM positions WHERE symbol=?", (symbol,))
    log.info(("LIVE" if p["live"] else "PAPER") + " CLOSE %s %s net_pnl=%s price=%s", p["side"], symbol, net, price)
    # Persistent per-symbol direction lock applies to every exit mode. A side
    # that has just closed cannot re-enter until a confirmed opposite 5m cross
    # arrives while the symbol is flat.  Store it in SQLite in the same close
    # transaction so TP, SL, trailing, MTF exit and manual close all behave alike.
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", ("lock:" + symbol, p["side"]))
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", ("lockts:" + symbol, ts))
    return True

def paper_open(symbol, side, price, reason, margin=None, leverage=None, enforce_cap=True):
    with db() as c:
        return _open(c, symbol, side, price, reason, margin, leverage, enforce_cap)

def paper_close(symbol, price, reason):
    with db() as c:
        return _close(c, symbol, price, reason)

def profit_lock_check(side, entry, qty, margin, peak_price, price, activation=1.0, giveback=1.0, fee_rate=None):
    """Smart profit lock on NET ROI: (gross PnL - entry fee - exit fee) / margin, so a locked 0% really is breakeven after fees.
    Arms when the peak NET ROI reaches `activation`. Below +2% peak the lock is breakeven (0% net); from +2% on the stop trails at
    peak - max(giveback, 20% of peak) (+2->+1, +3->+2, +5->+4, +10->+8 with the default giveback of 1 point).
    Returns (hit, peak_net_roi, locked_net_roi_or_None, current_net_roi)."""
    fee_rate = TAKER_FEE_RATE if fee_rate is None else fee_rate
    if not margin or margin <= 0 or not qty or qty <= 0:
        return False, 0.0, None, 0.0
    entry_fee = qty * entry * fee_rate
    net_roi = lambda p: (calc_pnl(side, entry, qty, p) - entry_fee - qty * p * fee_rate) / margin * 100.0
    peak_roi, current_roi = net_roi(peak_price), net_roi(price)
    if peak_roi < activation:
        return False, peak_roi, None, current_roi
    gb = max(float(giveback), peak_roi * 0.20) if peak_roi >= 2.0 - 1e-9 else peak_roi   # epsilon: exact +2.00% must not fall into the breakeven branch
    locked_roi = max(0.0, peak_roi - gb)
    return current_roi <= locked_roi, peak_roi, locked_roi, current_roi

PROFIT_LOCK_MODE = os.getenv("PROFIT_LOCK_MODE", "ema").strip().lower()
PROFIT_LOCK_ACTIVATE_R = min(10.0, max(0.1, _envf("PROFIT_LOCK_ACTIVATE_R", 1.0)))

def _opened_ts(opened_at):
    try:
        return datetime.fromisoformat(str(opened_at).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        try:
            return float(opened_at)
        except (TypeError, ValueError):
            return None

def ema_profit_lock_check(side, entry, sl_level, peak_price, price, candles, slow_period, tf_sec,
                          opened_ts=None, activate_r=1.0):
    """EMA-led profit lock (pure function, closed candles only).
    Arms once the best price since entry reached +activate_r x R (R = entry-to-stop distance).
    After that it closes ONLY when the latest fully closed setup-TF candle closes on the wrong side of the slow EMA
    (LONG: close < EMA slow, SHORT: close > EMA slow) AND the live price is still on the wrong side (so a spike that armed
    the lock cannot close the trade on an old candle). Ordinary 1m/3m pullbacks above the slow EMA never close the trade.
    Returns (hit, peak_r, last_close, slow_ema). `candles` may be None/empty while the lock is not armed."""
    if sl_level is None or entry <= 0:
        return False, 0.0, None, None
    r_dist = abs(entry - sl_level)
    if r_dist <= 0:
        return False, 0.0, None, None
    sgn = 1 if side == "LONG" else -1
    peak_r = (peak_price - entry) * sgn / r_dist
    if peak_r < activate_r:
        return False, peak_r, None, None
    if not candles:
        return False, peak_r, None, None
    last = candles[-1]
    if opened_ts is not None and float(last.get("time", 0) or 0) + tf_sec <= opened_ts:
        return False, peak_r, last["close"], None      # newest closed candle closed before the trade opened
    closes = [c["close"] for c in candles]
    slow = ema(closes, slow_period)
    if len(closes) < max(8, slow_period + 2) or not slow:
        return False, peak_r, last["close"], None
    slow_now = slow[-1]
    broken = (last["close"] < slow_now and price < slow_now) if side == "LONG" else (last["close"] > slow_now and price > slow_now)
    return broken, peak_r, last["close"], slow_now

def check_risk(prices):
    """Take profit (TP and BOTH exit modes), trailing stop, stop loss and liquidation, checked every scan against the live ticker price.
    Whichever level is nearer to entry triggers first. Fill = worse of the level and the
    current price (models gaps); a loss is capped at the position's margin."""
    closed = 0
    ts_ = get_trail_settings()
    for p in get_positions():
        price = prices.get(p["symbol"])
        if not price:
            continue
        if p.get("live"):
            try:
                gone = not live_exchanges.is_open(p["symbol"], p["side"])
            except live_exchanges.LiveError as e:
                log.warning("Could not check live position %s: %s", p["symbol"], e)
                gone = False
            if gone:
                if paper_close(p["symbol"], price, "Closed on MEXC (exchange SL/TP, liquidation or manual). PnL here is an estimate"):
                    closed += 1
                continue
        side = p["side"]
        peak = p.get("peak") or p["entry"]                    # best price since entry; it only ever moves in the trade's favour
        new_peak = max(peak, price) if side == "LONG" else min(peak, price)
        if new_peak != p.get("peak"):
            with db() as c:
                c.execute("UPDATE positions SET peak=? WHERE symbol=?", (new_peak, p["symbol"]))
        tp = (p["tp_price"] if p["tp_price"] is not None else tp_price(side, p["entry"])) if _has_tp(CURRENT_STRAT["exit_mode"]) else None
        if tp is not None and ((side == "LONG" and price >= tp) or (side == "SHORT" and price <= tp)):
            # Target TP behaves like a limit order at the target: it fills AT the target (never better, so results are not flattered).
            if paper_close(p["symbol"], tp, f"TAKE PROFIT target hit (saved entry target {tp:g})"):
                closed += 1
                log.info("TAKE PROFIT %s %s entry=%s target=%s", side, p["symbol"], p["entry"], tp)
            continue
        # Smart Profit Protection (NET of entry + exit fees): arms at +activation% net ROI, protects true breakeven first,
        # then trails the peak net ROI (+2->+1, +3->+2, +5->+4, +10->+8). TP / SL / price-trailing / liquidation stay independent.
        if ts_.get("smart_profit_lock") and ts_.get("profit_lock_mode") == "ema":
            # EMA-led lock: arms at +activate_r x R, closes only on a closed setup-TF candle beyond the slow EMA.
            sl_lvl = p.get("sl_level") if p.get("sl_level") is not None else sl_price(side, p["entry"])
            try:
                tf_ = setup_tf()
                tf_sec = SIGNAL_TFS[tf_][0]
                act_r = float(ts_.get("profit_lock_activate_r", 1.0))
                r_dist = abs(p["entry"] - sl_lvl) if sl_lvl is not None else 0.0
                armed = r_dist > 0 and ((new_peak - p["entry"]) * (1 if side == "LONG" else -1)) / r_dist >= act_r
                cands = fetch_closed_candles(p["symbol"], tf_, 120) if armed else None   # fetch only once armed
                hit, peak_r, last_close, slow_now = ema_profit_lock_check(
                    side, p["entry"], sl_lvl, new_peak, price, cands, get_strategy()["slow"], tf_sec,
                    opened_ts=_opened_ts(p.get("opened_at")), activate_r=act_r)
                if hit:
                    if paper_close(p["symbol"], price,
                                   f"EMA PROFIT LOCK hit (peak +{peak_r:.2f}R, {tf_lbl(tf_)} close {last_close:g} "
                                   f"{'below' if side == 'LONG' else 'above'} EMA{get_strategy()['slow']} {slow_now:g})"):
                        closed += 1
                        log.info("EMA PROFIT LOCK %s %s peak_r=%.2f close=%s ema=%s", side, p["symbol"], peak_r, last_close, slow_now)
                    continue
            except Exception as exc:
                log.warning("EMA profit lock unavailable for %s: %s (SL/TP/liquidation still active)", p["symbol"], exc)
        elif ts_.get("smart_profit_lock") and p.get("margin"):
            hit, peak_roi, locked_roi, current_roi = profit_lock_check(
                side, p["entry"], p["qty"], float(p["margin"]), new_peak, price,
                activation=float(ts_.get("profit_lock_activate_roi", 1.0)),
                giveback=float(ts_.get("profit_lock_giveback_roi", 1.0)))
            if hit:
                if paper_close(p["symbol"], price,
                               f"SMART PROFIT LOCK hit (peak net ROI {peak_roi:.2f}%, protected net ROI {locked_roi:.2f}%, now {current_roi:.2f}%)"):
                    closed += 1
                    log.info("SMART PROFIT LOCK %s %s peak_net=%.2f locked_net=%.2f current_net=%.2f",
                             side, p["symbol"], peak_roi, locked_roi, current_roi)
                continue
        levels = []
        sl = p.get("sl_level") if p.get("sl_level") is not None else sl_price(side, p["entry"])
        if sl is not None:
            levels.append((sl, f"STOP LOSS {abs(sl - p['entry']) / p['entry'] * 100:.2f}% hit"))
        _, trail = trail_levels(side, p["entry"], new_peak, ts_)
        if trail is not None:
            levels.append((trail, f"TRAILING STOP hit ({ts_['trail_distance_pct']:g}% behind the best price)"))
        levels.append((liq_price(side, p["entry"], p["leverage"]), "LIQUIDATED (simulated)"))
        levels.sort(key=lambda x: -x[0] if side == "LONG" else x[0])   # nearest to entry first
        for level, why in levels:
            if side == "LONG" and price <= level:
                fill = min(level, price)
            elif side == "SHORT" and price >= level:
                fill = max(level, price)
            else:
                continue
            if paper_close(p["symbol"], fill, why):
                closed += 1
                log.info("%s %s %s entry=%s level=%s fill=%s", why, side, p["symbol"], p["entry"], level, fill)
            break
    return closed

def ema_timeframe_exit_confirmed(symbol, position_side, timeframe, opened_at=None):
    """Detect a confirmed opposing EMA cross on fully closed candles after this position opened.

    Exit checks deliberately bypass the short EMA cache: a newly closed 15m candle must be
    visible on the next scan, rather than waiting for a long chart-data cache TTL.
    """
    opened_ts = _opened_ts(opened_at) if opened_at else None
    seconds = SIGNAL_TFS[timeframe][0]
    age = max(0.0, time.time() - opened_ts) if opened_ts else 0.0
    count = min(2000, max(240, int(age / seconds) + 4))
    # fetch_closed_candles uses this exact key when as_of=None. Remove only this symbol/TF
    # entry so the exit monitor always sees the newest exchange-confirmed candle.
    _ema_cache.pop((symbol, timeframe, count, None), None)
    candles = fetch_closed_candles(symbol, timeframe, count)
    closes = [c["close"] for c in candles]
    fast_period, slow_period = get_strategy()["fast"], get_strategy()["slow"]
    fast_raw, slow_raw = ema(closes, fast_period), ema(closes, slow_period)
    if len(closes) < max(8, slow_period + 2) or not fast_raw or not slow_raw:
        log.debug("EMA EXIT WAIT symbol=%s tf=%s candles=%s required=%s", symbol, timeframe, len(closes), max(8, slow_period + 2))
        return False
    fast = [None] * (fast_period - 1) + fast_raw
    slow = [None] * (slow_period - 1) + slow_raw
    for i in range(1, len(candles)):
        candle_ts = float(candles[i].get("time", 0) or 0)
        candle_close_ts = candle_ts + seconds
        if opened_ts is not None and candle_close_ts <= opened_ts:
            continue
        if fast[i-1] is None or slow[i-1] is None or fast[i] is None or slow[i] is None:
            continue
        crossed_against = ((position_side == "LONG" and fast[i-1] >= slow[i-1] and fast[i] < slow[i]) or
                           (position_side == "SHORT" and fast[i-1] <= slow[i-1] and fast[i] > slow[i]))
        if crossed_against:
            log.info("EMA EXIT CROSS CONFIRMED symbol=%s side=%s tf=%s candle_open=%s candle_close=%s opened_at=%s fast_prev=%.10f slow_prev=%.10f fast=%.10f slow=%.10f",
                     symbol, position_side, timeframe, candle_ts, candle_close_ts, opened_at,
                     fast[i-1], slow[i-1], fast[i], slow[i])
            return True
    return False


def fifteen_minute_exit_confirmed(symbol, position_side, opened_at=None):
    """Compatibility wrapper for the primary 15m opposite-cross exit."""
    return ema_timeframe_exit_confirmed(symbol, position_side, "Min15", opened_at)


def one_hour_opposite_warning(symbol, position_side):
    """True when the live 1h EMA2/4 relationship opposes a position; warning only, never an exit."""
    candles = fetch_live_1h_candles(symbol, 120)  # live 1h EMA relationship, including the forming candle
    closes = [c["close"] for c in candles]
    fast_period, slow_period = get_strategy()["fast"], get_strategy()["slow"]
    fast, slow = ema(closes, fast_period), ema(closes, slow_period)
    if len(closes) < max(8, slow_period + 2) or not fast or not slow:
        return False
    return fast[-1] < slow[-1] if position_side == "LONG" else fast[-1] > slow[-1]


def manage_mtf_exits(prices):
    """1m/5m crosses never close an active position. First confirmed opposite 15m
    cross (primary) or 30m cross (fallback) closes it. 1h is warning-only. Each
    timeframe is checked independently so a temporary 15m data failure does not
    disable the 30m fallback or exchange-side risk protection."""
    for pos in get_positions():
        symbol, side = pos["symbol"], pos["side"]
        if symbol not in prices:
            continue
        opened_at = pos.get("opened_at")
        try:
            if one_hour_opposite_warning(symbol, side):
                log.warning("1h MACRO REVERSAL WARNING for %s %s: position remains open pending confirmed 15m/30m exit or risk protection", side, symbol)
        except RateLimited:
            raise
        except Exception as exc:
            log.warning("1h warning unavailable for %s (exit checks continue): %s", symbol, exc)
        exit_reason = None
        # Position is locked while open: 15m is HOLD-only. Only a confirmed
        # opposing 30m EMA cross may perform the MTF exit. Fixed price TP and SL
        # remain independent exchange-side protections.
        try:
            if ema_timeframe_exit_confirmed(symbol, side, "Min30", opened_at):
                exit_reason = "30m confirmed opposite EMA crossover (MTF exit)"
                log.warning("30M EXIT TRIGGERED symbol=%s side=%s opened_at=%s mark=%s", symbol, side, opened_at, prices[symbol])
        except RateLimited:
            raise
        except Exception as exc:
            log.warning("30m EMA exit confirmation unavailable for %s; exchange TP/SL remain active: %s", symbol, exc)
        if exit_reason:
            closed = paper_close(symbol, prices[symbol], exit_reason)
            if closed:
                log.warning("MTF TP CLOSE CONFIRMED symbol=%s side=%s reason=%s", symbol, side, exit_reason)
            else:
                log.error("MTF TP CLOSE NOT CONFIRMED symbol=%s side=%s reason=%s; position remains tracked", symbol, side, exit_reason)


def process_signal(symbol, signal, candle_time, e5, e10, volume, price, filters_ok=True, note=""):
    """Record a signal and open only when flat. Active positions stay locked:
    fixed price TP/SL or a confirmed 30m opposite EMA cross are the only exits."""
    fast, slow = CURRENT_STRAT["fast"], CURRENT_STRAT["slow"]
    tf_seconds = SIGNAL_TFS.get(CURRENT_TF.get("key", ""), (0, ""))[0]
    tp_target = sl_target = None
    if filters_ok and tf_seconds > 0 and (SL_MODE in ("atr", "structure") or (tf_seconds <= 300 and _has_tp(CURRENT_STRAT["exit_mode"]))):
        lv = five_minute_levels(symbol, signal, price)
        if lv is None:
            filters_ok, note = False, "5m ATR unavailable: waiting for enough confirmed 5m candles / ATR(14)"
        else:
            sl_target, tp_target = lv
            _lbl = LAST_TP_LABEL.get((symbol, signal))
            if _lbl:
                note = f"{note} | {_lbl}" if note else _lbl
    with db() as c:
        try:
            c.execute("""INSERT INTO signals(symbol,signal,candle_time,ema5,ema10,volume,created_at,status,note)
                         VALUES(?,?,?,?,?,?,?,'PENDING',?)""",
                      (symbol, signal, candle_time, e5, e10, volume, now_iso(), note))
        except sqlite3.IntegrityError:
            return
        sid = c.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
        def finish(status, text):
            c.execute("UPDATE signals SET status=?, note=? WHERE id=?", (status, text, sid))
        cur = c.execute("SELECT side FROM positions WHERE symbol=?", (symbol,)).fetchone()
        if cur and cur["side"] == signal:
            return finish("IGNORED", "already in a same-side position")
        if cur:
            # An open position is locked: lower-timeframe opposite crosses are
            # entry signals only and cannot close or reverse it. Fixed exchange
            # TP/SL or a confirmed 30m opposite EMA cross are the only exits.
            return finish("IGNORED", f"{cur['side']} POSITION LOCKED: waiting for price TP / SL or confirmed 30m opposite EMA cross")
        if not filters_ok:
            return finish("SKIPPED", f"entry skipped - {note}")
        if _open(c, symbol, signal, price, f"EMA {fast}/{slow} crossover confirmed at {CURRENT_TF['label']} candle close", tp_target=tp_target, sl_target=sl_target):
            finish("TAKEN", note or "entry opened")
        else:
            finish("SKIPPED", "entry not opened (position cap, same-side cap, or balance below MIN_MARGIN)")

def handle_signal(sym, signal, closed, curr5, curr10, extra_note="", block_note=""):
    last = closed[-1]
    price = last["close"]
    log.info("EMA ENTRY DECISION symbol=%s side=%s candle_timestamp=%s signal_id=%s:%s:%s startup_state=%s",
             sym, signal, int(last["time"]), sym, int(last["time"]), signal,
             "READY" if (time.time()-_STARTUP_STARTED_AT >= STARTUP_SYNC_SECONDS and _STARTUP_EXCHANGE_READY) else "BLOCKED")
    with db() as c:
        if c.execute("SELECT 1 FROM signals WHERE symbol=? AND candle_time=? AND signal=?",
                     (sym, last["time"], signal)).fetchone():
            return                       # already handled: do not refetch higher-timeframe data every scan
        cur = c.execute("SELECT side FROM positions WHERE symbol=?", (sym,)).fetchone()
    if cur and (cur["side"] == signal or _ignores_opposite_cross(CURRENT_STRAT["exit_mode"])):
        passed, note = True, ""           # process_signal will mark it IGNORED
        _EVAL_CTX.clear()
        record_decision(sym, signal, False, "POSITION_ACTIVE",
                        "Active position: no duplicate entry" if cur["side"] == signal else "TP mode: position still open")
    elif not cur and get_lock(sym):
        locked_side = get_lock(sym)
        unlocked = False
        if locked_side != signal:
            # A 5m opposite entry signal is NOT enough to unlock. Require a
            # confirmed 30m opposite EMA cross that occurred after the last close.
            try:
                unlocked = ema_timeframe_exit_confirmed(sym, locked_side, "Min30", get_lock_timestamp(sym))
            except Exception as exc:
                log.warning("30m direction-lock check unavailable for %s: %s", sym, exc)
        if not unlocked:
            wait_for = "opposite 30m EMA cross" if locked_side == signal else "confirmed 30m EMA switch"
            note = f"DIRECTION LOCK: last closed side was {locked_side}; waiting for {wait_for}"
            passed = False
            _EVAL_CTX.clear()
            record_decision(sym, signal, False, "STRICT_LOCK", note)
        else:
            clear_lock(sym)
            passed, note = evaluate_filters(sym, signal, closed, curr5, curr10, price)
    else:
        if block_note:                    # EMA cross seen, EMA100 break still pending: only closes an opposite position
            passed, note = False, block_note
            _EVAL_CTX.clear()
            record_decision(sym, signal, False, "WAIT_EMA100_BREAK", note)
        else:
            passed, note = evaluate_filters(sym, signal, closed, curr5, curr10, price)
            if extra_note and passed:
                note = f"{extra_note} | {note}"
    process_signal(sym, signal, last["time"], curr5, curr10, last["vol"], price, passed, note)
    if passed and not (cur and (cur["side"] == signal or _ignores_opposite_cross(CURRENT_STRAT["exit_mode"]))):
        with db() as c:               # the entry can still fail after the filters (position cap, same-side cap, balance, 5m ATR unavailable)
            row = c.execute("SELECT status, note FROM signals WHERE symbol=? AND candle_time=? AND signal=?",
                            (sym, last["time"], signal)).fetchone()
        if row and row["status"] != "TAKEN":
            LAST_DECISION.update(allowed=False, code="ENTRY_NOT_OPENED", reason=row["note"] or "entry not opened")


# ---------------------------------------------------------------- watchlist / settings
def normalize_symbol(raw):
    """'btc', 'BTCUSDT', 'btc/usdt', 'BTC_USDT', 'BTCUSDT.P' -> 'BTC_USDT'. Returns None if invalid."""
    t = str(raw or "").strip().upper().replace("/", "").replace("-", "").replace(" ", "")
    if t.endswith(".P"):
        t = t[:-2]
    if t.endswith("_USDT"):
        base = t[:-5]
    elif t.endswith("USDT"):
        base = t[:-4]
    else:
        base = t
    base = base.strip("_")
    if not base:
        return None
    sym = base + "_USDT"
    return sym if SYMBOL_RE.match(sym) else None

def _clean_list(items):
    out = []
    for r in items:
        sym = normalize_symbol(r)
        if sym and sym not in out:
            out.append(sym)
    return out[:WATCH_MAX]

def get_config():
    """(watchlist, timeframe). The saved dashboard setting wins over the environment defaults."""
    with db() as c:
        w = c.execute("SELECT value FROM settings WHERE key='watchlist'").fetchone()
        t = c.execute("SELECT value FROM settings WHERE key='timeframe'").fetchone()
    wl = _clean_list(w["value"].split(",") if w else DEFAULT_WATCHLIST.split(","))
    tf = t["value"] if t and t["value"] in SIGNAL_TFS else DEFAULT_TIMEFRAME  # chart display preference only
    if LOCK_ENTRY_TF:
        tf = LOCKED_TF                   # main timeframe is pinned to 3m (LOCK_ENTRY_TF=1)
    return wl, tf

def get_mode():
    """'favorites' or 'system'. The saved dashboard setting wins over the SCAN_MODE environment default."""
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key='scan_mode'").fetchone()
    m = r["value"] if r else DEFAULT_SCAN_MODE
    return m if m in SCAN_MODES else "favorites"

_tf_cache = {"t": 0.0, "v": None}
def _tf_settings():
    """Dashboard-saved macro / setup / exit timeframes (env vars are only the defaults). Cached for 2 s."""
    now = time.time()
    if _tf_cache["v"] is not None and now - _tf_cache["t"] < 2.0:
        return _tf_cache["v"]
    rows = {}
    try:
        with db() as c:
            rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings WHERE key IN ('macro_tf','setup_tf','exit_tf')").fetchall()}
    except Exception:
        rows = {}
    out = {"macro_tf": rows.get("macro_tf", MACRO_BIAS_TF), "setup_tf": rows.get("setup_tf", SETUP_TF), "exit_tf": rows.get("exit_tf", EXIT_TF)}
    if out["macro_tf"] not in MACRO_TF_CHOICES: out["macro_tf"] = MACRO_BIAS_TF
    if out["setup_tf"] not in SETUP_TF_CHOICES: out["setup_tf"] = SETUP_TF
    if out["exit_tf"] not in EXIT_TF_CHOICES: out["exit_tf"] = EXIT_TF
    _tf_cache["t"], _tf_cache["v"] = now, out
    return out
def macro_tf(): return "Min60"
def setup_tf(): return "Min5"
def exit_tf(): return "Min15"
def tf_lbl(tf): return SIGNAL_TFS[tf][1]

def get_strategy():
    """Saved strategy settings (dashboard wins over the environment defaults), always valid:
    {fast, slow, exit_mode, tp_rr, sys_source}."""
    with db() as c:
        rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings").fetchall()}
    try:
        fast, slow = int(rows.get("ema_fast", DEFAULT_EMA_FAST)), int(rows.get("ema_slow", DEFAULT_EMA_SLOW))
    except ValueError:
        fast, slow = DEFAULT_EMA_FAST, DEFAULT_EMA_SLOW
    if not (EMA_FAST_MIN <= fast < slow <= EMA_SLOW_MAX):
        fast, slow = DEFAULT_EMA_FAST, DEFAULT_EMA_SLOW
    exit_mode = rows.get("exit_mode", DEFAULT_EXIT_MODE)   # saved dashboard choice wins; fresh installs start on the recommended INTRADAY exit
    if exit_mode not in EXIT_MODES:
        exit_mode = DEFAULT_EXIT_MODE
    try:
        tp_rr = float(rows.get("tp_rr", DEFAULT_TP_RR))
    except ValueError:
        tp_rr = DEFAULT_TP_RR
    if not (0.1 <= tp_rr <= 10):
        tp_rr = DEFAULT_TP_RR
    try:
        tp_multiplier = min(5.0, max(0.1, float(rows.get("tp_multiplier", 1.0))))
    except (TypeError, ValueError):
        tp_multiplier = 1.0
    src = rows.get("sys_source", DEFAULT_SYS_SOURCE)
    if src not in SYS_SOURCES:
        src = DEFAULT_SYS_SOURCE
    return {"fast": fast, "slow": slow, "exit_mode": exit_mode, "tp_rr": tp_rr, "tp_multiplier": tp_multiplier, "sys_source": src}

def strategy_payload(st=None):
    """Strategy settings as the dashboard needs them (also used by /api/settings)."""
    st = st or get_strategy()
    return {"ema_fast": st["fast"], "ema_slow": st["slow"], "exit_mode": st["exit_mode"], "tp_rr": st["tp_rr"],
            "tp_options": list(TP_RR_OPTIONS), "tp_multiplier": st["tp_multiplier"], "sys_source": st["sys_source"],
            "sys_sources": [[k, v] for k, v in SYS_SOURCES.items()], "sys_top_n": get_filter_settings()["system_top_n"],
            "sl_pct": STOP_LOSS_PCT, "tp_pct": round((STOP_LOSS_PCT if STOP_LOSS_PCT > 0 else TP_FALLBACK_RISK_PCT) * st["tp_rr"] * st.get("tp_multiplier", 1.0), 4),
            "strategy_name": "EEYHYDRO EMA 2/4 MTF Cross Entry", "main_tf": tf_lbl(macro_tf()),
            "macro_tf_key": macro_tf(), "setup_tf_key": setup_tf(), "exit_tf_key": exit_tf(),
            "mtf": {"macro_tf": "1h monitor-only", "setup_tf": "5m", "exit_tf": "15m", "fallback_exit_tf": "30m", "direction_tf": None, "entry_tf": "5m", "chart_tf": "1m", "entry_sync_tf": None, "entry_sync_enabled": False,
                    "wyckoff_monitor_tfs": ["5m", "15m", "1h"], "wyckoff_warning_only": True, "wyckoff_entry": False,
                    "ema_fast": st["fast"], "ema_slow": st["slow"],
                    "setup_logic": "pure confirmed 5m EMA2/4 crossover entry; no 1m/3m/1h entry filters; 15m primary / 30m fallback opposite-cross exit; 1m and 1h monitor-only",
                    "require_setup_tf_ema_alignment": False, "closed_candles_only": True, "legacy_filters": "disabled"},
            "ema_limits": [EMA_FAST_MIN, EMA_SLOW_MAX], "leverage": get_leverage(), "leverage_max": LEVERAGE_MAX, "trail": get_trail_settings()}

def _as_int(v):
    """Accepts 5, "5", 5.0 but not True / 5.5 / "abc". Returns None if it is not a whole number."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == int(f) else None

_settings_lock = threading.RLock()

def apply_settings(body):
    """Serialized wrapper: two quick saves can no longer overwrite each other with stale values."""
    with _settings_lock:
        return _apply_settings_locked(body)

def _apply_settings_locked(body):
    """Validates and saves {watchlist: [...] or "BTC, ETH", timeframe: "Min15", scan_mode: "favorites"|"system",
    ema_fast: 5, ema_slow: 10, exit_mode: "reverse"|"tp"|"both"|"tp_lock", tp_rr: 0.9|1.8, leverage: 1..125, sys_source: "gainers"|"losers"|"turnover"|"new"}.
    Returns (http_code, payload)."""
    if not isinstance(body, dict):
        return 400, {"error": "Bad request"}
    wl, tf = get_config()
    mode = get_mode()
    strat = get_strategy()
    if "sys_source" in body:
        if body["sys_source"] not in SYS_SOURCES:
            return 400, {"error": "Unsupported scan source (use gainers, losers, turnover or new)"}
        strat["sys_source"] = body["sys_source"]
    if "ema_fast" in body or "ema_slow" in body:
        fast = _as_int(body["ema_fast"]) if "ema_fast" in body else strat["fast"]
        slow = _as_int(body["ema_slow"]) if "ema_slow" in body else strat["slow"]
        if fast is None or slow is None:
            return 400, {"error": "EMA periods must be whole numbers"}
        if fast < EMA_FAST_MIN or slow > EMA_SLOW_MAX:
            return 400, {"error": f"EMA periods must be between {EMA_FAST_MIN} and {EMA_SLOW_MAX}"}
        if fast >= slow:
            return 400, {"error": f"Fast EMA ({fast}) must be smaller than slow EMA ({slow})"}
        strat["fast"], strat["slow"] = fast, slow
    if "exit_mode" in body:
        if body["exit_mode"] not in EXIT_MODES:
            return 400, {"error": "Unsupported exit mode (use reverse, tp, both or tp_lock)"}
        strat["exit_mode"] = body["exit_mode"]
    new_tfs = {}
    for key, choices in (("macro_tf", MACRO_TF_CHOICES), ("setup_tf", SETUP_TF_CHOICES), ("exit_tf", EXIT_TF_CHOICES)):
        if key in body:
            if body[key] not in choices:
                return 400, {"error": f"{key} must be one of: {', '.join(choices)}"}
            new_tfs[key] = body[key]
    if "tp_multiplier" in body:
        try:
            tpm = float(body["tp_multiplier"])
        except (TypeError, ValueError):
            return 400, {"error": "tp_multiplier must be numeric"}
        if isinstance(body["tp_multiplier"], bool) or not 0.1 <= tpm <= 5:
            return 400, {"error": "tp_multiplier must be between 0.1 and 5"}
        strat["tp_multiplier"] = tpm
    if "tp_rr" in body:
        try:
            rr = float(body["tp_rr"])
        except (TypeError, ValueError):
            return 400, {"error": "tp_rr must be a number"}
        if isinstance(body["tp_rr"], bool) or not (0.1 <= rr <= 10):
            return 400, {"error": "tp_rr must be between 0.1 and 10"}
        strat["tp_rr"] = rr
    zone_keys = ("wyckoff_1h_zones", "wyckoff_15m_zones", "wyckoff_tp_map", "wyckoff_tp_execution")
    new_zone_settings = {}
    for key in zone_keys:
        if key in body:
            if not isinstance(body[key], bool):
                return 400, {"error": f"{key} must be true or false"}
            new_zone_settings[key] = body[key]
    new_trail = {}
    if "trailing_stop" in body:
        if not isinstance(body["trailing_stop"], bool):
            return 400, {"error": "trailing_stop must be true or false"}
        new_trail["trailing_stop"] = body["trailing_stop"]
    for key in ("trail_activate_pct", "trail_distance_pct"):
        if key in body:
            try:
                v = float(body[key])
            except (TypeError, ValueError):
                return 400, {"error": f"{key} must be a number"}
            if isinstance(body[key], bool) or not 0.05 <= v <= 50:
                return 400, {"error": f"{key} must be from 0.05 to 50 (% of price)"}
            new_trail[key] = v
    if "smart_profit_lock" in body:
        if not isinstance(body["smart_profit_lock"], bool):
            return 400, {"error": "smart_profit_lock must be true or false"}
        new_trail["smart_profit_lock"] = body["smart_profit_lock"]
    if "profit_lock_mode" in body:
        if body["profit_lock_mode"] not in ("ema", "roi"):
            return 400, {"error": "profit_lock_mode must be 'ema' or 'roi'"}
        new_trail["profit_lock_mode"] = body["profit_lock_mode"]
    if "profit_lock_activate_r" in body:
        try:
            v = float(body["profit_lock_activate_r"])
        except (TypeError, ValueError):
            return 400, {"error": "profit_lock_activate_r must be a number"}
        if isinstance(body["profit_lock_activate_r"], bool) or not 0.1 <= v <= 10:
            return 400, {"error": "profit_lock_activate_r must be from 0.1 to 10 (R multiples)"}
        new_trail["profit_lock_activate_r"] = v
    for key, lo, hi in (("profit_lock_activate_roi", 0.1, 50.0), ("profit_lock_giveback_roi", 0.1, 20.0)):
        if key in body:
            try:
                v = float(body[key])
            except (TypeError, ValueError):
                return 400, {"error": f"{key} must be a number"}
            if isinstance(body[key], bool) or not lo <= v <= hi:
                return 400, {"error": f"{key} must be from {lo} to {hi} ROI percentage points"}
            new_trail[key] = v
    new_leverage = None
    if "leverage" in body:
        new_leverage = _as_int(body["leverage"])
        if new_leverage is None or not 1 <= new_leverage <= LEVERAGE_MAX:
            return 400, {"error": f"Leverage must be a whole number from 1 to {LEVERAGE_MAX}"}
    if "scan_mode" in body:
        if body["scan_mode"] not in SCAN_MODES:
            return 400, {"error": "Unsupported scanner mode"}
        mode = body["scan_mode"]
    if "watchlist" in body:
        raw = body["watchlist"]
        if isinstance(raw, str):
            raw = re.split(r"[,\s;]+", raw)
        if not isinstance(raw, list):
            return 400, {"error": "watchlist must be a list"}
        out, bad = [], []
        for r in raw:
            if not str(r).strip():
                continue
            sym = normalize_symbol(r)
            if not sym:
                bad.append(str(r))
            elif sym not in out:
                out.append(sym)
        if bad:
            return 400, {"error": "Invalid coin: " + ", ".join(bad)}
        if len(out) > WATCH_MAX:
            return 400, {"error": f"Maximum {WATCH_MAX} coins (you sent {len(out)})"}
        try:
            known = {t_.get("symbol") for t_ in fetch_tickers()}
        except Exception:
            known = set()
        if known:
            missing = [x for x in out if x not in known and x not in wl]
            if missing:
                return 400, {"error": "Not found on MEXC Futures: " + ", ".join(m.replace("_USDT", "") for m in missing)}
        wl = out
    new_wmode = None
    if "wyckoff_mode" in body:
        return 400, {"error": "Wyckoff mode is fixed: 15m Spring/Upthrust only"}
    new_break = None
    if "ema100_break" in body:
        return 400, {"error": "EMA100 break filter is retired; entry uses confirmed 5m EMA crossover"}
    new_style = None
    if "trade_style" in body:
        return 400, {"error": "Trading style is fixed; the MTF cascade is set in Settings > Timeframes"}
    if "timeframe" in body:
        if body["timeframe"] not in SIGNAL_TFS:
            return 400, {"error": "Unsupported timeframe"}
        tf = body["timeframe"]  # chart display preference only; scanner is independently pinned to 1m
    filter_keys = {"trend_filter", "trend_timeframe", "trend_ema", "chop_filter", "min_ema_gap_pct", "adx_period", "adx_min", "volume_filter", "volume_mult", "volume_lookback", "supertrend_filter", "supertrend_atr_period", "supertrend_multiplier", "supertrend_timeframe", "system_top_n", "sr_filter", "sr_mode", "sr_source", "sr_near_atr", "btc_filter", "btc_timeframe",
                   "ema_filter", "ema_filter_period", "ema_filter_tf", "ema_filter_mode"}
    new_filters = {}
    for key in filter_keys.intersection(body):
        if key in {"supertrend_filter", "supertrend_atr_period", "supertrend_multiplier", "supertrend_timeframe",
                   "btc_filter", "btc_timeframe", "ema_filter", "ema_filter_period", "ema_filter_tf", "ema_filter_mode"}:
            continue                     # fixed strategy filters: no Supertrend/BTC gate; the EMA100 filter was removed
        if key in REMOVED_FILTER_KEYS:
            continue
        val = body[key]
        if key.endswith("_filter"):
            if not isinstance(val, bool): return 400, {"error": f"{key} must be true or false"}
            new_filters[key] = val
        elif key == "ema_filter_tf":
            if val != "auto" and val not in SIGNAL_TFS: return 400, {"error": "Unsupported EMA filter timeframe"}
            new_filters[key] = val
        elif key == "ema_filter_mode":
            if val not in EMA_FILTER_MODES: return 400, {"error": "EMA filter mode must be counter or with"}
            new_filters[key] = val
        elif key == "ema_filter_period":
            n = _as_int(val)
            if n is None or not 2 <= n <= 500: return 400, {"error": "ema_filter_period must be a whole number from 2 to 500"}
            new_filters[key] = n
        elif key in ("sr_mode", "sr_source"):
            if val not in (SR_MODES if key == "sr_mode" else SR_SOURCES): return 400, {"error": f"Unsupported {key}"}
            new_filters[key] = val
        elif key == "trend_timeframe":
            if val not in FILTER_TFS: return 400, {"error": "Unsupported trend timeframe"}
            new_filters[key] = val
        elif key == "btc_timeframe":
            if val not in BTC_TFS: return 400, {"error": "Unsupported BTC filter timeframe (use 1m, 3m, 5m, 15m, 30m, 1h or 4h)"}
            new_filters[key] = val
        elif key == "supertrend_timeframe":
            if LOCK_STRATEGY_TF and tf in ("Min1", "Min3"):
                continue                 # 1m / 3m entries are pinned to the confirmed 5m Supertrend
            if val and val not in SIGNAL_TFS: return 400, {"error": "Unsupported Supertrend timeframe"}
            if val and SIGNAL_TFS[val][0] <= SIGNAL_TFS[tf][0]: return 400, {"error": "Supertrend timeframe must be higher than the trading timeframe"}
            new_filters[key] = val
        elif key in ("trend_ema", "adx_period", "volume_lookback", "supertrend_atr_period", "system_top_n"):

            n = _as_int(val)
            lo, hi = (1, 500) if key == "system_top_n" else ((2, 100) if key in ("adx_period", "supertrend_atr_period") else ((2, 500) if key == "trend_ema" else (2, 200)))
            if n is None or not lo <= n <= hi: return 400, {"error": f"{key} must be a whole number from {lo} to {hi}"}
            new_filters[key] = n
        else:
            try: n = float(val)
            except (TypeError, ValueError): return 400, {"error": f"{key} must be numeric"}
            lo, hi = (0.05, 5) if key == "sr_near_atr" else (0.1, 20) if key == "supertrend_multiplier" else ((0, 10) if key == "min_ema_gap_pct" else ((0, 100) if key == "adx_min" else (0.01, 20)))
            if isinstance(val, bool) or not lo <= n <= hi: return 400, {"error": f"{key} must be from {lo} to {hi}"}
            new_filters[key] = n
    with db() as c:
        if "watchlist" in body:          # only touch what was actually sent, so an unrelated save can never wipe the coins
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('watchlist',?)", (",".join(wl),))
        if "timeframe" in body:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('timeframe',?)", (tf,))
        if new_style:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('trade_style',?)", (new_style,))
        if new_wmode:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('wyckoff_mode',?)", (new_wmode,))
        if new_break is not None:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ema100_break',?)", ("1" if new_break else "0",))
        if "scan_mode" in body:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('scan_mode',?)", (mode,))
        for k_, bkeys, v_ in (("ema_fast", ("ema_fast", "ema_slow"), strat["fast"]), ("ema_slow", ("ema_fast", "ema_slow"), strat["slow"]),
                              ("exit_mode", ("exit_mode",), strat["exit_mode"]), ("tp_rr", ("tp_rr",), strat["tp_rr"]),
                              ("tp_multiplier", ("tp_multiplier",), strat["tp_multiplier"]), ("sys_source", ("sys_source",), strat["sys_source"])):
            if any(b_ in body for b_ in bkeys):
                c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k_, str(v_)))
        for k_, v_ in new_tfs.items():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k_, v_))
        if new_tfs:
            _tf_cache["v"] = None
        for k_, v_ in new_zone_settings.items():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k_, "true" if v_ else "false"))
        for k_, v_ in new_filters.items():
            if k_ == "supertrend_timeframe":
                row = c.execute("SELECT value FROM settings WHERE key='supertrend_mapping'").fetchone()
                try: custom_map = json.loads(row["value"]) if row else {}
                except (TypeError, ValueError): custom_map = {}
                if not isinstance(custom_map, dict): custom_map = {}
                if v_:
                    custom_map[tf] = v_
                else:
                    custom_map.pop(tf, None)
                c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('supertrend_mapping',?)", (json.dumps(custom_map, separators=(",", ":")),))
            else:
                c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k_, str(v_).lower() if isinstance(v_, bool) else str(v_)))
        if new_leverage is not None:
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('leverage',?)", (str(new_leverage),))
        for k_, v_ in new_trail.items():
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k_, str(v_).lower() if isinstance(v_, bool) else str(v_)))
    for x in wl:
        _bad_symbols.pop(x, None)        # a coin you just added is tried again immediately
    log.info("Settings saved: scan_mode=%s watchlist=%s timeframe=%s strategy=%s", mode, wl, tf, strat)
    return 200, {"ok": True, "watchlist": wl, "timeframe": tf, "tf_label": SIGNAL_TFS[tf][1], "max": WATCH_MAX,
                 "scan_mode": mode, **strategy_payload(strat), "filters": get_filter_settings(), "wyckoff_zones": get_wyckoff_zone_settings()}


# ---------------------------------------------------------------- manual orders (Chart tab order ticket)
ORDER_SIDES = {"LONG": "LONG", "BUY": "LONG", "SHORT": "SHORT", "SELL": "SHORT"}

def _ticker_price(symbol):
    for t in fetch_tickers(max_age=2.0):
        if t.get("symbol") == symbol:
            try:
                p = float(t.get("lastPrice", 0))
            except (TypeError, ValueError):
                return None
            return p if p > 0 else None
    return None

def place_order(body):
    """Manual MARKET order {symbol, side: LONG|SHORT (or BUY|SELL), margin: USDT, leverage?: 1..125}.
    Paper only. Fills at the live ticker price, charges the same taker fee as the bot, ignores the bot's position cap
    (it is your explicit order) and never opens a second position on a coin. Returns (http_code, payload)."""
    if not isinstance(body, dict):
        return 400, {"error": "Bad request"}
    symbol = normalize_symbol(body.get("symbol"))
    side = ORDER_SIDES.get(str(body.get("side", "")).strip().upper())
    if not symbol:
        return 400, {"error": "Invalid symbol"}
    if not side:
        return 400, {"error": "side must be LONG or SHORT (BUY / SELL)"}
    raw_margin = body.get("margin")
    try:
        margin = float(raw_margin)
    except (TypeError, ValueError):
        return 400, {"error": "margin must be a number (USDT)"}
    if isinstance(raw_margin, bool) or not margin == margin or margin in (float("inf"), float("-inf")):
        return 400, {"error": "margin must be a number (USDT)"}
    if margin < MIN_MARGIN:
        return 400, {"error": f"Minimum margin is {MIN_MARGIN:g} USDT"}
    if body.get("leverage") is not None:
        lev = _as_int(body["leverage"])
        if lev is None or not 1 <= lev <= LEVERAGE_MAX:
            return 400, {"error": f"Leverage must be a whole number from 1 to {LEVERAGE_MAX}"}
    else:
        lev = get_leverage()
    try:
        price = _ticker_price(symbol)
    except Exception as e:
        return 503, {"error": f"Could not read the MEXC price ({e})"}
    if not price:
        return 404, {"error": f"{symbol.replace('_USDT', '')} is not listed on MEXC Futures (no price)"}
    if str(body.get("type") or body.get("order_type") or "market").strip().lower() == "limit":
        return _place_limit(symbol, side, margin, lev, price, body.get("limit_price"))
    with db() as c:
        if c.execute("SELECT 1 FROM positions WHERE symbol=?", (symbol,)).fetchone():
            return 409, {"error": f"You already have an open position on {symbol.replace('_USDT', '')}. Close it first."}
        balance = float(c.execute("SELECT balance FROM account WHERE id=1").fetchone()["balance"])
        max_margin = balance / (1 + lev * TAKER_FEE_RATE)
        if margin > max_margin + 1e-9:
            return 400, {"error": f"Not enough balance: max margin at {lev}x is {max_margin:.2f} USDT (the opening fee is included)"}
        if not _open(c, symbol, side, price, f"Manual market order {lev}x", margin=margin, leverage=lev, enforce_cap=False):
            return 400, {"error": "Order was not opened"}
        pos = dict(c.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone())
    pos["liq_price"] = liq_price(side, price, lev)
    return 200, {"ok": True, "position": pos, "price": price, "leverage": lev}

def _place_limit(symbol, side, margin, lev, price, raw_limit):
    """Paper LIMIT order: stored as pending and filled by limit_worker() when the live price reaches the limit.
    Paper only: in LIVE mode a deferred fill would become a real market order, so it is refused."""
    base = symbol.replace("_USDT", "")
    if live_exchanges.REQUESTED:
        return 400, {"error": "Limit orders are paper-only. In LIVE mode use Market (the exchange-side stop is attached on entry)."}
    try:
        lim = float(raw_limit)
    except (TypeError, ValueError):
        return 400, {"error": "Enter a valid limit price"}
    if isinstance(raw_limit, bool) or not lim == lim or lim in (float("inf"), float("-inf")) or lim <= 0:
        return 400, {"error": "Enter a valid limit price"}
    if side == "LONG" and lim >= price:
        return 400, {"error": f"A buy limit must be below the current price ({price:g}). Use Market to buy now."}
    if side == "SHORT" and lim <= price:
        return 400, {"error": f"A sell limit must be above the current price ({price:g}). Use Market to sell now."}
    with db() as c:
        if c.execute("SELECT 1 FROM positions WHERE symbol=?", (symbol,)).fetchone():
            return 409, {"error": f"You already have an open position on {base}. Close it first."}
        if c.execute("SELECT 1 FROM limit_orders WHERE symbol=?", (symbol,)).fetchone():
            return 409, {"error": f"{base} already has a pending limit order. Cancel it first."}
        balance = float(c.execute("SELECT balance FROM account WHERE id=1").fetchone()["balance"])
        max_margin = balance / (1 + lev * TAKER_FEE_RATE)
        if margin > max_margin + 1e-9:
            return 400, {"error": f"Not enough balance: max margin at {lev}x is {max_margin:.2f} USDT (the opening fee is included)"}
        ts = now_iso()
        cur = c.execute("INSERT INTO limit_orders(symbol,side,margin,leverage,limit_price,created_at) VALUES(?,?,?,?,?,?)",
                        (symbol, side, margin, lev, lim, ts))
        order = {"id": cur.lastrowid, "symbol": symbol, "side": side, "margin": margin, "leverage": lev,
                 "limit_price": lim, "created_at": ts}
    log.info("PAPER LIMIT placed %s %s @ %s margin=%s %sx", side, symbol, lim, margin, lev)
    return 200, {"ok": True, "pending": True, "order": order, "price": price, "leverage": lev}

def limit_orders_list():
    try:
        with db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM limit_orders ORDER BY id").fetchall()]
    except Exception:
        return []

def cancel_limit_order(body):
    oid = _as_int(body.get("id")) if isinstance(body, dict) else None
    if oid is None:
        return 400, {"error": "Invalid order id"}
    with db() as c:
        n = c.execute("DELETE FROM limit_orders WHERE id=?", (oid,)).rowcount
    if not n:
        return 404, {"error": "That limit order is no longer pending"}
    return 200, {"ok": True}

def check_limit_orders():
    """Fill pending paper limit orders whose limit was reached. Fills AT the limit price (never better), same fee as
    market orders. An order that can no longer be opened (position exists, balance too low, LIVE mode) is dropped."""
    for o in limit_orders_list():
        try:
            price = _ticker_price(o["symbol"])
        except Exception:
            continue
        if not price:
            continue
        hit = price <= o["limit_price"] if o["side"] == "LONG" else price >= o["limit_price"]
        if not hit:
            continue
        with db() as c:
            if not c.execute("SELECT 1 FROM limit_orders WHERE id=?", (o["id"],)).fetchone():
                continue                                  # cancelled while we were reading the price
            c.execute("DELETE FROM limit_orders WHERE id=?", (o["id"],))
            if live_exchanges.REQUESTED:
                log.warning("LIVE mode is on: dropped paper limit order %s %s", o["side"], o["symbol"])
                continue
            ok = _open(c, o["symbol"], o["side"], o["limit_price"], f"Manual limit order {o['leverage']}x",
                       margin=o["margin"], leverage=o["leverage"], enforce_cap=False)
            if not ok:
                log.warning("Limit order %s %s @ %s reached but could not open; order dropped", o["side"], o["symbol"], o["limit_price"])

def limit_worker():
    while True:
        try:
            check_limit_orders()
        except Exception:
            log.exception("Limit-order check failed")
        time.sleep(3)

def _wd_event(text):
    WATCHDOG_STATE["events"] = ([{"at": now_iso(), "msg": text}] + WATCHDOG_STATE["events"])[:20]

def watchdog_sl_level(side, entry, mark, lev, local_sl=None):
    """Stop level for a position that has none. A level the bot already stored wins; otherwise STOP_LOSS_PCT from entry,
    clamped inside 80% of the liquidation distance (same rule as a fresh live entry)."""
    if local_sl:
        return float(local_sl)
    ref = entry or mark
    sgn = 1 if side == "LONG" else -1
    lev = float(lev or get_leverage() or 1)
    max_dist = ref * max(1 / lev - MAINT_MARGIN_RATE, 0.0005) * 0.8
    dist = min(ref * (STOP_LOSS_PCT or 2.0) / 100, max_dist)
    return ref - sgn * dist

def _wd_flatten(item, mark, why):
    """Close an unprotectable real position. Uses the normal close path when the bot tracks it (keeps the DB in sync)."""
    sym, side = item["symbol"], item["side"]
    with db() as c:
        tracked = c.execute("SELECT live FROM positions WHERE symbol=?", (sym,)).fetchone()
    if tracked and tracked["live"]:
        ok = paper_close(sym, mark, f"SL WATCHDOG: {why}")
    else:
        try:
            live_exchanges.close_position(sym, side, mark)
            ok = True
        except live_exchanges.LiveError as e:
            log.critical("SL WATCHDOG could not close %s %s: %s", side, sym, e)
            ok = False
    _wd_event(f"{'CLOSED' if ok else 'CLOSE FAILED'} {side} {sym}: {why}")
    log.critical("SL WATCHDOG %s %s %s: %s", "CLOSED" if ok else "CLOSE FAILED", side, sym, why)
    if ok:
        _wd_first_seen.pop((sym, side), None); _wd_fails.pop((sym, side), None)
    return ok

def adopt_exchange_position(it):
    """Create the local record for a real exchange position the bot is not tracking, so every exit rule manages it.
    Entry / size / leverage come from the exchange. The exchange stop is kept as the local stop; if there is none, the
    SL watchdog attaches one right after. opened_at = now, so only crosses AFTER adoption count as exit signals."""
    sym, side = it["symbol"], it["side"]
    entry = float(it.get("entry") or it.get("mark") or 0)
    qty = float(it.get("qty") or 0)
    if entry <= 0 or qty <= 0:
        return False
    lev = int(round(float(it.get("leverage") or 1))) or 1
    margin = float(it.get("margin") or (entry * qty / lev))
    mark = float(it.get("mark") or entry)
    peak = max(entry, mark) if side == "LONG" else min(entry, mark)
    ts = now_iso()
    try:
        with db() as c:
            if c.execute("SELECT 1 FROM positions WHERE symbol=?", (sym,)).fetchone():
                return False
            c.execute("""INSERT INTO positions(symbol,side,qty,entry,margin,leverage,opened_at,unrealized_pnl,peak,tp_price,sl_level,live,
                         protection_status,protection_mode) VALUES(?,?,?,?,?,?,?,0,?,?,?,1,?,?)""",
                      (sym, side, qty, entry, margin, lev, ts, peak, it.get("tp"), it.get("sl"),
                       it.get("protection_status"), "ADOPTED"))
            c.execute("UPDATE account SET balance=MAX(balance-?,0), updated_at=? WHERE id=1", (margin, ts))
            c.execute("""INSERT INTO trades(symbol,side,action,price,qty,pnl,reason,created_at,margin,leverage,entry_price,opened_at)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (sym, side, "OPEN", entry, qty, 0.0, "ADOPTED from exchange (not opened by the bot)", ts, margin, lev, entry, ts))
    except Exception:
        log.exception("Could not adopt exchange position %s %s", side, sym)
        return False
    _wd_event(f"ADOPTED {side} {sym} (untracked on the exchange; now managed by the bot's exits)")
    log.warning("ADOPTED untracked exchange position %s %s qty=%s entry=%s sl=%s", side, sym, qty, entry, it.get("sl"))
    return True

def sl_watchdog_once():
    """Verify and repair BOTH exchange-side SL and TP for every open live position.
    Existing SL is never replaced while attaching a missing TP."""
    if not (SL_WATCHDOG and live_exchanges.REQUESTED):
        return
    WATCHDOG_STATE["last_check"] = now_iso()
    snap = live_exchanges.positions(force=True)
    if not snap.get("ok"):
        WATCHDOG_STATE["last_error"] = snap.get("error") or "exchange positions unavailable"
        return
    WATCHDOG_STATE["last_error"] = None
    WATCHDOG_STATE["last_ok"] = WATCHDOG_STATE["last_check"]
    with db() as c:
        local = {r["symbol"]: dict(r) for r in c.execute("SELECT * FROM positions").fetchall()}
    now = time.time()
    unprotected, alive = [], set()
    strategy = get_strategy()
    rr = float(strategy.get("tp_rr", DEFAULT_TP_RR))
    multiplier = float(strategy.get("tp_multiplier", 1.0))
    for it in snap.get("items", []):
        key = (it["symbol"], it["side"])
        alive.add(key)
        if ADOPT_EXCHANGE_POSITIONS and it["symbol"] not in local and not live_exchanges.is_opening(it["symbol"]):
            first_o = _wd_first_seen.setdefault(("adopt",) + key, now)
            if now - first_o >= SL_WATCHDOG_GRACE and adopt_exchange_position(it):
                _wd_first_seen.pop(("adopt",) + key, None)
                with db() as c:
                    local[it["symbol"]] = dict(c.execute("SELECT * FROM positions WHERE symbol=?", (it["symbol"],)).fetchone())
        if live_exchanges.is_opening(it["symbol"]):
            continue

        side = it["side"]
        entry = float(it.get("entry") or (local.get(it["symbol"]) or {}).get("entry") or 0)
        mark = float(it.get("mark") or entry or 0)
        if entry <= 0 or mark <= 0:
            continue

        # SL repair: independent from TP verification.
        sl = it.get("sl")
        if sl is None:
            unprotected.append(f"{side} {it['symbol']} SL")
            first = _wd_first_seen.setdefault(key, now)
            if now - first < SL_WATCHDOG_GRACE:
                continue
            lvl = watchdog_sl_level(side, entry, mark, it.get("leverage"),
                                    (local.get(it["symbol"]) or {}).get("sl_level"))
            beyond = (side == "LONG" and lvl >= mark) or (side == "SHORT" and lvl <= mark)
            if beyond and SL_WATCHDOG_BEYOND == "close":
                _wd_flatten(it, mark, f"no SL and price {mark} already beyond the stop level {lvl:.6g}")
                continue
            if beyond:
                lvl = mark * (1 - SL_WATCHDOG_RESCUE_PCT / 100) if side == "LONG" else mark * (1 + SL_WATCHDOG_RESCUE_PCT / 100)
            try:
                live_exchanges.attach_stop(it["symbol"], side, lvl)
                sl = lvl
                it["sl"] = lvl
                _wd_fails.pop(key, None); _wd_first_seen.pop(key, None)
                with db() as c:
                    c.execute("UPDATE positions SET sl_level=?, protection_status='SL_VERIFIED' WHERE symbol=? AND live=1", (lvl, it["symbol"]))
                _wd_event(f"SL ATTACHED {side} {it['symbol']} @ {lvl:.8g}")
                log.warning("SL WATCHDOG attached stop-loss %s %s @ %s", side, it["symbol"], lvl)
            except live_exchanges.LiveError as e:
                _wd_fails[key] = _wd_fails.get(key, 0) + 1
                log.error("SL WATCHDOG attach failed %s %s (%d/%d): %s", side, it["symbol"], _wd_fails[key], SL_WATCHDOG_MAX_FAILS, e)
                _wd_event(f"SL ATTACH FAILED {side} {it['symbol']} ({_wd_fails[key]}/{SL_WATCHDOG_MAX_FAILS}): {str(e)[:120]}")
                if _wd_fails[key] >= SL_WATCHDOG_MAX_FAILS:
                    _wd_flatten(it, mark, "stop-loss could not be attached")
                continue
        else:
            _wd_first_seen.pop(key, None); _wd_fails.pop(key, None)

        # TP repair: do not skip just because SL already exists. Use the exchange SL
        # as the risk distance, preserving the selected reward:risk and multiplier.
        tp = it.get("tp")
        if tp is None:
            tp_key = ("tp",) + key
            first_tp = _wd_first_seen.setdefault(tp_key, now)
            if now - first_tp < SL_WATCHDOG_GRACE:
                continue
            tracked = local.get(it["symbol"]) or {}
            saved_tp = tracked.get("tp_price")
            risk_dist = abs(entry - float(sl)) if sl is not None else 0.0
            if saved_tp is not None and float(saved_tp) > 0:
                target = float(saved_tp)
            elif risk_dist > 0:
                target = entry + (risk_dist * rr * multiplier * (1 if side == "LONG" else -1))
            else:
                risk_pct = STOP_LOSS_PCT if STOP_LOSS_PCT > 0 else TP_FALLBACK_RISK_PCT
                target = entry * (1 + (risk_pct * rr * multiplier / 100) * (1 if side == "LONG" else -1))
            valid = target > entry if side == "LONG" else target < entry
            if not valid:
                WATCHDOG_STATE["last_error"] = f"Invalid TP target for {side} {it['symbol']}; existing SL retained"
                log.error("TP WATCHDOG invalid target %s %s entry=%s sl=%s target=%s", side, it["symbol"], entry, sl, target)
                continue
            try:
                attach_tp = getattr(live_exchanges, "attach_take_profit", None)
                if not callable(attach_tp):
                    raise live_exchanges.LiveError("Exchange adapter does not support verified TP attachment")
                result = attach_tp(it["symbol"], side, target)
                actual_tp = float(result.get("tp") or target)
                _wd_first_seen.pop(tp_key, None)
                with db() as c:
                    c.execute("UPDATE positions SET tp_price=?, protection_status='SL_TP_VERIFIED' WHERE symbol=? AND live=1",
                              (actual_tp, it["symbol"]))
                _wd_event(f"TP ATTACHED {side} {it['symbol']} @ {actual_tp:.8g} (RR 1:{rr:g} × {multiplier:g})")
                log.warning("TP WATCHDOG attached and verified %s %s @ %s (RR 1:%s x %s)", side, it["symbol"], actual_tp, rr, multiplier)
            except live_exchanges.LiveError as e:
                _wd_fails[tp_key] = _wd_fails.get(tp_key, 0) + 1
                WATCHDOG_STATE["last_error"] = f"TP attach pending for {it['symbol']}: {str(e)[:160]}"
                log.error("TP WATCHDOG attach failed %s %s (%d retries): %s", side, it["symbol"], _wd_fails[tp_key], e)
                _wd_event(f"TP ATTACH FAILED {side} {it['symbol']} (retrying): {str(e)[:120]}")
        else:
            _wd_first_seen.pop(("tp",) + key, None); _wd_fails.pop(("tp",) + key, None)
            with db() as c:
                c.execute("UPDATE positions SET tp_price=?, protection_status='SL_TP_VERIFIED' WHERE symbol=? AND live=1",
                          (float(tp), it["symbol"]))

    for pending_key in list(_wd_first_seen):
        if len(pending_key) == 2:
            position_key = pending_key
        elif len(pending_key) == 3 and pending_key[0] in ("tp", "adopt"):
            position_key = (pending_key[1], pending_key[2])
        else:
            continue
        if position_key not in alive:
            _wd_first_seen.pop(pending_key, None)
            _wd_fails.pop(pending_key, None)
    WATCHDOG_STATE["unprotected"] = unprotected

def sl_watchdog_worker():
    log.info("SL WATCHDOG started: interval=%ss grace=%ss max_fails=%s enabled=%s", SL_WATCHDOG_INTERVAL, SL_WATCHDOG_GRACE,
             SL_WATCHDOG_MAX_FAILS, SL_WATCHDOG)
    while True:
        try:
            sl_watchdog_once()
        except Exception:
            log.exception("SL watchdog pass failed")
        time.sleep(SL_WATCHDOG_INTERVAL)

def close_position(body):
    """Manual MARKET close {symbol} at the live ticker price. Returns (http_code, payload)."""
    symbol = normalize_symbol(body.get("symbol")) if isinstance(body, dict) else None
    if not symbol:
        return 400, {"error": "Invalid symbol"}
    with db() as c:
        pos = c.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
    if not pos:
        return 404, {"error": f"No open position on {symbol.replace('_USDT', '')}"}
    try:
        price = _ticker_price(symbol)
    except Exception as e:
        return 503, {"error": f"Could not read the MEXC price ({e})"}
    if not price:
        return 503, {"error": "No live price available right now, try again in a few seconds"}
    with db() as c:
        if not _close(c, symbol, price, "Manual close (market)"):
            return 409, {"error": "Position was already closed"}
        t = dict(c.execute("SELECT * FROM trades WHERE symbol=? AND action='CLOSE' ORDER BY id DESC LIMIT 1", (symbol,)).fetchone())
    return 200, {"ok": True, "symbol": symbol, "price": price, "pnl": t["pnl"]}


# ---------------------------------------------------------------- scanner
_live_rel = {}          # symbol -> "UP"/"DOWN": last seen fast-vs-slow EMA side on the trigger timeframe (live)
_break_pending = {}     # symbol -> armed EMA cross waiting for the 1m EMA100 break (memory only)
_sync_pending = {}      # legacy cache; unused by the fixed 5m entry strategy
SYNC_ENTRY_3M = False  # retired: fixed 5m closed-candle entry needs no 3m synchronization
SYNC_SECONDS = SIGNAL_TFS["Min3"][0]  # legacy helper constant; unused by scanner
_candle_cache = {}     # symbol -> {"closed": [...], "last_start": int|None, "evaluated": int|None, "next_due": ts}
_bad_symbols = {}      # symbol -> skip-until timestamp

def is_bad(sym):
    until = _bad_symbols.get(sym)
    if until is None:
        return False
    if until <= time.time():
        _bad_symbols.pop(sym, None)
        return False
    return True

def rank_system_universe(tickers, info, source, n):
    """SYSTEM SCANNER MODE universe: the TOP `n` tradable USDT contracts of the chosen ranking.
    gainers / losers = 24h change, turnover = 24h turnover, new = most recently listed contracts.
    Offline / delivered contracts (state != 0) and contracts MEXC has no candles for are left out."""
    rows = []
    for t in tickers:
        sym = str(t.get("symbol", ""))
        if not sym.endswith("_USDT") or is_bad(sym):
            continue
        meta = info.get(sym, {})
        if meta.get("state", 0) != 0:                      # delivered / offline / paused contract
            continue
        if non_crypto_reason(sym, meta):                   # stock / forex / commodity perpetual: crypto only
            continue
        quote = str(meta.get("quoteCoin") or meta.get("settleCoin") or "USDT").upper()
        if quote != "USDT":
            continue
        # MEXC dated delivery contracts are not perpetuals; perpetual records normally have no deliveryTime / 0.
        try:
            delivery = int(meta.get("deliveryTime") or 0)
        except (TypeError, ValueError):
            delivery = 0
        if delivery > 0:
            continue
        try:
            price = float(t.get("lastPrice", 0))
            if price <= 0:
                continue
            chg = float(t.get("riseFallRate", 0) or 0)
            turn = float(t.get("amount24", 0) or 0)
        except (TypeError, ValueError):
            continue
        rows.append((sym, price, chg, turn, int(meta.get("created") or 0), bool(meta.get("new"))))
    if source == "losers":
        rows.sort(key=lambda r: r[2])
    elif source == "turnover":
        rows.sort(key=lambda r: -r[3])
    elif source == "new":
        rows.sort(key=lambda r: (-r[4], not r[5], -r[3]))   # newest first; ties: MEXC "new" flag, then turnover
    else:
        rows.sort(key=lambda r: -r[2])
    return [(r[0], r[1]) for r in rows[:min(500, max(1, int(n)))]]

def scan_once():
    global _cache_tf
    watch, _configured_tf = get_config()
    tf = "Min5"  # Fixed strategy entry trigger: confirmed 5m EMA2/EMA4 crossover. 1m is chart-only.
    mode = get_mode()
    strat = get_strategy()
    CURRENT_STRAT.update(strat)
    fast, slow = strat["fast"], strat["slow"]
    min_candles = max(12, slow + 2, (BREAK_EMA + 2) if get_ema100_break() else 0)   # enough closed candles for the slow EMA (and EMA100 when the break trigger is on)
    break_on = False  # Fixed strategy uses the confirmed 5m EMA2/EMA4 cross directly; no EMA100-break delay.
    if break_on:
        tf = BREAK_TF                         # the cross and the EMA100 break are both read on the 1m chart
    sec, tf_label = SIGNAL_TFS[tf]
    CURRENT_TF["label"] = tf_label
    CURRENT_TF["key"] = tf
    if not get_filter_settings()["supertrend_filter"]:
        SCAN_STATE.update(supertrend_direction="OFF", supertrend_timeframe=None, supertrend_last_closed=None)
    else:
        SCAN_STATE.update(supertrend_direction="WAIT")
    if tf != _cache_tf:                       # timeframe changed on the dashboard: drop all cached candles
        _candle_cache.clear()
        _cache_tf = tf
    tickers = fetch_tickers(max_age=0)
    prices = {}
    for t in tickers:
        sym = t.get("symbol", "")
        try:
            price = float(t.get("lastPrice", 0))
        except (TypeError, ValueError):
            continue
        if price > 0:
            prices[sym] = price

    # LIVE startup handshake runs before any local position lifecycle action. Existing
    # exchange positions are read-only synchronized first; historical startup candles
    # must not trigger either a new entry or an EMA-driven close during initialization.
    global _STARTUP_EXCHANGE_READY
    if live_exchanges.REQUESTED:
        _sb = live_exchanges.balance()
        _sp = live_exchanges.positions()
        _STARTUP_EXCHANGE_READY = bool(_sb.get("ok") and _sp.get("ok"))
        if not _STARTUP_EXCHANGE_READY:
            log.error("STARTUP/LIVE SYNC NOT READY boot=%s balance_ok=%s positions_ok=%s; entries and local exit decisions remain blocked",
                      _STARTUP_BOOT_ID, _sb.get("ok"), _sp.get("ok"))
    startup_elapsed = time.time() - _STARTUP_STARTED_AT
    startup_window_ready = (not live_exchanges.REQUESTED) or startup_elapsed >= STARTUP_SYNC_SECONDS
    live_lifecycle_ready = (not live_exchanges.REQUESTED) or (_STARTUP_EXCHANGE_READY and startup_window_ready)

    mark_to_market(prices)
    if live_lifecycle_ready:
        check_risk(prices)             # original SL / TP / trailing / liquidation handling after startup sync
        manage_mtf_exits(prices)       # original confirmed MTF EMA exit, unchanged
    elif live_exchanges.REQUESTED:
        log.warning("STARTUP POSITION LIFECYCLE HELD boot=%s elapsed=%.1fs required=%ss exchange_ready=%s; existing positions are not closed during startup",
                    _STARTUP_BOOT_ID, startup_elapsed, STARTUP_SYNC_SECONDS, _STARTUP_EXCHANGE_READY)
    else:
        check_risk(prices)
        manage_mtf_exits(prices)
    mark_to_market(prices)
    try:                                   # BTC direction is refreshed once per scan and shared by every coin
        refresh_btc_state()
    except Exception as e_:
        log.warning("BTC filter refresh failed (entries stay blocked until BTC data is fresh): %s", e_)

    # Universe depends on the scanner mode:
    #   favorites -> ONLY your favorites (+ any open position, so it is still managed if you remove its coin)
    #   system    -> EVERY tradable MEXC USDT contract in the live ticker list (new listings appear automatically)
    held = {pos["symbol"] for pos in get_positions()}
    targets, bad_n = {}, 0
    if mode == "system":
        info = fetch_contracts()
        bad_n = sum(1 for k_ in list(_bad_symbols) if is_bad(k_))
        scan_limit = get_filter_settings()["system_top_n"]
        for sym, price in rank_system_universe(tickers, info, strat["sys_source"], scan_limit):
            targets[sym] = {"symbol": sym, "price": price}
    else:
        _fav_meta = fetch_contracts()
        for sym in watch:
            if non_crypto_reason(sym, _fav_meta.get(sym)):     # crypto only: a stock/forex favorite is never scanned
                continue
            if sym not in prices:
                _bad_symbols[sym] = time.time() + 300      # not listed on MEXC Futures (any more); retried in 5 min
            if is_bad(sym):
                bad_n += 1
            elif sym in prices:
                targets[sym] = {"symbol": sym, "price": prices[sym]}
    for sym in held:
        if sym in prices and sym not in targets:
            targets[sym] = {"symbol": sym, "price": prices[sym]}
    watch_set = set(watch)
    # open positions first, then your favorites (watchlist order), then everything else
    ordered = sorted(targets, key=lambda s_: 0 if s_ in held else (1 if s_ in watch_set else 2))

    # ---- fetch phase: only symbols whose cached candle data is due, within a per-scan budget.
    # Downloads run in a few parallel workers, but every request still passes the shared rate gate.
    stats = {"fetched": 0, "errors": 0, "rate_limited": False}
    budget = SYSTEM_KLINE_BUDGET if mode == "system" else KLINE_BUDGET
    due = []
    for sym in ordered:
        entry = _candle_cache.get(sym)
        if entry and time.time() < entry["next_due"]:
            continue
        due.append(sym)
        if len(due) >= budget:
            break
    results = []
    if due:
        if rate_limit_active():
            stats["rate_limited"] = True
        else:
            def _fetch_one(sym_):
                try:
                    return sym_, fetch_candles(sym_, tf), None
                except Exception as e_:
                    return sym_, None, e_
            with ThreadPoolExecutor(max_workers=max(1, min(FETCH_WORKERS, len(due)))) as pool:
                results = list(pool.map(_fetch_one, due))
    for sym, candles, err in results:
        entry = _candle_cache.get(sym)
        if err is not None:
            if isinstance(err, RateLimited):
                if not stats["rate_limited"]:
                    log.warning("MEXC rate limit hit (%s). Pausing kline requests for %ss; open positions are still protected by SL.",
                                err.code, int(RATE_LIMIT_COOLDOWN))
                stats["rate_limited"] = True
            elif isinstance(err, MexcError) and err.code in (600, 1001, 511):
                # MEXC refuses klines for this contract: skip it for a while
                _bad_symbols[sym] = time.time() + BAD_SYMBOL_TTL
                _candle_cache.pop(sym, None)
                log.info("Skipping %s for %dh: MEXC returned code %s for its candles", sym, BAD_SYMBOL_TTL // 3600, err.code)
            else:
                stats["errors"] += 1
                _candle_cache[sym] = {**(entry or {"closed": [], "last_start": None, "evaluated": None}),
                                      "next_due": time.time() + 30}
                log.warning("Candle fetch failed for %s: %s", sym, err)
            continue
        stats["fetched"] += 1
        now = time.time()
        # Last item may still be forming. Only candles whose interval already ended count.
        closed = [x for x in candles if x["time"] + sec + CANDLE_SETTLE_SECONDS <= now][-200:]
        if len(closed) < min_candles:
            # brand-new listing with too little history: checked again every candle until it has enough
            _candle_cache[sym] = {"closed": [], "last_start": None, "evaluated": None, "next_due": now + sec}
            continue
        last_start = closed[-1]["time"]
        prev_eval = entry["evaluated"] if entry else None
        # The next candle closes at last_start + 2 * candle length (+ settle time); until then there is nothing new to fetch.
        # If MEXC has not published it yet, next_due is already in the past and we simply retry next scan.
        _candle_cache[sym] = {"closed": closed, "last_start": last_start, "evaluated": prev_eval,
                              "next_due": last_start + 2 * sec + CANDLE_SETTLE_SECONDS + 1}

    # Expire ARMED 15m setups on every scan; a later 1m cross cannot reuse stale confirmation.
    with db() as c:
        c.execute("DELETE FROM armed_setups WHERE expires_at < ?", (int(time.time()),))

    # ---- evaluate phase: only when a new closed candle arrived (cached data is never re-evaluated)
    # On every process boot, baseline each symbol's latest completed candle without
    # executing it. A fresh crossover must close AFTER this boot baseline and after
    # the configurable synchronization window. This is an execution gate only; EMA
    # calculations and normal post-startup signal timing are unchanged.
    for sym in ordered:
        entry = _candle_cache.get(sym)
        if not entry or entry["last_start"] is None or entry["evaluated"] == entry["last_start"]:
            continue
        try:
            closed = entry["closed"]
            latest_candle_time = int(closed[-1]["time"])
            signal_id_base = f"{sym}:{latest_candle_time}"
            if live_exchanges.REQUESTED and sym not in _STARTUP_BASELINED:
                _STARTUP_BASELINED.add(sym)
                entry["evaluated"] = entry["last_start"]
                log.warning("STARTUP BASELINE symbol=%s candle=%s boot=%s signal_id=%s:<side>; historical candle suppressed",
                            sym, latest_candle_time, _STARTUP_BOOT_ID, signal_id_base)
                continue
            if not startup_window_ready or (live_exchanges.REQUESTED and not _STARTUP_EXCHANGE_READY):
                entry["evaluated"] = entry["last_start"]
                why_start = "SYNC_WINDOW" if not startup_window_ready else "LIVE_EXCHANGE_SYNC_FAILED"
                log.warning("ENTRY BLOCKED startup_state=%s elapsed=%.1fs required=%ss symbol=%s candle=%s signal_id=%s:%s:<side> boot=%s",
                            why_start, startup_elapsed, STARTUP_SYNC_SECONDS, sym, latest_candle_time,
                            signal_id_base, "LONG|SHORT", _STARTUP_BOOT_ID)
                continue
            # Keep Wyckoff RANGE and swing-extreme monitoring active on every newly closed 1m scan candle.
            # This is advisory only; it never blocks the EMA cascade or changes position exits.
            try:
                log_wyckoff_monitor(sym, as_of=int(closed[-1]["time"]) + SIGNAL_TFS["Min5"][0])
            except RateLimited:
                raise
            except Exception as wy_exc:
                log.debug("Wyckoff monitor unavailable for %s: %s", sym, wy_exc)
            # Refresh 15m setup ARMED state independently of whether a 1m EMA cross fires.
#             # This keeps the higher-timeframe event lifecycle synchronized with the 1m trigger.
#             try:
#                 m15_arm = fetch_closed_candles(sym, setup_tf(), 120, as_of=int(closed[-1]["time"]) + SIGNAL_TFS["Min1"][0])   # never newer than the 1m signal close
#                 for arm_side in ("LONG", "SHORT"):
#                     existing_arm = _get_armed_setup(sym, arm_side)
#                     if existing_arm and _armed_setup_invalidated(existing_arm, m15_arm, arm_side):
#                         _delete_armed_setup(sym, arm_side)
#                         existing_arm = None
#                     arm_ok, _arm_note, arm_levels = mtf_15m_setup_confirm(m15_arm, arm_side)
#                     if arm_ok and arm_levels:
#                         _save_armed_setup(sym, arm_side, arm_levels, arm_levels.get("event_time", m15_arm[-1]["time"]))
#             except RateLimited:
#                 raise
#             except Exception as arm_exc:
#                 log.debug("15m ARMED refresh unavailable for %s: %s", sym, arm_exc)
            closes = [x["close"] for x in closed]
            e5, e10 = ema(closes, fast), ema(closes, slow)       # e5 = fast EMA, e10 = slow EMA (periods set in Settings)
            if break_on:
                trig_tf = TRADE_STYLES[get_trade_style()][3]
                live_x = None
                if trig_tf != BREAK_TF:        # higher-timeframe cross, read live on its forming candle (no candle close needed)
                    try:
                        htf = fetch_candles(sym, trig_tf, 60)
                        _live_rel[sym], live_x = live_cross(_live_rel.get(sym), htf, fast, slow)
                    except RateLimited:
                        raise
                    except Exception as e_:
                        log.warning("Live %s cross unavailable for %s: %s", SIGNAL_TFS[trig_tf][1], sym, e_)
                pend, cross, fire = ema100_break_step(_break_pending.get(sym), closed, fast, slow, sec,
                                                      cross_override=(trig_tf != BREAK_TF), cross=live_x)
                if pend: _break_pending[sym] = pend
                else: _break_pending.pop(sym, None)
                if len(e5) >= 1 and len(e10) >= 1:
                    if cross:
                        with db() as c_:
                            cur_ = c_.execute("SELECT side FROM positions WHERE symbol=?", (sym,)).fetchone()
                        if cur_ and cur_["side"] != cross:
                            handle_signal(sym, cross, closed, e5[-1], e10[-1],
                                          block_note=f"EMA {fast}/{slow} cross seen on {SIGNAL_TFS[trig_tf][1]}, waiting for the 1m close beyond EMA{BREAK_EMA}")
                    if fire:
                        handle_signal(sym, fire, closed, e5[-1], e10[-1],
                                      extra_note=f"1m EMA{BREAK_EMA} break after the live {SIGNAL_TFS[trig_tf][1]} EMA {fast}/{slow} cross")
            elif len(e5) >= 2 and len(e10) >= 2:
                prev5, curr5 = e5[-2], e5[-1]
                prev10, curr10 = e10[-2], e10[-1]
                signal = None
                if prev5 <= prev10 and curr5 > curr10:
                    signal = "LONG"
                elif prev5 >= prev10 and curr5 < curr10:
                    signal = "SHORT"
                t_close = int(closed[-1]["time"]) + SIGNAL_TFS["Min5"][0]
                with db() as c_:
                    has_pos = c_.execute("SELECT 1 FROM positions WHERE symbol=?", (sym,)).fetchone()
                _sync_pending.pop(sym, None)
                if signal:
                    # A signal is actionable only after the 5m candle has fully closed.
                    handle_signal(sym, signal, closed, curr5, curr10,
                                  extra_note="Pure confirmed 5m EMA crossover entry; no 1m/3m/1h entry filters")
            entry["evaluated"] = entry["last_start"]
        except RateLimited:
            stats["rate_limited"] = True       # retried on a later scan, same candle
        except Exception as e:
            log.warning("Signal processing failed for %s (will retry this candle): %s", sym, e)

    for sym in list(_candle_cache):
        if sym not in targets:
            del _candle_cache[sym]
            _break_pending.pop(sym, None); _live_rel.pop(sym, None); _sync_pending.pop(sym, None)
            _wyckoff_warning_state.pop(sym, None)
            for cache_key in [k for k in _wyckoff_candle_cache if k[0] == sym]:
                _wyckoff_candle_cache.pop(cache_key, None)
    states = [scan_state_of(x) for x in targets]
    SCAN_STATE.update(fetched=stats["fetched"], errors=stats["errors"], cached=len(_candle_cache),
                      rate_limited=stats["rate_limited"], skipped_symbols=len(_bad_symbols), mode=mode,
                      universe=len(targets) + (0 if mode == "system" else bad_n), scanning=states.count("OK"),
                      queued=states.count("WAIT"), no_candles=bad_n,
                      targets=list(targets)[:60] if mode == "system" else [], sys_source=strat["sys_source"], configured_limit=(scan_limit if mode == "system" else len(watch)), eligible_universe=len(targets))
    return list(targets)

def worker():
    SCAN_STATE["running"] = True
    while True:
        started = time.time()
        try:
            top = scan_once()
            SCAN_STATE.update(last_ok=now_iso(), last_error=None, top_count=len(top),
                              last_duration=round(time.time() - started, 2))
            try:      # a logging problem must never be treated as a failed scan or kill the worker
                log.info("Scanner updated [%s]: %d coins | fetched %d, cached %d, errors %d, skipped %d%s | %.1fs",
                         CURRENT_TF.get("label", "?"), len(top), SCAN_STATE.get("fetched", 0), SCAN_STATE.get("cached", 0),
                         SCAN_STATE.get("errors", 0), SCAN_STATE.get("skipped_symbols", 0),
                         " | RATE-LIMITED" if SCAN_STATE.get("rate_limited") else "", time.time() - started)
            except Exception:
                pass
        except Exception as e:
            SCAN_STATE["last_error"] = str(e)
            log.exception("Scanner cycle failed")
        time.sleep(min(SCAN_INTERVAL, 5) if SCAN_STATE.get("mode") == "system" else SCAN_INTERVAL)

def acquire_scanner_lock():
    """Only one process may run the scanner (protects against multiple uvicorn workers)."""
    global _scanner_lock_fh
    try:
        import fcntl
    except ImportError:          # non-Linux dev machine
        return True
    _scanner_lock_fh = open(DB_PATH + ".scanner.lock", "w")
    try:
        fcntl.flock(_scanner_lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        log.warning("Another process already runs the scanner; this one will only serve the API.")
        return False


# ---------------------------------------------------------------- app
@asynccontextmanager
async def lifespan(app_):
    init_db()
    lev_now = get_leverage()
    if STOP_LOSS_PCT > 0 and STOP_LOSS_PCT / 100 >= 1 / lev_now - MAINT_MARGIN_RATE:
        log.warning("STOP_LOSS_PCT=%s is beyond the simulated liquidation distance at %sx; liquidation will hit first.",
                    STOP_LOSS_PCT, lev_now)
    if not DASHBOARD_PASSWORD:
        log.warning("DASHBOARD_PASSWORD is not set: the dashboard and API are publicly readable.")
    if os.getenv("DISABLE_BACKGROUND_BOT", "false").lower() != "true" and acquire_scanner_lock():
        threading.Thread(target=worker, daemon=True, name="paper-scanner").start()
        threading.Thread(target=bias_worker, daemon=True, name="bias-favorites").start()
        threading.Thread(target=limit_worker, daemon=True, name="limit-orders").start()
        threading.Thread(target=sl_watchdog_worker, daemon=True, name="sl-watchdog").start()
    yield

app = FastAPI(title="EEYHYDRO Paper Bot", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=800)      # market lists / candles shrink ~5x on mobile data

# Front-end files may live in ./static/ OR sit next to app.py (flat upload). Only these names are ever served,
# so app.py, render.yaml, the database etc. can never be downloaded.
STATIC_FILES = {"index.html", "sw.js", "manifest.webmanifest",
                "icon-192.png", "icon-512.png", "icon-maskable-192.png", "icon-maskable-512.png"}
STATIC_TYPES = {"manifest.webmanifest": "application/manifest+json", "sw.js": "application/javascript"}

def find_static(name):
    if name not in STATIC_FILES:
        return None
    for folder in (os.path.join(APP_DIR, "static"), APP_DIR):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None

@app.get("/static/{name}")
def static_file(name: str):
    path = find_static(name)
    if not path:
        return Response("Not found", status_code=404)
    return FileResponse(path, media_type=STATIC_TYPES.get(name))

PUBLIC_PATHS = {"/health", "/manifest.webmanifest", "/sw.js", "/login", "/logout",
                "/static/icon-192.png", "/static/icon-512.png",
                "/static/icon-maskable-192.png", "/static/icon-maskable-512.png"}

# ---- Login: a real login page + signed session cookie (no browser Basic-auth popup, works inside the installed PWA).
# HTTP Basic credentials in the Authorization header are still accepted for scripts (curl -u admin:PASSWORD ...), but the server
# never sends a WWW-Authenticate challenge any more, so the browser never shows its own login popup.
SESSION_COOKIE = "eey_session"
SESSION_DAYS = 30
_login_fails = {}          # ip -> [count, first_failure_epoch]; 5 wrong passwords in 5 minutes lock that IP for 5 minutes

def _parse_extra_users(raw):
    """DASHBOARD_EXTRA_USERS="kapatid:pass1,friend:pass2" -> {"kapatid": "pass1", ...}. They share the SAME paper account."""
    out = {}
    for part in str(raw or "").split(","):
        user, sep, pw = part.strip().partition(":")
        if sep and user.strip() and pw:
            out[user.strip()] = pw
    return out

EXTRA_USERS = _parse_extra_users(os.getenv("DASHBOARD_EXTRA_USERS", ""))

def _creds():
    d = dict(EXTRA_USERS)
    d[DASHBOARD_USER] = DASHBOARD_PASSWORD        # the main user always wins
    return d

def _check_login(user, pw):
    good = _creds().get(user)
    return good is not None and hmac.compare_digest(pw.encode(), good.encode())

def _session_key(user, password):
    # Changing a user's password (or removing the user) invalidates that user's sessions.
    return hashlib.sha256(("eey-session|%s|%s" % (user, password)).encode()).digest()

def make_session_token(now=None, user=None):
    user = user or DASHBOARD_USER
    exp = int(now if now is not None else time.time()) + SESSION_DAYS * 86400
    payload = base64.urlsafe_b64encode(("%d|%s" % (exp, user)).encode()).decode().rstrip("=")
    sig = hmac.new(_session_key(user, _creds().get(user, "")), payload.encode(), hashlib.sha256).hexdigest()
    return "%s.%s" % (payload, sig)

def valid_session_token(token, now=None):
    try:
        payload, _, sig = str(token or "").partition(".")
        exp_s, _, user = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().partition("|")
        pw = _creds().get(user)
        if pw is None:
            return False
        good = hmac.new(_session_key(user, pw), payload.encode(), hashlib.sha256).hexdigest()
        return int(exp_s) > (now if now is not None else time.time()) and hmac.compare_digest(sig, good)
    except Exception:
        return False

def _client_ip(request):
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")) or "?"

def _is_https(request):
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"

def _login_locked(ip, now=None):
    now = now if now is not None else time.time()
    rec = _login_fails.get(ip)
    if not rec:
        return False
    if now - rec[1] > 300:
        _login_fails.pop(ip, None)
        return False
    return rec[0] >= 5

def _basic_ok(header):
    if not header.lower().startswith("basic "):
        return False
    try:
        user, _, pw = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        return _check_login(user, pw)
    except Exception:
        return False

LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#060D13"><meta name="robots" content="noindex">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><meta name="apple-mobile-web-app-title" content="EEYHYDRO">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;700&family=Chakra+Petch:wght@600;700&display=swap"><link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/static/icon-192.png?v=55"><link rel="icon" href="/static/icon-192.png?v=55">
<title>EEYHYDRO · Sign in</title>
<style>
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{background:#060d13;color:#e6f0f6;font-family:"Space Grotesk",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;display:flex;align-items:center;justify-content:center;padding:max(16px,env(safe-area-inset-top)) 16px max(16px,env(safe-area-inset-bottom))}
.box{width:100%;max-width:380px;background:#0b151d;border:1px solid #172836;border-radius:18px;padding:28px 22px}
.logo{display:block;width:64px;height:64px;border-radius:16px;margin:0 auto 14px}
h1{font-family:"Chakra Petch",system-ui,sans-serif;letter-spacing:.08em;font-size:22px;margin:0 0 4px;text-align:center}p.sub{margin:0 0 20px;text-align:center;color:#8392a8;font-size:13px}
label{display:block;font-size:12px;color:#8392a8;margin:12px 0 6px}
input{width:100%;min-height:48px;border-radius:12px;border:1px solid #202b3b;background:#0b111a;color:#edf3fb;padding:0 14px;font-size:16px;outline:none}
input:focus{border-color:#22d3ee}
button{width:100%;min-height:50px;margin-top:20px;border:0;border-radius:12px;background:linear-gradient(110deg,#22d3ee,#3b82f6);color:#03141c;font-weight:800;font-size:16px;cursor:pointer}
.err{margin:14px 0 0;padding:10px 12px;border-radius:10px;background:rgba(255,84,112,.12);color:#ff8da0;font-size:13px}
</style></head><body>
<form class="box" method="post" action="/login" autocomplete="on">
<img class="logo" src="/static/icon-192.png?v=55" alt="">
<h1>EEYHYDRO</h1><p class="sub">Paper trading terminal · sign in</p>
%ERROR%
<label for="u">Username</label><input id="u" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required value="%USER%">
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required %AUTOFOCUS%>
<button type="submit">Sign in</button>
</form></body></html>"""

def login_page(error="", user=""):
    html = (LOGIN_HTML.replace("%ERROR%", '<div class="err" role="alert">%s</div>' % _html_escape(error) if error else "")
            .replace("%USER%", _html_escape(user, quote=True)).replace("%AUTOFOCUS%", "autofocus" if user else ""))
    return html

@app.middleware("http")
async def basic_auth(request: Request, call_next):
    path = request.url.path
    if not DASHBOARD_PASSWORD or path in PUBLIC_PATHS:
        return await call_next(request)
    if valid_session_token(request.cookies.get(SESSION_COOKIE)) or _basic_ok(request.headers.get("authorization", "")):
        return await call_next(request)
    # Not signed in. Pages go to the login page; API calls get a plain 401 (NO WWW-Authenticate header, so no browser popup).
    if request.method in ("GET", "HEAD") and not path.startswith("/api/") and "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/login", status_code=302)
    return JSONResponse({"error": "Login required", "login": "/login"}, status_code=401, headers={"X-Login-Required": "1"})

@app.get("/login", response_class=HTMLResponse)
def login_get(request: Request):
    if not DASHBOARD_PASSWORD or valid_session_token(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(login_page(), headers={"Cache-Control": "no-store"})

@app.post("/login")
async def login_post(request: Request):
    if not DASHBOARD_PASSWORD:
        return RedirectResponse("/", status_code=303)
    ip = _client_ip(request)
    if _login_locked(ip):
        return HTMLResponse(login_page("Too many wrong attempts. Try again in a few minutes."), status_code=429, headers={"Cache-Control": "no-store"})
    try:
        form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    except Exception:
        form = {}
    user = (form.get("username") or [""])[0].strip()
    pw = (form.get("password") or [""])[0]
    if _check_login(user, pw):
        _login_fails.pop(ip, None)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(SESSION_COOKIE, make_session_token(user=user), max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=_is_https(request), path="/")
        return resp
    rec = _login_fails.get(ip)
    now = time.time()
    _login_fails[ip] = [1, now] if (not rec or now - rec[1] > 300) else [rec[0] + 1, rec[1]]
    return HTMLResponse(login_page("Wrong username or password.", user), status_code=401, headers={"Cache-Control": "no-store"})

@app.post("/logout")
async def logout_post():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp

@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    # Does NOT call MEXC, so a MEXC outage will not make Render restart the service.
    return {"ok": True, "mode": "PAPER", "scanner": SCAN_STATE, "server_time": now_iso()}

@app.get("/manifest.webmanifest")
def manifest():
    path = find_static("manifest.webmanifest")
    if not path:
        return Response("Not found", status_code=404)
    return FileResponse(path, media_type="application/manifest+json")

@app.get("/sw.js")
def service_worker():
    path = find_static("sw.js")
    if not path:
        return Response("Not found", status_code=404)
    return FileResponse(path, media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

@app.get("/", response_class=HTMLResponse)
def home():
    path = find_static("index.html")
    if not path:
        return HTMLResponse("index.html not found next to app.py or in ./static/", status_code=500)
    with open(path, encoding="utf-8") as f:
        return f.read()

def scan_state_of(sym):
    """OK = candles downloaded and being evaluated, SKIP = MEXC has no candles for it, WAIT = queued."""
    if is_bad(sym):
        return "SKIP"
    e = _candle_cache.get(sym)
    if e and e.get("last_start"):
        return "OK"
    return "WAIT"

BLOCK_LABELS = {"BTC_MISMATCH": "BTC Direction Mismatch", "BTC_NEUTRAL": "BTC Direction Mismatch", "BTC_UNAVAILABLE": "BTC Data Unavailable",
                "SUPERTREND_MISMATCH": "Supertrend Mismatch", "SUPERTREND_UNAVAILABLE": "Supertrend Data Unavailable",
                "POSITION_ACTIVE": "Active position / entry lock", "STRICT_LOCK": "Strict lock (waiting for opposite cross)", "ENTRY_NOT_OPENED": "Entry not opened", "FILTER_BLOCKED": "Other filter"}

def market_filter_payload(fs=None):
    """Dashboard block: BTC bias, Supertrend status, last EMA crossover and the entry permission. Reads cached state only (no MEXC calls)."""
    fs = fs or get_filter_settings()
    st_ = get_strategy()
    b = btc_snapshot()
    if not fs["btc_filter"]:
        b["bias"], b["allows"] = "OFF", "ALL"
    d = dict(LAST_DECISION)
    d["block_label"] = BLOCK_LABELS.get(d.get("code"), "") if d.get("allowed") is False else ""
    sc = SCAN_STATE
    return {"btc_filter": fs["btc_filter"], "btc_timeframe": fs["btc_timeframe"], "btc_label": SIGNAL_TFS[fs["btc_timeframe"]][1],
            "btc_bias": b["bias"], "btc_allows": b["allows"], "btc_error": b.get("error") if b["bias"] == "UNAVAILABLE" else None,
            "btc_supertrend": b.get("supertrend"), "btc_ema": [BTC_EMA_FAST, BTC_EMA_SLOW],
            "btc_ema_values": [b.get("ema_fast"), b.get("ema_slow")], "btc_close": b.get("close"),
            "btc_candle": b.get("candle"), "btc_checked_at": b.get("checked_at"),
            "supertrend_filter": fs["supertrend_filter"], "supertrend_timeframe": sc.get("supertrend_timeframe"),
            "supertrend_status": (sc.get("supertrend_direction") if fs["supertrend_filter"] else "OFF"),
            "ema_fast": st_["fast"], "ema_slow": st_["slow"], "decision": d}

MAJORS = ("BTC_USDT", "ETH_USDT", "SOL_USDT")

@app.get("/api/status")
def status():
    try:
        rows, market_error, majors, tmap = [], None, [], {}
        try:
            tickers_, market_error = fetch_tickers_for_dashboard()
            for t in tickers_:
                tmap[t.get("symbol")] = t
                if t.get("symbol") in MAJORS:
                    try:
                        majors.append({"symbol": t["symbol"], "price": float(t.get("lastPrice", 0)),
                                       "change_pct": float(t.get("riseFallRate", 0)) * 100})
                    except Exception:
                        pass
                if not str(t.get("symbol", "")).endswith("_USDT"):
                    continue
                try:
                    turnover = float(t.get("amount24", 0))
                    price = float(t.get("lastPrice", 0))
                    change = float(t.get("riseFallRate", 0))
                    if turnover >= MIN_TURNOVER and price > 0:
                        rows.append({"symbol": t["symbol"], "price": price,
                                     "change_pct": change * 100, "turnover": turnover})
                except Exception:
                    pass
            rows.sort(key=lambda x: x["change_pct"], reverse=True)
            rows = rows[:TOP_N]
            majors.sort(key=lambda m: MAJORS.index(m["symbol"]))
        except Exception as e:           # account data is still shown if MEXC is down; the dashboard shows this message
            market_error = describe_market_error(e)
        wl, tf = get_config()
        scan_mode_ = get_mode()       # NOT "mode": that name is reused below for PAPER/LIVE/MIXED and used to overwrite the scanner mode
        watch_rows = []
        for s_ in wl:
            row = {"symbol": s_, "scan": scan_state_of(s_), "listed": s_ in tmap}
            t = tmap.get(s_)
            if t:
                try:
                    row.update(price=float(t.get("lastPrice", 0)), change_pct=float(t.get("riseFallRate", 0)) * 100,
                               turnover=float(t.get("amount24", 0)))
                except Exception:
                    pass
            row["bias"] = cached_bias(s_)
            watch_rows.append(row)
        acct = get_account()
        positions = get_positions()
        strat = get_strategy()
        trail_ts = get_trail_settings()
        for p in positions:
            t_ = tmap.get(p["symbol"])
            try:
                mark = float(t_.get("lastPrice", 0)) if t_ else 0.0
            except (TypeError, ValueError):
                mark = 0.0
            if mark > 0 and p["entry"] > 0:             # live PnL for the dashboard; the scanner stores the same formula
                p["unrealized_pnl"] = max(calc_pnl(p["side"], p["entry"], p["qty"], mark), -p["margin"])
            p["mark_price"] = mark if mark > 0 else None
            p["sl_price"] = p["sl_level"] if p.get("sl_level") is not None else sl_price(p["side"], p["entry"])
            p["tp_price"] = p["tp_price"] if p.get("tp_price") is not None else tp_price(p["side"], p["entry"], strat)
            p["liq_price"] = liq_price(p["side"], p["entry"], p["leverage"])
            p["trail_arm"], p["trail_price"] = trail_levels(p["side"], p["entry"], p.get("peak"), trail_ts)
            p["trail_status"] = trail_status(p["side"], p["entry"], p.get("peak"), trail_ts)
            p["roi_pct"] = (float(p["unrealized_pnl"]) / p["margin"] * 100) if p["margin"] else 0.0
        unrealized = sum(float(p["unrealized_pnl"]) for p in positions)
        reserved = sum(float(p["margin"]) for p in positions)
        live_count = sum(1 for p in positions if p.get("live"))
        mode = "MIXED" if live_count and live_count < len(positions) else ("LIVE" if live_count else "PAPER")
        live_bal = live_exchanges.balance() if live_exchanges.REQUESTED else None
        live_pos = live_exchanges.positions() if live_exchanges.REQUESTED else None
        # LIVE is fail-closed: never substitute the local PAPER seed or stale cached
        # account values when either exchange balance or position synchronization fails.
        live_ok = bool(live_exchanges.REQUESTED and live_bal and live_bal.get("ok") and
                       live_bal.get("total") is not None and live_pos and live_pos.get("ok"))
        if live_ok:
            live_items = live_pos.get("items", [])
            unrealized = sum(float(x.get("pnl") or 0) for x in live_items)
            reserved = sum(float(x.get("margin") or 0) for x in live_items)
            mode = "LIVE" if live_items else "LIVE READY"
            live_balance_value = live_bal.get("free")
            live_equity_value = live_bal.get("total")
            live_realized_value = live_bal.get("realized")
        elif live_exchanges.REQUESTED:
            mode = "LIVE DATA UNAVAILABLE"
            live_balance_value = live_equity_value = live_realized_value = None
            unrealized = reserved = None
        else:
            live_balance_value = acct["balance"]
            live_equity_value = acct["balance"] + reserved + unrealized
            live_realized_value = acct["realized_pnl"]
        return {"live_balance": live_bal, "live_positions": live_pos, "mode": mode,
                "balance": live_balance_value,
                "equity": live_equity_value,
                "realized_pnl": live_realized_value, "cumulative_pnl": (live_bal.get("cumulative_pnl") if live_ok else None), "unrealized_pnl": unrealized,
                "used_margin": reserved, "account_data_status": ("LIVE DATA UNAVAILABLE" if live_exchanges.REQUESTED and not live_ok else "LIVE SYNCED" if live_exchanges.REQUESTED else "PAPER"), "leverage": get_leverage(), "leverage_max": LEVERAGE_MAX, "maint_margin_rate": MAINT_MARGIN_RATE, "stop_loss_pct": STOP_LOSS_PCT,
                "fee_rate": TAKER_FEE_RATE, "trail": trail_ts,
                "filters": {"legacy_filters": "DISABLED", "mtf_cascade": "PURE 5m EMA cross entry / 15m primary + 30m fallback exit; 1m, 3m and 1h entry filters OFF"}, "max_open_positions": MAX_OPEN_POSITIONS,
                "top_gainers": rows, "positions": positions, "limit_orders": limit_orders_list(), "market_error": market_error, "stats": trade_stats(),
                "market_status": {"ok": market_error is None, "error": market_error, "fails": _ticker_state["fails"],
                                  "last_ok_age": (round(time.time() - _ticker_state["ok_at"], 1) if _ticker_state["ok_at"] else None)},
                "mtf_strategy": {"ema_fast": strat["fast"], "ema_slow": strat["slow"], "entry_tf": "5m", "chart_tf": "1m", "direction_tf": None, "entry_sync_tf": None, "entry_sync_enabled": False, "wyckoff_monitor_tfs": ["5m", "15m", "1h"], "wyckoff_warning_only": True, "wyckoff_entry_required": False, "exit_tf": "15m", "fallback_exit_tf": "30m", "macro_tf": "1h monitor-only", "setup_tf": "5m", "entry_requires_closed_cross": True, "opposite_1m": "DISPLAY_ONLY", "exit_requires_confirmed_opposite_cross": True, "require_setup_tf_ema_alignment": False, "setup_logic": "pure confirmed 5m EMA2/4 crossover entry; no 1m/3m/1h entry filters; 15m primary / 30m fallback opposite-cross exit; 1m and 1h monitor-only", "volume_multiplier": WYCKOFF_VOLUME_MULT, "allow_breakout": ALLOW_BREAKOUT_SETUP},
                "market_filter": market_filter_payload(), "majors": majors, "scanner": SCAN_STATE, "top_n": TOP_N, "watchlist": watch_rows,
                "settings": {"watchlist": wl, "timeframe": tf, "tf_label": SIGNAL_TFS[tf][1], "max": WATCH_MAX,
                             "scan_mode": scan_mode_, "timeframes": [[k, v[1]] for k, v in SIGNAL_TFS.items()],
                             **strategy_payload(strat), "filters": get_filter_settings(), "wyckoff_zones": get_wyckoff_zone_settings()},
                "margin_per_trade": MARGIN_PER_TRADE,
                "live": {"requested": live_exchanges.REQUESTED, "blocked": live_exchanges.blocked_reason(), "exchange": live_exchanges.EXCHANGE,
                         "margin": live_exchanges.MARGIN, "max_leverage": live_exchanges.MAX_LEVERAGE,
                         "max_positions": live_exchanges.MAX_POSITIONS},
                "watchdog": WATCHDOG_STATE,
                "ema_4h_filter": {"enabled": EMA_4H_FILTER, **ema_4h_periods_info()},
                "mtf_exit_config": {"entry_tf": "Min5", "primary_exit_tf": "Min15", "fallback_exit_tf": "Min30",
                                    "five_minute_exit_enabled": False, "four_hour_entry_filter_enabled": EMA_4H_FILTER,
                                    "exit_rule": "confirmed closed opposite EMA cross after position opened"},
                "server_time": now_iso()}
    except Exception as e:
        return JSONResponse({"error": str(e), "mode": "PAPER"}, status_code=503)

_chart_cache = {}
_chart_lock = threading.Lock()
_chart_key_locks = {}
CHART_INTERVALS = {"Min1": 60, "Min3": 180, "Min5": 300, "Min15": 900, "Min30": 1800, "Min60": 3600, "Hour4": 14400, "Day1": 86400, "Week1": 604800, "Month1": 2592000}
CHART_FRESH = 2.0        # seconds a cached chart is served as-is
CHART_STALE = 600.0      # older than FRESH but younger than this: served instantly while a refresh runs in the background

def _build_chart(symbol, interval, limit):
    """Downloads candles for the chart. Min3 is built from Min1 because MEXC has no 3-minute interval."""
    sec = CHART_INTERVALS[interval]
    base = "Min1" if interval == "Min3" else interval
    start = int(time.time()) - (limit + 2) * sec
    raw = normalize_klines(fetch_klines(symbol, base, start=start, priority=True))
    raw.sort(key=lambda x: x["time"])
    candles = aggregate_candles(raw, sec) if interval == "Min3" else raw
    candles = candles[-limit:]
    return {"symbol": symbol, "interval": interval, "seconds": sec,
            "candles": [{"time": c["time"], "open": c["open"], "high": c["high"], "low": c["low"],
                         "close": c["close"], "vol": c["vol"]} for c in candles]}

def _chart_refresh(key):
    """Single-flight refresh: concurrent viewers of the same chart share ONE MEXC request."""
    with _chart_lock:
        lk = _chart_key_locks.setdefault(key, threading.Lock())
    with lk:
        hit = _chart_cache.get(key)
        if hit and time.time() - hit[0] < CHART_FRESH:
            return hit[1]                      # somebody else just refreshed it while we waited
        payload = _build_chart(*key)
        with _chart_lock:
            _chart_cache[key] = (time.time(), payload)
            if len(_chart_cache) > 150:
                for k in sorted(_chart_cache, key=lambda k_: _chart_cache[k_][0])[:60]:
                    _chart_cache.pop(k, None)
                    _chart_key_locks.pop(k, None)
        return payload

def _chart_refresh_bg(key):
    try:
        _chart_refresh(key)
    except Exception as e:
        log.info("Background chart refresh failed for %s: %s", key, e)

def _chart_with_supertrend(payload, interval):
    fs = get_filter_settings()
    out = dict(payload)
    if fs["supertrend_filter"]:
        sec = CHART_INTERVALS[interval]
        closed = [c for c in out["candles"] if c["time"] + sec + CANDLE_SETTLE_SECONDS <= time.time()]
        out["supertrend"] = supertrend_series(closed, fs["supertrend_atr_period"], fs["supertrend_multiplier"])
        out["supertrend_enabled"] = True
    else:
        out["supertrend"] = []
        out["supertrend_enabled"] = False
    return out

BIAS_TFS = ("Min1", "Min5", "Min15", "Min60", "Hour4", "Day1")
BIAS_TTL = 120.0
_bias_cache, _bias_lock = {}, threading.Lock()

def compute_bias(symbol, priority=True):
    """Supertrend direction (closed candles, same ATR period / multiplier as the filter) on several timeframes.
    Bias: BULLISH when >= 2/3 of the readable timeframes are UP, BEARISH when >= 2/3 are DOWN, otherwise MIXED."""
    fs = get_filter_settings()
    now = time.time()
    rows = []
    for tf in BIAS_TFS:
        sec = SIGNAL_TFS[tf][0]
        try:
            raw = normalize_klines(fetch_klines(symbol, tf, start=int(now) - 300 * sec, priority=priority))
            raw.sort(key=lambda x: x["time"])
            closed = [c for c in raw if c["time"] + sec + CANDLE_SETTLE_SECONDS <= now]
            d = supertrend_direction(closed, fs["supertrend_atr_period"], fs["supertrend_multiplier"])
            rows.append({"tf": tf, "label": SIGNAL_TFS[tf][1], "direction": d or "WAIT"})
        except RateLimited:
            raise
        except Exception as e:
            rows.append({"tf": tf, "label": SIGNAL_TFS[tf][1], "direction": "N/A", "error": str(e)[:80]})
    ups = sum(r["direction"] == "UP" for r in rows); downs = sum(r["direction"] == "DOWN" for r in rows)
    known = ups + downs
    bias = "N/A" if not known else "BULLISH" if ups / known >= 2 / 3 else "BEARISH" if downs / known >= 2 / 3 else "MIXED"
    return {"symbol": symbol, "bias": bias, "up": ups, "down": downs, "timeframes": rows,
            "atr_period": fs["supertrend_atr_period"], "multiplier": fs["supertrend_multiplier"], "server_time": now_iso()}

BIAS_FAV_TTL = float(os.getenv("BIAS_FAVORITES_REFRESH_SECONDS", "600"))   # each favorite is refreshed at most this often
BIAS_FAV_PAUSE = float(os.getenv("BIAS_FAVORITES_PAUSE_SECONDS", "2"))     # pause between two coins (6 requests each, rate-gated)

def cached_bias(symbol, max_age=1800.0):
    hit = _bias_cache.get(symbol)
    if hit and time.time() - hit[0] <= max_age:
        d = hit[1]
        return {"bias": d["bias"], "up": d["up"], "down": d["down"], "age": int(time.time() - hit[0])}
    return None

def bias_worker():
    """Background: keeps the Multi-timeframe bias of your FAVORITES fresh, ONE coin at a time, through the same
    rate gate as the scanner and never while MEXC is rate-limiting. A coin is refreshed at most every BIAS_FAV_TTL s."""
    while True:
        try:
            pause = 15.0
            if not rate_limit_active():
                wl, _tf = get_config()
                due = [x for x in wl if not (_bias_cache.get(x) and time.time() - _bias_cache[x][0] < BIAS_FAV_TTL)]
                if due:
                    sym = due[0]
                    try:
                        data = compute_bias(sym, priority=False)
                        _bias_cache[sym] = (time.time(), data)
                    except Exception as e:
                        _bias_cache[sym] = _bias_cache.get(sym) or (time.time() - BIAS_FAV_TTL + 60, {"bias": "N/A", "up": 0, "down": 0})
                        log.info("Bias refresh failed for %s: %s", sym, e)
                    pause = BIAS_FAV_PAUSE
        except Exception:
            log.exception("bias worker")
        time.sleep(pause)

@app.get("/api/bias")
def api_bias(symbol: str):
    symbol = normalize_symbol(symbol)
    if not symbol:
        return JSONResponse({"error": "Invalid symbol"}, status_code=400)
    hit = _bias_cache.get(symbol)
    if hit and time.time() - hit[0] < BIAS_TTL:
        return hit[1]
    with _bias_lock:                      # one computation at a time (6 candle requests per coin)
        hit = _bias_cache.get(symbol)
        if hit and time.time() - hit[0] < BIAS_TTL:
            return hit[1]
        try:
            data = compute_bias(symbol)
        except Exception as e:
            if hit:
                return {**hit[1], "stale": True, "warning": describe_market_error(e)}
            return JSONResponse({"error": describe_market_error(e)}, status_code=503)
        _bias_cache[symbol] = (time.time(), data)
        return data

TREND_METER_SCALE_PCT = max(0.05, float(os.getenv("TREND_METER_SCALE_PCT", "0.6")))   # 4h EMA spread (%) that moves the meter ~76% to one side
_trend4h_cache, _trend4h_lock = {}, threading.Lock()

def ema_spread_series(closes, fast, slow):
    """EMA fast/slow spread in % for every candle where both EMAs exist; the last item belongs to the last candle."""
    ef, es = ema(closes, fast), ema(closes, slow)
    if not ef or not es:
        return []
    ef = ef[-len(es):]
    return [(f - sl_) / sl_ * 100.0 if sl_ else 0.0 for f, sl_ in zip(ef, es)]

def meter_green_pct(spread_pct):
    g = int(round(50 + 50 * math.tanh(spread_pct / TREND_METER_SCALE_PCT)))
    return min(100, max(0, g))

def compute_trend4h(symbol):
    """4h trend meter. `closed` = the closed-candle EMA state the entry filter uses. `live` also includes the forming 4h candle
    so the meter moves during the candle. green_pct/red_pct = 50 +/- 50*tanh(live EMA spread / scale).
    `reversal`: the meter touched an extreme in the last TREND_REVERSAL_LOOKBACK candles and is now turning back."""
    info = ema_4h_periods_info()
    fast, slow = info["fast"], info["slow"]
    now = time.time()
    sec = SIGNAL_TFS["Hour4"][0]
    raw = normalize_klines(fetch_klines(symbol, "Hour4", start=int(now) - 200 * sec, priority=True))
    raw.sort(key=lambda x: x["time"])
    closed = [c for c in raw if c["time"] + sec + CANDLE_SETTLE_SECONDS <= now]
    def spread(cs):
        sr = ema_spread_series([c["close"] for c in cs], fast, slow)
        return sr[-1] if sr else None
    def label(sp, eps=1e-9):
        return None if sp is None else "BULLISH" if sp > eps else "BEARISH" if sp < -eps else "NEUTRAL"
    sp_closed, sp_live = spread(closed), spread(raw)
    if sp_live is None:
        sp_live = sp_closed
    if sp_live is None:
        raise MarketDataError("not enough 4h candles")
    green = meter_green_pct(sp_live)
    tr = label(sp_closed)
    series = [meter_green_pct(v) for v in ema_spread_series([c["close"] for c in raw], fast, slow)[-(TREND_REVERSAL_LOOKBACK + 1):]]
    lim = TREND_REVERSAL_PCT
    rev_buy = rev_sell = False
    if TREND_REVERSAL and len(series) >= 2:
        rev_buy = tr == "BEARISH" and min(series) <= lim and series[-1] > series[-2]
        rev_sell = tr == "BULLISH" and max(series) >= 100 - lim and series[-1] < series[-2]
    return {"symbol": symbol, "fast": fast, "slow": slow, "filter_enabled": EMA_4H_FILTER,
            "closed": {"trend": tr, "spread_pct": None if sp_closed is None else round(sp_closed, 4)},
            "live": {"trend": label(sp_live), "spread_pct": round(sp_live, 4), "score": round(math.tanh(sp_live / TREND_METER_SCALE_PCT), 4)},
            "green_pct": green, "red_pct": 100 - green,
            "reversal": {"enabled": TREND_REVERSAL, "limit_pct": lim, "lookback": TREND_REVERSAL_LOOKBACK,
                         "buy": rev_buy, "sell": rev_sell, "series": series},
            "buy_allowed": (tr != "BEARISH" or rev_buy) if tr else False,
            "sell_allowed": (tr != "BULLISH" or rev_sell) if tr else False,
            "price": raw[-1]["close"] if raw else None, "server_time": now_iso()}

def get_trend4h(symbol, max_age=15.0):
    """Cached (15 s) meter for one coin. Raises on market-data errors; a stale value is returned if one exists."""
    hit = _trend4h_cache.get(symbol)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    with _trend4h_lock:
        hit = _trend4h_cache.get(symbol)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        try:
            data = compute_trend4h(symbol)
        except Exception as e:
            if hit:
                return {**hit[1], "stale": True, "warning": describe_market_error(e)}
            raise
        _trend4h_cache[symbol] = (time.time(), data)
        return data

@app.get("/api/trend4h")
def api_trend4h(symbol: str = "BTC_USDT"):
    symbol = normalize_symbol(symbol)
    if not symbol:
        return JSONResponse({"error": "Invalid symbol"}, status_code=400)
    try:
        return get_trend4h(symbol)
    except Exception as e:
        return JSONResponse({"error": describe_market_error(e)}, status_code=503)

@app.get("/api/klines")
def api_klines(symbol: str, interval: str = "Min3", limit: int = 300):
    """Candles for the chart.
    - fresh cache (<2s): returned as is
    - stale cache (<10 min): returned INSTANTLY (with "age" in seconds) while a refresh runs in the background
    - otherwise one MEXC request, shared by everybody who asks for the same chart at the same time.
    Chart requests skip the scanner's request queue, so a chart never waits behind a scan."""
    if not SYMBOL_RE.match(symbol) or interval not in CHART_INTERVALS:
        return JSONResponse({"error": "bad symbol or interval"}, status_code=400)
    limit = max(30, min(limit, 500))
    key = (symbol, interval, limit)
    with _chart_lock:
        hit = _chart_cache.get(key)
    if hit:
        age = time.time() - hit[0]
        if age < CHART_FRESH:
            return {**_chart_with_supertrend(hit[1], interval), "age": round(age, 1)}
        if age < CHART_STALE:
            threading.Thread(target=_chart_refresh_bg, args=(key,), daemon=True).start()
            return {**_chart_with_supertrend(hit[1], interval), "age": round(age, 1)}
    try:
        payload = _chart_refresh(key)
    except RateLimited as e:
        if hit:
            return {**_chart_with_supertrend(hit[1], interval), "age": round(time.time() - hit[0], 1)}
        return JSONResponse({"error": f"MEXC rate limit, retry shortly ({e.code})"}, status_code=429)
    except MexcError as e:
        return JSONResponse({"error": f"MEXC has no candles for {symbol} ({e.code})"}, status_code=404)
    except Exception as e:
        if hit:
            return {**_chart_with_supertrend(hit[1], interval), "age": round(time.time() - hit[0], 1)}
        return JSONResponse({"error": f"candle request failed: {e}"}, status_code=502)
    payload = _chart_with_supertrend(payload, interval)
    return {**payload, "age": 0}

@app.get("/api/sr")
def api_sr(symbol: str, interval: str = "Min15"):
    """Support / resistance for the chart: pivot points (P, S1-S3, R1-R3) of the previous fully closed candle of THIS
    timeframe + swing highs/lows, and the room to the nearest resistance / support."""
    if not SYMBOL_RE.match(symbol) or interval not in CHART_INTERVALS:
        return JSONResponse({"error": "bad symbol or interval"}, status_code=400)
    sec, key = CHART_INTERVALS[interval], (symbol, interval, 300)
    with _chart_lock:
        hit = _chart_cache.get(key)
    try:
        payload = hit[1] if hit and time.time() - hit[0] < CHART_STALE else _chart_refresh(key)
    except Exception as e:
        return JSONResponse({"error": f"candles unavailable: {e}"}, status_code=502)
    now = time.time()
    closed = [c for c in payload["candles"] if c["time"] + sec <= now]
    if len(closed) < 3:
        return {"levels": [], "enabled": get_filter_settings()["sr_filter"]}
    fs = get_filter_settings()
    price = payload["candles"][-1]["close"]
    room = sr_room(closed, price, fs["sr_source"])
    return {"symbol": symbol, "interval": interval, "price": price, "levels": room["levels"], "atr": room["atr"],
            "resistance": room["resistance"], "support": room["support"], "source": fs["sr_source"],
            "mode": fs["sr_mode"], "enabled": fs["sr_filter"]}

@app.get("/api/wyckoff-range")
def api_wyckoff_range(symbol: str, interval: str = "Min15"):
    """Return one Wyckoff trading range built only from completed candles of the selected chart timeframe."""
    if not SYMBOL_RE.match(symbol) or interval not in CHART_INTERVALS:
        return JSONResponse({"error": "bad symbol or interval"}, status_code=400)
    try:
        sec = CHART_INTERVALS[interval]
        key = (symbol, interval, 300)
        with _chart_lock:
            hit = _chart_cache.get(key)
        payload = hit[1] if hit and time.time() - hit[0] < CHART_STALE else _chart_refresh(key)
        now = time.time()
        closed = [c for c in payload["candles"] if c["time"] + sec <= now]
        if len(closed) < 24:
            return {"symbol": symbol, "interval": interval, "range": None, "message": "Not enough completed candles"}
        # Use a rolling window of confirmed candles only; never mix another timeframe.
        window = closed[-80:]
        low = min(float(c["low"]) for c in window)
        high = max(float(c["high"]) for c in window)
        if high <= low:
            return {"symbol": symbol, "interval": interval, "range": None}
        return {"symbol": symbol, "interval": interval,
                "range": {"low": low, "high": high, "mid": (low + high) / 2,
                          "start_time": window[0]["time"], "end_time": window[-1]["time"],
                          "candles": len(window)},
                "rule": "high/low of the latest 80 completed candles on the selected timeframe"}
    except Exception as exc:
        return JSONResponse({"error": f"Wyckoff range unavailable: {exc}"}, status_code=502)


@app.get("/api/wyckoff-zones")
def api_wyckoff_zones(symbol: str):
    """Return separate confirmed 1H major and 15M entry Wyckoff S/R zones and directional TP maps."""
    if not SYMBOL_RE.match(symbol):
        return JSONResponse({"error": "bad symbol"}, status_code=400)
    try:
        cfg = get_wyckoff_zone_settings()
        zones = combined_wyckoff_zones(symbol)
        if not cfg["wyckoff_1h_zones"]: zones["1h"] = {"timeframe":"1h", "support":[], "resistance":[], "atr":None}
        if not cfg["wyckoff_15m_zones"]: zones["15m"] = {"timeframe":"15m", "support":[], "resistance":[], "atr":None}
        price_candles = fetch_closed_candles(symbol, "Min15", 2)
        price = price_candles[-1]["close"] if price_candles else None
        return {"symbol": symbol, "price": price, "zones": zones,
                "long_targets": wyckoff_tp_targets(zones, "LONG", price) if price and cfg["wyckoff_tp_map"] else [],
                "short_targets": wyckoff_tp_targets(zones, "SHORT", price) if price and cfg["wyckoff_tp_map"] else [],
                "settings": cfg,
                "rule": "confirmed closed-candle swing zones; display/TP context only, not standalone entry signals"}
    except Exception as exc:
        return JSONResponse({"error": f"Wyckoff zones unavailable: {exc}"}, status_code=502)

_wy_cache = {}

@app.get("/api/wyckoff-phase")
def api_wyckoff_phase(symbol: str):
    """Warning-only market-structure panel; the actual strategy is pure 5m cross entry / 15m primary + 30m fallback exit; 1h is monitor-only."""
    if not SYMBOL_RE.match(symbol):
        return JSONResponse({"error": "bad symbol"}, status_code=400)
    fast, slow = get_strategy()["fast"], get_strategy()["slow"]
    ck = (symbol, "TBES_1H_5M_15M_PHASE", fast, slow)
    hit = _wy_cache.get(ck)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    roles = [("macro", "Min60", "1h context monitor (no entry filter)"),
             ("entry", "Min5", "5m entry trigger"),
             ("exit", "Min15", "15m primary exit monitor")]
    hierarchy, states = [], {}
    try:
        for key, tf, role in roles:
            candles = fetch_live_1h_candles(symbol, 120) if tf == "Min60" else fetch_closed_candles(symbol, tf, 120)
            trend, phase, info = wyckoff_trend(candles)
            closes = [c["close"] for c in candles]
            ef, es = ema(closes, fast), ema(closes, slow)
            ema_side = "WAIT" if not ef or not es else "UP" if ef[-1] > es[-1] else "DOWN" if ef[-1] < es[-1] else "FLAT"
            cross = None
            if len(ef) >= 2 and len(es) >= 2:
                cross = "UP" if ef[-2] <= es[-2] and ef[-1] > es[-1] else "DOWN" if ef[-2] >= es[-2] and ef[-1] < es[-1] else None
            states[key] = {"candles": candles, "ema": ema_side, "cross": cross, "trend": trend, "phase": phase, "info": info}
            hierarchy.append({"tf": SIGNAL_TFS[tf][1], "role": role, "trend": trend, "phase": phase, "ema": ema_side, "cross": cross})
        long_ready = states["entry"]["cross"] == "UP"
        short_ready = states["entry"]["cross"] == "DOWN"
        main, info = states["macro"], states["macro"]["info"]
        event = "Wyckoff is warning-only; it does not block the EMA2/EMA4 entry."
    except Exception as e:
        return JSONResponse({"error": f"MTF phase data unavailable: {e}"}, status_code=502)
    out = {"symbol": symbol, "tf": "1h", "trend": main["trend"], "phase": main["phase"],
           "event": event, "hierarchy": hierarchy,
           "allowed_side": "LONG" if long_ready else "SHORT" if short_ready else "WAIT",
           "long_blocked": not long_ready, "short_blocked": not short_ready,
           "swing_high": info.get("swing_high"), "swing_low": info.get("swing_low"),
           "note": "Pure confirmed 5m EMA2/4 crossover entry. No 1m, 3m or 1h entry filters. First confirmed opposite 15m cross (primary) or 30m cross (fallback) exits. 1m and 1h are monitor-only."}
    _wy_cache[ck] = (time.time(), out)
    return out

_ai_cache = {}

def _ai_tf_read(sym, tf):
    """Wyckoff read of one timeframe from closed candles (for the chart insight panel)."""
    lbl = SIGNAL_TFS[tf][1]
    closed = fetch_closed_candles(sym, tf, 120)
    if len(closed) < 30:
        return {"tf": lbl, "trend": None, "phase": "kulang pa ang candles", "ema": None, "event": ""}, closed, {}
    trend, phase, info = wyckoff_trend(closed)
    ef, es = ema([c["close"] for c in closed], CURRENT_STRAT["fast"]), ema([c["close"] for c in closed], CURRENT_STRAT["slow"])
    emadir = None if not (ef and es) else ("UP" if ef[-1] > es[-1] else "DOWN")
    bias, ev = wyckoff_state(closed) if len(closed) >= 34 else (None, "")
    return {"tf": lbl, "trend": trend, "phase": phase, "ema": emadir, "event": ev if bias in ("LONG", "SHORT") else ""}, closed, info

def _ai_range(closed, price):
    """Where price sits inside the 48-candle range of the main timeframe + breakout / retest state of the 24-candle base."""
    win = closed[-48:]
    hi, lo = max(c["high"] for c in win), min(c["low"] for c in win)
    pos = (price - lo) / (hi - lo) * 100 if hi > lo else 50.0
    pos = max(0.0, min(100.0, pos))
    zone = "Discount (malapit sa low)" if pos <= 33 else "Equilibrium (gitna ng range)" if pos <= 66 else "Premium (malapit sa high)"
    out = {"high": hi, "low": lo, "pos": round(pos, 1), "zone": zone, "breakout": None}
    if len(closed) >= 30:
        base, recent = closed[-27:-3], closed[-3:]
        res, sup = max(c["high"] for c in base), min(c["low"] for c in base)
        atr = atr_value(closed[-80:], 14)
        last = closed[-1]["close"]
        if atr:
            tol = 0.25 * atr
            if last > res + 0.05 * atr:
                rt = any(c["low"] <= res + tol and c["close"] >= res for c in recent[:-1])
                out["breakout"] = {"dir": "UP", "level": res, "retest": rt}
            elif last < sup - 0.05 * atr:
                rt = any(c["high"] >= sup - tol and c["close"] <= sup for c in recent[:-1])
                out["breakout"] = {"dir": "DOWN", "level": sup, "retest": rt}
            else:
                out["base_high"], out["base_low"] = res, sup
    return out


def count_ema_crosses(closed, fast_period, slow_period, lookback=30):
    """Count confirmed EMA crossovers in the last `lookback` completed candles; advisory only."""
    closes = [c["close"] for c in closed]
    fast, slow = ema(closes, fast_period), ema(closes, slow_period)
    if not fast or not slow:
        return 0
    fast = fast[-len(slow):]  # align EMA series at the slow EMA's first valid candle
    pairs = list(zip(fast, slow))[-(lookback + 1):]
    return sum(1 for i in range(1, len(pairs))
               if (pairs[i-1][0] <= pairs[i-1][1] and pairs[i][0] > pairs[i][1])
               or (pairs[i-1][0] >= pairs[i-1][1] and pairs[i][0] < pairs[i][1]))

@app.get("/api/ai-insight")
def api_ai_insight(symbol: str):
    """1m master monitor: pure 5m confirmed entry cross, 15m primary / 30m fallback exit, and 1h context display."""
    if not SYMBOL_RE.match(symbol):
        return JSONResponse({"error": "bad symbol"}, status_code=400)
    ck = (symbol, "TBES_1H_5M_15M_1M_MONITOR")
    hit = _ai_cache.get(ck)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    fast, slow = get_strategy()["fast"], get_strategy()["slow"]
    roles = [("macro", "Min60", "1h", "CONTEXT MONITOR"),
             ("entry", "Min5", "5m", "ENTRY"),
             ("exit", "Min15", "15m", "PRIMARY TAKE PROFIT"),
             ("fallback_exit", "Min30", "30m", "FALLBACK TAKE PROFIT"),
             ("chart", "Min1", "1m", "LIVE CHART")]
    reads, states = [], {}
    try:
        for key, tf, label, role in roles:
            candles = fetch_live_1h_candles(symbol, 160) if tf == "Min60" else fetch_closed_candles(symbol, tf, 160)
            closes = [c["close"] for c in candles]
            ef, es = ema(closes, fast), ema(closes, slow)
            if len(closes) < max(8, slow + 2) or len(ef) < 2 or len(es) < 2:
                side, cross = "WAIT", None
            else:
                side = "UP" if ef[-1] > es[-1] else "DOWN" if ef[-1] < es[-1] else "FLAT"
                prev_fast, prev_slow = ef[-2], es[-2]
                cross = "UP" if prev_fast <= prev_slow and ef[-1] > es[-1] else "DOWN" if prev_fast >= prev_slow and ef[-1] < es[-1] else None
            states[key] = {"side": side, "cross": cross, "candles": candles}
            reads.append({"tf": label, "role": role, "ema": side, "cross": cross,
                          "trend": "Markup" if side == "UP" else "Markdown" if side == "DOWN" else "Neutral",
                          "closed_candles": len(candles)})
        long_ok = states["entry"]["cross"] == "UP"
        short_ok = states["entry"]["cross"] == "DOWN"
        price = _ticker_price(symbol) or (states["chart"]["candles"][-1]["close"] if states["chart"]["candles"] else 0)
        sideways_count = count_ema_crosses(states["entry"]["candles"], fast, slow, 30)
        wall_room = sr_room(states["exit"]["candles"], price, "both") if price > 0 else {"resistance": None, "support": None}
    except Exception as e:
        return JSONResponse({"error": f"MTF data unavailable: {e}"}, status_code=502)
    allowed = "LONG" if long_ok else "SHORT" if short_ok else "WAIT"
    score = (4 if states["entry"]["side"] == "UP" else -4 if states["entry"]["side"] == "DOWN" else 0)
    score += (1 if states["exit"]["side"] == "UP" else -1 if states["exit"]["side"] == "DOWN" else 0)
    bias = "BULLISH" if score >= 4 else "BEARISH" if score <= -4 else "NEUTRAL"
    wall = wall_room.get("resistance") if states["macro"]["side"] == "UP" else wall_room.get("support")
    wall_text = (f"Wall Cross warning: nearest {wall['name']} at {wall['price']:.8g}, {wall['pct']:.2f}% ahead; warning only, no entry block."
                 if wall else "Wall Cross: no active 15m obstacle identified in the direction of the current 1h bias.")
    sideways_text = (f"Sideways Cross: {sideways_count} EMA crossovers in the last 30 completed 5m candles — CHOPPY warning (3+); not an entry filter."
                     if sideways_count >= 3 else f"Sideways Cross: {sideways_count} EMA crossovers in the last 30 completed 5m candles — no choppy warning.")
    notes = [f"1h LIVE EMA{fast}/{slow}: {states['macro']['side']} context monitor only; does not filter entries.",
             f"5m EMA{fast}/{slow}: {states['entry']['cross'] or 'no new confirmed crossover'} entry trigger; entries require a fully closed 5m candle.",
             f"15m EMA{fast}/{slow}: {states['exit']['cross'] or 'no new confirmed opposite cross'}; primary TP exit.",
             f"30m EMA{fast}/{slow}: {states['fallback_exit']['cross'] or 'no new confirmed opposite cross'}; fallback TP exit if 15m has not exited first.",
             f"1m chart: display and monitoring only; 1m crosses never open or close trades.",
             wall_text, sideways_text,
             f"Bot decision: {'BUY signal confirmed' if long_ok else 'SELL signal confirmed' if short_ok else 'WAIT / no fresh confirmed 5m EMA crossover'}. "]
    out = {"symbol": symbol, "price": price, "bias": bias, "tone": "up" if score > 0 else "dn" if score < 0 else "mx",
           "score": score, "confidence": min(100, round(abs(score) / 6 * 100)),
           "direction_mode": "pure confirmed 5m EMA2/4 crossover entry; no 1m/3m/1h entry filters → 15m primary / 30m fallback confirmed opposite-cross exit; reverse re-entry requires a fresh opposite 5m cross while flat; 1m and 1h monitor-only",
           "allowed_side": allowed, "tfs": reads, "long_blocked": not long_ok, "short_blocked": not short_ok,
           "notes": notes, "warnings": {"wall_cross": wall_room, "sideways_cross_count_5m_30": sideways_count,
                        "sideways_choppy": sideways_count >= 3, "warning_only": True},
           "wyckoff_warning_only": True, "wyckoff_entry_required": False,
           "disclaimer": "Entry is based only on the confirmed 5m EMA2/4 crossover. 1m, 3m and 1h do not filter entries; 1m and 1h are display/monitoring only."}
    _ai_cache[ck] = (time.time(), out)
    return out

@app.get("/api/universe-check")
def api_universe_check():
    """Debug: which MEXC contracts the crypto-only filter removes, and why (so a missed stock can be added to NON_CRYPTO_BLOCK)."""
    info = fetch_contracts()
    removed = {k: r for k, v in info.items() if (r := non_crypto_reason(k, v))}
    return {"crypto_only": CRYPTO_ONLY, "contracts": len(info), "removed_count": len(removed), "removed": removed,
            "kept_count": len(info) - len(removed)}

@app.get("/api/contracts")
def api_contracts():
    """Logos + new-listing flags for every MEXC USDT contract (compact; the browser caches it for 5 minutes)."""
    info = fetch_contracts()
    items = {k: {"i": v["icon"], "n": v["new"], "c": v["created"], "nm": v.get("name") or ""} for k, v in info.items() if not non_crypto_reason(k, v)}
    return JSONResponse({"items": items, "count": len(items)}, headers={"Cache-Control": "public, max-age=300"})

@app.get("/api/markets")
def api_markets():
    """ALL MEXC USDT perpetual contracts (not just the top gainers) with price, 24h change, turnover, high/low, funding."""
    try:
        tickers, warning = fetch_tickers_for_dashboard()
    except Exception as e:
        return JSONResponse({"error": describe_market_error(e), "stale": True}, status_code=503)
    info = fetch_contracts()
    rows = []
    for t in tickers:
        sym = str(t.get("symbol", ""))
        if not sym.endswith("_USDT") or non_crypto_reason(sym, info.get(sym)):
            continue
        try:
            price = float(t.get("lastPrice", 0))
            if price <= 0:
                continue
            rows.append({"symbol": sym, "price": price, "change_pct": float(t.get("riseFallRate", 0)) * 100,
                         "turnover": float(t.get("amount24", 0)), "high": float(t.get("high24Price", 0) or 0),
                         "low": float(t.get("lower24Price", 0) or 0),
                         "funding_pct": float(t.get("fundingRate", 0) or 0) * 100,
                         "is_new": bool(info.get(sym, {}).get("new"))})
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda x: x["change_pct"], reverse=True)
    return {"count": len(rows), "markets": rows, "warning": warning, "server_time": now_iso()}



# ---- Universal exchange accounts (read-only validation + public USDT perpetual scanner)
@app.get("/api/exchanges")
def api_exchange_list():
    try:
        return {"supported": list(universal_exchanges.SUPPORTED), "accounts": universal_exchanges.list_accounts(DB_PATH),
                "encryption_ready": bool(os.getenv("EXCHANGE_ENCRYPTION_KEY")), "live_execution": True,
                "live_exchange": live_exchanges.EXCHANGE, "live_requested": live_exchanges.REQUESTED,
                "live_blocked": live_exchanges.blocked_reason()}
    except Exception as e:
        return JSONResponse({"error": str(e), "supported": list(universal_exchanges.SUPPORTED), "accounts": [],
                             "encryption_ready": bool(os.getenv("EXCHANGE_ENCRYPTION_KEY")), "live_execution": True,
                "live_exchange": live_exchanges.EXCHANGE, "live_requested": live_exchanges.REQUESTED,
                "live_blocked": live_exchanges.blocked_reason()}, status_code=503)

@app.post("/api/exchanges/accounts")
async def api_exchange_add(request: Request, x_admin_token: str = Header(default="")):
    denied = _write_guard(x_admin_token)
    if denied: return denied
    try:
        body = await request.json()
        result = universal_exchanges.add_account(DB_PATH, body.get("exchange"), body.get("label"),
                    body.get("api_key"), body.get("secret"), body.get("password", ""))
        return JSONResponse(result, status_code=201)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=400)

@app.post("/api/exchanges/accounts/{account_id}/test")
def api_exchange_test(account_id: str):
    try: return universal_exchanges.test_account(DB_PATH, account_id)
    except Exception as e: return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

@app.delete("/api/exchanges/accounts/{account_id}")
def api_exchange_delete(account_id: str, x_admin_token: str = Header(default="")):
    denied = _write_guard(x_admin_token)
    if denied: return denied
    return {"deleted": universal_exchanges.delete_account(DB_PATH, account_id)}

@app.get("/api/exchanges/{exchange_id}/markets")
def api_exchange_markets(exchange_id: str, limit: int = 500):
    try: return universal_exchanges.scan_markets(exchange_id, limit)
    except Exception as e: return JSONResponse({"error": str(e)}, status_code=503)

@app.get("/api/live/preflight")
def api_live_preflight():
    """Read-only check of the LIVE_EXCHANGE credentials / markets / position mode. Never places or changes orders."""
    return live_exchanges.preflight()

@app.get("/api/settings")
def get_settings():
    wl, tf = get_config()
    return {"watchlist": wl, "timeframe": tf, "tf_label": SIGNAL_TFS[tf][1], "max": WATCH_MAX, "scan_mode": get_mode(),
            **strategy_payload(), "filters": get_filter_settings(), "wyckoff_zones": get_wyckoff_zone_settings()}

@app.post("/api/settings")
async def save_settings(request: Request, x_admin_token: str = Header(default="")):
    # With DASHBOARD_PASSWORD set the whole app already needs a login. Without it, set ADMIN_TOKEN to protect this.
    if not DASHBOARD_PASSWORD and ADMIN_TOKEN and not hmac.compare_digest(x_admin_token.encode(), ADMIN_TOKEN.encode()):
        return JSONResponse({"error": "Invalid or missing admin token"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Bad JSON"}, status_code=400)
    from starlette.concurrency import run_in_threadpool
    code, payload = await run_in_threadpool(apply_settings, body)
    return JSONResponse(payload, status_code=code)

def _write_guard(x_admin_token):
    """Same protection as POST /api/settings: with DASHBOARD_PASSWORD the app already needs a login, otherwise ADMIN_TOKEN."""
    if not DASHBOARD_PASSWORD and ADMIN_TOKEN and not hmac.compare_digest(x_admin_token.encode(), ADMIN_TOKEN.encode()):
        return JSONResponse({"error": "Invalid or missing admin token"}, status_code=401)
    return None

async def _json_action(request, x_admin_token, fn):
    denied = _write_guard(x_admin_token)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Bad JSON"}, status_code=400)
    from starlette.concurrency import run_in_threadpool
    code, payload = await run_in_threadpool(fn, body)
    return JSONResponse(payload, status_code=code)

@app.post("/api/order")
async def api_order(request: Request, x_admin_token: str = Header(default="")):
    return await _json_action(request, x_admin_token, place_order)

@app.post("/api/order/cancel")
async def api_order_cancel(request: Request, x_admin_token: str = Header(default="")):
    return await _json_action(request, x_admin_token, cancel_limit_order)

@app.post("/api/close")
async def api_close(request: Request, x_admin_token: str = Header(default="")):
    return await _json_action(request, x_admin_token, close_position)

@app.get("/api/fees")
def api_fees(symbol: str = "BTC_USDT"):
    sym = normalize_symbol(symbol)
    if not sym:
        return JSONResponse({"error": "Invalid symbol"}, status_code=400)
    try:
        return live_exchanges.fee_rates(sym)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=503)

def position_1h_info(symbol):
    """Display only: Wyckoff status on closed 1h candles + distance from the live price to the 48h high / low."""
    closed = fetch_closed_candles(symbol, "Min60", 80)
    if len(closed) < 34:
        raise ValueError("not enough 1h candles")
    window = closed[-48:]
    top, bottom = max(c["high"] for c in window), min(c["low"] for c in window)
    price = _ticker_price(symbol) or closed[-1]["close"]
    long_ok, long_why = wyckoff_confirm(closed, "LONG")
    short_ok, short_why = wyckoff_confirm(closed, "SHORT")
    if long_ok and not short_ok:
        status, tone = ("Spring (bullish)" if "Spring" in long_why else "Breakout + retest (bullish)"), "up"
    elif short_ok and not long_ok:
        status, tone = ("Upthrust (bearish)" if "Upthrust" in short_why else "Breakdown + retest (bearish)"), "dn"
    elif long_ok and short_ok:
        status, tone = "Halo (bullish at bearish)", "mx"
    else:
        status, tone = "Wala pang confirmation", "mx"
    return {"status": status, "tone": tone, "top": top, "bottom": bottom, "price": price,
            "to_top_pct": (top - price) / price * 100, "to_bottom_pct": (price - bottom) / price * 100}

@app.get("/api/position-info")
def api_position_info(symbol: str):
    sym = normalize_symbol(symbol)
    if not sym:
        return JSONResponse({"error": "Invalid symbol"}, status_code=400)
    try:
        return position_1h_info(sym)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=503)

@app.get("/api/trades")
def trades():
    with db() as c:
        return [dict(x) for x in c.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 200").fetchall()]

@app.get("/api/signals")
def signals():
    with db() as c:
        return [dict(x) for x in c.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 100").fetchall()]


@app.get("/api/armed")
def armed_candidates():
    """Active, unexpired 15m liquidity setups waiting for a valid 1m/3m entry."""
    now = int(time.time())
    with db() as c:
        c.execute("DELETE FROM armed_setups WHERE expires_at < ?", (now,))
        rows = c.execute(
            "SELECT symbol, side, setup_type, setup_time, expires_at, levels_json "
            "FROM armed_setups WHERE expires_at >= ? ORDER BY setup_time DESC",
            (now,)
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            levels = json.loads(item.pop("levels_json") or "{}")
        except Exception:
            levels = {}
        item["levels"] = levels
        item["remaining_seconds"] = None
        item["validity"] = "UNTIL_INVALIDATED"
        result.append(item)
    return result

@app.post("/api/reset")
def reset(x_admin_token: str = Header(default="")):
    if not ADMIN_TOKEN:
        return JSONResponse({"error": "Reset is disabled. Set ADMIN_TOKEN to enable it."}, status_code=403)
    if not hmac.compare_digest(x_admin_token.encode(), ADMIN_TOKEN.encode()):
        return JSONResponse({"error": "Invalid admin token"}, status_code=401)
    with db() as c:
        if c.execute("SELECT 1 FROM positions WHERE live=1").fetchone():
            return JSONResponse({"error": "Close your LIVE positions first."}, status_code=409)
        c.execute("DELETE FROM positions")
        c.execute("DELETE FROM limit_orders")
        c.execute("DELETE FROM trades")
        c.execute("DELETE FROM signals")
        c.execute("UPDATE account SET balance=?, realized_pnl=0, updated_at=? WHERE id=1", (START_BALANCE, now_iso()))
    return {"ok": True, "balance": START_BALANCE}
