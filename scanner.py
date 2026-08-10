"""
scanner.py
==========

Inti aplikasi:
  1. Ambil daftar pair dari endpoint tickers Indodax.
  2. Untuk tiap pair, ambil candle multi-timeframe (1m/5m/15m/1h).
  3. Hitung indikator (indicator.py).
  4. Sistem scoring -> tentukan level & arah (BUY/SELL).
  5. Bangun analisa lengkap + pesan Telegram.

Scan dilakukan paralel memakai ThreadPoolExecutor. Error pada satu pair tidak
menghentikan pair lain.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests

import config
import costs
import radar
import settings_store
import alert_log
import daily_summary
import performance
import price_alert
from cache import AlertCache
from indicator import IndicatorSnapshot, compute_indicators
from telegram import TelegramNotifier, esc
from utils import (
    build_session,
    format_idr,
    get_logger,
    http_get_json,
    pair_display,
    pair_to_symbol,
    pct,
)

log = get_logger("scanner")

# Detik per timeframe (untuk menghitung rentang from/to).
_TF_SECONDS: Dict[str, int] = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass
class ScoreResult:
    score: int
    action: str                      # "BUY" / "SELL"
    reasons: List[str] = field(default_factory=list)
    # flag gate
    trend_ok: bool = False
    volume_ok: bool = False
    momentum_ok: bool = False
    not_sideways: bool = False
    atr_rising: bool = False
    macd_confirm: bool = False
    ema_aligned: bool = False
    not_extended: bool = False


@dataclass
class TradePlan:
    entry: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    risk_reward: float
    room_to_resistance_ok: bool


@dataclass
class Signal:
    pair_key: str
    display: str
    action: str
    level: int                       # 2=EXTREME, 1=URGENT (dikirim), 0=watchlist
    score: int
    confidence: int
    price: float
    trend_label: str
    support: float
    resistance: float
    plan: TradePlan
    rsi: float
    macd_label: str
    volume_pct: float
    atr_label: str
    adx: float
    ema_text: str
    reasons: List[str]
    failed_gates: List[str] = field(default_factory=list)  # kosong = lolos semua (alert)
    tf: str = ""                     # timeframe utama saat sinyal dibentuk
    trend_tf: str = ""               # timeframe konfirmasi tren
    is_fomo: bool = False            # True bila lonjakan pump mendadak terdeteksi
    fomo_pct: float = 0.0            # % lonjakan harga pada jendela FOMO
    fomo_vol_mult: float = 0.0       # kelipatan volume vs SMA saat pump
    divergence: str = ""             # "" | "bullish" | "bearish" (RSI vs harga)

    # --- Kanal peringatan DINI (sengaja terpisah dari is_fomo) ------------- #
    # `is_fomo` bukan sekadar label: ia memicu auto_trade (uang sungguhan),
    # fomo_history.start_scan(), auto-buy fomo_sim, paper_trade, dan
    # FOMO_BLOCK_BUY — dan backtest.py mereplikasi ambangnya untuk menentukan
    # entry set tiap ablation. Karena itu deteksi yang lebih longgar di bawah
    # TIDAK BOLEH menyalakannya; keduanya berdiri sendiri dan hanya dibaca oleh
    # pemformat pesan + jalur kirimnya masing-masing di _run_scan.
    fomo_stage: str = ""             # "" | "full" | "slow" (isi hanya bila is_fomo)
    is_fomo_early: bool = False      # pump separuh jalan (+3%/2x) — peringatan saja
    is_accum: bool = False           # volume masuk, harga BELUM gerak (pra-pump)
    accum_vol_mult: float = 0.0      # kelipatan volume vs SMA saat akumulasi
    accum_price_pct: float = 0.0     # % gerak harga di jendela cepat (harus kecil)
    # Diisi Scanner._run_scan, bukan analyze_pair: statusnya butuh perbandingan
    # skor ANTAR-scan, yang cuma dipegang Scanner.
    is_prealert: bool = False        # watchlist yang skornya menanjak
    prealert_delta: int = 0          # kenaikan skor total selama rentetan naik

    # --- instrumentasi mentah (bukan untuk UI) ---------------------------- #
    # Nilai indikator MENTAH pada saat sinyal dibentuk. `ema_text`/`atr_label`
    # di atas sudah diformat jadi string untuk tampilan, jadi tidak bisa dipakai
    # untuk validasi aturan secara kuantitatif. Field ini yang dicatat
    # alert_log.record() supaya tiap aturan (anti-chase, plafon pump, lantai SL)
    # bisa diuji ulang atas riwayat, bukan cuma ditebak.
    ema_fast_raw: float = 0.0        # EMA20
    ema_mid_raw: float = 0.0         # EMA50
    ema_slow_raw: float = 0.0        # EMA200
    atr_raw: float = 0.0
    vwap_raw: float = 0.0
    bb_width_raw: float = 0.0
    stoch_k_raw: float = 0.0
    # Diisi belakangan oleh Scanner._run_scan saat depth dicek (-1 = belum diukur).
    spread_pct: float = -1.0
    depth_idr: float = -1.0
    # Alasan alert FOMO ditahan gate likuiditas khusus pump ("" = lolos, atau
    # "spread"/"depth"). Diisi Scanner._run_scan; dibaca engine/main untuk
    # menandai record paper_trade sehingga efek gate-nya bisa diukur belakangan.
    fomo_blocked_by: str = ""

    def to_row(self) -> Dict[str, object]:
        """Serialisasi JSON-friendly untuk dashboard (harga sudah diformat IDR)."""
        p = self.plan
        return {
            "pair": self.pair_key,
            "display": self.display,
            "action": self.action,
            "level": self.level,
            "score": self.score,
            "confidence": self.confidence,
            "price": format_idr(self.price),
            "entry": format_idr(p.entry),
            "sl": format_idr(p.stop_loss),
            "tp1": format_idr(p.tp1),
            "tp2": format_idr(p.tp2),
            "tp3": format_idr(p.tp3),
            "rr": p.risk_reward,
            "trend": self.trend_label,
            "rsi": round(self.rsi),
            "adx": round(self.adx),
            "volume_pct": round(self.volume_pct),
            "macd": self.macd_label,
            "atr": self.atr_label,
            "support": format_idr(self.support),
            "resistance": format_idr(self.resistance),
            "reasons": self.reasons,
            "failed_gates": self.failed_gates,
            "tf": self.tf,
            "trend_tf": self.trend_tf,
            "is_fomo": self.is_fomo,
            "fomo_pct": round(self.fomo_pct, 2),
            "fomo_vol_mult": round(self.fomo_vol_mult, 1),
            "divergence": self.divergence,
            "fomo_stage": self.fomo_stage,
            "is_fomo_early": self.is_fomo_early,
            "is_accum": self.is_accum,
            "accum_vol_mult": round(self.accum_vol_mult, 1),
            "is_prealert": self.is_prealert,
        }

    def kind(self) -> str:
        """Jenis alert untuk pencatatan riwayat (lihat alert_log.record).

        Dipisah dari `level` karena keduanya menjawab pertanyaan berbeda:
        `level` = seberapa kuat, `kind` = detektor mana yang membunyikannya.
        Tanpa ini, alert peringatan dini akan tercampur ke dalam win-rate
        headline dan diam-diam menggeser angka yang sudah dilacak berbulan-bulan.
        """
        if self.is_prealert:
            return "pra-alert"
        if self.is_fomo:
            return "fomo"
        if self.is_fomo_early:
            return "fomo-early"
        if self.is_accum:
            return "akumulasi"
        return "teknikal"


# --------------------------------------------------------------------------- #
# Data fetching
# --------------------------------------------------------------------------- #
# Volume 24 jam per pair, diisi tiap kali fetch_pairs jalan. Dipakai untuk
# menilai tier likuiditas sebuah sinyal FOMO (lihat fomo_confidence).
_VOL24H: Dict[str, float] = {}


def pair_volume_24h(pair_key: str) -> float:
    """Volume 24 jam (IDR) pair, 0.0 bila belum pernah ter-fetch."""
    return float(_VOL24H.get(pair_key, 0.0))


class IndodaxClient:
    """Client tipis untuk endpoint publik Indodax."""

    def __init__(self, session: Optional[requests.Session] = None):
        self._session = session or build_session()

    def fetch_pairs(self, quote: str) -> List[str]:
        """Ambil semua pair *_quote yang layak DIAWASI (ambang scan, bukan ambang trade).

        Ambangnya `SCAN_MIN_VOLUME_IDR`, jauh lebih longgar dari
        `MIN_QUOTE_VOLUME_24H`. Keduanya dulu satu angka, dan itulah sebabnya
        43% pump terjadi di coin yang tidak sedang diawasi — pair baru masuk
        universe setelah pump-nya sendiri menaikkan volume. Ambang trade tetap
        berlaku, tapi di tempat yang benar: sebagai tier inti (`split_tiers`) dan
        gate likuiditas saat alert hendak dikirim.
        """
        data = http_get_json(self._session, config.TICKERS_URL)
        tickers = data.get("tickers", {}) if isinstance(data, dict) else {}
        pairs: List[str] = []
        for key, info in tickers.items():
            if not key.endswith(f"_{quote}") and not key.endswith(quote):
                continue
            # Filter likuiditas: vol_idr (atau vol_<quote>) minimal.
            vol_key = f"vol_{quote}"
            try:
                vol_quote = float(info.get(vol_key, 0.0))
            except (TypeError, ValueError):
                vol_quote = 0.0
            # Simpan volume 24 jam: dipakai menilai seberapa bisa DIPERCAYA
            # sinyal FOMO pada pair ini (lihat fomo_confidence). Gratis di sini —
            # datanya sudah di tangan, sebelumnya dibuang begitu saja.
            _VOL24H[key] = vol_quote
            if vol_quote < config.SCAN_MIN_VOLUME_IDR:
                continue
            min_price = float(settings_store.get("min_price_idr", config.MIN_COIN_PRICE_IDR))
            if min_price > 0:
                try:
                    last_price = float(info.get("last", 0.0))
                except (TypeError, ValueError):
                    last_price = 0.0
                if last_price < min_price:
                    continue
            pairs.append(key)
        inti = sum(1 for p in pairs if _VOL24H.get(p, 0.0) >= config.MIN_QUOTE_VOLUME_24H)
        log.info(
            "Pair diawasi: %d/%d (inti %d, luas %d).",
            len(pairs), len(tickers), inti, len(pairs) - inti,
        )
        return sorted(pairs)

    def fetch_summaries(self) -> dict:
        """Ambil ringkasan pasar (tickers + prices_24h + prices_7d) dalam 1 request."""
        data = http_get_json(self._session, config.SUMMARIES_URL)
        return data if isinstance(data, dict) else {}

    def fetch_depth(self, pair_key: str) -> dict:
        """Ambil order book (kedalaman) satu pair. {buy:[[harga,jml]], sell:[...]}."""
        sym = pair_key.replace("_", "").lower()
        url = config.DEPTH_URL.format(sym=sym)
        data = http_get_json(self._session, url)
        return data if isinstance(data, dict) else {}

    def fetch_candles(self, pair_key: str, tf_key: str) -> Optional[pd.DataFrame]:
        """Ambil candle satu timeframe. Kembalikan DataFrame OHLCV atau None."""
        symbol = pair_to_symbol(pair_key)
        resolution = config.TIMEFRAMES[tf_key]
        tf_sec = _TF_SECONDS[tf_key]
        to_ts = int(time.time())
        from_ts = to_ts - config.CANDLE_LOOKBACK * tf_sec

        # history_v2 memakai parameter `tf` (array-of-dict); endpoint UDF lama
        # memakai `resolution` (format t/o/h/l/c/v). Coba v2 dulu.
        attempts = (
            (config.HISTORY_URL, {"symbol": symbol, "tf": resolution,
                                  "from": from_ts, "to": to_ts}),
            (config.HISTORY_URL_FALLBACK, {"symbol": symbol, "resolution": resolution,
                                           "from": from_ts, "to": to_ts}),
        )
        for url, params in attempts:
            try:
                raw = http_get_json(self._session, url, params=params)
                df = self._parse_history(raw)
                if df is not None and not df.empty:
                    return df
            except (requests.RequestException, ValueError) as exc:
                log.debug("Fetch %s %s via %s gagal: %s", symbol, tf_key, url, exc)
                continue
        return None

    @staticmethod
    def _parse_history(raw) -> Optional[pd.DataFrame]:
        """Parse dua format Indodax: list-of-dict (v2) & UDF dict (t/o/h/l/c/v)."""
        # Format UDF: {"s":"ok","t":[...],"o":[...],...}
        if isinstance(raw, dict) and "t" in raw:
            if raw.get("s") not in ("ok", None):
                return None
            df = pd.DataFrame(
                {
                    "time": raw.get("t", []),
                    "open": raw.get("o", []),
                    "high": raw.get("h", []),
                    "low": raw.get("l", []),
                    "close": raw.get("c", []),
                    "volume": raw.get("v", []),
                }
            )
        elif isinstance(raw, list):
            if not raw:
                return None
            rows = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                rows.append(
                    {
                        "time": item.get("Time", item.get("time")),
                        "open": item.get("Open", item.get("open")),
                        "high": item.get("High", item.get("high")),
                        "low": item.get("Low", item.get("low")),
                        "close": item.get("Close", item.get("close")),
                        "volume": item.get("Volume", item.get("volume", 0.0)),
                    }
                )
            df = pd.DataFrame(rows)
        else:
            return None

        if df.empty:
            return None

        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["open", "high", "low", "close"])
        df = df.sort_values("time").reset_index(drop=True)
        return df if not df.empty else None


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def _score_snapshot(
    s: IndicatorSnapshot,
    trend: Optional[IndicatorSnapshot],
    short: Optional[IndicatorSnapshot],
) -> ScoreResult:
    """Sistem scoring signed: positif = bullish (BUY), negatif = bearish (SELL)."""
    score = 0
    reasons_bull: List[str] = []
    reasons_bear: List[str] = []

    bull_di = s.di_plus > s.di_minus

    # --- EMA alignment ---
    ema_up = s.ema_fast > s.ema_mid > s.ema_slow
    ema_down = s.ema_fast < s.ema_mid < s.ema_slow
    ema_aligned = False
    if ema_up:
        score += 10
        ema_aligned = True
        reasons_bull.append("EMA20 > EMA50 > EMA200")
    elif ema_down:
        score -= 10
        ema_aligned = True
        reasons_bear.append("EMA20 < EMA50 < EMA200")
    elif s.ema_fast > s.ema_mid:
        score += 4
    elif s.ema_fast < s.ema_mid:
        score -= 4

    # Harga vs EMA200
    if s.close > s.ema_slow:
        score += 5
    else:
        score -= 5

    # EMA20/50 cross
    crossed_up = s.ema_fast_prev <= s.ema_mid_prev and s.ema_fast > s.ema_mid
    crossed_down = s.ema_fast_prev >= s.ema_mid_prev and s.ema_fast < s.ema_mid
    if crossed_up:
        score += 8
        reasons_bull.append("EMA20 cross up EMA50")
    elif crossed_down:
        score -= 8
        reasons_bear.append("EMA20 cross down EMA50")

    # --- RSI ---
    if s.rsi <= config.RSI_OVERSOLD:
        score += 8
        reasons_bull.append(f"RSI oversold ({s.rsi:.0f})")
    elif s.rsi >= config.RSI_OVERBOUGHT:
        score -= 8
        reasons_bear.append(f"RSI overbought ({s.rsi:.0f})")
    if s.rsi > 50 and s.rsi >= s.rsi_prev:
        score += 4
    elif s.rsi < 50 and s.rsi <= s.rsi_prev:
        score -= 4

    # --- Divergensi RSI vs harga (sinyal pembalikan lebih awal) ---
    if s.rsi_divergence == "bullish":
        score += 6
        reasons_bull.append("Divergensi bullish RSI")
    elif s.rsi_divergence == "bearish":
        score -= 6
        reasons_bear.append("Divergensi bearish RSI")

    # --- MACD ---
    macd_golden = s.macd_prev <= s.macd_signal_prev and s.macd > s.macd_signal
    macd_death = s.macd_prev >= s.macd_signal_prev and s.macd < s.macd_signal
    macd_confirm = False
    if macd_golden:
        score += 12
        macd_confirm = True
        reasons_bull.append("MACD Golden Cross")
    elif macd_death:
        score -= 12
        macd_confirm = True
        reasons_bear.append("MACD Death Cross")

    if s.macd_hist > 0 and s.macd_hist >= s.macd_hist_prev:
        score += 6
        macd_confirm = True
    elif s.macd_hist < 0 and s.macd_hist <= s.macd_hist_prev:
        score -= 6
        macd_confirm = True
    if s.macd > 0:
        score += 3
    else:
        score -= 3

    # --- Volume spike ---
    volume_ok = False
    vol_ratio = (s.volume / s.vol_sma) if s.vol_sma > 0 else 0.0
    if vol_ratio >= config.VOLUME_SPIKE_RATIO:
        volume_ok = True
        if bull_di:
            score += 15
            reasons_bull.append(f"Volume spike {vol_ratio * 100:.0f}%")
        else:
            score -= 15
            reasons_bear.append(f"Volume spike {vol_ratio * 100:.0f}%")
    elif vol_ratio >= 1.5:
        volume_ok = True
        score += 6 if bull_di else -6

    # --- Bollinger breakout ---
    if s.close > s.bb_upper:
        score += 10
        reasons_bull.append("Breakout BB atas")
    elif s.close < s.bb_lower:
        score -= 10
        reasons_bear.append("Breakdown BB bawah")

    # --- ADX (kekuatan tren) ---
    not_sideways = s.adx >= 20.0
    trend_ok = s.adx >= config.ADX_TREND_MIN
    if s.adx >= config.ADX_STRONG:
        score += 8 if bull_di else -8
        reasons = reasons_bull if bull_di else reasons_bear
        reasons.append(f"ADX {s.adx:.0f} (kuat)")
    elif s.adx >= config.ADX_TREND_MIN:
        score += 5 if bull_di else -5

    # --- ATR expansion ---
    atr_rising = s.atr > s.atr_prev and s.atr >= s.atr_sma
    if atr_rising:
        score += 5 if bull_di else -5

    # --- Stoch RSI ---
    stoch_up = s.stoch_k_prev <= s.stoch_d_prev and s.stoch_k > s.stoch_d
    stoch_down = s.stoch_k_prev >= s.stoch_d_prev and s.stoch_k < s.stoch_d
    if stoch_up and s.stoch_k < 25:
        score += 6
        reasons_bull.append("StochRSI cross up (oversold)")
    elif stoch_down and s.stoch_k > 75:
        score -= 6
        reasons_bear.append("StochRSI cross down (overbought)")

    # --- VWAP ---
    if s.close > s.vwap:
        score += 3
    else:
        score -= 3

    # --- DI direction ---
    score += 4 if bull_di else -4

    # --- Konfirmasi trend TF (1h) ---
    if trend is not None:
        if trend.ema_fast > trend.ema_slow and trend.close > trend.ema_slow:
            score += 8
            reasons_bull.append("Trend 1H bullish")
        elif trend.ema_fast < trend.ema_slow and trend.close < trend.ema_slow:
            score -= 8
            reasons_bear.append("Trend 1H bearish")
        if trend.macd_hist > 0:
            score += 4
        else:
            score -= 4

    # --- Momentum jangka pendek (5m) ---
    momentum_ok = False
    if short is not None:
        short_bull = short.macd_hist > 0 and short.di_plus > short.di_minus
        short_bear = short.macd_hist < 0 and short.di_minus > short.di_plus
        if short_bull:
            score += 4
            momentum_ok = True
        elif short_bear:
            score -= 4
            momentum_ok = True

    action = "BUY" if score >= 0 else "SELL"
    reasons = reasons_bull if action == "BUY" else reasons_bear

    # macd_confirm harus searah action
    if action == "BUY":
        macd_dir_ok = macd_confirm and s.macd_hist > 0
        momentum_dir_ok = momentum_ok and (short is None or short.macd_hist > 0)
    else:
        macd_dir_ok = macd_confirm and s.macd_hist < 0
        momentum_dir_ok = momentum_ok and (short is None or short.macd_hist < 0)

    # --- Filter "extended" (menolak entry yang mengejar puncak/dasar) ---
    # Jarak harga dari EMA20 dalam satuan ATR + RSI chase cap. Tren yang all-
    # indicator-align tapi harganya sudah jauh dari EMA20 sering berarti
    # pergerakan yang memicu sinyal sudah SELESAI, bukan baru mulai.
    atr_safe = s.atr if s.atr > 0 else max(s.close * 0.005, 1e-9)
    extension = abs(s.close - s.ema_fast) / atr_safe
    if action == "BUY":
        not_extended = not (
            (s.close > s.ema_fast and extension > config.EXTENSION_ATR_MULT)
            or s.rsi >= config.RSI_CHASE_MAX
        )
    else:
        not_extended = not (
            (s.close < s.ema_fast and extension > config.EXTENSION_ATR_MULT)
            or s.rsi <= config.RSI_CHASE_MIN
        )

    return ScoreResult(
        score=abs(score),
        action=action,
        reasons=reasons[:6],
        trend_ok=trend_ok,
        volume_ok=volume_ok,
        momentum_ok=momentum_dir_ok,
        not_sideways=not_sideways,
        atr_rising=atr_rising,
        macd_confirm=macd_dir_ok,
        ema_aligned=ema_aligned
        and (
            (action == "BUY" and s.ema_fast > s.ema_mid)
            or (action == "SELL" and s.ema_fast < s.ema_mid)
        ),
        not_extended=not_extended,
    )


def _build_trade_plan(action: str, s: IndicatorSnapshot) -> TradePlan:
    """Bangun entry/SL/TP berbasis ATR & cek ruang menuju resistance/support."""
    entry = s.close
    atr = s.atr if s.atr > 0 else max(entry * 0.005, 1e-9)

    if action == "BUY":
        sl = entry - config.SL_ATR_MULT * atr
        tp1 = entry + config.TP1_ATR_MULT * atr
        tp2 = entry + config.TP2_ATR_MULT * atr
        tp3 = entry + config.TP3_ATR_MULT * atr
        risk = entry - sl
        reward = tp2 - entry
        # Ruang menuju resistance (swing high). Breakout (entry>=swing_high) dianggap ok.
        room_ok = (s.swing_high <= entry) or ((s.swing_high - entry) >= 0.75 * atr)
    else:
        sl = entry + config.SL_ATR_MULT * atr
        tp1 = entry - config.TP1_ATR_MULT * atr
        tp2 = entry - config.TP2_ATR_MULT * atr
        tp3 = entry - config.TP3_ATR_MULT * atr
        risk = sl - entry
        reward = entry - tp2
        room_ok = (s.swing_low >= entry) or ((entry - s.swing_low) >= 0.75 * atr)

    rr = (reward / risk) if risk > 0 else 0.0
    return TradePlan(
        entry=entry,
        stop_loss=sl,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        risk_reward=round(rr, 2),
        room_to_resistance_ok=room_ok,
    )


def _gate_failures(sr: ScoreResult, plan: TradePlan) -> List[str]:
    """Daftar gate wajib Level 1 yang GAGAL (kosong = lolos semua)."""
    checks = (
        (sr.trend_ok, "Trend lemah"),
        (sr.not_sideways, "Sideways"),
        (sr.volume_ok, "Volume kurang"),
        (sr.momentum_ok, "Momentum kurang"),
        (sr.atr_rising, "ATR tidak naik"),
        (sr.macd_confirm, "MACD belum konfirmasi"),
        (sr.ema_aligned, "EMA belum align"),
        (plan.room_to_resistance_ok, "Dekat resistance"),
        (plan.risk_reward >= config.MIN_RISK_REWARD, "RR < 1:2"),
        (sr.not_extended, "Sudah extended (telat)"),
    )
    return [label for ok, label in checks if not ok]


def _passes_level1_gates(sr: ScoreResult, plan: TradePlan) -> bool:
    """Semua syarat wajib Level 1 harus terpenuhi."""
    return not _gate_failures(sr, plan)


def _trend_label(s: IndicatorSnapshot, action: str) -> str:
    if s.adx < 20:
        return "Sideways"
    strength = "Strong " if s.adx >= config.ADX_STRONG else ""
    direction = "Bullish" if action == "BUY" else "Bearish"
    return f"{strength}{direction}".strip()


def _macd_label(s: IndicatorSnapshot) -> str:
    golden = s.macd_prev <= s.macd_signal_prev and s.macd > s.macd_signal
    death = s.macd_prev >= s.macd_signal_prev and s.macd < s.macd_signal
    if golden:
        return "Golden Cross"
    if death:
        return "Death Cross"
    return "Bullish" if s.macd_hist > 0 else "Bearish"


def _confidence(score: int) -> int:
    return int(max(50, min(99, round(55 + score * 0.42))))


def _atr_label(s: IndicatorSnapshot) -> str:
    if s.atr_sma <= 0:
        return "N/A"
    ratio = s.atr / s.atr_sma
    if ratio >= 1.3:
        return "High"
    if ratio >= 1.0:
        return "Medium"
    return "Low"


# --------------------------------------------------------------------------- #
# Market snapshot (harga / %change / volume) untuk panel favorit
# --------------------------------------------------------------------------- #
def _to_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _market_rows(summ: dict, pairs: List[str], quote: str) -> List[dict]:
    """Bangun baris pasar (harga, %24j, %7h, volume) untuk daftar pair tertentu."""
    tickers = summ.get("tickers", {}) if isinstance(summ, dict) else {}
    p24 = summ.get("prices_24h", {}) if isinstance(summ, dict) else {}
    p7 = summ.get("prices_7d", {}) if isinstance(summ, dict) else {}
    vol_key = f"vol_{quote}"
    rows: List[dict] = []
    for pk in pairs:
        t = tickers.get(pk)
        if not isinstance(t, dict):
            rows.append({"pair": pk, "display": pair_display(pk, quote), "available": False})
            continue
        last = _to_float(t.get("last"))
        nkey = pk.replace("_", "")            # key prices_24h/7d tanpa underscore
        o24 = _to_float(p24.get(nkey))
        o7 = _to_float(p7.get(nkey))
        vol_idr = _to_float(t.get(vol_key))
        rows.append(
            {
                "pair": pk,
                "display": pair_display(pk, quote),
                "available": True,
                "last": format_idr(last),
                "last_raw": last,
                "change_24h": round((last - o24) / o24 * 100.0, 2) if o24 else 0.0,
                "change_7d": round((last - o7) / o7 * 100.0, 2) if o7 else 0.0,
                "high": format_idr(_to_float(t.get("high"))),
                "low": format_idr(_to_float(t.get("low"))),
                "vol_idr": vol_idr,
            }
        )
    return rows


def _available_pairs(summ: dict, quote: str) -> List[dict]:
    """Daftar semua pair *_quote yang tersedia (untuk dropdown tambah favorit)."""
    tickers = summ.get("tickers", {}) if isinstance(summ, dict) else {}
    suffix = f"_{quote}"
    out = [
        {"pair": pk, "display": pair_display(pk, quote)}
        for pk in tickers
        if pk.endswith(suffix)
    ]
    out.sort(key=lambda r: r["display"])
    return out


def _top_movers(summ: dict, quote: str, count: int) -> dict:
    """Gainer & loser 24 jam teratas (dari summaries). Filter likuiditas minimal."""
    rows = _market_rows(summ, _available_pair_keys(summ, quote), quote)
    live = [
        r for r in rows
        if r.get("available") and r.get("vol_idr", 0) >= config.MIN_QUOTE_VOLUME_24H
    ]
    live.sort(key=lambda r: r["change_24h"], reverse=True)
    return {
        "gainers": live[:count],
        "losers": list(reversed(live[-count:])) if len(live) > count else list(reversed(live)),
    }


def _available_pair_keys(summ: dict, quote: str) -> List[str]:
    tickers = summ.get("tickers", {}) if isinstance(summ, dict) else {}
    suffix = f"_{quote}"
    return [pk for pk in tickers if pk.endswith(suffix)]


def _order_book_summary(depth: dict, quote: str) -> dict:
    """Ringkas order book: best bid/ask, spread %, kedalaman IDR beberapa level."""
    buys = depth.get("buy", []) if isinstance(depth, dict) else []
    sells = depth.get("sell", []) if isinstance(depth, dict) else []
    if not buys or not sells:
        return {"available": False}

    def _lvl(row) -> Tuple[float, float]:
        try:
            return float(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            return 0.0, 0.0

    best_bid, _ = _lvl(buys[0])
    best_ask, _ = _lvl(sells[0])
    if best_bid <= 0 or best_ask <= 0:
        return {"available": False}
    mid = (best_bid + best_ask) / 2.0
    spread_pct = (best_ask - best_bid) / mid * 100.0 if mid else 0.0
    # Kedalaman 10 level teratas (nilai IDR = harga*jumlah).
    bid_depth = sum(p * a for p, a in (_lvl(r) for r in buys[:10]))
    ask_depth = sum(p * a for p, a in (_lvl(r) for r in sells[:10]))
    return {
        "available": True,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread_pct": round(spread_pct, 3),
        "bid_depth_idr": bid_depth,
        "ask_depth_idr": ask_depth,
    }


# --------------------------------------------------------------------------- #
# FOMO / Pump detector
# --------------------------------------------------------------------------- #
def _detect_fomo(
    df: Optional[pd.DataFrame],
    snap: Optional[IndicatorSnapshot],
) -> Optional[Tuple[float, float, str]]:
    """Deteksi pump mendadak (harga NAIK + volume melonjak) pada FOMO_TF.

    Ambang harga/volume dibaca live dari settings_store (bisa diubah via UI).
    Kembalikan (price_pct, vol_mult, stage) bila pump terdeteksi, else None.
    `stage` = "full" (jendela cepat) atau "slow" (kumulatif bertahap).

    Ambang fungsi ini adalah DEFINISI "pump" bagi seluruh sistem: ia menyalakan
    `Signal.is_fomo`, dan lewat situ auto_trade, fomo_history, fomo_sim,
    paper_trade, dan FOMO_BLOCK_BUY — sementara `backtest.py` mereplikasinya
    untuk menentukan entry set tiap ablation. Melonggarkannya di sini akan
    menggeser semua itu sekaligus. Peringatan yang lebih dini ditangani
    `_detect_fomo_early()` lewat flag terpisah, justru supaya definisi ini
    tidak perlu diutak-atik.
    """
    if not settings_store.get("fomo_enabled", config.FOMO_ENABLED):
        return None
    if df is None or snap is None:
        return None
    if snap.rsi > config.FOMO_RSI_MAX:
        return None  # sudah parabolik (kemungkinan puncak) -> jangan picu di kedua jendela

    closes = df["close"]
    last = float(closes.iloc[-1])
    vol_mult = (snap.volume / snap.vol_sma) if snap.vol_sma > 0 else 0.0

    # 1) Burst cepat: lonjakan singkat dalam jendela pendek (FOMO_WINDOW_BARS,
    #    default ~15 menit) + volume melonjak jelas.
    bars = config.FOMO_WINDOW_BARS
    price_thr = float(settings_store.get("fomo_price_pct", config.FOMO_PRICE_PCT))
    vol_thr = float(settings_store.get("fomo_volume_mult", config.FOMO_VOLUME_MULT))
    if len(df) >= bars + 1:
        ref = float(closes.iloc[-1 - bars])
        if ref > 0:
            price_pct = (last - ref) / ref * 100.0
            if price_pct >= price_thr and vol_mult >= vol_thr:
                return price_pct, vol_mult, "full"

    # 2) Bertahap (slow-burn): kenaikan KUMULATIF selama beberapa jam yang
    #    tidak pernah membentuk satu lonjakan 15-menit di atas ambang (mis.
    #    naik pelan-pelan sepanjang hari). Jendela lebih lebar, ambang %
    #    lebih tinggi (kumulatif), tapi syarat volume lebih longgar karena
    #    yang dicari adalah minat beli yang bertahan, bukan satu ledakan.
    tf_minutes = int(config.TIMEFRAMES.get(config.FOMO_TF, "5"))
    slow_hours = float(settings_store.get("fomo_slow_window_hours", config.FOMO_SLOW_WINDOW_HOURS))
    slow_bars = max(bars + 1, round(slow_hours * 60 / tf_minutes))
    if len(df) >= slow_bars + 1:
        ref_slow = float(closes.iloc[-1 - slow_bars])
        if ref_slow > 0:
            price_pct_slow = (last - ref_slow) / ref_slow * 100.0
            slow_price_thr = float(settings_store.get("fomo_slow_price_pct", config.FOMO_SLOW_PRICE_PCT))
            slow_vol_thr = float(settings_store.get("fomo_slow_vol_mult", config.FOMO_SLOW_VOL_MULT))
            if price_pct_slow >= slow_price_thr and vol_mult >= slow_vol_thr:
                return price_pct_slow, vol_mult, "slow"

    return None


def _detect_fomo_early(
    df: Optional[pd.DataFrame],
    snap: Optional[IndicatorSnapshot],
) -> Optional[Tuple[float, float]]:
    """Pump yang baru separuh jalan: ambang lebih rendah dari `_detect_fomo`.

    Hanya dipanggil bila `_detect_fomo` sudah mengembalikan None, jadi keduanya
    tidak pernah menyala bersamaan. Hasilnya mengisi `is_fomo_early` — **bukan**
    `is_fomo` — sehingga tidak ada satu pun jalur uang, riwayat, atau backtest
    yang ikut berubah artinya. Lihat config.FOMO_EARLY_ENABLED.
    """
    if not settings_store.get("fomo_enabled", config.FOMO_ENABLED):
        return None
    if not settings_store.get("fomo_early_enabled", config.FOMO_EARLY_ENABLED):
        return None
    if df is None or snap is None:
        return None
    if snap.rsi > config.FOMO_RSI_MAX:
        return None

    bars = config.FOMO_WINDOW_BARS
    if len(df) < bars + 1:
        return None
    closes = df["close"]
    ref = float(closes.iloc[-1 - bars])
    if ref <= 0:
        return None
    vol_mult = (snap.volume / snap.vol_sma) if snap.vol_sma > 0 else 0.0
    price_pct = (float(closes.iloc[-1]) - ref) / ref * 100.0

    price_thr = float(settings_store.get("fomo_early_price_pct", config.FOMO_EARLY_PRICE_PCT))
    vol_thr = float(settings_store.get("fomo_early_vol_mult", config.FOMO_EARLY_VOLUME_MULT))
    if price_pct >= price_thr and vol_mult >= vol_thr:
        return price_pct, vol_mult
    return None


def _detect_accumulation(
    df: Optional[pd.DataFrame],
    snap: Optional[IndicatorSnapshot],
) -> Optional[Tuple[float, float]]:
    """Volume masuk deras sementara harga masih DIAM — kandidat pra-pump.

    Satu-satunya detektor di sistem ini yang bisa berbunyi sebelum harga
    bergerak; skoring teknikal maupun FOMO sama-sama mensyaratkan gerak yang
    sudah terjadi. Kembalikan (price_pct, vol_mult) atau None.

    "Diam" diuji di DUA jendela. Tanpa jendela lambat, dataran datar di PUNCAK
    sebuah pump lolos sebagai akumulasi — volume masih tinggi, harga berhenti
    naik — persis kebalikan dari yang dicari, dan justru pada momen terburuk
    untuk masuk.
    """
    if not settings_store.get("accum_enabled", config.ACCUM_ENABLED):
        return None
    if df is None or snap is None:
        return None
    if snap.vol_sma <= 0:
        return None

    vol_mult = snap.volume / snap.vol_sma
    vol_thr = float(settings_store.get("accum_vol_mult", config.ACCUM_VOL_MULT))
    if vol_mult < vol_thr:
        return None
    # RSI sudah panas berarti gerakannya sudah dimulai — bukan lagi akumulasi.
    if snap.rsi > float(settings_store.get("accum_rsi_max", config.ACCUM_RSI_MAX)):
        return None

    bars = config.FOMO_WINDOW_BARS
    if len(df) < bars + 1:
        return None
    closes = df["close"]
    last = float(closes.iloc[-1])
    ref = float(closes.iloc[-1 - bars])
    if ref <= 0:
        return None
    price_pct = (last - ref) / ref * 100.0
    price_max = float(settings_store.get("accum_max_price_pct", config.ACCUM_MAX_PRICE_PCT))
    if abs(price_pct) > price_max:
        return None

    # Jendela lambat: pastikan ini bukan puncak pump yang sedang mendatar.
    tf_minutes = int(config.TIMEFRAMES.get(config.FOMO_TF, "5"))
    slow_hours = float(settings_store.get("fomo_slow_window_hours", config.FOMO_SLOW_WINDOW_HOURS))
    slow_bars = max(bars + 1, round(slow_hours * 60 / tf_minutes))
    if len(df) >= slow_bars + 1:
        ref_slow = float(closes.iloc[-1 - slow_bars])
        if ref_slow > 0:
            slow_pct = (last - ref_slow) / ref_slow * 100.0
            slow_max = float(settings_store.get("accum_max_slow_pct", config.ACCUM_MAX_SLOW_PCT))
            if abs(slow_pct) > slow_max:
                return None

    return price_pct, vol_mult


# --------------------------------------------------------------------------- #
# Analyze one pair
# --------------------------------------------------------------------------- #
def analyze_pair(
    client: IndodaxClient,
    pair_key: str,
    primary_tf: Optional[str] = None,
    trend_tf: Optional[str] = None,
) -> Optional[Signal]:
    """Analisa satu pair.

    Kembalikan Signal bila score >= WATCH_SCORE, else None. Level:
      2 = EXTREME, 1 = URGENT (keduanya lolos semua gate → dikirim ke Telegram),
      0 = watchlist (kandidat: skor cukup tapi belum tembus ambang / belum lolos gate).
    """
    ptf = primary_tf if primary_tf in config.TIMEFRAMES else config.PRIMARY_TF
    ttf = trend_tf if trend_tf in config.TIMEFRAMES else config.TREND_TF
    # Mode confirmed-only: buang candle terakhir yang masih terbentuk agar sinyal
    # tidak "repaint" (telat 1 bar, tapi lebih pasti).
    confirmed_only = bool(settings_store.get("confirmed_only", config.CONFIRMED_ONLY))
    try:
        snapshots: Dict[str, IndicatorSnapshot] = {}
        fomo_df: Optional[pd.DataFrame] = None
        for tf_key in config.TIMEFRAMES:
            df = client.fetch_candles(pair_key, tf_key)
            if df is None:
                continue
            # Serap candle 1 jam ke summary harian per coin SEBELUM apa pun yang
            # bisa membuat fungsi ini return lebih awal — semua pair yang discan
            # ikut terekam, bukan cuma yang jadi sinyal. Pakai df mentah: modul
            # itu hanya menyimpan hari yang sudah SELESAI, jadi bar terakhir yang
            # masih terbentuk memang tidak terpakai.
            if tf_key == config.TREND_TF:
                try:
                    daily_summary.ingest(pair_key, df)
                except Exception as exc:  # noqa: BLE001 - jangan jatuhkan scan
                    log.debug("%s: ingest summary harian gagal (%s).", pair_key, exc)
            if confirmed_only and len(df) > 1:
                df = df.iloc[:-1]  # drop bar terakhir (belum close)
            if tf_key == config.FOMO_TF:
                fomo_df = df  # simpan candle mentah untuk hitung % lonjakan FOMO
            snap = compute_indicators(df)
            if snap is not None:
                snapshots[tf_key] = snap

        primary = snapshots.get(ptf)
        if primary is None:
            log.debug("%s: data primary (%s) tidak cukup.", pair_key, ptf)
            return None

        trend = snapshots.get(ttf)
        short = snapshots.get("5m")

        sr = _score_snapshot(primary, trend, short)

        # FOMO dinilai independen dari score teknikal: pump murni bisa lolos
        # walau setup teknikal belum bagus (score < WATCH_SCORE).
        fomo_snap = snapshots.get(config.FOMO_TF)
        fomo = _detect_fomo(fomo_df, fomo_snap)
        # Ketiganya saling eksklusif dan diperiksa dari yang paling matang ke
        # yang paling dini, supaya satu pair tidak pernah membunyikan dua kanal
        # sekaligus untuk gerakan yang sama.
        fomo_early = _detect_fomo_early(fomo_df, fomo_snap) if fomo is None else None
        accum = (
            _detect_accumulation(fomo_df, fomo_snap)
            if fomo is None and fomo_early is None
            else None
        )
        if (
            sr.score < config.WATCH_SCORE
            and fomo is None
            and fomo_early is None
            and accum is None
        ):
            return None

        # Pump bersifat bullish; paksa BUY untuk trade plan bila sinyal muncul
        # semata karena FOMO/peringatan dini (score teknikal di bawah ambang
        # watchlist). Tanpa arah, _build_trade_plan tidak punya acuan SL/TP.
        action = sr.action
        if sr.score < config.WATCH_SCORE and (
            fomo is not None or fomo_early is not None or accum is not None
        ):
            action = "BUY"

        plan = _build_trade_plan(action, primary)
        failures = _gate_failures(sr, plan)
        # Pump yang sedang berlangsung adalah momen TERBURUK untuk membuka BUY:
        # entry acak terukur mengalahkan entry saat FOMO sebesar 1,85pp/trade.
        # Alert peringatan FOMO tetap terkirim lewat jalurnya sendiri — yang
        # diblokir di sini hanya ajakan BELI-nya.
        if config.FOMO_BLOCK_BUY and fomo is not None and action == "BUY":
            failures.append("Pump aktif (jangan kejar)")
        is_alert = sr.score >= config.LEVEL1_SCORE and not failures
        if is_alert:
            level = 2 if sr.score >= config.LEVEL2_SCORE else 1
        else:
            level = 0  # watchlist: tampil di dashboard, tidak dikirim ke Telegram

        vol_pct = (primary.volume / primary.vol_sma * 100.0) if primary.vol_sma > 0 else 0.0
        ema_text = (
            f"EMA20 {format_idr(primary.ema_fast)} · "
            f"EMA50 {format_idr(primary.ema_mid)} · "
            f"EMA200 {format_idr(primary.ema_slow)}"
        )

        return Signal(
            pair_key=pair_key,
            display=pair_display(pair_key, config.QUOTE_CURRENCY),
            action=action,
            level=level,
            score=sr.score,
            confidence=_confidence(sr.score),
            price=primary.close,
            trend_label=_trend_label(primary, action),
            support=min(primary.swing_low, primary.bb_lower),
            resistance=max(primary.swing_high, primary.bb_upper),
            plan=plan,
            rsi=primary.rsi,
            macd_label=_macd_label(primary),
            volume_pct=vol_pct,
            atr_label=_atr_label(primary),
            adx=primary.adx,
            ema_text=ema_text,
            reasons=sr.reasons,
            failed_gates=failures,
            tf=ptf,
            trend_tf=ttf,
            is_fomo=fomo is not None,
            fomo_pct=fomo[0] if fomo else (fomo_early[0] if fomo_early else 0.0),
            fomo_vol_mult=fomo[1] if fomo else (fomo_early[1] if fomo_early else 0.0),
            divergence=primary.rsi_divergence,
            fomo_stage=fomo[2] if fomo else "",
            is_fomo_early=fomo_early is not None,
            is_accum=accum is not None,
            accum_price_pct=accum[0] if accum else 0.0,
            accum_vol_mult=accum[1] if accum else 0.0,
            ema_fast_raw=primary.ema_fast,
            ema_mid_raw=primary.ema_mid,
            ema_slow_raw=primary.ema_slow,
            atr_raw=primary.atr,
            vwap_raw=primary.vwap,
            bb_width_raw=primary.bb_width,
            stoch_k_raw=primary.stoch_k,
        )
    except Exception as exc:  # jaga agar satu pair error tidak menjatuhkan scan
        log.warning("Analisa %s error: %s", pair_key, exc)
        return None


# --------------------------------------------------------------------------- #
# Message formatting
# --------------------------------------------------------------------------- #
def _konteks_harian(sig: Signal) -> str:
    """Satu baris konteks dari summary harian coin ini (`daily_summary`).

    Menjawab "angka ini normal atau tidak UNTUK COIN INI" — +6% berarti hal yang
    sangat berbeda di BTC (p95 gerak per jam ~0,6%) dan di altcoin tipis. Murni
    informasi: tidak menyentuh scoring maupun gating.

    Kembalikan "" bila data belum cukup (`DAILY_MIN_DAYS`) — lebih baik alert
    tanpa konteks daripada persentil dari sampel 2 hari.
    """
    try:
        b = daily_summary.baseline(sig.pair_key)
    except Exception as exc:  # noqa: BLE001 - konteks tidak boleh menggagalkan alert
        log.debug("%s: baseline harian gagal (%s).", sig.pair_key, exc)
        return ""
    if not b:
        return ""

    bagian: List[str] = []
    vol_now = pair_volume_24h(sig.pair_key)
    med_vol = float(b.get("vol_idr_median") or 0.0)
    if vol_now and med_vol > 0:
        bagian.append(f"vol <b>{vol_now / med_vol:.1f}×</b> median")
    p95_jam = float(b.get("hour_move_p95") or 0.0)
    if p95_jam > 0:
        bagian.append(f"gerak/jam p95 {p95_jam:.2f}%")
    if not bagian:
        return ""
    return f"📅 {b['days']}h · " + " · ".join(bagian)


def format_alert(sig: Signal) -> str:
    """Alert teknikal — ringkas, hanya yang dipakai untuk mengambil keputusan.

    Yang dibuang dari versi lama karena tidak menggerakkan keputusan: label ATR
    High/Medium/Low, deret EMA mentah, dan disclaimer yang berulang di tiap
    pesan. Nilai indikator dipadatkan jadi satu baris; `reasons` sudah menyebut
    yang benar-benar memicu skor, jadi mengulangnya per-baris cuma menambah
    tinggi pesan tanpa menambah informasi.
    """
    lvl = "L2 EXTREME" if sig.level >= 2 else "L1 URGENT"
    emoji = "🟢" if sig.action == "BUY" else "🔴"
    p = sig.plan
    # Alasan dibatasi 4 teratas (urut sesuai kontribusi skor di `_score_snapshot`).
    reasons = " · ".join(esc(r) for r in sig.reasons[:4]) or "Konfluensi indikator"
    konteks = _konteks_harian(sig)
    blok_konteks = f"{konteks}\n" if konteks else ""

    return (
        f"🚨 <b>{lvl} · {emoji} {sig.action} {esc(sig.display)}</b>\n"
        f"{format_idr(sig.price)} · {sig.tf or config.PRIMARY_TF}/"
        f"{sig.trend_tf or config.TREND_TF} · conf {sig.confidence}% "
        f"(score {sig.score})\n"
        f"\n"
        f"<b>Entry</b> {format_idr(p.entry)} · <b>SL</b> {format_idr(p.stop_loss)} "
        f"· RR 1:{p.risk_reward}\n"
        f"<b>TP</b> {format_idr(p.tp1)} / {format_idr(p.tp2)} / {format_idr(p.tp3)}\n"
        f"S {format_idr(sig.support)} · R {format_idr(sig.resistance)}\n"
        f"\n"
        f"RSI {sig.rsi:.0f} · ADX {sig.adx:.0f} · MACD {esc(sig.macd_label)} · "
        f"Vol {sig.volume_pct:.0f}% · {esc(sig.trend_label)}\n"
        f"{blok_konteks}"
        f"• {reasons}"
    )


def fomo_confidence(pair_key: str) -> Dict[str, object]:
    """Tier keyakinan sinyal FOMO berdasar likuiditas pair.

    Efek terukur jauh lebih besar di koin tipis, TAPI di sana sebagian besar
    selisih adalah mikrostruktur (pump mencetak di ask, lalu "turun" balik ke
    mid) — bukan pergerakan yang bisa dieksekusi. Jadi koin tipis justru dapat
    tier keyakinan RENDAH meski angkanya terlihat paling besar. Angka `edge_pp`
    adalah selisih terhadap bar acak pada horizon 1 jam, per tier.
    """
    vol = pair_volume_24h(pair_key)
    if vol >= config.FOMO_VOL_TIER_HIGH:
        tier, icon = "TINGGI", "🟢"
        note = "likuid, selisih paling mungkin nyata — tapi habis dalam 24 jam"
    elif vol >= config.FOMO_VOL_TIER_MID:
        tier, icon = "SEDANG", "🟡"
        note = "efek bertahan sampai 24 jam, hitung slip"
    else:
        tier, icon = "RENDAH", "🔴"
        note = "koin tipis — sebagian besar selisih itu spread, bukan cuan"
    p = config.FOMO_TIER_PROFILE[tier]
    return {"tier": tier, "icon": icon, "vol": vol, "note": note, "profile": p}


def _blok_likuiditas(sig: Signal) -> str:
    """Baris likuiditas untuk pesan FOMO — spread, kedalaman buku, breakeven.

    Ini pengganti gate yang dulu MENAHAN peringatan pump di pair bespread lebar.
    Menahannya salah arah: peringatan paling berharga justru di koin tipis. Yang
    benar adalah tetap memperingatkan, sambil menyebut angka biayanya supaya
    tidak ada yang mencoba mentradingkan pump yang breakeven-nya di atas seluruh
    distribusi kemenangannya.
    """
    if sig.spread_pct < 0:
        return ""   # depth tidak terukur di scan ini — jangan mengarang angka
    be = costs.breakeven_pct(sig.spread_pct)
    depth_txt = format_idr(sig.depth_idr) if sig.depth_idr >= 0 else "?"
    return (
        f"Likuiditas · spread {sig.spread_pct:.2f}% · buku {depth_txt} · "
        f"BEP +{be:.2f}%"
    )


def _entry_pump(sig: Signal) -> Tuple[float, float, bool]:
    """`(harga, epoch, baru)` saat pump ini PERTAMA terdeteksi — acuan alert.

    Diambil dari daftar FOMO (`fomo_history`) selama event-nya masih dilacak;
    kalau pair belum ada di daftar — alert pertama untuk pump ini — entry adalah
    harga sekarang, waktunya sekarang, dan flag `baru` True (judul alert jadi
    "NEW PUMP"). Import-nya lokal supaya `scanner` tidak menarik `fomo_history`
    di import time dan urutan layer modul tetap seperti sekarang.
    """
    try:
        import fomo_history
        info = fomo_history.entry_info(sig.pair_key)
    except Exception as exc:  # noqa: BLE001 - acuan tidak boleh menggagalkan alert
        log.debug("%s: entry pump tidak terbaca (%s).", sig.pair_key, exc)
        info = None
    if info and info[0] > 0:
        return float(info[0]), float(info[1]), False
    return float(sig.price), time.time(), True


def _pump_sebelumnya(sig: Signal) -> str:
    """Baris konteks: bagaimana pump TERAKHIR pair ini berakhir (entry +
    perubahan akhir + berapa lama lalu), agar pembaca tahu apakah pump di pair
    ini historisnya cenderung untung atau rugi. Import lokal — alasan sama
    dengan `_entry_pump`. Kosong bila belum ada riwayat pump lain untuk pair ini.
    """
    try:
        import fomo_history
        prev = fomo_history.previous_event(sig.pair_key)
    except Exception as exc:  # noqa: BLE001 - konteks tidak boleh menggagalkan alert
        log.debug("%s: pump sebelumnya tidak terbaca (%s).", sig.pair_key, exc)
        prev = None
    if not prev:
        return ""
    ago_h = (time.time() - float(prev["entry_ts"])) / 3600.0
    return f"Pump sebelumnya: {prev['entry']} ({prev['change_pct']:+.1f}%, {ago_h:.1f}j lalu)\n"


def format_fomo_alert(sig: Signal) -> str:
    """Peringatan pump — **sinyal JUAL/HINDARI, bukan ajakan beli**.

    Diubah arahnya setelah pengukuran atas 4.170 event pump: entry acak
    MENGALAHKAN entry saat FOMO sebesar 1,85pp per trade.

    Isinya sengaja cuma fakta pump itu sendiri: harga sekarang + jaraknya dari
    entry, acuan entry, pump TERAKHIR di pair ini (kalau ada riwayatnya) sebagai
    konteks untung/rugi, besar lonjakan, volume, RSI/ADX, tier likuiditas, dan
    biaya. Tidak ada saran aksi — keputusan tetap di tangan manusia, dan sistem
    tidak mengeksekusi apa pun.
    """
    # Jendela yang DISEBUT harus jendela yang benar-benar dipakai memicu: pump
    # bertahap diukur atas jam-an, dan menyebutnya "~15 menit" membuat angka
    # lonjakannya terbaca jauh lebih dramatis daripada kenyataannya.
    if sig.fomo_stage == "slow":
        slow_hours = float(
            settings_store.get("fomo_slow_window_hours", config.FOMO_SLOW_WINDOW_HOURS)
        )
        window_min = int(round(slow_hours * 60))
    else:
        window_min = config.FOMO_WINDOW_BARS * _tf_minutes(config.FOMO_TF)
    c = fomo_confidence(sig.pair_key)
    vol_txt = format_idr(c["vol"]) if c["vol"] else "?"
    blok_likuid = _blok_likuiditas(sig)

    # Acuan: alert pertama menampilkan harga = entry (+0,0%) dan judul "NEW PUMP";
    # alert ulang atas pump yang sama berjudul "PUMP" dan menunjukkan seberapa
    # jauh harga sudah berlari sejak peringatan pertama — angka yang hilang kalau
    # cuma harga terkini.
    entry, entry_ts, baru = _entry_pump(sig)
    delta_pct = (sig.price - entry) / entry * 100.0 if entry else 0.0
    if sig.is_fomo_early:
        # Tingkat EARLY tidak pernah membuat event di fomo_history (start_scan
        # hanya dipicu is_fomo), jadi acuan entry-nya selalu harga saat ini.
        judul = "EARLY PUMP"
    else:
        judul = "NEW PUMP" if baru else "PUMP"
    entry_wkt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry_ts))

    return (
        f"⚠️ <b>{judul} — {esc(sig.pair_key)}</b>\n"
        f"Harga: {format_idr(sig.price)} ({delta_pct:+.1f}%)\n"
        f"Entry: {format_idr(entry)} ({entry_wkt})\n"
        f"{_pump_sebelumnya(sig)}"
        f"Lonjakan: +{sig.fomo_pct:.1f}% dalam ~{window_min} menit\n"
        f"Volume: {sig.fomo_vol_mult:.1f}× rata-rata\n"
        f"RSI: {sig.rsi:.0f} · ADX: {sig.adx:.0f}\n"
        f"\n"
        f"{c['icon']} Keyakinan: {c['tier']} · vol 24j {vol_txt}"
        + (f"\n{blok_likuid}" if blok_likuid else "")
    )


def _tf_minutes(tf_key: str) -> int:
    """Perkiraan menit per bar dari label timeframe (mis. '5m' -> 5, '1h' -> 60)."""
    tf = tf_key.strip().lower()
    try:
        if tf.endswith("m"):
            return int(tf[:-1])
        if tf.endswith("h"):
            return int(tf[:-1]) * 60
    except ValueError:
        pass
    return 5


def format_accum_alert(sig: Signal) -> str:
    """Peringatan AKUMULASI: volume masuk, harga belum bergerak.

    Ini sinyal paling dini yang bisa dihasilkan sistem ini — dan karena itu
    yang paling sering salah. Pesannya menyebut hal itu terang-terangan: volume
    tanpa gerak harga bisa berarti posisi sedang dibangun, bisa juga sekadar
    satu pihak memindahkan barang. Tidak ada rencana entry/SL/TP di sini,
    justru supaya ia tidak terbaca sebagai ajakan masuk.
    """
    window_min = config.FOMO_WINDOW_BARS * _tf_minutes(config.FOMO_TF)
    c = fomo_confidence(sig.pair_key)
    vol_txt = format_idr(c["vol"]) if c["vol"] else "?"
    blok_likuid = _blok_likuiditas(sig)
    return (
        f"👀 <b>AKUMULASI — {esc(sig.pair_key)}</b>\n"
        f"Harga: {format_idr(sig.price)} ({sig.accum_price_pct:+.1f}% / ~{window_min} menit)\n"
        f"Volume: {sig.accum_vol_mult:.1f}× rata-rata — harga masih diam\n"
        f"RSI: {sig.rsi:.0f} · ADX: {sig.adx:.0f}\n"
        f"\n"
        f"{c['icon']} Keyakinan: {c['tier']} · vol 24j {vol_txt}"
        + (f"\n{blok_likuid}" if blok_likuid else "")
        + "\n\n<i>Volume masuk sebelum harga gerak. Bisa awal pump, bisa juga "
        "sekadar perpindahan barang — belum ada konfirmasi arah.</i>"
    )


def format_prealert(sig: Signal) -> str:
    """Pra-alert: kandidat watchlist yang skornya MENANJAK beberapa scan.

    Sengaja mencantumkan gate yang BELUM lolos. Sinyal ini menurut definisinya
    belum memenuhi syarat alert penuh, dan menyembunyikan sisa syaratnya akan
    membuatnya terbaca sama otoritatifnya dengan alert L1 — padahal justru
    perbedaan itu satu-satunya alasan ia dikirim lebih awal.
    """
    p = sig.plan
    gates = ", ".join(sig.failed_gates[:3]) if sig.failed_gates else "—"
    emoji = "🟢" if sig.action == "BUY" else "🔴"
    return (
        f"🔎 <b>PRA-ALERT {emoji} {esc(sig.display)} — {sig.action}</b>\n"
        f"Skor: {sig.score} (naik +{sig.prealert_delta} beberapa scan terakhir)\n"
        f"Harga: {format_idr(sig.price)} · RSI {sig.rsi:.0f} · ADX {sig.adx:.0f}\n"
        f"Rencana: entry {format_idr(p.entry)} · SL {format_idr(p.stop_loss)} · "
        f"TP1 {format_idr(p.tp1)}\n"
        f"{esc(sig.trend_label)}\n"
        f"\n"
        f"<i>Belum lolos gate: {esc(gates)}</i>\n"
        f"<i>Setup sedang matang, BUKAN alert penuh (butuh skor "
        f"{config.LEVEL1_SCORE} + semua gate lolos).</i>"
    )


def format_signal_brief(sig: Signal) -> str:
    """Ringkasan singkat satu sinyal (dipakai command Telegram /scan, segala level)."""
    emoji = "🟢" if sig.action == "BUY" else "🔴"
    lvl = {2: "L2 EXTREME", 1: "L1 URGENT", 0: "WATCHLIST"}.get(sig.level, "?")
    fomo = " · 🚀 FOMO" if sig.is_fomo else ""
    p = sig.plan
    return (
        f"{emoji} <b>{esc(sig.display)}</b> — {sig.action} ({lvl}{fomo})\n"
        f"Harga {format_idr(sig.price)} · score {sig.score} · conf {sig.confidence}%\n"
        f"Entry {format_idr(p.entry)} · SL {format_idr(p.stop_loss)} · TP1 {format_idr(p.tp1)}\n"
        f"RSI {sig.rsi:.0f} · ADX {sig.adx:.0f} · Vol {sig.volume_pct:.0f}% · {esc(sig.trend_label)}"
    )


# --------------------------------------------------------------------------- #
# Scanner orchestrator
# --------------------------------------------------------------------------- #
class Scanner:
    def __init__(
        self,
        client: Optional[IndodaxClient] = None,
        notifier: Optional[TelegramNotifier] = None,
        cache: Optional[AlertCache] = None,
    ):
        self._client = client or IndodaxClient()
        self._notifier = notifier or TelegramNotifier()
        self._cache = cache or AlertCache()
        # Anti-spam FOMO terpisah: file & cooldown sendiri (lebih pendek).
        self._fomo_cache = AlertCache(
            path=config.FOMO_CACHE_FILE, cooldown=config.FOMO_COOLDOWN_SECONDS
        )
        # Tiap kanal peringatan punya cache SENDIRI, bukan satu cache dengan
        # action berbeda: AlertCache memperlakukan "arah berubah" sebagai izin
        # kirim seketika, jadi EARLY tepat setelah FULL di pair yang sama akan
        # lolos cooldown dan jadi spam justru saat pembaca sudah diberi tahu.
        self._fomo_early_cache = AlertCache(
            path=config.FOMO_EARLY_CACHE_FILE, cooldown=config.FOMO_EARLY_COOLDOWN_SECONDS
        )
        self._accum_cache = AlertCache(
            path=config.ACCUM_CACHE_FILE, cooldown=config.ACCUM_COOLDOWN_SECONDS
        )
        self._prealert_cache = AlertCache(
            path=config.PREALERT_CACHE_FILE, cooldown=config.PREALERT_COOLDOWN_SECONDS
        )
        # Radar pasar: pra-saring 505 pair dari summaries yang sudah di-fetch.
        self._radar = radar.MarketRadar(config.QUOTE_CURRENCY)
        self._ext_cursor = 0                      # posisi giliran tier luas
        self.last_promoted: List[str] = []        # dipromosikan radar siklus terakhir
        # Rincian komposisi siklus terakhir (inti/promosi/giliran) untuk dashboard.
        self.last_scan_info: Dict[str, int] = {}
        # Riwayat skor per pair antar-scan penuh, untuk mendeteksi setup yang
        # skornya MENANJAK (pra-alert). Hanya diisi dari scan penuh — scan
        # favorit punya cadence sendiri dan akan memalsukan rentetannya.
        self._score_hist: Dict[str, List[int]] = {}
        self._pairs: List[str] = []
        self._pairs_refreshed_at: float = 0.0
        # Snapshot sinyal scan terakhir (termasuk watchlist) untuk dashboard.
        self.last_signals: List[Signal] = []
        self.last_scan_ts: float = 0.0
        # Snapshot sinyal khusus favorit (scan cadence cepat).
        self.last_fav_signals: List[Signal] = []
        self.last_fav_scan_ts: float = 0.0
        # Cache ringkasan pasar (summaries) agar polling UI tidak membanjiri API.
        self._summaries_lock = threading.Lock()
        self._summaries_cache: dict = {}
        self._summaries_ts: float = 0.0

    def _dispatch(self, enabled: bool, text: str) -> bool:
        """Kirim `text` ke Telegram bila `enabled`; kalau tidak, anggap
        "terkirim" untuk keperluan cache/cooldown/alert_log pemanggil.

        Ini yang membuat segmen Alert independen dari deteksi: mematikan satu
        kanal di sini HANYA menahan panggilan HTTP ke Telegram di bawah —
        should_send/record cooldown, alert_log, dan `sent` di pemanggil semua
        tetap berjalan persis seperti saat kanalnya menyala, supaya menyalakan
        kembali nanti tidak memicu banjir alert basi dari selama ia senyap.
        """
        if not enabled:
            return True
        return self._notifier.send(text)

    def _refresh_pairs(self) -> List[str]:
        """Refresh daftar pair yang diawasi (lihat config.PAIR_REFRESH_SECONDS)."""
        now = time.time()
        if self._pairs and (now - self._pairs_refreshed_at) < config.PAIR_REFRESH_SECONDS:
            return self._pairs
        try:
            self._pairs = self._client.fetch_pairs(config.QUOTE_CURRENCY)
            self._pairs_refreshed_at = now
        except (requests.RequestException, ValueError) as exc:
            log.error("Gagal refresh daftar pair: %s", exc)
            if not self._pairs:
                self._pairs = []
        return self._pairs

    def pairs(self) -> List[str]:
        return self._refresh_pairs()

    def _select_scan_pairs(self) -> Tuple[List[str], Dict[str, int]]:
        """Susun daftar pair untuk SATU siklus scan.

        Universe yang diawasi (ratusan pair) tidak muat discan seluruhnya tiap
        siklus — ±0,8 detik per pair akan melampaui interval scan itu sendiri.
        Tiga jalur, dengan alasan berbeda-beda:

          1. **tier inti** — cukup likuid untuk ditradingkan, discan tiap siklus.
          2. **promosi radar** — sedang bergerak SEKARANG menurut delta
             `summaries`. Ini jalur cepat yang menutup lubang 43% itu: pair
             yang volumenya masih kecil tetap ikut discan pada menit ia mulai
             bergerak, bukan setengah jam setelah pump-nya menaikkan volume.
          3. **giliran tier luas** — jaring pengaman. Radar hanya melihat
             lonjakan mendadak; pair yang menanjak sangat perlahan tidak akan
             pernah tersorot, jadi tiap pair tetap kebagian indikator penuh
             secara berkala.
        """
        universe = self._refresh_pairs()
        if not universe:
            return [], {}

        core_set = {p for p in universe if pair_volume_24h(p) >= config.MIN_QUOTE_VOLUME_24H}
        core = [p for p in universe if p in core_set]
        extended = [p for p in universe if p not in core_set]

        promoted: List[str] = []
        hits: List[radar.RadarHit] = []
        if settings_store.module_enabled("radar"):
            try:
                hits = self._radar.update(self._get_summaries())
            except Exception as exc:  # noqa: BLE001 - radar tidak boleh menjatuhkan scan
                log.warning("Radar gagal: %s", exc)
            if hits:
                promoted = self._radar.promote(hits, exclude=core_set)
                if promoted:
                    log.info(
                        "Radar: %d pair bergerak, promosi %s.",
                        len(hits),
                        ", ".join(
                            f"{h.pair_key}({h.reason} {h.price_rate:+.1f}%/m)"
                            for h in hits
                            if h.pair_key in set(promoted)
                        )[:400],
                    )
        self.last_promoted = promoted

        slice_n = max(0, int(config.SCAN_EXTENDED_SLICE))
        rotating: List[str] = []
        if extended and slice_n:
            n = len(extended)
            start = self._ext_cursor % n
            rotating = [extended[(start + i) % n] for i in range(min(slice_n, n))]
            self._ext_cursor = (start + len(rotating)) % n

        seen = set()
        pairs: List[str] = []
        for p in core + promoted + rotating:
            if p not in seen:
                seen.add(p)
                pairs.append(p)

        info = {
            "universe": len(universe),
            "core": len(core),
            "promoted": len(promoted),
            "rotating": len(rotating),
            "radar_hits": len(hits),
        }
        return pairs, info

    # ------------------------------------------------------------------ #
    # Market snapshot untuk panel favorit
    # ------------------------------------------------------------------ #
    def _get_summaries(self, max_age: float = 15.0) -> dict:
        """Ambil ringkasan pasar dengan cache singkat (thread-safe)."""
        with self._summaries_lock:
            now = time.time()
            if self._summaries_cache and (now - self._summaries_ts) < max_age:
                return self._summaries_cache
            data = self._client.fetch_summaries()
            if data:
                self._summaries_cache = data
                self._summaries_ts = now
            return self._summaries_cache

    def market_snapshot(self, pairs: List[str]) -> List[dict]:
        """Harga/%change/volume untuk daftar pair (dipakai panel favorit)."""
        return _market_rows(self._get_summaries(), pairs, config.QUOTE_CURRENCY)

    def available_pairs(self) -> List[dict]:
        """Semua pair yang tersedia untuk dropdown tambah favorit."""
        return _available_pairs(self._get_summaries(), config.QUOTE_CURRENCY)

    def fomo_prices(self, pairs: List[str]) -> Dict[str, float]:
        """Harga terakhir (raw) untuk daftar pair — dipakai pelacakan FOMO-sim
        cadence cepat. Cache summaries lebih pendek (8s) agar harga cukup segar."""
        rows = _market_rows(self._get_summaries(max_age=8.0), pairs, config.QUOTE_CURRENCY)
        return {
            r["pair"]: r["last_raw"]
            for r in rows
            if r.get("available") and r.get("last_raw")
        }

    def fomo_market(self, pairs: List[str]) -> Dict[str, Dict[str, float]]:
        """Harga terakhir + volume 24j (raw) untuk daftar pair — dipakai
        `fomo_history.py` (riwayat/grafik pump) pada cadence cepat yang sama
        dengan `fomo_prices`."""
        rows = _market_rows(self._get_summaries(max_age=8.0), pairs, config.QUOTE_CURRENCY)
        return {
            r["pair"]: {"last": r["last_raw"], "vol_idr": r.get("vol_idr", 0.0)}
            for r in rows
            if r.get("available") and r.get("last_raw")
        }

    def analyze_one(self, pair_key: str) -> Optional[Signal]:
        """Analisa satu pair on-demand (dipakai command Telegram /scan)."""
        ptf = settings_store.get("primary_tf", config.PRIMARY_TF)
        ttf = settings_store.get("trend_tf", config.TREND_TF)
        return analyze_pair(self._client, pair_key, ptf, ttf)

    def top_movers(self, count: int = None) -> dict:
        """Gainer/loser 24 jam teratas untuk panel market movers."""
        n = int(count or config.TOP_MOVERS_COUNT)
        return _top_movers(self._get_summaries(), config.QUOTE_CURRENCY, n)

    def order_book(self, pair_key: str) -> dict:
        """Ringkasan likuiditas (spread & kedalaman) satu pair, on-demand."""
        pk = pair_key if pair_key.endswith("_" + config.QUOTE_CURRENCY) else (
            f"{pair_key}_{config.QUOTE_CURRENCY}"
        )
        try:
            depth = self._client.fetch_depth(pk)
        except Exception as exc:  # noqa: BLE001
            log.warning("Gagal ambil order book %s: %s", pk, exc)
            return {"available": False, "error": str(exc)}
        summ = _order_book_summary(depth, config.QUOTE_CURRENCY)
        summ["pair"] = pk
        summ["display"] = pair_display(pk, config.QUOTE_CURRENCY)
        return summ

    # ------------------------------------------------------------------ #
    # Scan
    # ------------------------------------------------------------------ #
    def _mark_prealerts(self, ranked: List[Signal]) -> None:
        """Perbarui riwayat skor & tandai watchlist yang skornya MENANJAK.

        Rentetan diputus untuk pair yang tidak muncul di scan ini — entah karena
        skornya jatuh di bawah WATCH_SCORE atau karena ia tier luas yang belum
        kebagian giliran. Keduanya berarti hal yang sama di sini: kita tidak
        punya pengamatan berturut-turut, jadi tidak ada rentetan untuk diklaim.
        """
        need = max(2, int(config.PREALERT_RISE_SCANS) + 1)

        seen = set()
        for sig in ranked:
            seen.add(sig.pair_key)
            hist = self._score_hist.setdefault(sig.pair_key, [])
            hist.append(int(sig.score))
            del hist[:-need]
        for pair in list(self._score_hist):
            if pair not in seen:
                del self._score_hist[pair]

        if not config.PREALERT_ENABLED or not settings_store.module_enabled("prealert"):
            return

        min_score = int(settings_store.get("prealert_score", config.PREALERT_SCORE))
        min_delta = int(settings_store.get("prealert_min_delta", config.PREALERT_MIN_DELTA))
        for sig in ranked:
            # Kanal lain sudah menangani sinyal-sinyal ini; pra-alert khusus
            # kandidat yang kalau tidak begini TIDAK akan dikirim sama sekali.
            if sig.level >= 1 or sig.is_fomo or sig.is_fomo_early or sig.is_accum:
                continue
            if sig.score < min_score:
                continue
            hist = self._score_hist.get(sig.pair_key, [])
            if len(hist) < need:
                continue
            window = hist[-need:]
            if not all(window[i] < window[i + 1] for i in range(len(window) - 1)):
                continue
            delta = window[-1] - window[0]
            if delta < min_delta:
                continue
            sig.is_prealert = True
            sig.prealert_delta = delta

    def _run_scan(
        self, pairs: List[str], track_scores: bool = False
    ) -> Tuple[List[Signal], int]:
        """Analisa daftar pair paralel, kirim alert (anti-spam per kanal), lalu
        kembalikan (sinyal terurut prioritas, jumlah terkirim).

        `track_scores` hanya True untuk scan penuh: riwayat skor pra-alert butuh
        pengamatan pada cadence yang tetap, dan scan favorit (cadence sendiri,
        beberapa pair saja) akan memalsukan rentetannya.
        """
        ptf = settings_store.get("primary_tf", config.PRIMARY_TF)
        ttf = settings_store.get("trend_tf", config.TREND_TF)
        signals: List[Signal] = []
        with ThreadPoolExecutor(max_workers=config.MAX_WORKERS) as pool:
            futures = {
                pool.submit(analyze_pair, self._client, pair, ptf, ttf): pair for pair in pairs
            }
            for fut in as_completed(futures):
                pair = futures[fut]
                try:
                    sig = fut.result()
                except Exception as exc:
                    log.warning("Future %s error: %s", pair, exc)
                    continue
                if sig is not None:
                    signals.append(sig)

        ranked = sorted(signals, key=lambda x: (x.level, x.score, x.confidence), reverse=True)

        if track_scores:
            self._mark_prealerts(ranked)

        sent = 0
        # Ambang likuiditas khusus FOMO, dibaca live dari settings (lihat
        # config.FOMO_MAX_SPREAD_PCT untuk alasan angkanya).
        fomo_max_spread = float(
            settings_store.get("fomo_max_spread_pct", config.FOMO_MAX_SPREAD_PCT)
        )
        # Segmen Alert: kirim-ke-Telegram independen per kanal (lihat _dispatch).
        alert_technical_enabled = bool(settings_store.get("alert_technical_enabled", True))
        alert_fomo_enabled = bool(settings_store.get("alert_fomo_enabled", True))
        alert_fomo_early_enabled = bool(settings_store.get("alert_fomo_early_enabled", True))
        alert_prealert_enabled = bool(settings_store.get("alert_prealert_enabled", True))
        fomo_min_depth = float(
            settings_store.get("fomo_min_depth_idr", config.FOMO_MIN_DEPTH_IDR)
        )
        # Seleksi KIRIM alert FOMO (lihat config.FOMO_GATE_LIQUIDITY). Menyaring
        # di sini dan bukan di `_detect_fomo`/universe: deteksi tetap penuh,
        # sehingga fomo_history & paper_trade tetap merekam pump yang dibungkam
        # dan efek kedua gate ini tetap bisa diukur, bukan cuma dirasakan.
        fomo_gate_liq = bool(
            settings_store.get("fomo_gate_liquidity", config.FOMO_GATE_LIQUIDITY)
        )
        fomo_core_only = bool(
            settings_store.get("fomo_alert_core_only", config.FOMO_ALERT_CORE_ONLY)
        )
        fomo_pmin = float(
            settings_store.get("fomo_alert_min_price", config.FOMO_ALERT_MIN_PRICE)
        )
        fomo_pmax = float(
            settings_store.get("fomo_alert_max_price", config.FOMO_ALERT_MAX_PRICE)
        )
        # Kirim level tinggi & score besar lebih dulu; watchlist (level 0) dilewati.
        for sig in ranked:
            logged = False   # cegah satu sinyal tercatat dua kali di alert_log
            # Kanal peringatan baru: cooldown dicek DULU, supaya sinyal yang
            # toh tidak akan dikirim tidak menghabiskan satu request depth.
            # Untuk FOMO urutannya sengaja tetap terbalik (depth diambil walau
            # cooldown menahan kirim): `fomo_blocked_by` hasil pengukuran itu
            # dibaca paper_trade untuk SETIAP pump, dan melewatinya akan membuat
            # pump yang sedang cooldown tercatat seolah lolos filter likuiditas
            # — persis jenis kebocoran ukur yang pernah terjadi sebelumnya.
            early_due = (
                sig.is_fomo_early
                and settings_store.module_enabled("fomo_early")
                and self._fomo_early_cache.should_send(sig.pair_key, "FOMO_EARLY")
                # Baru saja diperingatkan lewat kanal penuh -> jangan ulangi
                # dengan versi yang lebih lemah.
                and self._fomo_cache.should_send(sig.pair_key, "FOMO")
            )
            # Akumulasi: deteksi dan pengiriman digerbangi terpisah. `accum_due`
            # berarti "layak dicatat sekarang" (lolos cooldown), `accum_notify`
            # berarti "boleh mengganggu Telegram" — dan hanya yang kedua yang
            # ikut menentukan `about_to_send`, supaya kanal yang sedang senyap
            # tidak menghabiskan satu request depth untuk pesan yang toh tidak
            # dikirim (alasan yang sama dengan urutan cooldown-dulu di atas).
            accum_due = (
                sig.is_accum
                and settings_store.module_enabled("accumulation")
                and self._accum_cache.should_send(sig.pair_key, "ACCUM")
            )
            accum_notify = bool(
                settings_store.get("accum_notify", config.ACCUM_NOTIFY)
            )
            prealert_due = (
                sig.is_prealert
                and self._prealert_cache.should_send(sig.pair_key, sig.action)
            )
            about_to_send = (
                sig.level >= 1
                or sig.is_fomo
                or early_due
                or (accum_due and accum_notify)
                or prealert_due
            )
            tech_blocked = False   # alert TEKNIKAL ditahan gate likuiditas umum
            # Bisukan (mute) pair tertentu, mis. via command Telegram /mute.
            if about_to_send and settings_store.is_muted(sig.pair_key):
                log.info("Skip %s (di-mute).", sig.display)
                continue
            # Filter kedalaman order book — hanya untuk kandidat yang AKAN dikirim
            # (bukan semua pair discan). Volume 24 jam saja tidak menangkap coin
            # yang bukunya tipis/spread lebar (rawan slip & whipsaw lewat SL).
            # Gagal fetch/parse depth -> fail-open (tetap kirim), murni jaga-jaga
            # agar gangguan endpoint depth tidak mematikan semua alert.
            if about_to_send:
                try:
                    depth = _order_book_summary(
                        self._client.fetch_depth(sig.pair_key), config.QUOTE_CURRENCY
                    )
                except Exception as exc:  # noqa: BLE001
                    log.debug("Depth check %s gagal (%s), lanjut kirim.", sig.display, exc)
                    depth = {"available": False}
                if depth.get("available"):
                    # Simpan hasil ukur ke sinyal supaya ikut tercatat di alert_log
                    # (dipakai aturan "lantai SL": SL tidak boleh lebih sempit
                    # dari spread nyata, kalau tidak kita trading di dalam noise).
                    sig.spread_pct = float(depth["spread_pct"])
                    sig.depth_idr = float(depth["bid_depth_idr"] + depth["ask_depth_idr"])
                # `sig.fomo_blocked_by` = vonis LIKUIDITAS untuk keperluan TRADE
                # (dibaca paper_trade & riwayat alert), BUKAN lagi gate yang
                # menahan peringatan pump. Lihat blok FOMO di bawah.
                if depth.get("available") and (
                    depth["spread_pct"] > config.MAX_SPREAD_PCT
                    or (depth["bid_depth_idr"] + depth["ask_depth_idr"]) < config.MIN_ORDERBOOK_DEPTH_IDR
                ):
                    # Suffix "_umum" membedakan penolakan ambang umum (3%/20jt)
                    # dari ambang FOMO (1%/50jt) di bawah. Sebelumnya cabang ini
                    # `continue` sebelum sempat menulis alasan apa pun, sehingga
                    # penolakan tersimpan sebagai blocked_by kosong alias "lolos"
                    # — persis membatalkan guna paper_trade sebagai alat ukur.
                    tech_blocked = True
                    sig.fomo_blocked_by = (
                        "spread_umum"
                        if depth["spread_pct"] > config.MAX_SPREAD_PCT
                        else "depth_umum"
                    )
                    log.info(
                        "Skip alert teknikal %s (order book tipis: spread=%.2f%% depth=%s).",
                        sig.display, depth["spread_pct"],
                        format_idr(depth["bid_depth_idr"] + depth["ask_depth_idr"]),
                    )
                elif sig.is_fomo and depth.get("available"):
                    # Lapis kedua, KHUSUS FOMO & jauh lebih ketat: trade pump
                    # ditahan ~30 menit dengan trailing stop, jadi kemenangan
                    # tipikalnya +0,5%…+4% dan spread 2% (breakeven 2,6%) sudah
                    # di atas hampir seluruh distribusi itu.
                    dep = depth["bid_depth_idr"] + depth["ask_depth_idr"]
                    if depth["spread_pct"] > fomo_max_spread:
                        sig.fomo_blocked_by = "spread"
                    elif dep < fomo_min_depth:
                        sig.fomo_blocked_by = "depth"
                    if sig.fomo_blocked_by:
                        log.info(
                            "FOMO %s tidak layak ditradingkan (%s: spread=%.2f%% "
                            "[maks %.2f%%] depth=%s [min %s], breakeven %.2f%%) — "
                            "peringatan tetap dikirim.",
                            sig.display, sig.fomo_blocked_by, depth["spread_pct"],
                            fomo_max_spread, format_idr(dep), format_idr(fomo_min_depth),
                            costs.breakeven_pct(depth["spread_pct"]),
                        )
            # 1) Alert teknikal (level >= 1) — anti-spam per arah, cooldown normal.
            if sig.level >= 1 and not tech_blocked:
                if self._cache.should_send(sig.pair_key, sig.action):
                    if self._dispatch(alert_technical_enabled, format_alert(sig)):
                        self._cache.record(sig.pair_key, sig.action, sig.level, sig.price)
                        alert_log.record(sig, kind="teknikal")
                        logged = True
                        sent += 1
                        log.info(
                            "ALERT L%d %s %s score=%d conf=%d%%",
                            sig.level, sig.display, sig.action, sig.score, sig.confidence,
                        )
                else:
                    log.info("Skip %s %s (anti-spam cooldown).", sig.display, sig.action)

            # 2) Alert FOMO/pump — independen, cache & cooldown sendiri (lebih pendek).
            #
            # TIDAK digate likuiditas. Dulu digate, waktu FOMO masih dipakai
            # sebagai pemicu BELI: menahan alert yang breakeven-nya di atas
            # seluruh distribusi kemenangannya memang masuk akal. Sejak
            # FOMO_AS_SELL_SIGNAL pesannya berubah jadi PERINGATAN "jangan
            # dikejar", dan premis itu batal — tidak ada trade yang perlu
            # dilindungi. Yang tersisa justru inversi: efek pump paling besar di
            # koin tipis (-5,17pp tier RENDAH vs -2,11pp tier TINGGI), sehingga
            # gate itu membungkam peringatan persis di tempat ia paling
            # berharga, lalu meloloskannya setelah harga naik dan spread rapat.
            # Angka spread/breakeven-nya sekarang dibawa DI DALAM pesan.
            if sig.is_fomo:
                # Vonis likuiditas sudah dihitung di atas sebagai
                # `sig.fomo_blocked_by` (mencakup ambang umum *dan* ambang FOMO).
                # Dipakai lagi sebagai syarat kirim = perilaku 2-3 Ags. Cooldown
                # sengaja TIDAK dicatat saat tertahan: pump yang dibungkam belum
                # pernah diberitahukan, jadi mencatatnya akan ikut membungkam
                # alert sah berikutnya untuk pair yang sama.
                fomo_hold = ""
                if fomo_gate_liq and sig.fomo_blocked_by:
                    fomo_hold = sig.fomo_blocked_by
                elif fomo_core_only and pair_volume_24h(sig.pair_key) < config.MIN_QUOTE_VOLUME_24H:
                    fomo_hold = "tier_luas"
                elif fomo_pmin > 0 and sig.price < fomo_pmin:
                    # Tick size: di coin receh satu tick sudah belasan persen,
                    # jadi "+10%" tidak punya harga yang bisa mewakilinya.
                    fomo_hold = f"harga<{fomo_pmin:.0f}"
                elif fomo_pmax > 0 and sig.price >= fomo_pmax:
                    fomo_hold = f"harga>={fomo_pmax:.0f}"
                if fomo_hold:
                    log.info(
                        "Tahan alert FOMO %s (%s) — pump tetap dilacak "
                        "fomo_history/paper_trade, tidak dikirim ke Telegram.",
                        sig.display, fomo_hold,
                    )
                elif self._fomo_cache.should_send(sig.pair_key, "FOMO"):
                    if self._dispatch(alert_fomo_enabled, format_fomo_alert(sig)):
                        self._fomo_cache.record(sig.pair_key, "FOMO", 1, sig.price)
                        if not logged:
                            alert_log.record(sig, kind="fomo")
                            logged = True
                        sent += 1
                        log.info(
                            "FOMO %s +%.1f%% vol=%.1fx (rsi=%.0f)",
                            sig.display, sig.fomo_pct, sig.fomo_vol_mult, sig.rsi,
                        )
                else:
                    log.info("Skip FOMO %s (cooldown).", sig.display)

            # 3) Peringatan pump DINI (+3%/2×) — separuh jalan menuju ambang
            #    FOMO penuh. Kanal & cooldown sendiri; TIDAK menyalakan is_fomo,
            #    jadi tidak ada jalur uang/riwayat/backtest yang ikut berubah.
            if early_due:
                if self._dispatch(alert_fomo_early_enabled, format_fomo_alert(sig)):
                    self._fomo_early_cache.record(sig.pair_key, "FOMO_EARLY", 0, sig.price)
                    if not logged:
                        alert_log.record(sig, kind="fomo-early")
                        logged = True
                    sent += 1
                    log.info(
                        "FOMO EARLY %s +%.1f%% vol=%.1fx (rsi=%.0f)",
                        sig.display, sig.fomo_pct, sig.fomo_vol_mult, sig.rsi,
                    )

            # 4) Akumulasi: volume masuk, harga belum gerak (pra-pump).
            #    Mode senyap (default) tetap menempuh cooldown dan tetap menulis
            #    ke app.log — kalau tidak, `should_send` selamanya True dan tiap
            #    scan mencatat pair yang sama. Sengaja TIDAK menulis alert_log:
            #    file itu riwayat alert TERKIRIM (dasar win-rate & tabel History),
            #    dan mengisinya dengan yang tidak pernah dikirim akan menggeser
            #    angka-angka itu tanpa satu aturan pun berubah.
            if accum_due:
                if not accum_notify:
                    self._accum_cache.record(sig.pair_key, "ACCUM", 0, sig.price)
                    log.info(
                        "AKUMULASI (senyap) %s vol=%.1fx harga %+.1f%% (rsi=%.0f)",
                        sig.display, sig.accum_vol_mult, sig.accum_price_pct, sig.rsi,
                    )
                elif self._notifier.send(format_accum_alert(sig)):
                    self._accum_cache.record(sig.pair_key, "ACCUM", 0, sig.price)
                    if not logged:
                        alert_log.record(sig, kind="akumulasi")
                        logged = True
                    sent += 1
                    log.info(
                        "AKUMULASI %s vol=%.1fx harga %+.1f%% (rsi=%.0f)",
                        sig.display, sig.accum_vol_mult, sig.accum_price_pct, sig.rsi,
                    )

            # 5) Pra-alert: watchlist yang skornya menanjak beberapa scan.
            if prealert_due:
                if self._dispatch(alert_prealert_enabled, format_prealert(sig)):
                    self._prealert_cache.record(sig.pair_key, sig.action, 0, sig.price)
                    if not logged:
                        alert_log.record(sig, kind="pra-alert")
                        logged = True
                    sent += 1
                    log.info(
                        "PRA-ALERT %s %s score=%d (+%d) gate: %s",
                        sig.display, sig.action, sig.score, sig.prealert_delta,
                        "; ".join(sig.failed_gates[:2]) or "-",
                    )

        self._cache.purge_expired()
        self._fomo_cache.purge_expired()
        self._fomo_early_cache.purge_expired()
        self._accum_cache.purge_expired()
        self._prealert_cache.purge_expired()
        return ranked, sent

    def _evaluate_performance(self) -> None:
        """Evaluasi ulang hasil (TP/SL) semua alert yang masih open memakai harga
        terkini dari summaries (mencakup semua pair, bukan hanya yang discan)."""
        if not settings_store.module_enabled("performance"):
            return
        try:
            opens = alert_log.open_records()
            if not opens:
                return
            summ = self._get_summaries()
            tickers = summ.get("tickers", {}) if isinstance(summ, dict) else {}
            price_map: Dict[str, float] = {}
            for r in opens:
                t = tickers.get(r["pair"])
                if isinstance(t, dict):
                    try:
                        price_map[r["pair"]] = float(t.get("last"))
                    except (TypeError, ValueError):
                        pass
            performance.evaluate(price_map)
        except Exception as exc:  # noqa: BLE001 - jangan jatuhkan scan
            log.warning("Evaluasi performa gagal: %s", exc)

    def _evaluate_price_alerts(self) -> None:
        """Cek alert harga manual buatan user terhadap harga terkini (summaries)."""
        if not settings_store.module_enabled("price_alerts"):
            return
        try:
            items = settings_store.get_price_alerts()
            if not any(not i.get("triggered") for i in items):
                return
            summ = self._get_summaries()
            tickers = summ.get("tickers", {}) if isinstance(summ, dict) else {}
            price_map: Dict[str, float] = {}
            for it in items:
                t = tickers.get(it["pair"])
                if isinstance(t, dict):
                    try:
                        price_map[it["pair"]] = float(t.get("last"))
                    except (TypeError, ValueError):
                        pass
            price_alert.evaluate(price_map, self._notifier)
        except Exception as exc:  # noqa: BLE001
            log.warning("Evaluasi alert harga gagal: %s", exc)

    def scan_once(self) -> int:
        """Satu putaran scan penuh. Kembalikan jumlah alert terkirim."""
        pairs, info = self._select_scan_pairs()
        if not pairs:
            log.warning("Tidak ada pair untuk discan.")
            return 0
        info["scanned"] = len(pairs)
        self.last_scan_info = info

        start = time.time()
        ranked, sent = self._run_scan(pairs, track_scores=True)
        self.last_signals = ranked
        self.last_scan_ts = time.time()
        self._evaluate_performance()
        self._evaluate_price_alerts()
        try:
            alert_log.maybe_rotate()
        except Exception as exc:  # noqa: BLE001 - jangan jatuhkan scan
            log.warning("Rotasi alert log gagal: %s", exc)

        alerts = sum(1 for s in ranked if s.level >= 1)
        log.info(
            "Scan selesai: %d pair (inti %d + radar %d + gilir %d dari %d diawasi), "
            "%d sinyal (%d alert, %d watchlist), %d terkirim, %.1fs.",
            len(pairs),
            info.get("core", 0),
            info.get("promoted", 0),
            info.get("rotating", 0),
            info.get("universe", 0),
            len(ranked),
            alerts,
            len(ranked) - alerts,
            sent,
            time.time() - start,
        )
        return sent

    def scan_favorites(self, favorites: List[str]) -> int:
        """Scan cepat khusus coin favorit (cadence terpisah). Anti-spam sama
        dengan scan penuh (berbagi cache) sehingga tidak dobel kirim."""
        favs = [f for f in favorites if f]
        if not favs:
            self.last_fav_signals = []
            return 0

        start = time.time()
        ranked, sent = self._run_scan(favs)
        self.last_fav_signals = ranked
        self.last_fav_scan_ts = time.time()
        log.info(
            "Scan favorit: %d pair, %d sinyal, %d terkirim, %.1fs.",
            len(favs),
            len(ranked),
            sent,
            time.time() - start,
        )
        return sent
