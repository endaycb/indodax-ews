"""
paper_trade.py
==============

**Paper-trading log FOMO** — catat SETIAP pump terdeteksi seolah-olah dibeli,
resolusikan dengan strategi exit yang sama persis dengan `fomo_sim`, tapi dengan
**biaya nyata** (fee + spread saat deteksi). Tidak pernah mengirim order, tidak
pernah mengirim alert, tidak pernah menyentuh uang.

Kenapa modul ini ada, padahal sudah ada dua modul FOMO lain
--------------------------------------------------------
Ketiganya menjawab pertanyaan berbeda dan tidak saling menggantikan:

| Modul | Merekam | Mengambil keputusan exit? | Bias |
|---|---|---|---|
| `fomo_sim` | pump yang **kamu pilih** beli | ya | **bias pilihan** — kamu beli yang kelihatan meyakinkan |
| `fomo_history` | **semua** pump (harga+volume) | tidak | tidak ada, tapi tidak menghasilkan P&L |
| `paper_trade` | **semua** pump | ya, + biaya | tidak ada, dan menghasilkan P&L |

Masalah yang dipecahkan: keputusan trading dengan uang sungguhan sedang diambil
dari **9 trade** (log 2-3 Ags 2026) — sampel yang terlalu kecil untuk memisahkan
sinyal dari kebetulan. Modul ini mengubah tiap pump terdeteksi jadi satu baris
data tanpa satu rupiah pun berisiko, jadi dalam 2-4 minggu sampelnya ratusan.
Yang dibutuhkan bukan tebakan yang lebih pintar, tapi **n yang lebih besar**.

Sengaja merekam yang ditolak sistem juga
----------------------------------------
Pump yang gagal gate spread FOMO (`config.FOMO_MAX_SPREAD_PCT`), yang harganya
di bawah `FOMO_SIM_MIN_PRICE`, atau yang di-mute — tetap dicatat, ditandai lewat
`blocked_by`. Kalau modul ini cuma merekam yang lolos filter, filter itu tidak
akan pernah bisa dievaluasi: kita tidak akan pernah tahu apakah yang dibuang
memang lebih buruk. `summary()` memisahkan keduanya supaya efek tiap filter bisa
dibaca sebagai selisih, bukan keyakinan.

State di `out/state/paper_trades.json` (dibatasi `PAPER_MAX` record, tanpa tick
harga supaya ribuan record tetap ringan — grafik per event sudah jadi tugas
`fomo_history`). Ekspor CSV lewat `export_csv()` untuk analisa di luar app.
"""

from __future__ import annotations

import csv
import json
import os
import statistics
import threading
import time
from typing import Any, Dict, List, Optional

import config
import costs
import fomo_sim
from utils import format_idr, get_logger

log = get_logger("paper_trade")

_LOCK = threading.RLock()
_PATH = config.PAPER_FILE

_data: Dict[str, Any] = {"seq": 0, "trades": []}

# Batas keras: kalau harga sebuah pair berhenti terkirim (pair dihapus dari
# summaries, app mati lalu hidup lagi), trade tidak boleh menggantung selamanya
# dan mencemari statistik "open". Dihitung dari time cap agar ikut menyesuaikan
# bila user memperpanjang max_hold.
_STALE_FACTOR = 4.0
_STALE_MIN_SEC = 2 * 3600.0


# --------------------------------------------------------------------------- #
# Persistensi
# --------------------------------------------------------------------------- #
def _load() -> None:
    global _data
    if os.path.exists(_PATH):
        try:
            with open(_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict) and isinstance(saved.get("trades"), list):
                _data = {"seq": int(saved.get("seq", 0)), "trades": saved["trades"]}
                return
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            log.warning("paper_trades.json rusak/tak terbaca — mulai dari kosong.")
    _data = {"seq": 0, "trades": []}


def _save_locked() -> None:
    trades = _data["trades"]
    if len(trades) > config.PAPER_MAX:
        # Buang yang paling lama, tapi JANGAN pernah membuang yang masih open.
        open_t = [t for t in trades if t.get("status") == "open"]
        closed = [t for t in trades if t.get("status") != "open"]
        keep = config.PAPER_MAX - len(open_t)
        _data["trades"] = (closed[-keep:] if keep > 0 else []) + open_t
    tmp = _PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_PATH)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, _PATH)
    except OSError as exc:
        log.warning("Gagal simpan paper_trades: %s", exc)


