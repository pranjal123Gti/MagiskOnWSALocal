# --- STEP 2) COLLECT HISTORICAL PRICE DATA (≥5 YEARS) -----------------------
# - Fixes the fractional years bug by converting years -> days.
# - Downloads each ticker individually (NSE first, then BSE fallback).
# - Uses end = min(end, today) - 7 days (Yahoo sometimes returns empty for "today").
# - Aligns to business days, forward-fills tiny gaps (≤3 days), drops weak tickers.
# - If <10 valid tickers remain, expands the pool from TICKER_UNIVERSE until success or raises.

import logging
import numpy as np
import pandas as pd
import yfinance as yf

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("Data")

# Params (shared across steps)
SEED = 42
TRADING_DAYS = 252
LOOKBACK_YEARS = 5.5       # you can change to 5.0 etc.
MIN_YEARS_REQUIRED = 4.5   # drop tickers with less usable history
MAX_NAN_FRAC = 0.02        # drop tickers with >2% NaNs (after limited ffill)
FFILL_LIMIT = 3            # forward-fill tiny gaps up to 3 business days

# If step 1 didn't run, provide a default sample so step 2 is runnable:
if "chosen_equities" not in globals():
    rng = np.random.default_rng(SEED)
    TICKER_UNIVERSE = [
        "RELIANCE.NS","TCS.NS","HDFCBANK.NS","INFY.NS","ICICIBANK.NS","HINDUNILVR.NS","SBIN.NS",
        "BHARTIARTL.NS","ITC.NS","BAJFINANCE.NS","KOTAKBANK.NS","LT.NS","HCLTECH.NS","AXISBANK.NS",
        "ASIANPAINT.NS","MARUTI.NS","SUNPHARMA.NS","TITAN.NS","ULTRACEMCO.NS","WIPRO.NS","NTPC.NS",
        "DMART.NS","POWERGRID.NS","ONGC.NS","JSWSTEEL.NS","ADANIENT.NS","BAJAJFINSV.NS","TECHM.NS",
        "COALINDIA.NS","HDFCLIFE.NS","DIVISLAB.NS","BRITANNIA.NS","NESTLEIND.NS","TATAMOTORS.NS",
        "HEROMOTOCO.NS","M&M.NS","DRREDDY.NS","EICHERMOT.NS","GRASIM.NS","TATASTEEL.NS","CIPLA.NS",
        "BPCL.NS","SHREECEM.NS","SBILIFE.NS","BAJAJ-AUTO.NS","INDUSINDBK.NS","DABUR.NS","PIDILITIND.NS",
        "ICICIPRULI.NS","HINDALCO.NS","DLF.NS","APOLLOTYRE.NS","ADANIPORTS.NS","UPL.NS","AMBUJACEM.NS"
    ]
    n = rng.integers(10, 16)
    chosen_equities = [str(ticker) for ticker in rng.choice(TICKER_UNIVERSE, size=n, replace=False)]
    print("Step-1 not found; using fallback chosen_equities:", chosen_equities)

def get_date_range(lookback_years=LOOKBACK_YEARS, tz="Asia/Kolkata"):
    """Return (start, end) with fractional years handled via days (no DateOffset years)."""
    end = pd.Timestamp.now(tz=tz).normalize().tz_convert(None)
    days_back = int(round(lookback_years * 365.25))      # supports 5.5, 6.25, etc.
    start = (end - pd.Timedelta(days=days_back)).normalize()
    return start, end

def _clean_yahoo_code(sym: str) -> str:
    """Clean symbol for Yahoo (encode '&' -> '%26', keep suffix)."""
    s = str(sym).strip()  # Fixed: removed builtins.str()
    return s.replace("&", "%26")

