"""
performance.py
==============

Evaluasi hasil tiap alert (dari `alert_log`) memakai harga terkini, lalu hitung
statistik **win-rate**. Definisi menang/kalah sederhana & jujur:

  * Untuk BUY: harga menyentuh **TP1** duluan → menang; menyentuh **SL** duluan
    → kalah. (SELL kebalikannya.)
  * Alert yang belum resolve setelah `PERF_EXPIRE_HOURS` jam → "expired"
    (tidak dihitung W/L).

Evaluasi berbasis harga *last* pada tiap scan (granularitas ~interval scan), jadi
pergerakan intrabar yang sangat cepat bisa terlewat — cukup untuk gambaran kasar,
bukan backtest presisi.
"""

from __future__ import annotations

import time
from typing import Dict, List

import config
import alert_log
import fomo_sim
from utils import get_logger

log = get_logger("performance")


def _resolve_status(rec: dict, last: float) -> str:
    """Tentukan status baru record berdasarkan harga terakhir. '' = tetap open."""
    buy = rec["action"] == "BUY"
    if buy:
        if last <= rec["sl"]:
            return "sl"
        if last >= rec["tp3"]:
            return "tp3"
        if last >= rec["tp2"]:
            return "tp2"
        if last >= rec["tp1"]:
            return "tp1"
    else:  # SELL
        if last >= rec["sl"]:
            return "sl"
        if last <= rec["tp3"]:
            return "tp3"
        if last <= rec["tp2"]:
            return "tp2"
        if last <= rec["tp1"]:
            return "tp1"
    return ""


def evaluate(price_map: Dict[str, float]) -> int:
    """Perbarui semua record open memakai `price_map` {pair: harga_last}.

    Kembalikan jumlah record yang resolve pada evaluasi ini.
    """
    now = time.time()
    expire_after = config.PERF_EXPIRE_HOURS * 3600.0
    updates: Dict[int, dict] = {}
    resolved = 0

    for rec in alert_log.open_records():
        last = float(price_map.get(rec["pair"], 0.0) or 0.0)
        upd: dict = {"checked_ts": now}
        buy = rec["action"] == "BUY"

        if last > 0:
            upd["last_price"] = last
            # Perbarui puncak (searah aksi) & lembah (adverse).
            upd["peak"] = max(rec["peak"], last) if buy else min(rec["peak"], last)
            upd["trough"] = min(rec["trough"], last) if buy else max(rec["trough"], last)

            if rec.get("exit_style") == "trailing":
                # Evaluasi memakai strategi exit yang SAMA dengan fomo_sim.py
                # (trailing-stop-dari-peak), bukan TP1/2/3/SL statis.
                p = {
                    "trail_pct": rec.get("trail_pct", config.FOMO_SIM_TRAIL_PCT),
                    "arm_pct": rec.get("arm_pct", config.FOMO_SIM_ARM_PCT),
                    "hard_sl_pct": rec.get("hard_sl_pct", config.FOMO_SIM_HARD_SL_PCT),
                    "tp_pct": rec.get("tp_pct", config.FOMO_SIM_TP_PCT),
                    "max_hold_sec": rec.get("max_hold_sec", config.FOMO_SIM_MAX_HOLD_MIN * 60.0),
                }
                reason = fomo_sim.eval_exit(rec["entry"], upd["peak"], last, rec["ts"], now, p)
                if reason:
                    gain = (last - rec["entry"]) / rec["entry"] * 100.0 if rec["entry"] else 0.0
                    upd["status"] = "trail_win" if gain > 0 else "trail_loss"
                    upd["outcome_ts"] = now
                    upd["trail_reason"] = reason
                    resolved += 1
            else:
                status = _resolve_status(rec, last)
                if status:
                    upd["status"] = status
                    upd["outcome_ts"] = now
                    resolved += 1

        # Kadaluarsa bila belum resolve terlalu lama.
        if "status" not in upd and (now - rec["ts"]) > expire_after:
            upd["status"] = "expired"
            upd["outcome_ts"] = now

        updates[int(rec["id"])] = upd

    alert_log.apply_updates(updates)
    if resolved:
        log.info("Performa: %d alert resolve pada evaluasi ini.", resolved)
    return resolved


def _blank() -> dict:
    return {"win": 0, "loss": 0}


