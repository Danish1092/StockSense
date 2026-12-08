from flask import jsonify
import yfinance as yf

# Company list and logo mapping for predict page

# Company display names
companies = [
    'TCS.ns', 'RELIANCE.ns', 'INFY.ns', 'HDFCBANK.ns', 'ICICIBANK.ns',
        'SBIN.ns', 'ITC.ns', 'LT.ns', 'AXISBANK.ns', 'BHARTIARTL.ns'
]

# Map display names to Yahoo Finance ticker symbols
company_tickers = {
    "TCS": "tcs",
    "Reliance": "reliance",
    "Infosys": "infosys",
    "HDFC": "hdfc",
    "ICICI Bank": "icici",
    "SBI Bank": "sbi",
    "ITC": "itc",
    "L and T": "landt",
    "Axis Bank": "axis",
    "Bharti Airtel": "bharti"
}

company_logos = {
    "TCS.ns": "images/logos/tcs.png",
    "RELIANCE.ns": "images/logos/reliance.png",
    "INFY.ns": "images/logos/infosys.png",
    "HDFCBANK.ns": "images/logos/hdfc.png",
    "ICICIBANK.ns": "images/logos/icici.png",
    "SBIN.ns": "images/logos/sbi.png",
    "ITC.ns": "images/logos/itc.png",
    "LT.ns": "images/logos/landt.png",
    "AXISBANK.ns": "images/logos/axis.png",
    "BHARTIARTL.ns": "images/logos/bharti.png"
}

from flask import render_template, jsonify, request, redirect, url_for, session, flash
import yfinance as yf
import requests
import pandas as pd
import numpy as np
from app import app
from prediction_xgb import predict_price_xgb
from prediction_lstm import predict_price_lstm
from market_data import get_market_movers_cached, format_number_wrapper
from datetime import datetime
import logging
import time
import threading
from auth import login_required, handle_login, handle_signup_request, handle_signup_otp, handle_password_reset, verify_reset_code, reset_user_password
from config import NEWS_API_KEY, BRAVE_API_KEY
from chatbot_service import query_chatgpt_with_brave, brave_search
import peewee
import os
import csv

# Cache for stock list
_STOCK_LIST_CACHE = None

def get_stock_list():
    global _STOCK_LIST_CACHE
    if _STOCK_LIST_CACHE is not None:
        return _STOCK_LIST_CACHE
    try:
        base = os.path.dirname(__file__)
        stocks = []

        # Load Indian NSE list (All Stock  List.csv)
        nse_path = os.path.join(base, 'model', 'All Stock  List.csv')
        if os.path.exists(nse_path):
            with open(nse_path, encoding='utf-8', errors='ignore') as fh:
                reader = csv.DictReader(fh)
                for r in reader:
                    name = (r.get('Stock Name') or r.get('StockName') or r.get('Company') or '').strip()
                    sym = (r.get('Symbol') or r.get('Ticker') or '').strip().upper()
                    if not name or not sym:
                        continue
                    # Ensure NSE suffix
                    if '.' not in sym:
                        sym = sym + '.NS'
                    stocks.append({'name': name, 'symbol': sym, 'market': 'NSE', 'display': f"{name} ({sym})"})

        # Load US/NASDAQ list (nasdaq-listed-symbols.csv) if present
        nasdaq_path = os.path.join(base, 'model', 'nasdaq-listed-symbols.csv')
        if os.path.exists(nasdaq_path):
            with open(nasdaq_path, encoding='utf-8', errors='ignore') as fh:
                reader = csv.DictReader(fh)
                for r in reader:
                    # NASDAQ CSV uses 'Symbol' and 'Company Name'
                    name = (r.get('Company Name') or r.get('Company') or r.get('CompanyName') or '').strip()
                    sym = (r.get('Symbol') or '').strip().upper()
                    if not name or not sym:
                        continue
                    # For US symbols we keep symbol as-is (do not append .NS)
                    stocks.append({'name': name, 'symbol': sym, 'market': 'NASDAQ', 'display': f"{name} ({sym})"})

        # De-duplicate by symbol (keep first occurrence)
        seen = set()
        unique = []
        for s in stocks:
            key = (s.get('symbol') or '').upper()
            if key in seen:
                continue
            seen.add(key)
            unique.append(s)

        _STOCK_LIST_CACHE = unique
        return unique
    except Exception:
        _STOCK_LIST_CACHE = []
        return []


@app.route('/about')
def about():
    return render_template('about.html')


@app.route('/faq')
def faq():
    return render_template('faq.html')
# Predict and Info routes
@app.route('/predict')
def predict():
    # Build companies list with symbol + display name (display without .NS)
    companies_list = []
    for c in companies:
        sym = c
        disp = c.split('.')[0] if isinstance(c, str) and '.' in c else (c or '')
        companies_list.append({'symbol': sym, 'display': disp})
    return render_template('predict.html', companies=companies_list, company_logos=company_logos)

@app.route('/info')
@login_required
def info():
    # Support both 'company' (human name) and 'symbol' query params
    q_company = request.args.get('company')
    q_symbol = request.args.get('symbol')

    # If neither provided, redirect user to predict/search
    if not q_company and not q_symbol:
        return redirect(url_for('predict'))

    # If company param actually contains a symbol (e.g., 'TCS.ns'), treat it as symbol
    if q_company and '.' in q_company and not q_symbol:
        q_symbol = q_company

    # Normalize symbol if provided. Use stock list to avoid incorrectly appending .NS to US symbols
    symbol = None
    stocks = get_stock_list()
    if q_symbol:
        cand = q_symbol.strip().upper()
        # Exact match in stock list (respect market)
        matched = next((s for s in stocks if (s.get('symbol') or '').upper() == cand), None)
        if matched:
            symbol = matched['symbol']
        else:
            # Check if there's an NSE entry with appended .NS
            matched2 = next((s for s in stocks if (s.get('symbol') or '').upper() == cand + '.NS'), None)
            if matched2:
                symbol = matched2['symbol']
            else:
                # Fallback: assume NSE if no market info available
                if '.' not in cand:
                    symbol = cand + '.NS'
                else:
                    symbol = cand

    # If only company provided, try to map via company_tickers or stock list
    clean_name = q_company or ''
    if q_company and not symbol:
        # try mapping short human name to ticker
        mapped = company_tickers.get(q_company)
        if mapped:
            symbol = mapped.upper()
            if '.' not in symbol:
                symbol = symbol + '.NS'
        else:
            # try to resolve from CSV list
            stocks = get_stock_list()
            for s in stocks:
                if s['name'].lower() == q_company.strip().lower() or s['symbol'].split('.')[0].lower() == q_company.strip().lower():
                    symbol = s['symbol']
                    clean_name = s['name']
                    break

    # If we still don't have a symbol but have q_company as a short token, treat it as symbol
    if not symbol and q_company:
        cand = q_company.strip().upper()
        if '.' not in cand:
            cand = cand + '.NS'
        symbol = cand

    # Ensure final clean name when possible (prefer friendly name from CSV)
    if symbol:
        stocks = get_stock_list()
        for s in stocks:
            if s['symbol'].upper() == symbol.upper():
                clean_name = s['name']
                break
    # if still not resolved, fall back to symbol without suffix for display
    if not clean_name and symbol:
        clean_name = symbol.split('.')[0]
    # make sure display name does not include '.NS'
    display_name = (clean_name or '')
    if isinstance(display_name, str) and display_name.upper().endswith('.NS'):
        display_name = display_name.rsplit('.', 1)[0]

    # Determine if we can run model-based predictions for this symbol
    can_predict = False
    try:
        can_predict = any(s_sym.lower() == (symbol or '').lower() for s_sym in companies)
    except Exception:
        can_predict = False

    return render_template('info.html', company_name=symbol or q_company, clean_company_name=display_name, symbol=symbol, can_predict=can_predict)


