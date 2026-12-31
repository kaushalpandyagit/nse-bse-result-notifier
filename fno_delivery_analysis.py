"""
Daily F&O, Delivery Data, and Ace Investor Analysis -> Telegram
================================================================

Runs ONCE per trading day, after market close (when NSE's daily
Bhavcopy and Bulk/Block deal files are finalized, typically by ~6:30 PM IST).
Includes automated Day-over-Day Delta, Percentage Directional Shift tracking,
and Daily/MTD Margin Flow (₹ Cr) tracking.
"""

import os
import io
import re
import sys
import json
import zipfile
import logging
import datetime
import time
from pathlib import Path

import requests
import pandas as pd

from email_notifier import send_email
try:      # chart link, S, forensic letter, A score beside a stock (patch_deals_tags.py)
    import result_tag as _rt
except Exception:
    _rt = None


def _deal_name(sym: str) -> str:
    """<b>SYM</b> as the chart link plus S / forensic / A score; the bare bold name if anything fails."""
    try:
        if _rt is not None:
            t = _rt.tag(sym, name_link=False)
            if t:
                return f'<b><a href="{_rt.LOCAL}{_rt.quote(sym)}">{_rt.html.escape(sym)}</a></b> {t}'
    except Exception:
        pass
    return f"<b>{sym}</b>"

try:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")
except ImportError:
    IST = None

SCRIPT_TAG = "🤖 [fno_delivery_analysis.py]"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "PUT_YOUR_CHAT_ID_HERE")

PARTICIPANT_STATE_FILE = Path(__file__).parent / "fno_participant_state.json"
FNO_STATE_FILE = Path(__file__).parent / "fno_alert_state.json"
MARGIN_TRENDS_FILE = Path(__file__).parent / "margin_trends_state.json"

# ----------------------------------------------------------------------
# ACE INVESTOR & INSTITUTIONAL WATCHLIST
# ----------------------------------------------------------------------
ACE_INVESTORS = [
    # Top Ace Individuals & Family Offices
    "ASHISH KACHOLIA", "RADHAKISHAN SHIVKISHAN DAMANI", "DOLLY KHANNA",
    "MUKUL MAHAVIR AGRAWAL", "ASHA MUKUL AGRAWAL", "SURESH KUMAR AGARWAL",
    "MANOJ AGARWAL", "MADHUSUDAN MURLIDHAR KELA", "MADHURI MADHUSUDAN KELA",
    "AKASH BHANSALI", "MANGAL BHANSHALI", "MEENU MANGAL BHANSHALI",
    "VALLABH ROOPCHAND BHANSHALI", "ASHISH DHAWAN", "AKHIL DHAWAN",
    "AJAY SHIVNARAIN UPADHYAYA", "NIKHIL KISHORCHANDRA VORA", "ARUN KUMAR MUKHERJEE",
    "ZAKI ABBAS NASSER", "DHEERAK KUMAR LOHIA", "AMAL PARIKH", "GOVINDLAL M. PARIKH",
    "SEETHA KUMARI", "MATHURBHAI SHIVARAM PATEL", "VISHWAS AMBALAL PATEL",
    "RAJASHEKAR S. IYER", "SUNIL GUL BIJLANI", "PANKAJ PRASOON",
    "RAHUL JAYANTILAL SHAH", "CHETAN JAYANTILAL SHAH", "RAMESH CHIMANLAL SHAH",
    "SHANKAR SHASHI SHARMA", "GIRISH GULATI", "MANOHAR DEVABHAKTUMI",
    "MUTHUKRISHNAN DHANDAPANI", "ARPANA SAMIRBHAI MACWAN", "MUTHU SUBRAMANIAN JAGADEESH",
    "MUTHU MANICKAM", "ADITYA K. HALWASIYA",
    "REKHA JHUNJHUNWALA", "RARE ENTERPRISES", "VIJAY KEDIA", "KEDIA SECURITIES",
    "NEMISH SHAH", "ANIL KUMAR GOEL", "RAMESH DAMANI", "PORINJU VELIYATH",
    
    # Top Indian Institutions (DIIs), MFs, & PMS
    "LIFE INSURANCE CORPORATION OF INDIA", "LIC OF INDIA", "SBI MUTUAL FUND", 
    "HDFC MUTUAL FUND", "ICICI PRUDENTIAL", "NIPPON INDIA", "KOTAK MUTUAL FUND", 
    "AXIS MUTUAL FUND", "ADITYA BIRLA SUN LIFE", "DSP MUTUAL FUND", 
    "TATA MUTUAL FUND", "CANARA ROBECO", "QUANT MUTUAL FUND", "SUNDARAM MUTUAL FUND", 
    "BANK OF INDIA", "ABAKKUS", "MALABAR INDIA", "AMANSA HOLDINGS", "INDIA EMERGING GIANTS",
    "ENAM INVESTMENT", "MOTILAL OSWAL", "AEQUITAS EQUITY", "SIXTH SENSE INDIA", 
    "AUTHUM INVESTMENT", "GIRIRAJ STOCK BROKING", "3P INDIA EQUITY", "HEM FINLEASE",
    "ARROW EMERGING OPPORTUNITIES", "SAGEONE", "BANDHAN SMALL CAP", "360 ONE",
    "ZERODHA BROKING", "AIRAN LIMITED", "MINARVA VENTURES", "VINEY EQUITY MARKET",
    "MINDPOOL TECHNOLOGIES", "OPALFORCE SOFTWARE",
    
    # Top Foreign Institutional Investors (FIIs) & Sovereign Funds
    "GOVERNMENT OF SINGAPORE", "MONETARY AUTHORITY OF SINGAPORE",
    "ABU DHABI INVESTMENT AUTHORITY", "ADIA", "NORGES BANK", "CARMIGNAC",
    "VANGUARD", "BLACKROCK", "ISHARES", "DIMENSIONAL FUND",
    "GOLDMAN SACHS", "MORGAN STANLEY", "NOMURA", "SOCIETE GENERALE", 
    "CITIGROUP", "BNP PARIBAS", "BOFA SECURITIES", "MERRILL LYNCH",
    "COPTHALL MAURITIUS", "ELARA INDIA"
]

DELIVERY_PCT_THRESHOLD = 60.0
DELIVERY_PRICE_MOVE_THRESHOLD = 2.0
OI_CHANGE_THRESHOLD = 5.0
TOP_N = 10

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("fno_analysis")


FNO_REPORT_FILE = Path(__file__).parent / "fno_report.json"      # every message of the day, for the laptop's H page (patch_github_fno_report.py)


