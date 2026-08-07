"""
indicator.py
============

Perhitungan indikator teknikal murni menggunakan pandas & numpy sehingga tidak
bergantung pada versi library `ta` tertentu (lebih stabil di produksi).

Indikator yang dihitung:
    - EMA 20 / 50 / 200
    - RSI 14
    - MACD (12, 26, 9) + histogram
    - Bollinger Band (20, 2)
    - ATR 14
    - ADX 14 (+DI / -DI)
    - Volume SMA 20
    - VWAP (kumulatif atas window)
    - Stochastic RSI (%K, %D)

Fungsi utama: `compute_indicators(df) -> IndicatorSnapshot`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

import config


@dataclass
class IndicatorSnapshot:
    """Nilai indikator pada bar terakhir (plus bar sebelumnya untuk deteksi cross)."""

    close: float
    high: float
    low: float
    volume: float

    ema_fast: float
    ema_mid: float
    ema_slow: float
    ema_fast_prev: float
    ema_mid_prev: float

    rsi: float
    rsi_prev: float

    macd: float
    macd_signal: float
    macd_hist: float
    macd_prev: float
    macd_signal_prev: float
    macd_hist_prev: float

    bb_upper: float
    bb_mid: float
    bb_lower: float
    bb_width: float

    atr: float
    atr_prev: float
    atr_sma: float

    adx: float
    di_plus: float
    di_minus: float

    vol_sma: float
    vwap: float

    stoch_k: float
    stoch_d: float
    stoch_k_prev: float
    stoch_d_prev: float

    # Struktur harga (support/resistance dari swing)
    swing_high: float
    swing_low: float

    n_bars: int

    # Divergensi RSI vs harga: "" | "bullish" | "bearish"
    rsi_divergence: str = ""


def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    # Wilder smoothing
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Bila avg_loss == 0 -> RSI 100 ; bila avg_gain == 0 -> RSI 0
    rsi = rsi.where(avg_loss != 0.0, 100.0)
    rsi = rsi.where(avg_gain != 0.0, rsi)
    rsi = rsi.mask((avg_gain == 0.0) & (avg_loss != 0.0), 0.0)
    return rsi.fillna(50.0)


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int) -> pd.Series:
    tr = _true_range(high, low, close)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    plus_dm = pd.Series(plus_dm, index=high.index)
    minus_dm = pd.Series(minus_dm, index=high.index)

    atr = _atr(high, low, close, period)
    atr_safe = atr.replace(0.0, np.nan)

    di_plus = 100.0 * (
        plus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr_safe
    )
    di_minus = 100.0 * (
        minus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr_safe
    )

    dx_denom = (di_plus + di_minus).replace(0.0, np.nan)
    dx = 100.0 * (di_plus - di_minus).abs() / dx_denom
    adx = dx.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()

    return adx.fillna(0.0), di_plus.fillna(0.0), di_minus.fillna(0.0)


def _stoch_rsi(
    close: pd.Series,
    rsi_period: int,
    k: int,
    d: int,
) -> tuple[pd.Series, pd.Series]:
    rsi = _rsi(close, rsi_period)
    min_rsi = rsi.rolling(rsi_period).min()
    max_rsi = rsi.rolling(rsi_period).max()
    denom = (max_rsi - min_rsi).replace(0.0, np.nan)
    stoch = ((rsi - min_rsi) / denom) * 100.0
    stoch = stoch.fillna(50.0)
    stoch_k = stoch.rolling(k).mean()
    stoch_d = stoch_k.rolling(d).mean()
    return stoch_k.fillna(50.0), stoch_d.fillna(50.0)


def _vwap(df: pd.DataFrame) -> pd.Series:
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    cum_vol = df["volume"].cumsum().replace(0.0, np.nan)
    cum_tp_vol = (typical * df["volume"]).cumsum()
    return (cum_tp_vol / cum_vol).fillna(df["close"])


def _swing_levels(df: pd.DataFrame, window: int = 20) -> tuple[float, float]:
    """
    Support/resistance dari swing tertinggi/terendah, dihitung dari bar-bar
    SEBELUM bar terakhir (mengecualikan candle yang sedang terbentuk) agar
    breakout di atas resistance sebelumnya benar-benar terdeteksi.
    """
    prior = df.iloc[-(window + 1):-1]
    if prior.empty:
        prior = df.tail(window)
    return float(prior["high"].max()), float(prior["low"].min())


def _divergence(close: pd.Series, rsi: pd.Series, lookback: int) -> str:
    """Deteksi divergensi RSI vs harga sederhana atas `lookback` bar terakhir.

    Bandingkan paruh awal vs paruh akhir window:
      * Bullish: harga low lebih rendah TAPI RSI low lebih tinggi.
      * Bearish: harga high lebih tinggi TAPI RSI high lebih rendah.
    """
    if len(close) < lookback + 1 or lookback < 4:
        return ""
    c = close.iloc[-lookback:]
    r = rsi.iloc[-lookback:]
    half = lookback // 2
    # Bullish (potensi pembalikan naik)
    if c.iloc[half:].min() < c.iloc[:half].min() and r.iloc[half:].min() > r.iloc[:half].min():
        return "bullish"
    # Bearish (potensi pembalikan turun)
    if c.iloc[half:].max() > c.iloc[:half].max() and r.iloc[half:].max() < r.iloc[:half].max():
        return "bearish"
    return ""


def compute_indicators(df: pd.DataFrame) -> Optional[IndicatorSnapshot]:
    """
    Hitung seluruh indikator dari dataframe OHLCV.

    df wajib memiliki kolom: time, open, high, low, close, volume (urut naik).
    Kembalikan None bila data tidak cukup.
    """
    min_bars = max(config.EMA_SLOW, config.ADX_PERIOD * 3, config.BB_PERIOD) + 5
    if df is None or len(df) < min_bars:
        return None

    df = df.copy()
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    ema_fast = _ema(close, config.EMA_FAST)
    ema_mid = _ema(close, config.EMA_MID)
    ema_slow = _ema(close, config.EMA_SLOW)

    rsi = _rsi(close, config.RSI_PERIOD)

    macd_line = _ema(close, config.MACD_FAST) - _ema(close, config.MACD_SLOW)
    macd_signal = _ema(macd_line, config.MACD_SIGNAL)
    macd_hist = macd_line - macd_signal

    bb_mid = close.rolling(config.BB_PERIOD).mean()
    bb_std = close.rolling(config.BB_PERIOD).std(ddof=0)
    bb_upper = bb_mid + config.BB_STD * bb_std
    bb_lower = bb_mid - config.BB_STD * bb_std
    bb_width = ((bb_upper - bb_lower) / bb_mid.replace(0.0, np.nan)).fillna(0.0)

    atr = _atr(high, low, close, config.ATR_PERIOD)
    atr_sma = atr.rolling(config.ATR_PERIOD).mean()

    adx, di_plus, di_minus = _adx(high, low, close, config.ADX_PERIOD)

    vol_sma = volume.rolling(config.VOL_SMA_PERIOD).mean()
    vwap = _vwap(df)

    stoch_k, stoch_d = _stoch_rsi(
        close, config.STOCH_RSI_PERIOD, config.STOCH_K, config.STOCH_D
    )

    swing_high, swing_low = _swing_levels(df, window=20)
    divergence = _divergence(close, rsi, config.DIVERGENCE_LOOKBACK)

    def last(s: pd.Series, i: int = -1) -> float:
        val = s.iloc[i]
        if pd.isna(val):
            return 0.0
        return float(val)

    return IndicatorSnapshot(
        close=last(close),
        high=last(high),
        low=last(low),
        volume=last(volume),
        ema_fast=last(ema_fast),
        ema_mid=last(ema_mid),
        ema_slow=last(ema_slow),
        ema_fast_prev=last(ema_fast, -2),
        ema_mid_prev=last(ema_mid, -2),
        rsi=last(rsi),
        rsi_prev=last(rsi, -2),
        macd=last(macd_line),
        macd_signal=last(macd_signal),
        macd_hist=last(macd_hist),
        macd_prev=last(macd_line, -2),
        macd_signal_prev=last(macd_signal, -2),
        macd_hist_prev=last(macd_hist, -2),
        bb_upper=last(bb_upper),
        bb_mid=last(bb_mid),
        bb_lower=last(bb_lower),
        bb_width=last(bb_width),
        atr=last(atr),
        atr_prev=last(atr, -2),
        atr_sma=last(atr_sma),
        adx=last(adx),
        di_plus=last(di_plus),
        di_minus=last(di_minus),
        vol_sma=last(vol_sma),
        vwap=last(vwap),
        stoch_k=last(stoch_k),
        stoch_d=last(stoch_d),
        stoch_k_prev=last(stoch_k, -2),
        stoch_d_prev=last(stoch_d, -2),
        swing_high=swing_high,
        swing_low=swing_low,
        n_bars=len(df),
        rsi_divergence=divergence,
    )