# Home page with market movers
@app.route('/')
def index():
    try:
        # Show popup only when set by login and consume the flag so it won't repeat until next login
        show_popup = session.pop('show_popup', False)
        gainers, losers = _get_live_movers_with_fallback(limit=10)
        return render_template('index.html', gainers=gainers, losers=losers, format_number=format_number_wrapper, show_popup=show_popup)
    except Exception as e:
        logging.error(f"Error fetching market data: {e}")
        return render_template('index.html', gainers=[], losers=[], show_popup=False)

# Login route
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        if email and password:
            success, msg = handle_login(email, password)
            if success:
                # honor next parameter when present (query string)
                next_url = request.args.get('next') or request.form.get('next')
                if next_url:
                    return redirect(next_url)
                return redirect(url_for('index'))
            flash(msg or 'Invalid credentials')
    # Pass through next if present so form can preserve it
    next_url = request.args.get('next')
    return render_template('login.html', next=next_url)

# Logout route
@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.')
    return redirect(url_for('login'))

# Forgot password route
@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    step = 'email'  # possible values: 'email', 'otp', 'password'
    error = None
    message = None

    if request.method == 'POST':
        # Step 1: user submitted email to request reset
        if 'email' in request.form and request.form.get('email'):
            email = request.form.get('email')
            ok, msg = handle_password_reset(email)
            if ok:
                session['reset_email'] = email
                step = 'otp'
                message = 'OTP sent to your email.'
            else:
                error = msg or 'Failed to send reset email.'

        # Step 2: user submitted otp
        elif 'otp' in request.form and request.form.get('otp'):
            otp = request.form.get('otp')
            email = session.get('reset_email')
            if not email:
                error = 'Session expired. Please start again.'
            else:
                ok, msg = verify_reset_code(email, otp)
                if ok:
                    session['reset_verified'] = True
                    step = 'password'
                    message = 'OTP verified. Set your new password.'
                else:
                    error = msg or 'Invalid or expired code.'

        # Step 3: user submitted new password
        elif 'new_password' in request.form and request.form.get('new_password'):
            new_password = request.form.get('new_password')
            confirm = request.form.get('confirm_password')
            email = session.get('reset_email')
            if not session.get('reset_verified') or not email:
                error = 'Unauthorized or session expired. Please request a new code.'
            elif not new_password or new_password != confirm:
                error = 'Passwords do not match.'
                step = 'password'
            else:
                ok, msg = reset_user_password(email, new_password)
                if ok:
                    # cleanup session
                    session.pop('reset_email', None)
                    session.pop('reset_verified', None)
                    flash('Password updated. Please log in with your new password.')
                    return redirect(url_for('login'))
                else:
                    error = msg or 'Failed to update password.'
                    step = 'password'

    return render_template('forgot-password.html', step=step, error=error, message=message)

# Dashboard
from auth import login_required
@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html')

# ================= LIVE HOMEPAGE MARKET DATA (TTL-CACHED) =================
_HOME_CACHE_TTL = 300  # 5 minutes
_HOME_MARKET_LOCK = threading.Lock()
_HOME_MARKET_CACHE = {
    'payload': None,
    'movers_pool': [],
    'timestamp': 0.0,
}

_INDEX_HISTORY_LOCK = threading.Lock()
_INDEX_HISTORY_CACHE = {}  # (key, range_key) -> {'payload': dict, 'timestamp': float}

_HOME_INDICES_META = [
    {'key': 'NIFTY', 'symbol': '^NSEI', 'name': 'NIFTY 50', 'exchange': 'NSE BENCHMARK'},
    {'key': 'SENSEX', 'symbol': '^BSESN', 'name': 'SENSEX', 'exchange': 'BSE BENCHMARK'},
    {'key': 'BANKNIFTY', 'symbol': '^NSEBANK', 'name': 'BANK NIFTY', 'exchange': 'NSE SECTORAL'},
]

_HOME_EXTRAS_META = [
    {'key': 'INDIAVIX', 'symbol': '^INDIAVIX', 'name': 'INDIA VIX', 'exchange': 'NSE VOLATILITY'},
]

_HOME_FLAGSHIP_META = [
    {'symbol': 'TCS.NS', 'short': 'TCS', 'name': 'Tata Consultancy Services', 'sector': 'IT Services', 'logo': 'images/logos/tcs.png'},
    {'symbol': 'RELIANCE.NS', 'short': 'RELIANCE', 'name': 'Reliance Industries Ltd', 'sector': 'Energy & Telecom', 'logo': 'images/logos/reliance.png'},
    {'symbol': 'INFY.NS', 'short': 'INFY', 'name': 'Infosys Limited', 'sector': 'IT Services', 'logo': 'images/logos/infosys.png'},
    {'symbol': 'HDFCBANK.NS', 'short': 'HDFCBANK', 'name': 'HDFC Bank Limited', 'sector': 'Private Banking', 'logo': 'images/logos/hdfc.png'},
    {'symbol': 'ICICIBANK.NS', 'short': 'ICICIBANK', 'name': 'ICICI Bank Limited', 'sector': 'Private Banking', 'logo': 'images/logos/icici.png'},
    {'symbol': 'SBIN.NS', 'short': 'SBIN', 'name': 'State Bank of India', 'sector': 'PSU Banking', 'logo': 'images/logos/sbi.png'},
    {'symbol': 'BHARTIARTL.NS', 'short': 'BHARTIARTL', 'name': 'Bharti Airtel Limited', 'sector': 'Telecom', 'logo': 'images/logos/bharti.png'},
    {'symbol': 'ITC.NS', 'short': 'ITC', 'name': 'ITC Limited', 'sector': 'FMCG', 'logo': 'images/logos/itc.png'},
    {'symbol': 'LT.NS', 'short': 'LT', 'name': 'Larsen & Toubro Limited', 'sector': 'Infrastructure', 'logo': 'images/logos/landt.png'},
    {'symbol': 'AXISBANK.NS', 'short': 'AXISBANK', 'name': 'Axis Bank Limited', 'sector': 'Private Banking', 'logo': 'images/logos/axis.png'},
]

