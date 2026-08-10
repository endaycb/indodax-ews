"""
alert_log.py
============

Riwayat persistent semua alert yang TERKIRIM (JSON). Menjadi sumber data untuk
dua fitur sekaligus:

  * **Riwayat sinyal** — tabel alert lampau di dashboard + export CSV.
  * **Pelacakan performa** — tiap record menyimpan entry/SL/TP dan status
    hasilnya (open → tp1/tp2/tp3/sl/expired), dievaluasi ulang oleh
    `performance.py` memakai harga terkini.

Thread-safe. File dibatasi `ALERT_LOG_MAX` record terakhir agar tidak membengkak.
"""

from __future__ import annotations

import glob
import io
import csv
import json
import os
import tempfile
import threading
import time
from typing import Dict, List, Optional

import cloud_sync
import config
import fomo_sim
from utils import get_logger

log = get_logger("alert_log")

_LOCK = threading.RLock()
_data: List[dict] = []
_seq: int = 0
_loaded = False

# Status yang dianggap "menang" / "kalah" untuk statistik win-rate.
# trail_win/trail_loss = hasil evaluasi trailing-stop-dari-peak (record FOMO,
# lihat performance.py) — logika exit yang sama dengan fomo_sim.py.
WIN_STATUSES = ("tp1", "tp2", "tp3", "trail_win")
LOSS_STATUSES = ("sl", "trail_loss")

# Zona waktu pencatatan jam sinyal (WIB = UTC+7). Dipakai untuk analisa sesi:
# jam berapa sinyal cenderung gagal (likuiditas tipis dini hari).
_WIB_OFFSET_SEC = 7 * 3600


def _instrumentation(sig, entry: float, sl: float, tp1: float, ts: float) -> dict:
    """Snapshot kondisi pasar MENTAH saat sinyal lahir.

    Tanpa ini riwayat alert cuma menyimpan harga entry/SL/TP — cukup untuk tahu
    menang/kalah, tapi TIDAK cukup untuk tahu *kenapa*. Field di sini yang
    memungkinkan aturan diuji ulang atas riwayat (mis. "berapa winrate kalau
    entry dengan RSI >= 72 dibuang?") alih-alih ditebak.
    """
    price = float(getattr(sig, "price", entry) or entry)
    atr = float(getattr(sig, "atr_raw", 0.0) or 0.0)
    ema20 = float(getattr(sig, "ema_fast_raw", 0.0) or 0.0)
    vwap = float(getattr(sig, "vwap_raw", 0.0) or 0.0)
    sign = 1.0 if getattr(sig, "action", "BUY") == "BUY" else -1.0

    # Seberapa "telat" entry-nya: jarak harga ke EMA20 dalam satuan ATR, searah
    # aksi. Positif besar = mengejar harga yang sudah lari jauh.
    ext_atr = (sign * (price - ema20) / atr) if (atr > 0 and ema20 > 0) else 0.0
    vwap_dist = (sign * (price - vwap) / vwap * 100.0) if vwap > 0 else 0.0
    sl_dist = (abs(sl - entry) / entry * 100.0) if entry else 0.0
    tp1_dist = (abs(tp1 - entry) / entry * 100.0) if entry else 0.0

    return {
        "rsi": round(float(getattr(sig, "rsi", 0.0) or 0.0), 2),
        "adx": round(float(getattr(sig, "adx", 0.0) or 0.0), 2),
        "stoch_k": round(float(getattr(sig, "stoch_k_raw", 0.0) or 0.0), 2),
        "volume_pct": round(float(getattr(sig, "volume_pct", 0.0) or 0.0), 1),
        "fomo_pct": round(float(getattr(sig, "fomo_pct", 0.0) or 0.0), 2),
        "fomo_vol_mult": round(float(getattr(sig, "fomo_vol_mult", 0.0) or 0.0), 2),
        "ext_atr": round(ext_atr, 3),
        "vwap_dist_pct": round(vwap_dist, 3),
        "bb_width": round(float(getattr(sig, "bb_width_raw", 0.0) or 0.0), 6),
        "atr_raw": atr,
        "ema20_raw": ema20,
        "sl_dist_pct": round(sl_dist, 3),
        "tp1_dist_pct": round(tp1_dist, 3),
        "spread_pct": round(float(getattr(sig, "spread_pct", -1.0)), 3),
        "depth_idr": round(float(getattr(sig, "depth_idr", -1.0))),
        # Vonis likuiditas ("", "spread", "depth", "spread_umum", "depth_umum").
        # Peringatan FOMO kini dikirim walau pair-nya tidak layak ditradingkan,
        # jadi riwayat ini memuat dua populasi yang berbeda. Tanpa field ini
        # keduanya menyatu dan winrate FOMO jadi campuran "pump memang berbalik"
        # dengan "biaya masuknya mustahil" — dua sebab kalah yang beda obatnya.
        "fomo_blocked_by": str(getattr(sig, "fomo_blocked_by", "") or ""),
        "divergence": str(getattr(sig, "divergence", "") or ""),
        "failed_gates": list(getattr(sig, "failed_gates", []) or []),
        "tf": str(getattr(sig, "tf", "") or ""),
        "trend_tf": str(getattr(sig, "trend_tf", "") or ""),
        "hour_wib": time.gmtime(ts + _WIB_OFFSET_SEC).tm_hour,
    }


