"""
simulation.py
=============

Simulasi profit/loss per coin dari riwayat alert, **model posisi spot**
(long-only). Modal awal Rp 1.000.000 per coin, **compound** — profit/loss tiap
trade mengubah equity yang jadi modal trade berikutnya.

Aturan realistis Indodax (spot, tak bisa short): **hanya bisa jual bila
sebelumnya sudah beli**. Alert diproses kronologis per coin:
  • Alert **BUY**  → masuk posisi long pada harga entry (bila belum holding).
  • Alert **SELL** → jual holding pada harga sinyal SELL, realisasi P&L =
                     (harga_sell − harga_buy) / harga_buy. Bila sedang TIDAK
                     holding, SELL **dilewati** (tak bisa short di spot).
  • BUY saat sudah holding diabaikan (sudah di posisi).
  • Posisi yang belum ketemu SELL di akhir = **open** — ditandai ke harga pasar
    (mark-to-market) memakai `price_map` {pair: harga_last} bila disediakan
    oleh caller, supaya equity/P&L bergerak mengikuti harga selama posisi
    masih terbuka, bukan diam sampai SELL datang. Tanpa `price_map`, posisi
    open dianggap flat di harga beli (equity tetap, seperti sebelumnya).

Diupdate otomatis setiap query (data dari alert_log).
"""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List

import alert_log

MODAL_AWAL: int = 1_000_000  # Rp 1.000.000 per coin (modal awal)