def _save_report(text: str):
    try:
        now = datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)
        try:
            rep = json.loads(FNO_REPORT_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = {}
        days = rep.setdefault("days", {})
        days.setdefault(now.strftime("%Y-%m-%d"), []).append({"at": now.strftime("%H:%M"), "text": text})
        for d in sorted(days)[:-7]:
            days.pop(d, None)
        rep["updated"] = now.strftime("%Y-%m-%d %H:%M")
        FNO_REPORT_FILE.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:      # never let the report break the alerts
        log.warning("fno_report.json not written: %s", e)


def send_telegram_message(text: str) -> bool:
    _save_report(text)
    if "PUT_YOUR" in TELEGRAM_BOT_TOKEN or "PUT_YOUR" in TELEGRAM_CHAT_ID:
        log.error("Telegram not configured.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": f"{SCRIPT_TAG}\n{text}",
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        resp = requests.post(url, data=payload, timeout=15)
        if resp.status_code != 200:
            log.error("Telegram send failed [%s]: %s", resp.status_code, resp.text)
            return False
        return True
    except requests.RequestException as e:
        log.error("Telegram send exception: %s", e)
        return False

def strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)

class _NSESession:      # FNO_NSE_RETRY
    WAITS = (20, 60)

    def __init__(self):
        try:
            from curl_cffi import requests as cffi
            self.s, self.chrome = cffi.Session(impersonate="chrome"), True
        except ImportError:
            log.warning("curl_cffi not installed: using plain requests for NSE")
            self.s, self.chrome = requests.Session(), False
        self.gave_up = 0

    def get(self, url, **kw):
        if self.chrome and kw.get("headers"):      # keep the browser's own User-Agent
            kw["headers"] = {k: v for k, v in kw["headers"].items() if k.lower() != "user-agent"}
        waits = self.WAITS if self.gave_up < 3 else ()      # NSE not answering at all: stop waiting
        for wait in (*waits, None):
            try:
                resp = self.s.get(url, **kw)
                if resp.status_code in (200, 404):
                    if resp.status_code == 404:
                        log.warning("NSE HTTP 404 (no file): %s", url)
                    return resp
                log.warning("NSE HTTP %s: %s", resp.status_code, url)
            except Exception as e:
                resp = None
                log.warning("NSE request failed (%s): %s", type(e).__name__, url)
                if wait is None:
                    self.gave_up += 1
                    raise
            if wait is None:
                self.gave_up += 1
                return resp
            time.sleep(wait)


def get_session():
    session = _NSESession()
    try:
        session.get("https://www.nseindia.com", headers=HEADERS, timeout=15)
        time.sleep(2)
    except Exception as e:
        log.warning("Could not prime NSE session: %s", e)
    return session

def get_fno_strike_levels(symbol="NIFTY"):
    """Nearest-expiry option chain via NSE's v3 API.

    NSE retired /api/option-chain-indices (now a permanent 404). The current
    flow is: /api/option-chain-contract-info -> expiry list, then
    /api/option-chain-v3?type=Indices&symbol=..&expiry=DD-Mon-YYYY.
    """
    base = "https://www.nseindia.com"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": f"{base}/option-chain",
    }

    def get_json(session, url):
        last = None
        for attempt in range(3):
            try:
                r = session.get(url, headers=headers, timeout=15)
                last = r.status_code
                if r.status_code == 200 and r.text.strip().startswith("{"):
                    return r.json(), None
            except Exception as e:
                last = str(e)[:40]
            time.sleep(2 + attempt * 2)
        return None, last

    session = requests.Session()
    try:
        for warm in (base, f"{base}/option-chain"):
            try:
                session.get(warm, headers=headers, timeout=10)
            except Exception:
                pass
            time.sleep(1)

        info, err = get_json(session, f"{base}/api/option-chain-contract-info?symbol={symbol}")
        if not info or not info.get("expiryDates"):
            return {"error": f"NSE expiry list unavailable (status: {err})"}
        expiries = info["expiryDates"]
        active_expiry = expiries[0]

        chain, err = get_json(session, f"{base}/api/option-chain-v3?type=Indices&symbol={symbol}&expiry={active_expiry}")
        data = (chain or {}).get("records") or {}
        if not data.get("data"):
            return {"error": f"NSE option chain empty / blocked (status: {err})"}

        underlying_price = float(data.get("underlyingValue") or 0)
        rows = []
        for item in data["data"]:
            ce, pe = item.get("CE") or {}, item.get("PE") or {}
            rows.append({
                "strike": float(item["strikePrice"]),
                "ce_oi": ce.get("openInterest", 0) or 0, "ce_chg": ce.get("changeinOpenInterest", 0) or 0,
                "pe_oi": pe.get("openInterest", 0) or 0, "pe_chg": pe.get("changeinOpenInterest", 0) or 0,
            })
        df = pd.DataFrame(rows)
        if df.empty:
            return {"error": "Failed to parse strike rows."}

        # Deep ITM strikes carry stale OI and distort walls; look at +/-8% of spot.
        near = df[(df["strike"] >= underlying_price * 0.92) & (df["strike"] <= underlying_price * 1.08)] if underlying_price else df
        if near.empty:
            near = df
        # "Fresh" walls are about the next session -- only consider strikes within +/-3% of spot.
        close = near[(near["strike"] >= underlying_price * 0.97) & (near["strike"] <= underlying_price * 1.03)] if underlying_price else near
        if close.empty:
            close = near

        total_ce, total_pe = df["ce_oi"].sum(), df["pe_oi"].sum()
        pcr = round(total_pe / total_ce, 2) if total_ce else None

        # Max pain: strike where total option-writer payout is lowest.
        strikes = df["strike"].values
        pain = [((k - df["strike"]).clip(lower=0) * df["ce_oi"]).sum() + ((df["strike"] - k).clip(lower=0) * df["pe_oi"]).sum() for k in strikes]
        max_pain = float(strikes[int(pd.Series(pain).idxmin())])

        def fmt(x):
            return int(x) if float(x).is_integer() else x

        return {
            "Underlying": underlying_price,
            "Expiry": active_expiry,
            "Expiries": expiries,
            "Max_Call_Wall": fmt(near.loc[near["ce_oi"].idxmax()]["strike"]),
            "Day_Fresh_Call_Resistance": fmt(close.loc[close["ce_chg"].idxmax()]["strike"]),
            "Key_Put_Support": fmt(near.loc[near["pe_oi"].idxmax()]["strike"]),
            "Day_Fresh_Put_Add": fmt(close.loc[close["pe_chg"].idxmax()]["strike"]),
            "PCR": pcr,
            "Max_Pain": fmt(max_pain),
            "error": None,
        }
    except Exception as e:
        return {"error": f"Exception: {str(e)[:60]}"}

def fetch_bulk_block_deals(session) -> tuple:
    symbols = set()
    ace_deals = []
    
    for report in ("bulk", "block"):
        url = f"https://archives.nseindia.com/content/equities/{report}.csv"
        try:
            resp = session.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            df = pd.read_csv(io.StringIO(resp.text))
            df.columns = [str(c).strip().upper() for c in df.columns]
            
            sym_col = next((c for c in df.columns if "SYMBOL" in c), None)
            client_col = next((c for c in df.columns if "CLIENT" in c), None)
            type_col = next((c for c in df.columns if "BUY" in c or "SELL" in c or "BUY/SELL" in c), None)
            qty_col = next((c for c in df.columns if "QUANTITY" in c or "QTY" in c), None)
            price_col = next((c for c in df.columns if "PRICE" in c), None)
            
            if not (sym_col and client_col and type_col and qty_col and price_col):
                continue

            for _, row in df.iterrows():
                symbol = str(row[sym_col]).strip().upper()
                client_name = str(row[client_col]).strip().upper()
                deal_type = str(row[type_col]).strip().upper()
                
                try:
                    qty = float(row[qty_col])
                    price = float(row[price_col])
                except (ValueError, TypeError):
                    continue
                
                symbols.add(symbol)
                
                for ace in ACE_INVESTORS:
                    if ace in client_name:
                        ace_deals.append({
                            "symbol": symbol,
                            "client": client_name,
                            "type": "BUY" if "BUY" in deal_type else "SELL",
                            "qty": qty,
                            "price": price,
                            "deal_type": report.title()
                        })
                        break
                        
        except Exception as e:
            log.warning("Could not fetch %s deals: %s", report, e)
            
    return symbols, ace_deals


def fetch_delivery_data(session, date: datetime.date) -> pd.DataFrame | None:
    url = f"https://archives.nseindia.com/products/content/sec_bhavdata_full_{date.strftime('%d%m%Y')}.csv"
    try:
        resp = session.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text))
        df.columns = [c.strip() for c in df.columns]
        return df
    except Exception as e:
        log.error("Delivery data fetch failed for %s: %s", date, e)
        return None

EARLY_MOVE_MIN = 2.0
EARLY_MOVE_MAX = 2.5

