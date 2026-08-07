"""
backtest.py
===========

**Mesin replay** — menjalankan ulang logika sinyal EWS atas candle historis
supaya winrate/expectancy bisa **diukur**, bukan ditebak dari 20 sampel.

Kenapa ada: riwayat live hanya menghasilkan puluhan trade per hari. Endpoint
`history_v2` Indodax ternyata **tidak membatasi kedalaman** (`CANDLE_LOOKBACK`
di config.py itu batas yang kita pasang sendiri) — 60 hari 5m = ~17.281 bar per
pair × ~490 pair IDR. Itu ribuan sinyal, cukup untuk menguji aturan.

Alur:
  1. `fetch_history` — tarik candle dalam + cache ke disk (sekali tarik, dipakai
     berulang oleh semua konfigurasi backtest).
  2. `build_frame` — hitung SELURUH indikator sekali per pair secara vektor.
     Semua indikator di indicator.py bersifat **kausal** (ewm adjust=False,
     rolling, diff, cumsum) sehingga nilai pada baris i identik dengan
     menghitung ulang atas potongan df[:i+1]. Ini yang mengubah 8,4 juta
     pemanggilan indikator jadi ~490.
  3. `replay_pair` — jalan bar demi bar, bentuk sinyal persis seperti
     `scanner.analyze_pair`, lalu simulasikan exit-nya ke depan.
  4. `metrics` — expectancy, winrate, payoff, profit factor, max drawdown.

**Fidelitas**: `validate_frame()` membandingkan jalur vektor ini dengan
`indicator.compute_indicators()` asli pada bar acak. JANGAN percaya hasil
backtest sebelum validasi ini lolos — angka cantik dari mesin yang salah lebih
berbahaya daripada tidak punya angka sama sekali.

Semua simulasi. Tidak ada order sungguhan (endpoint publik saja).
"""

from __future__ import annotations

import gzip
import json
import os
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import config
import fomo_sim
import indicator
import scanner
from indicator import IndicatorSnapshot
from utils import build_session, get_logger

log = get_logger("backtest")

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".bt_cache")

# Detik per timeframe (mengikuti kunci config.TIMEFRAMES).
_TF_SEC = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}


# --------------------------------------------------------------------------- #
# 1. Pengambilan history (dalam) + cache disk
# --------------------------------------------------------------------------- #
def _cache_path(pair: str, tf: str, days: int) -> str:
    return os.path.join(CACHE_DIR, f"{pair}__{tf}__{days}d.json.gz")


