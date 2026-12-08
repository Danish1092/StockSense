import numpy as np
import pandas as pd
import yfinance as yf
from typing import Dict, Any
import os
import joblib
import math
import time
import logging
import requests

def _get_features_df(symbol: str, period: str = '1y') -> pd.DataFrame:
    """Fetch yfinance history and calculate all features required by the model."""
    max_retries = 3
    retry_delay = 1
    
    for attempt in range(max_retries):
        try:
            ticker = yf.Ticker(symbol)
            # Configure session with proper headers
            ticker.session.headers.update({
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
            })
            
            df = ticker.history(period=period, timeout=10)
            
            if df.empty:
                logging.warning(f'Empty history from yfinance for symbol {symbol} (attempt {attempt + 1}/{max_retries})')
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))
                    continue
                raise ValueError(f'No historical data from yfinance for symbol {symbol}. The symbol may be invalid or delisted.')
            
            # Calculate all indicators, preserving yfinance column names
            df['Daily_Return'] = df['Close'].pct_change()
            df['Log_Return'] = np.log1p(df['Daily_Return'])
            df['MA10'] = df['Close'].rolling(10).mean()
            df['MA20'] = df['Close'].rolling(20).mean()
            df['MA50'] = df['Close'].rolling(50).mean()
            df['EMA10'] = df['Close'].ewm(span=10, adjust=False).mean()
            df['EMA20'] = df['Close'].ewm(span=20, adjust=False).mean()
            df['Volatility'] = df['Daily_Return'].rolling(20).std()

            # RSI
            delta = df['Close'].diff()
            gain = delta.where(delta > 0, 0).rolling(window=14).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
            rs = gain / loss
            df['RSI'] = 100 - (100 / (1 + rs))

            # MACD
            exp1 = df['Close'].ewm(span=12, adjust=False).mean()
            exp2 = df['Close'].ewm(span=26, adjust=False).mean()
            df['MACD'] = exp1 - exp2
            df['Signal_Line'] = df['MACD'].ewm(span=9, adjust=False).mean()

            # Bollinger Bands
            df['BB_Middle'] = df['Close'].rolling(window=20).mean()
            std = df['Close'].rolling(window=20).std()
            df['BB_Upper'] = df['BB_Middle'] + (std * 2)
            df['BB_Lower'] = df['BB_Middle'] - (std * 2)

            # Ensure 'Adj Close' exists
            if 'Adj Close' not in df.columns:
                df['Adj Close'] = df['Close']
            
            result = df.dropna()
            if result.empty:
                raise ValueError(f'Insufficient data after calculating indicators for {symbol}')
            
            logging.info(f'Successfully fetched and processed {len(result)} rows for {symbol}')
            return result
            
        except requests.exceptions.RequestException as e:
            logging.error(f'Network error fetching {symbol} (attempt {attempt + 1}/{max_retries}): {e}')
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (attempt + 1))
                continue
            raise ValueError(f'Network error: Unable to fetch data for {symbol}. Please check your internet connection.')
            
        except Exception as e:
            logging.error(f'Error processing {symbol} (attempt {attempt + 1}/{max_retries}): {e}')
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (attempt + 1))
                continue
            raise
    
    raise ValueError(f'Failed to fetch data for {symbol} after {max_retries} attempts')