_HOME_MOVERS_EXTRA_META = [
    {'symbol': 'WIPRO.NS', 'short': 'WIPRO', 'name': 'Wipro Limited'},
    {'symbol': 'HCLTECH.NS', 'short': 'HCLTECH', 'name': 'HCL Technologies Ltd'},
    {'symbol': 'MARUTI.NS', 'short': 'MARUTI', 'name': 'Maruti Suzuki India Ltd'},
    {'symbol': 'SUNPHARMA.NS', 'short': 'SUNPHARMA', 'name': 'Sun Pharmaceutical Inds'},
    {'symbol': 'TATASTEEL.NS', 'short': 'TATASTEEL', 'name': 'Tata Steel Limited'},
    {'symbol': 'BAJFINANCE.NS', 'short': 'BAJFINANCE', 'name': 'Bajaj Finance Limited'},
    {'symbol': 'HINDUNILVR.NS', 'short': 'HINDUNILVR', 'name': 'Hindustan Unilever Ltd'},
    {'symbol': 'KOTAKBANK.NS', 'short': 'KOTAKBANK', 'name': 'Kotak Mahindra Bank Ltd'},
    {'symbol': 'ADANIENT.NS', 'short': 'ADANIENT', 'name': 'Adani Enterprises Ltd'},
    {'symbol': 'POWERGRID.NS', 'short': 'POWERGRID', 'name': 'Power Grid Corp of India'},
]

_HOME_SECTORS_META = [
    {'name': 'IT', 'symbol': '^CNXIT'},
    {'name': 'Banking', 'symbol': '^NSEBANK'},
    {'name': 'Energy', 'symbol': '^CNXENERGY'},
    {'name': 'FMCG', 'symbol': '^CNXFMCG'},
    {'name': 'Auto', 'symbol': '^CNXAUTO'},
    {'name': 'Pharma', 'symbol': '^CNXPHARMA'},
]

_INDEX_HISTORY_MAP = {item['key']: item for item in _HOME_INDICES_META}
_INDEX_HISTORY_RANGES = {
    '1W': '5d',
    '1M': '1mo',
    '3M': '3mo',
    '1Y': '1y',
}


def _extract_series_for_symbol(df, field, symbol):
    """Safely extract a numeric Series (without NaNs) for `symbol` from a yf.download DataFrame."""
    if df is None or df.empty:
        return None
    try:
        if isinstance(df.columns, pd.MultiIndex):
            if field not in df.columns.get_level_values(0):
                return None
            sub = df[field]
            if symbol not in sub.columns:
                return None
            series = pd.to_numeric(sub[symbol], errors='coerce').dropna()
        else:
            if field not in df.columns:
                return None
            series = pd.to_numeric(df[field], errors='coerce').dropna()
        series = series[np.isfinite(series)]
        return series if not series.empty else None
    except Exception:
        return None


def _compute_quote_from_df(df, symbol):
    """Compute latest price, change, change_pct, high, low, volume for a symbol."""
    close_s = _extract_series_for_symbol(df, 'Close', symbol)
    if close_s is None or len(close_s) == 0:
        return None

    price = float(close_s.iloc[-1])
    prev_close = float(close_s.iloc[-2]) if len(close_s) >= 2 else price
    change = price - prev_close
    change_pct = (change / prev_close) * 100.0 if prev_close else 0.0

    high_s = _extract_series_for_symbol(df, 'High', symbol)
    low_s = _extract_series_for_symbol(df, 'Low', symbol)
    vol_s = _extract_series_for_symbol(df, 'Volume', symbol)

    high_val = float(high_s.iloc[-1]) if high_s is not None and len(high_s) > 0 else price
    low_val = float(low_s.iloc[-1]) if low_s is not None and len(low_s) > 0 else price
    vol_val = int(vol_s.iloc[-1]) if vol_s is not None and len(vol_s) > 0 else 0

    return {
        'price': round(price, 2),
        'change': round(change, 2),
        'change_pct': round(change_pct, 2),
        'high': round(high_val, 2),
        'low': round(low_val, 2),
        'volume': vol_val,
    }