def fetch_history(
    pair: str,
    tf: str,
    days: int,
    session=None,
    force: bool = False,
) -> Optional[pd.DataFrame]:
    """Tarik candle sedalam `days` hari. Hasil di-cache ke disk (gzip JSON).

    Berbeda dengan `IndodaxClient.fetch_candles` yang dibatasi
    `config.CANDLE_LOOKBACK` bar, di sini `from` dihitung dari `days` supaya
    bisa menarik puluhan ribu bar sekaligus.
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = _cache_path(pair, tf, days)
    if not force and os.path.exists(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                raw = json.load(f)
            df = pd.DataFrame(raw)
            if not df.empty:
                return df
        except (OSError, ValueError, json.JSONDecodeError):
            pass  # cache rusak -> tarik ulang

    session = session or build_session()
    symbol = scanner.pair_to_symbol(pair)
    resolution = config.TIMEFRAMES[tf]
    to_ts = int(time.time())
    from_ts = to_ts - days * 86400

    for url, params in (
        (config.HISTORY_URL, {"symbol": symbol, "tf": resolution, "from": from_ts, "to": to_ts}),
        (config.HISTORY_URL_FALLBACK,
         {"symbol": symbol, "resolution": resolution, "from": from_ts, "to": to_ts}),
    ):
        try:
            r = session.get(url, params=params, timeout=45)
            df = scanner.IndodaxClient._parse_history(r.json())
        except Exception as exc:  # noqa: BLE001
            log.debug("fetch_history %s %s gagal: %s", pair, tf, exc)
            continue
        if df is not None and not df.empty:
            df = df.reset_index(drop=True)
            try:
                with gzip.open(path, "wt", encoding="utf-8") as f:
                    json.dump(df.to_dict("list"), f)
            except OSError:
                pass
            return df
    return None


# --------------------------------------------------------------------------- #
# 2. Indikator tervektor (setara indicator.compute_indicators, per baris)
# --------------------------------------------------------------------------- #
def build_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Hitung semua kolom indikator sekaligus untuk SELURUH seri.

    Setiap operasi di sini kausal — nilai baris i hanya bergantung pada baris
    0..i — sehingga membaca baris i setara dengan memanggil
    `compute_indicators(df[:i+1])`. Dibuktikan oleh `validate_frame()`.
    """
    out = pd.DataFrame(index=df.index)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    out["close"], out["high"], out["low"], out["volume"] = close, high, low, volume

    ema_fast = indicator._ema(close, config.EMA_FAST)
    ema_mid = indicator._ema(close, config.EMA_MID)
    ema_slow = indicator._ema(close, config.EMA_SLOW)
    out["ema_fast"], out["ema_mid"], out["ema_slow"] = ema_fast, ema_mid, ema_slow
    out["ema_fast_prev"] = ema_fast.shift(1)
    out["ema_mid_prev"] = ema_mid.shift(1)

    rsi = indicator._rsi(close, config.RSI_PERIOD)
    out["rsi"], out["rsi_prev"] = rsi, rsi.shift(1)

    macd_line = indicator._ema(close, config.MACD_FAST) - indicator._ema(close, config.MACD_SLOW)
    macd_signal = indicator._ema(macd_line, config.MACD_SIGNAL)
    macd_hist = macd_line - macd_signal
    out["macd"], out["macd_signal"], out["macd_hist"] = macd_line, macd_signal, macd_hist
    out["macd_prev"] = macd_line.shift(1)
    out["macd_signal_prev"] = macd_signal.shift(1)
    out["macd_hist_prev"] = macd_hist.shift(1)

    bb_mid = close.rolling(config.BB_PERIOD).mean()
    bb_std = close.rolling(config.BB_PERIOD).std(ddof=0)
    out["bb_mid"] = bb_mid
    out["bb_upper"] = bb_mid + config.BB_STD * bb_std
    out["bb_lower"] = bb_mid - config.BB_STD * bb_std
    out["bb_width"] = (
        (out["bb_upper"] - out["bb_lower"]) / bb_mid.replace(0.0, np.nan)
    ).fillna(0.0)

    atr = indicator._atr(high, low, close, config.ATR_PERIOD)
    out["atr"], out["atr_prev"] = atr, atr.shift(1)
    out["atr_sma"] = atr.rolling(config.ATR_PERIOD).mean()

    adx, di_plus, di_minus = indicator._adx(high, low, close, config.ADX_PERIOD)
    out["adx"], out["di_plus"], out["di_minus"] = adx, di_plus, di_minus

    out["vol_sma"] = volume.rolling(config.VOL_SMA_PERIOD).mean()

    # VWAP: produksi memakai cumsum atas jendela fetch (CANDLE_LOOKBACK bar),
    # jadi di sini dipakai VWAP bergulir selebar jendela yang sama — bukan
    # cumsum sejak awal seri (itu akan menyimpang makin jauh seiring waktu).
    w = config.CANDLE_LOOKBACK
    typical = (high + low + close) / 3.0
    cum_v = volume.rolling(w, min_periods=1).sum().replace(0.0, np.nan)
    out["vwap"] = ((typical * volume).rolling(w, min_periods=1).sum() / cum_v).fillna(close)

    stoch_k, stoch_d = indicator._stoch_rsi(
        close, config.STOCH_RSI_PERIOD, config.STOCH_K, config.STOCH_D
    )
    out["stoch_k"], out["stoch_d"] = stoch_k, stoch_d
    out["stoch_k_prev"], out["stoch_d_prev"] = stoch_k.shift(1), stoch_d.shift(1)

    # Swing: produksi memakai df.iloc[-(20+1):-1] -> 20 bar SEBELUM bar kini.
    out["swing_high"] = high.rolling(20).max().shift(1)
    out["swing_low"] = low.rolling(20).min().shift(1)

    # Divergensi RSI vs harga: bandingkan paruh awal vs paruh akhir window.
    lb = config.DIVERGENCE_LOOKBACK
    half = lb // 2
    c_lo2, c_lo1 = close.rolling(half).min(), close.rolling(half).min().shift(half)
    c_hi2, c_hi1 = close.rolling(half).max(), close.rolling(half).max().shift(half)
    r_lo2, r_lo1 = rsi.rolling(half).min(), rsi.rolling(half).min().shift(half)
    r_hi2, r_hi1 = rsi.rolling(half).max(), rsi.rolling(half).max().shift(half)
    div = pd.Series("", index=df.index, dtype=object)
    div = div.mask((c_hi2 > c_hi1) & (r_hi2 < r_hi1), "bearish")
    div = div.mask((c_lo2 < c_lo1) & (r_lo2 > r_lo1), "bullish")  # bullish menang
    out["divergence"] = div

    return out.fillna(0.0)


