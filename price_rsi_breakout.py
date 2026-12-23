"""
Nifty Total Market Breakout Notifier -> Telegram
=========================================================
Dual-Engine Fyers & Yahoo Finance Edition:
- Fully Automated Headless TOTP Login via GitHub Secrets.
- Time-based routing: Fyers (9:15-3:30) -> Yahoo Finance (After Hours).
- Real-Time LTP override using Fyers Quotes API for zero-delay SME alerts.
- 45-minute hibernation + >1% price change requirement for repeats.
- Special Price Discovery / Call Auction Circular & News Scraper from Google Sheet.
- 17% to 22% 52W High / ATH Scanner.
- Uncapped Result-Day RSI recording for ALL companies > 50 Cr Market Cap.
- SETUP 1: Momentum Ignition (1% to 2.5% below Macro High).
- SETUP 2: Liquidity Sweep & RSI Retest (Wyckoff Spring).
- SETUP 3: Wyckoff SOS + Range Shift Pullback Curl.
- SETUP 4: Rectangle Box Consolidation Bounce (Electrosteel Darvas Type).
- SETUP 5: Descending Trendline Contraction (Tight Wedge Breakout).
- SETUP 6: High-Volume Anchor Day (breakout above anchor high / pullback hold in anchor zone).
- SETUP 7: Descending Trendline 3+ touches + Floor (floor bounce RR / trendline breakout).
- SETUP 8: RSI Bounce (Chartink port: 4H RSI crossing above EMA of daily RSI, buyers > sellers).
- Reversal lists (SETUP 9 / 9 intraday / 10): days with RSI < 35 in the fall, fewest first, 🟢 at 2 or fewer - patch_github_rsi35_rank.py.
- Reversal SETUP 9: fall rule 1.7x (was 2x) - patch_github_reversal_fall17.py.
- SETUP 11: Tight base breakout near the 52-week high (15-day range <=10%, volume, market filter) - patch_github_tight_breakout.py.
- SETUP 12: Downtrend reversal BASE (higher lows, top tested 2+ times, RSI above 50) - patch_github_reversal_base.py.
- SETUP 10: Downtrend reversal, EARLY (first daily RSI close above 50 after an oversold bottom) - patch_github_reversal_early.py.
- SETUP 9 INTRADAY: the SETUP 9 turn from 10:15 (strong candle) + held/faded check at 14:45 - patch_github_reversal_intraday.py.
- SETUP 9: Downtrend reversal, higher low (long fall, oversold bottom, bounce, higher low, turn day) - patch_github_reversal.py.
- RSI_ scanners: the price scanners applied to the RSI line itself (RSI_Trendline, RSI_High60), leaders only.
- EoD Sector RSI Calculation & Persistent Local Sector Cache.
- Custom Synthetic Index Engine (Equal-Weighted Basket RSI via custom_indices.json).
- NSE-BSE Delivery Arbitrage & Spread Scanner (Expanded Holding Co. List).
- Fast local earnings_calendar.json ingestion for EE / E tagging on alerts.
- F&O 3-Day High/Low Monitoring & ETF iNAV Discount (>= 5%) Scanner.
"""

import os
import re
import io
import sys
import json
import time
import base64
import logging
import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
import numpy as np
import pandas as pd

try:
    import pyotp
except ImportError:
    pyotp = None
    print("pyotp is recommended for headless login: pip install pyotp")

try:
    import yfinance as yf
except ImportError:
    print("yfinance is required: pip install yfinance pandas")
    raise

try:
    from fyers_apiv3 import fyersModel
except ImportError:
    fyersModel = None
    print("WARNING: fyers_apiv3 not installed. Will fallback to Yahoo Finance natively.")

try:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")
except ImportError:
    IST = None

# ----------------------------------------------------------------------
# CONFIG -- edit these
# ----------------------------------------------------------------------

SCRIPT_TAG = "🤖 [price_rsi_breakout.py]"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "PUT_YOUR_CHAT_ID_HERE")

GOOGLE_SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vTicCnhvOb2njwMTaCp4oEnOv3LONbfE796ZVTtvPPA_uRN9C2lNeWXL813jxiW_n7zxf1-4HBG_c1G/pub?output=csv"

LOGIN_ID = "KX26944"
APP_ID = "0WC8A1Z15T-100"
SECRET_KEY = "AANC8ZMTAX"
REDIRECT_URI = "http://127.0.0.1:5000"

CLIENT_ID = APP_ID if APP_ID.endswith("-100") else f"{APP_ID}-100"
CACHE_DIR = os.path.expanduser("~/fyers_trading")
TOKEN_FILE = os.path.join(CACHE_DIR, ".fyers_token.txt")

POLL_INTERVAL_MINUTES = 15
ALERT_COOLDOWN_MINUTES = 45
MIN_PRICE_CHANGE_FOR_REPEAT_PCT = 1.0

# --- Result-day High/Low + RSI break alerts (very noisy) -> OFF by default ---
ENABLE_RESULT_DAY_BREAK_ALERTS = False   # set True to bring back the old messages

# --- SETUP 6: High-Volume Anchor Day ---
HVA_LOOKBACK_DAYS = 25            # anchor must be within last N sessions
HVA_MIN_VOL_MULT = 4.0            # anchor-day volume >= 4x 50d avg
HVA_PULLBACK_MIN_EXTENSION_PCT = 6.0   # price ran >= 6% above anchor high before pulling back
HVA_MAX_CHASE_PCT = 5.0           # breakout alert only within 5% above anchor high

# --- SETUP 7: Descending trendline (multi-touch) + horizontal floor ---
DTL_LOOKBACK_DAYS = 90
DTL_MIN_TOUCHES = 3               # swing-high touches on the falling line
DTL_TOUCH_TOL_PCT = 1.5
DTL_MIN_RR = 2.5                  # floor-bounce reward:risk (line vs floor-3%)

# --- SETUP 8: RSI Bounce (ported from the Chartink screener) ---
RSIB_MIN_MCAP_CR = 300.0
RSIB_MAX_MCAP_CR = 40000.0
RSIB_MIN_TRADED_VALUE = 150.0     # close x volume, in RUPEES as written in the screener
RSIB_MIN_VOLUME = 30              # shares, as written in the screener
RSIB_MAX_DAY_CHANGE_PCT = 4.1
RSIB_RSI_MIN = 30.0               # daily RSI must be > this
RSIB_RSI_MAX = 56.0               # daily RSI must be <= this
RSIB_RSI_FLOOR_63D = 30.0         # lowest daily RSI of the last 63 sessions must be > this
RSIB_BUY_SELL_RATIO = 1.2         # total buy qty > total sell qty x this
RSIB_EMA_PERIODS = (5, 20, 50, 63, 200)  # EMAs of daily RSI that 4H RSI may cross
RSIB_EXTRA_FILE = "rsi_bounce_extra.json"   # stocks outside the Nifty Total Market list, with market cap, exported from the laptop
RSIB_ALERT_WITHOUT_BOOK = True              # no buy/sell quantities from Fyers: still alert (marked), instead of dropping the stock silently
RSIB_QUOTE_BATCH = 50                       # Fyers quotes per call

RSI_PERIOD = 14

# --- Intraday scanner selection (walk-forward replay of the production trigger code,
# 704 stocks x 2 years, Nov 2026; baseline +0.33% avg 20-day return):
# Only two scanners kept a positive edge in BOTH years, and only for relative-strength
# leaders while Nifty is above its 50-day average (RS top 10%):
#   Zanger              +4.0% / +1.8% vs baseline (yr1 / yr2)
#   Massive Volume BO   +3.6% / +2.7%
# Unfiltered both were flat or negative. The weekly-RSI cap HURT them, so they ignore it.
# Retired (no consistent edge; e.g. Desc. Wedge -1.4% t=-2.9, Momentum Ignition -1.6%
# t=-2.4, SOS Curl -1.2% t=-2.3, Rectangle -1.2%, 50 EMA pullback -1.2%, Bonde -1.2%,
# HVA/DTL breakouts -0.7..-1.1%, 17-22% from high -0.55%, Horizontal Resistance and MTF
# flip sign between years). Set RETIRED_SETUPS_ENABLED = True to bring them back. ---
LEADER_SETUPS = {"zanger", "vol_breakout"}

# --- RSI_ scanners: a price scanner applied to the daily RSI line instead of the price ---
# Tested 18 Nov 2026 on closing data (704 stocks x 2 years; all stock-days averaged +0.5% over 20 sessions).
# Four ideas were tried: RSI box breakout, RSI falling-trendline break, RSI at a 60-session high, bullish divergence,
# each also in an "RSI moved, price has not yet" form. Without a filter NONE had an edge, and the "before price"
# forms were no better than chance. With the same gate as the leader setups (RS top 10%, market up) two held in
# both years:
#   RSI_Trendline (3+ touches)  +3.5% avg / +1.1% median over 20 sessions, 55% up, n=115  (yr1 +3.7%, yr2 +3.3%)
#   RSI_High60                  +2.7% avg / +0.9% median, 53% up, n=338                    (yr1 +3.6%, yr2 +1.7%)
# RSI box (too few leader cases) and divergence (no edge) are not alerted. About one alert a day in total.
RSI_SETUPS_ENABLED = True
RSI_SETUP_AFTER = (14, 45)        # the test used the closing RSI, so alert only late in the session
RSI_TL_LOOKBACK = 60              # sessions searched for RSI swing highs
RSI_TL_MIN_TOUCHES = 3
RSI_TL_TOL = 1.5                  # RSI points: a swing high this close to the line is a touch; above it breaks the line
RSI_TL_BAND = (40.0, 65.0)        # RSI must be in this band on the break
RSI_HIGH_LOOKBACK = 60
RSI_HIGH_MIN = 60.0
RSI_HIGH_QUIET = 5                # no other 60-session RSI high in the previous 5 sessions
LEADER_MIN_RS_RANK = 90.0
LEADER_REQUIRE_MARKET_UPTREND = True       # Nifty 50 close above its 50-day SMA
RETIRED_SETUPS_ENABLED = False
TRACK_WINDOW_DAYS = 15

# Momentum Universe Filters
MIN_MARKET_CAP_CR = 300.0
MAX_MARKET_CAP_CR = 31000.0
MAX_WEEKLY_RSI = 57.0

MIN_RSI_RECORDING_MCAP_CR = 50.0
MACRO_PIVOT_LOOKBACK_DAYS = 60

# --- OFFICIAL NSE/BSE TRADING HOLIDAYS (2026 - MARCH 2027) ---
MARKET_HOLIDAYS_2026_2027 = {
    "2026-10-20",  # Dussehra
    "2026-11-10",  # Diwali-Balipratipada
    "2026-11-24",  # Prakash Gurpurb Sri Guru Nanak Dev
    "2026-12-25",  # Christmas
    "2027-01-26",  # Republic Day
    "2027-03-10",  # Id-ul-Fitr (Ramzan Id)
    "2027-03-22",  # Holi
    "2027-03-26",  # Good Friday
    # HOLIDAYS_2027: NSE circular FAOP/78112, 22 Dec 2026
    "2027-04-14",  # Dr. Ambedkar Jayanti
    "2027-04-15",  # Ram Navami
    "2027-04-19",  # Mahavir Jayanti
    "2027-05-17",  # Bakri Id
    "2027-06-16",  # Muharram
    "2027-10-29",  # Diwali Laxmi Pujan (evening Muhurat session only)
}

# --- LOAD CUSTOM SYNTHETIC INDICES FROM BUILDER JSON ---
CUSTOM_INDICES_FILE = Path(__file__).parent / "custom_indices.json"
CUSTOM_SECTORS_CACHE = {}
if CUSTOM_INDICES_FILE.exists():
    try:
        CUSTOM_SECTORS_CACHE = json.loads(CUSTOM_INDICES_FILE.read_text())
    except Exception as e:
        print(f"[!] Warning: Could not load custom_indices.json: {e}")

# --- ARBITRAGE SCANNER CONFIG ---
ARBITRAGE_MIN_SPREAD_PCT = 2.5
DEFAULT_ARBITRAGE_CANDIDATES = [
    "BENGALASM", "KAMAHOLD", "JSWHL", "PILANIINVS", "STEL", "BAJAJHLDNG", 
    "BBTC", "DHUNINV", "GANGESSECU", "GFLLIMITED", "JINDALPHOT", "JPOLYINVST", 
    "KICL", "MAHSCOOTER", "NSIL", "RANEHOLDIN", "RPSGVENT", "SILINV", 
    "SUMMITSEC", "TATACAP", "TATAINVEST", "TSFINV", "TVSHLTD", "VHL", 
    "ADANIENT", "WELINV"
]

RESULT_KEYWORDS = [
    "financial result", "financial results", "quarterly result",
    "quarterly results", "un-audited", "unaudited", "audited financial", 
    "results for the quarter", "results for the year", 
    "regulation 33", "reg. 33", "reg 33",
    "standalone and consolidated financial"
]

STATE_FILE = Path(__file__).parent / "breakout_state.json"
FNO_STATE_FILE = Path(__file__).parent / "fno_alert_state.json"
EARLY_MOVERS_STATE_FILE = Path(__file__).parent / "early_movers_state.json"  # written by fno_delivery_analysis.py (>= 8 PM run)
EARLY_MOVERS_WINDOW_TRADING_DAYS = 5   # early moves decay fast; stop watching after 5 sessions
NIFTY500_CACHE_FILE = Path(__file__).parent / "nifty500_symbols.json"
LOG_FILE = Path(__file__).parent / "breakout_notifier.log"
MOMENTUM_STATE_FILE = Path(__file__).parent / "momentum_state.json"
SECTOR_CACHE_FILE = Path(__file__).parent / "stock_sectors.json"
EARNINGS_JSON_FILE = Path(__file__).parent / "earnings_calendar.json"

NSE_CSV_URL = "https://archives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv"

FALLBACK_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "HINDUNILVR",
    "ITC", "SBIN", "BHARTIARTL", "KOTAKBANK", "LT", "AXISBANK",
    "BAJFINANCE", "ASIANPAINT", "MARUTI", "SUNPHARMA", "TITAN",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}

HISTORY_PERIOD = "18mo"

NEAR_52W_HIGH_PCT = 25.0
ABOVE_52W_LOW_PCT = 30.0
SMA200_TREND_LOOKBACK_DAYS = 22
# --- VCP / right-side tight consolidation (tuned by walk-forward backtest, Nov 2026:
# 700 Nifty Total Market stocks, 2 years. Tight variant: confirmed breakouts +3.1% avg
# 20-day return, 55% win vs -0.03% / 46% for plain 20-day-high breakouts; n=20, so
# indicative only. Looser textbook thresholds were NEGATIVE (-1.7%, n=131).) ---
# 26 Nov 2026 (patch_github_vcp_flex.py): loosened after a 2022-26 test on 2,384 stocks (studies/vcp_bench.py on the
# laptop): these settings gave ~15x more breakouts and +3.9% a trade bought at the pivot (+2.4% bought at the close,
# positive all 5 years) vs +3.1% / +1.0% for the old strict ones (old values in the comments).
VCP_PARAMS = dict(
    base_max_len=65, base_min_len=15,
    depth_min=8.0, depth_max=30.0,      # % from base left high to base low (was 25)
    swing_k=2, min_pullback=2.0,        # a contraction must pull back >= 2%
    min_contractions=2, last_max=8.0,   # final contraction <= 8% (was 4)
    shrink=0.95,                        # each contraction <= 95% of the previous one (was 0.85)
    tight_days=7, tight_max=10.0,       # right side: last 7 sessions' range <= 10% (was 6)
    dryup_max=0.90,                     # last 5 sessions' avg volume <= 90% of 50-day avg (was 0.55)
    pivot_dist_max=8.0,                 # close within 8% below the pivot
)
VCP_MAX_CHASE_PCT = 4.0                 # breakout alert only up to 4% above pivot
VCP_MIN_VOLUME_PACE = 1.5               # projected full-day volume >= 1.5x 50-day avg

# --- 21 EMA pullback (walk-forward, 700 stocks, 2y, Nov 2026): uptrend stocks within
# +-2% of the 21 EMA returned -0.10% avg over 20 days (n=23,270) -- no edge. Limiting to
# RS top-20% leaders on their FIRST touch after a run: +0.84% avg, 52% win (n=630). ---
EMA21_PULLBACK_BAND_PCT = 2.0           # price within +-2% of the 21 EMA
EMA21_MIN_RS_RANK = 80.0                # 6-month RS percentile
EMA21_FIRST_TOUCH_LOOKBACK = 20         # no low at/below the 21 EMA in the prior 20 sessions
EMA21_MIN_EXTENSION_PCT = 5.0           # was >= 5% above the 21 EMA in the last 15 sessions

# --- IPO base breakout (walk-forward on the 199 TRUE IPOs among NSE mainboard listings
# 2024-25; 79 others were BSE / SME companies newly listed on NSE and are excluded):
# +3.6% avg 20-day return vs +0.5% for ordinary 20-day-high volume breakouts in the same
# stocks, but median -1.0% / 46% win (n=26): fat-tailed -- 31% ran +15% within 20 days.
# An 8% stop made it worse (+2.6%, 38% win). ---
IPO_LISTINGS_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
IPO_LISTINGS_CACHE_FILE = Path(__file__).parent / "ipo_listings.json"
IPO_MAX_LISTING_AGE_DAYS = 365
IPO_MIN_SESSIONS, IPO_MAX_SESSIONS = 20, 250
IPO_MIN_SESSIONS_SINCE_HIGH = 15        # base must be >= 3 weeks old
IPO_BASE_DEPTH_MIN, IPO_BASE_DEPTH_MAX = 12.0, 35.0
IPO_PIVOT_DIST_MAX = 10.0               # close within 10% below the base high
IPO_TIGHT_MAX = 10.0                    # last 5 sessions' range <= 10%
IPO_MIN_VOLUME_PACE = 1.5               # projected full-day volume >= 1.5x 20-day avg
IPO_MAX_CHASE_PCT = 5.0
IPO_MIN_MCAP_CR = 300.0
RS_LOOKBACK_DAYS = 126

MOMENTUM_LEADER_RS_RANK_MIN = 90.0
MOMENTUM_LEADER_NEAR_HIGH_PCT = 15.0

ZANGER_BASE_LOOKBACK_DAYS = 30
ZANGER_VOLUME_MULT = 2.0
ZANGER_EARLY_MOVE_PCT = 1.5

BONDE_MIN_MOVE_PCT = 2.0
BONDE_MIN_VOLUME = 700000

TOP_N_MOMENTUM = 15

SECTOR_BENCHMARKS = {
    "^NSEI": "Nifty 50", "^CRSLDX": "Nifty 500", "^NSEBANK": "Bank", 
    "^CNXIT": "IT", "^CNXAUTO": "Auto", "^CNXPHARMA": "Pharma", 
    "^CNXMETAL": "Metal", "^CNXFMCG": "FMCG", "^CNXENERGY": "Energy", 
    "^CNXREALTY": "Realty", "^CNXINFRA": "Infra", "^CNXMEDIA": "Media",
    "^CNXPSUBANK": "PSU Bank", "^CNXFIN": "FinSrv", "^CNXPSE": "PSE",
    "^CNXCONSUM": "Consumption",  # ^CNXCOMMODITIES removed: no longer on Yahoo (404)
}

# --- LOAD EARNINGS CALENDAR MAP ---
EARNINGS_MAP = {}
if EARNINGS_JSON_FILE.exists():
    try:
        EARNINGS_MAP = json.loads(EARNINGS_JSON_FILE.read_text())
    except Exception as e:
        print(f"[!] Warning: Could not load earnings_calendar.json: {e}")

# ----------------------------------------------------------------------
# LOGGING & TELEGRAM
# ----------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_FILE), logging.StreamHandler()],
)
log = logging.getLogger("breakout_notifier")


def send_telegram_message(text: str) -> bool:
    global _LAST_ALERT_TEXT
    _LAST_ALERT_TEXT = text          # for the trigger list, see _log_trigger
    if "PUT_YOUR" in TELEGRAM_BOT_TOKEN or "PUT_YOUR" in TELEGRAM_CHAT_ID:
        log.error("Telegram bot token / chat id not configured.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:      # result arrows / next result date and the chart links beside the stock (result_tag.py)
        import result_tag
        text = result_tag.decorate(text)
    except Exception:
        pass
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": f"{SCRIPT_TAG}\n{text}",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, data=payload, timeout=15)
        if resp.status_code == 200:
            return True
        log.error("Telegram send failed [%s]: %s", resp.status_code, resp.text[:300])
        # Bad HTML (e.g. a stray '&' or '<') makes Telegram reject the whole
        # message with 400 "can't parse entities" -- retry as plain text.
        if resp.status_code == 400 and "parse" in resp.text.lower():
            payload.pop("parse_mode", None)
            payload["text"] = re.sub(r"</?(b|i|u|s|code|pre)>|<a [^>]*>|</a>", "", payload["text"])
            resp = requests.post(url, data=payload, timeout=15)
            if resp.status_code == 200:
                return True
            log.error("Telegram plain-text retry failed [%s]: %s", resp.status_code, resp.text[:300])
        return False
    except Exception as e:
        log.error("Telegram send exception: %s", e)
        return False

# ----------------------------------------------------------------------
# HOLIDAY CHECKER
# ----------------------------------------------------------------------
def is_market_holiday(d: datetime.date) -> bool:
    if d.weekday() >= 5:  # Saturday or Sunday
        return True
    return d.isoformat() in MARKET_HOLIDAYS_2026_2027

# ----------------------------------------------------------------------
# LOCAL SECTOR CACHE & UNIFIED TAG FORMATTER
# ----------------------------------------------------------------------
def get_cached_sector(symbol: str) -> str:
    cache = {}
    if SECTOR_CACHE_FILE.exists():
        try:
            cache = json.loads(SECTOR_CACHE_FILE.read_text())
        except Exception:
            pass
            
    if symbol in cache:
        return cache[symbol]
        
    try:
        sector = yf.Ticker(f"{symbol}.NS").info.get("sector", "Unknown")
    except Exception:
        sector = "Unknown"
        
    cache[symbol] = sector
    try:
        SECTOR_CACHE_FILE.write_text(json.dumps(cache, indent=2))
    except Exception as e:
        log.error("Could not write to sector cache: %s", e)
        
    return sector

def get_rs_and_sector_tag(symbol: str, c_rsi: float, momentum_state: dict) -> str:
    if c_rsi is None:
        return ""
        
    watchlist = momentum_state.get("watchlist", {})
    entry = watchlist.get(symbol, {})
    rs_rank = entry.get("rs_rank", "N/A")
    
    sector = get_cached_sector(symbol)
    
    matched_custom_key = None
    for c_key, c_data in CUSTOM_SECTORS_CACHE.items():
        if symbol in c_data.get("components", []):
            matched_custom_key = c_key
            break
            
    if matched_custom_key:
        sec_rsi = momentum_state.get("sector_rsis", {}).get(matched_custom_key, 50.0)
        sec_name = CUSTOM_SECTORS_CACHE[matched_custom_key].get("name", "CustomSector")
    else:
        yf_to_index = {
            "Financial Services": "^CNXFIN", "Technology": "^CNXIT", "Healthcare": "^CNXPHARMA",
            "Consumer Cyclical": "^CNXAUTO", "Basic Materials": "^CNXMETAL", "Consumer Defensive": "^CNXFMCG",
            "Energy": "^CNXENERGY", "Real Estate": "^CNXREALTY", "Industrials": "^CNXINFRA",
            "Communication Services": "^CNXMEDIA", "Utilities": "^CNXENERGY"
        }
        sec_ticker = yf_to_index.get(sector, "^CRSLDX")
        sec_rsi = momentum_state.get("sector_rsis", {}).get(sec_ticker, 50.0)
        sec_name = sector.replace(" ", "") if sector != "Unknown" else "BroadMarket"
        
    rsi_display = f"<b>{c_rsi:.1f}</b>" if c_rsi > sec_rsi else f"{c_rsi:.1f}"
    sec_name = str(sec_name).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"\n🎯 RS {rs_rank} | Stock RSI: {rsi_display} | {sec_name} RSI: {sec_rsi:.1f}"

def get_earnings_tag(symbol: str) -> str:
    clean_sym = symbol.strip().upper()
    now_dt = get_ist_now().date()

    if clean_sym in EARNINGS_MAP:
        try:
            target_date = datetime.datetime.strptime(str(EARNINGS_MAP[clean_sym]), "%Y-%m-%d").date()
            if target_date > now_dt:
                return f" | 📅 EE {target_date.strftime('%d %b')}"
            else:
                days_ago = (now_dt - target_date).days
                if days_ago <= 30:
                    return f" | 📢 E {target_date.strftime('%d %b')}"
        except Exception:
            pass

    try:
        ticker = yf.Ticker(f"{clean_sym}.NS")
        if hasattr(ticker, "get_earnings_dates"):
            ed = ticker.get_earnings_dates(limit=5)
            if ed is not None and not ed.empty:
                now_utc = pd.Timestamp.now(tz="UTC")
                future = ed[ed.index >= now_utc].index
                past = ed[ed.index < now_utc].index

                if not future.empty:
                    next_d = future.min()
                    return f" | 📅 EE {next_d.strftime('%d %b')}"
                elif not past.empty:
                    last_d = past.max()
                    if (now_utc - last_d).days <= 30:
                        return f" | 📢 E {last_d.strftime('%d %b')}"
    except Exception:
        pass

    return ""

# ----------------------------------------------------------------------
# FYERS AUTHENTICATION
# ----------------------------------------------------------------------

def get_fyers_access_token():
    if not fyersModel: return None
        
    os.makedirs(CACHE_DIR, exist_ok=True)
    if os.path.exists(TOKEN_FILE):
        mtime = os.path.getmtime(TOKEN_FILE)
        if time.strftime("%Y-%m-%d", time.localtime(mtime)) == time.strftime("%Y-%m-%d"):
            with open(TOKEN_FILE, "r") as f:
                token = f.read().strip()
                if token: return token

    totp_key = os.environ.get("FYERS_TOTP_KEY")
    pin = os.environ.get("FYERS_PIN")
    
    if totp_key and pin and pyotp:
        try:
            b64_fyers_id = base64.b64encode(LOGIN_ID.encode()).decode()
            b64_pin = base64.b64encode(str(pin).encode()).decode()
            s = requests.Session()
            res1 = s.post("https://api-t2.fyers.in/vagator/v2/send_login_otp_v2", json={"fy_id": b64_fyers_id, "app_id": "2"})
            req_key = res1.json()["request_key"]
            otp = pyotp.TOTP(totp_key).now()
            res2 = s.post("https://api-t2.fyers.in/vagator/v2/verify_otp", json={"request_key": req_key, "otp": otp})
            req_key2 = res2.json()["request_key"]
            res3 = s.post("https://api-t2.fyers.in/vagator/v2/verify_pin_v2", json={"request_key": req_key2, "identity_type": "pin", "identifier": b64_pin})
            access_token = res3.json()["data"]["access_token"]
            
            headers = {"authorization": f"Bearer {access_token}", "content-type": "application/json"}
            payload = {
                "fyers_id": LOGIN_ID, "app_id": CLIENT_ID[:-4], "redirect_uri": REDIRECT_URI,
                "appType": "100", "code_challenge": "", "state": "abcdefg", "scope": "", 
                "nonce": "", "response_type": "code", "create_cookie": True
            }
            res4 = s.post("https://api.fyers.in/api/v2/generate-authcode", json=payload, headers=headers)
            auth_code = res4.json()["data"]["code"]
            
            session = fyersModel.SessionModel(client_id=CLIENT_ID, secret_key=SECRET_KEY, redirect_uri=REDIRECT_URI, response_type="code", grant_type="authorization_code")
            session.set_token(auth_code)
            response = session.generate_token()
            
            if response.get("s") == "ok":
                final_token = response["access_token"]
                with open(TOKEN_FILE, "w") as f:
                    f.write(final_token)
                return final_token
        except Exception:
            pass

    if not sys.stdin.isatty(): return None
    session = fyersModel.SessionModel(client_id=CLIENT_ID, secret_key=SECRET_KEY, redirect_uri=REDIRECT_URI, response_type="code", grant_type="authorization_code")
    auth_url = session.generate_authcode()
    print(f"\n👉  {auth_url}\n")
    user_input = input("Paste redirected URL / auth_code: ").strip()

    auth_code = user_input
    if "auth_code=" in user_input:
        try:
            parsed_url = urlparse(user_input)
            query_params = parse_qs(parsed_url.query)
            if "auth_code" in query_params:
                auth_code = query_params["auth_code"][0]
        except Exception:
            match = re.search(r"auth_code=([^&]+)", user_input)
            if match: auth_code = match.group(1)

    session.set_token(auth_code)
    response = session.generate_token()
    if response.get("s") == "ok" and "access_token" in response:
        access_token = response["access_token"]
        with open(TOKEN_FILE, "w") as f: f.write(access_token)
        return access_token
    return None

# ----------------------------------------------------------------------
# TECHNICAL MATH & LIVE ENGINE
# ----------------------------------------------------------------------

def get_ist_now():
    if IST: return datetime.datetime.now(IST)
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)

