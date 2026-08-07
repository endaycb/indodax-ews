"""
costs.py
========

**Model biaya transaksi** — satu sumber kebenaran untuk "berapa yang benar-benar
sampai ke kantong", dipakai bersama oleh `fomo_sim`, `paper_trade`, `backtest`,
dan `run_ablation`.

Kenapa modul sendiri: sebelum ini P&L dihitung KOTOR di tiga tempat berbeda
(simulator dashboard, backtest, ablation) dengan asumsi biaya yang beda-beda —
`fomo_sim` tidak memotong apa-apa, `backtest` cuma memotong `2 × fee_pct` dan
mengabaikan spread. Untuk trade horizon 30 menit yang cuannya berkisar ±2%,
biaya bukan koreksi kecil: fee pulang-pergi 0,6% + spread 1,5% memakan seluruh
distribusi kemenangan. Angka kotor bukan sekadar kurang teliti — arahnya bisa
terbalik dari kenyataan.

Dua komponen:

1. **Fee bursa** — persentase dari nilai transaksi, dipungut di tiap sisi.
   Default mengikuti tarif spot IDR Indodax (taker 0,3%, maker 0%). Ini bisa
   berubah dan berbeda per level akun, jadi WAJIB bisa dioverride lewat env
   (`EWS_FEE_TAKER_PCT` / `EWS_FEE_MAKER_PCT`) — cek tarif akunmu sendiri,
   jangan percaya default ini.

2. **Spread** — selisih bid/ask. Harga yang kita catat (`last`) diperlakukan
   sebagai ~mid, jadi market-buy membayar setengah spread di atasnya dan
   market-sell menerima setengah spread di bawahnya. Pulang-pergi = satu
   spread penuh. Ini asumsi yang bisa salah di dua arah (bila `last` kebetulan
   sudah mencetak di ask, entry-nya tidak semahal itu), tapi jauh lebih dekat
   ke kenyataan daripada mengabaikannya.

Yang **tidak** dimodelkan: slippage karena ukuran order menembus beberapa level
order book, dan pergerakan harga antara sinyal dan eksekusi. Keduanya menambah
biaya, tidak mengurangi — jadi angka dari modul ini tetap sisi optimis.
"""

from __future__ import annotations

import os
from typing import Dict


def _get_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Tarif spot IDR Indodax per dokumentasi publik: taker 0,3%, maker 0%. Verifikasi
# untuk akunmu sendiri — override lewat env bila berbeda.
FEE_TAKER_PCT: float = _get_float("EWS_FEE_TAKER_PCT", 0.3)
FEE_MAKER_PCT: float = _get_float("EWS_FEE_MAKER_PCT", 0.0)


def fee_pct(taker: bool = True) -> float:
    """Fee satu sisi (%) sesuai jenis order."""
    return FEE_TAKER_PCT if taker else FEE_MAKER_PCT


def half_spread_pct(spread_pct: float) -> float:
    """Bagian spread yang ditanggung SATU sisi transaksi (%)."""
    try:
        return max(0.0, float(spread_pct)) / 2.0
    except (TypeError, ValueError):
        return 0.0


def spread_cost_pct(
    spread_pct: float,
    entry_taker: bool = True,
    exit_taker: bool = True,
) -> float:
    """Spread yang benar-benar dibayar satu siklus (%), tergantung sisi mana
    yang **menyeberangi** buku.

    Hanya order TAKER yang membayar spread: ia mengambil harga lawan. Order
    MAKER menaruh harga sendiri dan menunggu didatangi, jadi ia dieksekusi
    tepat di harganya — nol biaya spread.

    Konsekuensinya untuk strategi "beli market, jual limit di target": yang
    dibayar cuma SETENGAH spread (sisi beli), bukan satu spread penuh. Pada
    pump dengan spread 3% itu selisih 1,5pp — di target 10% berarti beda antara
    +8,0% dan +9,5% bersih, dan sebelumnya ia diam-diam dihitung sebagai yang
    pertama.
    """
    hs = half_spread_pct(spread_pct)
    return hs * ((1.0 if entry_taker else 0.0) + (1.0 if exit_taker else 0.0))


def fill_price(price: float, spread_pct: float, side: str) -> float:
    """Harga eksekusi realistis dari harga acuan (~mid).

    `side` = "buy" (bayar setengah spread di atas) | "sell" (terima setengah
    spread di bawah).
    """
    try:
        price = float(price)
    except (TypeError, ValueError):
        return 0.0
    hs = half_spread_pct(spread_pct) / 100.0
    return price * (1.0 + hs) if str(side).lower() == "buy" else price * (1.0 - hs)