def predict_price_lstm(symbol: str, days: int = 7, period: str = '1y') -> Dict[str, Any]:
    """Load yfinance history, load `model/lstm_model.pkl`, and return recursive predictions.

    Returns a JSON-serializable dict with keys: symbol, model, predictions, last_date, last_close.
    Raises FileNotFoundError, ModuleNotFoundError, ValueError, or other Exceptions on failure.
    """
    if not symbol:
        raise ValueError('No symbol provided')

    days = max(1, min(int(days or 7), 7))

    features = [
        'Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume',
        'Daily_Return', 'Log_Return', 'MA10', 'MA20', 'MA50',
        'EMA10', 'EMA20', 'Volatility', 'RSI',
        'MACD', 'Signal_Line', 'BB_Middle', 'BB_Upper', 'BB_Lower'
    ]
    time_step = 60

    # Fetch initial data
    df = _get_features_df(symbol, period='1y')
    if len(df) < time_step:
        raise ValueError(f'Not enough historical data to create a feature window of {time_step} days.')

    last_date = pd.to_datetime(df.index[-1])
    last_close = float(df['Close'].iloc[-1])

    # Compute stock's actual recent 20-day daily return volatility (sigma)
    recent_returns = df['Close'].pct_change().dropna().tail(20)
    sigma = float(recent_returns.std()) if len(recent_returns) >= 5 else 0.012
    if not np.isfinite(sigma) or sigma <= 0:
        sigma = 0.012

    # Smooth volatility-scaled daily cap (~0.8% to 2.2%) & cumulative 7-day envelope (~4% to 7.5%)
    max_step = min(max(1.8 * sigma, 0.008), 0.022)
    scale = max(2.0 * max_step, 0.025)
    max_cum = min(max(4.0 * sigma, 0.04), 0.075)
    min_price_bound = last_close * (1.0 - max_cum)
    max_price_bound = last_close * (1.0 + max_cum)

    # Load models and scalers
    model_path = os.path.join('model', 'lstm_model.pkl')
    scaler_x_path = os.path.join('model', 'scaler_X.pkl')
    scaler_y_path = os.path.join('model', 'scaler_y.pkl')

    if not all(os.path.exists(p) for p in [model_path, scaler_x_path, scaler_y_path]):
        raise FileNotFoundError('A required model or scaler file is missing.')

    model = joblib.load(model_path)
    scaler_X = joblib.load(scaler_x_path)
    scaler_y = joblib.load(scaler_y_path)

    # Anchor to the model's own baseline on the previous window to eliminate Day-1 level-offset jumps
    if len(df) > time_step:
        prev_seq = df[features].iloc[-(time_step + 1):-1]
        prev_scaled = scaler_X.transform(prev_seq).reshape(1, time_step, len(features))
        prev_raw = model.predict(prev_scaled, verbose=0)
        prev_model_price = float(scaler_y.inverse_transform(prev_raw.reshape(-1, 1))[0][0])
        if not np.isfinite(prev_model_price) or prev_model_price <= 0:
            prev_model_price = last_close
    else:
        prev_model_price = last_close

    # Recursive prediction loop anchored smoothly to last_close
    predictions_list = []
    current_df = df.copy()
    current_price = last_close

    for i in range(1, days + 1):
        # Prepare input features from the last `time_step` days
        last_sequence_df = current_df[features].iloc[-time_step:]

        # Scale the 2D data (60, 20)
        scaled_sequence = scaler_X.transform(last_sequence_df)

        # Reshape for LSTM model
        X = scaled_sequence.reshape(1, time_step, len(features))

        # Predict one step ahead in model space
        raw_pred = model.predict(X, verbose=0)
        raw_model_price = float(scaler_y.inverse_transform(raw_pred.reshape(-1, 1))[0][0])

        # Derive directional return from model's step delta + gentle level cue
        step_ret = (raw_model_price - prev_model_price) / max(abs(prev_model_price), 1e-6)
        level_ret = (raw_model_price - current_price) / max(abs(current_price), 1e-6)
        raw_return = 0.85 * step_ret + 0.15 * level_ret
        if not np.isfinite(raw_return):
            raw_return = 0.0

        # Smooth tanh-bounded daily step with gentle progressive damping over days 1..7
        damping = 0.94 ** (i - 1)
        bounded_ret = max_step * damping * math.tanh(raw_return / scale)
        predicted_price = current_price * (1.0 + bounded_ret)
        predicted_price = min(max(predicted_price, min_price_bound), max_price_bound)

        prev_model_price = raw_model_price if (np.isfinite(raw_model_price) and raw_model_price > 0) else prev_model_price
        current_price = predicted_price

        # Store the prediction
        next_pred_date = last_date + pd.Timedelta(days=i)
        predictions_list.append({'x': next_pred_date.strftime('%Y-%m-%d'), 'y': round(float(predicted_price), 4)})

        # Append the prediction to the dataframe to be used in the next iteration
        new_row = last_sequence_df.iloc[-1:].copy()
        new_row.index = [next_pred_date]
        for col in ['Open', 'High', 'Low', 'Close', 'Adj Close']:
            new_row[col] = predicted_price
        new_row['Daily_Return'] = bounded_ret
        new_row['Log_Return'] = math.log1p(bounded_ret)

        current_df = pd.concat([current_df, new_row])
        current_df.ffill(inplace=True)

    return {
        'symbol': symbol,
        'model': 'lstm_model.pkl',
        'predictions': predictions_list,
        'last_date': last_date.strftime('%Y-%m-%d'),
        'last_close': last_close
    }