_load()


# --------------------------------------------------------------------------- #
# Klasifikasi (untuk potong-potong statistik nanti)
# --------------------------------------------------------------------------- #
def liquidity_tier(vol_idr: float) -> str:
    """Tier likuiditas mengikuti ambang yang sama dengan `config.FOMO_TIER_PROFILE`,
    supaya hasil paper trading bisa dibandingkan langsung dengan angka backtest."""
    try:
        v = float(vol_idr or 0.0)
    except (TypeError, ValueError):
        v = 0.0
    if v >= config.FOMO_VOL_TIER_HIGH:
        return "TINGGI"
    if v >= config.FOMO_VOL_TIER_MID:
        return "SEDANG"
    return "RENDAH"


def _spread_bucket(spread_pct: float) -> str:
    s = float(spread_pct or 0.0)
    if s < 0.3:
        return "<0,3%"
    if s < 0.7:
        return "0,3-0,7%"
    if s < 1.5:
        return "0,7-1,5%"
    return ">=1,5%"


def _pump_bucket(fomo_pct: float) -> str:
    p = float(fomo_pct or 0.0)
    if p < 6:
        return "<6%"
    if p < 8:
        return "6-8%"
    if p < 12:
        return "8-12%"
    return ">=12%"


# --------------------------------------------------------------------------- #
# Perekaman
# --------------------------------------------------------------------------- #
def is_open(pair: str) -> bool:
    pair = str(pair).strip().lower()
    with _LOCK:
        return any(t["pair"] == pair and t["status"] == "open" for t in _data["trades"])


def open_pairs() -> List[str]:
    with _LOCK:
        return sorted({t["pair"] for t in _data["trades"] if t["status"] == "open"})


def record(
    pair: str,
    display: str,
    price: float,
    *,
    spread_pct: Optional[float] = None,
    depth_idr: float = 0.0,
    vol_idr: float = 0.0,
    fomo_pct: float = 0.0,
    fomo_vol_mult: float = 0.0,
    rsi: float = 0.0,
    adx: float = 0.0,
    ext_atr: float = 0.0,
    score: int = 0,
    failed_gates: Optional[List[str]] = None,
    blocked_by: str = "",
) -> Optional[dict]:
    """Catat satu pump sebagai paper trade (idempotent per pair selama masih open).

    `blocked_by` = alasan sistem produksi **menolak** pump ini (mis. "spread",
    "mute", "min_price"); string kosong = lolos semua filter. Trade tetap
    dicatat apa pun isinya — justru itu yang membuat filternya bisa diukur.
    """
    if not config.PAPER_ENABLED:
        return None
    pair = str(pair).strip().lower()
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    with _LOCK:
        if is_open(pair):
            return None
        p = fomo_sim.params()
        modal = float(config.PAPER_MODAL)
        cost_known = spread_pct is not None
        sp = max(0.0, float(spread_pct or 0.0))
        now = time.time()
        _data["seq"] += 1
        t = {
            "id": _data["seq"],
            "pair": pair,
            "display": display or pair.upper().replace("_", "/"),
            "entry": price,
            "entry_ts": now,
            "modal": modal,
            "peak": price,
            "trough": price,
            "last": price,
            "last_ts": now,
            "status": "open",
            "exit": 0.0,
            "exit_ts": 0.0,
            "exit_reason": "",
            "pnl_pct": 0.0,          # kotor
            "pnl_net_pct": 0.0,      # setelah fee + spread
            "pnl_net": 0.0,          # IDR
            "hold_sec": 0.0,
            # --- konteks biaya ---
            "spread_pct": round(sp, 4),
            "cost_known": cost_known,
            "breakeven_pct": round(costs.breakeven_pct(sp), 4),
            "depth_idr": round(float(depth_idr or 0.0)),
            # --- konteks pump (untuk potong-potong statistik) ---
            "vol_idr": round(float(vol_idr or 0.0)),
            "tier": liquidity_tier(vol_idr),
            "fomo_pct": round(float(fomo_pct or 0.0), 2),
            "fomo_vol_mult": round(float(fomo_vol_mult or 0.0), 2),
            "rsi": round(float(rsi or 0.0), 2),
            "adx": round(float(adx or 0.0), 2),
            "ext_atr": round(float(ext_atr or 0.0), 3),
            "score": int(score or 0),
            "hour_wib": time.gmtime(now + 7 * 3600).tm_hour,
            "failed_gates": list(failed_gates or []),
            "blocked_by": str(blocked_by or ""),
            # --- snapshot parameter exit yang berlaku saat ini ---
            "trail_pct": p["trail_pct"],
            "arm_pct": p["arm_pct"],
            "hard_sl_pct": p["hard_sl_pct"],
            "tp_pct": p["tp_pct"],
            "max_hold_sec": p["max_hold_sec"],
        }
        _data["trades"].append(t)
        _save_locked()
        log.info(
            "PAPER catat %s @ %s · pump +%.1f%% · spread %s · BEP %.2f%%%s",
            t["display"], format_idr(price), t["fomo_pct"],
            f"{sp:.2f}%" if cost_known else "?",
            t["breakeven_pct"],
            f" · DIBLOKIR({t['blocked_by']})" if t["blocked_by"] else "",
        )
        return dict(t)