def round_trip_pct(
    spread_pct: float = 0.0,
    entry_taker: bool = True,
    exit_taker: bool = True,
) -> float:
    """Total biaya pulang-pergi dalam persen notional (fee dua sisi + spread penuh).

    Pendekatan ruang-persen: cukup akurat untuk membandingkan strategi di
    backtest. Untuk angka rupiah yang ditampilkan ke user pakai `round_trip()`
    yang menghitung eksak.

    Spread dihitung per sisi yang menyeberangi buku (lihat `spread_cost_pct`):
    dua sisi taker = satu spread penuh (perilaku default, tidak berubah), satu
    sisi maker = setengah spread saja.
    """
    return (
        fee_pct(entry_taker)
        + fee_pct(exit_taker)
        + spread_cost_pct(spread_pct, entry_taker, exit_taker)
    )


def net_pct(
    gross_pct: float,
    spread_pct: float = 0.0,
    entry_taker: bool = True,
    exit_taker: bool = True,
) -> float:
    """P&L bersih (%) dari P&L kotor (%) setelah seluruh biaya."""
    return float(gross_pct) - round_trip_pct(spread_pct, entry_taker, exit_taker)


def round_trip(
    modal: float,
    entry_price: float,
    exit_price: float,
    spread_pct: float = 0.0,
    entry_taker: bool = True,
    exit_taker: bool = True,
) -> Dict[str, float]:
    """Hitung EKSAK satu siklus beli→jual dengan modal IDR tetap.

    Alur uangnya persis seperti di bursa: fee beli dipotong dari IDR yang
    dibelanjakan (jadi coin yang diterima lebih sedikit), fee jual dipotong dari
    IDR yang diterima. Karena itu fee sisi jual dihitung atas nilai KELUAR, bukan
    atas modal — beda kecil, tapi ini satu-satunya tempat di kode yang
    menampilkan rupiah ke user, jadi biar tidak ada aproksimasi di sini.

    Kembalikan dict: harga isi, qty, nilai, pnl kotor/bersih (IDR & %), rincian biaya.
    """
    try:
        modal = float(modal)
        entry_price = float(entry_price)
        exit_price = float(exit_price)
    except (TypeError, ValueError):
        return _empty_round_trip()
    if modal <= 0 or entry_price <= 0 or exit_price <= 0:
        return _empty_round_trip()

    f_in = fee_pct(entry_taker) / 100.0
    f_out = fee_pct(exit_taker) / 100.0
    # Hanya sisi TAKER yang menyeberangi buku dan membayar setengah spread.
    # Limit sell yang menggantung (maker) terisi TEPAT di harganya.
    ef = fill_price(entry_price, spread_pct, "buy") if entry_taker else float(entry_price)
    xf = fill_price(exit_price, spread_pct, "sell") if exit_taker else float(exit_price)
    if ef <= 0:
        return _empty_round_trip()

    fee_in_idr = modal * f_in
    qty = (modal - fee_in_idr) / ef
    gross_out = qty * xf
    fee_out_idr = gross_out * f_out
    proceeds = gross_out - fee_out_idr

    pnl_net = proceeds - modal
    # Pembanding "kalau tidak ada biaya sama sekali": modal penuh pada harga acuan.
    pnl_gross = modal * (exit_price - entry_price) / entry_price

    return {
        "entry_fill": ef,
        "exit_fill": xf,
        "qty": qty,
        "proceeds": proceeds,
        "fee_in_idr": fee_in_idr,
        "fee_out_idr": fee_out_idr,
        "spread_idr": max(0.0, pnl_gross - pnl_net - fee_in_idr - fee_out_idr),
        "cost_idr": max(0.0, pnl_gross - pnl_net),
        "pnl_gross": pnl_gross,
        "pnl_gross_pct": (exit_price - entry_price) / entry_price * 100.0,
        "pnl_net": pnl_net,
        "pnl_net_pct": pnl_net / modal * 100.0,
    }


def _empty_round_trip() -> Dict[str, float]:
    return {
        "entry_fill": 0.0, "exit_fill": 0.0, "qty": 0.0, "proceeds": 0.0,
        "fee_in_idr": 0.0, "fee_out_idr": 0.0, "spread_idr": 0.0, "cost_idr": 0.0,
        "pnl_gross": 0.0, "pnl_gross_pct": 0.0, "pnl_net": 0.0, "pnl_net_pct": 0.0,
    }


def breakeven_pct(
    spread_pct: float = 0.0,
    entry_taker: bool = True,
    exit_taker: bool = True,
) -> float:
    """Kenaikan harga (%) yang dibutuhkan cuma untuk balik modal.

    Angka ini yang paling berguna dipajang di UI: kalau breakeven-nya 2,1%
    sementara trailing stop memotong di +2%, strateginya rugi secara struktural
    sebelum satu pun prediksi arah dibuat.
    """
    return round_trip_pct(spread_pct, entry_taker, exit_taker)


def describe() -> str:
    """Satu baris ringkasan asumsi biaya (untuk log & panel dashboard)."""
    return (
        f"fee taker {FEE_TAKER_PCT:.2f}%/sisi · maker {FEE_MAKER_PCT:.2f}%/sisi · "
        f"spread ditanggung penuh pulang-pergi"
    )
