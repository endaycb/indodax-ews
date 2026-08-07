"""
daily_summary.py
================

Rekap **harian per coin** + riwayat tick **per jam**, satu file per coin:
`out/daily/<SYMBOL>.jsonl` — satu baris JSON = satu hari yang sudah SELESAI.

Kenapa dari candle, bukan dari sampling scan
--------------------------------------------
Seri per jam di sini dibangun dari candle 1 jam `history_v2` yang **sudah**
di-fetch tiap scan sebagai `TREND_TF` (nol request tambahan). Konsekuensinya
seri ini **backfillable**: kalau app mati 3 hari, scan berikutnya mengisi
lubangnya sendiri secara deterministik (`CANDLE_LOOKBACK`=320 bar 1 jam ≈ 13
hari jangkauan mundur).

Ini pembeda penting dari `fomo_history.py`: di sana tiap tick adalah pengamatan
live yang tidak bisa diulang, jadi file-nya satu-satunya sumber kebenaran.
Di sini file cuma **cache** dari sesuatu yang bisa dibangun ulang. Hapus
`out/daily/` dan dalam beberapa scan isinya kembali sendiri.

Kalau seri ini disampling dari hasil scan live, kualitasnya = uptime bot:
laptop tidur 5 jam → 5 titik hilang, dan baseline melenceng **diam-diam**.

Bentuk file
-----------
Append-only JSONL. Yang ditulis **hanya hari yang sudah lewat** (immutable),
jadi tidak pernah ada rewrite baris — aman terhadap crash di tengah tulis.
Hari yang sedang berjalan sengaja TIDAK disimpan: selalu bisa dihitung ulang
dari candle live, jadi tidak ada state parsial yang perlu dijaga.

Satu baris:
    {"day":"2026-08-01","pair":"btc_idr","ts":<epoch awal hari WIB>,
     "open":..,"high":..,"low":..,"close":..,"chg_pct":..,"range_pct":..,
     "vol_idr":..,"n":24,
     "hours":[[jam_wib, open, high, low, close, vol_idr], ...]}

Batas hari memakai **WIB** (`DAILY_UTC_OFFSET_MIN`), sama dengan `alert_log`.

Layer: sejajar `fomo_history.py` — hanya bergantung pada `config`/`utils`.
**Tidak** melakukan HTTP sendiri: data candle disuapkan oleh `scanner`. Kalau
modul ini memanggil `IndodaxClient` sendiri, `daily_summary → scanner` akan
membentuk import cycle dengan `scanner → daily_summary`.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import config
from utils import get_logger

log = get_logger("daily_summary")

_LOCK = threading.RLock()

# Cache in-memory per simbol: {"SYMBOL": [record_hari, ...]} urut menaik per hari.
# Dimuat lazily saat pertama diakses, lalu dijaga sinkron dengan file.
_cache: Dict[str, List[dict]] = {}

_OFFSET_SEC = config.DAILY_UTC_OFFSET_MIN * 60


# --------------------------------------------------------------------------- #
# Helper waktu (semua batas hari memakai WIB)
# --------------------------------------------------------------------------- #
def _day_str(ts: float) -> str:
    """Tanggal WIB (yyyy-mm-dd) untuk epoch UTC `ts`."""
    return time.strftime("%Y-%m-%d", time.gmtime(float(ts) + _OFFSET_SEC))


def _hour_wib(ts: float) -> int:
    return time.gmtime(float(ts) + _OFFSET_SEC).tm_hour


def _day_start_ts(day: str) -> int:
    """Epoch UTC awal hari WIB `day`."""
    t = time.strptime(day, "%Y-%m-%d")
    # calendar.timegm tanpa import tambahan: hitung lewat struct UTC lalu geser.
    from calendar import timegm

    return int(timegm(t)) - _OFFSET_SEC


def today_str() -> str:
    return _day_str(time.time())


# --------------------------------------------------------------------------- #
# Persistensi (append-only JSONL, satu file per coin)
# --------------------------------------------------------------------------- #
def _symbol_of(pair_key: str) -> str:
    """`btc_idr` -> `BTC`. Dipakai sebagai nama file."""
    base = str(pair_key).strip().lower().split("_")[0]
    # Jaga-jaga: buang karakter yang tidak valid untuk nama file.
    return "".join(c for c in base.upper() if c.isalnum()) or "UNKNOWN"


def _path_for(symbol: str) -> str:
    return os.path.join(config.DAILY_DIR, f"{symbol}.jsonl")


def _load(symbol: str) -> List[dict]:
    """Baca file coin (lazily, sekali per proses). Baris rusak dilewati."""
    if symbol in _cache:
        return _cache[symbol]
    rows: List[dict] = []
    path = _path_for(symbol)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        # Satu baris rusak tidak boleh membuang seluruh riwayat —
                        # justru alasan utama pakai JSONL, bukan satu blob JSON.
                        log.debug("Baris %d rusak di %s, dilewati.", i, path)
                        continue
                    if isinstance(rec, dict) and rec.get("day"):
                        rows.append(rec)
        except OSError as exc:
            log.warning("Gagal baca %s: %s", path, exc)
    rows.sort(key=lambda r: str(r.get("day")))
    _cache[symbol] = rows
    return rows


def _append(symbol: str, records: List[dict]) -> bool:
    """Tambahkan baris ke file coin. True bila sukses."""
    if not records:
        return True
    path = _path_for(symbol)
    try:
        os.makedirs(config.DAILY_DIR, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        return True
    except OSError as exc:
        log.warning("Gagal tulis %s: %s", path, exc)
        return False


def _prune(symbol: str) -> None:
    """Buang hari yang lebih tua dari `DAILY_KEEP_DAYS` — satu-satunya operasi
    yang butuh rewrite, jadi dilakukan jarang (hanya saat sudah kelewat batas)."""
    rows = _cache.get(symbol) or []
    keep = int(config.DAILY_KEEP_DAYS)
    if keep <= 0 or len(rows) <= keep:
        return
    trimmed = rows[-keep:]
    path = _path_for(symbol)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            for rec in trimmed:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, path)
        _cache[symbol] = trimmed
        log.debug("Pangkas %s: %d -> %d hari.", symbol, len(rows), len(trimmed))
    except OSError as exc:
        log.warning("Gagal pangkas %s: %s", path, exc)


# --------------------------------------------------------------------------- #
# Ingest — dipanggil scanner dengan candle 1 jam
# --------------------------------------------------------------------------- #
def _rollup(day: str, pair_key: str, bars: List[Tuple[int, float, float, float, float, float]]) -> Optional[dict]:
    """Ringkas bar-bar satu hari jadi satu record. `bars` urut menaik per waktu."""
    if not bars:
        return None
    hours: List[list] = []
    total_vol_idr = 0.0
    hi = float("-inf")
    lo = float("inf")
    for ts, o, h, l, c, vol_base in bars:
        # Volume Indodax dalam satuan coin; konversi ke IDR pakai close bar itu
        # supaya sebanding antar coin (dan sebanding dengan angka volume 24 jam
        # yang dipakai filter/alert di tempat lain).
        vol_idr = float(vol_base) * float(c)
        total_vol_idr += vol_idr
        hi = max(hi, float(h))
        lo = min(lo, float(l))
        hours.append([_hour_wib(ts), round(float(o), 8), round(float(h), 8),
                      round(float(l), 8), round(float(c), 8), round(vol_idr, 2)])
    op = float(bars[0][1])
    cl = float(bars[-1][4])
    return {
        "day": day,
        "pair": str(pair_key).lower(),
        "ts": _day_start_ts(day),
        "open": round(op, 8),
        "high": round(hi, 8),
        "low": round(lo, 8),
        "close": round(cl, 8),
        "chg_pct": round((cl - op) / op * 100.0, 3) if op > 0 else 0.0,
        "range_pct": round((hi - lo) / op * 100.0, 3) if op > 0 else 0.0,
        "vol_idr": round(total_vol_idr, 2),
        "n": len(hours),
        "hours": hours,
    }


def ingest(pair_key: str, df_1h) -> int:
    """Serap candle 1 jam satu pair; simpan hari-hari SELESAI yang belum ada.

    `df_1h` DataFrame kolom time/open/high/low/close/volume (lihat
    `IndodaxClient._parse_history`). Idempoten: hari yang sudah tersimpan
    dilewati, jadi aman dipanggil tiap scan. Kembalikan jumlah hari baru.

    Di sinilah backfill terjadi — tidak ada jalur khusus untuk itu. Karena tiap
    scan membawa ~320 bar (≈13 hari), hari yang terlewat saat app mati otomatis
    ikut terserap pada scan berikutnya.
    """
    if not config.DAILY_ENABLED or df_1h is None:
        return 0
    try:
        if df_1h.empty:
            return 0
    except AttributeError:
        return 0

    symbol = _symbol_of(pair_key)
    hari_ini = today_str()

    # Kelompokkan bar per hari WIB. Hari BERJALAN dibuang: belum immutable.
    per_day: Dict[str, List[Tuple[int, float, float, float, float, float]]] = {}
    try:
        for row in df_1h.itertuples(index=False):
            ts = int(row.time)
            day = _day_str(ts)
            if day >= hari_ini:
                continue
            per_day.setdefault(day, []).append(
                (ts, float(row.open), float(row.high), float(row.low),
                 float(row.close), float(row.volume or 0.0))
            )
    except (AttributeError, TypeError, ValueError) as exc:
        log.debug("%s: candle 1j tidak bisa diserap (%s).", pair_key, exc)
        return 0

    if not per_day:
        return 0

    with _LOCK:
        rows = _load(symbol)
        sudah = {str(r.get("day")) for r in rows}
        baru: List[dict] = []
        for day in sorted(per_day):
            if day in sudah:
                continue
            bars = sorted(per_day[day], key=lambda b: b[0])
            rec = _rollup(day, pair_key, bars)
            if rec is not None:
                baru.append(rec)
        if not baru:
            return 0
        if not _append(symbol, baru):
            return 0
        rows.extend(baru)
        rows.sort(key=lambda r: str(r.get("day")))
        _prune(symbol)
        log.debug("%s: %d hari baru tersimpan (total %d).", symbol, len(baru), len(_cache[symbol]))
        return len(baru)


# --------------------------------------------------------------------------- #
# Baseline — statistik per coin untuk dipakai alert
# --------------------------------------------------------------------------- #
def _median(xs: List[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def _pct(xs: List[float], q: float) -> float:
    """Persentil sederhana (nearest-rank). `q` dalam 0..1."""
    if not xs:
        return 0.0
    s = sorted(xs)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def days(pair_key: str, limit: Optional[int] = None) -> List[dict]:
    """Record harian tersimpan (lama → baru). `limit` = N hari terakhir."""
    with _LOCK:
        rows = list(_load(_symbol_of(pair_key)))
    return rows[-limit:] if limit else rows


def baseline(pair_key: str, lookback_days: int = 30) -> Optional[dict]:
    """Statistik khas coin ini dari `lookback_days` hari terakhir.

    None bila data belum cukup (`DAILY_MIN_DAYS`) — lebih baik alert tanpa
    konteks daripada alert dengan persentil dari sampel 2 hari.

    Kunci yang berguna untuk kalibrasi per coin:
      vol_idr_median    — volume harian khas (pembanding "vol hari ini Nx")
      range_pct_median  — volatilitas harian khas (high-low relatif open)
      chg_abs_p95       — |perubahan harian| ekstrem
      hour_move_p95     — |perubahan per jam| ekstrem; inilah angka yang bikin
                          "naik 6%" punya arti berbeda di BTC vs altcoin tipis
      hour_vol_idr_median — volume per jam khas
    """
    rows = days(pair_key, lookback_days)
    # Buang hari yang jamnya tidak lengkap (batas lookback / coin tipis) —
    # totalnya understated dan akan menarik median volume ke bawah.
    rows = [r for r in rows if int(r.get("n") or 0) >= int(config.DAILY_MIN_HOURS)]
    if len(rows) < int(config.DAILY_MIN_DAYS):
        return None

    vol_harian = [float(r.get("vol_idr") or 0.0) for r in rows]
    range_harian = [float(r.get("range_pct") or 0.0) for r in rows]
    chg_abs = [abs(float(r.get("chg_pct") or 0.0)) for r in rows]

    gerak_jam: List[float] = []
    vol_jam: List[float] = []
    for r in rows:
        for h in r.get("hours") or []:
            try:
                o, c, v = float(h[1]), float(h[4]), float(h[5])
            except (IndexError, TypeError, ValueError):
                continue
            if o > 0:
                gerak_jam.append(abs((c - o) / o * 100.0))
            vol_jam.append(v)

    return {
        "pair": str(pair_key).lower(),
        "symbol": _symbol_of(pair_key),
        "days": len(rows),
        "from_day": rows[0].get("day"),
        "to_day": rows[-1].get("day"),
        "vol_idr_median": _median(vol_harian),
        "range_pct_median": _median(range_harian),
        "chg_abs_p95": _pct(chg_abs, 0.95),
        "hour_move_median": _median(gerak_jam),
        "hour_move_p95": _pct(gerak_jam, 0.95),
        "hour_vol_idr_median": _median(vol_jam),
        "last_close": float(rows[-1].get("close") or 0.0),
    }


def coverage() -> dict:
    """Ringkasan apa saja yang sudah tersimpan (untuk dashboard/diagnostik)."""
    out: Dict[str, Any] = {"dir": config.DAILY_DIR, "coins": [], "enabled": config.DAILY_ENABLED}
    try:
        names = sorted(
            f[:-6] for f in os.listdir(config.DAILY_DIR) if f.endswith(".jsonl")
        )
    except OSError:
        names = []
    total = 0
    for symbol in names:
        with _LOCK:
            rows = _load(symbol)
        if not rows:
            continue
        total += len(rows)
        out["coins"].append({
            "symbol": symbol,
            "days": len(rows),
            "from_day": rows[0].get("day"),
            "to_day": rows[-1].get("day"),
        })
    out["total_coins"] = len(out["coins"])
    out["total_days"] = total
    out["keep_days"] = int(config.DAILY_KEEP_DAYS)
    out["min_days"] = int(config.DAILY_MIN_DAYS)
    return out