def analyze_delivery(df: pd.DataFrame) -> dict:
    all_signals = []
    try:
        df = df[df["SERIES"].str.strip() == "EQ"]
        for _, row in df.iterrows():
            try:
                symbol = str(row["SYMBOL"]).strip()
                close = float(row["CLOSE_PRICE"])
                prev_close = float(row["PREV_CLOSE"])
                deliv_pct = float(row["DELIV_PER"])
                volume = float(row["TTL_TRD_QNTY"])
                high = float(row["HIGH_PRICE"]) if "HIGH_PRICE" in df.columns else close
                low = float(row["LOW_PRICE"]) if "LOW_PRICE" in df.columns else close
                if prev_close == 0: continue
                price_change_pct = ((close - prev_close) / prev_close) * 100
                if deliv_pct >= DELIVERY_PCT_THRESHOLD and abs(price_change_pct) >= EARLY_MOVE_MIN:
                    all_signals.append((symbol, price_change_pct, deliv_pct, volume, high, low, close))
            except (ValueError, KeyError):
                continue
    except Exception as e:
        log.error("Delivery analysis failed: %s", e)

    early_movers = [s for s in all_signals if EARLY_MOVE_MIN <= abs(s[1]) <= EARLY_MOVE_MAX]
    early_movers.sort(key=lambda x: abs(x[1]), reverse=True)
    return {"early_movers": early_movers[:TOP_N]}


VOLUME_HISTORY_FILE = Path(__file__).parent / "volume_history.json"
VOLUME_HISTORY_DAYS = 20  
UNUSUAL_VOLUME_RATIO = 2.5  
UNUSUAL_VOLUME_PRICE_CAP = 1.5  
MIN_HISTORY_DAYS = 5  

def load_volume_history() -> dict:
    if VOLUME_HISTORY_FILE.exists():
        try: return json.loads(VOLUME_HISTORY_FILE.read_text())
        except Exception: pass
    return {}

def save_volume_history(history: dict):
    VOLUME_HISTORY_FILE.write_text(json.dumps(history))

ETF_LIST_CACHE_FILE = Path(__file__).parent / "etf_symbols.json"
ETF_LIST_URL = "https://archives.nseindia.com/content/equities/eq_etfseclist.csv"

def get_etf_symbols(session) -> set:
    if ETF_LIST_CACHE_FILE.exists():
        try:
            cached = json.loads(ETF_LIST_CACHE_FILE.read_text())
            fetched_at = datetime.datetime.fromisoformat(cached["fetched_at"])
            if (datetime.datetime.now() - fetched_at).days < 7:
                return set(cached["symbols"])
        except Exception: pass 
    try:
        resp = session.get(ETF_LIST_URL, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text))
        df.columns = [c.strip() for c in df.columns]
        symbol_col = next((c for c in df.columns if "Symbol" in c), df.columns[0])
        symbols = {str(s).strip().upper() for s in df[symbol_col] if str(s).strip()}
        ETF_LIST_CACHE_FILE.write_text(json.dumps({
            "fetched_at": datetime.datetime.now().isoformat(),
            "symbols": sorted(symbols),
        }))
        return symbols
    except Exception:
        return set()

def analyze_unusual_volume(df: pd.DataFrame, session, date: datetime.date, bulk_block_symbols: set) -> list:
    history = load_volume_history()
    etfs = get_etf_symbols(session)
    results = []

    try:
        df = df[df["SERIES"].str.strip() == "EQ"]
        today_str = date.isoformat()
        for _, row in df.iterrows():
            try:
                symbol = str(row["SYMBOL"]).strip()
                close = float(row["CLOSE_PRICE"])
                prev_close = float(row["PREV_CLOSE"])
                volume = float(row["TTL_TRD_QNTY"])
                high = float(row["HIGH_PRICE"]) if "HIGH_PRICE" in df.columns else close
                low = float(row["LOW_PRICE"]) if "LOW_PRICE" in df.columns else close
                if prev_close == 0: continue
                price_change_pct = ((close - prev_close) / prev_close) * 100

                sym_hist = history.get(symbol, {})
                past_volumes = [v for d, v in sym_hist.items() if d != today_str]

                sym_hist[today_str] = volume
                if len(sym_hist) > VOLUME_HISTORY_DAYS:
                    oldest = sorted(sym_hist.keys())[0]
                    del sym_hist[oldest]
                history[symbol] = sym_hist

                if len(past_volumes) < MIN_HISTORY_DAYS: continue
                if symbol in bulk_block_symbols: continue
                if symbol in etfs: continue

                avg_volume = sum(past_volumes) / len(past_volumes)
                if avg_volume <= 0: continue
                volume_ratio = volume / avg_volume

                if volume_ratio >= UNUSUAL_VOLUME_RATIO and abs(price_change_pct) <= UNUSUAL_VOLUME_PRICE_CAP:
                    results.append({
                        "symbol": symbol,
                        "price_change_pct": price_change_pct,
                        "volume_ratio": volume_ratio,
                        "high": high,
                        "low": low
                    })
            except (ValueError, KeyError):
                continue
    except Exception as e:
        log.error("Unusual volume analysis failed: %s", e)

    save_volume_history(history)
    results.sort(key=lambda x: x["volume_ratio"], reverse=True)
    return results[:TOP_N]

