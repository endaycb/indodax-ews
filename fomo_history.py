"""
fomo_history.py
================

Riwayat/grafik historis **setiap** event FOMO/pump yang terdeteksi — dibeli
ATAU TIDAK. Berbeda dari `fomo_sim.py` (yang cuma melacak posisi yang
"dibeli"), modul ini merekam harga + volume 24 jam tiap pair begitu FOMO
terdeteksi, lalu terus dilacak selama `FOMO_SCAN_KEEP_HOURS` jam berikutnya.

Tujuan: transparansi & riset — "apa yang terjadi pada harga setelah pump ini,
terlepas dari keputusan beli?" (entry/low/high/peak volume, dst.) Cocok dengan
temuan `backtest.py` bahwa FOMO adalah sinyal JUAL/hindari, bukan BUY.

Alur:
  1. `scanner._detect_fomo` menandai sinyal `is_fomo` → `engine` memanggil
     `start_scan()` untuk tiap pump baru (idempotent selagi masih "scanning").
  2. Selama status "scanning", `tick()` dipanggil pada cadence cepat (sama
     dengan `fomo_sim`) dengan harga + vol_idr terkini → update low/high/peak
     volume + simpan titik [ts, price, vol_idr].
  3. Setelah `FOMO_SCAN_KEEP_HOURS` jam berlalu sejak deteksi, event ditandai
     "done" (berhenti dilacak, tapi tetap tersimpan sampai dibersihkan).
     `take_out()` menutupnya lebih awal secara manual; `restore()` membatalkan
     take-out itu selagi jendela keep masih tersisa.

Semua **hanya pengamatan pasif** — tidak ada order, tidak terkait posisi
`fomo_sim`. State disimpan di JSON (`out/state/fomo_scan_history.json`), thread-safe.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import config
import settings_store
from utils import format_idr, get_logger

log = get_logger("fomo_history")

_LOCK = threading.RLock()
_PATH = config.FOMO_SCAN_FILE

_data: Dict[str, Any] = {"seq": 0, "scans": []}


# --------------------------------------------------------------------------- #
# Persistensi
# --------------------------------------------------------------------------- #
def _load() -> None:
    global _data
    if os.path.exists(_PATH):
        try:
            with open(_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict) and isinstance(saved.get("scans"), list):
                _data = {"seq": int(saved.get("seq", 0)), "scans": saved["scans"]}
                return
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    _data = {"seq": 0, "scans": []}


def _save_locked() -> None:
    scans = _data["scans"]
    if len(scans) > config.FOMO_SCAN_MAX:
        active = [s for s in scans if s.get("status") == "scanning"]
        done = [s for s in scans if s.get("status") != "scanning"]
        keep_done = done[-(config.FOMO_SCAN_MAX - len(active)):] if config.FOMO_SCAN_MAX > len(active) else []
        _data["scans"] = keep_done + active
    tmp = _PATH + ".tmp"
    try:
        # File ada di out/state/ — folder mungkin belum dibuat kalau modul ini
        # dipakai tanpa lewat setup_logging (mis. dari script/tooling).
        os.makedirs(os.path.dirname(os.path.abspath(_PATH)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _PATH)
    except OSError as exc:
        log.warning("Gagal simpan fomo_history: %s", exc)


_load()


def keep_hours() -> float:
    return float(settings_store.get("fomo_scan_keep_hours", config.FOMO_SCAN_KEEP_HOURS))


# --------------------------------------------------------------------------- #
# Operasi event scan
# --------------------------------------------------------------------------- #
def is_scanning(pair: str) -> bool:
    pair = str(pair).strip().lower()
    with _LOCK:
        return any(s["pair"] == pair and s["status"] == "scanning" for s in _data["scans"])


def entry_info(pair: str) -> Optional[Tuple[float, float]]:
    """`(harga, epoch)` saat pump pair ini PERTAMA terdeteksi, selagi "scanning".

    None bila pair belum/tidak ada di daftar — pemanggil memperlakukan harga
    sekarang sebagai entry. Dipakai `scanner.format_fomo_alert` supaya alert
    ulang atas pump yang sama menampilkan "sudah berlari berapa jauh sejak
    peringatan pertama, dan sejak kapan", bukan cuma harga terkini tanpa acuan.
    """
    pair = str(pair).strip().lower()
    with _LOCK:
        for s in _data["scans"]:
            if s["pair"] == pair and s["status"] == "scanning":
                try:
                    return float(s["entry"]), float(s["entry_ts"])
                except (TypeError, ValueError, KeyError):
                    return None
    return None


def entry_of(pair: str) -> Optional[float]:
    """Harga entry saja — lihat `entry_info()` untuk harga + waktunya."""
    info = entry_info(pair)
    return info[0] if info else None


def previous_event(pair: str) -> Optional[dict]:
    """Event pump TERAKHIR yang sudah selesai ("done") untuk pair ini — bukan
    event yang sedang "scanning" sekarang (itu acuan `entry_info()`).

    Dipakai `scanner.format_fomo_alert` untuk baris "Pump sebelumnya": konteks
    bagaimana pump terakhir pair ini berakhir (entry + perubahan akhir), supaya
    pembaca tahu pump di pair ini historisnya cenderung untung atau rugi. None
    bila belum ada riwayat pump lain untuk pair ini.
    """
    pair = str(pair).strip().lower()
    with _LOCK:
        candidates = [s for s in _data["scans"] if s["pair"] == pair and s["status"] != "scanning"]
        if not candidates:
            return None
        rec = max(candidates, key=lambda s: s["entry_ts"])
        return _row(dict(rec))


def scanning_pairs() -> List[str]:
    """Pair dengan event scan masih aktif (untuk polling harga oleh engine)."""
    with _LOCK:
        return sorted({s["pair"] for s in _data["scans"] if s["status"] == "scanning"})


def start_scan(
    pair: str,
    display: str,
    price: float,
    fomo_pct: float = 0.0,
    fomo_vol_mult: float = 0.0,
    vol_idr: float = 0.0,
) -> Optional[dict]:
    """Mulai lacak event pump baru (idempotent selagi pair tsb masih "scanning").
    None bila harga tak valid."""
    pair = str(pair).strip().lower()
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    with _LOCK:
        if is_scanning(pair):
            return None
        now = time.time()
        vol_idr = float(vol_idr or 0.0)
        _data["seq"] += 1
        rec = {
            "id": _data["seq"],
            "pair": pair,
            "display": display or pair.upper().replace("_", "/"),
            "entry": price,
            "entry_ts": now,
            "low": price,
            "low_ts": now,
            "high": price,
            "high_ts": now,
            "last": price,
            "last_ts": now,
            "start_vol_idr": vol_idr,
            "peak_vol_idr": vol_idr,
            "peak_vol_ts": now,
            "last_vol_idr": vol_idr,
            "fomo_pct": round(float(fomo_pct or 0.0), 2),
            "fomo_vol_mult": round(float(fomo_vol_mult or 0.0), 1),
            "status": "scanning",
            "keep_hours": keep_hours(),
            "keep_until_ts": now + keep_hours() * 3600.0,
            "ticks": [[round(now), price, vol_idr]],
        }
        _data["scans"].append(rec)
        _save_locked()
        log.info(
            "FOMO-HIST mulai lacak %s @ %s (pump +%.1f%%, vol %.1fx) selama %.1fj",
            rec["display"], format_idr(price), rec["fomo_pct"], rec["fomo_vol_mult"], rec["keep_hours"],
        )
        return dict(rec)


def tick(prices: Dict[str, float], vols: Optional[Dict[str, float]] = None) -> None:
    """Perbarui event yang masih "scanning" dengan harga+volume terbaru; tutup
    (status "done") event yang sudah melewati jendela `keep_hours`."""
    vols = vols or {}
    now = time.time()
    with _LOCK:
        changed = False
        for rec in _data["scans"]:
            if rec["status"] != "scanning":
                continue
            price = prices.get(rec["pair"])
            try:
                price = float(price) if price is not None else None
            except (TypeError, ValueError):
                price = None
            vol = vols.get(rec["pair"])
            try:
                vol = float(vol) if vol is not None else None
            except (TypeError, ValueError):
                vol = None

            if price and price > 0:
                changed = True
                rec["last"] = price
                rec["last_ts"] = now
                if price > rec.get("high", 0):
                    rec["high"] = price
                    rec["high_ts"] = now
                if price < rec.get("low", price):
                    rec["low"] = price
                    rec["low_ts"] = now
                if vol is not None:
                    rec["last_vol_idr"] = vol
                    if vol > rec.get("peak_vol_idr", 0):
                        rec["peak_vol_idr"] = vol
                        rec["peak_vol_ts"] = now
                ticks = rec.setdefault("ticks", [])
                ticks.append([round(now), price, vol if vol is not None else rec.get("last_vol_idr", 0.0)])
                if len(ticks) > config.FOMO_SCAN_MAX_TICKS:
                    del ticks[: len(ticks) - config.FOMO_SCAN_MAX_TICKS]

            if now >= rec.get("keep_until_ts", 0):
                rec["status"] = "done"
                changed = True
                log.info(
                    "FOMO-HIST selesai lacak %s: entry %s → low %s / high %s (peak vol %s)",
                    rec["display"], format_idr(rec["entry"]), format_idr(rec["low"]),
                    format_idr(rec["high"]), format_idr(rec["peak_vol_idr"]),
                )
        if changed:
            _save_locked()


def clear_done() -> int:
    """Hapus semua event yang sudah selesai dilacak ("done"). Kembalikan jumlah yang dihapus."""
    with _LOCK:
        before = len(_data["scans"])
        _data["scans"] = [s for s in _data["scans"] if s["status"] == "scanning"]
        removed = before - len(_data["scans"])
        if removed:
            _save_locked()
        return removed


def take_out(pair: Optional[str] = None, rec_id: Optional[int] = None) -> Optional[dict]:
    """Hentikan pelacakan satu event "scanning" lebih awal (manual, dari dashboard/bot).
    Dicari lewat `rec_id` (prioritas) atau `pair` (event scanning terbaru pair tsb).
    Kembalikan record yang ditarik, atau None bila tak ada event aktif yang cocok."""
    with _LOCK:
        target = None
        if rec_id is not None:
            for rec in _data["scans"]:
                if rec.get("id") == rec_id and rec["status"] == "scanning":
                    target = rec
                    break
        elif pair:
            pair = str(pair).strip().lower()
            for rec in _data["scans"]:
                if rec["pair"] == pair and rec["status"] == "scanning":
                    target = rec
                    break
        if not target:
            return None
        target["status"] = "done"
        target["taken_out"] = True
        target["last_ts"] = time.time()
        _save_locked()
        log.info(
            "FOMO-HIST take-out manual %s: entry %s -> last %s",
            target["display"], format_idr(target["entry"]), format_idr(target["last"]),
        )
        return dict(target)


def restore(rec_id: Optional[int] = None, pair: Optional[str] = None) -> Dict[str, Any]:
    """Batalkan `take_out`: kembalikan event ke status "scanning" sampai batas
    `keep_until_ts` semula (jendela TIDAK diperpanjang — pulihkan mengembalikan
    pelacakan, bukan memberi waktu tambahan).

    Hanya berlaku untuk event yang di-take-out **manual**; event yang selesai
    normal tidak dipulihkan karena jendelanya memang sudah habis. Kembalikan
    `{"ok": True, "record": ...}` atau `{"ok": False, "error": ...}`.
    """
    now = time.time()
    with _LOCK:
        target = None
        if rec_id is not None:
            for rec in _data["scans"]:
                if rec.get("id") == rec_id:
                    target = rec
                    break
        elif pair:
            p = str(pair).strip().lower()
            for rec in reversed(_data["scans"]):
                if rec["pair"] == p and rec.get("taken_out"):
                    target = rec
                    break
        if not target:
            return {"ok": False, "error": "event tidak ditemukan"}
        if target["status"] == "scanning":
            return {"ok": False, "error": "event masih dilacak"}
        if not target.get("taken_out"):
            return {"ok": False, "error": "event selesai normal, bukan take out manual"}
        if now >= float(target.get("keep_until_ts", 0)):
            return {"ok": False, "error": "jendela pelacakan sudah lewat — tak ada sisa waktu untuk dipulihkan"}
        # Dua record "scanning" untuk pair yang sama akan membuat `entry_of()`
        # ambigu (dipakai scanner untuk mengutip entry di alert pump), jadi
        # tolak kalau pump baru pair ini sudah dilacak.
        if any(s["pair"] == target["pair"] and s["status"] == "scanning" for s in _data["scans"]):
            return {"ok": False, "error": "pump baru pair ini sedang dilacak"}

        target["status"] = "scanning"
        target["taken_out"] = False
        target["restored_ts"] = now
        _save_locked()
        log.info(
            "FOMO-HIST pulihkan %s: lanjut lacak %.2fj lagi (entry %s, last %s)",
            target["display"], (float(target["keep_until_ts"]) - now) / 3600.0,
            format_idr(target["entry"]), format_idr(target["last"]),
        )
        return {"ok": True, "record": dict(target)}


# --------------------------------------------------------------------------- #
# Ringkasan untuk dashboard
# --------------------------------------------------------------------------- #
def _row(rec: dict) -> dict:
    entry = float(rec["entry"])
    low = float(rec.get("low") or entry)
    high = float(rec.get("high") or entry)
    last = float(rec.get("last") or entry)
    now = time.time()
    elapsed_h = (now - float(rec["entry_ts"])) / 3600.0
    keep_h = float(rec.get("keep_hours") or keep_hours())
    return {
        "id": rec["id"],
        "pair": rec["pair"],
        "display": rec["display"],
        "status": rec["status"],
        "entry": format_idr(entry),
        "entry_raw": entry,
        "entry_ts": rec["entry_ts"],
        "low": format_idr(low),
        "low_raw": low,
        "low_ts": rec.get("low_ts"),
        "low_pct": round((low - entry) / entry * 100.0, 2) if entry else 0.0,
        "high": format_idr(high),
        "high_raw": high,
        "high_ts": rec.get("high_ts"),
        "high_pct": round((high - entry) / entry * 100.0, 2) if entry else 0.0,
        "last": format_idr(last),
        "last_raw": last,
        "last_ts": rec.get("last_ts"),
        "change_pct": round((last - entry) / entry * 100.0, 2) if entry else 0.0,
        "drawdown_from_high_pct": round((high - last) / high * 100.0, 2) if high else 0.0,
        "start_vol_idr": rec.get("start_vol_idr", 0.0),
        "peak_vol_idr": rec.get("peak_vol_idr", 0.0),
        "peak_vol_ts": rec.get("peak_vol_ts"),
        "last_vol_idr": rec.get("last_vol_idr", 0.0),
        "fomo_pct": rec.get("fomo_pct", 0.0),
        "fomo_vol_mult": rec.get("fomo_vol_mult", 0.0),
        "keep_hours": keep_h,
        "elapsed_hours": round(elapsed_h, 2),
        "remaining_hours": round(max(0.0, keep_h - elapsed_h), 2),
        "taken_out": bool(rec.get("taken_out", False)),
        # Tombol "Pulihkan" hanya masuk akal selagi jendela keep masih tersisa;
        # tanpa sisa waktu, tick() akan langsung menutupnya lagi.
        "can_restore": bool(
            rec.get("taken_out", False)
            and rec["status"] != "scanning"
            and now < float(rec.get("keep_until_ts", 0))
        ),
        "restored": bool(rec.get("restored_ts")),
        "ticks": rec.get("ticks", []),
    }


def summary(limit: int = 60) -> dict:
    """Daftar event pump yang masih dilacak ("scanning") + yang sudah selesai ("done")."""
    with _LOCK:
        scans = [dict(s) for s in _data["scans"]]
    rows = [_row(s) for s in scans]
    scanning = [r for r in rows if r["status"] == "scanning"]
    done = [r for r in rows if r["status"] == "done"]
    scanning.sort(key=lambda r: r["entry_ts"], reverse=True)
    done.sort(key=lambda r: r["entry_ts"], reverse=True)
    return {
        "scanning": scanning,
        "done": done[:limit],
        "scanning_count": len(scanning),
        "done_count": len(done),
        "keep_hours": keep_hours(),
    }


def status_text(pair: Optional[str] = None, days: float = 7) -> str:
    """Ringkasan Daftar FOMO untuk command Telegram.
    Tanpa `pair`: semua event yang masih "scanning" (aktif) — dipakai oleh `/fomo`.
    Dengan `pair`: riwayat (aktif + selesai) pair tsb dalam `days` hari terakhir
    (default 7) — dipakai oleh `/fomohistory`."""
    if not settings_store.module_enabled("fomo_history"):
        return "📈 <b>Daftar FOMO</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."

    if pair:
        pair = str(pair).strip().lower()
        cutoff = time.time() - max(days, 0) * 86400
        # Filter per-pair langsung dari store mentah — TIDAK lewat summary(limit=200),
        # yang memotong "done" ke 200 event TERBARU LINTAS SEMUA PAIR sebelum difilter.
        # Saat market ramai pump, event lama pair ini bisa sudah terpotong duluan
        # meski masih di dalam jendela `days` yang diminta.
        with _LOCK:
            scans = [dict(s) for s in _data["scans"] if s["pair"] == pair]
        rows = [_row(s) for s in scans if s["entry_ts"] >= cutoff]
        if not rows:
            return f"📈 Belum ada riwayat pump untuk <b>{pair}</b> dalam {days:g} hari terakhir."
        rows.sort(key=lambda r: r["entry_ts"], reverse=True)
        lines = [f"📈 <b>Riwayat FOMO — {pair}</b> ({len(rows)} event, {days:g} hari terakhir)"]
        for r in rows[:10]:
            arrow = "🟢" if r["change_pct"] >= 0 else "🔴"
            sign = "+" if r["change_pct"] >= 0 else ""
            if r["status"] == "scanning":
                tag = "🔴 aktif"
            elif r["taken_out"]:
                tag = "✋ take out"
            else:
                tag = "✅ selesai"
            when = time.strftime("%d/%m %H:%M", time.localtime(r["entry_ts"]))
            lines.append(
                f"{arrow} {when} · entry {r['entry']} · low {r['low']} ({r['low_pct']}%) · "
                f"high {r['high']} (+{r['high_pct']}%) · {sign}{r['change_pct']}% · {tag}"
            )
        return "\n".join(lines)

    scanning = summary(limit=200)["scanning"]
    if not scanning:
        return "📈 <b>Daftar FOMO aktif</b>: tidak ada pump yang sedang dilacak saat ini."
    lines = [f"📈 <b>Daftar FOMO aktif</b> ({len(scanning)})"]
    for r in scanning:
        arrow = "🟢" if r["change_pct"] >= 0 else "🔴"
        sign = "+" if r["change_pct"] >= 0 else ""
        lines.append(
            f"{arrow} <b>{r['display']}</b> {sign}{r['change_pct']}% dari entry · "
            f"puncak +{r['high_pct']}% · sisa {r['remaining_hours']}j"
        )
    return "\n".join(lines)