def _close_locked(t: dict, price: float, reason: str, now: float) -> None:
    t["status"] = "closed"
    t["exit"] = price
    t["exit_ts"] = now
    t["exit_reason"] = reason
    t["last"] = price
    t["last_ts"] = now
    t["hold_sec"] = round(now - float(t["entry_ts"]), 1)
    rt = costs.round_trip(t["modal"], t["entry"], price, t.get("spread_pct", 0.0))
    t["pnl_pct"] = round(rt["pnl_gross_pct"], 4)
    t["pnl_net_pct"] = round(rt["pnl_net_pct"], 4)
    t["pnl_net"] = round(rt["pnl_net"])


def tick(prices: Dict[str, float]) -> List[dict]:
    """Perbarui paper trade terbuka & resolusikan exit-nya.

    Memakai `fomo_sim.eval_exit` — strategi exit yang SAMA dengan simulator dan
    dengan `performance.py`. Kalau strategi exit diubah dari dashboard,
    paper trade ikut berubah dengan sendirinya; itu memang yang diinginkan
    (parameter yang berlaku saat entry dibekukan di record untuk jejak audit).

    Berbeda dari `fomo_sim.tick`, exit di sini **selalu** dieksekusi: tidak ada
    padanan `fomo_sim_auto_sell` karena paper trade tidak punya tombol jual
    manual — trade yang tidak pernah ditutup tidak menghasilkan data.
    """
    if not config.PAPER_ENABLED:
        return []
    now = time.time()
    closed: List[dict] = []
    with _LOCK:
        p = fomo_sim.params()
        stale_after = max(_STALE_MIN_SEC, _STALE_FACTOR * float(p["max_hold_sec"] or 0.0))
        changed = False
        for t in _data["trades"]:
            if t["status"] != "open":
                continue
            price = prices.get(t["pair"])
            try:
                price = float(price) if price is not None else None
            except (TypeError, ValueError):
                price = None
            if not price or price <= 0:
                # Tidak ada harga: cuma cek apakah sudah basi.
                if now - float(t["entry_ts"]) > stale_after:
                    changed = True
                    _close_locked(t, float(t["last"]), "stale", now)
                    closed.append(dict(t))
                continue
            changed = True
            t["last"] = price
            t["last_ts"] = now
            if price > t["peak"]:
                t["peak"] = price
            if price < t["trough"]:
                t["trough"] = price
            reason = fomo_sim.eval_exit(t["entry"], t["peak"], price, t["entry_ts"], now, p)
            if reason:
                _close_locked(t, price, reason, now)
                closed.append(dict(t))
        if changed:
            _save_locked()
    for t in closed:
        log.info(
            "PAPER tutup %s (%s) → kotor %+.2f%% · BERSIH %+.2f%% (%s)",
            t["display"], t["exit_reason"], t["pnl_pct"], t["pnl_net_pct"],
            format_idr(t["pnl_net"]),
        )
    return closed


def clear() -> int:
    """Hapus semua paper trade yang sudah tertutup. Kembalikan jumlah dihapus."""
    with _LOCK:
        before = len(_data["trades"])
        _data["trades"] = [t for t in _data["trades"] if t["status"] == "open"]
        removed = before - len(_data["trades"])
        if removed:
            _save_locked()
        return removed