def _kind_of(r: dict) -> str:
    """Jenis detektor sebuah record, termasuk record lama yang belum punya field
    `kind` (ditulis sebelum kanal peringatan dini ada — waktu itu hanya ada dua
    kemungkinan, jadi `is_fomo` sudah cukup menentukannya)."""
    k = r.get("kind")
    if k:
        return str(k)
    return "fomo" if r.get("is_fomo") else "teknikal"


# Kanal PERINGATAN DINI. Sengaja dikeluarkan dari win-rate headline: ketiganya
# berbunyi sebelum syarat alert penuh terpenuhi, jadi mencampurnya akan
# menggeser angka historis tanpa satu pun aturan lama berubah — dan menghapus
# kemampuan menjawab "apakah menambah kanal dini itu membantu?", karena
# pembandingnya ikut bergerak. Mereka tetap dievaluasi dan dilaporkan, di
# ember sendiri.
HEADS_UP_KINDS = frozenset({"fomo-early", "akumulasi", "pra-alert"})


def summary() -> dict:
    """Ringkasan statistik untuk dashboard / command Telegram."""
    records = alert_log.all_records_full()
    total = len(records)
    win = loss = open_ = expired = 0
    by_level: Dict[str, dict] = {"1": _blank(), "2": _blank()}
    fomo = _blank()
    by_kind: Dict[str, dict] = {}
    heads_up_total = 0

    for r in records:
        st = r.get("status", "open")
        is_win = st in alert_log.WIN_STATUSES
        is_loss = st in alert_log.LOSS_STATUSES
        kind = _kind_of(r)
        heads_up = kind in HEADS_UP_KINDS
        if heads_up:
            heads_up_total += 1

        # Hitungan headline hanya untuk alert "penuh"; kanal dini diringkas
        # terpisah di by_kind.
        if not heads_up:
            if is_win:
                win += 1
            elif is_loss:
                loss += 1
            elif st == "expired":
                expired += 1
            else:
                open_ += 1

        if is_win or is_loss:
            bucket = by_kind.setdefault(kind, _blank())
            bucket["win" if is_win else "loss"] += 1
            if not heads_up:
                lvl = str(r.get("level", 1))
                if lvl in by_level:
                    by_level[lvl]["win" if is_win else "loss"] += 1
                if r.get("is_fomo"):
                    fomo["win" if is_win else "loss"] += 1

    resolved = win + loss
    win_rate = round(win / resolved * 100.0, 1) if resolved else 0.0

    def _rate(d: dict) -> float:
        tot = d["win"] + d["loss"]
        return round(d["win"] / tot * 100.0, 1) if tot else 0.0

    return {
        "total": total,
        "win": win,
        "loss": loss,
        "open": open_,
        "expired": expired,
        "resolved": resolved,
        "win_rate": win_rate,
        "by_level": {k: {**v, "rate": _rate(v)} for k, v in by_level.items()},
        "fomo": {**fomo, "rate": _rate(fomo)},
        # Kanal peringatan dini — di luar hitungan headline di atas.
        "by_kind": {k: {**v, "rate": _rate(v)} for k, v in sorted(by_kind.items())},
        "heads_up_total": heads_up_total,
    }


def summary_text() -> str:
    """Ringkasan performa versi teks (untuk command Telegram /perf)."""
    s = summary()
    if s["resolved"] == 0:
        return (
            "📊 <b>Performa sinyal</b>\n"
            f"Belum ada alert yang resolve. Open: {s['open']}, total tercatat: {s['total']}."
        )
    l1, l2 = s["by_level"]["1"], s["by_level"]["2"]
    return (
        "📊 <b>Performa sinyal</b>\n"
        f"Win-rate: <b>{s['win_rate']}%</b> ({s['win']}W / {s['loss']}L)\n"
        f"Level 1: {l1['rate']}% ({l1['win']}/{l1['win']+l1['loss']})\n"
        f"Level 2: {l2['rate']}% ({l2['win']}/{l2['win']+l2['loss']})\n"
        f"FOMO: {s['fomo']['rate']}% ({s['fomo']['win']}/{s['fomo']['win']+s['fomo']['loss']})\n"
        f"Open: {s['open']} · Expired: {s['expired']} · Total: {s['total']}"
    )