_SNAP_FIELDS = (
    "close", "high", "low", "volume",
    "ema_fast", "ema_mid", "ema_slow", "ema_fast_prev", "ema_mid_prev",
    "rsi", "rsi_prev",
    "macd", "macd_signal", "macd_hist", "macd_prev", "macd_signal_prev", "macd_hist_prev",
    "bb_upper", "bb_mid", "bb_lower", "bb_width",
    "atr", "atr_prev", "atr_sma",
    "adx", "di_plus", "di_minus",
    "vol_sma", "vwap",
    "stoch_k", "stoch_d", "stoch_k_prev", "stoch_d_prev",
    "swing_high", "swing_low",
)


def snapshot_at(arr: Dict[str, np.ndarray], i: int, n_bars: int) -> IndicatorSnapshot:
    """Bangun IndicatorSnapshot dari baris ke-i (akses numpy, bukan .iloc)."""
    kw = {f: float(arr[f][i]) for f in _SNAP_FIELDS}
    kw["n_bars"] = n_bars
    kw["rsi_divergence"] = arr["divergence"][i]
    return IndicatorSnapshot(**kw)


def frame_arrays(frame: pd.DataFrame) -> Dict[str, np.ndarray]:
    """Konversi ke dict numpy — .iloc per baris terlalu lambat untuk jutaan bar."""
    arr = {f: frame[f].to_numpy(dtype=float) for f in _SNAP_FIELDS}
    arr["divergence"] = frame["divergence"].to_numpy(dtype=object)
    return arr


# --------------------------------------------------------------------------- #
# 3. Validasi fidelitas — WAJIB lolos sebelum hasil dipercaya
# --------------------------------------------------------------------------- #
def validate_frame(df: pd.DataFrame, n_samples: int = 40, seed: int = 7) -> dict:
    """Bandingkan jalur vektor vs `compute_indicators` atas jendela produksi.

    Produksi menghitung indikator dari jendela `CANDLE_LOOKBACK` bar terakhir,
    sedangkan `build_frame` menghitung sejak awal seri. Untuk indikator ber-EWM
    (EMA200 dsb.) inisialisasi jendela pendek belum konvergen, jadi selisih kecil
    WAJAR — yang penting selisihnya tidak mengubah keputusan sinyal.
    """
    frame = build_frame(df)
    arr = frame_arrays(frame)
    rng = np.random.default_rng(seed)
    lo = max(config.CANDLE_LOOKBACK, 260)
    if len(df) <= lo + 5:
        return {"ok": False, "reason": "data terlalu pendek"}
    idxs = rng.choice(np.arange(lo, len(df)), size=min(n_samples, len(df) - lo), replace=False)

    worst: Dict[str, float] = {}
    agree_score = agree_action = agree_level = 0
    total = 0
    for i in sorted(int(x) for x in idxs):
        window = df.iloc[max(0, i - config.CANDLE_LOOKBACK + 1): i + 1]
        ref = indicator.compute_indicators(window)
        if ref is None:
            continue
        got = snapshot_at(arr, i, len(window))
        total += 1
        for f in _SNAP_FIELDS:
            a, b = getattr(ref, f), getattr(got, f)
            denom = max(abs(a), abs(b), 1e-9)
            rel = abs(a - b) / denom
            if rel > worst.get(f, 0.0):
                worst[f] = rel
        # Yang benar-benar penting: apakah KEPUTUSAN-nya sama?
        sr_ref = scanner._score_snapshot(ref, None, None)
        sr_got = scanner._score_snapshot(got, None, None)
        agree_score += int(sr_ref.score == sr_got.score)
        agree_action += int(sr_ref.action == sr_got.action)
        pl_ref = scanner._build_trade_plan(sr_ref.action, ref)
        pl_got = scanner._build_trade_plan(sr_got.action, got)
        lv_ref = sr_ref.score >= config.LEVEL1_SCORE and not scanner._gate_failures(sr_ref, pl_ref)
        lv_got = sr_got.score >= config.LEVEL1_SCORE and not scanner._gate_failures(sr_got, pl_got)
        agree_level += int(lv_ref == lv_got)

    top = sorted(worst.items(), key=lambda kv: -kv[1])[:6]
    return {
        "ok": total > 0 and agree_level == total,
        "samples": total,
        "score_agreement_pct": round(agree_score / total * 100, 1) if total else 0.0,
        "action_agreement_pct": round(agree_action / total * 100, 1) if total else 0.0,
        "alert_agreement_pct": round(agree_level / total * 100, 1) if total else 0.0,
        "worst_rel_diff": {k: round(v, 6) for k, v in top},
    }