def ist_today() -> datetime.date:
    # GitHub runners are on UTC; always reason about the trading day in IST.
    return get_ist_now().date()

def is_market_hours_now() -> bool:
    now = get_ist_now()
    if is_market_holiday(now.date()): return False
    # 9:00-9:15 is pre-open: quotes carry yesterday's/indicative values and zero
    # volume, which corrupts the synthetic "today" candle -> start at 9:15.
    start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    end = now.replace(hour=15, minute=30, second=0, microsecond=0)
    return start <= now <= end

def get_rsi_series(close_prices_series, period=14):
    delta = close_prices_series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    avg_gain = gain.ewm(com=period - 1, min_periods=1, adjust=False).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=1, adjust=False).mean()
    rs = avg_gain / avg_loss
    rs = rs.replace([np.inf], 999999.0)
    rs = rs.replace([-np.inf], 0.0)
    rs = rs.fillna(0.0)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.clip(0.0, 100.0)
    return rsi

def rsi_fyers_tradingview(close_prices, period=RSI_PERIOD):
    if len(close_prices) < period + 1: return None
    df = pd.DataFrame({"close": close_prices})
    rsi_series = get_rsi_series(df["close"], period)
    rsi_series.iloc[:period] = np.nan
    latest_rsi = rsi_series.iloc[-1]
    return float(latest_rsi) if not pd.isna(latest_rsi) else None

def get_live_metrics(fyers, symbol: str, exchange: str = "NSE") -> dict:
    if fyers and is_market_hours_now():
        try:
            m = _fyers_live_metrics(fyers, symbol, exchange)
            if m: return m
        except Exception as e:
            # A network error / non-dict response used to escape and abort the whole
            # watchlist loop (and skip saving alert state) -> fall back to Yahoo instead.
            log.warning("Fyers live metrics failed for %s: %s -- falling back to Yahoo", symbol, e)
    return _yahoo_live_metrics(symbol, exchange)

def _fyers_live_metrics(fyers, symbol: str, exchange: str = "NSE") -> dict:
    time.sleep(0.35) 
    fyers_sym = f"{exchange}:{symbol}-EQ" if not symbol.isdigit() else f"BSE:{symbol}-EQ"
    data = {
        "symbol": fyers_sym, "resolution": "D", "date_format": "1",
        "range_from": (ist_today() - datetime.timedelta(days=365)).strftime("%Y-%m-%d"),
        "range_to": ist_today().strftime("%Y-%m-%d"), "cont_flag": "1"
    }
    resp = fyers.history(data=data)
    
    # Handle Rate Limit / -360 Error
    if isinstance(resp, dict) and (resp.get("code") == -360 or "limit" in str(resp.get("message", "")).lower() or "429" in str(resp.get("message", ""))):
        log.warning(f"Fyers Rate Limit hit (-360) on {symbol} (history). Sleeping 3s...")
        time.sleep(3.0)
        resp = fyers.history(data=data)
        
    if resp.get("s") != "ok" or "candles" not in resp:
        fyers_sym = f"{exchange}:{symbol}-SM"
        data["symbol"] = fyers_sym
        resp = fyers.history(data=data)
        if isinstance(resp, dict) and (resp.get("code") == -360 or "limit" in str(resp.get("message", "")).lower()):
            time.sleep(3.0)
            resp = fyers.history(data=data)
        
        if resp.get("s") != "ok" or "candles" not in resp:
            fyers_sym = f"{exchange}:{symbol}-BE"
            data["symbol"] = fyers_sym
            resp = fyers.history(data=data)
            if isinstance(resp, dict) and (resp.get("code") == -360 or "limit" in str(resp.get("message", "")).lower()):
                time.sleep(3.0)
                resp = fyers.history(data=data)
            
    if resp.get("s") == "ok" and "candles" in resp:
        candles = resp["candles"]
        if len(candles) >= 5:
            df = pd.DataFrame(candles, columns=["timestamp", "Open", "High", "Low", "Close", "Volume"])
            df["date"] = pd.to_datetime(df["timestamp"], unit='s', utc=True).dt.tz_convert("Asia/Kolkata")
            df.set_index("date", inplace=True)
            
            try:
                q_resp = fyers.quotes(data={"symbols": fyers_sym})
                # Handle Rate Limit on Quotes
                if isinstance(q_resp, dict) and (q_resp.get("code") == -360 or "limit" in str(q_resp.get("message", "")).lower() or "429" in str(q_resp.get("message", ""))):
                    log.warning(f"Fyers Rate Limit hit (-360) on {symbol} (quotes). Sleeping 3s...")
                    time.sleep(3.0)
                    q_resp = fyers.quotes(data={"symbols": fyers_sym})
                    
                if q_resp.get("s") == "ok" and q_resp.get("d"):
                    v = q_resp["d"][0]["v"]
                    live_price, live_open, live_vol, live_high, live_low = float(v["lp"]), float(v["open_price"]), float(v["volume"]), float(v["high_price"]), float(v["low_price"])
                    last_idx = df.index[-1]
                    if live_price <= 0 or live_open <= 0 or live_low <= 0:
                        pass  # not traded yet today -> zeros would fake a crash candle
                    elif last_idx.date() == ist_today():
                        df.loc[last_idx, "Close"] = live_price
                        df.loc[last_idx, "Open"] = live_open
                        df.loc[last_idx, "Volume"] = live_vol
                        df.loc[last_idx, "High"] = live_high
                        df.loc[last_idx, "Low"] = live_low
                    else:
                        new_idx = pd.Timestamp.now(tz="Asia/Kolkata")
                        df.loc[new_idx] = {
                            "Open": live_open, "High": live_high, "Low": live_low,
                            "Close": live_price, "Volume": live_vol, "timestamp": int(time.time())
                        }
            except Exception:
                pass

            closes = df["Close"]
            today, yesterday = df.iloc[-1], df.iloc[-2]
            day3_ago = df.iloc[-4] if len(df) >= 4 else yesterday
            weekly_closes = closes.resample('W-FRI').last().dropna()
            weekly_rsi = rsi_fyers_tradingview(weekly_closes.tolist(), RSI_PERIOD) if len(weekly_closes) > 14 else 50.0

            price, open_price, prev_close = float(today["Close"]), float(today["Open"]), float(yesterday["Close"])

            return {
                "price": price, "volume": float(today["Volume"]), "prev_close": prev_close,
                "prev_volume": float(yesterday["Volume"]), "close_3d_ago": float(day3_ago["Close"]),
                "rsi": rsi_fyers_tradingview(closes.tolist(), RSI_PERIOD), "weekly_rsi": weekly_rsi,
                "open_price": open_price, "high_price": float(today["High"]), "low_price": float(today["Low"]),
                "open_change_rs": price - open_price, "open_change_pct": ((price - open_price) / open_price * 100) if open_price else 0.0,
                "day_change_rs": price - prev_close, "day_change_pct": ((price - prev_close) / prev_close * 100) if prev_close else 0.0,
                "ema_10": float(closes.ewm(span=10, adjust=False).mean().iloc[-1]),
                "ema_20": float(closes.ewm(span=20, adjust=False).mean().iloc[-1]),
                "ema_21": float(closes.ewm(span=21, adjust=False).mean().iloc[-1]),
                "ema_50": float(closes.ewm(span=50, adjust=False).mean().iloc[-1]),
                "ema_100": float(closes.ewm(span=100, adjust=False).mean().iloc[-1]),
                "ema_200": float(closes.ewm(span=200, adjust=False).mean().iloc[-1]),
                "sma_50": float(closes.rolling(50).mean().iloc[-1] if len(closes) >= 50 else 0),
                "sma_200": float(closes.rolling(200).mean().iloc[-1] if len(closes) >= 200 else 0),
                "sma_vol_5": float(df["Volume"].rolling(5).mean().iloc[-1]) if len(df) >= 5 else 0.0,
                "sma_vol_20": float(df["Volume"].rolling(20).mean().iloc[-1]) if len(df) >= 20 else 0.0,
            }

    return None

def _yahoo_live_metrics(symbol: str, exchange: str = "NSE") -> dict:
    yahoo_ticker = f"{symbol}.NS" if exchange.upper() == "NSE" else f"{symbol}.BO"
    try:
        hist = yf.Ticker(yahoo_ticker).history(period="1y", interval="1d")
        return metrics_from_daily(hist)
    except Exception:
        return None

def metrics_from_daily(hist: pd.DataFrame) -> dict:
    """Live-style metrics where the LAST row of `hist` is 'today' (shared with the backtest)."""
    try:
        if hist.empty or len(hist) < 5: return None
        closes = hist["Close"]
        today, yesterday = hist.iloc[-1], hist.iloc[-2]
        day3_ago = hist.iloc[-4] if len(hist) >= 4 else yesterday
        weekly_closes = closes.resample('W-FRI').last().dropna()
        weekly_rsi = rsi_fyers_tradingview(weekly_closes.tolist(), RSI_PERIOD) if len(weekly_closes) > 14 else 50.0

        price, open_price, prev_close = float(today["Close"]), float(today["Open"]), float(yesterday["Close"])

        return {
            "price": price, "volume": float(today["Volume"]), "prev_close": prev_close,
            "prev_volume": float(yesterday["Volume"]), "close_3d_ago": float(day3_ago["Close"]),
            "rsi": rsi_fyers_tradingview(closes.tolist(), RSI_PERIOD), "weekly_rsi": weekly_rsi,
            "open_price": open_price, "high_price": float(today["High"]), "low_price": float(today["Low"]),
            "open_change_rs": price - open_price, "open_change_pct": ((price - open_price) / open_price * 100) if open_price else 0.0,
            "day_change_rs": price - prev_close, "day_change_pct": ((price - prev_close) / prev_close * 100) if prev_close else 0.0,
            "ema_10": float(closes.ewm(span=10, adjust=False).mean().iloc[-1]),
            "ema_20": float(closes.ewm(span=20, adjust=False).mean().iloc[-1]),
            "ema_21": float(closes.ewm(span=21, adjust=False).mean().iloc[-1]),
            "ema_50": float(closes.ewm(span=50, adjust=False).mean().iloc[-1]),
            "ema_100": float(closes.ewm(span=100, adjust=False).mean().iloc[-1]),
            "ema_200": float(closes.ewm(span=200, adjust=False).mean().iloc[-1]),
            "sma_50": float(closes.rolling(50).mean().iloc[-1] if len(closes) >= 50 else 0),
            "sma_200": float(closes.rolling(200).mean().iloc[-1] if len(closes) >= 200 else 0),
            "sma_vol_5": float(hist["Volume"].rolling(5).mean().iloc[-1]) if len(hist) >= 5 else 0.0,
            "sma_vol_20": float(hist["Volume"].rolling(20).mean().iloc[-1]) if len(hist) >= 20 else 0.0,
        }
    except Exception:
        return None

def get_baseline_metrics(fyers, symbol: str, date: datetime.date, exchange="NSE"):
    if fyers and is_market_hours_now():
        time.sleep(0.35)
        fyers_sym = f"{exchange}:{symbol}-EQ" if not symbol.isdigit() else f"BSE:{symbol}-EQ"
        data = {
            "symbol": fyers_sym, "resolution": "D", "date_format": "1",
            "range_from": (date - datetime.timedelta(days=365)).strftime("%Y-%m-%d"),
            "range_to": (date + datetime.timedelta(days=7)).strftime("%Y-%m-%d"), "cont_flag": "1"
        }
        resp = fyers.history(data=data)
        
        # Handle Rate Limit / -360 Error
        if isinstance(resp, dict) and (resp.get("code") == -360 or "limit" in str(resp.get("message", "")).lower() or "429" in str(resp.get("message", ""))):
            log.warning(f"Fyers Rate Limit hit (-360) on {symbol} (baseline). Sleeping 3s...")
            time.sleep(3.0)
            resp = fyers.history(data=data)
            
        if resp.get("s") != "ok" or "candles" not in resp:
            data["symbol"] = f"{exchange}:{symbol}-SM"
            resp = fyers.history(data=data)
            if isinstance(resp, dict) and (resp.get("code") == -360 or "limit" in str(resp.get("message", "")).lower()):
                time.sleep(3.0)
                resp = fyers.history(data=data)
                
        if resp.get("s") == "ok" and "candles" in resp:
            candles = resp["candles"]
            if len(candles) >= 2:
                df = pd.DataFrame(candles, columns=["timestamp", "Open", "High", "Low", "Close", "Volume"])
                df["date"] = pd.to_datetime(df["timestamp"], unit='s', utc=True).dt.tz_convert("Asia/Kolkata").dt.date
                df.set_index("date", inplace=True)
                
                idx = next((d for d in df.index if d >= date), None)
                if idx:
                    closes_up_to = df.loc[:idx, "Close"]
                    return {
                        "day_high": float(df.loc[idx, "High"]), "day_low": float(df.loc[idx, "Low"]),
                        "baseline_rsi": rsi_fyers_tradingview(closes_up_to.tolist(), RSI_PERIOD), "actual_date": idx,
                    }

    yahoo_ticker = f"{symbol}.NS" if exchange.upper() == "NSE" else f"{symbol}.BO"
    try:
        hist = yf.Ticker(yahoo_ticker).history(start=date - datetime.timedelta(days=365), end=date + datetime.timedelta(days=7))
        if hist.empty: return None

        hist_dates = [d.date() if hasattr(d, "date") else d for d in hist.index]
        idx_dt = next((d for d in hist_dates if d >= date), None)
        if idx_dt:
            idx = hist_dates.index(idx_dt)
            closes_up_to = hist["Close"].iloc[: idx + 1]
            return {
                "day_high": float(hist["High"].iloc[idx]), "day_low": float(hist["Low"].iloc[idx]),
                "baseline_rsi": rsi_fyers_tradingview(closes_up_to.tolist(), RSI_PERIOD), "actual_date": hist_dates[idx],
            }
    except Exception:
        pass
    return None

# ----------------------------------------------------------------------
# MOMENTUM SCREENING & TECHNICAL CRITERIA (Batch End-of-Day)
# ----------------------------------------------------------------------

def calculate_custom_index_rsi_from_cache(custom_sector_key: str, rsi_period: int = RSI_PERIOD) -> float:
    data = CUSTOM_SECTORS_CACHE.get(custom_sector_key)
    if not data or "history" not in data:
        return 50.0
    history_list = data["history"]
    closes = [item["close"] for item in history_list]
    rsi_val = rsi_fyers_tradingview(closes, rsi_period)
    return rsi_val if rsi_val is not None else 50.0

def fetch_batch_history(tickers: list) -> dict:
    result = {}
    try:
        data = yf.download(tickers=" ".join(tickers), period=HISTORY_PERIOD, interval="1d", group_by="ticker", threads=True, progress=False, auto_adjust=False)
    except Exception:
        return result

    if len(tickers) == 1:
        t = tickers[0]
        if not data.empty: result[t] = data.dropna(how="all")
        return result

    for t in tickers:
        try:
            df = data[t].dropna(how="all")
            if not df.empty: result[t] = df
        except Exception:
            continue
    return result

def get_trend_template_status(closes: pd.Series) -> dict:
    if len(closes) < 210: return None
    sma50, sma150, sma200 = closes.rolling(50).mean(), closes.rolling(150).mean(), closes.rolling(200).mean()
    price = float(closes.iloc[-1])
    s50, s150, s200 = float(sma50.iloc[-1]), float(sma150.iloc[-1]), float(sma200.iloc[-1])

    sma200_prior = sma200.iloc[-1 - SMA200_TREND_LOOKBACK_DAYS] if len(sma200) > SMA200_TREND_LOOKBACK_DAYS else None
    sma200_rising = bool(sma200_prior is not None and s200 > float(sma200_prior))
    window = closes[-252:] if len(closes) >= 252 else closes
    fifty2w_high, fifty2w_low = float(window.max()), float(window.min())

    near_high = price >= (1 - NEAR_52W_HIGH_PCT / 100) * fifty2w_high
    above_low = price >= (1 + ABOVE_52W_LOW_PCT / 100) * fifty2w_low
    stage2 = bool(price > s50 > s150 > s200 and sma200_rising and near_high and above_low)

    return {
        "sma50": s50, "sma150": s150, "sma200": s200, "sma200_rising": sma200_rising,
        "stage2": stage2, "fifty2w_high": fifty2w_high, "fifty2w_low": fifty2w_low, "near_high": near_high,
    }

def detect_vcp_setup(df: pd.DataFrame, p: dict = VCP_PARAMS) -> dict:
    """Minervini VCP with right-side tightness, on COMPLETED daily bars.
    Stage-2 trend -> base (highest high of last ~65 sessions to today) -> successively
    smaller pullbacks (contractions) -> tight last week on dried-up volume, just under
    the pivot. Returns JSON-safe fields, or None."""
    try:
        d = df[["High", "Low", "Close", "Volume"]].dropna()
        if len(d) < 210:
            return None
        c, h, l, v = (d[k].values.astype(float) for k in ("Close", "High", "Low", "Volume"))
        close, n = c[-1], len(c)

        cs = pd.Series(c)
        sma50, sma150, sma200 = (cs.rolling(w).mean().values for w in (50, 150, 200))
        if not (close > sma50[-1] > sma150[-1] > sma200[-1] and sma200[-1] > sma200[-22]):
            return None
        hi52, lo52 = h[-252:].max(), l[-252:].min()
        if close < 0.75 * hi52 or close < 1.30 * lo52:
            return None

        win_start = n - p["base_max_len"]
        left = win_start + int(np.argmax(h[win_start:n - 5]))
        if n - left < p["base_min_len"]:
            return None
        base_hi, base_lo = h[left], l[left:].min()
        depth = (base_hi - base_lo) / base_hi * 100
        if not (p["depth_min"] <= depth <= p["depth_max"]):
            return None

        k = p["swing_k"]
        swings = [left] + [i for i in range(left + 1, n - k) if h[i] >= h[max(left, i - k):i + k + 1].max()]
        contractions = []
        for j, si in enumerate(swings):
            nxt = swings[j + 1] if j + 1 < len(swings) else n
            pb = (h[si] - l[si:nxt].min()) / h[si] * 100
            if pb >= p["min_pullback"]:
                contractions.append((si, pb))
        run = []   # trailing run of shrinking contractions
        for si, pb in reversed(contractions):
            if not run or pb >= run[-1][1] / p["shrink"]:
                run.append((si, pb))
            else:
                break
        run.reverse()
        if len(run) < p["min_contractions"] or run[-1][1] > p["last_max"]:
            return None

        td = p["tight_days"]
        tight = (h[-td:].max() - l[-td:].min()) / h[-td:].max() * 100
        avg50 = v[-50:].mean()
        dry = v[-5:].mean() / avg50 if avg50 > 0 else 9.0
        if tight > p["tight_max"] or dry > p["dryup_max"]:
            return None

        pivot = float(h[run[-1][0]:].max())
        dist = (pivot - close) / pivot * 100
        if not (0 <= dist <= p["pivot_dist_max"]):
            return None
        return {
            "pivot": round(float(pivot), 2), "stop": round(float(l[run[-1][0]:].min()), 2),
            "contractions": [round(float(x[1]), 1) for x in run],
            "base_depth": round(float(depth), 1), "base_len": int(n - left),
            "tight_pct": round(float(tight), 1), "dryup": round(float(dry), 2), "pivot_dist": round(float(dist), 1),
        }
    except Exception:
        return None

def ema21_pullback_fields(df: pd.DataFrame) -> dict:
    """21 EMA pullback pre-conditions from COMPLETED sessions (live distance checked intraday)."""
    try:
        d = df[["High", "Low", "Close"]].dropna()
        if len(d) < 210:
            return {"ema21_setup_ok": False}
        c, h, l = d["Close"], d["High"].values, d["Low"].values
        e21 = c.ewm(span=21, adjust=False).mean().values
        s50, s200 = c.rolling(50).mean().values, c.rolling(200).mean().values
        lb = EMA21_FIRST_TOUCH_LOOKBACK
        uptrend = c.iloc[-1] > s50[-1] > s200[-1] and e21[-1] > e21[-6]
        first_touch = bool((l[-lb:] > e21[-lb:]).all())
        extended = h[-15:].max() >= e21[-1] * (1 + EMA21_MIN_EXTENSION_PCT / 100)
        return {"ema21_setup_ok": bool(uptrend and first_touch and extended),
                "ema21_prev": round(float(e21[-1]), 2), "ema21_ext_high": round(float(h[-15:].max()), 2)}
    except Exception:
        return {"ema21_setup_ok": False}

def detect_ipo_base(df: pd.DataFrame) -> dict:
    """IPO base on COMPLETED sessions since listing: the post-listing high is >= 3 weeks old,
    the correction from it is 12-35%, price is back within 10% of it and the last week is tight."""
    try:
        d = df[["High", "Low", "Close", "Volume"]].dropna()
        n = len(d)
        if not (IPO_MIN_SESSIONS <= n <= IPO_MAX_SESSIONS):
            return None
        h, l, c, v = (d[k].values.astype(float) for k in ("High", "Low", "Close", "Volume"))
        hi_idx = int(np.argmax(h))
        pivot = h[hi_idx]
        since = n - 1 - hi_idx
        if since < IPO_MIN_SESSIONS_SINCE_HIGH:
            return None
        depth = (pivot - l[hi_idx:].min()) / pivot * 100
        dist = (pivot - c[-1]) / pivot * 100
        tight = (h[-5:].max() - l[-5:].min()) / h[-5:].max() * 100
        if not (IPO_BASE_DEPTH_MIN <= depth <= IPO_BASE_DEPTH_MAX and 0 <= dist <= IPO_PIVOT_DIST_MAX and tight <= IPO_TIGHT_MAX):
            return None
        return {"pivot": round(float(pivot), 2), "base_low": round(float(l[hi_idx:].min()), 2),
                "depth": round(float(depth), 1), "pivot_dist": round(float(dist), 1), "tight_pct": round(float(tight), 1),
                "sessions_listed": int(n), "sessions_since_high": int(since),
                "avg_vol_20": float(v[-20:].mean())}
    except Exception:
        return None

# ---- IPO Gap-Hold: big thrust day on heavy volume, then a tight hold near the top (patch_github_gap_hold.py) ----
GAPHOLD_LOOKBACK = 30          # thrust day within the last 30 sessions
GAPHOLD_MIN_MOVE = 15.0        # close vs previous close, %
GAPHOLD_MIN_VOL_X = 5.0        # volume vs the 20 sessions before (or all sessions since listing if fewer, min 5)
GAPHOLD_MIN_HOLD = 5           # sessions held since the thrust
GAPHOLD_MAX_DEPTH = 12.0       # deepest low since the thrust vs the high since the thrust, %
GAPHOLD_TIGHT_MAX = 10.0       # last 5 sessions' range, %
_IPO_GAPHOLD = {}              # filled by build_ipo_watch(), shown by the daily scan


def detect_ipo_gap_hold(df: pd.DataFrame) -> dict:
    """Gap-Hold on COMPLETED sessions since listing (see the GAPHOLD_ settings)."""
    try:
        d = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        n = len(d)
        if n < 10:
            return None
        o, h, l, c, v = (d[k].values.astype(float) for k in ("Open", "High", "Low", "Close", "Volume"))
        best = None
        for k in range(max(1, n - GAPHOLD_LOOKBACK), n - GAPHOLD_MIN_HOLD):
            move = (c[k] / c[k - 1] - 1) * 100
            prior = v[max(0, k - 20):k]
            if move < GAPHOLD_MIN_MOVE or len(prior) < 5 or prior.mean() <= 0:
                continue
            vx = v[k] / prior.mean()
            if vx < GAPHOLD_MIN_VOL_X:
                continue
            best = (k, move, vx)                      # the latest qualifying thrust wins
        if not best:
            return None
        k, move, vx = best
        top = h[k:].max()
        depth = (top - l[k + 1:].min()) / top * 100
        dist = (top - c[-1]) / top * 100
        tight = (h[-5:].max() - l[-5:].min()) / h[-5:].max() * 100
        if c[k + 1:].min() < l[k] or depth > GAPHOLD_MAX_DEPTH or not (0 <= dist <= 10.0) or tight > GAPHOLD_TIGHT_MAX:
            return None
        return {"thrust_date": str(d.index[k].date()), "move": round(float(move), 1), "vol_x": round(float(vx), 1),
                "gap": round(float((o[k] / c[k - 1] - 1) * 100), 1), "pivot": round(float(top), 2), "pivot_dist": round(float(dist), 1),
                "depth": round(float(depth), 1), "tight_pct": round(float(tight), 1), "held": int(n - 1 - k)}
    except Exception:
        return None


def get_recent_listings() -> dict:
    """{symbol: listing date ISO} for NSE mainboard EQ listings in the last year (cached weekly)."""
    if IPO_LISTINGS_CACHE_FILE.exists():
        try:
            cached = json.loads(IPO_LISTINGS_CACHE_FILE.read_text())
            if (datetime.datetime.now() - datetime.datetime.fromisoformat(cached["fetched_at"])).days < 7:
                return cached["listings"]
        except Exception:
            pass
    try:
        resp = requests.get(IPO_LISTINGS_URL, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text))
        df.columns = [c.strip() for c in df.columns]
        df = df[df["SERIES"].astype(str).str.strip() == "EQ"]
        df["lst"] = pd.to_datetime(df["DATE OF LISTING"].astype(str).str.strip(), format="%d-%b-%Y", errors="coerce")
        cutoff = pd.Timestamp(ist_today() - datetime.timedelta(days=IPO_MAX_LISTING_AGE_DAYS))
        rec = df[df["lst"] >= cutoff]
        listings = {str(r.SYMBOL).strip(): r.lst.date().isoformat() for r in rec.itertuples()}
        IPO_LISTINGS_CACHE_FILE.write_text(json.dumps({"fetched_at": datetime.datetime.now().isoformat(), "listings": listings}))
        return listings
    except Exception as e:
        log.warning("Recent listings fetch failed: %s", e)
        return {}

def build_ipo_watch() -> dict:
    listings = get_recent_listings()
    _IPO_GAPHOLD.clear()
    if not listings:
        return {}
    hist_map = fetch_batch_history([f"{s}.NS" for s in listings])
    watch = {}
    for sym, listed in listings.items():
        df = hist_map.get(f"{sym}.NS")
        if df is None or df.empty:
            continue
        listed_d = datetime.date.fromisoformat(listed)
        # Traded on NSE (SME platform) well before the mainboard listing -> not a new issue
        if (df.index.date < listed_d - datetime.timedelta(days=3)).sum() > 5:
            continue
        df = df[df.index.date >= listed_d]
        if len(df) and df.index[-1].date() == ist_today():
            df = df.iloc[:-1]
        base = detect_ipo_base(df)
        gh = detect_ipo_gap_hold(df)
        if not base and not gh:
            continue
        # Many "new listings" are old BSE companies newly listed on NSE (e.g. a batch on
        # 17 Aug 2026); their base is not an IPO base.
        try:
            bse = yf.Ticker(f"{sym}.BO").history(start=listed_d - datetime.timedelta(days=400),
                                                 end=listed_d - datetime.timedelta(days=3))
            if bse is not None and len(bse) > 5:
                continue
        except Exception:
            pass
        mcap = get_market_cap_cr(sym, "NSE")
        if mcap is not None and mcap < IPO_MIN_MCAP_CR:
            continue
        if base:
            watch[sym] = {**base, "listed": listed, "mcap_cr": mcap}
        if gh:
            _IPO_GAPHOLD[sym] = {**gh, "listed": listed, "mcap_cr": mcap}
    log.info("IPO base watch: %d of %d recent listings in a base; %d in a gap-hold.", len(watch), len(listings), len(_IPO_GAPHOLD))
    return watch

def volume_pace_mult(volume: float, avg_volume: float, now_ist) -> float:
    """Today's volume projected to a full session, as a multiple of avg_volume.
    The opening ~15 minutes carry outsized volume, so ~12% of the day is assumed done at 9:15."""
    if not avg_volume:
        return 0.0
    elapsed = (now_ist.hour * 60 + now_ist.minute) - (9 * 60 + 15)
    frac = min(1.0, max(0.12, 0.12 + 0.88 * elapsed / 375.0))
    return (volume / frac) / avg_volume