def _price(rec: dict, key: str) -> float:
    """Ambil harga dari record sebagai float; 0.0 bila tidak valid."""
    try:
        return float(rec.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def open_pairs() -> List[str]:
    """Pair yang saat ini punya posisi long terbuka (BUY belum ketemu SELL).

    Dipakai caller untuk tahu pair mana yang perlu harga live sebelum
    memanggil `by_coin()`/`summary()` dengan `price_map` (mark-to-market)."""
    records = alert_log.all_records_full()
    grouped: Dict[str, list] = defaultdict(list)
    for rec in records:
        grouped[rec["pair"]].append(rec)

    result = []
    for pair, recs in grouped.items():
        recs_sorted = sorted(recs, key=lambda r: float(r.get("ts") or 0))
        holding = False
        for rec in recs_sorted:
            action = str(rec.get("action", "")).upper()
            entry = _price(rec, "entry")
            if action == "BUY":
                if not holding and entry > 0:
                    holding = True
            elif action == "SELL":
                if holding:
                    holding = False
        if holding:
            result.append(pair)
    return result


def by_coin(price_map: Dict[str, float] | None = None) -> List[dict]:
    """Ringkasan simulasi P&L per coin (compound, long-only spot).

    Beli saat alert BUY, jual saat alert SELL berikutnya — **hanya bisa jual
    bila sedang holding** dari BUY sebelumnya. SELL tanpa posisi dilewati (spot
    tak bisa short). Posisi yang masih open ditandai ke `price_map` (mark-to-
    market) bila harga pair-nya tersedia. Diurutkan total_pl desc."""
    price_map = price_map or {}
    records = alert_log.all_records_full()

    # Kelompokkan record per pair, pertahankan urutan waktu masuk
    grouped: Dict[str, list] = defaultdict(list)
    meta: Dict[str, dict] = {}
    for rec in records:
        pair = rec["pair"]
        grouped[pair].append(rec)
        if pair not in meta:
            meta[pair] = {
                "pair": pair,
                "display": rec.get("display", pair.upper().replace("_", "/")),
            }

    result = []
    for pair, recs in grouped.items():
        # Urutkan kronologis (ts) agar posisi buy→sell & compound berjalan benar.
        recs_sorted = sorted(recs, key=lambda r: float(r.get("ts") or 0))

        equity = float(MODAL_AWAL)
        win = loss = trades = skipped_sell = 0
        holding = False       # sedang pegang coin (long) dari BUY yang belum dijual
        buy_entry = 0.0       # harga beli posisi yang sedang dipegang
        # equity akhir tiap tanggal & total pl per hari (dalam IDR)
        daily_equity: Dict[str, float] = {}
        daily_pl: Dict[str, float] = {}

        for rec in recs_sorted:
            action = str(rec.get("action", "")).upper()
            entry = _price(rec, "entry")

            if action == "BUY":
                # Masuk long hanya bila belum holding & harga valid.
                if not holding and entry > 0:
                    holding = True
                    buy_entry = entry
                    trades += 1
                # BUY saat sudah holding: diabaikan (sudah di posisi).

            elif action == "SELL":
                if holding and buy_entry > 0 and entry > 0:
                    # Jual holding di harga sinyal SELL → realisasi P&L (compound).
                    ret = (entry - buy_entry) / buy_entry
                    pl = equity * ret
                    equity += pl
                    if ret >= 0:
                        win += 1
                    else:
                        loss += 1
                    holding = False
                    buy_entry = 0.0
                    ts = float(rec.get("ts") or rec.get("outcome_ts") or time.time())
                    date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                    daily_pl[date_str] = daily_pl.get(date_str, 0.0) + pl
                    daily_equity[date_str] = equity
                else:
                    # Tak ada posisi → tak bisa jual (spot tak bisa short).
                    skipped_sell += 1

        resolved = win + loss
        realized_pl = equity - MODAL_AWAL

        # Posisi masih open → tandai ke harga pasar (mark-to-market) bila
        # tersedia, supaya equity/P&L bergerak selama menunggu sinyal SELL.
        mark_price = 0.0
        unrealized_pl = 0.0
        mark_equity = equity
        if holding and buy_entry > 0:
            mark_price = float(price_map.get(pair) or 0.0)
            if mark_price > 0:
                unrealized_ret = (mark_price - buy_entry) / buy_entry
                unrealized_pl = equity * unrealized_ret
                mark_equity = equity + unrealized_pl

        total_pl = mark_equity - MODAL_AWAL

        daily = [
            {
                "date": d,
                "equity": round(daily_equity[d]),
                "pl_day": round(daily_pl[d]),
            }
            for d in sorted(daily_equity)
        ]

        result.append({
            "pair": pair,
            "display": meta[pair]["display"],
            "modal_awal": MODAL_AWAL,
            "equity": round(mark_equity),
            "realized_pl": round(realized_pl),
            "unrealized_pl": round(unrealized_pl),
            "mark_price": mark_price or None,   # harga dipakai mark-to-market (None bila tak tersedia)
            "total_pl": round(total_pl),
            "total_pl_pct": round(total_pl / MODAL_AWAL * 100.0, 2),
            "win": win,
            "loss": loss,
            "open": 1 if holding else 0,      # posisi long yang belum dijual
            "skipped_sell": skipped_sell,     # SELL dilewati (tak ada posisi)
            "trades": trades,
            "win_rate": round(win / resolved * 100.0, 1) if resolved else 0.0,
            "daily": daily,
        })

    result.sort(key=lambda x: x["total_pl"], reverse=True)
    return result


def summary(price_map: Dict[str, float] | None = None) -> dict:
    """Ringkasan total semua coin + detail per coin.

    `price_map` {pair: harga_last} dipakai untuk mark-to-market posisi open —
    lihat `open_pairs()` untuk daftar pair yang butuh harga live."""
    coins = by_coin(price_map)
    n = len(coins)
    total_modal = n * MODAL_AWAL
    total_equity = sum(c["equity"] for c in coins)
    total_realized_pl = sum(c["realized_pl"] for c in coins)
    total_unrealized_pl = sum(c["unrealized_pl"] for c in coins)
    total_pl = total_equity - total_modal
    return {
        "coins": coins,
        "total_coins": n,
        "modal_per_coin": MODAL_AWAL,
        "total_modal": total_modal,
        "total_equity": total_equity,
        "total_realized_pl": total_realized_pl,
        "total_unrealized_pl": total_unrealized_pl,
        "total_pl": total_pl,
        "total_pl_pct": round(total_pl / total_modal * 100.0, 2) if total_modal else 0.0,
        "updated_ts": time.time(),
    }