# --------------------------------------------------------------------------- #
# 4. Replay
# --------------------------------------------------------------------------- #
@dataclass
class Trade:
    pair: str
    ts: float
    action: str
    level: int
    score: int
    is_fomo: bool
    entry: float
    sl: float
    tp1: float
    tp2: float
    tp3: float
    rr: float
    exit_style: str
    # hasil
    status: str = "open"
    exit_price: float = 0.0
    exit_ts: float = 0.0
    pnl_pct: float = 0.0
    bars_held: int = 0
    peak: float = 0.0
    trough: float = 0.0
    # instrumentasi (untuk gates & analisa)
    rsi: float = 0.0
    adx: float = 0.0
    ext_atr: float = 0.0
    fomo_pct: float = 0.0
    fomo_vol_mult: float = 0.0
    hour_wib: int = 0
    sl_dist_pct: float = 0.0
    failed_gates: List[str] = field(default_factory=list)


@dataclass
class BTConfig:
    """Knob backtest. Gate R1-R6 default OFF supaya baseline = perilaku produksi."""
    days: int = 60
    primary_tf: str = "5m"
    trend_tf: str = "1h"
    confirmed_only: bool = True
    max_hold_bars: int = 288          # 24 jam pada 5m (padanan PERF_EXPIRE_HOURS)
    cooldown_sec: int = 1800          # anti-spam teknikal (AlertCache)
    fomo_cooldown_sec: int = 900      # anti-spam FOMO
    fee_pct: float = 0.0              # 0 = mode "clean" (paper). Isi 0.3 utk realistis.
    # Spread pulang-pergi yang diasumsikan (%). Terpisah dari fee karena
    # sifatnya beda: fee itu tarif tetap, spread bergantung pair dan waktu.
    # Backtest tidak punya data order book historis, jadi ini asumsi datar yang
    # HARUS dinyatakan, bukan diam-diam nol. Untuk trade FOMO 30 menit, spread
    # biasanya komponen biaya TERBESAR — mengabaikannya membuat setiap konfigurasi
    # exit terlihat lebih baik dari yang sebenarnya, dan yang hold-nya pendek
    # (lebih banyak trade) diuntungkan paling banyak oleh kesalahan itu.
    spread_pct: float = 0.0
    gates: Optional[object] = None    # instance gates.GateConfig (Fase 2)
    # Override parameter exit FOMO (dipakai sweep grid di run_ablation.py).
    # Kosong = pakai fomo_sim.params() apa adanya. Diterapkan SETELAH
    # gates.exit_params() sehingga sweep selalu menang atas preset.
    exit_override: Optional[Dict[str, float]] = None
    # Asumsi jalur INTRABAR saat SL dan TP kena pada bar yang sama. Kita tidak
    # tahu urutan sebenarnya dari OHLC. "pessimistic" (SL duluan) adalah default
    # yang jujur, tapi ia menyeret hasil ke bawah — jalankan keduanya untuk tahu
    # seberapa besar kesimpulan bergantung pada asumsi ini, bukan pada data.
    intrabar: str = "pessimistic"     # "pessimistic" | "optimistic"


def _align_trend(primary_time: np.ndarray, trend_time: np.ndarray) -> np.ndarray:
    """Untuk tiap bar primary, indeks bar trend TERAKHIR yang sudah tertutup.

    `searchsorted(..., 'right') - 1` memastikan tidak ada lookahead: bar 1h yang
    belum selesai pada saat bar 5m terbentuk tidak pernah dipakai.
    """
    return np.searchsorted(trend_time, primary_time, side="right") - 1


def _simulate_fixed(
    action: str, entry: float, sl: float, tp1: float,
    high: np.ndarray, low: np.ndarray, t: np.ndarray,
    start: int, max_bars: int, intrabar: str = "pessimistic",
) -> Tuple[str, float, int]:
    """Exit TP1/SL untuk alert teknikal.

    Bila SL dan TP1 tersentuh pada bar yang SAMA, urutan sebenarnya tidak
    diketahui dari OHLC. Default `pessimistic` (SL duluan) — backtest yang
    optimistis di titik ini adalah cara paling umum menipu diri sendiri.
    Jalankan `optimistic` sebagai pembanding untuk mengukur seberapa besar
    hasil bergantung pada asumsi ini.
    """
    end = min(start + max_bars, len(high) - 1)
    sl_first = intrabar != "optimistic"
    for j in range(start + 1, end + 1):
        if action == "BUY":
            hit_sl, hit_tp = low[j] <= sl, high[j] >= tp1
        else:
            hit_sl, hit_tp = high[j] >= sl, low[j] <= tp1
        if hit_sl and hit_tp:
            return ("sl", sl, j) if sl_first else ("tp1", tp1, j)
        if hit_sl:
            return "sl", sl, j
        if hit_tp:
            return "tp1", tp1, j
    return "expired", float(high[end] + low[end]) / 2.0, end