def all_trades() -> List[dict]:
    with _LOCK:
        return [dict(t) for t in _data["trades"]]


# --------------------------------------------------------------------------- #
# Agregasi
# --------------------------------------------------------------------------- #
def _agg(rows: List[dict]) -> dict:
    """Statistik satu kelompok trade. Median dilaporkan berdampingan dengan
    rata-rata karena distribusi P&L pump berekor panjang — satu pump +40% bisa
    membuat rata-rata positif padahal 8 dari 10 trade merah."""
    n = len(rows)
    if not n:
        return {"n": 0, "gross_med": 0.0, "gross_avg": 0.0, "net_med": 0.0,
                "net_avg": 0.0, "wr_gross": 0.0, "wr_net": 0.0, "net_idr": 0,
                "best": 0.0, "worst": 0.0, "avg_hold_min": 0.0}
    g = [float(t["pnl_pct"]) for t in rows]
    nt = [float(t["pnl_net_pct"]) for t in rows]
    return {
        "n": n,
        "gross_med": round(statistics.median(g), 2),
        "gross_avg": round(statistics.fmean(g), 2),
        "net_med": round(statistics.median(nt), 2),
        "net_avg": round(statistics.fmean(nt), 2),
        "wr_gross": round(100.0 * sum(1 for x in g if x > 0) / n, 1),
        "wr_net": round(100.0 * sum(1 for x in nt if x > 0) / n, 1),
        "net_idr": round(sum(float(t["pnl_net"]) for t in rows)),
        "best": round(max(nt), 2),
        "worst": round(min(nt), 2),
        "avg_hold_min": round(statistics.fmean([float(t["hold_sec"]) for t in rows]) / 60.0, 1),
    }


def _group(rows: List[dict], keyfn) -> List[dict]:
    buckets: Dict[str, List[dict]] = {}
    for t in rows:
        buckets.setdefault(str(keyfn(t)), []).append(t)
    out = [dict(_agg(v), key=k) for k, v in buckets.items()]
    out.sort(key=lambda r: -r["n"])
    return out


def summary(limit_recent: int = 50) -> dict:
    """Ringkasan lengkap untuk dashboard / CLI.

    `overall` hanya mencakup trade yang **lolos semua filter produksi**
    (`blocked_by` kosong) — itulah populasi yang benar-benar akan kamu tradingkan.
    Yang diblokir dilaporkan terpisah di `blocked`, supaya pertanyaan "apakah
    filternya membuang trade bagus?" bisa dijawab dengan selisih dua angka
    ketimbang dengan pendapat.
    """
    rows = all_trades()
    closed = [t for t in rows if t["status"] == "closed" and t["exit_reason"] != "stale"]
    open_rows = [t for t in rows if t["status"] == "open"]
    passed = [t for t in closed if not t.get("blocked_by")]
    blocked = [t for t in closed if t.get("blocked_by")]

    recent = sorted(closed, key=lambda t: -float(t["exit_ts"] or 0))[:max(0, int(limit_recent))]
    first_ts = min((float(t["entry_ts"]) for t in rows), default=0.0)
    days = (time.time() - first_ts) / 86400.0 if first_ts else 0.0

    return {
        "overall": _agg(passed),
        "blocked": _agg(blocked),
        "all": _agg(closed),
        "by_tier": _group(passed, lambda t: t.get("tier", "?")),
        "by_spread": _group(passed, lambda t: _spread_bucket(t.get("spread_pct", 0.0))),
        "by_pump": _group(passed, lambda t: _pump_bucket(t.get("fomo_pct", 0.0))),
        "by_exit": _group(passed, lambda t: t.get("exit_reason", "?")),
        "by_hour": sorted(
            _group(passed, lambda t: f"{int(t.get('hour_wib', 0)):02d}"),
            key=lambda r: r["key"],
        ),
        "by_block_reason": _group(blocked, lambda t: t.get("blocked_by", "?")),
        "recent": recent,
        "open_count": len(open_rows),
        "open": sorted(open_rows, key=lambda t: -float(t["entry_ts"])),
        "closed_count": len(closed),
        "stale_count": sum(1 for t in rows if t.get("exit_reason") == "stale"),
        "cost_unknown_count": sum(1 for t in closed if not t.get("cost_known")),
        "days_running": round(days, 2),
        "per_day": round(len(closed) / days, 1) if days >= 0.5 else 0.0,
        "modal": config.PAPER_MODAL,
        "cost_model": costs.describe(),
        "enabled": bool(config.PAPER_ENABLED),
        "updated_ts": time.time(),
    }