def download_prices(tickers, start, end, force_end_offset_days=7):
    """
    Download Adj Close for each ticker individually.
    - Forces end = min(end, today) - offset_days (avoids 'today' empties).
    - Tries NSE (.NS) first; if empty, tries BSE (.BO); also tries .history().
    - Returns a wide DataFrame with successful tickers only (may be empty).
    """
    today = pd.Timestamp.now(tz="Asia/Kolkata").normalize().tz_convert(None)
    start_ts = pd.Timestamp(start).tz_localize(None)
    end_req  = pd.Timestamp(end).tz_localize(None)
    end_eff  = min(end_req, today) - pd.Timedelta(days=force_end_offset_days)
    if end_eff <= start_ts:
        end_eff = start_ts + pd.Timedelta(days=30)
        logger.warning(f"Adjusted effective end date -> {end_eff.date()}")

    logger.info(f"Downloading: start={start_ts.date()} end={end_eff.date()} (end forced {force_end_offset_days}d back).")

    def _fetch_one(code: str) -> pd.Series | None:
        try:
            df = yf.download(code, start=start_ts, end=end_eff, interval="1d",
                             progress=False, auto_adjust=False, threads=False)
            if df is not None and not df.empty:
                col = "Adj Close" if "Adj Close" in df.columns else "Close"
                if col in df.columns:
                    return df[col].astype(float)
        except Exception as e:
            logger.warning(f"download() failed for {code}: {e!r}")
        try:
            tk = yf.Ticker(code)
            h = tk.history(start=start_ts, end=end_eff, interval="1d", auto_adjust=False)
            if h is not None and not h.empty:
                col = "Adj Close" if "Adj Close" in h.columns else "Close"
                if col in h.columns:
                    return h[col].astype(float)
        except Exception as e:
            logger.warning(f"history() failed for {code}: {e!r}")
        return None

    frames = {}
    for raw in tickers:
        label = str(raw).strip()          # Fixed: removed builtins.str()
        nse = _clean_yahoo_code(label)
        bse = (nse[:-3] + ".BO") if nse.endswith(".NS") else (nse + ".BO")

        ser = _fetch_one(nse)
        if ser is None:
            ser = _fetch_one(bse)
            if ser is not None:
                logger.info(f"Using BSE fallback for {label} ({bse})")
        if ser is None:
            logger.warning(f"No Yahoo data for {label} (NSE/BSE).")
        else:
            ser.name = label  # Set the series name directly
            frames[label] = ser

    if not frames:
        logger.error("No tickers returned valid price data.")
        return pd.DataFrame()

    prices = pd.concat(frames.values(), axis=1).sort_index()
    return prices

def align_and_clean(prices_raw: pd.DataFrame,
                    start, end,
                    max_ffill_days=FFILL_LIMIT,
                    min_years=MIN_YEARS_REQUIRED,
                    max_nan_frac=MAX_NAN_FRAC):
    """
    Align to business days, limited forward-fill, drop weak tickers by NaN% and history length.
    Returns (prices_clean, valid_tickers).
    """
    if prices_raw.empty:
        return pd.DataFrame(), []

    # Business-day alignment
    bidx = pd.bdate_range(pd.Timestamp(start).tz_localize(None),
                          pd.Timestamp(end).tz_localize(None))
    px = prices_raw.reindex(bidx)

    # Limited ffill for tiny gaps (holidays/micro outages)
    px_ff = px.ffill(limit=max_ffill_days)

    # Filter by NaN fraction and minimum observations
    valid, dropped = [], []
    min_obs = int(min_years * TRADING_DAYS)
    for t in px_ff.columns:
        s = px_ff[t]
        nan_frac = s.isna().mean()
        non_na_count = s.notna().sum()
        if nan_frac <= max_nan_frac and non_na_count >= min_obs:
            valid.append(t)
        else:
            why = []
            if nan_frac > max_nan_frac: why.append(f"NaN>{max_nan_frac:.0%}")
            if non_na_count < min_obs: why.append(f"<{min_years}y data")
            dropped.append((t, "|".join(why)))

    for t, why in dropped:
        logger.info(f"Dropping {t}: {why}")

    prices_clean = px_ff[valid].dropna(how="any")
    return prices_clean, valid

def build_price_panel(selected_tickers, attempts=4):
    """
    Try to build a clean panel with ≥10 equities.
    - Expands the pool with more tickers if needed.
    - Raises if still insufficient after a few attempts.
    """
    # If a larger universe exists in globals, use it to top-up; else reuse selected set.
    extra_universe = globals().get("TICKER_UNIVERSE", selected_tickers)

    start, end = get_date_range(LOOKBACK_YEARS)
    tried = set()
    keep, panel = [], pd.DataFrame()

    for i in range(attempts):
        # Pool = untried selected + a handful of extras
        pool = [t for t in selected_tickers if t not in tried]
        if len(pool) < 12:
            extras = [t for t in extra_universe if t not in tried and t not in selected_tickers]
            add = [str(ticker) for ticker in np.random.default_rng(SEED+i).choice(extras, size=min(20, len(extras)), replace=False)] if extras else []
            pool = list(dict.fromkeys(pool + add))  # de-dup, keep order

        raw = download_prices(pool, start, end)
        clean, valid = align_and_clean(raw, start, end)

        if len(valid) >= 10:
            panel, keep = clean, valid
            break
        else:
            tried.update(pool)
            logger.info(f"Attempt {i+1}: only {len(valid)} valid tickers; retrying with expanded pool...")

    if len(keep) < 10:
        raise RuntimeError("Insufficient valid tickers after multiple attempts. "
                           "Try lowering MIN_YEARS_REQUIRED or expanding TICKER_UNIVERSE.")
    return panel, keep

# ---- RUN STEP 2 -------------------------------------------------------------
if __name__ == "__main__":
    prices, valid_tickers = build_price_panel(chosen_equities)
    print(f"Final equity universe size: {len(valid_tickers)}")
    print("First dates:", prices.index.min().date(), "→", prices.index.max().date())
    print("Price data shape:", prices.shape)
    print("Sample data:")
    print(prices.iloc[:3, :5])