def _simulate_trailing(
    entry: float, high: np.ndarray, low: np.ndarray, close: np.ndarray, t: np.ndarray,
    start: int, max_bars: int, p: Dict[str, float], intrabar: str = "pessimistic",
) -> Tuple[str, float, int]:
    """Exit trailing-stop-dari-peak (alert/posisi FOMO, long-only).

    Default pesimistis: hard SL & trailing diperiksa sebelum TP ceiling, karena
    jalur intrabar tidak diketahui. Mode `optimistic` membalik urutannya.
    """
    end = min(start + max_bars, len(high) - 1)
    peak = entry
    t0 = t[start]
    optimistic = intrabar == "optimistic"
    for j in range(start + 1, end + 1):
        # 0) TP ceiling didahulukan HANYA pada mode optimistis
        if optimistic and p["tp_pct"] > 0 and (high[j] - entry) / entry * 100.0 >= p["tp_pct"]:
            return "trail_win", entry * (1.0 + p["tp_pct"] / 100.0), j
        # 1) hard SL (pakai low = skenario terburuk bar ini)
        if (low[j] - entry) / entry * 100.0 <= -p["hard_sl_pct"]:
            return "trail_loss", entry * (1.0 - p["hard_sl_pct"] / 100.0), j
        # 2) trailing dari peak yang SUDAH tercapai sebelum bar ini
        peak_gain = (peak - entry) / entry * 100.0
        if peak_gain >= p["arm_pct"]:
            trail = fomo_sim.effective_trail(peak_gain, p["trail_pct"])
            stop = peak * (1.0 - trail / 100.0)
            if low[j] <= stop:
                pnl = (stop - entry) / entry * 100.0
                return ("trail_win" if pnl > 0 else "trail_loss"), stop, j
        # 3) TP ceiling
        if p["tp_pct"] > 0 and (high[j] - entry) / entry * 100.0 >= p["tp_pct"]:
            return "trail_win", entry * (1.0 + p["tp_pct"] / 100.0), j
        # 4) time cap
        if p["max_hold_sec"] > 0 and (t[j] - t0) >= p["max_hold_sec"]:
            pnl = (close[j] - entry) / entry * 100.0
            return ("trail_win" if pnl > 0 else "trail_loss"), float(close[j]), j
        if high[j] > peak:
            peak = float(high[j])
    pnl = (close[end] - entry) / entry * 100.0
    return ("trail_win" if pnl > 0 else "trail_loss"), float(close[end]), end


@dataclass
class Prepared:
    """Hasil perhitungan indikator satu pair, dipisah dari replay.

    Gunanya untuk sweep: `build_frame()` tidak bergantung pada parameter exit,
    jadi menghitungnya ulang tiap kombinasi adalah pekerjaan identik yang
    diulang. **Terukur** pada 5 pair × 17k bar 5m di mesin ini: prepare 48ms/pair
    vs loop replay 245ms/pair — jadi caching menghemat ~16%, bukan lipat-lipat.
    Bagian termahal ternyata loop per-bar-nya sendiri, dan itu memang harus
    diulang tiap kombinasi karena `max_hold` mengubah himpunan entry lewat
    `busy_until`. Angka 16% tetap layak diambil untuk grid puluhan kombinasi,
    tapi jangan berharap sweep jadi murah karena ini.
    """
    pair: str
    t: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    arr: Dict[str, np.ndarray]
    n: int
    tarr: Optional[Dict[str, np.ndarray]] = None
    tmap: Optional[np.ndarray] = None
    sarr: Optional[Dict[str, np.ndarray]] = None
    smap: Optional[np.ndarray] = None