# Di bawah ini sampel dianggap terlalu kecil untuk disimpulkan apa pun. Angkanya
# tetap ditampilkan — yang ditahan cuma kalimat kesimpulannya.
MIN_SAMPLE = 30


def report_text(html: bool = True) -> str:
    """Ringkasan teks (Telegram `/paper` atau CLI). `html=False` = plain text."""
    s = summary()
    b = (lambda x: f"<b>{x}</b>") if html else (lambda x: str(x))
    i = (lambda x: f"<i>{x}</i>") if html else (lambda x: str(x))
    o = s["overall"]
    lines = [
        f"📋 {b('Paper trading FOMO')} — tiap pump, biaya penuh, tanpa uang asli",
        f"{o['n']} trade selesai dalam {s['days_running']} hari "
        f"(~{s['per_day']}/hari) · {s['open_count']} berjalan",
    ]
    if not o["n"]:
        lines.append(i("Belum ada trade selesai. Biarkan sistem jalan beberapa hari."))
        return "\n".join(lines)

    net_med = b(f"{o['net_med']:+.2f}%")
    wr_net = b(f"{o['wr_net']}%")
    lines += [
        "",
        f"Kotor : median {o['gross_med']:+.2f}% · WR {o['wr_gross']}%",
        f"Bersih: median {net_med} · WR {wr_net}",
        f"Total bersih: {b(format_idr(o['net_idr']))} "
        f"(modal {format_idr(s['modal'])}/trade)",
        f"Terbaik {o['best']:+.2f}% · terburuk {o['worst']:+.2f}% · "
        f"hold rata-rata {o['avg_hold_min']} menit",
    ]
    if o["n"] < MIN_SAMPLE:
        lines.append(i(f"⚠️ n={o['n']} masih di bawah {MIN_SAMPLE} — belum layak disimpulkan."))

    if s["by_tier"]:
        lines.append("\n" + b("Per tier likuiditas:"))
        for r in s["by_tier"]:
            lines.append(f"• {r['key']}: n={r['n']} bersih {r['net_med']:+.2f}% · WR {r['wr_net']}%")
    if s["by_spread"]:
        lines.append("\n" + b("Per spread saat entry:"))
        for r in s["by_spread"]:
            lines.append(f"• {r['key']}: n={r['n']} bersih {r['net_med']:+.2f}% · WR {r['wr_net']}%")
    if s["blocked"]["n"]:
        bl = s["blocked"]
        lines.append(
            "\n" + b("Yang diblokir filter: ")
            + f"n={bl['n']} bersih {bl['net_med']:+.2f}% "
            + i(f"(vs {o['net_med']:+.2f}% yang lolos — selisih "
                f"{bl['net_med'] - o['net_med']:+.2f}pp)")
        )
    return "\n".join(lines)


def export_csv(path: str = "") -> str:
    """Tulis seluruh trade tertutup ke CSV untuk analisa di luar app.
    Kembalikan path file, atau string kosong bila gagal/kosong."""
    path = path or config.PAPER_CSV
    rows = [t for t in all_trades() if t["status"] == "closed"]
    if not rows:
        return ""
    cols = [
        "id", "pair", "display", "entry_ts", "exit_ts", "hold_sec", "entry", "exit",
        "peak", "trough", "exit_reason", "pnl_pct", "pnl_net_pct", "pnl_net",
        "spread_pct", "cost_known", "breakeven_pct", "depth_idr", "vol_idr", "tier",
        "fomo_pct", "fomo_vol_mult", "rsi", "adx", "ext_atr", "score", "hour_wib",
        "blocked_by", "trail_pct", "arm_pct", "hard_sl_pct", "tp_pct", "max_hold_sec",
    ]
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for t in sorted(rows, key=lambda x: float(x["entry_ts"])):
                w.writerow(t)
    except OSError as exc:
        log.warning("Ekspor CSV paper trade gagal: %s", exc)
        return ""
    return path


if __name__ == "__main__":  # pragma: no cover - alat CLI kecil
    print(report_text(html=False))
    out = export_csv()
    if out:
        print(f"\nCSV: {out}")