def get_market_cap_cr(symbol: str, exchange: str = "NSE") -> float:
    try:
        t = yf.Ticker(f"{symbol.strip().upper()}{'.NS' if exchange.upper() == 'NSE' else '.BO'}")
        mcap = t.fast_info.get("marketCap") or t.fast_info.get("market_cap")
        if mcap: return float(mcap) / 1e7
    except Exception:
        pass
    return None

def detect_rsi_setups(closes: pd.Series) -> dict:
    """Levels for the RSI_ scanners from COMPLETED daily bars: today's value of the falling RSI trendline (3+ swing-high
    touches, RSI under it up to yesterday), and the highest RSI of the last 60 sessions. The live RSI is compared with
    them late in the session. Shared by the daily scan and any backtest, so both run the same logic."""
    out = {"rsi_tl_line": None, "rsi_tl_touches": None, "rsi_hi60": None, "rsi_hi60_fresh": False}
    try:
        r = get_rsi_series(closes, RSI_PERIOD).values.astype(float)
        n = len(r)
        if n < RSI_HIGH_LOOKBACK + 20:
            return out
        k = 3
        # a swing high needs 3 completed bars after it; "today" is bar n and is not in the series
        swings = [i for i in range(max(k, n - RSI_TL_LOOKBACK), n - k) if r[i] >= r[i - k:i + k + 1].max()]
        best = None
        for ai in range(len(swings)):
            a = swings[ai]
            for b in swings[ai + 1:]:
                if b - a < 8 or r[b] >= r[a] - 2:
                    continue
                slope = (r[b] - r[a]) / (b - a)
                seg = np.arange(a, n)
                if (r[a:n] > r[a] + slope * (seg - a) + RSI_TL_TOL).any():
                    continue                               # RSI already went above the line
                touches = sum(1 for j in swings if j >= a and abs(r[j] - (r[a] + slope * (j - a))) <= RSI_TL_TOL)
                if best is None or touches > best[1]:
                    best = (float(r[a] + slope * (n - a)), int(touches))
        if best and best[1] >= RSI_TL_MIN_TOUCHES:
            out["rsi_tl_line"], out["rsi_tl_touches"] = round(best[0], 2), best[1]
        win = r[-RSI_HIGH_LOOKBACK:]
        out["rsi_hi60"] = round(float(win.max()), 2)
        # quiet = none of the last RSI_HIGH_QUIET sessions was itself a 60-session RSI high at or above RSI_HIGH_MIN
        fresh = True
        for t in range(n - RSI_HIGH_QUIET, n):
            if t - RSI_HIGH_LOOKBACK >= 0 and r[t] >= RSI_HIGH_MIN and r[t] > r[t - RSI_HIGH_LOOKBACK:t].max():
                fresh = False
                break
        out["rsi_hi60_fresh"] = fresh
        # Wilder averages of the last completed bar, so today's RSI can be worked out from a live price alone
        d = closes.diff()
        out["rsi_ag"] = round(float(d.where(d > 0, 0.0).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)
        out["rsi_al"] = round(float((-d.where(d < 0, 0.0)).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)
    except Exception:
        pass
    return out


def compute_symbol_fields(df: pd.DataFrame, mcap_cr) -> dict:
    """Watchlist fields for one stock from COMPLETED daily bars (shared by the daily
    scan and the backtest harness, so both run identical logic)."""
    closes, highs, lows, volumes = df["Close"].dropna(), df["High"].dropna(), df["Low"].dropna(), df["Volume"].dropna()
    if len(closes) < 210 or len(volumes) < 50: return None
    trend = get_trend_template_status(closes)
    if trend is None: return None
    
    rsi_series = get_rsi_series(closes, RSI_PERIOD)
    
    macro_low, macro_low_rsi = None, None
    if len(lows) >= MACRO_PIVOT_LOOKBACK_DAYS:
        window_lows = lows.iloc[-MACRO_PIVOT_LOOKBACK_DAYS:]
        m_low, m_idx = float(window_lows.min()), window_lows.idxmin()
        if m_idx in highs.index:
            subsequent_highs = highs.iloc[highs.index.get_loc(m_idx):]
            if float(subsequent_highs.max()) >= m_low * 1.05:
                macro_low = m_low
                macro_low_rsi = float(rsi_series.loc[m_idx]) if pd.notna(rsi_series.loc[m_idx]) else 50.0

    macro_high, macro_high_rsi = None, None
    if len(highs) >= MACRO_PIVOT_LOOKBACK_DAYS:
        window_highs = highs.iloc[-MACRO_PIVOT_LOOKBACK_DAYS:]
        m_high, m_idx = float(window_highs.max()), window_highs.idxmax()
        if m_idx in lows.index:
            subsequent_lows = lows.iloc[lows.index.get_loc(m_idx):]
            if float(subsequent_lows.min()) <= m_high * 0.95:
                macro_high = m_high
                macro_high_rsi = float(rsi_series.loc[m_idx]) if pd.notna(rsi_series.loc[m_idx]) else 50.0

    sos_peak_p, sos_peak_rsi = None, None
    if len(rsi_series) >= 30:
        window_rsi_thrust = rsi_series.iloc[-30:-3]
        max_thrust_rsi = float(window_rsi_thrust.max())
        if max_thrust_rsi >= 72.0:
            sos_peak_rsi = max_thrust_rsi
            sos_peak_p = float(highs.loc[window_rsi_thrust.idxmax()])
            
    box_high, box_low = None, None
    if len(highs) >= 60 and len(lows) >= 60:
        w_highs = highs.iloc[-60:]
        w_lows = lows.iloc[-60:]
        b_high = float(w_highs.max())
        b_low = float(w_lows.min())
        
        box_height_pct = ((b_high - b_low) / b_low) * 100
        # A 60-day high/low alone also "boxes" any trending stock. Require a real
        # rectangle: both edges tested at least twice (touches >= 5 sessions apart).
        def _touches(mask) -> int:
            n_t, last_i = 0, -99
            for i in np.where(mask)[0]:
                if i - last_i >= 5:
                    n_t, last_i = n_t + 1, i
            return n_t
        top_t = _touches(w_highs.values >= b_high * 0.97)
        bot_t = _touches(w_lows.values <= b_low * 1.03)
        if 10.0 <= box_height_pct <= 45.0 and top_t >= 2 and bot_t >= 2:
            box_high = b_high
            box_low = b_low

    descending_res, wedge_contraction = None, None
    if len(highs) >= 40 and len(lows) >= 40:
        w_h = highs.iloc[-40:]
        w_l = lows.iloc[-40:]
        p1_h = w_h.iloc[:-10]
        if not p1_h.empty:
            p1_idx = p1_h.argmax()
            p1_val = float(p1_h.iloc[p1_idx])
            if p1_idx + 4 < 38:
                p2_h = w_h.iloc[p1_idx + 4 : -2]
                if not p2_h.empty:
                    p2_local_idx = p2_h.argmax()
                    p2_val = float(p2_h.iloc[p2_local_idx])
                    p2_idx = p1_idx + 4 + p2_local_idx
                    if p2_val < p1_val:
                        dx = p2_idx - p1_idx
                        if dx > 0:
                            slope = (p2_val - p1_val) / dx
                            # index 39 = last completed session; project to today (40)
                            projected_res = p1_val + slope * (40 - p1_idx)
                            r5 = float((w_h.iloc[-5:] - w_l.iloc[-5:]).mean())
                            r20 = float((w_h.iloc[-20:] - w_l.iloc[-20:]).mean())
                            contraction = r5 / r20 if r20 > 0 else 1.0
                            if projected_res > float(w_l.iloc[-5:].min()):
                                descending_res = projected_res
                                wedge_contraction = contraction
    
    hva_fields = detect_volume_anchor(df)
    dtl_fields = detect_descending_channel(df)

    rs_return = (float(closes.iloc[-1]) / float(closes.iloc[-RS_LOOKBACK_DAYS]) - 1) * 100 if len(closes) > RS_LOOKBACK_DAYS and float(closes.iloc[-RS_LOOKBACK_DAYS]) > 0 else None
    
    fields = {
        **trend,
        "ath_high": float(highs.max()) if len(highs) > 0 else float(closes.max()),
        "vcp": detect_vcp_setup(df),
        **ema21_pullback_fields(df),
        "rs_return_6m": rs_return,
        "avg_volume_50d": float(volumes[-50:].mean()),
        # df holds completed sessions only, so the base is simply the last N of them
        "base_high": float(highs.iloc[-ZANGER_BASE_LOOKBACK_DAYS:].max()),
        "base_low": float(lows.iloc[-ZANGER_BASE_LOOKBACK_DAYS:].min()),
        "prev_close": float(closes.iloc[-1]),
        "monthly_rsi": rsi_fyers_tradingview(closes.resample('ME').last().dropna().tolist(), RSI_PERIOD) if len(closes.resample('ME').last().dropna()) > 14 else 50.0,
        "yesterday_rsi": rsi_fyers_tradingview(closes.tolist(), RSI_PERIOD),
        "ema_10_prev": float(closes.ewm(span=10, adjust=False).mean().iloc[-1]),
        "ema_21_prev": float(closes.ewm(span=21, adjust=False).mean().iloc[-1]),
        "ema_50_prev": float(closes.ewm(span=50, adjust=False).mean().iloc[-1]),
        "ema_100_prev": float(closes.ewm(span=100, adjust=False).mean().iloc[-1]),
        "ema_200_prev": float(closes.ewm(span=200, adjust=False).mean().iloc[-1]),
        "mcap_cr": mcap_cr,
        "macro_low": macro_low, "macro_low_rsi": macro_low_rsi,
        "macro_high": macro_high, "macro_high_rsi": macro_high_rsi,
        "sos_thrust_peak_price": sos_peak_p, "sos_thrust_peak_rsi": sos_peak_rsi,
        "box_high": box_high, "box_low": box_low, 
        "descending_res": descending_res, "wedge_contraction": wedge_contraction,
        **hva_fields, **dtl_fields,
    }
    return fields, rs_return


def get_market_uptrend() -> bool:
    """Nifty 50 last COMPLETED close above its 50-day SMA (None if unknown)."""
    try:
        n = yf.Ticker("^NSEI").history(period="6mo", interval="1d")["Close"].dropna()
        if len(n) and n.index[-1].date() == ist_today():
            n = n.iloc[:-1]
        if len(n) < 50:
            return None
        return bool(n.iloc[-1] > n.iloc[-50:].mean())
    except Exception as e:
        log.warning("Market regime check failed: %s", e)
        return None

def run_daily_momentum_scan(momentum_state: dict) -> dict:
    today_str = ist_today().isoformat()
    if momentum_state.get("last_scan_date") == today_str:
        return momentum_state

    symbols = get_universe_symbols()
    tickers = [f"{s}.NS" for s in symbols]
    log.info("Running daily momentum universe scan for %d symbols...", len(tickers))
    hist_map = fetch_batch_history(tickers)

    log.info("Fetching Baseline Sector & Custom Synthetic RSIs from JSON Cache...")
    sector_rsis = {}
    try:
        sec_data = yf.download(list(SECTOR_BENCHMARKS.keys()), period="3mo", interval="1d", group_by="ticker", threads=True, progress=False)
        for ticker in SECTOR_BENCHMARKS.keys():
            try:
                df_s = sec_data[ticker].dropna() if len(SECTOR_BENCHMARKS) > 1 else sec_data.dropna()
                if not df_s.empty:
                    s_rsi = rsi_fyers_tradingview(df_s["Close"].tolist(), RSI_PERIOD)
                    if s_rsi: sector_rsis[ticker] = s_rsi
            except Exception:
                pass
    except Exception as e:
        log.warning(f"Sector RSI fetch failed: {e}")
        
    for custom_key in CUSTOM_SECTORS_CACHE.keys():
        try:
            custom_rsi = calculate_custom_index_rsi_from_cache(custom_key, RSI_PERIOD)
            sector_rsis[custom_key] = custom_rsi
        except Exception:
            pass

    per_symbol_data = {}
    returns_6m = {}
    rsi_bounce_universe = {}
    reversal_universe = {}      # SETUP 9 (patch_github_reversal.py)
    early_universe = {}         # SETUP 10 (patch_github_reversal_early.py)
    tight_universe = {}         # SETUP 11 (patch_github_tight_breakout.py)
    base_universe = {}          # SETUP 12 (patch_github_reversal_base.py)

    for symbol in symbols:
        df = hist_map.get(f"{symbol}.NS")
        if df is None or df.empty or "Close" not in df.columns: continue
        # If the scan happens during the session, Yahoo's last row is today's partial
        # candle. Every "*_prev" / yesterday_rsi / pivot field below must be built from
        # completed sessions only, otherwise curl checks compare today against itself.
        if df.index[-1].date() == ist_today():
            df = df.iloc[:-1]
        closes, highs, lows, volumes = df["Close"].dropna(), df["High"].dropna(), df["Low"].dropna(), df["Volume"].dropna()
        if len(closes) < 210 or len(volumes) < 50: continue

        mcap_cr = get_market_cap_cr(symbol, "NSE")

        # SETUP 8 has its own market-cap band, so build it before the momentum filter below.
        bounce_fields = build_rsi_bounce_fields(closes, mcap_cr)
        if bounce_fields: rsi_bounce_universe[symbol] = bounce_fields
        try:      # SETUP 9: its own market-cap floor, so before the momentum filter below
            if mcap_cr is None or mcap_cr >= REV_MIN_MCAP_CR:
                rev_fields = detect_reversal_setup(df.dropna(subset=["Close", "High", "Low"]))
                if rev_fields: reversal_universe[symbol] = rev_fields
                early_fields = detect_reversal_early(df.dropna(subset=["Close", "High", "Low"]))
                if early_fields: early_universe[symbol] = early_fields
                base_fields = detect_reversal_base(df.dropna(subset=["Close", "High", "Low"]))
                if base_fields: base_universe[symbol] = base_fields
        except Exception as e:
            log.debug("Reversal fields failed for %s: %s", symbol, e)
        try:      # SETUP 11 (patch_github_tight_breakout.py)
            if mcap_cr is None or mcap_cr >= REV_MIN_MCAP_CR:
                tb_fields = detect_tight_base(df.dropna(subset=["Close", "High", "Low"]))
                if tb_fields: tight_universe[symbol] = tb_fields
        except Exception as e:
            log.debug("Tight base fields failed for %s: %s", symbol, e)

        if mcap_cr is not None and (mcap_cr < MIN_MARKET_CAP_CR or mcap_cr > MAX_MARKET_CAP_CR): continue

        res = compute_symbol_fields(df, mcap_cr)
        if res is None: continue
        per_symbol_data[symbol], rs_return = res
        if RSI_SETUPS_ENABLED:
            per_symbol_data[symbol].update(detect_rsi_setups(closes))
        if rs_return is not None: returns_6m[symbol] = rs_return

    sorted_syms = sorted(returns_6m.keys(), key=lambda s: returns_6m[s], reverse=True)
    rs_rank_pct = {s: round(100 * (1 - i / (len(sorted_syms) or 1)), 1) for i, s in enumerate(sorted_syms)}

    watchlist = {}
    stage2_vcp_list, momentum_leader_list = [], []
    _vcp_before = {s for s, e in (momentum_state.get("watchlist") or {}).items() if isinstance(e, dict) and e.get("vcp")}

    for symbol, d in per_symbol_data.items():
        rs_rank = rs_rank_pct.get(symbol)
        watchlist[symbol] = {**d, "rs_rank": rs_rank}
        if d.get("vcp"): stage2_vcp_list.append((symbol, rs_rank))
        if rs_rank is not None and rs_rank >= MOMENTUM_LEADER_RS_RANK_MIN and d["near_high"]: momentum_leader_list.append((symbol, rs_rank))

    stage2_vcp_list.sort(key=lambda x: (x[1] or 0), reverse=True)
    global _LAST_ALERT_TEXT
    for s, r in stage2_vcp_list:      # NEW VCP set-ups -> trigger list -> "VCP Setups" watchlist (patch_github_vcp_flex.py)
        if s in _vcp_before:
            continue
        try:
            v = per_symbol_data[s]["vcp"]
            safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            _LAST_ALERT_TEXT = (f"<b>{safe}</b> VCP set-up | pivot {v['pivot']:g} ({v['pivot_dist']:g}% away) | stop {v['stop']:g} | "
                                f"contractions {'-'.join(f'{x:g}' for x in v['contractions'])}% | 7d range {v['tight_pct']}% | vol {v['dryup']}x")
            _log_trigger("vcp_setup", per_symbol_data[s].get("prev_close"), {**per_symbol_data[s], "rs_rank": r})
        except Exception as e:
            log.debug("VCP set-up log failed for %s: %s", s, e)
    momentum_leader_list.sort(key=lambda x: (x[1] or 0), reverse=True)

    lines = [
        f"📊 <b>Daily Momentum Scan — {today_str}</b>",
        f"<i>Universe: {len(per_symbol_data)} stocks within ₹{MIN_MARKET_CAP_CR:,.0f} Cr – ₹{MAX_MARKET_CAP_CR:,.0f} Cr.</i>", "",
        f"🎯 <b>VCP — Right-Side Tight</b> ({len(stage2_vcp_list)} stocks)",
        "<i>Stage 2, shrinking pullbacks, tight last week on dried-up volume. Alert fires on a pivot break with volume.</i>",
    ]
    for s, r in stage2_vcp_list[:TOP_N_MOMENTUM]:
        v = per_symbol_data[s]["vcp"]
        e_tag = get_earnings_tag(s)
        lines.append(f"  {_list_name(s)} pivot ₹{v['pivot']:,.2f} ({v['pivot_dist']:.1f}% away) | "
                     f"T {'→'.join(f'{x:g}' for x in v['contractions'])}% | 7d range {v['tight_pct']}% | "
                     f"vol {v['dryup']}x | RS {r}{e_tag}")
    try:
        ipo_watch = build_ipo_watch()
    except Exception as e:
        log.warning("IPO base scan failed: %s", e)
        ipo_watch = {}
    ipo_sorted = sorted(ipo_watch.items(), key=lambda kv: kv[1]["pivot_dist"])
    lines += ["", f"🆕 <b>IPO Base (listed &lt; 12 months)</b> ({len(ipo_watch)} stocks)",
              "<i>Post-listing high is 3+ weeks old, 12-35% correction, back near the high and tight. Alert fires on a break of the high with volume.</i>"]
    for s, b in ipo_sorted[:TOP_N_MOMENTUM]:
        lines.append(f"  {_list_name(s)} pivot ₹{b['pivot']:,.2f} ({b['pivot_dist']:.1f}% away) | base {b['sessions_since_high']}d, "
                     f"{b['depth']}% deep | 5d range {b['tight_pct']}% | listed {b['listed']}")
    if _IPO_GAPHOLD:      # patch_github_gap_hold.py
        lines += ["", f"🚩 <b>IPO Gap-Hold</b> ({len(_IPO_GAPHOLD)} stocks)",
                  f"<i>New listing: a {GAPHOLD_MIN_MOVE:g}%+ day on {GAPHOLD_MIN_VOL_X:g}x+ volume, then {GAPHOLD_MIN_HOLD}+ sessions holding "
                  f"within {GAPHOLD_MAX_DEPTH:g}% of the top, last week tight. Pivot = high since that day.</i>"]
        for s, g in sorted(_IPO_GAPHOLD.items(), key=lambda kv: kv[1]["pivot_dist"])[:TOP_N_MOMENTUM]:
            name = _list_name(s) if "_list_name" in globals() else f"<b>{s}</b>"
            lines.append(f"  {name} pivot ₹{g['pivot']:,.2f} ({g['pivot_dist']:.1f}% away) | {g['thrust_date'][5:]} +{g['move']:g}% on "
                         f"{g['vol_x']:g}x vol, held {g['held']}d, {g['depth']}% deep | 5d range {g['tight_pct']}%")
    lines += ["", f"🌟 <b>Momentum Leaders</b> ({len(momentum_leader_list)} stocks)"]
    for s, r in momentum_leader_list[:TOP_N_MOMENTUM]:
        e_tag = get_earnings_tag(s)
        lines.append(f"  {_list_name(s)} (RS rank {r}){e_tag}")
    _send_long("\n".join(lines))      # split between sections if over Telegram's limit (patch_github_list_links.py)
    
    try:      # SETUP 8 also scans stocks outside the index list (see RSIB_EXTRA_FILE)
        rsi_bounce_universe.update(build_rsi_bounce_extras(set(symbols)))
    except Exception as e:
        log.warning("RSI bounce extras failed: %s", e)
    try:      # SETUP 9 also scans the laptop's list of smaller and SME stocks (REV_EXTRA_FILE)
        reversal_universe.update(build_reversal_extras(set(symbols)))
    except Exception as e:
        log.warning("Reversal extras failed: %s", e)
    log.info("Reversal (higher low): %d stocks set up for today's turn check.", len(reversal_universe))
    return {"last_scan_date": today_str, "watchlist": watchlist, "sector_rsis": sector_rsis, "rsi_bounce_universe": rsi_bounce_universe,
            "reversal_universe": reversal_universe, "rev_last": momentum_state.get("rev_last") or {},
            "early_universe": {**early_universe, **_EARLY_EXTRA}, "early_last": momentum_state.get("early_last") or {},
            "tight_universe": {**tight_universe, **_TIGHT_EXTRA}, "tight_last": momentum_state.get("tight_last") or {},
            "tight_scan": momentum_state.get("tight_scan") or {},
            "base_universe": {**base_universe, **_BASE_EXTRA}, "base_last": momentum_state.get("base_last") or {},
            "base_scan": momentum_state.get("base_scan") or {},
            "early_scan": momentum_state.get("early_scan") or {},
            "rev_scan": momentum_state.get("rev_scan") or {},
            "last_sector_report_date": momentum_state.get("last_sector_report_date"), "ipo_watch": ipo_watch,
            "market_up": get_market_uptrend()}

def _list_name(sym: str) -> str:
    """One stock in a list message: chart link, S (Screener), forensic letter (patch_github_list_links.py)."""
    safe = sym.replace("&", "&amp;").replace("<", "&lt;")
    try:      # short form for lists (Telegram's 4,096-character limit): name -> chart, S -> Screener, forensic letter
        import result_tag as _rt
        q = _rt.quote(sym)
        fz = {"C": " 🟢C", "W": " 🟠W", "R": " 🔴R", "V": " ⛔V"}.get((_rt._tags().get(sym) or {}).get("f"), "")
        return f'<b><a href="{_rt.LOCAL}{q}">{safe}</a></b> <a href="{_rt.SCREENER}{q}/">S</a>{fz}'
    except Exception:
        return f"<b>{safe}</b>"


def _send_long(text: str, limit: int = 3900):
    """Send a long report; over the limit (visible characters) it goes as several messages, cut between sections."""
    vis = lambda t: len(re.sub(r"<[^>]+>", "", t))
    if vis(text) <= limit:
        return send_telegram_message(text)
    parts, cur = [], ""
    for sec in text.split("\n\n"):
        if cur and vis(cur) + vis(sec) + 2 > limit:
            parts.append(cur)
            cur = sec
        else:
            cur = cur + "\n\n" + sec if cur else sec
    if cur:
        parts.append(cur)
    ok = True
    for i, part in enumerate(parts, 1):
        ok = send_telegram_message(part + (f"\n<i>({i}/{len(parts)})</i>" if len(parts) > 1 else "")) and ok
    return ok


def send_morning_sector_rs_report(momentum_state: dict) -> dict:
    now_ist = get_ist_now()
    today_str = now_ist.date().isoformat()
    
    if momentum_state.get("last_sector_report_date") == today_str:
        return momentum_state
        
    if now_ist.weekday() >= 5:
        return momentum_state

    if not (now_ist.hour == 9 and now_ist.minute < 30):
        return momentum_state
        
    watchlist = momentum_state.get("watchlist", {})
    if not watchlist: return momentum_state
    
    top_stocks = []
    for sym, data in watchlist.items():
        rs_rank = data.get("rs_rank")
        if rs_rank is not None and rs_rank >= 85.0:
            top_stocks.append((sym, rs_rank))
            
    top_stocks.sort(key=lambda x: x[1], reverse=True)
    
    sectors = {}
    for sym, rs in top_stocks:
        sec = get_cached_sector(sym)
        if sec == "Unknown": sec = "Broad Market"
        if sec not in sectors:
            sectors[sec] = []
        e_tag = get_earnings_tag(sym).strip(" |")
        e_str = f" [{e_tag}]" if e_tag else ""
        sectors[sec].append(f"{sym} ({rs}){e_str}")
        
    if not sectors:
        return momentum_state
        
    lines = [f"🌅 <b>Pre-Market Sector RS Leaders — {today_str}</b>", ""]
    
    sorted_sectors = sorted(sectors.items(), key=lambda x: len(x[1]), reverse=True)
    
    for sec, syms in sorted_sectors[:10]:
        lines.append(f"📁 <b>{sec}</b> ({len(syms)} strong stocks)")
        lines.append("  " + ", ".join(syms[:6]))
        lines.append("")
        
    send_telegram_message("\n".join(lines))
    momentum_state["last_sector_report_date"] = today_str
    return momentum_state

# ----------------------------------------------------------------------
# COOLDOWN & 1% PRICE CHANGE ENGINE
# ----------------------------------------------------------------------


def check_half_day_slot(entry: dict) -> bool:
    now_ist = get_ist_now()
    today_str = now_ist.date().isoformat()
    current_slot = "H1" if now_ist.time() < datetime.time(12, 30) else "H2"
    if entry.get("session_date") != today_str:
        entry["session_date"] = today_str
        entry["alert_slots"] = []
    if current_slot in entry.get("alert_slots", []):
        return False
    return True

def record_half_day_slot(entry: dict):
    now_ist = get_ist_now()
    current_slot = "H1" if now_ist.time() < datetime.time(12, 30) else "H2"
    slots = entry.setdefault("alert_slots", [])
    if current_slot not in slots:
        slots.append(current_slot)

TRIGGER_LOG_FILE = Path(__file__).parent / "scanner_triggers.csv"
_LAST_ALERT_TEXT = ""


def _log_trigger(scanner: str, price, entry):
    """One line per alert that was sent, for later study: when, which scanner, which stock, at what price.
    record_alert() is called right after a successful send, so the last text sent is this alert's text."""
    try:
        import csv
        text = _LAST_ALERT_TEXT or ""
        m = re.search(r"<b>([^<]{1,40})</b>", text)
        symbol = (m.group(1) if m else "").replace("&amp;", "&").strip()
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text).replace("\n", " | ")).strip()[:400]
        plain = plain.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        now = get_ist_now()
        is_new = not TRIGGER_LOG_FILE.exists()
        with open(TRIGGER_LOG_FILE, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["date", "time", "scanner", "symbol", "price", "rs_rank", "message"])
            w.writerow([now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), scanner, symbol,
                        "" if price is None else round(float(price), 2),
                        entry.get("rs_rank", "") if isinstance(entry, dict) else "", plain])
    except Exception as e:
        log.error("Trigger list not written: %s", e)


def alert_allowed(entry: dict, alert_key_prefix: str, current_price: float = None) -> bool:
    if not check_half_day_slot(entry):
        return False
    last_time_str = entry.get(f"{alert_key_prefix}_last_alert")
    if not last_time_str: return True
    try:
        last_dt = datetime.datetime.fromisoformat(last_time_str)
    except Exception:
        return True
    
    if (datetime.datetime.now() - last_dt) < datetime.timedelta(minutes=ALERT_COOLDOWN_MINUTES):
        return False
    
    last_price = entry.get(f"{alert_key_prefix}_last_price")
    if current_price is not None and last_price is not None:
        try:
            pct_diff = abs(current_price - float(last_price)) / float(last_price) * 100.0
            if pct_diff < MIN_PRICE_CHANGE_FOR_REPEAT_PCT:
                return False
        except ZeroDivisionError:
            pass
            
    return True

def record_alert(entry: dict, alert_key_prefix: str, current_price: float = None):
    record_half_day_slot(entry)
    entry[f"{alert_key_prefix}_last_alert"] = datetime.datetime.now().isoformat()
    if current_price is not None:
        entry[f"{alert_key_prefix}_last_price"] = float(current_price)
    _log_trigger(alert_key_prefix, current_price, entry)

# ----------------------------------------------------------------------
# F&O 3-DAY HIGH/LOW MONITOR & ETF iNAV DISCOUNT SCANNER
# ----------------------------------------------------------------------