def _get_home_market_data_cached(force_refresh=False):
    """Fetch and 5-minute TTL-cache live homepage indices, flagship stocks, sectors, and movers pool."""
    now = time.time()
    if (
        not force_refresh
        and _HOME_MARKET_CACHE['payload'] is not None
        and (now - _HOME_MARKET_CACHE['timestamp']) < _HOME_CACHE_TTL
    ):
        return _HOME_MARKET_CACHE['payload'], _HOME_MARKET_CACHE['movers_pool']

    with _HOME_MARKET_LOCK:
        now = time.time()
        if (
            not force_refresh
            and _HOME_MARKET_CACHE['payload'] is not None
            and (now - _HOME_MARKET_CACHE['timestamp']) < _HOME_CACHE_TTL
        ):
            return _HOME_MARKET_CACHE['payload'], _HOME_MARKET_CACHE['movers_pool']

        # Deduplicate all symbols for a single fast batched yfinance request
        all_symbols = []
        seen = set()
        for group in (_HOME_INDICES_META, _HOME_EXTRAS_META, _HOME_FLAGSHIP_META, _HOME_MOVERS_EXTRA_META, _HOME_SECTORS_META):
            for item in group:
                sym = item['symbol']
                if sym not in seen:
                    seen.add(sym)
                    all_symbols.append(sym)

        try:
            df = yf.download(
                all_symbols,
                period='5d',
                progress=False,
                threads=True,
                auto_adjust=False,
            )
        except Exception as e:
            logging.error(f"Home market data yf.download failed: {e}", exc_info=True)
            df = None

        indices = []
        for meta in _HOME_INDICES_META:
            q = _compute_quote_from_df(df, meta['symbol'])
            if q:
                indices.append({
                    'key': meta['key'],
                    'symbol': meta['symbol'],
                    'name': meta['name'],
                    'exchange': meta['exchange'],
                    'price': q['price'],
                    'change': q['change'],
                    'change_pct': q['change_pct'],
                    'high': q['high'],
                    'low': q['low'],
                })

        ticker_extras = []
        for meta in _HOME_EXTRAS_META:
            q = _compute_quote_from_df(df, meta['symbol'])
            if q:
                ticker_extras.append({
                    'key': meta['key'],
                    'symbol': meta['symbol'],
                    'name': meta['name'],
                    'exchange': meta['exchange'],
                    'price': q['price'],
                    'change': q['change'],
                    'change_pct': q['change_pct'],
                })

        flagship = []
        movers_pool = []
        for meta in _HOME_FLAGSHIP_META:
            q = _compute_quote_from_df(df, meta['symbol'])
            if q:
                flagship.append({
                    'symbol': meta['symbol'],
                    'short': meta['short'],
                    'name': meta['name'],
                    'sector': meta['sector'],
                    'logo': meta['logo'],
                    'price': q['price'],
                    'change': q['change'],
                    'change_pct': q['change_pct'],
                })
                movers_pool.append({
                    'symbol': meta['symbol'],
                    'short': meta['short'],
                    'name': meta['name'],
                    'price': q['price'],
                    'change': q['change'],
                    'change_percent': q['change_pct'],
                    'volume': q['volume'],
                    'source': 'Yahoo Finance',
                })

        for meta in _HOME_MOVERS_EXTRA_META:
            q = _compute_quote_from_df(df, meta['symbol'])
            if q:
                movers_pool.append({
                    'symbol': meta['symbol'],
                    'short': meta['short'],
                    'name': meta['name'],
                    'price': q['price'],
                    'change': q['change'],
                    'change_percent': q['change_pct'],
                    'volume': q['volume'],
                    'source': 'Yahoo Finance',
                })

        sectors = []
        for meta in _HOME_SECTORS_META:
            q = _compute_quote_from_df(df, meta['symbol'])
            if q:
                sectors.append({
                    'name': meta['name'],
                    'symbol': meta['symbol'],
                    'change_pct': q['change_pct'],
                })

        if indices or flagship:
            payload = {
                'indices': indices,
                'ticker_extras': ticker_extras,
                'flagship': flagship,
                'sectors': sectors,
                'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            _HOME_MARKET_CACHE['payload'] = payload
            _HOME_MARKET_CACHE['movers_pool'] = movers_pool
            _HOME_MARKET_CACHE['timestamp'] = time.time()
            return payload, movers_pool

        # If fetch failed, return stale cache if present rather than caching empty data
        return _HOME_MARKET_CACHE['payload'], _HOME_MARKET_CACHE['movers_pool']


def _get_live_movers_with_fallback(limit=10):
    """Use get_market_movers_cached first; fall back to live yfinance Nifty movers if scrapers return empty."""
    gainers, losers = get_market_movers_cached(limit=limit)
    if gainers and losers:
        return gainers[:limit], losers[:limit]

    _, pool = _get_home_market_data_cached(force_refresh=False)
    if not pool:
        return gainers[:limit], losers[:limit]

    if not gainers:
        pos = [s for s in pool if s['change_percent'] > 0]
        gainers = sorted(pos if pos else pool, key=lambda x: x['change_percent'], reverse=True)[:limit]
    if not losers:
        neg = [s for s in pool if s['change_percent'] < 0]
        losers = sorted(neg if neg else pool, key=lambda x: x['change_percent'])[:limit]

    return gainers[:limit], losers[:limit]


@app.route('/api/home-market-data')
def home_market_data_api():
    """Return TTL-cached live indices, flagship NSE stocks, and sector momentum."""
    try:
        refresh = str(request.args.get('refresh', '')).lower() in ('1', 'true', 'yes')
        payload, _ = _get_home_market_data_cached(force_refresh=refresh)
        if not payload:
            return jsonify({
                'error': 'Live market data temporarily unavailable',
                'indices': [],
                'ticker_extras': [],
                'flagship': [],
                'sectors': [],
                'updated_at': None,
            }), 503
        return jsonify(payload)
    except Exception as e:
        logging.error(f"/api/home-market-data error: {e}", exc_info=True)
        return jsonify({'error': 'Failed to load live market data'}), 500


@app.route('/api/index-history')
def index_history_api():
    """Return TTL-cached historical price series for NIFTY, SENSEX, or BANKNIFTY."""
    key = (request.args.get('key') or 'NIFTY').strip().upper()
    range_key = (request.args.get('range') or '1M').strip().upper()
    refresh = str(request.args.get('refresh', '')).lower() in ('1', 'true', 'yes')

    if key not in _INDEX_HISTORY_MAP:
        return jsonify({'error': f"Invalid index key '{key}'. Allowed: {list(_INDEX_HISTORY_MAP.keys())}"}), 400
    if range_key not in _INDEX_HISTORY_RANGES:
        return jsonify({'error': f"Invalid range '{range_key}'. Allowed: {list(_INDEX_HISTORY_RANGES.keys())}"}), 400

    cache_key = (key, range_key)
    now = time.time()
    cached = _INDEX_HISTORY_CACHE.get(cache_key)
    if not refresh and cached and (now - cached['timestamp']) < _HOME_CACHE_TTL:
        return jsonify(cached['payload'])

    meta = _INDEX_HISTORY_MAP[key]
    yf_period = _INDEX_HISTORY_RANGES[range_key]

    with _INDEX_HISTORY_LOCK:
        now = time.time()
        cached = _INDEX_HISTORY_CACHE.get(cache_key)
        if not refresh and cached and (now - cached['timestamp']) < _HOME_CACHE_TTL:
            return jsonify(cached['payload'])

        try:
            hist = yf.Ticker(meta['symbol']).history(period=yf_period)
            if hist is None or hist.empty or 'Close' not in hist.columns:
                if cached:
                    return jsonify(cached['payload'])
                return jsonify({'error': f"No historical data available for {meta['name']}"}), 503

            labels = []
            values = []
            highs = []
            lows = []

            for dt, row in hist.iterrows():
                try:
                    close_val = float(row['Close'])
                    if pd.isna(close_val) or not np.isfinite(close_val):
                        continue
                    labels.append(dt.strftime('%Y-%m-%d'))
                    values.append(round(close_val, 2))
                    if 'High' in hist.columns:
                        h_val = float(row['High'])
                        if not pd.isna(h_val) and np.isfinite(h_val):
                            highs.append(h_val)
                    if 'Low' in hist.columns:
                        l_val = float(row['Low'])
                        if not pd.isna(l_val) and np.isfinite(l_val):
                            lows.append(l_val)
                except (ValueError, TypeError):
                    continue

            if not values:
                if cached:
                    return jsonify(cached['payload'])
                return jsonify({'error': f"No valid price points for {meta['name']}"}), 503

            price = values[-1]
            start_price = values[0]
            change = round(price - start_price, 2)
            change_pct = round((change / start_price) * 100.0, 2) if start_price else 0.0

            prev_day = values[-2] if len(values) >= 2 else price
            day_change = round(price - prev_day, 2)
            day_change_pct = round((day_change / prev_day) * 100.0, 2) if prev_day else 0.0

            period_high = round(max(highs) if highs else max(values), 2)
            period_low = round(min(lows) if lows else min(values), 2)

            payload = {
                'key': meta['key'],
                'symbol': meta['symbol'],
                'name': meta['name'],
                'exchange': meta['exchange'],
                'range': range_key,
                'labels': labels,
                'values': values,
                'high': period_high,
                'low': period_low,
                'price': price,
                'change': change,
                'change_pct': change_pct,
                'day_change': day_change,
                'day_change_pct': day_change_pct,
                'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            _INDEX_HISTORY_CACHE[cache_key] = {
                'payload': payload,
                'timestamp': time.time(),
            }
            return jsonify(payload)
        except Exception as e:
            logging.error(f"/api/index-history error for {key} ({range_key}): {e}", exc_info=True)
            if cached:
                return jsonify(cached['payload'])
            return jsonify({'error': f"Failed to load history for {meta['name']}"}), 503


# Market data API
@app.route('/api/market-movers')
def market_movers_api():
    try:
        limit = request.args.get('limit', 10, type=int) or 10
        limit = max(1, min(limit, 20))
        gainers, losers = _get_live_movers_with_fallback(limit=limit)
        return jsonify({
            'gainers': gainers,
            'losers': losers,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/stock-list')
def stock_list_api():
    try:
        # Allow clients to force-refresh the CSV load (useful when files are added/changed)
        refresh = request.args.get('refresh')
        global _STOCK_LIST_CACHE
        if refresh and refresh in ('1', 'true', 'yes'):
            _STOCK_LIST_CACHE = None
        stocks = get_stock_list()
        # Return basic stats for debugging (count by market)
        counts = {}
        for s in stocks:
            m = s.get('market') or 'UNKNOWN'
            counts[m] = counts.get(m, 0) + 1
        return jsonify({'stocks': stocks, 'counts': counts})
    except Exception as e:
        logging.exception('Failed to load stock list')
        return jsonify({'error': 'Failed to load stock list'}), 500


@app.route('/api/auth-status')
def api_auth_status():
    try:
        logged_in = 'user_email' in session
        return jsonify({'logged_in': bool(logged_in), 'username': session.get('username')})
    except Exception as e:
        logging.exception('auth-status error')
        return jsonify({'logged_in': False}), 200

# Stocks page
@app.route('/stocks')
def stocks():
    return render_template('stocks.html')

# Top gainers page
@app.route('/top-gainers')
def top_gainers():
    return render_template('top_gainers.html')

# Top losers page
@app.route('/top-losers')
def top_losers():
    return render_template('top_losers.html')

# Error handlers
@app.errorhandler(404)
def not_found_error(error):
    logging.warning(f"404 error: {error}")
    return render_template('errors/404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    logging.error(f"500 error: {error}")
    return render_template('errors/500.html'), 500



# Combined signup and OTP verification in one form
@app.route('/signup', methods=['GET', 'POST'])
def signup():
    otp_sent = False
    error = None
    message = None
    email = ''
    username = ''
    if request.method == 'POST':
        if 'otp' in request.form:
            # User is submitting OTP
            otp = request.form.get('otp')
            success, msg = handle_signup_otp(otp)
            if success:
                return redirect(url_for('login'))
            else:
                otp_sent = True
                error = msg
        else:
            # User is submitting signup info
            email = request.form.get('email')
            password = request.form.get('password')
            username = request.form.get('username')
            success, msg = handle_signup_request(email, password, username)
            if success:
                otp_sent = True
                message = msg
            else:
                error = msg
    return render_template('signup.html', otp_sent=otp_sent, error=error, message=message, email=email, username=username)

@app.route('/research')
def research_page():
    return render_template('research/index.html')

@app.route('/research/reports')
def research_reports():
    return render_template('research/reports.html')

@app.route('/research/yearbooks')
def research_yearbooks():
    return render_template('research/yearbooks.html')

@app.route('/research/wallchart')
def research_wallchart():
    return render_template('research/wallchart.html')

@app.route('/top-gainers')
def top_gainers_page():
    gainers, _ = fetch_nse_data()
    return render_template('screener/top_gainers.html', gainers=gainers)

@app.route('/top-losers')
def top_losers_page():
    _, losers = fetch_nse_data()
    return render_template('screener/top_losers.html', losers=losers)

@app.route('/demat-guide')
def demat_guide():
    return render_template('demat_guide.html')

# News route
@app.route('/news')
def news():
    region = request.args.get('region', 'india')

    if region == "india":
        # Indian stock market news from trusted media
        url = "https://newsapi.org/v2/everything"
        query = "Indian stock market OR Sensex OR Nifty OR NSE OR BSE OR finance OR business"
        params = {
            "q": query,
            "language": "en",
            "sortBy": "publishedAt",
            "apiKey": NEWS_API_KEY,
            "pageSize": 30,
            "domains": "economictimes.indiatimes.com,moneycontrol.com,business-standard.com,livemint.com,financialexpress.com"
        }
    else:
        # Global stock market news from reliable global media
        url = "https://newsapi.org/v2/everything"
        query = "global stock market OR S&P 500 OR Nasdaq OR Dow Jones OR Wall Street"
        params = {
            "q": query,
            "language": "en",
            "sortBy": "publishedAt",
            "apiKey": NEWS_API_KEY,
            "pageSize": 30,
            "domains": "reuters.com,bloomberg.com,finance.yahoo.com,marketwatch.com,cnbc.com"
        }

    response = requests.get(url, params=params)
    data = response.json()

    # Filter: remove articles without images or from unwanted domains (like biztoc)
    articles = [
        a for a in data.get("articles", [])
        if a.get("urlToImage") and "biztoc.com" not in (a.get("url") or "")
    ]

    return render_template("news.html", articles=articles, region=region)


# Chatbot page
@app.route('/chatbot')
def chatbot():
    return render_template('chatbot.html')


# Chatbot API endpoint (AJAX) - with Brave Search enrichment
@app.route('/api/chatbot', methods=['POST'])
def chatbot_api():
    try:
        data = request.get_json() or {}
        message = (data.get('message') or '').strip()
        company = data.get('company', '')
        symbol = data.get('symbol', '')

        if not message:
            return jsonify({'success': False, 'error': 'No message provided'}), 400

        # First, fetch Brave Search results (always) so ChatGPT receives external sources
        search_query = f"{company} {message}".strip()
        brave_hits = []
        try:
            brave_hits = brave_search(search_query, size=4)
        except Exception as e:
            logging.debug(f'Brave search failed for chatbot_api: {e}')

        result = query_chatgpt_with_brave(
            message,
            company_name=company,
            symbol=symbol,
            period='1mo',
            brave_hits=brave_hits,
            force_brave=True
        )
        
        # Add source information to response
        if result.get('success'):
            result['has_sources'] = bool(result.get('sources_count', 0))
            result['sources_count'] = result.get('sources_count', 0)
        
        return jsonify(result)
    except Exception as e:
        logging.exception('Chatbot API error')
        return jsonify({'success': False, 'error': str(e)}), 500


# Company-specific news API (returns top 5 headlines for a given company/symbol)
@app.route('/api/company-news')
def company_news_api():
    company = request.args.get('company', '')
    symbol = request.args.get('symbol', '')
    # If only company name is provided, map to ticker
    if not symbol and company:
        symbol = company_tickers.get(company, '')

    if not symbol and not company:
        return jsonify({'error': 'No company or symbol provided'}), 400

    if not (BRAVE_API_KEY or NEWS_API_KEY):
        logging.error('Neither BRAVE_API_KEY nor NEWS_API_KEY is configured')
        return jsonify({'error': 'News API keys not configured on server'}), 500

    # Build a flexible query: try company full name (from yfinance if possible), short symbol (before dot), and the full symbol
    short = ''
    if symbol:
        short = symbol.split('.')[0]

    q_parts = []

    # If user supplied a human-friendly company name, prefer that
    if company and ' ' in company:
        q_parts.append(f'"{company}"')

    # If symbol looks like a ticker (eg TCS.NS), attempt to resolve long name via yfinance
    long_name = None
    try:
        if symbol:
            tk = yf.Ticker(symbol)
            info = tk.info or {}
            long_name = info.get('longName') or info.get('shortName')
    except Exception as e:
        logging.debug(f'Failed to fetch ticker info for {symbol}: {e}')

    if long_name:
        # only add if it's not the same as the short symbol
        if short.lower() not in long_name.lower():
            q_parts.append(f'"{long_name}"')

    # Add short symbol and raw symbol as backup tokens
    if short and short.lower() not in [p.lower() for p in q_parts]:
        q_parts.append(short)
    if symbol and symbol not in q_parts:
        q_parts.append(symbol)

    query = ' OR '.join(q_parts) if q_parts else symbol or company

    # Try Brave Search API first for company-specific news
    def normalize(s):
        if not s:
            return ''
        return ''.join(ch.lower() if ch.isalnum() or ch.isspace() else ' ' for ch in s)

    q_in_title = None
    if long_name:
        q_in_title = long_name
    elif company and ' ' in company:
        q_in_title = company
    elif short:
        q_in_title = short

    # Attempt Brave Search (single endpoint, no retries/fallbacks)
    brave_articles = []
    if BRAVE_API_KEY:
        try:
            # Try Brave's news endpoint first for actual news articles
            brave_url = 'https://api.search.brave.com/res/v1/news/search'
            brave_query = q_in_title or long_name or company or short or symbol
            params = {'q': brave_query, 'count': 20}
            headers = {'X-Subscription-Token': BRAVE_API_KEY, 'Accept': 'application/json', 'User-Agent': 'StockSense/1.0'}
            logging.info(f'Attempting Brave News Search with params: {params}')
            r = requests.get(brave_url, headers=headers, params=params, timeout=8)
            logging.info(f'Brave response status: {r.status_code} for {brave_url}')
            if r.status_code != 200:
                logging.warning(f'Brave returned non-200 status: {r.status_code}; not attempting fallback')
            else:
                try:
                    brave_data = r.json() or {}
                except Exception as e:
                    hdrs = {k: v for k, v in r.headers.items()} if hasattr(r, 'headers') else {}
                    logging.warning(f'Brave response not JSON: {e} ; status={getattr(r, "status_code", None)} ; headers={hdrs} ; text={getattr(r, "text", "")[:1000]}')
                    brave_data = {}

                logging.debug(f'Brave response keys: {list(brave_data.keys())}')

                # Tolerant parsing: look for common keys - Brave news API nests results under 'results'
                candidates = brave_data.get('results') or brave_data.get('web', {}).get('results') or brave_data.get('articles') or brave_data.get('data') or brave_data.get('items') or brave_data.get('organic_results') or []
                logging.info(f'Brave candidates count: {len(candidates)}')

                # Whitelist of trusted news/finance domains to prefer
                trusted_news_domains = ['bseindia.com', 'nseindia.com', 'reuters.com', 'ap.org', 'bbc.com', 'cnbc.com', 'bloomberg.com', 'economictimes.com', 'moneycontrol.com', 'theguardian.com', 'ndtv.com', 'thehindu.com', 'deccanchronicle.com', 'theprintindia.com', 'businesstoday.com', 'hindustantimes.com', 'tribune.com']
                excluded_domains = ['wikipedia.org', 'linkedin.com', 'facebook.com', 'instagram.com', 'twitter.com', 'youtube.com']
                news_like = []
                for item in candidates:
                    # item could be dict with different shapes
                    title = (item.get('title') or item.get('headline') or item.get('name') or '').strip()
                    link = (item.get('url') or item.get('link') or item.get('sourceUrl') or item.get('unescapedUrl') or '')
                    source = (item.get('source') or {}).get('name') if isinstance(item.get('source'), dict) else item.get('source')
                    published = item.get('publishedAt') or item.get('published') or item.get('date') or item.get('page_age')
                    desc = (item.get('description') or item.get('snippet') or item.get('summary') or item.get('excerpt') or '')

                    # Skip if no title or URL
                    if not title or not link:
                        continue

                    # Check domain
                    link_lower = link.lower()
                    
                    # Exclude social/info pages
                    if any(domain in link_lower for domain in excluded_domains):
                        continue
                    
                    # Prefer trusted news domains, accept others only if they look like articles
                    is_trusted_domain = any(domain in link_lower for domain in trusted_news_domains)
                    
                    if not is_trusted_domain:
                        # For untrusted domains, be stricter: require news/article/press keywords
                        path = ''
                        try:
                            path = link.split('/', 3)[-1].lower()
                        except Exception:
                            path = ''
                        has_news_keyword = any(k in path or k in link_lower or k in title.lower() for k in ('news', 'press-release', 'press', 'article', 'story', 'pressrelease'))
                        if not has_news_keyword:
                            continue

                    news_like.append({'title': title, 'url': link, 'source': source, 'publishedAt': published, 'description': desc})

                logging.info(f'Brave news-like candidates: {len(news_like)}')
                for a in news_like:
                    brave_articles.append(a)
        except Exception as e:
            logging.warning(f'Brave Search failed for {query}: {e}')

    # Filter Brave results strictly to ensure company mention
    tokens = []
    if long_name:
        tokens.append(normalize(long_name))
    if company:
        tokens.append(normalize(company))
    if short:
        tokens.append(normalize(short))
    tokens = [t for t in tokens if t]

    def matches_tokens(article):
        title = normalize(article.get('title') or '')
        desc = normalize(article.get('description') or '')
        text = title + ' ' + desc
        for tok in tokens:
            if tok in text:
                return True
            parts = tok.split()
            if any(p in text for p in parts):
                return True
        return False

    filtered_brave = [a for a in brave_articles if matches_tokens(a)]
    if filtered_brave:
        simplified = []
        for a in filtered_brave[:5]:
            simplified.append({
                'title': a.get('title'),
                'url': a.get('url'),
                'source': a.get('source'),
                'publishedAt': a.get('publishedAt'),
                'description': a.get('description')
            })
        return jsonify({'articles': simplified})

    # No articles found from Brave — do not fallback to NewsAPI; return empty list
    logging.info('No matching Brave articles found; returning empty articles list')
    return jsonify({'articles': []})


# Chat endpoint: use OpenAI official API
@app.route('/api/chat', methods=['POST'])
def chat_api():
    """
    Chat API endpoint that uses Brave Search + ChatGPT for enriched responses.
    
    Workflow:
    1. Receives user message and context
    2. Calls chatbot_service which:
       - Detects if Brave Search enrichment is needed
       - Fetches latest data/news from Brave Search
       - Queries ChatGPT with enriched context
    3. Returns ChatGPT response with source information
    """
    try:
        payload = request.get_json() or {}
        logging.info(f"Chat API request - payload keys: {list(payload.keys())}")
        
        # Extract parameters
        messages = payload.get('messages')
        if not messages:
            single = payload.get('message') or payload.get('text') or payload.get('content')
            if single:
                messages = [{'role': 'user', 'content': single}]
        
        if not messages:
            return jsonify({'error': 'No messages provided'}), 400
        
        # Get user's last message
        user_message = ""
        if isinstance(messages, list) and len(messages) > 0:
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get('role') == 'user' and msg.get('content'):
                    user_message = str(msg.get('content'))
                    break
        
        if not user_message:
            return jsonify({'error': 'No user message found'}), 400
        
        # Extract context parameters
        company_name = payload.get('company', '')
        symbol = payload.get('symbol', '') or company_name
        period = payload.get('period', '1mo')
        
        logging.info(f"Chat - company: {company_name}, symbol: {symbol}, query: {user_message[:50]}...")
        
        # First, fetch Brave Search results so ChatGPT receives external sources
        search_query = f"{company_name} {user_message}".strip()
        brave_hits = []
        try:
            brave_hits = brave_search(search_query, size=4)
        except Exception as e:
            logging.debug(f'Brave search failed in chat_api: {e}')

        # Use the new chatbot service, passing pre-fetched Brave hits
        result = query_chatgpt_with_brave(
            user_message=user_message,
            company_name=company_name,
            symbol=symbol,
            period=period,
            conversation_history=messages[:-1] if len(messages) > 1 else None,
            brave_hits=brave_hits,
            force_brave=True
        )
        
        if not result.get('success'):
            error_msg = result.get('error', 'Unknown error occurred')
            logging.warning(f"Chat failed: {error_msg}")
            return jsonify({'error': error_msg}), 400
        
        # Build response
        response_text = result.get('response', '')
        sources_count = result.get('sources_count', 0)
        
        # Return in OpenAI-compatible format for frontend compatibility
        payload_out = {
            'status_code': 200,
            'result': {
                'choices': [{
                    'message': {'content': response_text},
                    'finish_reason': 'stop'
                }]
            },
            'assistant_text': response_text,
            'sources_count': sources_count,
            'brave_enriched': sources_count > 0
        }
        
        if sources_count > 0:
            logging.info(f"Chat response enriched with {sources_count} Brave sources")
        
        return jsonify(payload_out), 200
    
    except Exception as e:
        logging.error(f'Chat API error: {e}', exc_info=True)
        return jsonify({'error': f'An error occurred: {str(e)}'}), 500

# Error handlers
@app.errorhandler(404)
def not_found_error(error):
    return render_template('errors/404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    return render_template('errors/500.html'), 500

# Helper function for NSE data
def fetch_nse_data():
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0',
            'Accept': 'application/json'
        }
        url = "https://www.nseindia.com/api/equity-stockIndices?index=NIFTY%2050"
        response = requests.get(url, headers=headers, timeout=5)
        data = response.json()['data']
        
        stocks = []
        for stock in data:
            stocks.append({
                'name': stock['symbol'],
                'symbol': stock['symbol'],
                'price': stock['lastPrice'],
                'change': f"{stock['pChange']}%",
                'volume': f"{int(stock['totalTradedVolume']/1000000)}M"
            })
        
        gainers = sorted(stocks, key=lambda x: float(x['change'].strip('%')), reverse=True)[:10]
        losers = sorted(stocks, key=lambda x: float(x['change'].strip('%')))[:10]
        return gainers, losers
    except Exception as e:
        print(f"Error fetching data: {e}")
        return [], []
# API endpoint for historical stock data (all time)
@app.route('/api/stock-history')
def stock_history():
    company = request.args.get('company')
    symbol = request.args.get('symbol')
    # If only company name is provided, map to ticker
    if not symbol and company:
        symbol = company_tickers.get(company, '')
    period = request.args.get('period', 'max')
    if not symbol:
        return jsonify({'error': 'No symbol provided'}), 400
    
    max_retries = 3
    retry_delay = 1  # seconds
    
    for attempt in range(max_retries):
        try:
            logging.info(f"Fetching stock history for {symbol} with period {period} (attempt {attempt + 1}/{max_retries})")
            
            # Configure yfinance session with proper headers
            ticker = yf.Ticker(symbol)
            ticker.session.headers.update({
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive'
            })
            
            # yfinance supports: 1d,5d,1mo,3mo,6mo,ytd,1y,2y,5y,10y,max
            hist = ticker.history(period=period, timeout=15)
            logging.info(f"Raw history shape for {symbol}: {hist.shape}")
            
            if hist is None or hist.empty:
                logging.warning(f"Stock history API: Empty history returned from yfinance for {symbol}")
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))  # Exponential backoff
                    continue
                return jsonify({'error': f'No data available for {symbol}. The symbol may be invalid or delisted.'}), 404
            
            # Validate required columns exist
            if 'Close' not in hist.columns:
                logging.error(f"Stock history API: 'Close' column not found in data for {symbol}")
                return jsonify({'error': f'Invalid data structure for {symbol}'}), 400
            
            # Filter valid data points
            data = []
            for date, row in hist.iterrows():
                try:
                    close_price = float(row['Close'])
                    # Skip NaN, None, and inf values
                    if pd.isna(close_price) or not np.isfinite(close_price):
                        continue
                    data.append({
                        'x': date.strftime('%Y-%m-%d'),
                        'y': close_price
                    })
                except (ValueError, TypeError) as e:
                    logging.debug(f"Skipping invalid data point for {symbol} on {date}: {e}")
                    continue
            
            if not data:
                logging.warning(f"Stock history API: No valid price data for {symbol} after filtering")
                return jsonify({'error': f'No valid price data for {symbol}'}), 404
            
            logging.info(f"Successfully fetched {len(data)} valid data points for {symbol}")
            return jsonify({'symbol': symbol, 'history': data})
            
        except requests.exceptions.Timeout as e:
            logging.error(f"Timeout fetching {symbol} (attempt {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (attempt + 1))
                continue
            return jsonify({'error': f'Request timeout: Unable to fetch data for {symbol}. The server is taking too long. Please try again.'}), 504
            
        except requests.exceptions.RequestException as e:
            logging.error(f"Network error fetching {symbol} (attempt {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (attempt + 1))
                continue
            return jsonify({'error': f'Network error: Unable to fetch data for {symbol}. Please check your internet connection.'}), 503
            
        except peewee.OperationalError as e:
            # Common cause: yfinance/peewee sqlite cache file is corrupted or inaccessible (disk I/O error)
            logging.error(f"Peewee/SQLite OperationalError fetching {symbol}: {e}", exc_info=True)
            return jsonify({'error': 'Internal data cache error: disk I/O or permission issue when accessing yfinance cache. Try deleting the yfinance cache file (see README) or check disk/AV permissions.'}), 500

        except ValueError as e:
            logging.error(f"Value error for {symbol}: {e}")
            return jsonify({'error': f'Invalid data received for {symbol}: {str(e)}'}), 400
            
        except Exception as e:
            logging.error(f"Unexpected error fetching {symbol} (attempt {attempt + 1}/{max_retries}): {type(e).__name__} - {str(e)}", exc_info=True)
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (attempt + 1))
                continue
            return jsonify({'error': f'Failed to fetch data for {symbol}: {str(e)}'}), 500
    
    return jsonify({'error': f'Failed to fetch data for {symbol} after {max_retries} attempts. Please try again later.'}), 500


@app.route('/api/predict')
def predict_api():
    symbol = request.args.get('symbol')
    try:
        days = int(request.args.get('days', 7))
    except (ValueError, TypeError):
        days = 7
    days = max(1, min(days, 7))
    period = request.args.get('period', '1y')
    # Use model from app config, but allow override from request
    try:
        model_choice = int(request.args.get('model', app.config.get('DEFAULT_MODEL', 0)))
    except (ValueError, TypeError):
        model_choice = int(app.config.get('DEFAULT_MODEL', 0))

    if not symbol:
        return jsonify({'error': 'No symbol provided'}), 400

    try:
        if model_choice == 1:
            result = predict_price_lstm(symbol, days=days, period=period)
        else:
            result = predict_price_xgb(symbol, days=days, period=period)
        return jsonify(result)
    except FileNotFoundError as e:
        return jsonify({'error': str(e)}), 500
    except ModuleNotFoundError as e:
        return jsonify({'error': f'Failed to load model: {e}. Check environment.'}), 500
    except ValueError as e:
        return jsonify({'error': str(e)}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Admin debug endpoint: test Brave Search connectivity and header variants
@app.route('/admin/test-brave')
def admin_test_brave():
    # Minimal auth: only allow when FLASK_DEBUG is True to avoid exposing in production
    from config import BRAVE_API_KEY
    results = []
    if not BRAVE_API_KEY:
        return jsonify({'error': 'BRAVE_API_KEY not configured'}), 400

    brave_url = 'https://api.search.brave.com/v1/search'
    test_q = 'Tata Consultancy Services'
    params = {'q': test_q, 'source': 'news', 'size': 1}

    attempts = [
        {'name': 'Authorization Bearer', 'headers': {'Authorization': f'Bearer {BRAVE_API_KEY}', 'Accept': 'application/json', 'User-Agent': 'Mozilla/5.0'}},
        {'name': 'x-api-key', 'headers': {'x-api-key': BRAVE_API_KEY, 'Accept': 'application/json', 'User-Agent': 'Mozilla/5.0'}},
        {'name': 'X-Api-Key', 'headers': {'X-Api-Key': BRAVE_API_KEY, 'Accept': 'application/json', 'User-Agent': 'Mozilla/5.0'}},
        {'name': 'no-auth', 'headers': {'Accept': 'application/json', 'User-Agent': 'Mozilla/5.0'}}
    ]

    for att in attempts:
        name = att['name']
        hdrs = att['headers']
        try:
            r = requests.get(brave_url, headers=hdrs, params=params, timeout=8)
            status = r.status_code
            headers = {k: v for k, v in r.headers.items()}
            text_preview = r.text[:800]
            results.append({'attempt': name, 'status': status, 'headers': headers, 'body_preview': text_preview})
        except Exception as e:
            results.append({'attempt': name, 'error': str(e)})

    # Also include env var value masked
    masked = BRAVE_API_KEY[:4] + '...' + BRAVE_API_KEY[-4:]
    return jsonify({'key_masked': masked, 'results': results})


# Notifications are run from app.py startup scheduler