def _load() -> None:
    global _data, _seq, _loaded
    if _loaded:
        return
    _loaded = True
    # Tarik versi cloud terbaru sekali sebelum baca (multi-device).
    cloud_sync.pull(os.path.basename(config.ALERT_LOG_FILE), config.ALERT_LOG_FILE)
    if not os.path.exists(config.ALERT_LOG_FILE):
        return
    try:
        with open(config.ALERT_LOG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            _data = raw
            _seq = max((int(r.get("id", 0)) for r in _data), default=0)
            log.debug("Riwayat alert dimuat: %d record.", len(_data))
    except (json.JSONDecodeError, OSError, ValueError) as exc:
        log.warning("Gagal memuat riwayat alert (%s). Mulai kosong.", exc)
        _data = []


def _save_locked() -> None:
    try:
        # Batasi ke N record terakhir.
        if len(_data) > config.ALERT_LOG_MAX:
            del _data[: len(_data) - config.ALERT_LOG_MAX]
        dir_name = os.path.dirname(os.path.abspath(config.ALERT_LOG_FILE)) or "."
        os.makedirs(dir_name, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".alertlog_", dir=dir_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, config.ALERT_LOG_FILE)
    except OSError as exc:
        log.error("Gagal menyimpan riwayat alert: %s", exc)
        return
    # Sinkron ke Google Drive (debounced, no-op bila sync nonaktif).
    cloud_sync.push(os.path.basename(config.ALERT_LOG_FILE), config.ALERT_LOG_FILE)


def record(sig, kind: str = "teknikal") -> dict:
    """Catat satu alert terkirim (dipanggil setelah Telegram sukses).

    `sig` adalah objek Signal (scanner). Menyimpan harga entry/SL/TP mentah untuk
    evaluasi performa. Kembalikan record yang dibuat.

    `kind` = detektor yang membunyikannya ("teknikal" | "fomo" | "fomo-early" |
    "akumulasi" | "pra-alert"). Pertanyaannya berbeda dari `level` (seberapa
    kuat) maupun `is_fomo` (memicu jalur uang atau tidak), dan dipisah justru
    supaya kanal peringatan dini bisa diukur sendiri: tanpa ini semuanya
    melebur ke win-rate headline dan menggeser angka yang sudah dilacak
    berbulan-bulan tanpa ada yang berubah pada aturan lamanya. Record lama tidak
    punya field ini — `performance.py` menyimpulkannya dari `is_fomo`.
    """
    global _seq
    p = sig.plan
    is_fomo = bool(getattr(sig, "is_fomo", False))
    # FOMO cuma mendeteksi pump NAIK (long-only); kalau is_fomo tapi arahnya SELL
    # (jarang, score teknikal dominan bearish), tetap pakai evaluasi SL/TP biasa
    # karena strategi trailing fomo_sim.py mengasumsikan posisi long.
    use_trailing = is_fomo and sig.action == "BUY"
    now_ts = time.time()
    with _LOCK:
        _load()
        _seq += 1
        rec = {
            "id": _seq,
            "ts": now_ts,
            "pair": sig.pair_key,
            "display": sig.display,
            "action": sig.action,
            "level": int(sig.level),
            "score": int(sig.score),
            "is_fomo": is_fomo,
            "kind": str(kind or "teknikal"),
            "entry": float(p.entry),
            "sl": float(p.stop_loss),
            "tp1": float(p.tp1),
            "tp2": float(p.tp2),
            "tp3": float(p.tp3),
            "rr": float(p.risk_reward),
            # Pelacakan hasil:
            "status": "open",
            "outcome_ts": 0.0,
            "peak": float(sig.price),      # harga terbaik searah aksi
            "trough": float(sig.price),    # harga terburuk (adverse)
            "last_price": float(sig.price),
            "checked_ts": time.time(),
            # "fixed" = evaluasi TP1/2/3/SL biasa. "trailing" = evaluasi memakai
            # strategi exit trailing-stop-dari-peak yang sama dengan fomo_sim.py
            # (lihat performance.py) — dipakai untuk alert FOMO (BUY) agar tidak
            # pakai SL/TP ATR statis untuk entry pasca-pump.
            "exit_style": "trailing" if use_trailing else "fixed",
            "trail_reason": "",
        }
        rec.update(_instrumentation(sig, float(p.entry), float(p.stop_loss), float(p.tp1), now_ts))
        if use_trailing:
            tp = fomo_sim.params()
            rec.update(
                {
                    "trail_pct": tp["trail_pct"],
                    "arm_pct": tp["arm_pct"],
                    "hard_sl_pct": tp["hard_sl_pct"],
                    "tp_pct": tp["tp_pct"],
                    "max_hold_sec": tp["max_hold_sec"],
                }
            )
        _data.append(rec)
        _save_locked()
        return dict(rec)


def open_records() -> List[dict]:
    """Record yang masih 'open' (perlu dievaluasi)."""
    with _LOCK:
        _load()
        return [r for r in _data if r.get("status") == "open"]


def apply_updates(updates: Dict[int, dict]) -> None:
    """Terapkan perubahan hasil evaluasi (id -> field yang diubah) lalu simpan."""
    if not updates:
        return
    with _LOCK:
        _load()
        changed = False
        for r in _data:
            u = updates.get(int(r.get("id", 0)))
            if u:
                r.update(u)
                changed = True
        if changed:
            _save_locked()


def all_records() -> List[dict]:
    with _LOCK:
        _load()
        return [dict(r) for r in _data]


def all_records_full() -> List[dict]:
    """Seluruh record historis: file aktif + semua arsip harian digabung.

    Rotasi harian (`_rotate_daily_locked`) memindahkan record yang sudah
    resolve ke `<nama>_<yyyyMMdd>.json` dan hanya menyisakan posisi 'open'
    di file aktif — statistik yang butuh histori PENUH (win-rate,
    compounding P&L per-coin) harus pakai fungsi ini, bukan `all_records()`,
    supaya tidak "reset" tiap kali tanggal berganti.
    """
    with _LOCK:
        _load()
        pattern = os.path.join(_base_dir(), f"{_base_name()}_" + "[0-9]" * 8 + ".json")
        merged: Dict[int, dict] = {}
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
                log.warning("Gagal baca arsip %s: %s", path, exc)
                continue
            if isinstance(raw, list):
                for r in raw:
                    merged[int(r.get("id", 0))] = r
        for r in _data:
            merged[int(r.get("id", 0))] = r
        return sorted(merged.values(), key=lambda r: float(r.get("ts") or 0))


def recent(limit: int = 100) -> List[dict]:
    """Record terbaru dulu (untuk tabel dashboard)."""
    with _LOCK:
        _load()
        return [dict(r) for r in reversed(_data[-limit:])]


def to_csv() -> str:
    """Serialisasi seluruh riwayat ke CSV string."""
    cols = [
        "id", "ts", "pair", "display", "action", "level", "score", "is_fomo", "kind",
        "entry", "sl", "tp1", "tp2", "tp3", "rr", "status", "outcome_ts",
        "peak", "trough", "last_price",
        # instrumentasi (lihat _instrumentation) — dipakai analisa/backtest
        "rsi", "adx", "stoch_k", "volume_pct", "fomo_pct", "fomo_vol_mult",
        "ext_atr", "vwap_dist_pct", "sl_dist_pct", "tp1_dist_pct",
        "spread_pct", "depth_idr", "divergence", "hour_wib", "tf",
    ]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    with _LOCK:
        _load()
        for r in _data:
            w.writerow(r)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Rotasi harian (arsip yyyyMMdd) + checkpoint per jam
# --------------------------------------------------------------------------- #
# File aktif (`config.ALERT_LOG_FILE`) tetap dipakai TERUS sebagai "database"
# yang dibaca dashboard/performance.py — tidak pernah dikosongkan begitu saja,
# supaya posisi yang masih 'open' saat pergantian hari tidak kehilangan
# pelacakan. Yang dipindah ke arsip harian hanyalah snapshot penuh SEBELUM
# rotasi; record yang masih open dibawa lanjut ke file aktif.
_last_rotate_day: str = ""
_last_checkpoint_hour: str = ""


def _base_name() -> str:
    return os.path.splitext(os.path.basename(config.ALERT_LOG_FILE))[0]


def _base_dir() -> str:
    return os.path.dirname(os.path.abspath(config.ALERT_LOG_FILE)) or "."


def _archive_path_for(day_str: str) -> str:
    return os.path.join(_base_dir(), f"{_base_name()}_{day_str}.json")


def _write_json_atomic(path: str, payload) -> bool:
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        log.warning("Gagal tulis %s: %s", path, exc)
        return False


def _rotate_daily_locked(prev_day: str) -> None:
    """Arsipkan seluruh isi file aktif ke `<nama>_<yyyyMMdd>.json` (hari yang
    baru berakhir), lalu sisakan hanya record 'open' di file aktif (yang lain
    sudah permanen di arsip, tidak perlu dobel disimpan)."""
    if not _data:
        return
    archive_path = _archive_path_for(prev_day)
    if not _write_json_atomic(archive_path, _data):
        return  # gagal arsip -> jangan buang data dari file aktif
    kept = [r for r in _data if r.get("status") == "open"]
    archived_n = len(_data) - len(kept)
    _data[:] = kept
    _save_locked()
    log.info(
        "Alert log dirotasi (hari %s): %d record diarsip ke %s, %d posisi open dilanjutkan.",
        prev_day, archived_n, archive_path, len(kept),
    )
    # TIDAK di-push ke cloud: file baru tiap hari (nama beda tiap kali) selalu
    # gagal lewat service account di Drive biasa (service account tidak punya
    # storage quota sendiri untuk files.create; hanya files.update yang jalan
    # atas file yang SUDAH ada). Arsip harian murni lokal.


def _checkpoint_locked() -> None:
    """Salinan penuh per jam (`<nama>_hourly_backup.json`, ditimpa tiap jam) —
    lapisan cadangan tambahan di luar auto-save yang sudah terjadi tiap record.
    Murni lokal (lihat catatan di `_rotate_daily_locked` soal kenapa tidak di-push
    ke cloud_sync)."""
    path = os.path.join(_base_dir(), f"{_base_name()}_hourly_backup.json")
    _write_json_atomic(path, _data)


def maybe_rotate() -> None:
    """Panggil tiap siklus scan. Arsipkan file aktif ke `<nama>_yyyyMMdd.json`
    saat tanggal (lokal) berganti, dan simpan checkpoint per jam. Murah bila
    tidak ada perubahan hari/jam (cuma bandingkan string)."""
    global _last_rotate_day, _last_checkpoint_hour
    now = time.localtime()
    today = time.strftime("%Y%m%d", now)
    hour_key = time.strftime("%Y%m%d%H", now)

    with _LOCK:
        _load()
        if not _last_rotate_day:
            # Baru start proses: anggap "hari ini" sudah tercatat, jangan
            # langsung arsip (arsip cuma dipicu oleh pergantian hari SAAT proses
            # berjalan terus, bukan tiap kali aplikasi di-restart).
            _last_rotate_day = today
        elif _last_rotate_day != today:
            _rotate_daily_locked(_last_rotate_day)
            _last_rotate_day = today

        if _last_checkpoint_hour != hour_key:
            _checkpoint_locked()
            _last_checkpoint_hour = hour_key