def prepare_pair(
    pair: str,
    primary_df: pd.DataFrame,
    trend_df: Optional[pd.DataFrame],
    cfg: BTConfig,
    short_df: Optional[pd.DataFrame] = None,
) -> Optional[Prepared]:
    """Hitung indikator satu pair sekali, untuk dipakai berkali-kali oleh replay."""
    if primary_df is None or len(primary_df) < 300:
        return None
    p = Prepared(
        pair=pair,
        t=primary_df["time"].to_numpy(dtype=float),
        high=primary_df["high"].to_numpy(dtype=float),
        low=primary_df["low"].to_numpy(dtype=float),
        close=primary_df["close"].to_numpy(dtype=float),
        arr=frame_arrays(build_frame(primary_df)),
        n=len(primary_df),
    )
    if trend_df is not None and len(trend_df) > 260:
        p.tarr = frame_arrays(build_frame(trend_df))
        p.tmap = _align_trend(p.t, trend_df["time"].to_numpy(dtype=float))
    if cfg.primary_tf != config.FOMO_TF and short_df is not None and len(short_df) > 260:
        p.sarr = frame_arrays(build_frame(short_df))
        p.smap = _align_trend(p.t, short_df["time"].to_numpy(dtype=float))
    return p


def replay_pair(
    pair: str,
    primary_df: Optional[pd.DataFrame],
    trend_df: Optional[pd.DataFrame],
    cfg: BTConfig,
    short_df: Optional[pd.DataFrame] = None,
    prepared: Optional[Prepared] = None,
) -> List[Trade]:
    """Jalankan ulang seluruh seri satu pair -> daftar Trade beserta hasilnya.

    `short_df` = candle 5m (momentum jangka pendek). Boleh None HANYA bila
    `cfg.primary_tf` memang sudah 5m — selain itu alert teknikal tidak akan
    pernah terbentuk (lihat catatan pada pemakaian `short_snap` di bawah).

    `prepared` = hasil `prepare_pair()` yang sudah ada; kalau diberikan,
    dataframe tidak disentuh sama sekali dan indikator tidak dihitung ulang.
    """
    prep = prepared or prepare_pair(pair, primary_df, trend_df, cfg, short_df)
    if prep is None:
        return []
    arr = prep.arr
    t, high, low, close = prep.t, prep.high, prep.low, prep.close
    tarr, tmap = prep.tarr, prep.tmap
    sarr, smap = prep.sarr, prep.smap
    n_bars = prep.n

    fomo_bars = config.FOMO_WINDOW_BARS
    fomo_price_thr = float(config.FOMO_PRICE_PCT)
    fomo_vol_thr = float(config.FOMO_VOLUME_MULT)
    p_exit = fomo_sim.params()
    gates = cfg.gates

    trades: List[Trade] = []
    warmup = max(config.EMA_SLOW + 10, 260)
    last_alert_ts: Dict[str, float] = {}   # arah -> ts terakhir
    last_fomo_ts = -1e18
    busy_until = -1e18                     # 1 posisi per pair (seperti fomo_sim.has_open)

    for i in range(warmup, n_bars - 2):
        # confirmed_only: bar terakhir dianggap sudah tertutup (di backtest semua
        # bar historis memang tertutup), jadi tidak ada repaint di sini.
        if t[i] < busy_until:
            continue
        snap = snapshot_at(arr, i, i + 1)
        trend_snap = None
        if tarr is not None:
            k = int(tmap[i])
            if k >= 260:
                trend_snap = snapshot_at(tarr, k, k + 1)

        # `short` = snapshot 5m. WAJIB diisi: `_score_snapshot` hanya menyalakan
        # `momentum_ok` bila short bukan None (scanner.py:442), dan
        # `_gate_failures` mewajibkan gate "Momentum kurang" lolos. Meneruskan
        # None membuat SEMUA alert teknikal mustahil terbentuk (level selalu 0).
        short_snap = snap if cfg.primary_tf == config.FOMO_TF else None
        if short_snap is None and sarr is not None:
            ks = int(smap[i])
            if ks >= 260:
                short_snap = snapshot_at(sarr, ks, ks + 1)

        sr = scanner._score_snapshot(snap, trend_snap, short_snap)

        # --- FOMO detector (setara scanner._detect_fomo) ---
        fomo = None
        if i >= fomo_bars:
            ref = close[i - fomo_bars]
            if ref > 0:
                fpct = (close[i] - ref) / ref * 100.0
                vmult = (snap.volume / snap.vol_sma) if snap.vol_sma > 0 else 0.0
                if fpct >= fomo_price_thr and vmult >= fomo_vol_thr and snap.rsi <= config.FOMO_RSI_MAX:
                    fomo = (fpct, vmult)

        if sr.score < config.WATCH_SCORE and fomo is None:
            continue

        action = sr.action
        if fomo is not None and sr.score < config.WATCH_SCORE:
            action = "BUY"

        plan = scanner._build_trade_plan(action, snap)
        failures = scanner._gate_failures(sr, plan)
        # Cerminkan gate anti-kejar produksi (scanner.analyze_pair): selama pump
        # aktif, alert BELI teknikal diblokir. Tanpa ini backtest tidak lagi
        # mengukur sistem yang sebenarnya berjalan.
        if config.FOMO_BLOCK_BUY and fomo is not None and action == "BUY":
            failures.append("Pump aktif (jangan kejar)")
        is_alert = sr.score >= config.LEVEL1_SCORE and not failures
        level = (2 if sr.score >= config.LEVEL2_SCORE else 1) if is_alert else 0

        # Hanya yang benar-benar DIKIRIM yang jadi trade (level>=1 atau FOMO) —
        # watchlist tampil di dashboard saja, tidak pernah jadi posisi.
        if level < 1 and fomo is None:
            continue

        use_trailing = (fomo is not None) and action == "BUY"
        entry = float(plan.entry)
        atr = snap.atr if snap.atr > 0 else 0.0
        sign = 1.0 if action == "BUY" else -1.0
        ext_atr = (sign * (entry - snap.ema_fast) / atr) if atr > 0 else 0.0
        hour_wib = time.gmtime(t[i] + 7 * 3600).tm_hour
        sl_dist = abs(plan.stop_loss - entry) / entry * 100.0 if entry else 0.0

        cand = Trade(
            pair=pair, ts=float(t[i]), action=action, level=level, score=sr.score,
            is_fomo=fomo is not None, entry=entry, sl=float(plan.stop_loss),
            tp1=float(plan.tp1), tp2=float(plan.tp2), tp3=float(plan.tp3),
            rr=float(plan.risk_reward),
            exit_style="trailing" if use_trailing else "fixed",
            rsi=snap.rsi, adx=snap.adx, ext_atr=ext_atr,
            fomo_pct=fomo[0] if fomo else 0.0,
            fomo_vol_mult=fomo[1] if fomo else 0.0,
            hour_wib=hour_wib, sl_dist_pct=sl_dist, failed_gates=list(failures),
        )

        # --- anti-spam persis produksi (AlertCache + cache FOMO terpisah) ---
        if use_trailing or fomo is not None:
            if t[i] - last_fomo_ts < cfg.fomo_cooldown_sec:
                continue
        else:
            if t[i] - last_alert_ts.get(action, -1e18) < cfg.cooldown_sec:
                continue

        # --- gate R1-R6 (Fase 2). None = baseline produksi. ---
        if gates is not None and not gates.allow(cand):
            continue

        # --- R3: entry lewat LIMIT di retest, bukan market di harga sinyal ---
        # Ini satu-satunya gate yang mengubah harga entry. Order yang tidak
        # terisi dalam TTL = trade dibatalkan (bukan dikejar dengan market).
        start = i
        if gates is not None:
            limit = gates.retest_limit(entry, snap.ema_fast, action)
            if limit is not None:
                fill = -1
                stop_at = min(i + 1 + gates.r3_ttl_bars, len(low))
                for j2 in range(i + 1, stop_at):
                    if (action == "BUY" and low[j2] <= limit) or (
                        action == "SELL" and high[j2] >= limit
                    ):
                        fill = j2
                        break
                if fill < 0:
                    continue
                # Geser entry + skala ulang SL/TP agar jarak ATR-nya tetap sama.
                shift = limit - entry
                entry = float(limit)
                start = fill
                cand.entry = entry
                cand.sl += shift
                cand.tp1 += shift
                cand.tp2 += shift
                cand.tp3 += shift
                cand.ts = float(t[fill])
                cand.sl_dist_pct = abs(cand.sl - entry) / entry * 100.0 if entry else 0.0

        # --- simulasi exit ---
        if use_trailing:
            p = dict(p_exit)
            if gates is not None:
                p.update(gates.exit_params())
            if cfg.exit_override:
                p.update(cfg.exit_override)
            status, xprice, j = _simulate_trailing(
                entry, high, low, close, t, start, cfg.max_hold_bars, p, cfg.intrabar
            )
        else:
            status, xprice, j = _simulate_fixed(
                action, entry, cand.sl, cand.tp1, high, low, t, start,
                cfg.max_hold_bars, cfg.intrabar,
            )

        gross = ((xprice - entry) / entry * 100.0) if action == "BUY" else ((entry - xprice) / entry * 100.0)
        cand.status = status
        cand.exit_price = xprice
        cand.exit_ts = float(t[j])
        cand.bars_held = j - start
        # Biaya penuh: fee dua sisi + spread pulang-pergi (lihat BTConfig.spread_pct).
        cand.pnl_pct = gross - 2.0 * cfg.fee_pct - cfg.spread_pct
        cand.peak = float(high[start + 1: j + 1].max()) if j > start else entry
        cand.trough = float(low[start + 1: j + 1].min()) if j > start else entry
        trades.append(cand)

        if gates is not None:
            gates.on_opened(cand)
            gates.on_closed(cand)   # backtest sekuensial: hasil langsung diketahui

        if use_trailing or fomo is not None:
            last_fomo_ts = t[i]
        else:
            last_alert_ts[action] = t[i]
        busy_until = float(t[j])   # tidak buka posisi baru sebelum yang ini tutup

    return trades