def save_fno_alert_state(unusual_list, date_obj):
    state = {}
    if FNO_STATE_FILE.exists():
        try:
            state = json.loads(FNO_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
            
    today_str = date_obj.isoformat()
    updated = False
    for item in unusual_list:
        sym = item["symbol"]
        if sym not in state or state[sym].get("trigger_date") != today_str:
            state[sym] = {
                "trigger_date": today_str,
                "ref_high": item["high"],
                "ref_low": item["low"],
                "status": "Active"
            }
            updated = True
            
    if updated or not FNO_STATE_FILE.exists():
        try:
            FNO_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
            log.info("F&O Unusual Volume alert state saved/updated successfully.")
        except Exception as e:
            log.error("Failed to save F&O alert state: %s", e)


EARLY_MOVERS_STATE_FILE = Path(__file__).parent / "early_movers_state.json"
EARLY_MOVERS_SAVE_AFTER_HOUR_IST = 18   # any evening run from 6 PM: NSE's delivery file is complete once published
                                        # (was 20; since 16 Nov 2026 the job runs once, at ~7:31 PM, so nothing was saved)
EARLY_MOVERS_KEEP_DAYS = 20

def save_early_movers_state(early_movers, date_obj):
    """Hand the day's High-Delivery Early Movers to price_rsi_breakout.py, which alerts
    when price breaks the signal day's high or low during the next sessions."""
    now_ist = datetime.datetime.now(IST) if IST else datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)
    if "--date" not in sys.argv and now_ist.hour < EARLY_MOVERS_SAVE_AFTER_HOUR_IST:
        log.info("Early movers not saved: run at %s IST, waiting for the >= %d:00 run.",
                 now_ist.strftime("%H:%M"), EARLY_MOVERS_SAVE_AFTER_HOUR_IST)
        return
    state = {}
    if EARLY_MOVERS_STATE_FILE.exists():
        try:
            state = json.loads(EARLY_MOVERS_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    today_str = date_obj.isoformat()
    for symbol, chg, deliv, _vol, high, low, close in early_movers:
        if state.get(symbol, {}).get("trigger_date") == today_str:
            continue
        state[symbol] = {
            "trigger_date": today_str,
            "ref_high": high, "ref_low": low, "ref_close": close,
            "price_change_pct": round(chg, 2), "deliv_pct": round(deliv, 1),
            "direction": "up" if chg > 0 else "down",
            "status": "Active",
        }
    cutoff = (date_obj - datetime.timedelta(days=EARLY_MOVERS_KEEP_DAYS)).isoformat()
    state = {k: v for k, v in state.items() if v.get("trigger_date", "") >= cutoff}
    try:
        EARLY_MOVERS_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        log.info("Early movers state saved (%d tracked).", len(state))
    except Exception as e:
        log.error("Failed to save early movers state: %s", e)


def fetch_fo_bhavcopy(session, date: datetime.date) -> pd.DataFrame | None:
    date_str = date.strftime("%Y%m%d")
    url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{date_str}_F_0000.csv.zip"
    try:
        resp = session.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            csv_name = z.namelist()[0]
            with z.open(csv_name) as f:
                df = pd.read_csv(f)
        df.columns = [c.strip() for c in df.columns]
        return df
    except Exception as e:
        log.error("F&O Bhavcopy fetch failed for %s: %s", date, e)
        return None

def analyze_long_short_buildup(df: pd.DataFrame) -> dict:
    categories = {"Long Buildup": [], "Short Buildup": [], "Short Covering": [], "Long Unwinding": []}
    try:
        fut = df[df["FinInstrmTp"].str.strip() == "STF"].copy()
        fut["XpryDt"] = pd.to_datetime(fut["XpryDt"], errors="coerce")
        all_oi = fut.groupby("TckrSymb")[["OpnIntrst", "ChngInOpnIntrst"]].sum()      # every expiry: a roll to the next month is not covering
        fut = fut.sort_values("XpryDt").groupby("TckrSymb").first()
        fut[["OpnIntrst", "ChngInOpnIntrst"]] = all_oi
        fut = fut.reset_index()

        for _, row in fut.iterrows():
            try:
                symbol = str(row["TckrSymb"]).strip()
                close = float(row["ClsPric"])
                prev_close = float(row["PrvsClsgPric"])
                oi = float(row["OpnIntrst"])
                chg_oi = float(row["ChngInOpnIntrst"])
                if prev_close == 0 or (oi - chg_oi) == 0: continue
                price_chg_pct = ((close - prev_close) / prev_close) * 100
                oi_chg_pct = (chg_oi / (oi - chg_oi)) * 100

                if abs(oi_chg_pct) < OI_CHANGE_THRESHOLD: continue

                if price_chg_pct > 0 and oi_chg_pct > 0:
                    categories["Long Buildup"].append((symbol, price_chg_pct, oi_chg_pct))
                elif price_chg_pct < 0 and oi_chg_pct > 0:
                    categories["Short Buildup"].append((symbol, price_chg_pct, oi_chg_pct))
                elif price_chg_pct > 0 and oi_chg_pct < 0:
                    categories["Short Covering"].append((symbol, price_chg_pct, oi_chg_pct))
                elif price_chg_pct < 0 and oi_chg_pct < 0:
                    categories["Long Unwinding"].append((symbol, price_chg_pct, oi_chg_pct))
            except (ValueError, KeyError, TypeError):
                continue
    except Exception: pass

    for cat in categories:
        categories[cat].sort(key=lambda x: abs(x[2]), reverse=True)
        categories[cat] = categories[cat][:TOP_N]

    return categories

def _flow_cr(df: pd.DataFrame) -> pd.Series:
    """FNO_REPORT_FIXES: per stock, change in futures OI (all expiries) x close, Rs crore."""
    fut = df[df["FinInstrmTp"].str.strip() == "STF"].copy()
    chg = pd.to_numeric(fut["ChngInOpnIntrst"], errors="coerce").fillna(0)
    px = pd.to_numeric(fut["ClsPric"], errors="coerce").fillna(0)
    return (chg * px / 10000000.0).groupby(fut["TckrSymb"]).sum()


def _month_flows(session, date: datetime.date, added: float, closed: float) -> tuple:
    """(added, closed, trading days counted, weekdays that could not be read) from the 1st to `date`.
    margin_trends_state.json: {"2026-12": {"days": {"2026-12-01": [added, closed], "2026-12-25": null (no file: holiday)}}}"""
    state = {}
    try:
        state = json.loads(MARGIN_TRENDS_FILE.read_text())
    except (OSError, ValueError):
        pass
    key = date.strftime("%Y-%m")
    if not isinstance(state.get(key), dict) or "days" not in state[key]:
        state[key] = {"days": {}}
    days = state[key]["days"]
    days[date.isoformat()] = [round(float(added), 2), round(float(closed), 2)]
    missing, fails, d = [], 0, date.replace(day=1)
    while d < date:
        iso = d.isoformat()
        if d.weekday() < 5 and iso not in days:
            old = fetch_fo_bhavcopy(session, d) if fails < 3 else None      # 3 failures in a row: NSE is not answering, try next run
            if old is not None:
                f = _flow_cr(old)
                days[iso], fails = [round(float(f[f > 0].sum()), 2), round(float(-f[f < 0].sum()), 2)], 0
                time.sleep(1)
            else:
                fails += 1
                missing.append(iso)
        d += datetime.timedelta(days=1)
    if fails < 3:      # NSE answered for the other days: a day without a file for 4+ days is a holiday, do not ask again
        for iso in list(missing):
            if (date - datetime.date.fromisoformat(iso)).days >= 4:
                days[iso] = None
                missing.remove(iso)
    for old_key in sorted(state)[:-3]:
        state.pop(old_key)
    try:
        MARGIN_TRENDS_FILE.write_text(json.dumps(state, indent=1))
    except OSError as e:
        log.warning("margin_trends_state.json not written: %s", e)
    got = [v for k, v in days.items() if v and k <= date.isoformat()]
    return sum(v[0] for v in got), sum(v[1] for v in got), len(got), len(missing)


def analyze_position_flows(df: pd.DataFrame, date: datetime.date, session=None) -> str:
    """Calculates the ₹ Crore value of F&O position closures vs additions daily & month-to-date."""
    try:
        fut = df[df["FinInstrmTp"].str.strip() == "STF"].copy()
        if fut.empty: return ""
        
        fut["ChngInOpnIntrst"] = pd.to_numeric(fut["ChngInOpnIntrst"], errors="coerce").fillna(0)
        fut["ClsPric"] = pd.to_numeric(fut["ClsPric"], errors="coerce").fillna(0)
        
        fut["Flow_Cr"] = (fut["ChngInOpnIntrst"] * fut["ClsPric"]) / 10000000.0
        
        stock_flows = fut.groupby("TckrSymb")["Flow_Cr"].sum()
        
        added_flows = stock_flows[stock_flows > 0]
        closed_flows = stock_flows[stock_flows < 0]
        
        today_added_cr = added_flows.sum()
        today_closed_cr = abs(closed_flows.sum())
        today_net = today_added_cr - today_closed_cr
        
        added_count = len(added_flows)
        closed_count = len(closed_flows)
        
        mtd_added, mtd_closed, mtd_days, mtd_missing = _month_flows(session, date, today_added_cr, today_closed_cr)
        mtd_net = mtd_added - mtd_closed
        
        month_name = date.strftime("%B")
        
        lines = [
            "🏦 <b>Margin & Position Flow Trends (₹ Cr)</b>",
            "<i>Total value of positions added vs paid down/closed</i>\n",
            f"<b>Today's Flow ({date.strftime('%d %b')}):</b>",
            f"🟢 <b>Added:</b> ₹{today_added_cr:,.1f} Cr ({added_count} stocks borrowed into)",
            f"🔴 <b>Paid Down:</b> ₹{today_closed_cr:,.1f} Cr ({closed_count} stocks paid down)",
            f"📊 <b>Net Daily:</b> ₹{today_net:,.1f} Cr\n",
            f"<b>Month-to-Date ({month_name}, {mtd_days} trading days" + (f", {mtd_missing} not read" if mtd_missing else "") + "):</b>",
            f"🟢 <b>MTD Added:</b> ₹{mtd_added:,.1f} Cr",
            f"🔴 <b>MTD Closed:</b> ₹{mtd_closed:,.1f} Cr",
            f"📊 <b>Total Owed (Net MTD):</b> ₹{mtd_net:,.1f} Cr\n",
            f"📝 <i>In {month_name} alone, ₹{mtd_closed:,.0f} crore worth of positions have been closed so far, compared with ₹{mtd_added:,.0f} crore added. On a daily basis, today saw a net {'addition' if today_net > 0 else 'closure'} of ₹{abs(today_net):,.0f} crore.</i>"
        ]
        return "\n".join(lines)
        
    except Exception as e:
        log.error("Position flows analysis failed: %s", e)
        return ""

def analyze_pcr(df: pd.DataFrame) -> tuple:
    per_stock_pcr = []
    try:
        opts = df[df["FinInstrmTp"].str.strip() == "STO"].copy()
        grouped = opts.groupby(["TckrSymb", "OptnTp"])["OpnIntrst"].sum().unstack(fill_value=0)
        total_ce = grouped["CE"].sum() if "CE" in grouped else 0
        total_pe = grouped["PE"].sum() if "PE" in grouped else 0
        overall_pcr = round(total_pe / total_ce, 2) if total_ce else None

        for symbol, row in grouped.iterrows():
            ce = row.get("CE", 0)
            pe = row.get("PE", 0)
            if ce > 0:
                per_stock_pcr.append((symbol, round(pe / ce, 2)))
    except Exception:
        return None, []
    return overall_pcr, per_stock_pcr


def fetch_participant_oi(session, date: datetime.date) -> pd.DataFrame | None:
    date_str = date.strftime("%d%m%Y")
    
    urls = [
        f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{date_str}.csv",
        f"https://archives.nseindia.com/content/nsccl/fao_participant_oi_{date_str}.csv"
    ]
    
    for url in urls:
        try:
            resp = session.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200 and "<html" not in resp.text.lower():
                lines = resp.text.splitlines()
                
                header_idx = 0
                for i, line in enumerate(lines):
                    if "Client Type" in line or "ClientType" in line or "client type" in line.lower():
                        header_idx = i
                        break
                        
                csv_data = "\n".join(lines[header_idx:])
                df = pd.read_csv(io.StringIO(csv_data))
                df.columns = [str(c).strip() for c in df.columns]
                return df
        except Exception as e:
            log.warning("Participant OI fetch failed for %s: %s", url, e)
            
    return None

def get_nifty_trend_pct(session, date: datetime.date, sessions: int = 5):
    """% change of Nifty 50 over the last `sessions` trading days, from NSE's daily index file."""
    closes = {}
    d = date
    for _ in range(sessions * 2 + 6):
        if len(closes) > sessions:
            break
        if d.weekday() < 5:
            try:
                r = session.get(f"https://archives.nseindia.com/content/indices/ind_close_all_{d.strftime('%d%m%Y')}.csv",
                                headers=HEADERS, timeout=15)
                if r.status_code == 200 and "<html" not in r.text[:500].lower():
                    idf = pd.read_csv(io.StringIO(r.text))
                    row = idf[idf["Index Name"].astype(str).str.strip().str.upper() == "NIFTY 50"]
                    if not row.empty:
                        closes[str(row["Index Date"].iloc[0]).strip()] = float(row["Closing Index Value"].iloc[0])
            except Exception as e:
                log.warning("Nifty close fetch failed for %s: %s", d, e)
        d -= datetime.timedelta(days=1)
    if len(closes) <= sessions:
        return None
    ordered = [closes[k] for k in sorted(closes, key=lambda x: datetime.datetime.strptime(x, "%d-%m-%Y"))]
    return (ordered[-1] / ordered[-1 - sessions] - 1) * 100

def analyze_participant_oi(df: pd.DataFrame, date: datetime.date, session) -> str:
    if df is None or df.empty:
        return ""
    
    data = {}
    c_col = next((c for c in df.columns if "client" in c.lower()), None)
    if not c_col:
        return ""

    for _, row in df.iterrows():
        client_type = str(row[c_col]).strip().upper()
        if client_type == "FII": key = "FII"
        elif client_type == "PRO": key = "Pro"
        elif client_type == "CLIENT": key = "Client"
        else: continue
        
        try:
            def get_val(keywords):
                col = next((c for c in df.columns if all(k.lower() in c.lower() for k in keywords)), None)
                return int(row[col]) if col and pd.notna(row[col]) else 0

            data[key] = {
                "idx_fut_long": get_val(["future", "index", "long"]),
                "idx_fut_short": get_val(["future", "index", "short"]),
                "idx_call_long": get_val(["option", "index", "call", "long"]),
                "idx_call_short": get_val(["option", "index", "call", "short"]),
                "idx_put_long": get_val(["option", "index", "put", "long"]),
                "idx_put_short": get_val(["option", "index", "put", "short"]),
            }
        except Exception:
            continue

    if not data:
        return ""

    smart_money = {
        k: data.get("FII", {}).get(k, 0) + data.get("Pro", {}).get(k, 0)
        for k in ["idx_fut_long", "idx_fut_short", "idx_call_long", "idx_call_short", "idx_put_long", "idx_put_short"]
    }
    retail = data.get("Client", {})

    def calc_net(d):
        return {
            "net_fut": d.get("idx_fut_long", 0) - d.get("idx_fut_short", 0),
            "net_call": d.get("idx_call_long", 0) - d.get("idx_call_short", 0),
            "net_put": d.get("idx_put_long", 0) - d.get("idx_put_short", 0),
        }
    
    smart_net = calc_net(smart_money)
    retail_net = calc_net(retail)

    # State keeps one snapshot per trading date. The 1-day change is always
    # measured against the latest snapshot from an EARLIER date, so re-running
    # the report several times on the same evening no longer yields +0.
    history = {}
    if PARTICIPANT_STATE_FILE.exists():
        try:
            raw = json.loads(PARTICIPANT_STATE_FILE.read_text())
            if "history" in raw:
                history = raw["history"]
            elif "date" in raw and "smart_net" in raw:  # legacy single-snapshot format
                history = {raw["date"]: {"smart_net": raw["smart_net"], "retail_net": raw["retail_net"]}}
        except Exception:
            pass

    today_key = date.isoformat()
    earlier = sorted(d for d in history if d < today_key)
    prev_date = earlier[-1] if earlier else None
    smart_delta = retail_delta = None
    if prev_date:
        prev = history[prev_date]
        smart_delta = {k: smart_net[k] - prev["smart_net"].get(k, 0) for k in smart_net}
        retail_delta = {k: retail_net[k] - prev["retail_net"].get(k, 0) for k in retail_net}

    fii = data.get("FII", {})
    fii_fl, fii_fs = fii.get("idx_fut_long", 0), fii.get("idx_fut_short", 0)
    fii_long_pct = 100.0 * fii_fl / (fii_fl + fii_fs) if (fii_fl + fii_fs) else None
    fii_net_fut = fii_fl - fii_fs
    prev_snap = history.get(prev_date, {}) if prev_date else {}
    prev_fii_long_pct = prev_snap.get("fii_long_pct")
    prev_fii_net_fut = prev_snap.get("fii_net_fut")

    history[today_key] = {"smart_net": smart_net, "retail_net": retail_net,
                          "fii_long_pct": fii_long_pct, "fii_net_fut": fii_net_fut}
    history = {d: history[d] for d in sorted(history)[-10:]}
    try:
        PARTICIPANT_STATE_FILE.write_text(json.dumps({"history": history}, indent=1))
    except Exception as e:
        log.warning("Could not persist participant state: %s", e)

    # NOTE: the old verdict scored LEVELS (net fut + net call - net put). FII/Pro carry
    # ~300k long index puts as hedges on their cash books and retail is a structural put
    # seller, so that score sat near -450k every day and printed "Highly Bearish" on 100%
    # of 111 sessions (Jun-Nov 2026) while Nifty rose 6.6% (next-day hit rate 50.9%).
    # Participant OI has no reliable next-day edge on its own; the best simple read found
    # was agreement of >=2 of: Nifty 5-day trend, FII futures long% change, FII futures
    # flow (54.5% next-day hit, 33/110 signal days). Report it as a low-conviction bias.
    nifty_trend = get_nifty_trend_pct(session, date)
    d_long = (fii_long_pct - prev_fii_long_pct) if (fii_long_pct is not None and prev_fii_long_pct is not None) else None
    fii_flow = (fii_net_fut - prev_fii_net_fut) if prev_fii_net_fut is not None else None
    votes = []
    if nifty_trend is not None and nifty_trend != 0:
        votes.append(1 if nifty_trend > 0 else -1)
    if d_long is not None and abs(d_long) > 1.0:
        votes.append(1 if d_long > 0 else -1)
    if fii_flow is not None and abs(fii_flow) > 10000:
        votes.append(1 if fii_flow > 0 else -1)
    vote = sum(votes)
    if vote >= 2:
        prediction = "Bullish lean 🟢 (trend + FII futures flow agree)"
    elif vote <= -2:
        prediction = "Bearish lean 🔻 (trend + FII futures flow agree)"
    else:
        prediction = "No clear bias ⚖️ (signals disagree)"
    prediction += "\n<i>Low conviction: this read was right ~55% of days in a 111-session backtest.</i>"

    ctx = []
    if fii_long_pct is not None:
        if fii_long_pct < 12: lvl = "extreme short (historically fuel for short-covering rallies)"
        elif fii_long_pct < 25: lvl = "net short"
        elif fii_long_pct < 45: lvl = "mildly short"
        elif fii_long_pct < 60: lvl = "balanced / long"
        else: lvl = "heavily long (crowded)"
        chg = f", {d_long:+.1f} pp vs prev day" if d_long is not None else ""
        ctx.append(f" • FII index futures: <b>{fii_long_pct:.1f}% long</b>{chg} — {lvl}")
    if fii_flow is not None:
        fdesc = ("fresh longs / short covering" if fii_flow > 0 else "fresh shorts / long unwinding") if abs(fii_flow) > 10000 else "little change"
        ctx.append(f" • FII futures flow today: {fii_flow:+,} contracts ({fdesc})")
    if nifty_trend is not None:
        ctx.append(f" • Nifty 5-session trend: {nifty_trend:+.2f}%")
    ctx.append(" • <i>FII/Pro long puts are mostly hedges on cash holdings — not read as bearish bets.</i>")

    delta_commentary = []
    if smart_delta:
        if smart_delta["net_fut"] < -5000:
            delta_commentary.append("• <b>Smart Money added FRESH Short Futures</b>: Institutional pressure remains active.")
        elif smart_delta["net_fut"] > 5000:
            delta_commentary.append("• <b>Smart Money COVERED Short Futures</b>: Short-covering momentum detected.")
        else:
            delta_commentary.append("• <b>Smart Money Futures flat</b>: Core positional futures stance unchanged.")

        if smart_delta["net_call"] < -20000:
            delta_commentary.append("• <b>Aggressive Call Writing Added</b>: Upper levels are heavily capped.")
        elif smart_delta["net_call"] > 20000:
            delta_commentary.append("• <b>Call Shorts Reduced / Closed</b>: Overhead resistance loosened (often contract expiry effect).")

        if smart_delta["net_put"] > 10000:
            delta_commentary.append("• <b>Smart Money added LONG Puts</b>: Accumulating downside payoff inventory.")
        elif smart_delta["net_put"] < -10000:
            delta_commentary.append("• <b>Smart Money BOOKED Put Profits</b>: Downside hedges trimmed.")

    oc_levels = get_fno_strike_levels("NIFTY")

    next_day = date + datetime.timedelta(days=1)
    while next_day.weekday() >= 5:
        next_day += datetime.timedelta(days=1)

    # Prefer NSE's actual expiry calendar (handles holiday-shifted expiries);
    # fall back to the Tuesday rule if the option chain could not be fetched.
    nse_expiries = []
    for e in (oc_levels or {}).get("Expiries") or []:
        try:
            nse_expiries.append(datetime.datetime.strptime(e, "%d-%b-%Y").date())
        except Exception:
            pass
    if nse_expiries:
        is_tuesday = next_day in nse_expiries
        later_same_month = [e for e in nse_expiries if e > next_day and e.month == next_day.month]
        is_last_tuesday = is_tuesday and not later_same_month
    else:
        is_tuesday = (next_day.weekday() == 1)
        is_last_tuesday = is_tuesday and (next_day + datetime.timedelta(days=7)).month != next_day.month

    expiry_pred = ""
    idx_name = ""
    
    if is_tuesday:
        idx_name = "Nifty (Weekly) + BankNifty/FinNifty (Monthly)" if is_last_tuesday else "Nifty (Weekly)"
        
        short_calls = smart_money["idx_call_short"]
        short_puts = smart_money["idx_put_short"]
        long_calls = smart_money["idx_call_long"]
        long_puts = smart_money["idx_put_long"]
        
        net_written_calls = short_calls - long_calls
        net_written_puts = short_puts - long_puts
        
        if net_written_calls > 50000 and net_written_puts > 50000:
            ratio = net_written_calls / net_written_puts if net_written_puts else 1
            if 0.6 <= ratio <= 1.4:
                expiry_pred = "🧲 <b>Sideways / Theta Decay Expected</b> (Smart money is heavily writing BOTH Calls and Puts)."
            elif ratio > 1.4:
                expiry_pred = "📉 <b>Trending Down / Capped Upside Expected</b> (Smart money is aggressively writing Calls)."
            else:
                expiry_pred = "📈 <b>Trending Up / Supported Downside Expected</b> (Smart money is aggressively writing Puts)."
        elif net_written_calls > 50000:
            expiry_pred = "📉 <b>Trending Down / Capped Upside Expected</b> (Smart money is aggressively writing Calls)."
        elif net_written_puts > 50000:
            expiry_pred = "📈 <b>Trending Up / Supported Downside Expected</b> (Smart money is aggressively writing Puts)."
        else:
            expiry_pred = "⚖ No extreme option writing detected by Smart Money."

    def format_oi_line(label, net, delta_dict, key):
        if net <= -200000: net_desc = "Heavily Short"
        elif net <= -50000: net_desc = "Net Short"
        elif net >= 200000: net_desc = "Heavily Long"
        elif net >= 50000: net_desc = "Net Long"
        else: net_desc = "Neutral / Flat"
        if not delta_dict:
            return f" • <b>{label}:</b> {net:,} (<i>{net_desc}</i>) | <i>1-day change n/a (no prior day saved)</i>"
        delta = delta_dict[key]
        if delta == 0:
            return f" • <b>{label}:</b> {net:,} (<i>{net_desc}</i>) | +0 (<i>No change</i>)"

        abs_change = abs(delta)
        if abs_change >= 100000: intensity = "Aggressive"
        elif abs_change >= 40000: intensity = "Heavy"
        elif abs_change >= 15000: intensity = "Moderate"
        else: intensity = "Mild"
        
        if net < 0:
            flow_desc = f"{intensity} short-covering" if delta > 0 else f"{intensity} fresh shorts"
        else:
            flow_desc = f"{intensity} fresh longs" if delta > 0 else f"{intensity} profit booking / unwind"
            
        return f" • <b>{label}:</b> {net:,} (<i>{net_desc}</i>) | {delta:+,} (<i>{flow_desc}</i>)"

    lines = [
        "🧠 <b>SMART vs DUMB MONEY (Derivatives)</b>",
        f"<i>Net Contract Positions (FII + PRO vs Retail) | {date.strftime('%d %b')}"
        + (f" vs {datetime.date.fromisoformat(prev_date).strftime('%d %b')}" if prev_date else "") + "</i>\n",
        "🏛️ <b>Smart Money (FII + PRO):</b>",
        format_oi_line("Index Futures", smart_net['net_fut'], smart_delta, "net_fut"),
        format_oi_line("Index Calls", smart_net['net_call'], smart_delta, "net_call"),
        format_oi_line("Index Puts", smart_net['net_put'], smart_delta, "net_put"),
        "\n🛍️ <b>Retail (CLIENT):</b>",
        format_oi_line("Index Futures", retail_net['net_fut'], retail_delta, "net_fut"),
        format_oi_line("Index Calls", retail_net['net_call'], retail_delta, "net_call"),
        format_oi_line("Index Puts", retail_net['net_put'], retail_delta, "net_put"),
        "\n"
    ]

    if delta_commentary:
        lines.append("📊 <b>DAY-OVER-DAY SHIFT ANALYSIS:</b>")
        lines.extend(delta_commentary)
        lines.append("")

    lines.append(f"🔮 <b>NEXT TRADING DAY BIAS:</b>\n{prediction}\n" + "\n".join(ctx) + "\n")
    
    if expiry_pred:
        lines.append(f"📅 <b>TOMORROW'S EXPIRY ({idx_name}):</b>\n{expiry_pred}\n")
        
    lines.append(f"🎯 <b>Live Option Chain Strike Mapping (NIFTY):</b>")
    
    if oc_levels and not oc_levels.get("error"):
        lines.append(f"<i>Underlying: {oc_levels['Underlying']:,} | Expiry: {oc_levels['Expiry']}</i>")
        lines.append(f"• <b>Immediate Ceiling (Fresh CE Wall):</b> {oc_levels['Day_Fresh_Call_Resistance']:,}")
        lines.append(f"• <b>Macro Resistance (Max CE OI):</b> {oc_levels['Max_Call_Wall']:,}")
        lines.append(f"• <b>Immediate Floor (Fresh PE Wall):</b> {oc_levels['Day_Fresh_Put_Add']:,}")
        lines.append(f"• <b>Macro Support (Max PE OI):</b> {oc_levels['Key_Put_Support']:,}")
        pcr = oc_levels.get("PCR")
        if pcr is not None:
            pcr_view = "oversold / put-heavy, contrarian bounce risk" if pcr >= 1.3 else "bullish put writing" if pcr >= 1.0 else "bearish call writing" if pcr >= 0.7 else "overbought / call-heavy, contrarian dip risk"
            lines.append(f"• <b>PCR (OI):</b> {pcr} (<i>{pcr_view}</i>)")
        if oc_levels.get("Max_Pain"):
            gap = (oc_levels['Underlying'] - oc_levels['Max_Pain']) / oc_levels['Max_Pain'] * 100 if oc_levels['Max_Pain'] else 0
            lines.append(f"• <b>Max Pain ({oc_levels['Expiry']}):</b> {oc_levels['Max_Pain']:,} (<i>spot {gap:+.1f}% away — expiry-day magnet</i>)")
        
        strat = ""
        if smart_net['net_call'] < -50000 and smart_net['net_put'] > 50000:
            strat = f"Smart Money is aggressively defending the <b>{oc_levels['Day_Fresh_Call_Resistance']:,}</b> ceiling and buying puts to target a breakdown below <b>{oc_levels['Day_Fresh_Put_Add']:,}</b>. Bounces near {oc_levels['Day_Fresh_Call_Resistance']:,} are high-probability shorting zones."
        elif smart_net['net_call'] > 50000 and smart_net['net_put'] < -50000:
            strat = f"Smart Money is defending the <b>{oc_levels['Day_Fresh_Put_Add']:,}</b> floor and targeting a breakout above <b>{oc_levels['Day_Fresh_Call_Resistance']:,}</b>. Dips near the floor are buying zones."
        elif smart_net['net_put'] < -50000 and smart_net['net_call'] < -50000:
            strat = f"Smart Money is heavily writing both sides (Strangle). Expect theta decay bounded between <b>{oc_levels['Key_Put_Support']:,}</b> and <b>{oc_levels['Max_Call_Wall']:,}</b>."
        else:
            strat = f"Monitor <b>{oc_levels['Day_Fresh_Call_Resistance']:,}</b> for resistance and <b>{oc_levels['Day_Fresh_Put_Add']:,}</b> for support."
            
        lines.append(f"\n📌 <b>Strategic Takeaway:</b>\n{strat}\n")
    else:
        err_msg = oc_levels.get("error") if oc_levels else "Unknown Error"
        lines.append(f"🔴 <i>Unavailable: {err_msg}</i>\n")

    return "\n".join(lines)


def format_stock_list(items, comment=None, third_label="OI", pair="{}x avg volume"):
    if not items:
        return "  (none)"
    lines = []
    for entry in items:
        if len(entry) == 3:
            symbol, price_chg, extra = entry
            line = f"  {symbol}: price {price_chg:+.1f}%, {third_label} {extra:+.1f}%"
            if comment:
                direction = "buying interest" if price_chg > 0 else "selling pressure"
                line += f" (high delivery {direction})"
            lines.append(line)
        else:
            symbol, val = entry
            lines.append(f"  {symbol}: {pair.format(val)}")
    return "\n".join(lines)


def _mail_html(sections: list, title: str, fno_symbols=()) -> str:
    """FNO_MAIL_LINKS: the message as HTML, each stock with the links of the F&O card in morning.html:
    name = local chart, S = Screener.in, F = forensic box, forensic letter, alignment score."""
    esc = _rt.html.escape
    fno = {str(s).strip() for s in fno_symbols}
    tags = _rt._tags()
    box = "font-size:10px;font-weight:bold;border-radius:3px;padding:0 3px;text-decoration:none"
    # "  HINDALCO: price ..." and "  BUY TCI S W A-12 Q2 ...: HDFC ..." (the Telegram tag after a deal's name is dropped)
    row = re.compile(r"^(\s+(?:🟢 BUY |🔴 SELL )?)([A-Z0-9][A-Z0-9&-]{1,19})(?: S(?: [^:]*)?)?(:.*)$")

    def stock(sym):
        q = _rt.quote(sym, safe="")
        e = tags.get(sym) or {}
        f_css = "color:#fff;background:#4a148c;border:1px solid #4a148c" if sym in fno else "color:#b39ddb;border:1px solid #e1d5f0"
        out = (f'<b><a href="{_rt.LOCAL}{q}" style="color:#1a237e">{esc(sym)}</a></b> '
               f'<a href="{_rt.SCREENER}{q}/?screener=1" style="{box};color:#1565c0;border:1px solid #90caf9">S</a> '
               f'<a href="{_rt.LOCAL}{q}&amp;fz=1" style="{box};{f_css}">F</a>')
        color = {"C": "#2e7d32", "W": "#ef6c00", "R": "#e53935", "V": "#b71c1c"}.get(e.get("f"))
        if color:
            out += f' <b style="color:{color};font-size:11px">{e["f"]}</b>'
        a = e.get("a")
        if isinstance(a, (int, float)):
            bg = "#089981" if a >= 25 else "#f23645" if a <= -25 else "#90a4ae"
            out += f' <span style="{box};color:#fff;background:{bg}">A{int(a):+d}</span>'
        return out

    cards = []
    for sec in sections:
        lines = []
        for i, l in enumerate(_rt.html.unescape(strip_html_tags(sec)).split("\n")):
            m = row.match(l)
            lines.append(esc(m.group(1).strip()) + " " + stock(m.group(2)) + esc(m.group(3)) if m else f"<b>{esc(l)}</b>" if i == 0 else esc(l))
        cards.append('<div style="border:1px solid #dde1ea;border-radius:5px;padding:6px 8px;margin:0 0 8px">' + "<br>".join(lines) + "</div>")
    return ('<html><body style="font-family:sans-serif;font-size:13px;line-height:1.5;color:#222;background:#fff">'
            f"<h3 style=\"margin:0 0 8px\">{esc(title)}</h3>{''.join(cards)}</body></html>")


def main():
    date = datetime.date.today()
    if "--date" in sys.argv:
        idx = sys.argv.index("--date")
        if idx + 1 < len(sys.argv):
            date = datetime.datetime.strptime(sys.argv[idx + 1], "%d-%m-%Y").date()

    if "--fo-only" in sys.argv:      # FNO_NSE_RETRY: one day's buildup and PCR on the screen, nothing sent or saved
        date = datetime.datetime.strptime(sys.argv[sys.argv.index("--fo-only") + 1], "%d-%m-%Y").date()
        fo_df = fetch_fo_bhavcopy(get_session(), date)
        if fo_df is None:
            print("F&O file could not be read for", date)
            return
        print("F&O of", date)
        for cat, stocks in analyze_long_short_buildup(fo_df).items():
            print("\n" + cat + "\n" + strip_html_tags(format_stock_list(stocks)))
        overall, pcr = analyze_pcr(fo_df)
        pcr.sort(key=lambda x: x[1], reverse=True)
        print("\nOverall market PCR:", overall)
        print("Highest PCR\n" + strip_html_tags(format_stock_list(pcr[:5], pair="PCR {}")))
        print("Lowest PCR\n" + strip_html_tags(format_stock_list(pcr[-5:], pair="PCR {}")))
        return

    log.info("Running F&O + Delivery analysis for %s", date)
    session = get_session()

    sections = []
    
    bulk_block_symbols, ace_deals = fetch_bulk_block_deals(session)
    if ace_deals:
        lines = [
            "💎 <b>Smart Money / Ace Investor Deals</b>", 
            "<i>Bulk & Block deals flagged today</i>"
        ]
        for deal in ace_deals:
            action_color = "🟢 BUY" if deal['type'] == 'BUY' else "🔴 SELL"
            qty_fmt = f"{int(deal['qty']):,}"
            val_cr = (deal['qty'] * deal['price']) / 10000000
            
            lines.append(f"  {action_color} {_deal_name(deal['symbol'])}: {deal['client']} "
                         f"({qty_fmt} shrs @ ₹{deal['price']:.2f}) \u2014 <b>₹{val_cr:.2f} Cr</b> [{deal['deal_type']}]")
        
        sections.append("\n".join(lines))
        log.info("Found %d smart money deals.", len(ace_deals))

    deliv_df = fetch_delivery_data(session, date)
    if deliv_df is not None:
        tiers = analyze_delivery(deliv_df)
        sections.append(
            f"\U0001F331 <b>High Delivery % \u2014 Early Movers</b> "
            f"(>{DELIVERY_PCT_THRESHOLD:.0f}% delivery, {EARLY_MOVE_MIN:.1f}-{EARLY_MOVE_MAX:.1f}% move)\n"
            f"<i>Kept tight to moves still early \u2014 beyond {EARLY_MOVE_MAX:.1f}% the move is "
            f"largely played out and risk/reward for a fresh entry is no longer favorable</i>\n" +
            format_stock_list([(s, p, d) for s, p, d, *_ in tiers["early_movers"]], comment=True, third_label="Delivery")
        )

        save_early_movers_state(tiers["early_movers"], date)

        unusual = analyze_unusual_volume(deliv_df, session, date, bulk_block_symbols)
        save_fno_alert_state(unusual, date)
        sections.append(
            f"\U0001F50D <b>Unusual Volume, Minimal Price Move</b> (\u2265{UNUSUAL_VOLUME_RATIO:.1f}x avg volume, "
            f"\u2264{UNUSUAL_VOLUME_PRICE_CAP:.1f}% move, bulk/block deals + ETFs excluded)\n"
            f"<i>High volume without a price move can signal quiet accumulation or distribution "
            f"before the move shows up in price</i>\n" +
            format_stock_list([(s["symbol"], round(s["volume_ratio"], 1)) for s in unusual])
        )
    else:
        sections.append("\U0001F4E6 <b>Delivery analysis unavailable</b> (data fetch failed -- see logs)")

    fo_df = fetch_fo_bhavcopy(session, date)
    if fo_df is not None:
        buildup = analyze_long_short_buildup(fo_df)
        buildup_notes = {
            "Long Buildup": "Price + OI both rising \u2014 commonly read as fresh long positioning (bullish)",
            "Short Buildup": "Price falling + OI rising \u2014 commonly read as fresh short positioning (bearish)",
            "Short Covering": "Price rising + OI falling \u2014 shorts being closed out (bullish reversal)",
            "Long Unwinding": "Price falling + OI falling \u2014 longs being closed out (bearish reversal)",
        }
        for cat, emoji in [("Long Buildup", "\U0001F7E2"), ("Short Buildup", "\U0001F534"),
                           ("Short Covering", "\U0001F7E1"), ("Long Unwinding", "\U0001F7E0")]:
            sections.append(
                f"{emoji} <b>{cat}</b>\n<i>{buildup_notes[cat]}</i>\n" + format_stock_list(buildup[cat])
            )

        # ====== NEW POSITIONAL MARGIN FLOW ENGINE ======
        flows_text = analyze_position_flows(fo_df, date, session)
        if flows_text:
            sections.append(flows_text)
        # ===============================================

        overall_pcr, stock_pcr = analyze_pcr(fo_df)
        stock_pcr.sort(key=lambda x: x[1], reverse=True)
        pcr_line = f"Overall Market PCR: {overall_pcr}\n" if overall_pcr else ""
        sections.append(
            f"\U0001F4CA <b>Put-Call Ratio</b>\n{pcr_line}"
            f"<i>PCR &gt;1 = heavier downside hedging; PCR &lt;1 = heavier upside bets.</i>\n"
            f"Highest PCR:\n" + format_stock_list(stock_pcr[:5], pair="PCR {}") +
            f"\nLowest PCR:\n" + format_stock_list(stock_pcr[-5:], pair="PCR {}")
        )
    else:
        sections.append("\U0001F4CA <b>F&O buildup/PCR unavailable</b>")

    part_oi_df = fetch_participant_oi(session, date)
    if part_oi_df is not None:
        oi_analysis_text = analyze_participant_oi(part_oi_df, date, session)
        if oi_analysis_text:
            sections.append(oi_analysis_text)
            log.info("Smart Money AI engine executed successfully.")
        else:
            log.warning("Participant OI file fetched but empty/format changed.")
    else:
        sections.append("🧠 <b>Smart Money Engine unavailable</b> (NSE Participant OI file not yet published)")

    try:
        full_email_message = f"\U0001F4C8 <b>F&O + Delivery Analysis \u2014 {date.strftime('%d %b %Y')}</b>\n\n" + "\n\n".join(sections)
        mail_html = None
        try:      # FNO_MAIL_LINKS: any problem here only means the mail goes out as plain text
            mail_html = _mail_html(sections, f"F&O + Delivery Analysis \u2014 {date.strftime('%d %b %Y')}",
                                   fo_df["TckrSymb"].dropna().unique() if fo_df is not None else ())
        except Exception as e:
            log.warning("Linked mail not built, sending plain text: %s", e)
        send_email(
            subject=f"F&O + Delivery Analysis \u2014 {date.strftime('%d %b %Y')}",
            body=strip_html_tags(full_email_message),
            html=mail_html,
        )
    except Exception as e:
        log.error("CRITICAL: Email dispatch failed. Exception: %s", e)

    try:
        send_telegram_message(f"\U0001F4C8 <b>F&O + Delivery Analysis \u2014 {date.strftime('%d %b %Y')}</b>")
        for section in sections:
            if len(section) > 3800:
                for i in range(0, len(section), 3800):
                    send_telegram_message(section[i:i + 3800])
                    time.sleep(1.5)
            else:
                send_telegram_message(section)
                time.sleep(1.5)
        log.info("Telegram dispatched successfully.")
    except Exception as e:
        log.error("CRITICAL: Telegram dispatch failed. Exception: %s", e)

    log.info("Run completed.")


if __name__ == "__main__":
    now = datetime.datetime.now(IST) if IST else datetime.datetime.now()
    if "--date" in sys.argv or "--fo-only" in sys.argv or now.weekday() < 5: 
        main()
    else:
        logging.info("Weekend detected. Skipping execution.")