def get_trading_days_elapsed(start_date: datetime.date, end_date: datetime.date) -> int:
    if end_date <= start_date:
        return 0
    trading_days = 0
    curr = start_date + datetime.timedelta(days=1)
    while curr <= end_date:
        if not is_market_holiday(curr):
            trading_days += 1
        curr += datetime.timedelta(days=1)
    return trading_days

def check_fno_three_day_breakouts(momentum_state: dict, fyers):
    if not FNO_STATE_FILE.exists():
        log.info("fno_alert_state.json not found; skipping F&O unusual volume breakout check.")
        return
    try:
        state = json.loads(FNO_STATE_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log.error("Failed to read fno_alert_state.json: %s", e)
        return
        
    today = ist_today()
    updated = False
    MAX_TRADING_DAYS_WINDOW = 7  # Track for 7 trading sessions (excludes weekends & holidays)
    
    for symbol, entry in state.items():
        if entry.get("status") != "Active":
            continue
            
        try:
            trigger_date = datetime.datetime.strptime(entry["trigger_date"], "%Y-%m-%d").date()
        except Exception:
            continue
            
        if today <= trigger_date:
            continue

        trading_days_elapsed = get_trading_days_elapsed(trigger_date, today)
        if trading_days_elapsed > MAX_TRADING_DAYS_WINDOW:
            entry["status"] = "Expired"
            updated = True
            continue
            
        metrics = get_live_metrics(fyers, symbol, "NSE")
        if not metrics:
            metrics = get_live_metrics(fyers, symbol, "BSE")
        if not metrics:
            continue
            
        price = metrics["price"]
        day_high = metrics.get("high_price", price)
        day_low = metrics.get("low_price", price)
        ref_high = float(entry["ref_high"])
        ref_low = float(entry["ref_low"])
        
        rs_tag = get_rs_and_sector_tag(symbol, metrics.get("rsi"), momentum_state)
        ern_tag = get_earnings_tag(symbol)
        
        safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        # Price (not just an intraday wick) must be beyond the signal candle's level.
        if price > ref_high and alert_allowed(entry, "fno_high_breach", price):
            sent = send_telegram_message(
                f"🚀 <b>{safe_sym} — Unusual Volume High Breach!</b>\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Today High: ₹{day_high:.2f})\n"
                f"• <b>Signal Candle High:</b> ₹{ref_high:.2f} (from {trigger_date})\n"
                f"• <b>Window:</b> Trading Day {trading_days_elapsed} of {MAX_TRADING_DAYS_WINDOW}\n"
                f"📌 <i>Stock has broken above its unusual volume day high.</i>"
                f"{rs_tag}{ern_tag}"
            )
            if sent:
                record_alert(entry, "fno_high_breach", price)
                entry["status"] = "Breached High"
                updated = True
            else:
                log.error("F&O high-breach alert for %s NOT delivered; will retry next run.", symbol)
        elif price < ref_low and alert_allowed(entry, "fno_low_breach", price):
            sent = send_telegram_message(
                f"🔻 <b>{safe_sym} — Unusual Volume Low Breach!</b>\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Today Low: ₹{day_low:.2f})\n"
                f"• <b>Signal Candle Low:</b> ₹{ref_low:.2f} (from {trigger_date})\n"
                f"• <b>Window:</b> Trading Day {trading_days_elapsed} of {MAX_TRADING_DAYS_WINDOW}\n"
                f"📌 <i>Stock has broken below its unusual volume day low.</i>"
                f"{rs_tag}{ern_tag}"
            )
            if sent:
                record_alert(entry, "fno_low_breach", price)
                entry["status"] = "Breached Low"
                updated = True
            else:
                log.error("F&O low-breach alert for %s NOT delivered; will retry next run.", symbol)
            
    if updated:
        try:
            FNO_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        except Exception:
            pass

def check_early_mover_breakouts(momentum_state: dict, fyers):
    """High-Delivery Early Movers (>60% delivery, 2-2.5% move) from the evening F&O +
    Delivery report: alert when price breaks the signal day's high or low."""
    if not EARLY_MOVERS_STATE_FILE.exists():
        return
    try:
        state = json.loads(EARLY_MOVERS_STATE_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log.error("Failed to read early_movers_state.json: %s", e)
        return

    today = ist_today()
    updated = False
    for symbol, entry in state.items():
        if entry.get("status") != "Active":
            continue
        try:
            trigger_date = datetime.datetime.strptime(entry["trigger_date"], "%Y-%m-%d").date()
        except Exception:
            continue
        if today <= trigger_date:
            continue
        elapsed = get_trading_days_elapsed(trigger_date, today)
        if elapsed > EARLY_MOVERS_WINDOW_TRADING_DAYS:
            entry["status"] = "Expired"
            updated = True
            continue

        try:
            metrics = get_live_metrics(fyers, symbol, "NSE")
        except Exception as e:
            log.warning("Early mover metrics failed for %s: %s", symbol, e)
            continue
        if not metrics:
            continue

        price = metrics["price"]
        day_high, day_low = metrics.get("high_price", price), metrics.get("low_price", price)
        ref_high, ref_low = float(entry["ref_high"]), float(entry["ref_low"])
        went_up = entry.get("direction") == "up"
        sig = f"{entry.get('price_change_pct', 0):+.1f}% on {entry.get('deliv_pct', 0):.0f}% delivery"
        safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        # Price (not just the intraday wick) must be beyond the level: with 2-3% signal-day
        # ranges, wick-only touches fired on nearly every name the very next session.
        if price > ref_high and alert_allowed(entry, "em_high_breach", price):
            head, title, note = (("🚀", "CONTINUATION — broke above signal-day high", "Delivery buyers are following through.")
                                 if went_up else
                                 ("🔄", "REVERSAL — broke above signal-day high", "Delivery selling got absorbed; sellers trapped."))
            ref_line, ref_val, status = "Signal-Day High", ref_high, "Breached High"
        elif price < ref_low and alert_allowed(entry, "em_low_breach", price):
            head, title, note = (("🔻", "CONTINUATION — broke below signal-day low", "Delivery sellers are following through.")
                                 if not went_up else
                                 ("⚠️", "FAILED — broke below signal-day low", "Delivery buying did not hold; move failed."))
            ref_line, ref_val, status = "Signal-Day Low", ref_low, "Breached Low"
        else:
            continue

        sent = send_telegram_message(
            f"{head} <b>{safe_sym} — High-Delivery Early Mover {title}</b>\n"
            f"• <b>Current Price:</b> ₹{price:.2f} (Today H ₹{day_high:.2f} / L ₹{day_low:.2f})\n"
            f"• <b>{ref_line}:</b> ₹{ref_val:.2f} (signal {trigger_date}: {sig})\n"
            f"• <b>Window:</b> Trading Day {elapsed} of {EARLY_MOVERS_WINDOW_TRADING_DAYS}\n"
            f"📌 <i>{note}</i>"
            f"{get_rs_and_sector_tag(symbol, metrics.get('rsi'), momentum_state)}{get_earnings_tag(symbol)}"
        )
        if sent:
            record_alert(entry, "em_high_breach" if status == "Breached High" else "em_low_breach", price)
            entry["status"] = status
            updated = True
        else:
            log.error("Early mover alert for %s NOT delivered; will retry next run.", symbol)

    if updated:
        try:
            EARLY_MOVERS_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        except Exception as e:
            log.error("Failed to write early_movers_state.json: %s", e)

def check_etf_inav_discount(session, state: dict):
    state_key = "etf_inav_alerts"
    if state_key not in state:
        state[state_key] = {}
        
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.nseindia.com/market-data/exchange-traded-funds-etf",
            "X-Requested-With": "XMLHttpRequest"
        }
        session.get("https://www.nseindia.com/market-data/exchange-traded-funds-etf", headers=headers, timeout=10)
        time.sleep(1)
        
        resp = session.get("https://www.nseindia.com/api/etf", headers=headers, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            items = data.get("data", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            for item in items:
                symbol = str(item.get("SYMBOL") or item.get("symbol") or "").strip().upper()
                ltp_str = str(item.get("LTP") or item.get("ltp") or "").replace(",", "")
                inav_str = str(item.get("i-NAV") or item.get("iNAV") or item.get("inav") or "").replace(",", "")
                
                try:
                    ltp = float(ltp_str)
                    inav = float(inav_str)
                    if inav > 0 and ltp > 0:
                        discount_pct = ((inav - ltp) / inav) * 100.0
                        if discount_pct >= 5.0:
                            if symbol not in state[state_key]:
                                state[state_key][symbol] = {}
                            
                            if alert_allowed(state[state_key][symbol], "etf_discount", ltp):
                                if send_telegram_message(
                                    f"🔥 <b>{symbol} — ETF iNAV Discount Alert!</b>\n"
                                    f"• <b>Discount:</b> <b>{discount_pct:.2f}%</b> below iNAV\n"
                                    f"• <b>LTP:</b> ₹{ltp:.2f}\n"
                                    f"• <b>iNAV:</b> ₹{inav:.2f}\n\n"
                                    f"📌 <i>Action: ETF is trading at a significant discount to its underlying portfolio value.</i>"
                                ):
                                    record_alert(state[state_key][symbol], "etf_discount", ltp)
                except (ValueError, TypeError):
                    continue
        else:
            log.warning("NSE ETF API returned status code: %s", resp.status_code)
    except Exception as e:
        log.warning("ETF iNAV check failed: %s", e)

# ----------------------------------------------------------------------
# NSE-BSE DUAL LISTING ARBITRAGE SCANNER
# ----------------------------------------------------------------------

def check_nse_bse_arbitrage(momentum_state: dict, state: dict, fyers):
    now_ist = get_ist_now()
    if now_ist.weekday() >= 5: return
    current_time = now_ist.time()
    if not (datetime.time(9, 15) <= current_time <= datetime.time(15, 30)):
        return

    watchlist = momentum_state.get("watchlist", {})
    custom_alerts = fetch_custom_alerts_from_sheet(GOOGLE_SHEET_CSV_URL)
    
    candidates = set(DEFAULT_ARBITRAGE_CANDIDATES)
    candidates.update([rules["original_symbol"] for rules in custom_alerts.values()])
    candidates.update(list(watchlist.keys())[:50])

    for symbol in candidates:
        nse_p, bse_p = None, None
        
        if fyers:
            try:
                q_resp = fyers.quotes(data={"symbols": f"NSE:{symbol}-EQ,BSE:{symbol}-EQ"})
                if q_resp.get("s") == "ok" and q_resp.get("d"):
                    for item in q_resp["d"]:
                        sym_n = item.get("n", "")
                        lp = item.get("v", {}).get("lp")
                        if lp and float(lp) > 0:
                            if "NSE:" in sym_n: nse_p = float(lp)
                            elif "BSE:" in sym_n: bse_p = float(lp)
            except Exception:
                pass

        if not nse_p or not bse_p:
            try:
                t_nse = yf.Ticker(f"{symbol}.NS").fast_info
                t_bse = yf.Ticker(f"{symbol}.BO").fast_info
                nse_p = t_nse.get("lastPrice") or t_nse.get("last_price")
                bse_p = t_bse.get("lastPrice") or t_bse.get("last_price")
            except Exception:
                continue

        if not nse_p or not bse_p or nse_p <= 0 or bse_p <= 0:
            continue

        min_p = min(nse_p, bse_p)
        max_p = max(nse_p, bse_p)
        spread_pct = ((max_p - min_p) / min_p) * 100.0

        if spread_pct >= ARBITRAGE_MIN_SPREAD_PCT:
            state_key = f"arb_{symbol}"
            if state_key not in state:
                state[state_key] = {}
                
            if alert_allowed(state[state_key], "spread", spread_pct):
                
                cheaper_ex, higher_ex = ("NSE", "BSE") if nse_p < bse_p else ("BSE", "NSE")
                cheap_p, high_p = (nse_p, bse_p) if nse_p < bse_p else (bse_p, nse_p)
                diff_rs = high_p - cheap_p

                if send_telegram_message(
                    f"⚖️ <b>{symbol} — NSE/BSE Arbitrage & Spread Opportunity!</b>\n\n"
                    f"• <b>Spread:</b> <b>+{spread_pct:.2f}%</b> (₹{diff_rs:.2f} difference)\n"
                    f"• <b>Cheaper on {cheaper_ex}:</b> ₹{cheap_p:.2f}\n"
                    f"• <b>Higher on {higher_ex}:</b> ₹{high_p:.2f}\n\n"
                    f"📌 <i>Action: Buy CNC on {cheaper_ex} (cheaper), sell on {higher_ex} on delivery / next day when spread narrows.</i>"
                ):
                    record_alert(state[state_key], "spread", spread_pct)

# ----------------------------------------------------------------------
# INTRADAY MOMENTUM SCANNER HEADS
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# SETUP 6 / SETUP 7 : HIGH-VOLUME ANCHOR DAY & DESCENDING TRENDLINE + FLOOR
# ----------------------------------------------------------------------

def detect_volume_anchor(df: pd.DataFrame) -> dict:
    """Most recent clear high-volume bullish day (>= HVA_MIN_VOL_MULT x 50d avg) whose low
    has not been closed below since. Returns JSON-safe fields for the watchlist."""
    out = {"hva_high": None, "hva_low": None, "hva_mid": None, "hva_date": None,
           "hva_vol_mult": None, "hva_max_high_since": None}
    try:
        d = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        if len(d) < 80:
            return out
        if d.index[-1].date() == ist_today():
            d = d.iloc[:-1]          # ignore today's partial candle
        avg50 = d["Volume"].rolling(50).mean().shift(1)
        mult = (d["Volume"] / avg50).iloc[-HVA_LOOKBACK_DAYS:]
        w = d.iloc[-HVA_LOOKBACK_DAYS:]
        rng = (w["High"] - w["Low"]).replace(0, np.nan)
        close_pos = (w["Close"] - w["Low"]) / rng
        chg = (w["Close"] / d["Close"].shift(1).iloc[-HVA_LOOKBACK_DAYS:] - 1) * 100
        big = mult >= HVA_MIN_VOL_MULT
        bullish = ((w["Close"] > w["Open"]) & (close_pos >= 0.5)) | (chg >= 3.0)
        ok = (big & bullish).fillna(False)
        if not ok.any():
            return out
        a_idx = mult[ok].idxmax()
        a = w.loc[a_idx]
        after = d.loc[d.index > a_idx]
        a_high, a_low = float(a["High"]), float(a["Low"])
        if not after.empty and float(after["Close"].min()) < a_low:
            return out                # anchor base broken -> invalid
        max_since = float(after["High"].max()) if not after.empty else a_high
        out.update({
            "hva_high": a_high, "hva_low": a_low, "hva_mid": (a_high + a_low) / 2.0,
            "hva_date": a_idx.date().isoformat(), "hva_vol_mult": float(mult.loc[a_idx]),
            "hva_max_high_since": max(max_since, a_high),
        })
    except Exception:
        pass
    return out

def detect_descending_channel(df: pd.DataFrame) -> dict:
    """Falling trendline through >= DTL_MIN_TOUCHES swing highs (wicks may pierce <= 2%)
    + horizontal floor (lowest low, counted by separate touches)."""
    out = {"dtl_res": None, "dtl_touches": None, "dtl_floor": None, "dtl_floor_touches": None}
    try:
        d = df[["High", "Low", "Close"]].dropna()
        if d.index[-1].date() == ist_today():
            d = d.iloc[:-1]
        d = d.iloc[-DTL_LOOKBACK_DAYS:]
        n = len(d)
        if n < 60:
            return out
        hi = d["High"].values.astype(float)
        lo = d["Low"].values.astype(float)
        cl = d["Close"].values.astype(float)
        k = 3
        swings = [i for i in range(k, n - k) if hi[i] >= hi[i - k:i + k + 1].max()]
        tol = DTL_TOUCH_TOL_PCT / 100.0
        best = None
        for ai in range(len(swings)):
            a = swings[ai]
            for bi in range(ai + 1, len(swings)):
                b = swings[bi]
                if b - a < 8 or hi[b] >= hi[a]:
                    continue
                slope = (hi[b] - hi[a]) / (b - a)
                line_today = hi[a] + slope * (n - a)
                if line_today <= 0 or (hi[a] - line_today) / hi[a] < 0.05 or cl[-1] > line_today * 1.03:
                    continue
                touches = []
                for j in swings:
                    if j < a:
                        continue
                    lj = hi[a] + slope * (j - a)
                    if lj > 0 and abs(hi[j] - lj) / lj <= tol:
                        touches.append(j)
                if len(touches) < DTL_MIN_TOUCHES:
                    continue
                last_t = max(touches)
                seg = np.arange(a, last_t + 1)
                if (hi[a:last_t + 1] > (hi[a] + slope * (seg - a)) * 1.02).any():
                    continue
                key = (len(touches), last_t)
                if best is None or key > best[0]:
                    best = (key, float(line_today), len(touches))
        floor = float(lo.min())
        f_touch, last_c = 0, -99
        for i in np.where(lo <= floor * 1.02)[0]:
            if i - last_c >= 5:
                f_touch += 1
                last_c = i
        out["dtl_floor"], out["dtl_floor_touches"] = floor, int(f_touch)
        if best:
            out["dtl_res"], out["dtl_touches"] = best[1], int(best[2])
    except Exception:
        pass
    return out

def scan_hva_and_dtl_setups(symbol: str, entry: dict, metrics: dict) -> list:
    """Intraday trigger check for SETUP 6 and 7. Each alert fires at most once per symbol per
    day (watchlist is rebuilt daily). Returns (flag_key, Telegram HTML) pairs; the caller
    sets the flag only once the message is actually delivered."""
    msgs = []
    try:
        price, volume, prev_close = metrics["price"], metrics["volume"], metrics["prev_close"]
        c_rsi, y_rsi = metrics.get("rsi"), entry.get("yesterday_rsi")
        sma20 = metrics.get("sma_vol_20") or 0.0
        vol_x = (volume / sma20) if sma20 else 0.0

        # ---- SETUP 6: High-Volume Anchor Day ----
        a_high, a_low, a_mid = entry.get("hva_high"), entry.get("hva_low"), entry.get("hva_mid")
        if a_high and a_low and a_mid and not entry.get("hva_sent") and check_half_day_slot(entry):
            ext = (entry.get("hva_max_high_since", a_high) / a_high - 1) * 100
            risk_pct = (price - a_low) / price * 100
            a_info = f"{entry.get('hva_date')} | {entry.get('hva_vol_mult', 0):.1f}x avg vol"
            if ext <= 1.0 and a_high < price <= a_high * (1 + HVA_MAX_CHASE_PCT / 100) and vol_x >= 1.3:
                msgs.append(("hva_sent",
                    f"🔊 <b>{symbol}</b> High-Volume Anchor BREAKOUT!\n"
                    f"• <b>Price:</b> ₹{price:.2f} crossed Anchor-Day High ₹{a_high:.2f} ({a_info})\n"
                    f"• <b>Live Volume:</b> {vol_x:.1f}x 20-day avg\n"
                    f"• <b>Risk:</b> Anchor-Day Low ₹{a_low:.2f} ({risk_pct:.1f}% below)"
                ))
            elif (ext >= HVA_PULLBACK_MIN_EXTENSION_PCT and a_mid <= price <= a_high * 1.03
                  and price >= prev_close and c_rsi and y_rsi and c_rsi > y_rsi and vol_x >= 1.0):
                msgs.append(("hva_sent",
                    f"🧱 <b>{symbol}</b> High-Volume Anchor PULLBACK HOLD!\n"
                    f"• <b>Price:</b> ₹{price:.2f} back in Anchor zone ₹{a_mid:.2f}-₹{a_high:.2f} ({a_info})\n"
                    f"• <b>Ran:</b> +{ext:.1f}% above anchor high before cooling | RSI curling {y_rsi:.1f} → {c_rsi:.1f}\n"
                    f"• <b>Risk:</b> Anchor-Day Low ₹{a_low:.2f} ({risk_pct:.1f}% below)"
                ))

        # ---- SETUP 7: Descending trendline (3+ touches) + floor ----
        res, touches = entry.get("dtl_res"), entry.get("dtl_touches")
        floor_, f_touches = entry.get("dtl_floor"), entry.get("dtl_floor_touches")
        if res and touches and touches >= DTL_MIN_TOUCHES and check_half_day_slot(entry):
            if (not entry.get("dtl_bo_sent") and not entry.get("descending_wedge_last_alert")
                    and price > res * 1.005 and prev_close <= res * 1.015 and vol_x >= 1.5):
                msgs.append(("dtl_bo_sent",
                    f"📉➡️📈 <b>{symbol}</b> Multi-Touch Downtrend Line BREAKOUT!\n"
                    f"• <b>Price:</b> ₹{price:.2f} above falling resistance ₹{res:.2f} ({touches} touches)\n"
                    f"• <b>Volume:</b> {vol_x:.1f}x 20-day avg"
                ))
            if (floor_ and f_touches and f_touches >= 2 and not entry.get("dtl_floor_sent")
                    and floor_ * 0.99 <= price <= floor_ * 1.04 and price >= prev_close
                    and c_rsi and y_rsi and c_rsi > y_rsi and vol_x >= 1.0):
                stop = floor_ * 0.97
                risk, reward = price - stop, res - price
                if risk > 0 and reward / risk >= DTL_MIN_RR:
                    msgs.append(("dtl_floor_sent",
                        f"🛟 <b>{symbol}</b> Downtrend Floor Bounce (low-risk)!\n"
                        f"• <b>Price:</b> ₹{price:.2f} holding floor ₹{floor_:.2f} ({f_touches} touches), RSI {y_rsi:.1f} → {c_rsi:.1f}\n"
                        f"• <b>Target:</b> falling resistance ₹{res:.2f} ({touches} touches, +{reward / price * 100:.1f}%)\n"
                        f"• <b>Stop idea:</b> ₹{stop:.2f} | <b>RR:</b> {reward / risk:.1f}"
                    ))
    except Exception as e:
        log.warning("hva/dtl scan failed for %s: %s", symbol, e)
    return msgs

def check_intraday_momentum_triggers(momentum_state: dict, fyers) -> dict:
    LIVE_METRICS_CACHE.clear()
    watchlist = momentum_state.get("watchlist", {})
    if not watchlist: return momentum_state

    now_ist = get_ist_now()
    if now_ist.weekday() >= 5: return momentum_state  
    
    current_time = now_ist.time()
    if not (datetime.time(9, 15) <= current_time <= datetime.time(15, 30)):
        return momentum_state

    errors = 0
    for symbol, entry in watchlist.items():
        try:
            _check_symbol_triggers(symbol, entry, momentum_state, fyers, now_ist)
        except Exception as e:
            # One bad symbol must not abort the loop: that also skipped writing
            # momentum_state.json, so already-sent alerts were re-sent next run.
            errors += 1
            log.warning("Intraday trigger check failed for %s: %s", symbol, e)
    if errors:
        log.warning("Intraday trigger check: %d symbols failed.", errors)
    return momentum_state

class _LazyTag:
    """Formats to the tag string, computed only the first time an alert actually uses it.
    The RS/sector tag hits yfinance .info and the earnings tag hits get_earnings_dates;
    computing them eagerly for every watchlist symbol on every run cost minutes."""
    def __init__(self, fn):
        self._fn, self._v = fn, None
    def __format__(self, spec):
        if self._v is None:
            self._v = self._fn() or ""
        return format(self._v, spec)
    def __str__(self):
        return self.__format__("")

def check_ema21_pullback(symbol: str, entry: dict, metrics: dict, momentum_state: dict):
    """First pullback of an RS leader to its 21 EMA (+-2%). Before the weekly-RSI cap:
    leaders in a pullback usually still sit above it."""
    if not entry.get("ema21_setup_ok") or entry.get("ema21_sent"):
        return
    rs = entry.get("rs_rank")
    ema21 = metrics.get("ema_21")
    if rs is None or rs < EMA21_MIN_RS_RANK or not ema21:
        return
    price = metrics["price"]
    dev = (price - ema21) / ema21 * 100
    if abs(dev) > EMA21_PULLBACK_BAND_PCT or not alert_allowed(entry, "ema21_pullback", price):
        return
    ext_high = entry.get("ema21_ext_high") or price
    ema50 = metrics.get("ema_50")
    safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    day_chg = (price - metrics["prev_close"]) / metrics["prev_close"] * 100 if metrics.get("prev_close") else 0.0
    if send_telegram_message(
        f"🪜 <b>{safe_sym}</b> First Pullback to 21 EMA!\n"
        f"• <b>Price:</b> ₹{price:.2f} ({day_chg:+.1f}% today) | 21 EMA ₹{ema21:.2f} ({dev:+.1f}%)\n"
        f"• <b>Pulled back:</b> {(1 - price / ext_high) * 100:.1f}% from recent high ₹{ext_high:.2f}\n"
        f"• <b>Leader:</b> RS rank {rs} | first 21 EMA test in {EMA21_FIRST_TOUCH_LOOKBACK}+ sessions\n"
        + (f"• <b>Invalidation idea:</b> close below 50 EMA ₹{ema50:.2f}\n" if ema50 else "")
        + f"📌 <i>Best with a bounce candle / volume drying on the dip.</i>"
        f"{get_rs_and_sector_tag(symbol, metrics.get('rsi'), momentum_state)}{get_earnings_tag(symbol)}"
    ):
        record_alert(entry, "ema21_pullback", price)
        entry["ema21_sent"] = True

def check_ipo_base_breakouts(momentum_state: dict, fyers) -> dict:
    watch = momentum_state.get("ipo_watch") or {}
    now_ist = get_ist_now()
    if not watch or not is_market_hours_now():
        return momentum_state
    for symbol, b in watch.items():
        if b.get("sent"):
            continue
        try:
            metrics = get_live_metrics(fyers, symbol, "NSE")
        except Exception as e:
            log.warning("IPO metrics failed for %s: %s", symbol, e)
            continue
        if not metrics:
            continue
        price, prev_close, pivot = metrics["price"], metrics["prev_close"], b["pivot"]
        pace = volume_pace_mult(metrics["volume"], b.get("avg_vol_20"), now_ist)
        if not (pivot < price <= pivot * (1 + IPO_MAX_CHASE_PCT / 100) and price >= prev_close and pace >= IPO_MIN_VOLUME_PACE):
            continue
        if not alert_allowed(b, "ipo_breakout", price):
            continue
        safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        risk = (price - b["base_low"]) / price * 100
        mcap = b.get("mcap_cr")
        if send_telegram_message(
            f"🆕 <b>{safe_sym}</b> IPO Base BREAKOUT!\n"
            f"• <b>Price:</b> ₹{price:.2f} above post-listing high ₹{pivot:.2f} (+{(price / pivot - 1) * 100:.1f}%)\n"
            f"• <b>Volume pace:</b> {pace:.1f}x 20-day avg (projected full day)\n"
            f"• <b>Base:</b> {b['sessions_since_high']} sessions, {b['depth']}% deep | listed {b['listed']} ({b['sessions_listed']} sessions ago)\n"
            f"• <b>Base low:</b> ₹{b['base_low']:.2f} ({risk:.1f}% below)"
            + (f" | <b>Mcap:</b> ₹{mcap:,.0f} Cr" if mcap else "") + "\n"
            f"📌 <i>Confirm with a close above the high. Backtest: fat-tailed -- ~1 in 3 ran +15% in 20 sessions, "
            f"but the typical trade was flat; tight stops hurt. Size small.</i>"
            f"{get_earnings_tag(symbol)}"
        ):
            record_alert(b, "ipo_breakout", price)
            b["sent"] = True
    return momentum_state

def check_vcp_breakout(symbol: str, entry: dict, metrics: dict, momentum_state: dict, now_ist):
    vcp = entry.get("vcp")
    if not vcp or entry.get("vcp_sent"):
        return
    price, prev_close = metrics["price"], metrics["prev_close"]
    pivot, stop = vcp["pivot"], vcp["stop"]
    pace = volume_pace_mult(metrics["volume"], entry.get("avg_volume_50d") or metrics.get("sma_vol_20"), now_ist)
    if not (pivot < price <= pivot * (1 + VCP_MAX_CHASE_PCT / 100) and price >= prev_close and pace >= VCP_MIN_VOLUME_PACE):
        return
    if not alert_allowed(entry, "vcp_breakout", price):
        return
    risk_pct = (price - stop) / price * 100
    safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if send_telegram_message(
        f"🎯 <b>{safe_sym}</b> VCP Pivot BREAKOUT!\n"
        f"• <b>Price:</b> ₹{price:.2f} above pivot ₹{pivot:.2f} (+{(price / pivot - 1) * 100:.1f}%)\n"
        f"• <b>Volume pace:</b> {pace:.1f}x 50-day avg (projected full day)\n"
        f"• <b>Base:</b> {vcp['base_len']} sessions, {vcp['base_depth']}% deep | contractions "
        f"{'→'.join(f'{x:g}' for x in vcp['contractions'])}%\n"
        f"• <b>Right side:</b> 7-day range {vcp['tight_pct']}%, volume dried to {vcp['dryup']}x\n"
        f"• <b>Stop idea:</b> ₹{stop:.2f} ({risk_pct:.1f}% risk)\n"
        f"📌 <i>Confirm with a close above the pivot on volume.</i>"
        f"{get_rs_and_sector_tag(symbol, metrics.get('rsi'), momentum_state)}{get_earnings_tag(symbol)}"
    ):
        record_alert(entry, "vcp_breakout", price)
        entry["vcp_sent"] = True

def _check_symbol_triggers(symbol: str, entry: dict, momentum_state: dict, fyers, now_ist):
    metrics = get_live_metrics(fyers, symbol, "NSE")
    LIVE_METRICS_CACHE[symbol] = metrics
    if metrics:
        # Before the weekly-RSI cap on purpose: VCP candidates are Stage-2 leaders,
        # which almost always sit above that cap.
        check_vcp_breakout(symbol, entry, metrics, momentum_state, now_ist)
        check_ema21_pullback(symbol, entry, metrics, momentum_state)
    if not metrics:
        return
    below_cap = (metrics.get("weekly_rsi") or 100) < MAX_WEEKLY_RSI
    rs_now = entry.get("rs_rank")
    leader_ok = (rs_now is not None and rs_now >= LEADER_MIN_RS_RANK
                 and (momentum_state.get("market_up") is not False or not LEADER_REQUIRE_MARKET_UPTREND))

    def _on(key: str) -> bool:
        if key in LEADER_SETUPS:
            return leader_ok
        return RETIRED_SETUPS_ENABLED and below_cap

    price, volume, prev_close = metrics["price"], metrics["volume"], metrics["prev_close"]
    prev_volume, c_rsi = metrics["prev_volume"], metrics["rsi"]
    avg_vol50, base_high = entry.get("avg_volume_50d") or 0, entry.get("base_high")
    pct_change = (price - prev_close) / prev_close * 100 if prev_close else None

    open_low_tag = ""
    if now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 45):
        d_open, d_low = metrics.get("open_price"), metrics.get("low_price")
        if d_open and d_low and (d_low >= d_open * 0.999):
            open_low_tag = "\n⚡ <b>OPEN = LOW:</b> Strong intraday bullish momentum!"

    rs_tag = _LazyTag(lambda: get_rs_and_sector_tag(symbol, c_rsi, momentum_state))
    ern_tag = _LazyTag(lambda: get_earnings_tag(symbol))
    y_rsi = entry.get("yesterday_rsi")

    avg_vol_for_bo = entry.get("avg_volume_50d") or metrics.get("sma_vol_20")
    if _on("vol_breakout") and alert_allowed(entry, "vol_breakout", price) and avg_vol_for_bo and avg_vol_for_bo > 0:
        # 4x volume on a red / fading candle is distribution, not a breakout
        if volume >= 4.0 * avg_vol_for_bo and pct_change is not None and pct_change >= 1.0 and price >= metrics.get("open_price", 0):
            vol_mult = volume / avg_vol_for_bo
            pct_str = f"({pct_change:+.1f}%)" if pct_change is not None else ""
            if send_telegram_message(
                f"🔊 <b>{symbol}</b> Massive Volume Breakout! (RS {rs_now})\n"
                f"• <b>Current Price:</b> ₹{price:.2f} {pct_str}\n"
                f"• <b>Volume:</b> {vol_mult:.1f}x Average Volume\n"
                f"• <b>Traded Vol:</b> {volume:,.0f} shares"
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "vol_breakout", price)

    # ---- RSI_ scanners: leaders only, late in the session (the test used closing RSI), once a day each ----
    if RSI_SETUPS_ENABLED and leader_ok and c_rsi is not None and (now_ist.hour, now_ist.minute) >= RSI_SETUP_AFTER:
        pct_str = f"({pct_change:+.1f}%)" if pct_change is not None else ""
        tl_line = entry.get("rsi_tl_line")
        if (tl_line is not None and "rsi_trendline_last_alert" not in entry
                and c_rsi > tl_line + 1 and RSI_TL_BAND[0] <= c_rsi <= RSI_TL_BAND[1]):
            y_line = f"\n• <b>Yesterday RSI:</b> {y_rsi:.1f}" if y_rsi is not None else ""
            if send_telegram_message(
                f"📐 <b>{symbol}</b> RSI_Trendline Breakout! (RS {rs_now})\n"
                f"• <b>Current Price:</b> ₹{price:.2f} {pct_str}\n"
                f"• <b>Daily RSI:</b> {c_rsi:.1f} is above its falling trendline at {tl_line:.1f} ({entry.get('rsi_tl_touches')} swing-high touches)"
                f"{y_line}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "rsi_trendline", price)
        rsi_hi = entry.get("rsi_hi60")
        if (rsi_hi is not None and entry.get("rsi_hi60_fresh") and "rsi_high60_last_alert" not in entry
                and c_rsi > rsi_hi and c_rsi >= RSI_HIGH_MIN):
            if send_telegram_message(
                f"🏔️ <b>{symbol}</b> RSI_High60! (RS {rs_now})\n"
                f"• <b>Current Price:</b> ₹{price:.2f} {pct_str}\n"
                f"• <b>Daily RSI:</b> {c_rsi:.1f}, its highest in {RSI_HIGH_LOOKBACK} sessions (previous high {rsi_hi:.1f})"
                f"{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "rsi_high60", price)

    desc_res = entry.get("descending_res")
    wedge_contract = entry.get("wedge_contraction")

    if _on("descending_wedge") and alert_allowed(entry, "descending_wedge", price) and desc_res and wedge_contract:
        sma_vol_20 = metrics.get("sma_vol_20")
        is_tight = wedge_contract <= 0.70
        is_breakout = price >= desc_res and prev_close <= (desc_res * 1.015)
        expanding_vol = (volume >= 1.3 * sma_vol_20) if sma_vol_20 else False
        
        if is_tight and is_breakout and expanding_vol:
            if send_telegram_message(
                f"📐 <b>{symbol}</b> Descending Wedge / Tight Contraction Breakout!\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Breaking Descending Resistance: ₹{desc_res:.2f})\n"
                f"• <b>Setup:</b> Right-Side Tightness (Volatility compressed to {int(wedge_contract*100)}% of avg)\n"
                f"• <b>Volume:</b> {volume/sma_vol_20:.1f}x 20-day avg (Squeeze initiated)\n"
                f"• <b>Action:</b> High risk/reward entry as lower-highs trend is broken."
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "descending_wedge", price)

    box_high, box_low = entry.get("box_high"), entry.get("box_low")

    if _on("rectangle_bounce") and alert_allowed(entry, "rectangle_bounce", price) and box_high and box_low and c_rsi and y_rsi:
        sma_vol_20 = metrics.get("sma_vol_20")
        box_range = box_high - box_low
        in_buy_zone = box_low <= price <= (box_low + 0.40 * box_range)
        strict_rsi = 28.0 <= c_rsi <= 71.0
        curling_up = (c_rsi >= y_rsi + 0.5) and (price >= prev_close)
        expanding_vol = (volume >= 1.2 * sma_vol_20) if sma_vol_20 else False
        
        if in_buy_zone and strict_rsi and curling_up and expanding_vol:
            reward_pct = ((box_high - price) / price) * 100
            if send_telegram_message(
                f"🟩 <b>{symbol}</b> Rectangle Consolidation Bounce!\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Bouncing from Box Support: ₹{box_low:.2f})\n"
                f"• <b>Setup:</b> 60-Day Rectangle Pattern (Electrosteel Type)\n"
                f"• <b>RSI Range:</b> {c_rsi:.1f} (Strict 28-71 corridor met)\n"
                f"• <b>Volume:</b> {volume/sma_vol_20:.1f}x 20-day avg (Support defended)\n"
                f"• <b>Target:</b> Top of Box at ₹{box_high:.2f} (+{reward_pct:.1f}% potential)"
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "rectangle_bounce", price)

    sos_rsi, sos_peak_p = entry.get("sos_thrust_peak_rsi"), entry.get("sos_thrust_peak_price")
    macro_low = entry.get("macro_low")

    if _on("sos_pullback_curl") and alert_allowed(entry, "sos_pullback_curl", price) and sos_rsi and sos_peak_p and y_rsi and c_rsi:
        sma_vol_20 = metrics["sma_vol_20"]
        cond_pulled_back = price <= (sos_peak_p * 0.94)
        cond_holds_floor = (macro_low is None) or (price >= macro_low * 1.04)
        cond_rsi_corridor = (36.0 <= c_rsi <= 55.0)
        cond_curl = (c_rsi >= y_rsi + 0.5) and (price >= prev_close)
        cond_vol = (volume >= 1.1 * sma_vol_20) if sma_vol_20 else False

        if cond_pulled_back and cond_holds_floor and cond_rsi_corridor and cond_curl and cond_vol:
            pullback_pct = ((sos_peak_p - price) / sos_peak_p) * 100
            if send_telegram_message(
                f"🔄 <b>{symbol}</b> SOS Range Shift / Pullback Curl Alert!\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Cooled {pullback_pct:.1f}% from Peak: ₹{sos_peak_p:.2f})\n"
                f"• <b>Prior Impulse:</b> Bullish Thrust RSI peaked at <b>{sos_rsi:.1f}</b>\n"
                f"• <b>Support Reset:</b> RSI reset into 36-55 zone (Now curling to <b>{c_rsi:.1f}</b> vs Yesterday: {y_rsi:.1f})\n"
                f"• <b>Volume:</b> {volume/sma_vol_20:.1f}x 20-day avg (Buyers reclaiming control)"
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "sos_pullback_curl", price)

    macro_high, macro_high_rsi = entry.get("macro_high"), entry.get("macro_high_rsi")

    if _on("momentum_ignition") and alert_allowed(entry, "momentum_ignition", price) and macro_high and macro_high_rsi and c_rsi:
        c_low, c_high, c_open, sma_vol_20 = metrics["low_price"], metrics["high_price"], metrics["open_price"], metrics["sma_vol_20"]

        cond_proximity = (macro_high * 0.975) <= price <= (macro_high * 0.990)
        cond_rsi = (c_rsi >= macro_high_rsi - 1.5) and (c_rsi >= 60.0)

        range_hl = c_high - c_low
        upper_wick_ratio = ((c_high - max(c_open, price)) / range_hl) if range_hl > 0 else 0
        cond_wick = upper_wick_ratio <= 0.25
        cond_vol = (volume >= 1.5 * sma_vol_20) if sma_vol_20 else False

        if cond_proximity and cond_rsi and cond_wick and cond_vol:
            dist_pct = ((macro_high - price) / macro_high) * 100
            if send_telegram_message(
                f"🚀 <b>{symbol}</b> Momentum Ignition / Early Breakout Alert!\n"
                f"• <b>Current Price:</b> ₹{price:.2f} ({dist_pct:.1f}% below 60-Day Pivot: ₹{macro_high:.2f})\n"
                f"• <b>Setup:</b> Resistance Anticipation + Range Shift\n"
                f"• <b>RSI Test:</b> Current RSI: <b>{c_rsi:.1f}</b> (within 1.5 of Macro High RSI: {macro_high_rsi:.1f})\n"
                f"• <b>Volume:</b> {volume/sma_vol_20:.1f}x 20-day avg (Expansion detected)\n"
                f"• <b>Upper Shadow:</b> {int(upper_wick_ratio*100)}% (Buyers holding the high)"
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "momentum_ignition", price)

    macro_low_rsi = entry.get("macro_low_rsi")
    if _on("liquidity_sweep") and alert_allowed(entry, "liquidity_sweep", price) and macro_low and macro_low_rsi and c_rsi:
        c_low, c_high, c_open, sma_vol_20 = metrics["low_price"], metrics["high_price"], metrics["open_price"], metrics["sma_vol_20"]
        
        cond_proximity = (macro_low * 0.985) <= price <= (macro_low * 1.025)
        cond_rsi = (abs(c_rsi - macro_low_rsi) <= 3.5) or ((c_low <= macro_low) and (c_rsi > macro_low_rsi + 3.0))
        cond_sweep = c_low <= (macro_low * 1.005)
        cond_reclaim = price > macro_low
        
        range_hl = c_high - c_low
        wick_ratio = ((min(c_open, price) - c_low) / range_hl) if range_hl > 0 else 0
        cond_wick = wick_ratio >= 0.40
        cond_vol = (volume >= 1.2 * sma_vol_20) if sma_vol_20 else False
        
        if cond_proximity and cond_rsi and cond_sweep and cond_reclaim and cond_wick and cond_vol:
            if send_telegram_message(
                f"🧲 <b>{symbol}</b> Major Structural Sweep & RSI Retest!\n"
                f"• <b>Current Price:</b> ₹{price:.2f} (Reclaimed above Major Pivot: ₹{macro_low:.2f})\n"
                f"• <b>Setup:</b> Liquidity Sweep Spring / Capitulation Wick (Lower shadow: {int(wick_ratio*100)}%)\n"
                f"• <b>RSI Test:</b> Current Daily RSI: {c_rsi:.1f} vs Base Pivot RSI: {macro_low_rsi:.1f}\n"
                f"• <b>Volume:</b> {volume/sma_vol_20:.1f}x 20-day avg (Absorption detected)"
                f"{open_low_tag}{rs_tag}{ern_tag}"
            ):
                record_alert(entry, "liquidity_sweep", price)

    if _on("zanger") and alert_allowed(entry, "zanger", price) and base_high and avg_vol50 and pct_change is not None:
        if (pct_change >= ZANGER_EARLY_MOVE_PCT and volume >= ZANGER_VOLUME_MULT * avg_vol50
                and base_high < price <= base_high * 1.04):
            if send_telegram_message(f"💥 <b>{symbol}</b> Zanger Early Entry Setup! (RS {rs_now})\nPrice ₹{price:.2f} (up {pct_change:+.1f}%) broke above {ZANGER_BASE_LOOKBACK_DAYS}-day base high ₹{base_high:.2f} on {volume / avg_vol50:.1f}x avg volume.{open_low_tag}{rs_tag}{ern_tag}"):
                record_alert(entry, "zanger", price)

    if _on("bonde") and alert_allowed(entry, "bonde", price) and pct_change is not None and prev_volume is not None and metrics.get("close_3d_ago"):
        return_3d = (prev_close - metrics["close_3d_ago"]) / metrics["close_3d_ago"] * 100
        if entry.get("stage2") and return_3d < 1.0 and volume > prev_volume and volume >= BONDE_MIN_VOLUME and pct_change >= BONDE_MIN_MOVE_PCT:
            if send_telegram_message(f"⚡ <b>{symbol}</b> Bonde Early Entry Model Trigger!\nConsolidated ({return_3d:+.1f}%), moved {pct_change:+.1f}% today. Vol ({volume:,.0f}) > Yesterday, in Stage 2. Price ₹{price:.2f}{open_low_tag}{rs_tag}{ern_tag}"):
                record_alert(entry, "bonde", price)

    if _on("resistance") and alert_allowed(entry, "resistance", price) and base_high:
        # Only stocks actively pressing into resistance: within 2.5%, up on the day, RSI rising
        if (0 < ((base_high - price) / base_high * 100) <= 2.5 and price >= prev_close
                and c_rsi and y_rsi and c_rsi > y_rsi):
            if send_telegram_message(f"🎯 <b>{symbol}</b> Horizontal Resistance Scanner!\nPrice ₹{price:.2f} is pressing within 2.5% of the {ZANGER_BASE_LOOKBACK_DAYS}-day base high (₹{base_high:.2f}), RSI rising {y_rsi:.1f} → {c_rsi:.1f}.{open_low_tag}{rs_tag}{ern_tag}"):
                record_alert(entry, "resistance", price)

    if _on("mtf") and alert_allowed(entry, "mtf", price) and c_rsi is not None:
        m_rsi = entry.get("monthly_rsi") or 50.0
        ema_condition = price >= metrics["ema_200"] * 1.03 or price >= metrics["ema_50"] * 1.03 or price >= metrics["ema_21"] * 1.03
        if y_rsi:
            rsi_condition = c_rsi > y_rsi and c_rsi > 30 and m_rsi <= 56 and metrics["weekly_rsi"] <= c_rsi
            if rsi_condition and ema_condition:
                if send_telegram_message(f"🔮 <b>{symbol}</b> MTF RSI + EMA Trigger!\nPrice ₹{price:.2f} (≥3% above 21/50/200 EMA).\nLive Daily RSI: {c_rsi:.1f} | Weekly: {metrics['weekly_rsi']:.1f} | Monthly: {m_rsi:.1f}{open_low_tag}{rs_tag}{ern_tag}"):
                    record_alert(entry, "mtf", price)
    
    if _on("ema50_pullback") and alert_allowed(entry, "ema50_pullback", price) and c_rsi:
        ema_50 = metrics.get("ema_50")
        w_rsi, mcap = metrics.get("weekly_rsi"), entry.get("mcap_cr") or 0
        sma_vol_5, sma_vol_20 = metrics.get("sma_vol_5"), metrics.get("sma_vol_20")

        if ema_50 and y_rsi and w_rsi:
            cond_price = (ema_50 * 0.975) <= price <= (ema_50 * 1.06)
            cond_rsi_bounds = 30 <= c_rsi < 58
            cond_mcap = mcap > 300
            cond_vol = (sma_vol_20 and sma_vol_20 > 0 and (sma_vol_5 / sma_vol_20) > 1.5)
            cond_close = price >= prev_close
            cond_rsi_daily = c_rsi > y_rsi
            cond_rsi_weekly = c_rsi > w_rsi

            if (cond_price and cond_rsi_bounds and cond_mcap and cond_vol and cond_close and cond_rsi_daily and cond_rsi_weekly):
                if send_telegram_message(
                    f"🧲 <b>{symbol}</b> Strict 50 EMA Pullback Alert!\n"
                    f"Price ₹{price:.2f} is hovering near 50 EMA (₹{ema_50:.2f}) with expanding volume.\n"
                    f"RSI: {c_rsi:.1f} (Up from {y_rsi:.1f}) | Mcap: ₹{mcap:.0f} Cr{open_low_tag}{rs_tag}{ern_tag}"
                ):
                    record_alert(entry, "ema50_pullback", price)

    for _flag, _m in (scan_hva_and_dtl_setups(symbol, entry, metrics) if _on("hva_dtl") else []):
        if send_telegram_message(_m + f"{open_low_tag}{rs_tag}{ern_tag}"):
            entry[_flag] = True
            record_half_day_slot(entry)

    if _on("near_high_17_22") and alert_allowed(entry, "near_high_17_22", price):
        ref_high = max(entry.get("fifty2w_high") or 0.0, entry.get("ath_high") or 0.0)
        if ref_high > 0:
            pct_from_high = ((ref_high - price) / ref_high) * 100
            if 17.0 <= pct_from_high <= 22.0:
                if send_telegram_message(
                    f"🏔️ <b>{symbol}</b> Near Yearly High / ATH Scanner!\n"
                    f"Price ₹{price:.2f} is within {pct_from_high:.1f}% of its 52W/ATH High (₹{ref_high:.2f}).{open_low_tag}{rs_tag}{ern_tag}"
                ):
                    record_alert(entry, "near_high_17_22", price)

    return

# ----------------------------------------------------------------------
# SETUP 8: RSI BOUNCE (Chartink port)
# ----------------------------------------------------------------------
LIVE_METRICS_CACHE = {}  # filled by the watchlist loop so this scanner needs no second fetch

def build_rsi_bounce_fields(closes: pd.Series, mcap_cr: float) -> dict:
    """Daily RSI values from COMPLETED sessions only; today's bar is added live at scan time."""
    if mcap_cr is not None and not (RSIB_MIN_MCAP_CR < mcap_cr <= RSIB_MAX_MCAP_CR):
        return None
    today = get_ist_now().date()
    done = closes[[d.date() < today for d in closes.index]]
    if len(done) < 210:
        return None
    rsi = get_rsi_series(done, RSI_PERIOD).iloc[RSI_PERIOD:].dropna()
    fields = {
        "mcap_cr": mcap_cr,
        "rsi_prev": round(float(rsi.iloc[-1]), 4),
        "rsi_min_62": round(float(rsi.iloc[-62:].min()), 4),  # today is the 63rd session
    }
    for n in RSIB_EMA_PERIODS:
        fields[f"rsi_ema_{n}"] = round(float(rsi.ewm(span=n, adjust=False).mean().iloc[-1]), 4)
    # Wilder averages of the last completed session: with these, today's RSI needs only a live price (no history call).
    delta = done.diff()
    fields["ag"] = round(float(delta.where(delta > 0, 0.0).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)
    fields["al"] = round(float((-delta.where(delta < 0, 0.0)).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)
    fields["last_close"] = round(float(done.iloc[-1]), 4)
    return fields

def rsi_bounce_live_rsi(entry: dict, price: float) -> float:
    """Today's daily RSI from yesterday's Wilder averages and the live price (same result as recomputing the series)."""
    d = price - entry["last_close"]
    ag = (entry["ag"] * (RSI_PERIOD - 1) + max(d, 0.0)) / RSI_PERIOD
    al = (entry["al"] * (RSI_PERIOD - 1) + max(-d, 0.0)) / RSI_PERIOD
    if al <= 0:
        return 100.0 if ag > 0 else 0.0
    return 100.0 - 100.0 / (1.0 + ag / al)

def rsi_bounce_extra_symbols(skip) -> dict:
    """{symbol: market cap in Rs Cr} from RSIB_EXTRA_FILE, for stocks the index list does not hold."""
    try:
        data = json.loads((Path(__file__).parent / RSIB_EXTRA_FILE).read_text())
        return {str(k).upper(): float(v) for k, v in (data.get("symbols") or {}).items()
                if str(k).upper() not in skip and RSIB_MIN_MCAP_CR < float(v) <= RSIB_MAX_MCAP_CR}
    except Exception as e:
        log.info("RSI bounce: no extra stock list (%s).", e)
        return {}

def build_rsi_bounce_extras(skip) -> dict:
    """Daily fields for the extra stocks. Only stocks that can still qualify (63-day RSI low above the floor) are kept."""
    extra, out = rsi_bounce_extra_symbols(skip), {}
    names = sorted(extra)
    for i in range(0, len(names), 250):
        chunk = names[i:i + 250]
        hist = fetch_batch_history([f"{s}.NS" for s in chunk])
        for sym in chunk:
            df = hist.get(f"{sym}.NS")
            if df is None or df.empty or "Close" not in df.columns:
                continue
            if df.index[-1].date() == ist_today():
                df = df.iloc[:-1]
            closes = df["Close"].dropna()
            if len(closes) < 210:
                continue
            try:
                f = build_rsi_bounce_fields(closes, extra[sym])
            except Exception:
                f = None
            if f and f["rsi_min_62"] > RSIB_RSI_FLOOR_63D:
                f["x"] = 1                      # from the extra list
                out[sym] = f
    log.info("RSI bounce: %d extra stocks listed, %d kept for today's scan.", len(extra), len(out))
    return out

def rsi_bounce_batch_metrics(fyers, universe: dict, symbols: list) -> dict:
    """Live price and volume for many stocks in a few calls; daily RSI from the saved Wilder averages."""
    out, left = {}, [s for s in symbols if "ag" in universe[s]]
    def add(sym, price, volume):
        e = universe[sym]
        if price and price > 0:
            out[sym] = {"price": float(price), "volume": float(volume or 0), "prev_close": e["last_close"], "rsi": rsi_bounce_live_rsi(e, float(price))}
    if fyers:
        for suffix in ("EQ", "BE"):
            todo = [s for s in left if s not in out]
            for i in range(0, len(todo), RSIB_QUOTE_BATCH):
                chunk = todo[i:i + RSIB_QUOTE_BATCH]
                try:
                    time.sleep(0.35)
                    resp = fyers.quotes(data={"symbols": ",".join(f"NSE:{s}-{suffix}" for s in chunk)})
                    for row in (resp.get("d") or []) if isinstance(resp, dict) else []:
                        v = row.get("v") or {}
                        name = str(row.get("n") or v.get("symbol") or "")
                        sym = name.split(":")[-1].rsplit("-", 1)[0]
                        if row.get("s") == "ok" and sym in universe and v.get("lp"):
                            add(sym, v.get("lp"), v.get("volume"))
                except Exception as e:
                    log.warning("RSI bounce: Fyers batch quotes failed (%s).", e)
    todo = [s for s in left if s not in out]
    if todo and len(todo) > 0.5 * len(left):      # Fyers gave nothing useful: one Yahoo batch instead
        for i in range(0, len(todo), 250):
            chunk = todo[i:i + 250]
            try:
                data = yf.download(tickers=" ".join(f"{s}.NS" for s in chunk), period="5d", interval="1d", group_by="ticker", threads=True, progress=False, auto_adjust=False)
                for sym in chunk:
                    try:
                        df = (data[f"{sym}.NS"] if len(chunk) > 1 else data).dropna(how="all")
                        if not df.empty and df.index[-1].date() == ist_today():
                            add(sym, float(df["Close"].iloc[-1]), float(df["Volume"].iloc[-1]))
                    except Exception:
                        continue
            except Exception as e:
                log.warning("RSI bounce: Yahoo batch failed (%s).", e)
    return out

def rsi_bounce_daily_ok(entry: dict, metrics: dict) -> bool:
    """Every screener condition that needs only daily data."""
    price, volume, prev_close, c_rsi = metrics["price"], metrics["volume"], metrics["prev_close"], metrics.get("rsi")
    if c_rsi is None or not prev_close:
        return False
    return (
        price * volume >= RSIB_MIN_TRADED_VALUE
        and volume >= RSIB_MIN_VOLUME
        and (price - prev_close) / prev_close * 100 <= RSIB_MAX_DAY_CHANGE_PCT
        and RSIB_RSI_MIN < c_rsi <= RSIB_RSI_MAX
        and c_rsi >= entry["rsi_prev"]
        and min(entry["rsi_min_62"], c_rsi) > RSIB_RSI_FLOOR_63D
    )

def find_rsi_ema_crossovers(rsi_4h: float, rsi_4h_prev: float, entry: dict, c_rsi: float) -> list:
    """4H RSI above today's EMA of daily RSI, and previous 4H RSI at or below yesterday's EMA."""
    crossed = []
    for n in RSIB_EMA_PERIODS:
        ema_prev = entry[f"rsi_ema_{n}"]
        alpha = 2.0 / (n + 1)
        ema_today = ema_prev + alpha * (c_rsi - ema_prev)
        if rsi_4h > ema_today and rsi_4h_prev <= ema_prev:
            crossed.append(n)
    return crossed

def fetch_4h_rsi(fyers, symbol: str) -> tuple:
    """Returns (latest 4H RSI, previous 4H RSI, Fyers symbol or None). Bars start 09:15 and 13:15 IST."""
    if fyers:
        today = get_ist_now().date()
        for suffix in ("EQ", "SM", "BE"):
            fyers_sym = f"NSE:{symbol}-{suffix}"
            try:
                time.sleep(0.35)
                resp = fyers.history(data={
                    "symbol": fyers_sym, "resolution": "240", "date_format": "1",
                    "range_from": (today - datetime.timedelta(days=99)).strftime("%Y-%m-%d"),
                    "range_to": today.strftime("%Y-%m-%d"), "cont_flag": "1",
                })
                candles = resp.get("candles") if isinstance(resp, dict) and resp.get("s") == "ok" else None
                if candles and len(candles) > RSI_PERIOD + 1:
                    rsi = get_rsi_series(pd.Series([float(c[4]) for c in candles]), RSI_PERIOD)
                    return float(rsi.iloc[-1]), float(rsi.iloc[-2]), fyers_sym
            except Exception as e:
                log.warning("Fyers 4H history failed for %s: %s", fyers_sym, e)
    try:
        hist = yf.Ticker(f"{symbol}.NS").history(period="6mo", interval="1h")
        if hist.empty:
            return None, None, None
        idx = hist.index.tz_convert("Asia/Kolkata") if hist.index.tz is not None else hist.index
        minutes = idx.hour * 60 + idx.minute
        session = pd.Series(idx.date, index=hist.index).astype(str) + np.where(minutes < 13 * 60 + 15, "A", "B")
        closes = hist["Close"].groupby(session).last()
        if len(closes) <= RSI_PERIOD + 1:
            return None, None, None
        rsi = get_rsi_series(closes, RSI_PERIOD)
        return float(rsi.iloc[-1]), float(rsi.iloc[-2]), None
    except Exception as e:
        log.warning("Yahoo 4H history failed for %s: %s", symbol, e)
        return None, None, None

def fetch_order_book_qty(fyers, fyers_sym: str) -> tuple:
    """Returns (total buy qty, total sell qty), or (None, None) if Fyers has no answer."""
    if not fyers:
        return None, None
    try:
        time.sleep(0.35)
        resp = fyers.depth(data={"symbol": fyers_sym, "ohlcv_flag": "1"})
        book = (resp.get("d") or {}).get(fyers_sym) if isinstance(resp, dict) and resp.get("s") == "ok" else None
        if book and book.get("totalbuyqty") is not None and book.get("totalsellqty") is not None:
            return float(book["totalbuyqty"]), float(book["totalsellqty"])
    except Exception as e:
        log.warning("Fyers depth failed for %s: %s", fyers_sym, e)
    return None, None

def check_rsi_bounce_scanner(momentum_state: dict, fyers) -> dict:
    universe = momentum_state.get("rsi_bounce_universe") or {}
    now_ist = get_ist_now()
    if not universe or not is_market_hours_now() or now_ist.time() < datetime.time(9, 15):
        return momentum_state

    counts = {"daily_ok": 0, "crossed": 0, "no_book": 0, "alerted": 0, "priced": 0}
    open_syms = [s for s, e in universe.items() if e["rsi_min_62"] > RSIB_RSI_FLOOR_63D and "rsi_bounce_last_alert" not in e]
    try:      # one batch of live prices for every stock not already priced by the watchlist loop
        batch = rsi_bounce_batch_metrics(fyers, universe, [s for s in open_syms if s not in LIVE_METRICS_CACHE])
    except Exception as e:
        log.warning("RSI bounce batch prices failed: %s", e)
        batch = {}
    for symbol, entry in universe.items():
        # A crossover is a one-time event: one alert per stock per day (universe is rebuilt daily).
        if entry["rsi_min_62"] <= RSIB_RSI_FLOOR_63D or "rsi_bounce_last_alert" in entry:
            continue
        try:
            if symbol in LIVE_METRICS_CACHE:
                metrics = LIVE_METRICS_CACHE.get(symbol)
            elif symbol in batch:
                metrics = batch[symbol]
            elif "ag" in entry:
                metrics = None                   # batch had no price for it this run
            else:
                metrics = get_live_metrics(fyers, symbol, "NSE")      # entry built before the batch fields existed
            if metrics:
                counts["priced"] += 1
            if not metrics or not rsi_bounce_daily_ok(entry, metrics):
                continue
        except Exception as e:
            log.warning("RSI bounce metrics failed for %s: %s", symbol, e)
            continue
        counts["daily_ok"] += 1

        rsi_4h, rsi_4h_prev, fyers_sym = fetch_4h_rsi(fyers, symbol)
        if rsi_4h is None:
            continue
        c_rsi = metrics["rsi"]
        crossed = find_rsi_ema_crossovers(rsi_4h, rsi_4h_prev, entry, c_rsi)
        if not crossed:
            continue
        counts["crossed"] += 1

        buy_qty, sell_qty = fetch_order_book_qty(fyers, fyers_sym or f"NSE:{symbol}-EQ")
        if buy_qty is None:
            counts["no_book"] += 1
            if not RSIB_ALERT_WITHOUT_BOOK:
                continue
        elif buy_qty <= sell_qty * RSIB_BUY_SELL_RATIO:
            continue

        price, prev_close = metrics["price"], metrics["prev_close"]
        safe_sym = symbol.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        ratio_str = "not available (Fyers gave no order book)" if buy_qty is None else f"{buy_qty / sell_qty:.1f}x" if sell_qty else "no sellers"
        mcap = entry.get("mcap_cr")
        sent = send_telegram_message(
            f"🪃 <b>{safe_sym}</b> RSI Bounce!\n"
            f"• <b>Current Price:</b> ₹{price:.2f} ({(price - prev_close) / prev_close * 100:+.1f}%)\n"
            f"• <b>Daily RSI:</b> {c_rsi:.1f} (prev {entry['rsi_prev']:.1f}) | 63-day low: {min(entry['rsi_min_62'], c_rsi):.1f}\n"
            f"• <b>4H RSI:</b> {rsi_4h:.1f} (prev bar {rsi_4h_prev:.1f}) crossed above daily RSI EMA {', '.join(map(str, crossed))}\n"
            f"• <b>Buy vs Sell Qty:</b> {ratio_str}\n"
            f"• <b>Mcap:</b> {f'₹{mcap:,.0f} Cr' if mcap is not None else 'n/a'}"
            f"{get_rs_and_sector_tag(symbol, c_rsi, momentum_state)}{get_earnings_tag(symbol)}"
        )
        if sent:
            record_alert(entry, "rsi_bounce", price)
            counts["alerted"] += 1
        else:
            log.error("RSI bounce alert for %s NOT delivered; will retry next run.", symbol)

    log.info("RSI bounce scan: %d stocks (%d open, %d with a live price), %d passed daily checks, %d crossed, %d without order book data, %d alerted.",
             len(universe), len(open_syms), counts["priced"], counts["daily_ok"], counts["crossed"], counts["no_book"], counts["alerted"])
    return momentum_state

# ----------------------------------------------------------------------
# GAP-UP OPENING SCANNER (patch_github_gapup.py)
# ----------------------------------------------------------------------
GAPUP_MIN_PCT = 2.5           # open at least this much above the previous close
GAPUP_MIN_PRICE = 20.0        # leave out very cheap stocks
GAPUP_SEND_TELEGRAM = True    # False = only the trigger list (scanner_triggers.csv), no Telegram message
GAPUP_MAX_LINES = 30          # stocks named in the Telegram message (Telegram's size limit); the rest are counted


_GAPUP_ERRS = []      # first Fyers errors of the current scan, saved as momentum_state["gapup_try"] (patch_github_gapup_fix.py)


def _gapup_quotes(fyers, symbols: list) -> dict:
    """{symbol: {"open", "prev", "price"}} from Fyers batch quotes (EQ series first, then BE for the misses)."""
    out = {}
    _GAPUP_ERRS.clear()
    for suffix in ("EQ", "BE"):
        todo = [s for s in symbols if s not in out]
        for i in range(0, len(todo), RSIB_QUOTE_BATCH):
            chunk = todo[i:i + RSIB_QUOTE_BATCH]
            try:
                time.sleep(0.35)
                resp = None
                for attempt in (0, 1):      # a refused / failed call is tried once more after 2 s
                    try:
                        resp = fyers.quotes(data={"symbols": ",".join(f"NSE:{s}-{suffix}" for s in chunk)})
                    except Exception as e:
                        resp = {"s": "error", "message": f"{type(e).__name__}: {e}"}
                    if isinstance(resp, dict) and resp.get("s") == "ok":
                        break
                    if len(_GAPUP_ERRS) < 3:
                        _GAPUP_ERRS.append(str(resp)[:160])
                    time.sleep(2)
                for row in (resp.get("d") or []) if isinstance(resp, dict) else []:
                    v = row.get("v") or {}
                    sym = str(row.get("n") or v.get("symbol") or "").split(":")[-1].rsplit("-", 1)[0]
                    if row.get("s") == "ok" and sym in chunk and v.get("open_price") and v.get("prev_close_price") and v.get("lp"):
                        out[sym] = {"open": float(v["open_price"]), "prev": float(v["prev_close_price"]), "price": float(v["lp"])}
            except Exception as e:
                log.warning("Gap-up: Fyers batch quotes failed (%s).", e)
    return out


def _gapup_quotes_yahoo(symbols: list) -> dict:
    """Same shape as _gapup_quotes, from Yahoo daily bars (used when there is no Fyers connection)."""
    out = {}
    today = get_ist_now().date()
    for i in range(0, len(symbols), 200):
        chunk = symbols[i:i + 200]
        try:
            data = yf.download([f"{s}.NS" for s in chunk], period="5d", interval="1d", group_by="ticker",
                               threads=True, progress=False, auto_adjust=False)
        except Exception as e:
            _GAPUP_ERRS.append(f"yahoo: {type(e).__name__}: {e}"[:160])
            continue
        for s in chunk:
            try:
                df = (data[f"{s}.NS"] if len(chunk) > 1 else data).dropna(subset=["Open", "Close"])
                if len(df) < 2 or df.index[-1].date() != today:
                    continue
                out[s] = {"open": float(df["Open"].iloc[-1]), "prev": float(df["Close"].iloc[-2]), "price": float(df["Close"].iloc[-1])}
            except Exception:
                continue
    return out


# ----------------------------------------------------------------------
# SETUP 9: DOWNTREND REVERSAL, HIGHER LOW (patch_github_reversal.py)
# ----------------------------------------------------------------------
REV_FALL_X = 1.7              # highest high of the year before the bottom >= 1.7x the bottom (a 41%+ fall; was 2.0 - patch_github_reversal_fall17.py)
REV_LOW_WINDOW = 60           # the bottom = lowest low of this many sessions ...
REV_LOW_AGE = (8, 60)         # ... made this many sessions ago (today = 0)
REV_RSI_OS = 30.0             # daily RSI at or under this within 3 sessions of the bottom
REV_BOUNCE = 1.15             # first bounce high >= bottom x this
REV_BOUNCE_AGE = 3            # bounce high at least this many sessions ago
REV_HL_MIN = 1.02             # higher low >= bottom x this
REV_RETRACE = 0.382           # higher low gave back at least this share of the bounce
REV_HL_FRESH = 5              # higher low made within this many sessions (or today)
REV_DAY_UP = 2.0              # turn day: price >= yesterday's close + this %, and above yesterday's high
REV_MIN_TV = 10e5             # 20-day average turnover (close x volume), Rs
REV_MIN_PRICE = 10.0
REV_MIN_MCAP_CR = 50.0
REV_AFTER = (14, 45)          # checked once a day from this time (the test used the closing price)
REV_COOL_DAYS = 28            # one alert per stock in this many days
REV_EXTRA_FILE = "reversal_extra.json"   # NSE stocks of Rs 50 Cr+ (SME included) outside the index list, from the laptop
REV_SEND_TELEGRAM = True      # False = only the trigger list (scanner_triggers.csv)
REV_MAX_LINES = 25


REV_OS35 = 35.0              # RSI level counted in the latest fall (patch_github_rsi35_rank.py)
REV_OS35_FEW = 2              # this many days or fewer -> 🟢, listed first


def _os35_fields(r, H, lo_i) -> dict:
    """Days with daily RSI below REV_OS35 in the latest fall: from the highest high of the 60 sessions before the bottom
    (index lo_i) to the bottom."""
    a = max(0, lo_i - 60)
    hi_i = a + int(np.nanargmax(H[a:lo_i + 1]))
    return {"os35": int(np.sum(np.asarray(r[hi_i:lo_i + 1]) < REV_OS35)), "os35_wave": int(lo_i - hi_i)}


def _os35_tag(f: dict) -> str:
    if f.get("os35") is None:
        return ""
    if f["os35"] <= REV_OS35_FEW:
        return f" | 🟢 RSI<35 only {f['os35']} of {f['os35_wave']} days"
    return f" | RSI<35 on {f['os35']} of {f['os35_wave']} days"


def _os35_key(x):
    """Sort key: fewest days below 35 first (unknown last), then the deepest fall."""
    f = x[2]
    return (f.get("os35", 999), -(f["hi"] / f["lo"]))


def detect_reversal_setup(df: pd.DataFrame) -> dict:
    """SETUP 9 levels from COMPLETED daily bars (today is not in df). None unless rules 1-3 hold and the higher low
    can still qualify; the live check (reversal_hit) adds today's low and price."""
    c = df["Close"].astype(float)
    C, H, L = c.values, df["High"].astype(float).values, df["Low"].astype(float).values
    V = df["Volume"].astype(float).fillna(0).values
    n = len(C)
    if n < 262 or np.isnan(C[-20:]).any():
        return None
    lw = L[n - REV_LOW_WINDOW:n]
    lo_i = n - REV_LOW_WINDOW + int(np.nanargmin(lw))
    lo = float(L[lo_i])
    if not (REV_LOW_AGE[0] <= n - lo_i <= REV_LOW_AGE[1]) or lo <= 0:
        return None
    hi = float(np.nanmax(H[max(0, lo_i - 252):lo_i])) if lo_i > 0 else 0.0
    if hi < REV_FALL_X * lo:
        return None
    s200 = c.rolling(200).mean().values
    if not (s200[n - 1] < s200[n - 61]):
        return None
    r = get_rsi_series(c, RSI_PERIOD).values
    if np.nanmin(r[max(0, lo_i - 3):lo_i + 4]) > REV_RSI_OS:
        return None
    bw = H[lo_i:n]
    b_i = lo_i + int(np.nanargmax(bw))
    b = float(H[b_i])
    if b < lo * REV_BOUNCE or n - b_i < REV_BOUNCE_AGE:
        return None
    hw = L[b_i + 1:n]
    hl_i = b_i + 1 + int(np.nanargmin(hw))
    hl = float(L[hl_i])
    tv20 = float(np.nanmean(C[-20:] * V[-20:]))
    if hl < lo * REV_HL_MIN or C[-1] >= b or tv20 < REV_MIN_TV:
        return None
    d = lambda i: df.index[i].strftime("%Y-%m-%d")
    return {"lo": round(lo, 2), "lo_date": d(lo_i), "hi": round(hi, 2), "hi_date": d(int(np.nanargmax(H[max(0, lo_i - 252):lo_i])) + max(0, lo_i - 252)),
            "b": round(b, 2), "b_date": d(b_i), "hl": round(hl, 2), "hl_date": d(hl_i), "hl_age": n - hl_i,
            "prev_high": round(float(H[-1]), 2), "prev_close": round(float(C[-1]), 2), "tv20_lakh": round(tv20 / 1e5, 1),
            "rsi_low": round(float(np.nanmin(r[max(0, lo_i - 3):lo_i + 4])), 1), **_os35_fields(r, H, lo_i)}


def reversal_hit(f: dict, price: float, day_low: float):
    """Rules 4-5 with today's price and low. Returns the higher low used, or None."""
    lo, b = f["lo"], f["b"]
    if day_low and day_low < f["hl"]:
        hl, fresh = float(day_low), True
    else:
        hl, fresh = f["hl"], f["hl_age"] <= REV_HL_FRESH
    if not fresh or hl < lo * REV_HL_MIN or hl > b - REV_RETRACE * (b - lo):
        return None
    if price < REV_MIN_PRICE or price >= b or price <= f["prev_high"] or price < f["prev_close"] * (1 + REV_DAY_UP / 100):
        return None
    return hl


REV_FETCH_RETRIES = 2          # rounds of re-asking Yahoo for stocks a bulk download dropped (patch_github_reversal_retry.py)
REV_RETRY_BATCH = 50


def _fetch_history_retry(tickers: list) -> dict:
    """fetch_batch_history, then the dropped tickers again in small batches after a pause."""
    got = fetch_batch_history(tickers)
    miss = [t for t in tickers if t not in got]
    for k in range(REV_FETCH_RETRIES):
        if not miss:
            break
        time.sleep(10 * (k + 1))     # a rate-limited Yahoo needs a real pause
        for i in range(0, len(miss), REV_RETRY_BATCH):
            got.update(fetch_batch_history(miss[i:i + REV_RETRY_BATCH]))
            time.sleep(1)
        left = [t for t in miss if t not in got]
        if len(left) == len(miss):
            break
        miss = left
    _REV_FETCH_STATS["asked"] += len(tickers)
    _REV_FETCH_STATS["missing"] += len([t for t in tickers if t not in got])
    return got


_REV_FETCH_STATS = {"asked": 0, "missing": 0}


def build_reversal_extras(skip) -> dict:
    """SETUP 9 levels for the laptop's extra stocks (REV_EXTRA_FILE) that the index list does not hold."""
    try:
        data = json.loads((Path(__file__).parent / REV_EXTRA_FILE).read_text())
        extra = {str(k).upper(): float(v) for k, v in (data.get("symbols") or {}).items()
                 if str(k).upper() not in skip and float(v) >= REV_MIN_MCAP_CR}
    except Exception as e:
        log.info("Reversal: no extra stock list (%s).", e)
        return {}
    out, names = {}, sorted(extra)
    _EARLY_EXTRA.clear()        # SETUP 10 levels of the same stocks, filled below
    _TIGHT_EXTRA.clear()        # SETUP 11 bases of the same stocks (patch_github_tight_breakout.py)
    _BASE_EXTRA.clear()         # SETUP 12 bases of the same stocks (patch_github_reversal_base.py)
    _REV_FETCH_STATS.update(asked=0, missing=0)
    for i in range(0, len(names), 250):
        chunk = names[i:i + 250]
        hist = _fetch_history_retry([f"{s}.NS" for s in chunk])
        for sym in chunk:
            df = hist.get(f"{sym}.NS")
            if df is None or df.empty or "Close" not in df.columns:
                continue
            if df.index[-1].date() == ist_today():
                df = df.iloc[:-1]
            try:
                f = detect_reversal_setup(df.dropna(subset=["Close", "High", "Low"]))
                try:
                    fe = detect_reversal_early(df.dropna(subset=["Close", "High", "Low"]))
                    if fe:
                        fe["x"] = 1
                        _EARLY_EXTRA[sym] = fe
                except Exception:
                    pass
                try:
                    ft = detect_tight_base(df.dropna(subset=["Close", "High", "Low"]))
                    if ft:
                        ft["x"] = 1
                        _TIGHT_EXTRA[sym] = ft
                except Exception:
                    pass
                try:
                    fb = detect_reversal_base(df.dropna(subset=["Close", "High", "Low"]))
                    if fb:
                        fb["x"] = 1
                        _BASE_EXTRA[sym] = fb
                except Exception:
                    pass
            except Exception:
                f = None
            if f:
                f["x"] = 1
                out[sym] = f
    log.info("Reversal: %d extra stocks listed, %d set up (no Yahoo history for %d after retries).", len(extra), len(out),
             _REV_FETCH_STATS["missing"])
    return out


def _rev_quotes(fyers, symbols: list) -> dict:
    """{symbol: {"price", "low", "prev"}} from Fyers batch quotes (EQ, BE, then SME series SM / ST for the misses)."""
    out = {}
    for suffix in ("EQ", "BE", "SM", "ST"):
        todo = [s for s in symbols if s not in out]
        for i in range(0, len(todo), RSIB_QUOTE_BATCH):
            chunk = todo[i:i + RSIB_QUOTE_BATCH]
            try:
                time.sleep(0.35)
                resp = fyers.quotes(data={"symbols": ",".join(f"NSE:{s}-{suffix}" for s in chunk)})
                for row in (resp.get("d") or []) if isinstance(resp, dict) else []:
                    v = row.get("v") or {}
                    sym = str(row.get("n") or v.get("symbol") or "").split(":")[-1].rsplit("-", 1)[0]
                    if row.get("s") == "ok" and sym in chunk and v.get("lp") and v.get("low_price"):
                        out[sym] = {"price": float(v["lp"]), "low": float(v["low_price"]), "prev": float(v.get("prev_close_price") or 0),
                                    "high": float(v.get("high_price") or 0), "open": float(v.get("open_price") or 0),
                                    "vol": float(v.get("volume") or 0)}
            except Exception as e:
                log.warning("Reversal: Fyers quotes failed (%s).", e)
    return out


def _rev_quotes_yahoo(symbols: list) -> dict:
    out, today = {}, get_ist_now().date()
    for i in range(0, len(symbols), 200):
        chunk = symbols[i:i + 200]
        try:
            data = yf.download([f"{s}.NS" for s in chunk], period="5d", interval="1d", group_by="ticker",
                               threads=True, progress=False, auto_adjust=False)
        except Exception:
            continue
        for s in chunk:
            try:
                df = (data[f"{s}.NS"] if len(chunk) > 1 else data).dropna(subset=["Low", "Close"])
                if len(df) >= 2 and df.index[-1].date() == today:
                    out[s] = {"price": float(df["Close"].iloc[-1]), "low": float(df["Low"].iloc[-1]), "prev": float(df["Close"].iloc[-2]),
                              "high": float(df["High"].iloc[-1]), "open": float(df["Open"].iloc[-1]),
                              "vol": float(df["Volume"].iloc[-1] or 0)}
            except Exception:
                continue
    return out


def check_reversal_scanner(momentum_state: dict, fyers) -> dict:
    """SETUP 9, once a day after REV_AFTER: today's turn of the stocks set up by the daily scan."""
    now_ist = get_ist_now()
    today = now_ist.strftime("%Y-%m-%d")
    if (momentum_state.get("rev_scan") or {}).get("date") == today or not is_market_hours_now():
        return momentum_state
    if (now_ist.hour, now_ist.minute) < REV_AFTER:
        return momentum_state
    uni = momentum_state.get("reversal_universe") or {}
    last = momentum_state.setdefault("rev_last", {})
    cut = (now_ist.date() - datetime.timedelta(days=REV_COOL_DAYS)).isoformat()
    syms = [s for s in uni if str(last.get(s, "")) < cut]
    if not syms:
        momentum_state["rev_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "hits": 0}
        return momentum_state
    quotes = _rev_quotes(fyers, syms) if fyers else {}
    src = "fyers"
    if len(quotes) < 0.8 * len(syms):
        yq = _rev_quotes_yahoo([s for s in syms if s not in quotes])
        quotes.update(yq)
        src = "fyers+yahoo" if fyers else "yahoo"
    if len(quotes) < 0.5 * len(syms) and now_ist.time() < datetime.time(15, 25):
        log.warning("Reversal scan: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(syms))
        return momentum_state
    hits = []
    for s, q in quotes.items():
        f = uni.get(s) or {}
        try:
            hl = reversal_hit(f, q["price"], q["low"])
        except Exception:
            hl = None
        if hl is not None:
            hits.append((s, q, f, hl))
    hits.sort(key=_os35_key)       # fewest days with RSI < 35 first, then the deepest fall (patch_github_rsi35_rank.py)
    log.info("Reversal scan (%s): %d set up, %d priced, %d turned up.", src, len(syms), len(quotes), len(hits))

    def _nm(sym):
        try:
            return _list_name(sym).replace("<b>", "").replace("</b>", "")
        except Exception:
            return sym.replace("&", "&amp;").replace("<", "&lt;")

    def _line(sym, q, f, hl):
        day = (q["price"] / f["prev_close"] - 1) * 100
        return (f"₹{q['price']:.2f} ({day:+.1f}%) | fell {f['hi']:g} → {f['lo']:g} (-{(1 - f['lo'] / f['hi']) * 100:.0f}%, "
                f"RSI {f['rsi_low']:g} on {f['lo_date'][5:]}) | bounce {f['b']:g} ({f['b_date'][5:]}) | "
                f"higher low {hl:g} (+{(hl / f['lo'] - 1) * 100:.0f}% over the bottom)"
                + (" | ⚠️ upper wick" if _revi_pos(q) < REVI_HOLD_POS else ""))
    if hits and REV_SEND_TELEGRAM:
        lines = [f"🔄 <b>Downtrend reversal - higher low</b>: {len(hits)} stock(s) turning up today "
                 f"(of {len(uni)} set up)\n<i>Long fall, oversold bottom, first bounce, a low above the bottom, today above yesterday's high.</i>"]
        for s, q, f, hl in hits[:REV_MAX_LINES]:
            lines.append(f"• <b>{_nm(s)}</b> {_line(s, q, f, hl)}{_os35_tag(f)}")
        if len(hits) > REV_MAX_LINES:
            lines.append(f"... and {len(hits) - REV_MAX_LINES} more (all are in the trigger list)")
        if not send_telegram_message("\n".join(lines)):
            log.error("Reversal message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for s, q, f, hl in hits:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = f"<b>{safe}</b> Downtrend reversal, higher low\n{_line(s, q, f, hl)}"
        _log_trigger("reversal_hl", q["price"], (momentum_state.get("watchlist") or {}).get(s) or {})
        last[s] = today
    momentum_state["rev_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "priced": len(quotes),
                                  "src": src, "hits": len(hits)}
    return momentum_state


# ----------------------------------------------------------------------
# SETUP 11: TIGHT BASE BREAKOUT NEAR THE HIGH (patch_github_tight_breakout.py)
# ----------------------------------------------------------------------
TB_BASE_DAYS = 15             # the base = the last this many completed sessions
TB_RANGE = 0.10               # base high-low range at most this share of the base low
TB_NEAR_HIGH = 0.90           # price at least this share of the 52-week high (completed bars)
TB_VOL_MULT = 1.5             # day volume >= this x the 50-day average ...
TB_VOL_AT_CHECK = 0.8         # ... x this, because at 14:45 about 80% of the day's volume has traded
TB_MIN_TV = 10e5              # 20-day average turnover, Rs
TB_MIN_PRICE = 10.0
TB_TARGET = 0.15              # shown in the message: the backtest's target
TB_AFTER = (14, 45)
TB_COOL_DAYS = 28
TB_NEED_MARKET_UP = True      # only while the Nifty 50 is above its 50-day average (momentum_state["market_up"])
TB_SEND_TELEGRAM = True
TB_MAX_LINES = 25


def detect_tight_base(df: pd.DataFrame) -> dict:
    """SETUP 11 base from COMPLETED daily bars (today is not in df), or None."""
    C, H, L = df["Close"].astype(float).values, df["High"].astype(float).values, df["Low"].astype(float).values
    V = df["Volume"].astype(float).fillna(0).values
    n = len(C)
    if n < 260 or np.isnan(C[-TB_BASE_DAYS:]).any():
        return None
    hi, lo = float(np.nanmax(H[-TB_BASE_DAYS:])), float(np.nanmin(L[-TB_BASE_DAYS:]))
    if lo <= 0 or (hi - lo) / lo > TB_RANGE:
        return None
    hi52 = float(np.nanmax(H[-252:]))
    tv20 = float(np.nanmean(C[-20:] * V[-20:]))
    v50 = float(np.nanmean(V[-50:]))
    if tv20 < TB_MIN_TV or C[-1] < TB_MIN_PRICE or v50 <= 0 or hi < 0.85 * hi52:
        return None
    return {"base_high": round(hi, 2), "base_low": round(lo, 2), "range_pct": round((hi - lo) / lo * 100, 1),
            "hi52": round(hi52, 2), "v50": round(v50), "prev_close": round(float(C[-1]), 2), "tv20_lakh": round(tv20 / 1e5, 1)}


def tight_hit(f: dict, q: dict) -> bool:
    p = q["price"]
    return (p >= TB_MIN_PRICE and p > f["base_high"] and p >= TB_NEAR_HIGH * f["hi52"]
            and q.get("vol", 0) >= TB_VOL_MULT * TB_VOL_AT_CHECK * f["v50"])


def check_tight_breakout_scanner(momentum_state: dict, fyers) -> dict:
    """SETUP 11, once a day after TB_AFTER."""
    now_ist = get_ist_now()
    today = now_ist.strftime("%Y-%m-%d")
    if (momentum_state.get("tight_scan") or {}).get("date") == today or not is_market_hours_now():
        return momentum_state
    if (now_ist.hour, now_ist.minute) < TB_AFTER:
        return momentum_state
    uni = momentum_state.get("tight_universe") or {}
    market_up = momentum_state.get("market_up")
    if TB_NEED_MARKET_UP and market_up is False:
        log.info("Tight base breakout: market filter off (Nifty 50 under its 50-day average) - nothing sent.")
        momentum_state["tight_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "hits": 0, "market_up": False}
        return momentum_state
    last = momentum_state.setdefault("tight_last", {})
    cut = (now_ist.date() - datetime.timedelta(days=TB_COOL_DAYS)).isoformat()
    syms = [s for s in uni if str(last.get(s, "")) < cut]
    if not syms:
        momentum_state["tight_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "hits": 0}
        return momentum_state
    quotes = _rev_quotes(fyers, syms) if fyers else {}
    src = "fyers"
    if len(quotes) < 0.8 * len(syms):
        quotes.update(_rev_quotes_yahoo([s for s in syms if s not in quotes]))
        src = "fyers+yahoo" if fyers else "yahoo"
    if len(quotes) < 0.5 * len(syms) and now_ist.time() < datetime.time(15, 25):
        log.warning("Tight base breakout: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(syms))
        return momentum_state
    hits = [(s, q, uni[s]) for s, q in quotes.items() if s in uni and tight_hit(uni[s], q)]
    hits.sort(key=lambda x: x[2]["range_pct"])          # tightest base first
    log.info("Tight base breakout (%s): %d bases, %d priced, %d broke out.", src, len(syms), len(quotes), len(hits))

    def _nm(sym):
        try:
            return _list_name(sym).replace("<b>", "").replace("</b>", "")
        except Exception:
            return sym.replace("&", "&amp;").replace("<", "&lt;")

    def _line(q, f):
        p = q["price"]
        return (f"₹{p:.2f} ({(p / f['prev_close'] - 1) * 100:+.1f}%) | {TB_BASE_DAYS}-day base {f['base_low']:g}-{f['base_high']:g} "
                f"({f['range_pct']:g}% range) | stop {f['base_low']:g} (-{(1 - f['base_low'] / p) * 100:.1f}%) | "
                f"+{TB_TARGET * 100:.0f}% = {p * (1 + TB_TARGET):.2f} | vol {q.get('vol', 0) / f['v50']:.1f}x | "
                f"{p / f['hi52'] * 100:.0f}% of 52w high")
    if hits and TB_SEND_TELEGRAM:
        lines = [f"📦 <b>Tight base breakout</b>: {len(hits)} stock(s) today (of {len(uni)} bases)"
                 + ("" if market_up else " - market filter unknown today") +
                 f"\n<i>{TB_BASE_DAYS}-day range ≤{TB_RANGE * 100:.0f}%, near the 52-week high, out of the base on volume. "
                 f"Backtest: stop = a close below the base low; +15% hit first in ~42%.</i>"]
        lines += [f"• <b>{_nm(s)}</b> {_line(q, f)}" for s, q, f in hits[:TB_MAX_LINES]]
        if len(hits) > TB_MAX_LINES:
            lines.append(f"... and {len(hits) - TB_MAX_LINES} more (all are in the trigger list)")
        if not send_telegram_message("\n".join(lines)):
            log.error("Tight base breakout message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for s, q, f in hits:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = f"<b>{safe}</b> Tight base breakout\n{_line(q, f)}"
        _log_trigger("tight_breakout", q["price"], (momentum_state.get("watchlist") or {}).get(s) or {})
        last[s] = today
    momentum_state["tight_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "priced": len(quotes),
                                    "src": src, "hits": len(hits)}
    return momentum_state


# ----------------------------------------------------------------------
# SETUP 9 INTRADAY: THE HIGHER-LOW TURN EARLY IN THE DAY + 14:45 FOLLOW-UP (patch_github_reversal_intraday.py)
# ----------------------------------------------------------------------
REVI_FROM = (10, 15)          # first check (the opening hour's range is set by then)
REVI_TO = (14, 30)            # no new early alerts after this; SETUP 9 itself runs from REV_AFTER
REVI_EVERY_MIN = 15           # at most one check per this many minutes
REVI_RANGE_POS = 0.6          # price in the top 40% of today's range so far (no long upper wick)
REVI_ABOVE_OPEN = True        # and at or above today's open
REVI_HOLD_POS = 0.5           # at the follow-up, "held" needs price in the top half of the day's range
REVI_SEND_TELEGRAM = True


def _revi_pos(q: dict) -> float:
    """Where the price sits in today's range: 1 = at the high, 0 = at the low."""
    hi, lo = float(q.get("high") or 0), float(q.get("low") or 0)
    return (q["price"] - lo) / (hi - lo) if hi > lo else 1.0


def _revi_quotes(fyers, syms: list, now_ist) -> dict:
    quotes = _rev_quotes(fyers, syms) if fyers else {}
    if len(quotes) < 0.8 * len(syms):
        quotes.update(_rev_quotes_yahoo([s for s in syms if s not in quotes]))
    return quotes


def check_reversal_intraday_scanner(momentum_state: dict, fyers) -> dict:
    """SETUP 9 early in the day (REVI_FROM to REVI_TO), and at REV_AFTER a held / faded follow-up of those alerts."""
    if not is_market_hours_now():
        return momentum_state
    now_ist = get_ist_now()
    today, hm = now_ist.strftime("%Y-%m-%d"), (now_ist.hour, now_ist.minute)
    st = momentum_state.get("rev_intraday") or {}
    if st.get("date") != today:
        st = {"date": today, "sent": {}, "followup": False, "last_check": ""}
    momentum_state["rev_intraday"] = st
    uni = momentum_state.get("reversal_universe") or {}

    def _nm(sym):
        try:
            return _list_name(sym).replace("<b>", "").replace("</b>", "")
        except Exception:
            return sym.replace("&", "&amp;").replace("<", "&lt;")

    if hm >= REV_AFTER:                      # the follow-up
        if not st["sent"] or st.get("followup"):
            return momentum_state
        quotes = _revi_quotes(fyers, list(st["sent"]), now_ist)
        held, faded = [], []
        for s, a in st["sent"].items():
            q, f = quotes.get(s), uni.get(s) or {}
            if not q or not f:
                faded.append(f"• <b>{_nm(s)}</b> no price now (alert ₹{a['price']:g} at {a['at']})")
                continue
            pos = _revi_pos(q)
            txt = f"₹{q['price']:.2f} ({(q['price'] / f['prev_close'] - 1) * 100:+.1f}%) vs ₹{a['price']:g} at {a['at']}"
            why = ("broke the higher low" if q["low"] < f["lo"] * REV_HL_MIN
                   else "back below yesterday's high" if q["price"] <= f["prev_high"]
                   else f"gave back the +{REV_DAY_UP:g}%" if q["price"] < f["prev_close"] * (1 + REV_DAY_UP / 100)
                   else f"upper wick (price in the bottom {pos * 100:.0f}% of the day's range)" if pos < REVI_HOLD_POS
                   else "")
            if not why:      # going through the bounce high is strength, not a fade
                held.append(f"• <b>{_nm(s)}</b> {txt}" + (f" - through the bounce high {f['b']:g}" if q["price"] >= f["b"] else ""))
            else:
                faded.append(f"• <b>{_nm(s)}</b> {txt} - {why}")
        lines = [f"🔄 <b>Reversal - early alerts, 14:45 check</b>: {len(held)} held, {len(faded)} faded"]
        if held:
            lines += ["✅ <b>Held</b>"] + held
        if faded:
            lines += ["❌ <b>Faded</b>"] + faded
        if REVI_SEND_TELEGRAM and not send_telegram_message("\n".join(lines)):
            log.error("Reversal follow-up NOT delivered; will retry next run.")
            return momentum_state
        st["followup"] = True
        log.info("Reversal intraday follow-up: %d held, %d faded.", len(held), len(faded))
        return momentum_state

    if hm < REVI_FROM or hm > REVI_TO:
        return momentum_state
    if st.get("last_check"):
        h, m = map(int, st["last_check"].split(":"))
        if (hm[0] * 60 + hm[1]) - (h * 60 + m) < REVI_EVERY_MIN:
            return momentum_state
    last = momentum_state.get("rev_last") or {}
    cut = (now_ist.date() - datetime.timedelta(days=REV_COOL_DAYS)).isoformat()
    syms = [s for s in uni if str(last.get(s, "")) < cut and s not in st["sent"]]
    if not syms:
        st["last_check"] = now_ist.strftime("%H:%M")
        return momentum_state
    quotes = _revi_quotes(fyers, syms, now_ist)
    if len(quotes) < 0.5 * len(syms):
        log.warning("Reversal intraday: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(syms))
        return momentum_state
    hits = []
    for s, q in quotes.items():
        f = uni.get(s) or {}
        try:
            hl = reversal_hit(f, q["price"], q["low"])
        except Exception:
            hl = None
        if hl is None or _revi_pos(q) < REVI_RANGE_POS:
            continue
        if REVI_ABOVE_OPEN and q.get("open") and q["price"] < q["open"]:
            continue
        hits.append((s, q, f, hl))
    hits.sort(key=_os35_key)       # fewest days with RSI < 35 first (patch_github_rsi35_rank.py)
    log.info("Reversal intraday (%s): %d set up, %d priced, %d forming.", now_ist.strftime("%H:%M"), len(syms), len(quotes), len(hits))

    def _line(q, f, hl):
        return (f"₹{q['price']:.2f} ({(q['price'] / f['prev_close'] - 1) * 100:+.1f}%) | day range position {_revi_pos(q) * 100:.0f}% | "
                f"fell {f['hi']:g} → {f['lo']:g} (-{(1 - f['lo'] / f['hi']) * 100:.0f}%) | bounce {f['b']:g} | "
                f"higher low {hl:g} | yday high {f['prev_high']:g}")
    if hits and REVI_SEND_TELEGRAM:
        lines = [f"⏳ <b>Downtrend reversal - forming ({now_ist.strftime('%H:%M')})</b>: {len(hits)} stock(s)\n"
                 f"<i>SETUP 9 rule met early, strong so far (top of the day's range, above the open). "
                 f"Not confirmed until the 14:45 check.</i>"]
        lines += [f"• <b>{_nm(s)}</b> {_line(q, f, hl)}{_os35_tag(f)}" for s, q, f, hl in hits[:REV_MAX_LINES]]
        if len(hits) > REV_MAX_LINES:
            lines.append(f"... and {len(hits) - REV_MAX_LINES} more (all are in the trigger list)")
        if not send_telegram_message("\n".join(lines)):
            log.error("Reversal intraday message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for s, q, f, hl in hits:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = f"<b>{safe}</b> Downtrend reversal forming (intraday)\n{_line(q, f, hl)}"
        _log_trigger("reversal_hl_intraday", q["price"], (momentum_state.get("watchlist") or {}).get(s) or {})
        st["sent"][s] = {"price": round(q["price"], 2), "at": now_ist.strftime("%H:%M")}
    st["last_check"] = now_ist.strftime("%H:%M")
    return momentum_state


# ----------------------------------------------------------------------
# SETUP 10: DOWNTREND REVERSAL, EARLY ENTRY (patch_github_reversal_early.py)
# ----------------------------------------------------------------------
REVE_FALL_X = 2.0             # year's high before the bottom >= 2x the bottom
REVE_LOW_WINDOW = 60          # the bottom = lowest low of this many sessions ...
REVE_LOW_AGE = (4, 15)        # ... made this many sessions ago (today = 0): not a 1-2 day V-spike, not stale
REVE_RSI_OS = 30.0            # daily RSI at or under this within 3 sessions of the bottom
REVE_RSI_X = 50.0             # entry: today's RSI above this, for the first time since the bottom
REVE_MAX_OFF_LOW = 30.0       # price at most this % above the bottom (no chasing)
REVE_MIN_TV = 10e5            # 20-day average turnover, Rs
REVE_MIN_PRICE = 10.0
REVE_AFTER = (14, 45)
REVE_COOL_DAYS = 28
REVE_SEND_TELEGRAM = True
REVE_MAX_LINES = 25
_TIGHT_EXTRA = {}             # SETUP 11 bases of the extra stocks (patch_github_tight_breakout.py)
_EARLY_EXTRA = {}             # filled by build_reversal_extras() for the laptop's extra stocks


def detect_reversal_early(df: pd.DataFrame) -> dict:
    """SETUP 10 levels from COMPLETED daily bars (today is not in df), or None. The live check adds today's price."""
    c = df["Close"].astype(float)
    C, H, L = c.values, df["High"].astype(float).values, df["Low"].astype(float).values
    V = df["Volume"].astype(float).fillna(0).values
    n = len(C)
    if n < 262 or np.isnan(C[-20:]).any():
        return None
    lo_i = n - REVE_LOW_WINDOW + int(np.nanargmin(L[n - REVE_LOW_WINDOW:n]))
    lo = float(L[lo_i])
    if not (REVE_LOW_AGE[0] <= n - lo_i <= REVE_LOW_AGE[1]) or lo <= 0:
        return None
    hi = float(np.nanmax(H[max(0, lo_i - 252):lo_i])) if lo_i > 0 else 0.0
    if hi < REVE_FALL_X * lo:
        return None
    s200 = c.rolling(200).mean().values
    if not (s200[n - 1] < s200[n - 61]):
        return None
    r = get_rsi_series(c, RSI_PERIOD).values
    rsi_low = float(np.nanmin(r[max(0, lo_i - 3):lo_i + 4]))
    if rsi_low > REVE_RSI_OS or (r[lo_i + 1:n] > REVE_RSI_X).any():      # not oversold, or already crossed 50 since
        return None
    tv20 = float(np.nanmean(C[-20:] * V[-20:]))
    if tv20 < REVE_MIN_TV:
        return None
    d = c.diff()
    return {"lo": round(lo, 2), "lo_date": df.index[lo_i].strftime("%Y-%m-%d"), "hi": round(hi, 2), "rsi_low": round(rsi_low, 1), **_os35_fields(r, H, lo_i),
            "rsi_prev": round(float(r[-1]), 2), "prev_close": round(float(C[-1]), 4),
            "e20": round(float(c.ewm(span=20, adjust=False).mean().iloc[-1]), 4), "tv20_lakh": round(tv20 / 1e5, 1),
            "ag": round(float(d.where(d > 0, 0.0).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6),
            "al": round(float((-d.where(d < 0, 0.0)).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)}


def reversal_early_hit(f: dict, price: float):
    """Today's RSI if the entry holds at this price, else None."""
    if price < REVE_MIN_PRICE or price > f["lo"] * (1 + REVE_MAX_OFF_LOW / 100):
        return None
    if price <= f["prev_close"] or price <= f["e20"]:
        return None
    dlt = price - f["prev_close"]
    ag = (f["ag"] * (RSI_PERIOD - 1) + max(dlt, 0.0)) / RSI_PERIOD
    al = (f["al"] * (RSI_PERIOD - 1) + max(-dlt, 0.0)) / RSI_PERIOD
    rsi_now = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return rsi_now if rsi_now > REVE_RSI_X else None


def check_reversal_early_scanner(momentum_state: dict, fyers) -> dict:
    """SETUP 10, once a day after REVE_AFTER."""
    now_ist = get_ist_now()
    today = now_ist.strftime("%Y-%m-%d")
    if (momentum_state.get("early_scan") or {}).get("date") == today or not is_market_hours_now():
        return momentum_state
    if (now_ist.hour, now_ist.minute) < REVE_AFTER:
        return momentum_state
    uni = momentum_state.get("early_universe") or {}
    last = momentum_state.setdefault("early_last", {})
    cut = (now_ist.date() - datetime.timedelta(days=REVE_COOL_DAYS)).isoformat()
    syms = [s for s in uni if str(last.get(s, "")) < cut]
    if not syms:
        momentum_state["early_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "hits": 0}
        return momentum_state
    quotes = _rev_quotes(fyers, syms) if fyers else {}
    src = "fyers"
    if len(quotes) < 0.8 * len(syms):
        quotes.update(_rev_quotes_yahoo([s for s in syms if s not in quotes]))
        src = "fyers+yahoo" if fyers else "yahoo"
    if len(quotes) < 0.5 * len(syms) and now_ist.time() < datetime.time(15, 25):
        log.warning("Early reversal scan: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(syms))
        return momentum_state
    hits = []
    for s, q in quotes.items():
        f = uni.get(s) or {}
        try:
            rn = reversal_early_hit(f, q["price"])
        except Exception:
            rn = None
        if rn is not None:
            hits.append((s, q, f, rn))
    hits.sort(key=_os35_key)       # fewest days with RSI < 35 first (patch_github_rsi35_rank.py)
    log.info("Early reversal scan (%s): %d set up, %d priced, %d entries.", src, len(syms), len(quotes), len(hits))

    def _nm(sym):
        try:
            return _list_name(sym).replace("<b>", "").replace("</b>", "")
        except Exception:
            return sym.replace("&", "&amp;").replace("<", "&lt;")

    def _line(q, f, rn):
        return (f"₹{q['price']:.2f} ({(q['price'] / f['prev_close'] - 1) * 100:+.1f}%) | fell {f['hi']:g} → {f['lo']:g} "
                f"(-{(1 - f['lo'] / f['hi']) * 100:.0f}%, RSI {f['rsi_low']:g} on {f['lo_date'][5:]}) | RSI {f['rsi_prev']:.0f} → {rn:.0f} | "
                f"+{(q['price'] / f['lo'] - 1) * 100:.0f}% off the bottom")
    if hits and REVE_SEND_TELEGRAM:
        lines = [f"🌱 <b>Downtrend reversal - EARLY</b>: {len(hits)} stock(s), RSI above 50 for the first time since the bottom "
                 f"(of {len(uni)} set up)\n<i>Riskier than the higher-low scanner: no higher low yet, a retest of the bottom is common.</i>"]
        for s, q, f, rn in hits[:REVE_MAX_LINES]:
            lines.append(f"• <b>{_nm(s)}</b> {_line(q, f, rn)}{_os35_tag(f)}")
        if len(hits) > REVE_MAX_LINES:
            lines.append(f"... and {len(hits) - REVE_MAX_LINES} more (all are in the trigger list)")
        if not send_telegram_message("\n".join(lines)):
            log.error("Early reversal message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for s, q, f, rn in hits:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = f"<b>{safe}</b> Downtrend reversal, early (RSI 50)\n{_line(q, f, rn)}"
        _log_trigger("reversal_early", q["price"], (momentum_state.get("watchlist") or {}).get(s) or {})
        last[s] = today
    momentum_state["early_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "priced": len(quotes),
                                    "src": src, "hits": len(hits)}
    return momentum_state


# ----------------------------------------------------------------------
# SETUP 12: REVERSAL BASE - higher lows, the top tested again and again (patch_github_reversal_base.py, 16 Dec 2026)
# ----------------------------------------------------------------------
BASE_FALL_X = 1.7             # year's high before the bottom >= 1.7x the bottom (as SETUP 9)
BASE_LOW_WINDOW = 60
BASE_LOW_AGE = (8, 60)        # bottom made this many sessions ago
BASE_RSI_OS = 30.0            # daily RSI at or under this within 3 sessions of the bottom
BASE_BOUNCE = 1.15            # the top >= bottom x this
BASE_MIN_LEN = 10             # the top is at least this many sessions old
BASE_LOW_RISE = 1.02          # lowest low since the top >= bottom x this
BASE_DEPTH = (0.08, 0.35)     # lowest low since the top is this share under the top
BASE_HALF_TOL = 0.98          # later half's low >= earlier half's low x this (no new lows inside the base)
BASE_ZONE = 0.06              # a test = a high within this share under the top
BASE_PULLBACK = 0.03          # between two tests price went this far under the zone
BASE_GAP = 3                  # and at least this many sessions passed
BASE_MIN_TESTS = 2            # re-tests of the top (the first bounce high is not counted), today's included
BASE_RSI_MIN = 50.0           # today's daily RSI above this
BASE_MAX_ABOVE = 1.10         # price at most this x the top (no chasing)
BASE_MIN_TV = 10e5
BASE_MIN_PRICE = 10.0
BASE_AFTER = (14, 45)
BASE_COOL_DAYS = 28
BASE_SEND_TELEGRAM = True
BASE_MAX_LINES = 25
_BASE_EXTRA = {}              # filled by build_reversal_extras() for the laptop's extra stocks


def detect_reversal_base(df: pd.DataFrame) -> dict:
    """SETUP 12 levels from COMPLETED daily bars (today is not in df), or None. The live check adds today's high, price and RSI."""
    c = df["Close"].astype(float)
    C, H, L = c.values, df["High"].astype(float).values, df["Low"].astype(float).values
    V = df["Volume"].astype(float).fillna(0).values
    n = len(C)
    if n < 262 or np.isnan(C[-20:]).any():
        return None
    lo_i = n - BASE_LOW_WINDOW + int(np.nanargmin(L[n - BASE_LOW_WINDOW:n]))
    lo = float(L[lo_i])
    if not (BASE_LOW_AGE[0] <= n - lo_i <= BASE_LOW_AGE[1]) or lo <= 0:
        return None
    a = max(0, lo_i - 252)
    hi = float(np.nanmax(H[a:lo_i])) if lo_i > 0 else 0.0
    if hi < BASE_FALL_X * lo:
        return None
    s200 = c.rolling(200).mean().values
    if not (s200[n - 1] < s200[n - 61]):
        return None
    r = get_rsi_series(c, RSI_PERIOD).values
    rsi_low = float(np.nanmin(r[max(0, lo_i - 3):lo_i + 4]))
    if rsi_low > BASE_RSI_OS:
        return None
    b_i = lo_i + int(np.nanargmax(H[lo_i:n]))
    top = float(H[b_i])
    if top < lo * BASE_BOUNCE or n - b_i < BASE_MIN_LEN:
        return None
    bl = L[b_i + 1:n]
    bl_i = b_i + 1 + int(np.nanargmin(bl))
    base_low = float(L[bl_i])
    depth = (top - base_low) / top
    if base_low < lo * BASE_LOW_RISE or not (BASE_DEPTH[0] <= depth <= BASE_DEPTH[1]):
        return None
    mid = b_i + 1 + (n - b_i - 1) // 2
    early_low, late_low = float(np.nanmin(L[b_i + 1:mid])), float(np.nanmin(L[mid:n]))
    if late_low < early_low * BASE_HALF_TOL:
        return None
    tv20 = float(np.nanmean(C[-20:] * V[-20:]))
    if tv20 < BASE_MIN_TV:
        return None
    floor = top * (1 - BASE_ZONE)
    clusters, last = 0, None
    for i in range(b_i, n):
        if H[i] < floor:
            continue
        if last is None:
            clusters = 1
        elif i - last >= BASE_GAP and float(np.nanmin(L[last + 1:i])) <= floor * (1 - BASE_PULLBACK):
            clusters += 1
        last = i
    new_ok = bool(n - last >= BASE_GAP and float(np.nanmin(L[last + 1:n])) <= floor * (1 - BASE_PULLBACK))      # a touch today would be a NEW test
    if clusters - 1 + (1 if new_ok else 0) < BASE_MIN_TESTS:
        return None          # cannot reach the needed re-tests even with a touch today
    rng = lambda x, y: (float(np.nanmax(H[x:y])) - float(np.nanmin(L[x:y]))) / float(np.nanmax(H[x:y])) * 100
    d = c.diff()
    dd = lambda i: df.index[i].strftime("%Y-%m-%d")
    return {"lo": round(lo, 2), "lo_date": dd(lo_i), "hi": round(hi, 2), "rsi_low": round(rsi_low, 1), **_os35_fields(r, H, lo_i),
            "top": round(top, 2), "top_date": dd(b_i), "base_low": round(base_low, 2), "base_low_date": dd(bl_i), "floor": round(floor, 2),
            "tests": int(clusters - 1), "new_ok": new_ok, "last_touch": dd(last), "base_len": int(n - b_i),
            "tight": bool(rng(mid, n) <= rng(b_i + 1, mid)),
            "rsi_prev": round(float(r[-1]), 2), "prev_close": round(float(C[-1]), 4), "tv20_lakh": round(tv20 / 1e5, 1),
            "ag": round(float(d.where(d > 0, 0.0).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6),
            "al": round(float((-d.where(d < 0, 0.0)).ewm(com=RSI_PERIOD - 1, min_periods=1, adjust=False).mean().iloc[-1]), 6)}


def reversal_base_hit(f: dict, q: dict):
    """(today's RSI, re-tests counting today) if the rule holds at this price and day high, else None."""
    price = q["price"]
    day_high = max(float(q.get("high") or 0), price)
    if price < BASE_MIN_PRICE or price > f["top"] * BASE_MAX_ABOVE or price < f["base_low"] or day_high < f["floor"]:
        return None
    tests = f["tests"] + (1 if f["new_ok"] else 0)
    if tests < BASE_MIN_TESTS:
        return None
    dlt = price - f["prev_close"]
    ag = (f["ag"] * (RSI_PERIOD - 1) + max(dlt, 0.0)) / RSI_PERIOD
    al = (f["al"] * (RSI_PERIOD - 1) + max(-dlt, 0.0)) / RSI_PERIOD
    rsi_now = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return (rsi_now, tests) if rsi_now > BASE_RSI_MIN else None


def check_reversal_base_scanner(momentum_state: dict, fyers) -> dict:
    """SETUP 12, once a day after BASE_AFTER."""
    now_ist = get_ist_now()
    today = now_ist.strftime("%Y-%m-%d")
    if (momentum_state.get("base_scan") or {}).get("date") == today or not is_market_hours_now():
        return momentum_state
    if (now_ist.hour, now_ist.minute) < BASE_AFTER:
        return momentum_state
    uni = momentum_state.get("base_universe") or {}
    last = momentum_state.setdefault("base_last", {})
    cut = (now_ist.date() - datetime.timedelta(days=BASE_COOL_DAYS)).isoformat()
    syms = [s for s in uni if str(last.get(s, "")) < cut]
    if not syms:
        momentum_state["base_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "hits": 0}
        return momentum_state
    quotes = _rev_quotes(fyers, syms) if fyers else {}
    src = "fyers"
    if len(quotes) < 0.8 * len(syms):
        quotes.update(_rev_quotes_yahoo([s for s in syms if s not in quotes]))
        src = "fyers+yahoo" if fyers else "yahoo"
    if len(quotes) < 0.5 * len(syms) and now_ist.time() < datetime.time(15, 25):
        log.warning("Reversal base scan: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(syms))
        return momentum_state
    hits = []
    for s, q in quotes.items():
        f = uni.get(s) or {}
        try:
            h = reversal_base_hit(f, q)
        except Exception:
            h = None
        if h is not None:
            hits.append((s, q, f, h))
    hits.sort(key=lambda x: _os35_key((x[0], x[1], x[2])))
    log.info("Reversal base scan (%s): %d set up, %d priced, %d hits.", src, len(syms), len(quotes), len(hits))

    def _nm(sym):
        try:
            return _list_name(sym).replace("<b>", "").replace("</b>", "")
        except Exception:
            return sym.replace("&", "&amp;").replace("<", "&lt;")

    def _line(q, f, h):
        rn, tests = h
        return (f"₹{q['price']:.2f} ({(q['price'] / f['prev_close'] - 1) * 100:+.1f}%) | fell {f['hi']:g} → {f['lo']:g} "
                f"(-{(1 - f['lo'] / f['hi']) * 100:.0f}%, RSI {f['rsi_low']:g} on {f['lo_date'][5:]}) | base {f['base_low']:g}-{f['top']:g} "
                f"({f['base_len']} sessions), top tested {tests}x (zone from {f['floor']:g}) | RSI {f['rsi_prev']:.0f} → {rn:.0f}"
                f"{' | range tightening' if f.get('tight') else ''}")
    if hits and BASE_SEND_TELEGRAM:
        lines = [f"🧱 <b>Downtrend reversal - BASE</b>: {len(hits)} stock(s) testing the top of a base with higher lows, RSI above 50 "
                 f"(of {len(uni)} set up)\n<i>A base after the bottom: the move is not confirmed until the top breaks on volume.</i>"]
        for s, q, f, h in hits[:BASE_MAX_LINES]:
            lines.append(f"• <b>{_nm(s)}</b> {_line(q, f, h)}{_os35_tag(f)}")
        if len(hits) > BASE_MAX_LINES:
            lines.append(f"... and {len(hits) - BASE_MAX_LINES} more (all are in the trigger list)")
        if not send_telegram_message("\n".join(lines)):
            log.error("Reversal base message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for s, q, f, h in hits:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = f"<b>{safe}</b> Downtrend reversal, base (higher lows, top tested)\n{_line(q, f, h)}"
        _log_trigger("reversal_base", q["price"], (momentum_state.get("watchlist") or {}).get(s) or {})
        last[s] = today
    momentum_state["base_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "set_up": len(uni), "priced": len(quotes),
                                   "src": src, "hits": len(hits)}
    return momentum_state


def check_gap_up_scanner(momentum_state: dict, fyers) -> dict:
    """Once a day after the open: stocks that opened GAPUP_MIN_PCT or more above the previous close."""
    now_ist = get_ist_now()
    today = now_ist.strftime("%Y-%m-%d")
    done = momentum_state.get("gapup_scan") or {}
    if done.get("date") == today or not is_market_hours_now():
        return momentum_state
    if now_ist.time() < datetime.time(9, 17) or now_ist.time() > datetime.time(12, 0):
        return momentum_state
    universe = sorted(set(momentum_state.get("rsi_bounce_universe") or {}) | set(momentum_state.get("watchlist") or {}))
    universe = [s for s in universe if s and not str(s).isdigit()]
    if not universe:
        return momentum_state
    quotes = _gapup_quotes(fyers, universe) if fyers else {}
    src = "fyers"
    if len(quotes) < 0.5 * len(universe):          # no Fyers login on GitHub, or Fyers refused: Yahoo's daily bars
        if not fyers:
            _GAPUP_ERRS.append("no Fyers connection (login failed?)")
        yq = _gapup_quotes_yahoo([s for s in universe if s not in quotes])
        if yq:
            quotes.update(yq)
            src = "fyers+yahoo" if fyers else "yahoo"
    momentum_state["gapup_try"] = {"date": today, "at": now_ist.strftime("%H:%M"), "priced": len(quotes), "of": len(universe),
                                   "src": src, "errors": list(_GAPUP_ERRS)}
    if len(quotes) < 0.5 * len(universe):
        log.warning("Gap-up scan: prices for only %d of %d stocks; will try again on the next run.", len(quotes), len(universe))
        return momentum_state
    hits = []
    for sym, q in quotes.items():
        if q["prev"] <= 0 or q["open"] < GAPUP_MIN_PRICE:
            continue
        gap = (q["open"] / q["prev"] - 1) * 100
        if gap >= GAPUP_MIN_PCT:
            state = "holding" if q["price"] >= q["open"] else "filled" if q["price"] <= q["prev"] else "partly filled"
            hits.append((gap, sym, q, state))
    hits.sort(reverse=True)
    log.info("Gap-up scan: %d of %d stocks priced, %d opened %.1f%% or more above the previous close.", len(quotes), len(universe), len(hits), GAPUP_MIN_PCT)
    sent = True
    if hits and GAPUP_SEND_TELEGRAM:
        lines = [f"🌅 Gap-up openers ({GAPUP_MIN_PCT:g}%+ above yesterday's close): {len(hits)} of {len(quotes)} stocks"]
        for gap, sym, q, state in hits[:GAPUP_MAX_LINES]:
            safe = sym.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            try:      # the name opens the chart on the laptop, like in the other alerts
                import result_tag as _rt
                safe = _list_name(sym).replace("<b>", "").replace("</b>", "")      # chart link, S, forensic letter
            except Exception:
                pass
            lines.append(f"• <b>{safe}</b> +{gap:.1f}% | open ₹{q['open']:.2f}, now ₹{q['price']:.2f} ({(q['price'] / q['prev'] - 1) * 100:+.1f}%) | {state}")
        if len(hits) > GAPUP_MAX_LINES:
            lines.append(f"... and {len(hits) - GAPUP_MAX_LINES} more (all are in the trigger list)")
        sent = send_telegram_message("\n".join(lines))
        if not sent:
            log.error("Gap-up message NOT delivered; will retry next run.")
            return momentum_state
    global _LAST_ALERT_TEXT
    for gap, sym, q, state in hits:        # one line per stock in the trigger list, in the usual shape
        safe = sym.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        _LAST_ALERT_TEXT = (f"<b>{safe}</b> Gap-up open +{gap:.1f}%\nOpen ₹{q['open']:.2f} against previous close ₹{q['prev']:.2f}\n"
                            f"At the scan ({now_ist.strftime('%H:%M')}) ₹{q['price']:.2f}: gap {state}")
        _log_trigger("gap_up", q["price"], (momentum_state.get("watchlist") or {}).get(sym) or {})
    momentum_state["gapup_scan"] = {"date": today, "at": now_ist.strftime("%H:%M"), "priced": len(quotes), "hits": len(hits)}
    return momentum_state


# ----------------------------------------------------------------------
# NEWS & SPECIAL PRICE DISCOVERY CIRCULARS SCRAPER
# ----------------------------------------------------------------------

def fetch_recent_news_for_alerts() -> list:
    results = []
    session = requests.Session()
    
    try:
        session.get("https://www.nseindia.com", headers=HEADERS, timeout=10)
        time.sleep(1)
        for idx in ["equities", "sme"]:
            # date-ranged: the plain endpoint returns only the latest 20 items
            d_str = ist_today().strftime("%d-%m-%Y")
            resp = session.get(f"https://www.nseindia.com/api/corporate-announcements?index={idx}&from_date={d_str}&to_date={d_str}", headers=HEADERS, timeout=45)
            if resp.status_code == 200:
                for item in resp.json():
                    results.append({
                        "symbol": (item.get("symbol") or "").upper(),
                        "subject": f"{item.get('desc', '')} {item.get('attchmntText', '')}",
                        "link": item.get("attchmntFile", "")
                    })
    except Exception:
        pass

    try:
        time.sleep(1)
        circ_resp = session.get("https://www.nseindia.com/api/circulars", headers=HEADERS, timeout=15)
        if circ_resp.status_code == 200:
            data = circ_resp.json()
            items = data.get("data", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            for item in items:
                subject = f"[{item.get('circNo', '')}] {item.get('sub', '')}"
                circ_file = item.get("circFile", "")
                results.append({
                    "symbol": "CIRCULAR",
                    "subject": subject,
                    "link": f"https://archives.nseindia.com/content/circulars/{circ_file}" if circ_file else ""
                })
    except Exception:
        pass

    try:
        today = datetime.datetime.now().strftime("%Y%m%d")
        from_date = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y%m%d")
        url = (
            f"https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?"
            f"pageno=1&strCat=-1&strPrevDate={from_date}&strScrip=&strSearch=P&strToDate={today}&strType=C&subcategory=-1"
        )
        resp = requests.get(url, headers={**HEADERS, "Referer": "https://www.bseindia.com/corporates/ann.html"}, timeout=15)
        if resp.status_code == 200 and "Table" in resp.json():
            for item in resp.json()["Table"]:
                results.append({
                    "symbol": str(item.get("SCRIP_CD", "")),
                    "subject": f"{item.get('NEWSSUB', '')} {item.get('HEADLINE', '')}",
                    "link": item.get("ATTACHMENTNAME", "")
                })
    except Exception:
        pass
        
    return results

# ----------------------------------------------------------------------
# GOOGLE SHEETS DYNAMIC CUSTOM ALERTS
# ----------------------------------------------------------------------

def parse_target_options(target_raw: str, metric: str) -> list:
    parts = re.split(r",|\s+(?:or|OR)\s+", str(target_raw).strip())
    options = [p.strip() for p in parts if p.strip()][:3]
    parsed = []
    for opt in options:
        if metric == "news":
            parsed.append(opt.lower())
        else:
            try:
                parsed.append(float(opt))
            except ValueError:
                parsed.append(opt.lower())
    return parsed

def fetch_custom_alerts_from_sheet(sheet_url: str) -> dict:
    if not sheet_url or "docs.google.com" not in sheet_url: return {}
    try:
        df = pd.read_csv(sheet_url)
        df.columns = [str(c).strip().lower() for c in df.columns]
        if not {"exchange", "symbol", "metric", "condition", "target"}.issubset(set(df.columns)):
            return {}

        sheet_alerts = {}
        for _, row in df.dropna(subset=["symbol", "metric", "condition", "target"]).iterrows():
            sym = str(row["symbol"]).strip().upper()
            exchange = str(row["exchange"]).strip().upper()
            metric = str(row["metric"]).strip().lower()
            condition = str(row["condition"]).strip().lower()
            targets = parse_target_options(row["target"], metric)
            if not targets or condition not in ("above", "below", "contains"): 
                continue

            unique_key = f"{'BSE:' if exchange == 'BSE' else ''}{sym}_{metric}"
            
            sheet_alerts[unique_key] = {
                "metric": metric, "condition": condition, "targets": targets, "target_raw": str(row["target"]).strip(),
                "original_symbol": sym
            }
        return sheet_alerts
    except Exception:
        return {}

# ----------------------------------------------------------------------
# MAIN POLLING LOOP UTILITIES
# ----------------------------------------------------------------------

def get_universe_symbols() -> list:
    if NIFTY500_CACHE_FILE.exists():
        try:
            cached = json.loads(NIFTY500_CACHE_FILE.read_text())
            fetched_at = datetime.datetime.fromisoformat(cached["fetched_at"])
            if (datetime.datetime.now() - fetched_at).days < 7:
                return cached["symbols"]
        except Exception:
            pass

    try:
        resp = requests.get(NSE_CSV_URL, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text))
        symbols = sorted(df["Symbol"].astype(str).str.strip().tolist())
        NIFTY500_CACHE_FILE.write_text(json.dumps({
            "fetched_at": datetime.datetime.now().isoformat(), "symbols": symbols,
        }))
        return symbols
    except Exception:
        return FALLBACK_SYMBOLS

def prune_expired(state: dict) -> dict:
    cutoff = datetime.datetime.now() - datetime.timedelta(days=TRACK_WINDOW_DAYS)
    kept = {}
    for symbol, entry in state.items():
        if symbol.startswith("custom_alert_") or symbol.startswith("arb_") or symbol == "etf_inav_alerts":
            kept[symbol] = entry
            continue
        try:
            result_date = datetime.datetime.fromisoformat(entry["result_date"])
            if result_date >= cutoff:
                kept[symbol] = entry
        except Exception:
            continue
    return kept

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {}

def load_momentum_state() -> dict:
    if MOMENTUM_STATE_FILE.exists():
        try:
            return json.loads(MOMENTUM_STATE_FILE.read_text())
        except Exception:
            pass
    return {"last_scan_date": None, "watchlist": {}}

# Filings that MENTION results but are not the result itself (e.g. on 6 Nov 2026 NSE
# had 243 "Copy of Newspaper Publication ... Financial Results" items), or that only
# announce a FUTURE board meeting.
RESULT_EXCLUDE_KEYWORDS = [
    "newspaper", "publication", "intimation", "analyst", "investor meet", "con. call",
    "conference call", "earnings call", "investor presentation", "transcript", "audio",
    "recording", "trading window", "press release",
]
RESULT_LOOKBACK_DAYS = 4   # covers a Fri filing seen on Mon morning

def is_result_announcement(subject: str) -> bool:
    subj_lower = subject.lower()
    if any(kw in subj_lower for kw in RESULT_EXCLUDE_KEYWORDS): return False
    if any(kw in subj_lower for kw in RESULT_KEYWORDS): return True
    return "board meeting" in subj_lower and ("result" in subj_lower or "financial" in subj_lower)

def _parse_filing_dt(raw) -> datetime.datetime:
    raw = str(raw or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%d %b %Y %H:%M:%S"):
        try:
            return datetime.datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None

def _keep_earliest(hits: dict, key: str, when: datetime.datetime):
    if key not in hits or (when and (hits[key] is None or when < hits[key])):
        hits[key] = when

def fetch_nse_result_symbols() -> dict:
    """{symbol: filing datetime (IST, naive)}. Uses the date-ranged endpoint: the plain
    one returns only the latest 20 announcements, so in results season most filings
    scrolled off between 15-minute polls."""
    session = requests.Session()
    today = ist_today()
    frm = (today - datetime.timedelta(days=RESULT_LOOKBACK_DAYS)).strftime("%d-%m-%Y")
    try:
        session.get("https://www.nseindia.com", headers=HEADERS, timeout=15)
        time.sleep(1)
        resp = session.get(
            f"https://www.nseindia.com/api/corporate-announcements?index=equities&from_date={frm}&to_date={today.strftime('%d-%m-%Y')}",
            headers=HEADERS, timeout=45)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        log.warning("NSE announcements fetch failed: %s", e)
        return {}

    if isinstance(data, str):
        try: data = json.loads(data)
        except Exception: return {}
    if not isinstance(data, list): return {}

    hits = {}
    for item in data:
        subject = f"{item.get('desc') or ''} {item.get('attchmntText') or ''}"
        symbol = (item.get("symbol") or "").strip().upper()
        if symbol and is_result_announcement(subject):
            _keep_earliest(hits, symbol, _parse_filing_dt(item.get("an_dt") or item.get("sort_date")))
    return hits

def fetch_bse_result_symbols() -> dict:
    """{scrip code: filing datetime (IST, naive)} for the last few days."""
    today = get_ist_now().strftime("%Y%m%d")
    from_date = (get_ist_now() - datetime.timedelta(days=RESULT_LOOKBACK_DAYS)).strftime("%Y%m%d")
    url = f"https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?pageno=1&strCat=-1&strPrevDate={from_date}&strScrip=&strSearch=P&strToDate={today}&strType=C&subcategory=-1"
    try:
        resp = requests.get(url, headers={**HEADERS, "Referer": "https://www.bseindia.com/corporates/ann.html"}, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return {}

    if isinstance(data, str):
        try: data = json.loads(data)
        except Exception: return {}
    if not isinstance(data, dict): return {}

    hits = {}
    for item in data.get("Table", []):
        subject = f"{item.get('CATEGORYNAME') or ''} {item.get('NEWSSUB') or ''} {item.get('HEADLINE') or ''}"
        scrip_cd = str(item.get("SCRIP_CD", ""))
        if scrip_cd and is_result_announcement(subject):
            _keep_earliest(hits, scrip_cd, _parse_filing_dt(item.get("NEWS_DT") or item.get("DissemDT") or item.get("DT_TM")))
    return hits

def _last_session_close(now: datetime.datetime) -> datetime.datetime:
    """Most recent 15:30 close strictly before today's session (naive IST)."""
    d = now.date() - datetime.timedelta(days=1)
    while is_market_holiday(d):
        d -= datetime.timedelta(days=1)
    return datetime.datetime.combine(d, datetime.time(15, 30))

# ----------------------------------------------------------------------
# THE MAIN TICK LOOP
# ----------------------------------------------------------------------

def poll_once(state: dict, momentum_state: dict, fyers) -> dict:
    hits = {**fetch_bse_result_symbols(), **fetch_nse_result_symbols()}
    new_result_symbols = set(hits) - set(state.keys())

    now_ist = get_ist_now().replace(tzinfo=None)
    today = now_ist.date()
    fresh_after = _last_session_close(now_ist)
    filed_msgs = []
    for symbol in sorted(new_result_symbols):
        exchange = "BSE" if symbol.isdigit() else "NSE"
        filed_at = hits[symbol] or now_ist
        # After-close filings get their reaction on the next session -> that is the result-day
        # candle. Until that session opens there is nothing to record; retry next run.
        base_date = filed_at.date() + datetime.timedelta(days=1) if filed_at.time() >= datetime.time(15, 30) else filed_at.date()
        if base_date > today or (base_date == today and now_ist.time() < datetime.time(9, 15)):
            continue
        mcap_cr = get_market_cap_cr(symbol, exchange)
        if mcap_cr is None or mcap_cr < MIN_RSI_RECORDING_MCAP_CR:
            continue

        # Result day = the day it was FILED (first session on/after it), not the day we noticed.
        metrics = get_baseline_metrics(fyers, symbol, base_date, exchange)
        if metrics is None: continue

        state[symbol] = {
            "result_date": datetime.datetime.combine(metrics["actual_date"], datetime.time()).isoformat(),
            "filed_at": filed_at.isoformat(),
            "day_high": metrics["day_high"],
            "day_low": metrics["day_low"],
            "baseline_rsi": metrics["baseline_rsi"],
            "mcap_cr": mcap_cr,
            "exchange": exchange
        }

        # Notify only for fresh filings (since the last session close) and only in market
        # hours; older filings found by the lookback are recorded silently.
        if is_market_hours_now() and filed_at >= fresh_after:
            when = "today" if filed_at.date() == today else f"on {filed_at.strftime('%d %b')}"
            rsi_line = f"Result-day RSI({RSI_PERIOD}): {metrics['baseline_rsi']:.1f}\n" if metrics["baseline_rsi"] else ""
            filed_msgs.append((
                f"📌 <b>{symbol}</b> result filed {when} ({filed_at.strftime('%H:%M')}).\nMarket Cap: ₹{mcap_cr:.0f} Cr\nResult-day High: ₹{metrics['day_high']:.2f} | Low: ₹{metrics['day_low']:.2f}\n{rsi_line}{'Will alert if price breaks this High/Low or RSI crosses.' if ENABLE_RESULT_DAY_BREAK_ALERTS else ''}",
                f"<b>{symbol}</b> {filed_at.strftime('%d %b %H:%M')} | ₹{mcap_cr:,.0f} Cr | H ₹{metrics['day_high']:.2f} L ₹{metrics['day_low']:.2f}"
                + (f" | RSI {metrics['baseline_rsi']:.1f}" if metrics["baseline_rsi"] else ""),
            ))

    # Weekend / after-close filings all surface on the first market-hours run; a burst of
    # dozens of messages trips Telegram's rate limit, so batch them into a digest.
    if len(filed_msgs) <= 5:
        for full, _ in filed_msgs:
            send_telegram_message(full)
    else:
        header = f"📌 <b>{len(filed_msgs)} results filed since last close</b>"
        chunk = [header]
        for _, line in filed_msgs:
            if sum(len(c) + 1 for c in chunk) + len(line) > 3800:
                send_telegram_message("\n".join(chunk))
                chunk = [header + " (contd.)"]
            chunk.append(line)
        send_telegram_message("\n".join(chunk))

    state = prune_expired(state)

    # 🛑 PAUSE PRICE-RELATED SCANNERS ON MARKET HOLIDAYS
    if is_market_holiday(today):
        log.info("Today is a market holiday. Pausing live price scanners and momentum triggers.")
        return state
    
    for symbol, entry in (list(state.items()) if ENABLE_RESULT_DAY_BREAK_ALERTS else []):
        if symbol.startswith("custom_alert_") or symbol.startswith("arb_") or symbol == "etf_inav_alerts" or "day_low" not in entry or "baseline_rsi" not in entry:
            continue

        exchange = entry.get("exchange", "BSE" if symbol.isdigit() else "NSE")
        metrics = get_live_metrics(fyers, symbol, exchange)
        if not metrics or metrics.get("weekly_rsi", 100) >= MAX_WEEKLY_RSI: continue

        price, rsi = metrics["price"], metrics["rsi"]

        open_low_tag = ""
        now_ist = get_ist_now()
        if now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 45):
            d_open = metrics.get("open_price")
            d_low = metrics.get("low_price")
            if d_open and d_low and (d_low >= d_open * 0.999):
                open_low_tag = "\n⚡ <b>OPEN = LOW:</b> Strong intraday bullish momentum!"

        rs_tag = get_rs_and_sector_tag(symbol, rsi, momentum_state)
        ern_tag = get_earnings_tag(symbol)

        if price > entry["day_high"] and alert_allowed(entry, "price_high", price):
            if send_telegram_message(f"🚀 <b>{symbol}</b> price broke ABOVE result-day High!\nCurrent: ₹{price:.2f} | Result-day High: ₹{entry['day_high']:.2f}{open_low_tag}{rs_tag}{ern_tag}"):
                record_alert(entry, "price_high", price)

        if price < entry["day_low"] and alert_allowed(entry, "price_low", price):
            if send_telegram_message(f"🔻 <b>{symbol}</b> price broke BELOW result-day Low!\nCurrent: ₹{price:.2f} | Result-day Low: ₹{entry['day_low']:.2f}{open_low_tag}{rs_tag}{ern_tag}"):
                record_alert(entry, "price_low", price)

        if rsi is not None and entry.get("baseline_rsi") is not None:
            if rsi > entry["baseline_rsi"] and alert_allowed(entry, "rsi_up"):
                if send_telegram_message(f"📈 <b>{symbol}</b> RSI crossed ABOVE result-day RSI!\nCurrent RSI: {rsi:.1f} | Base RSI: {entry['baseline_rsi']:.1f} | Price: ₹{price:.2f}{open_low_tag}{rs_tag}{ern_tag}"):
                    record_alert(entry, "rsi_up")

            if rsi < entry["baseline_rsi"] and alert_allowed(entry, "rsi_down"):
                if send_telegram_message(f"📉 <b>{symbol}</b> RSI crossed BELOW result-day RSI!\nCurrent RSI: {rsi:.1f} | Base RSI: {entry['baseline_rsi']:.1f} | Price: ₹{price:.2f}{open_low_tag}{rs_tag}{ern_tag}"):
                    record_alert(entry, "rsi_down")

    custom_alerts = {**fetch_custom_alerts_from_sheet(GOOGLE_SHEET_CSV_URL)}
    recent_news = fetch_recent_news_for_alerts()

    for unique_key, rules in custom_alerts.items():
        state_key = f"custom_alert_{unique_key}"
        if state_key not in state: state[state_key] = {"alerted": False, "last_alert": None}
        c_entry = state[state_key]
        
        clean_symbol = rules["original_symbol"]
        exchange = "BSE" if unique_key.startswith("BSE:") else "NSE"

        if rules["metric"] == "news":
            for news_item in recent_news:
                if (news_item["symbol"] == clean_symbol) or (clean_symbol in ("CIRCULAR", "ALL", "*")):
                    subj_lower = news_item["subject"].lower()
                    matched_kw = next((t for t in rules["targets"] if t in subj_lower), None)
                    if matched_kw and rules["condition"] == "contains":
                        news_fp = str(news_item["subject"])[:60]
                        # With >1 matching item per run, a single "last fingerprint" flip-flopped
                        # and re-sent the older item every run. Keep a short history instead.
                        seen_fps = c_entry.setdefault("seen_news_fingerprints", [])
                        if news_fp not in seen_fps and c_entry.get("last_news_fingerprint") != news_fp:
                            header_title = "🏛️ Exchange Circular" if news_item["symbol"] == "CIRCULAR" else f"📰 {clean_symbol} Catalyst Alert"
                            link_str = f"\n🔗 {news_item['link']}" if news_item.get("link") else ""
                            if send_telegram_message(f"<b>{header_title}</b>!\nMatched: <b>'{matched_kw}'</b>\n\n<i>{news_item['subject']}</i>{link_str}"):
                                c_entry["alerted"] = True
                                c_entry["last_alert"] = datetime.datetime.now().isoformat()
                                c_entry["last_news_fingerprint"] = news_fp
                                seen_fps.append(news_fp)
                                del seen_fps[:-200]
            continue

        c_metrics = get_live_metrics(fyers, clean_symbol, exchange)
        if not c_metrics: continue

        metric_type, cond, current_val = rules["metric"], rules["condition"], c_metrics.get(rules["metric"])
        if current_val is None: continue
        current_price = c_metrics.get("price")
        
        c_open, c_low = c_metrics.get("open_price"), c_metrics.get("low_price")
        custom_open_low_tag = ""
        now_ist = get_ist_now()
        if now_ist.hour > 9 or (now_ist.hour == 9 and now_ist.minute >= 45):
            if c_open and c_low and (c_low >= c_open * 0.999):
                custom_open_low_tag = "\n⚡ <b>OPEN = LOW:</b> Strong intraday bullish momentum!"
        
        if alert_allowed(c_entry, "custom", current_price):
            rs_tag = get_rs_and_sector_tag(clean_symbol, c_metrics.get("rsi"), momentum_state)
            ern_tag = get_earnings_tag(clean_symbol)
            
            for target_rule in rules["targets"]:
                target_val = c_metrics.get(target_rule) if isinstance(target_rule, str) else target_rule
                if target_val is None: continue
                if (cond == "below" and current_val < target_val) or (cond == "above" and current_val > target_val):
                    t_str = f"{target_rule.upper()} (₹{target_val:.2f})" if isinstance(target_rule, str) else (f"{target_val:+.2f}%" if "pct" in metric_type else f"{target_val:.1f}" if "rsi" in metric_type else f"₹{target_val:+.2f}" if "change" in metric_type else f"₹{target_val:.2f}")
                    v_str = f"{current_val:+.2f}%" if "pct" in metric_type else f"{current_val:.1f}" if "rsi" in metric_type else f"₹{current_val:+.2f}" if "change" in metric_type else f"₹{current_val:.2f}"
                    if send_telegram_message(f"🎯 <b>{clean_symbol}</b> Custom Alert!\n{metric_type.replace('_', ' ').title()} ({v_str}) has {'dropped BELOW' if cond == 'below' else 'crossed ABOVE'} {t_str}.\nCurrent Price: ₹{current_price:.2f}{custom_open_low_tag}{rs_tag}{ern_tag}"):
                        record_alert(c_entry, "custom", current_price)
                    break

    session = requests.Session()
    try:
        check_etf_inav_discount(session, state)
    except Exception:
        pass

    check_fno_three_day_breakouts(momentum_state, fyers)
    try:
        check_early_mover_breakouts(momentum_state, fyers)
    except Exception as e:
        log.exception("Early mover breakout check failed: %s", e)

    return state

# ----------------------------------------------------------------------
# MAIN ENTRY POINT
# ----------------------------------------------------------------------

def main():
    one_shot = "--once" in sys.argv
    log.info("Starting Nifty Breakout Notifier.%s", " (single-shot mode)" if one_shot else "")
    state = load_state()
    momentum_state = load_momentum_state()

    fyers_token = get_fyers_access_token()
    fyers = fyersModel.FyersModel(client_id=CLIENT_ID, token=fyers_token, log_path="/tmp") if fyers_token else None

    if one_shot:
        try:
            state = poll_once(state, momentum_state, fyers)
            STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e: 
            log.exception("Error during poll: %s", e)
        try:
            if not is_market_holiday(ist_today()):
                try:      # first, while Fyers' per-minute quote budget is unused (patch_github_gapup_fix.py)
                    momentum_state = check_gap_up_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Gap-up scanner failed: %s", e)
                momentum_state = run_daily_momentum_scan(momentum_state)
                momentum_state = send_morning_sector_rs_report(momentum_state)
                momentum_state = check_intraday_momentum_triggers(momentum_state, fyers)
                try:
                    momentum_state = check_ipo_base_breakouts(momentum_state, fyers)
                except Exception as e:
                    log.exception("IPO base breakout check failed: %s", e)
                try:
                    momentum_state = check_rsi_bounce_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("RSI bounce scanner failed: %s", e)
                try:      # SETUP 9 (patch_github_reversal.py)
                    momentum_state = check_reversal_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal scanner failed: %s", e)
                try:      # SETUP 9 intraday (patch_github_reversal_intraday.py)
                    momentum_state = check_reversal_intraday_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal intraday scanner failed: %s", e)
                try:      # SETUP 10 (patch_github_reversal_early.py)
                    momentum_state = check_reversal_early_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Early reversal scanner failed: %s", e)
                try:      # SETUP 11 (patch_github_tight_breakout.py)
                    momentum_state = check_tight_breakout_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Tight base breakout scanner failed: %s", e)
                try:      # SETUP 12 (patch_github_reversal_base.py)
                    momentum_state = check_reversal_base_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal base scanner failed: %s", e)
                check_nse_bse_arbitrage(momentum_state, state, fyers)
                MOMENTUM_STATE_FILE.write_text(json.dumps(momentum_state, indent=2))
            STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e: 
            log.exception("Error during momentum scan: %s", e)
        return

    while True:
        try:
            state = poll_once(state, momentum_state, fyers)
            STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e: 
            log.exception("Error during poll: %s", e)
        try:
            if not is_market_holiday(ist_today()):
                try:      # first, while Fyers' per-minute quote budget is unused (patch_github_gapup_fix.py)
                    momentum_state = check_gap_up_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Gap-up scanner failed: %s", e)
                momentum_state = run_daily_momentum_scan(momentum_state)
                momentum_state = send_morning_sector_rs_report(momentum_state)
                momentum_state = check_intraday_momentum_triggers(momentum_state, fyers)
                try:
                    momentum_state = check_ipo_base_breakouts(momentum_state, fyers)
                except Exception as e:
                    log.exception("IPO base breakout check failed: %s", e)
                try:
                    momentum_state = check_rsi_bounce_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("RSI bounce scanner failed: %s", e)
                try:      # SETUP 9 (patch_github_reversal.py)
                    momentum_state = check_reversal_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal scanner failed: %s", e)
                try:      # SETUP 9 intraday (patch_github_reversal_intraday.py)
                    momentum_state = check_reversal_intraday_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal intraday scanner failed: %s", e)
                try:      # SETUP 10 (patch_github_reversal_early.py)
                    momentum_state = check_reversal_early_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Early reversal scanner failed: %s", e)
                try:      # SETUP 11 (patch_github_tight_breakout.py)
                    momentum_state = check_tight_breakout_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Tight base breakout scanner failed: %s", e)
                try:      # SETUP 12 (patch_github_reversal_base.py)
                    momentum_state = check_reversal_base_scanner(momentum_state, fyers)
                except Exception as e:
                    log.exception("Reversal base scanner failed: %s", e)
                check_nse_bse_arbitrage(momentum_state, state, fyers)
                MOMENTUM_STATE_FILE.write_text(json.dumps(momentum_state, indent=2))
            STATE_FILE.write_text(json.dumps(state, indent=2))
        except Exception as e: 
            log.exception("Error during momentum scan: %s", e)
        
        time.sleep(POLL_INTERVAL_MINUTES * 60)

if __name__ == "__main__":
    main()
