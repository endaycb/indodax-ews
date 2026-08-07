"""
fomo_sim.py
===========

Simulasi P&L **FOMO** — "beli saat pump, jual otomatis biar cuan maksimal".

Alur:
  1. Coin terdeteksi FOMO/pump → kita **beli** (buka posisi simulasi pada harga
     saat itu). Bisa manual (tombol di dashboard) atau otomatis (`fomo_sim_auto`).
  2. Selama posisi terbuka, coin dilacak pada cadence **cepat** (default tiap 10
     detik) — harga terbaru masuk lewat `tick()`.
  3. Strategi exit memutuskan **kapan jual** untuk memaksimalkan cuan (lihat
     `_eval_exit`): trailing stop dari puncak (makin rapat saat cuan makin besar),
     hard stop-loss (cut rugi cepat), ceiling take-profit, dan time cap.
     Eksekusinya bisa dimatikan lewat `fomo_sim_auto_sell` — pelacakan tetap
     jalan, tapi posisi hanya ditutup manual dari dashboard.

Semua **uang simulasi** — tidak ada order sungguhan ke Indodax (endpoint publik
saja). State disimpan di JSON (`out/state/fomo_sim.json`), thread-safe (dipakai engine +
Flask). Modal per posisi default Rp 1.000.000.

Return posisi — dilaporkan **kotor dan bersih**, dan yang bersih yang dipakai
untuk win-rate:

  KOTOR   nilai_kini = qty × harga_kini; pnl = nilai_kini − modal
  BERSIH  lewat `costs.round_trip()`: fee taker dua sisi + setengah spread di
          tiap sisi (lihat costs.py).

Kenapa keduanya ditampilkan, bukan cuma bersih: selisihnya sendiri informasi.
Pada 9 trade FOMO pertama (log 2-3 Ags 2026) angka kotornya median −1,67% dengan
4 dari 9 menang, angka bersihnya median −2,46% dengan 2 dari 9 menang. Kalau
panel cuma menampilkan salah satunya, hilang fakta bahwa yang membunuh
strateginya adalah **biaya**, bukan arah tebakannya. Spread diambil sekali dari
order book saat posisi dibuka dan dibekukan di record (`spread_pct`) — spread
saat entry itulah yang benar-benar dibayar; kalau tidak tersedia, tercatat 0
dan `cost_known=False` supaya angkanya tidak diam-diam terlihat lebih bagus.

Dua strategi exit, dipilih lewat `fomo_sim_strategy`
---------------------------------------------------

**"target" (default) — bayangan `auto_trade.py` dengan uang bohongan.**
Aturannya identik dengan bot uang sungguhan: beli pump **new entry** yang
pair-nya belum punya posisi terbuka, lalu jual di `harga_isi_beli × (1+margin)`.
**Tanpa stop-loss, tanpa time cap** — kalau target tak tersentuh, posisi
dibiarkan terbuka. Target & basisnya dibaca dari setting **`auto_trade_*` yang
sama**, jadi satu angka menyetir keduanya dan simulasinya tidak bisa diam-diam
menguji strategi yang berbeda dari yang akan kamu jalankan. Exit-nya dihitung
sebagai **maker (fee 0%)**, karena limit sell yang menggantung di buku memang
maker. Inilah cara mengukur strategi auto-trade tanpa mempertaruhkan rupiah.

**"trailing" — strategi lama** (diurut prioritas dalam `eval_exit`):
  • **ceiling TP**  : cuan ≥ `tp_pct`      → jual (kunci cuan besar).
  • **hard SL**     : rugi ≥ `hard_sl_pct` → jual (cut rugi, pump gagal).
  • **trailing**    : setelah cuan puncak ≥ `arm_pct`, jual bila harga jatuh
                      ≥ trailing efektif dari PUNCAK. Trailing efektif mengetat
                      seiring cuan puncak membesar (reversal FOMO kasar).
  • **time cap**    : dipegang ≥ `max_hold_min` menit → jual (momentum habis).

Pemilihan strategi dilakukan **di `tick()` saja**, dan `eval_exit()` tetap
berarti "trailing" apa pun modenya. Itu bukan kerapian belaka: `eval_exit()`
dipakai `performance.py` (resolusi alert FOMO), `paper_trade.py`, `backtest.py`
dan `run_ablation.py` — kalau ia ikut berganti makna, win-rate historis dan
seluruh hasil ablation bergeser tanpa ada satu baris pun di modul itu berubah.
Strategi tiap posisi dibekukan di record-nya (`strategy`, `target`), jadi
mengganti mode tidak pernah menilai ulang posisi lama dengan aturan baru.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

import config
import costs
import settings_store
from utils import format_idr, get_logger

log = get_logger("fomo_sim")

_LOCK = threading.RLock()
_PATH = config.FOMO_SIM_FILE

_data: Dict[str, Any] = {"seq": 0, "positions": []}


# --------------------------------------------------------------------------- #
# Persistensi
# --------------------------------------------------------------------------- #
def _load() -> None:
    global _data
    if os.path.exists(_PATH):
        try:
            with open(_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict) and isinstance(saved.get("positions"), list):
                _data = {"seq": int(saved.get("seq", 0)), "positions": saved["positions"]}
                return
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    _data = {"seq": 0, "positions": []}


def _save_locked() -> None:
    # Batasi jumlah posisi tersimpan (buang yang paling lama, jaga yang open).
    positions = _data["positions"]
    if len(positions) > config.FOMO_SIM_MAX:
        open_pos = [p for p in positions if p.get("status") == "open"]
        closed = [p for p in positions if p.get("status") != "open"]
        keep_closed = closed[-(config.FOMO_SIM_MAX - len(open_pos)):] if config.FOMO_SIM_MAX > len(open_pos) else []
        _data["positions"] = keep_closed + open_pos
    tmp = _PATH + ".tmp"
    try:
        # File ada di out/state/ — folder mungkin belum dibuat kalau modul ini
        # dipakai tanpa lewat setup_logging (mis. dari script/tooling).
        os.makedirs(os.path.dirname(os.path.abspath(_PATH)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _PATH)
    except OSError as exc:
        log.warning("Gagal simpan fomo_sim: %s", exc)


_load()


# --------------------------------------------------------------------------- #
# Parameter strategi (dibaca LIVE dari settings_store, fallback config)
#
# `params()` / `eval_exit()` / `effective_trail()` sengaja public (dipakai juga
# oleh performance.py untuk mengevaluasi alert FOMO memakai strategi exit yang
# SAMA dengan simulator ini, bukan SL/TP ATR statis).
# --------------------------------------------------------------------------- #
def params() -> Dict[str, float]:
    g = settings_store.get
    return {
        "modal": float(g("fomo_sim_modal", config.FOMO_SIM_MODAL)),
        "trail_pct": float(g("fomo_sim_trail_pct", config.FOMO_SIM_TRAIL_PCT)),
        "arm_pct": float(g("fomo_sim_arm_pct", config.FOMO_SIM_ARM_PCT)),
        "hard_sl_pct": float(g("fomo_sim_hard_sl_pct", config.FOMO_SIM_HARD_SL_PCT)),
        "tp_pct": float(g("fomo_sim_tp_pct", config.FOMO_SIM_TP_PCT)),
        "max_hold_sec": float(g("fomo_sim_max_hold_min", config.FOMO_SIM_MAX_HOLD_MIN)) * 60.0,
        "min_price": float(g("fomo_sim_min_price", config.FOMO_SIM_MIN_PRICE)),
    }


def strategy() -> str:
    """'target' (bayangan auto_trade) atau 'trailing' (strategi lama)."""
    s = str(settings_store.get("fomo_sim_strategy", config.FOMO_SIM_STRATEGY)).lower()
    return s if s in ("target", "trailing") else "target"


def target_params() -> Dict[str, Any]:
    """Target jual mode "target" — dibaca dari setting **auto_trade yang sama**.

    Sengaja bukan setting sendiri: gunanya simulator ini adalah menjadi bayangan
    dari bot uang sungguhan, dan bayangan yang punya tuning terpisah akan diam-
    diam menjawab pertanyaan yang berbeda dari yang kamu kira sedang diuji.
    Satu angka, dua tempat pemakaian.

    Tetap TIDAK mengimpor `auto_trade` — kalau modul simulasi ikut menarik
    `indodax_api` ke dalam dependency-nya, properti "cuma satu modul yang bisa
    kirim order" jadi lebih sulit dibuktikan. Yang dibagi datanya, bukan kodenya.
    """
    g = settings_store.get
    return {
        "pct": float(g("auto_trade_margin_pct", config.AUTO_TRADE_MARGIN_PCT)),
        "basis": str(g("auto_trade_margin_basis", config.AUTO_TRADE_MARGIN_BASIS)).lower(),
    }


def target_of(entry_fill: float, spread_pct: float = 0.0,
              tp: Optional[Dict[str, Any]] = None) -> float:
    """Harga jual target dari harga isi beli — rumus yang sama dengan
    `auto_trade.target_price()`. Exit maker (limit sell menggantung di buku),
    jadi `exit_taker=False`."""
    tp = tp or target_params()
    pct = float(tp["pct"])
    if tp["basis"] == "net":
        pct += costs.round_trip_pct(spread_pct, entry_taker=True, exit_taker=False)
    return float(entry_fill) * (1.0 + pct / 100.0)


def effective_trail(peak_gain_pct: float, base: float) -> float:
    """Trailing mengetat seiring cuan puncak membesar (kunci profit lebih agresif
    saat sudah untung banyak — reversal FOMO cenderung tajam). Minimal 1.5%."""
    if peak_gain_pct >= 20:
        factor = 0.6
    elif peak_gain_pct >= 10:
        factor = 0.75
    elif peak_gain_pct >= 5:
        factor = 0.9
    else:
        factor = 1.0
    return max(1.5, base * factor)


# Alasan exit → label singkat untuk UI/Telegram.
_EXIT_LABEL = {
    "tp_ceiling": "TP ceiling",
    "hard_sl": "Hard SL",
    "trailing": "Trailing stop",
    "time_cap": "Time cap",
    "manual": "Jual manual",
    "target": "Target margin",
}


def eval_exit(
    entry: float,
    peak: float,
    price: float,
    entry_ts: float,
    now: float,
    p: Dict[str, float],
) -> Optional[str]:
    """Kembalikan alasan exit (key `_EXIT_LABEL`) bila harus jual, else None.

    Strategi long-only dari harga `entry` yang naik ke `peak`: ceiling TP > hard SL
    > trailing-stop-dari-peak (makin rapat saat cuan puncak makin besar) > time cap.
    """
    entry = float(entry)
    peak = float(peak) or entry
    if entry <= 0:
        return None
    gain = (price - entry) / entry * 100.0
    peak_gain = (peak - entry) / entry * 100.0
    down_from_peak = (peak - price) / peak * 100.0 if peak > 0 else 0.0
    held = now - float(entry_ts)

    if p["tp_pct"] > 0 and gain >= p["tp_pct"]:
        return "tp_ceiling"
    if gain <= -p["hard_sl_pct"]:
        return "hard_sl"
    if peak_gain >= p["arm_pct"]:
        trail = effective_trail(peak_gain, p["trail_pct"])
        if down_from_peak >= trail:
            return "trailing"
    if p["max_hold_sec"] > 0 and held >= p["max_hold_sec"]:
        return "time_cap"
    return None


# --------------------------------------------------------------------------- #
# Operasi posisi
# --------------------------------------------------------------------------- #
def has_open(pair: str) -> bool:
    pair = str(pair).strip().lower()
    with _LOCK:
        return any(p["pair"] == pair and p["status"] == "open" for p in _data["positions"])


def open_pairs() -> List[str]:
    """Pair yang punya posisi terbuka (untuk polling harga oleh engine)."""
    with _LOCK:
        return sorted({p["pair"] for p in _data["positions"] if p["status"] == "open"})


def open_position(
    pair: str,
    display: str,
    price: float,
    fomo_pct: float = 0.0,
    fomo_vol_mult: float = 0.0,
    spread_pct: Optional[float] = None,
) -> Optional[dict]:
    """Buka posisi FOMO baru (idempotent per pair). None bila harga tak valid atau
    sudah ada posisi terbuka untuk pair tsb.

    `spread_pct` = spread order book saat beli, dibekukan di record untuk
    perhitungan P&L bersih. None = tidak terukur (biaya spread dianggap 0 dan
    record ditandai `cost_known=False`) — bukan hal yang boleh disembunyikan,
    karena di pair tipis spread-lah komponen biaya terbesar.
    """
    pair = str(pair).strip().lower()
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    with _LOCK:
        if has_open(pair):
            return None
        p = params()
        strat_now = strategy()
        # Filter harga minimum SENGAJA tidak berlaku di mode "target": ambang itu
        # milik strategi trailing, dan `auto_trade` tidak punya padanannya (yang
        # membatasi di sana cuma minimum order bursa). Kalau simulasi menyaring
        # coin receh sementara bot uang sungguhannya tetap membelinya, simulasi
        # itu menyembunyikan justru kasus terburuk yang paling perlu terlihat.
        if strat_now != "target" and p["min_price"] > 0 and price < p["min_price"]:
            log.debug(
                "FOMO-SIM skip %s: harga %s < ambang minimum %s.",
                pair, format_idr(price), format_idr(p["min_price"]),
            )
            return None
        # Mode bayangan memakai modal `auto_trade` juga, bukan `fomo_sim_modal`.
        # Persentase memang tidak peduli ukuran, tapi angka rupiah di panel
        # peduli — dan panel yang menulis "untung Rp 90.000" untuk strategi yang
        # sebenarnya bertaruh Rp 100.000 adalah panel yang menjawab pertanyaan
        # yang tidak kamu ajukan.
        modal = (
            float(settings_store.get("auto_trade_modal_idr", config.AUTO_TRADE_MODAL_IDR))
            if strat_now == "target" else p["modal"]
        )
        now = time.time()
        cost_known = spread_pct is not None
        sp = max(0.0, float(spread_pct or 0.0))
        # qty dihitung dari harga isi (mid + setengah spread) setelah fee beli —
        # jumlah coin yang benar-benar diterima, bukan modal/harga_acuan.
        entry_fill = costs.fill_price(price, sp, "buy")
        qty_net = modal * (1.0 - costs.fee_pct(True) / 100.0) / entry_fill if entry_fill > 0 else 0.0
        strat = strat_now
        tp = target_params()
        # Target dibekukan di record saat beli, bukan dihitung ulang tiap tick:
        # kalau margin diubah di dashboard selagi posisi terbuka, posisi lama
        # harus tetap dinilai dengan aturan yang berlaku saat ia dibuka —
        # kalau tidak, riwayatnya jadi campuran dua strategi tanpa jejak.
        target = target_of(entry_fill, sp, tp) if strat == "target" else 0.0
        _data["seq"] += 1
        pos = {
            "id": _data["seq"],
            "pair": pair,
            "display": display or pair.upper().replace("_", "/"),
            "entry": price,
            "entry_ts": now,
            "modal": modal,
            # qty KOTOR dipertahankan supaya angka lama tetap terbaca sama.
            "qty": modal / price,
            "qty_net": qty_net,
            "entry_fill": entry_fill,
            "spread_pct": round(sp, 4),
            "cost_known": cost_known,
            "fee_pct": costs.FEE_TAKER_PCT,
            "breakeven_pct": round(costs.breakeven_pct(sp), 4),
            "peak": price,
            "peak_ts": now,
            "last": price,
            "last_ts": now,
            "status": "open",
            "exit": None,
            "exit_ts": None,
            "exit_reason": "",
            "pnl": 0.0,
            "pnl_pct": 0.0,
            "pnl_net": 0.0,
            "pnl_net_pct": 0.0,
            "cost_idr": 0.0,
            "fomo_pct": round(float(fomo_pct or 0.0), 2),
            "fomo_vol_mult": round(float(fomo_vol_mult or 0.0), 1),
            # snapshot param exit saat beli (biar transparan bila diubah nanti)
            "strategy": strat,
            "target": target,
            "target_pct": tp["pct"] if strat == "target" else 0.0,
            "target_basis": tp["basis"] if strat == "target" else "",
            # Mode target menjual lewat limit yang menggantung di buku = MAKER,
            # fee 0% di Indodax. Mode trailing menjual saat trigger kena = TAKER.
            # Selisihnya 0,3% dari notional — kecil, tapi pada trade yang menang
            # tipis itu yang menentukan tanda akhirnya.
            "exit_maker": strat == "target",
            "trail_pct": p["trail_pct"],
            "hard_sl_pct": p["hard_sl_pct"],
            "tp_pct": p["tp_pct"],
            "ticks": [[round(now), price]],
        }
        _data["positions"].append(pos)
        _save_locked()
        if strat == "target":
            log.info(
                "FOMO-SIM beli %s @ %s (modal %s · spread %s) → target jual %s "
                "(+%.1f%% %s, tanpa SL/time-cap)",
                pos["display"], format_idr(price), format_idr(modal),
                f"{sp:.2f}%" if cost_known else "tidak terukur",
                format_idr(target), tp["pct"], tp["basis"],
            )
        else:
            log.info(
                "FOMO-SIM beli %s @ %s (modal %s · spread %s · breakeven %.2f%%)",
                pos["display"], format_idr(price), format_idr(modal),
                f"{sp:.2f}%" if cost_known else "tidak terukur", pos["breakeven_pct"],
            )
        return dict(pos)


def _pnl_pair(pos: dict, price: float) -> Dict[str, float]:
    """P&L kotor & bersih satu posisi pada `price`. Dipakai untuk posisi terbuka
    (unrealized) maupun saat menutup — supaya angka open dan closed konsisten."""
    modal = float(pos.get("modal") or 0.0)
    gross = pos["qty"] * price - modal
    # Record lama tidak punya `exit_maker` -> default taker, persis perilaku
    # sebelum mode target ada, jadi angka historisnya tidak bergeser.
    rt = costs.round_trip(
        modal, pos["entry"], price, pos.get("spread_pct", 0.0),
        entry_taker=True, exit_taker=not bool(pos.get("exit_maker", False)),
    )
    return {
        "pnl": gross,
        "pnl_pct": round(gross / modal * 100.0, 2) if modal else 0.0,
        "pnl_net": rt["pnl_net"],
        "pnl_net_pct": round(rt["pnl_net_pct"], 2),
        "cost_idr": rt["cost_idr"],
    }


def _close_locked(pos: dict, price: float, reason: str, now: float) -> dict:
    pos["exit"] = price
    pos["exit_ts"] = now
    pos["exit_reason"] = reason
    pos["last"] = price
    pos["last_ts"] = now
    pos["status"] = "closed"
    pos.update(_pnl_pair(pos, price))
    return pos


def tick(prices: Dict[str, float]) -> List[dict]:
    """Perbarui posisi terbuka dengan harga terbaru & evaluasi exit.

    `prices`: {pair_key: harga_terbaru}. Kembalikan daftar posisi yang **baru
    saja tertutup** pada tick ini (untuk notifikasi Telegram)."""
    now = time.time()
    closed: List[dict] = []
    # Auto-sell OFF: harga/puncak tetap dilacak, tapi exit tidak pernah dieksekusi
    # — posisi hanya bisa ditutup lewat tombol "Jual sekarang" (close_manual).
    auto_sell = bool(settings_store.get("fomo_sim_auto_sell", config.FOMO_SIM_AUTO_SELL))
    with _LOCK:
        p = params()
        changed = False
        for pos in _data["positions"]:
            if pos["status"] != "open":
                continue
            price = prices.get(pos["pair"])
            try:
                price = float(price) if price is not None else None
            except (TypeError, ValueError):
                price = None
            if not price or price <= 0:
                continue
            changed = True
            pos["last"] = price
            pos["last_ts"] = now
            if price > pos.get("peak", 0):
                pos["peak"] = price
                pos["peak_ts"] = now
            ticks = pos.setdefault("ticks", [])
            ticks.append([round(now), price])
            if len(ticks) > config.FOMO_SIM_MAX_TICKS:
                del ticks[: len(ticks) - config.FOMO_SIM_MAX_TICKS]

            # Dispatch strategi ada DI SINI saja, tidak di `eval_exit()`.
            # `eval_exit()` dipakai performance.py, paper_trade.py, backtest.py &
            # run_ablation.py; mengubahnya akan menggeser win-rate dan seluruh
            # hasil ablation diam-diam, tanpa satu baris pun di antaranya berubah.
            reason = None
            exit_px = price
            if auto_sell:
                if pos.get("strategy") == "target":
                    tgt = float(pos.get("target") or 0.0)
                    if tgt > 0 and price >= tgt:
                        # Limit sell menggantung di `tgt`, jadi harga eksekusinya
                        # `tgt` — bukan harga tick yang kebetulan melompat jauh
                        # di atasnya. Memakai `price` akan mengarang cuan yang
                        # order itu tidak akan pernah dapat.
                        reason, exit_px = "target", tgt
                else:
                    reason = eval_exit(
                        pos["entry"], pos.get("peak", pos["entry"]), price,
                        pos["entry_ts"], now, p,
                    )
            if reason:
                _close_locked(pos, exit_px, reason, now)
                closed.append(dict(pos))
                log.info(
                    "FOMO-SIM jual %s @ %s (%s) → kotor %s (%.2f%%) · BERSIH %s (%.2f%%)",
                    pos["display"], format_idr(price), _EXIT_LABEL.get(reason, reason),
                    format_idr(pos["pnl"]), pos["pnl_pct"],
                    format_idr(pos["pnl_net"]), pos["pnl_net_pct"],
                )
        if changed:
            _save_locked()
    return closed


def close_manual(pos_id: int, price: Optional[float] = None) -> Optional[dict]:
    """Jual paksa satu posisi (tombol 'Jual sekarang'). Pakai `price` bila diberi,
    else harga terakhir yang tercatat."""
    with _LOCK:
        for pos in _data["positions"]:
            if pos["id"] == pos_id and pos["status"] == "open":
                px = price if (price and price > 0) else pos.get("last", pos["entry"])
                _close_locked(pos, float(px), "manual", time.time())
                _save_locked()
                return dict(pos)
    return None


def clear_closed() -> int:
    """Hapus semua posisi yang sudah closed. Kembalikan jumlah yang dihapus."""
    with _LOCK:
        before = len(_data["positions"])
        _data["positions"] = [p for p in _data["positions"] if p["status"] == "open"]
        removed = before - len(_data["positions"])
        if removed:
            _save_locked()
        return removed


# --------------------------------------------------------------------------- #
# Ringkasan untuk dashboard / Telegram
# --------------------------------------------------------------------------- #
def _row(pos: dict) -> dict:
    """Serialisasi 1 posisi (harga diformat IDR; unrealized dihitung utk open)."""
    price = float(pos.get("last") or pos["entry"])
    if pos["status"] == "open":
        pl = _pnl_pair(pos, price)
    else:
        # Record lama (sebelum model biaya ada) tidak punya field net — hitung
        # ulang dari harga exit yang tersimpan supaya panel tidak bolong.
        pl = (
            {k: pos[k] for k in ("pnl", "pnl_pct", "pnl_net", "pnl_net_pct", "cost_idr")}
            if "pnl_net" in pos
            else _pnl_pair(pos, float(pos.get("exit") or price))
        )
    pnl, pnl_pct = pl["pnl"], pl["pnl_pct"]
    peak = float(pos.get("peak") or pos["entry"])
    peak_gain = round((peak - pos["entry"]) / pos["entry"] * 100.0, 2) if pos["entry"] else 0.0
    return {
        "id": pos["id"],
        "pair": pos["pair"],
        "display": pos["display"],
        "status": pos["status"],
        "entry": format_idr(pos["entry"]),
        "entry_raw": pos["entry"],
        "entry_ts": pos["entry_ts"],
        "last": format_idr(price),
        "peak": format_idr(peak),
        "peak_gain_pct": peak_gain,
        "exit": format_idr(pos["exit"]) if pos.get("exit") else "—",
        "exit_ts": pos.get("exit_ts"),
        "exit_reason": pos.get("exit_reason", ""),
        "exit_label": _EXIT_LABEL.get(pos.get("exit_reason", ""), ""),
        "modal": pos["modal"],
        "pnl": round(pnl),
        "pnl_pct": pnl_pct,
        "pnl_net": round(pl["pnl_net"]),
        "pnl_net_pct": pl["pnl_net_pct"],
        "cost_idr": round(pl["cost_idr"]),
        "spread_pct": round(float(pos.get("spread_pct", 0.0)), 2),
        "cost_known": bool(pos.get("cost_known", False)),
        "breakeven_pct": round(float(pos.get("breakeven_pct", costs.breakeven_pct(pos.get("spread_pct", 0.0)))), 2),
        "fomo_pct": pos.get("fomo_pct", 0.0),
        "fomo_vol_mult": pos.get("fomo_vol_mult", 0.0),
        "ticks": pos.get("ticks", []),
        "trail_pct": pos.get("trail_pct", 0.0),
        "hard_sl_pct": pos.get("hard_sl_pct", 0.0),
        # Mode target (bayangan auto_trade). Record lama -> "trailing".
        "strategy": pos.get("strategy", "trailing"),
        "target": format_idr(pos["target"]) if pos.get("target") else "—",
        "target_raw": float(pos.get("target") or 0.0),
        "target_pct": pos.get("target_pct", 0.0),
        "target_basis": pos.get("target_basis", ""),
        "to_target_pct": (
            round((float(pos["target"]) - price) / price * 100.0, 2)
            if pos.get("target") and price else 0.0
        ),
        "exit_maker": bool(pos.get("exit_maker", False)),
    }


def summary() -> dict:
    """Ringkasan posisi FOMO: open (unrealized) + closed (realized) + total."""
    with _LOCK:
        positions = [dict(p) for p in _data["positions"]]
    rows = [_row(p) for p in positions]
    open_rows = [r for r in rows if r["status"] == "open"]
    closed_rows = [r for r in rows if r["status"] == "closed"]
    # open: terbaru dulu; closed: terbaru (exit) dulu.
    open_rows.sort(key=lambda r: r["entry_ts"], reverse=True)
    closed_rows.sort(key=lambda r: (r["exit_ts"] or 0), reverse=True)

    unrealized = sum(r["pnl"] for r in open_rows)
    realized = sum(r["pnl"] for r in closed_rows)
    unrealized_net = sum(r["pnl_net"] for r in open_rows)
    realized_net = sum(r["pnl_net"] for r in closed_rows)
    wins = sum(1 for r in closed_rows if r["pnl"] > 0)
    losses = sum(1 for r in closed_rows if r["pnl"] <= 0)
    resolved = wins + losses
    # Win-rate BERSIH: satu-satunya yang menjawab "berapa kali uangnya bertambah".
    # Pada 9 trade pertama angkanya 44% kotor vs 22% bersih — separuh kemenangan
    # itu tidak pernah ada, cuma belum dikurangi biayanya.
    wins_net = sum(1 for r in closed_rows if r["pnl_net"] > 0)
    losses_net = len(closed_rows) - wins_net
    modal_open = sum(r["modal"] for r in open_rows)
    return {
        "open": open_rows,
        "closed": closed_rows,
        "open_count": len(open_rows),
        "closed_count": len(closed_rows),
        "unrealized_pl": round(unrealized),
        "realized_pl": round(realized),
        "total_pl": round(unrealized + realized),
        "unrealized_net": round(unrealized_net),
        "realized_net": round(realized_net),
        "total_net": round(unrealized_net + realized_net),
        "cost_total": round(sum(r["cost_idr"] for r in closed_rows)),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / resolved * 100.0, 1) if resolved else 0.0,
        "wins_net": wins_net,
        "losses_net": losses_net,
        "win_rate_net": round(wins_net / len(closed_rows) * 100.0, 1) if closed_rows else 0.0,
        "cost_model": costs.describe(),
        "cost_unknown_count": sum(1 for r in closed_rows + open_rows if not r["cost_known"]),
        "modal_open": round(modal_open),
        "interval": int(settings_store.get("fomo_sim_interval", config.FOMO_SIM_INTERVAL)),
        "auto": bool(settings_store.get("fomo_sim_auto", config.FOMO_SIM_AUTO_BUY)),
        "auto_sell": bool(settings_store.get("fomo_sim_auto_sell", config.FOMO_SIM_AUTO_SELL)),
        "strategy": strategy(),
        "target_pct": target_params()["pct"],
        "target_basis": target_params()["basis"],
        "updated_ts": time.time(),
    }


def status_text() -> str:
    """Ringkasan posisi FOMO-sim untuk command Telegram /fomo."""
    s = summary()
    if not settings_store.module_enabled("fomo_sim"):
        return "🎯 <b>Simulasi FOMO</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."
    mode = "🤖 Auto-buy ON" if s["auto"] else "beli manual"
    mode_sell = "auto-sell ON" if s["auto_sell"] else "⚠️ jual manual"
    unreal, real = s["unrealized_net"], s["realized_net"]
    strat = (
        f"🪞 bayangan auto-trade: jual di +{s['target_pct']:g}% ({s['target_basis']}), tanpa SL"
        if s["strategy"] == "target" else "trailing stop dari puncak"
    )
    lines = [
        "🎯 <b>Simulasi FOMO</b> <i>(bersih setelah fee+spread)</i>",
        f"<i>{strat}</i>",
        f"{mode} · {mode_sell} · lacak tiap {s['interval']}s",
        f"Terbuka: <b>{s['open_count']}</b> · Unrealized <b>{'+' if unreal >= 0 else ''}{format_idr(unreal)}</b>",
    ]
    if s["closed_count"]:
        wr = f" · WR {s['win_rate_net']}% ({s['wins_net']}W/{s['losses_net']}L)" if s["closed_count"] else ""
        lines.append(f"Realized: <b>{'+' if real >= 0 else ''}{format_idr(real)}</b>{wr}")
        lines.append(
            f"<i>kotor {'+' if s['realized_pl'] >= 0 else ''}{format_idr(s['realized_pl'])} "
            f"(WR {s['win_rate']}%) − biaya {format_idr(s['cost_total'])}</i>"
        )

    if s["open"]:
        lines.append("\n<b>Posisi terbuka:</b>")
        for r in s["open"]:
            up = r["pnl_net"] >= 0
            arrow = "🟢" if up else "🔴"
            sign = "+" if up else ""
            tail = (
                f"target {r['target']} (sisa {r['to_target_pct']:+g}%)"
                if r["strategy"] == "target"
                else f"puncak +{r['peak_gain_pct']}% · BEP {r['breakeven_pct']}%"
            )
            lines.append(
                f"{arrow} <b>{r['display']}</b> {sign}{r['pnl_net_pct']}% "
                f"({sign}{format_idr(r['pnl_net'])}) · entry {r['entry']} · {tail}"
            )
    else:
        lines.append("\n<i>Belum ada posisi terbuka.</i>")
    return "\n".join(lines)


def format_close(pos: dict) -> str:
    """Pesan Telegram saat posisi FOMO-sim ditutup (jual)."""
    reason = _EXIT_LABEL.get(pos.get("exit_reason", ""), pos.get("exit_reason", ""))
    net = float(pos.get("pnl_net", pos["pnl"]))
    net_pct = float(pos.get("pnl_net_pct", pos["pnl_pct"]))
    # Menang/kalah ditentukan angka BERSIH. Trade yang naik +1,7% tapi bersihnya
    # −0,4% bukan kemenangan, dan menandainya hijau adalah cara paling halus
    # untuk membohongi diri sendiri lewat notifikasi.
    emoji = "🟢💰" if net > 0 else "🔴"
    sign = "+" if net >= 0 else ""
    gsign = "+" if pos["pnl"] >= 0 else ""
    hold_min = int((float(pos.get("exit_ts") or 0) - float(pos["entry_ts"])) / 60)
    spread_txt = (
        f"{float(pos.get('spread_pct', 0.0)):.2f}%"
        if pos.get("cost_known") else "tidak terukur"
    )
    return (
        f"{emoji} <b>FOMO-SIM JUAL</b> — {pos['display']}\n"
        f"<b>Alasan:</b> {reason}\n"
        f"Entry {format_idr(pos['entry'])} → Exit {format_idr(pos['exit'])}\n"
        f"Puncak {format_idr(pos.get('peak', pos['entry']))}\n"
        f"<b>P&amp;L bersih:</b> {sign}{format_idr(net)} ({sign}{net_pct:.2f}%)\n"
        f"<i>kotor {gsign}{format_idr(pos['pnl'])} ({gsign}{pos['pnl_pct']:.2f}%) − "
        f"biaya {format_idr(pos.get('cost_idr', 0))} "
        f"(fee {costs.FEE_TAKER_PCT:.1f}%×2 + spread {spread_txt})</i>\n"
        f"Ditahan ~{hold_min} menit · <i>simulasi</i>"
    )