# --------------------------------------------------------------------------- #
# 5. Metrik
# --------------------------------------------------------------------------- #
WIN = ("tp1", "tp2", "tp3", "trail_win")


def metrics(trades: List[Trade]) -> dict:
    """Ringkasan kinerja. `expectancy` = rata-rata P&L per trade (%) — inilah
    metrik yang menentukan akun tumbuh atau tidak, bukan winrate."""
    n = len(trades)
    if not n:
        return {"n": 0, "winrate": 0.0, "expectancy": 0.0, "payoff": 0.0,
                "profit_factor": 0.0, "total_pnl": 0.0, "max_dd": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0}
    pnls = [t.pnl_pct for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_w = sum(wins)
    gross_l = abs(sum(losses))
    avg_w = (gross_w / len(wins)) if wins else 0.0
    avg_l = (gross_l / len(losses)) if losses else 0.0

    equity, peak, dd = 0.0, 0.0, 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        dd = min(dd, equity - peak)

    return {
        "n": n,
        "winrate": round(len(wins) / n * 100, 2),
        "expectancy": round(sum(pnls) / n, 4),
        "payoff": round(avg_w / avg_l, 3) if avg_l else 0.0,
        "profit_factor": round(gross_w / gross_l, 3) if gross_l else 0.0,
        "total_pnl": round(sum(pnls), 2),
        "max_dd": round(dd, 2),
        "avg_win": round(avg_w, 3),
        "avg_loss": round(-avg_l, 3),
    }


def feature_split(
    trades: List[Trade],
    field_name: str,
    bins: Optional[List[float]] = None,
    n_bins: int = 6,
) -> List[dict]:
    """Expectancy per rentang nilai sebuah fitur — alat KALIBRASI ambang gate.

    Dipakai untuk menjawab "potong di angka berapa?" dengan data, bukan tebakan.
    Ambang yang dipilih dari sini tetap harus diuji out-of-sample; kalau sebuah
    bin cuma berisi segelintir trade, itu kebetulan, bukan pola.
    """
    if not trades:
        return []
    vals = np.array([float(getattr(t, field_name, 0.0)) for t in trades])
    if bins is None:
        qs = np.linspace(0, 100, n_bins + 1)
        bins = sorted(set(np.percentile(vals, qs).tolist()))
        if len(bins) < 2:
            return []
    out = []
    for lo, hi in zip(bins[:-1], bins[1:]):
        sel = [t for t, v in zip(trades, vals) if lo <= v < hi]
        if not sel:
            continue
        m = metrics(sel)
        out.append({
            "range": f"[{lo:.2f}, {hi:.2f})",
            "n": m["n"], "winrate": m["winrate"],
            "expectancy": m["expectancy"], "payoff": m["payoff"],
        })
    # Ekor kanan (>= bin terakhir) sering jadi zona paling merugikan.
    sel = [t for t, v in zip(trades, vals) if v >= bins[-1]]
    if sel:
        m = metrics(sel)
        out.append({
            "range": f">= {bins[-1]:.2f}", "n": m["n"], "winrate": m["winrate"],
            "expectancy": m["expectancy"], "payoff": m["payoff"],
        })
    return out


def split_metrics(trades: List[Trade], train_frac: float = 0.6) -> dict:
    """Pisah in-sample vs out-of-sample berdasarkan WAKTU (bukan acak).

    Hanya angka `test` yang boleh dipakai untuk mengambil keputusan — angka
    `train` disertakan supaya selisihnya (gejala overfit) kelihatan.
    """
    if not trades:
        return {"train": metrics([]), "test": metrics([]), "cut_ts": 0.0}
    ordered = sorted(trades, key=lambda x: x.ts)
    cut = int(len(ordered) * train_frac)
    return {
        "train": metrics(ordered[:cut]),
        "test": metrics(ordered[cut:]),
        "cut_ts": ordered[cut].ts if cut < len(ordered) else 0.0,
    }
