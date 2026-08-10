"""
auto_trade.py
=============

**Auto-trade uang sungguhan** di Indodax. Satu-satunya modul yang mengambil
keputusan beli/jual dengan uang asli; eksekusinya lewat `indodax_api`.

Aturan (sengaja sesederhana mungkin):

    pump NEW ENTRY  ->  beli  ->  pasang limit sell di harga_beli x (1+margin)

  * **New entry** = pump pada pair yang belum punya event "scanning" di
    `fomo_history`. Pump ulang selagi event lama masih dilacak diabaikan; kalau
    event lama sudah "done" (lewat `fomo_scan_keep_hours`), pump berikutnya
    dihitung baru lagi.
  * **Beli dilewati bila coin sudah dipegang** — dan itu ditanya ke Indodax,
    bukan ke state lokal. Lihat `holding()`.
  * **Tidak ada stop-loss, tidak ada time-cap, tidak ada batas posisi.** Kalau
    target margin tak pernah tersentuh, limit sell dibiarkan menggantung sampai
    user menjualnya manual.

Kenapa saldo API yang jadi sumber kebenaran, bukan `auto_trade.json`
--------------------------------------------------------------------
State lokal bisa salah dalam banyak cara yang semuanya berakhir dengan membeli
coin yang sudah dipegang: file terhapus saat reset `out/`, aplikasi mati di
antara order terkirim dan record tersimpan, dua device jalan bersamaan lewat
folder Drive yang sama, atau user menjual/membeli sendiri dari aplikasi
Indodax. Saldo bursa tidak punya mode gagal itu — ia definisi dari "yang gua
pegang". `balance_hold` ikut dijumlahkan, karena coin yang sedang jadi jaminan
limit sell tetap milik kita meski `balance`-nya nol.

`auto_trade.json` tetap ada, tapi perannya **catatan**: menghubungkan order id
beli↔jual, entry, target, dan hasil akhir untuk panel dashboard & P&L. Kalau
file itu hilang, bot tetap tidak akan salah beli — cuma riwayatnya yang hilang.

Mode DRY RUN (default ON)
-------------------------
`auto_trade_dry_run` menghitung dan mencatat semua keputusan tapi tidak pernah
mengirim order. Pembacaan saldo tetap dari API (kalau kredensial ada) supaya
logika "sudah pegang?" benar-benar teruji. Menyalakan modul ini tidak akan
pernah membelanjakan uang sebagai efek samping — live harus dinyalakan sendiri.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

import config
import costs
import indodax_api
import settings_store
from utils import format_idr, get_logger

log = get_logger("auto_trade")

_LOCK = threading.RLock()
_PATH = config.AUTO_TRADE_FILE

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
    positions = _data["positions"]
    if len(positions) > config.AUTO_TRADE_MAX:
        openp = [p for p in positions if p.get("status") == "open"]
        closed = [p for p in positions if p.get("status") != "open"]
        keep = closed[-(config.AUTO_TRADE_MAX - len(openp)):] if config.AUTO_TRADE_MAX > len(openp) else []
        _data["positions"] = keep + openp
    tmp = _PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_PATH)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _PATH)
    except OSError as exc:
        log.warning("Gagal simpan auto_trade: %s", exc)


_load()


# --------------------------------------------------------------------------- #
# Setting live
# --------------------------------------------------------------------------- #
def params() -> Dict[str, Any]:
    g = settings_store.get
    return {
        "enabled": bool(g("auto_trade_enabled", config.AUTO_TRADE_ENABLED)),
        "buy": bool(g("auto_trade_buy", config.AUTO_TRADE_BUY)),
        "sell": bool(g("auto_trade_sell", config.AUTO_TRADE_SELL)),
        "dry_run": bool(g("auto_trade_dry_run", config.AUTO_TRADE_DRY_RUN)),
        "margin_pct": float(g("auto_trade_margin_pct", config.AUTO_TRADE_MARGIN_PCT)),
        "margin_basis": str(g("auto_trade_margin_basis", config.AUTO_TRADE_MARGIN_BASIS)).lower(),
        "modal": float(g("auto_trade_modal_idr", config.AUTO_TRADE_MODAL_IDR)),
        "order_type": str(g("auto_trade_order_type", config.AUTO_TRADE_ORDER_TYPE)).lower(),
        "slip_pct": float(g("auto_trade_slip_pct", config.AUTO_TRADE_SLIP_PCT)),
        "max_spread_pct": float(g("auto_trade_max_spread_pct", config.AUTO_TRADE_MAX_SPREAD_PCT)),
        "dust_idr": float(g("auto_trade_dust_idr", config.AUTO_TRADE_DUST_IDR)),
        "min_price": float(g("auto_trade_min_price", config.AUTO_TRADE_MIN_PRICE)),
        "max_price": float(g("auto_trade_max_price", config.AUTO_TRADE_MAX_PRICE)),
        "min_vol_idr": float(g("auto_trade_min_vol_idr", config.AUTO_TRADE_MIN_VOL_IDR)),
        "min_depth_idr": float(g("auto_trade_min_depth_idr", config.AUTO_TRADE_MIN_DEPTH_IDR)),
        "repeat_buy": bool(g("auto_trade_repeat_buy", config.AUTO_TRADE_REPEAT_BUY)),
    }


def repeat_buy_enabled() -> bool:
    """Boleh beli pair yang sama berulang dalam satu pump?

    Dibaca `engine`/`main` untuk memutuskan apakah uji "new entry"
    (`fomo_history.is_scanning`) masih dipakai. Ditaruh di sini, bukan dibaca
    langsung dari settings di kedua entrypoint, supaya kebijakan "kapan boleh
    beli" tetap punya satu sumber yang terlihat.
    """
    return bool(params()["repeat_buy"])


def active() -> bool:
    """True bila modul boleh bekerja sama sekali (segmen ON + master switch ON)."""
    return settings_store.module_enabled("auto_trade") and params()["enabled"]


# --------------------------------------------------------------------------- #
# "Coin apa yang sedang dipegang?" — dijawab oleh Indodax, bukan file lokal
# --------------------------------------------------------------------------- #
_bal_lock = threading.Lock()
_bal_cache: Dict[str, float] = {}
_bal_ts = 0.0
_bal_err = ""


def balances(max_age: Optional[float] = None, force: bool = False) -> Dict[str, float]:
    """Saldo coin (bebas + hold) dari `getInfo`, di-cache singkat.

    Cache-nya pendek karena satu scan bisa memunculkan belasan pump sekaligus
    dan tiap keputusan beli menanyakan saldo; tanpa cache itu jadi belasan
    `getInfo` dalam sedetik.
    """
    global _bal_cache, _bal_ts, _bal_err
    ttl = config.AUTO_TRADE_BALANCE_TTL if max_age is None else max_age
    with _bal_lock:
        if not force and _bal_cache and (time.time() - _bal_ts) < ttl:
            return dict(_bal_cache)
    try:
        b = indodax_api.balances()
        _bal_err = ""
    except indodax_api.IndodaxAPIError as exc:
        _bal_err = str(exc)
        log.warning("Gagal baca saldo Indodax: %s", exc)
        raise
    with _bal_lock:
        _bal_cache = b
        _bal_ts = time.time()
        return dict(b)


def invalidate_balances() -> None:
    """Paksa `getInfo` berikutnya menembak API (dipanggil setelah order terkirim)."""
    global _bal_ts
    with _bal_lock:
        _bal_ts = 0.0


def balance_error() -> str:
    return _bal_err


def holding(pair: str, price: float, bals: Optional[Dict[str, float]] = None) -> bool:
    """True bila coin `pair` sedang dipegang di atas ambang debu.

    `price` dipakai untuk menilai saldo dalam rupiah — tanpa itu sisa 0,00001
    coin dari penjualan sebelumnya akan memblokir pair tsb selamanya.
    """
    sym = str(pair).strip().lower().split("_")[0]
    b = bals if bals is not None else balances()
    qty = float(b.get(sym, 0.0) or 0.0)
    if qty <= 0:
        return False
    nilai = qty * max(0.0, float(price or 0.0))
    return nilai >= params()["dust_idr"]


def held_pairs(prices: Optional[Dict[str, float]] = None) -> List[str]:
    """Simbol coin yang saldonya di atas debu (untuk panel dashboard).

    Tanpa `prices` ambang debu tidak bisa dinilai dalam rupiah, jadi semua saldo
    non-nol dikembalikan — pemanggil yang menyaring.
    """
    try:
        b = balances()
    except indodax_api.IndodaxAPIError:
        return []
    out = []
    for sym, qty in b.items():
        if sym == config.QUOTE_CURRENCY or qty <= 0:
            continue
        if prices:
            px = prices.get(f"{sym}_{config.QUOTE_CURRENCY}", 0.0)
            if px and qty * px < params()["dust_idr"]:
                continue
        out.append(sym)
    return sorted(out)


# --------------------------------------------------------------------------- #
# Harga target jual
# --------------------------------------------------------------------------- #
def target_price(entry_fill: float, p: Optional[Dict[str, Any]] = None,
                 spread_pct: float = 0.0) -> float:
    """Harga limit sell dari harga beli sesungguhnya.

    basis "gross": entry x (1 + margin/100) — apa adanya, ini yang terlihat di chart.
    basis "net"  : margin ditambah biaya pulang-pergi supaya margin% benar-benar
                   yang masuk kantong. Beli taker (0,3%) + jual maker (0%), jadi
                   tambahannya kecil, tapi tidak nol.
    """
    p = p or params()
    pct = p["margin_pct"]
    if p["margin_basis"] == "net":
        # exit_taker=False: limit sell yang menggantung di buku terisi sebagai MAKER.
        pct += costs.round_trip_pct(spread_pct, entry_taker=True, exit_taker=False)
    return float(entry_fill) * (1.0 + pct / 100.0)


# --------------------------------------------------------------------------- #
# Beli
# --------------------------------------------------------------------------- #
def on_new_pump(
    pair: str,
    display: str,
    price: float,
    fomo_pct: float = 0.0,
    fomo_vol_mult: float = 0.0,
    spread_pct: Optional[float] = None,
    vol_idr: Optional[float] = None,
    depth_idr: Optional[float] = None,
) -> Dict[str, Any]:
    """Titik masuk dari engine/main untuk SATU pump new entry.

    Kembalikan `{"ok": bool, "skipped": alasan, "position": ...}`. Tidak pernah
    melempar: kegagalan trade tidak boleh menjatuhkan siklus scan.
    """
    pair = str(pair).strip().lower()
    display = display or pair.upper().replace("_", "/")
    p = params()
    if not settings_store.module_enabled("auto_trade"):
        return {"ok": False, "skipped": "segmen auto_trade nonaktif"}
    if not p["enabled"]:
        return {"ok": False, "skipped": "auto-trade nonaktif"}
    if not p["buy"]:
        return {"ok": False, "skipped": "auto-buy nonaktif"}
    if not indodax_api.configured():
        log.error(
            "Auto-trade aktif tapi kredensial Indodax belum diset — %s dilewati. "
            "Isi env EWS_INDODAX_KEY/EWS_INDODAX_SECRET atau file %s.",
            display, indodax_api.CRED_FILE,
        )
        return {"ok": False, "skipped": "kredensial belum diset"}

    try:
        price = float(price)
    except (TypeError, ValueError):
        return {"ok": False, "skipped": "harga tidak valid"}
    if price <= 0:
        return {"ok": False, "skipped": "harga tidak valid"}

    # --- saringan "pump ini layak dibeli?" -------------------------------- #
    # Ditaruh SEBELUM `holding()` karena guard itu memanggil API saldo: pump
    # yang toh ditolak tidak perlu menghabiskan request. Lihat
    # config.AUTO_TRADE_MIN_PRICE untuk angka & alasannya.
    if p["min_price"] > 0 and price < p["min_price"]:
        log.info("Auto-trade lewati %s: harga %s di bawah band beli (min %s).",
                 display, format_idr(price), format_idr(p["min_price"]))
        return {"ok": False, "skipped": f"harga di bawah {format_idr(p['min_price'])}"}
    if p["max_price"] > 0 and price >= p["max_price"]:
        log.info("Auto-trade lewati %s: harga %s di atas band beli (maks %s).",
                 display, format_idr(price), format_idr(p["max_price"]))
        return {"ok": False, "skipped": f"harga di atas {format_idr(p['max_price'])}"}
    # Volume tidak terbaca -> JANGAN beli. Sama alasannya dengan guard saldo:
    # menganggap "berarti cukup likuid" membalik arti gate-nya persis saat kita
    # paling buta. Pemanggil selalu bisa mengisinya (scanner.pair_volume_24h).
    if p["min_vol_idr"] > 0:
        if vol_idr is None:
            log.warning("Auto-trade lewati %s: volume 24 jam tidak diketahui.", display)
            return {"ok": False, "skipped": "volume 24 jam tidak diketahui"}
        if float(vol_idr) < p["min_vol_idr"]:
            log.info("Auto-trade lewati %s: volume 24j %s di bawah minimum %s.",
                     display, format_idr(vol_idr), format_idr(p["min_vol_idr"]))
            return {"ok": False, "skipped": f"volume di bawah {format_idr(p['min_vol_idr'])}"}
    # Kedalaman buku: fail-closed dengan alasan yang sama seperti volume di atas.
    # Order beli di sini bertipe market secara default — buku yang tipis berarti
    # harga isi bisa jauh di atas harga sinyal, dan itu memakan target margin
    # sebelum posisinya sempat dibuka.
    if p["min_depth_idr"] > 0:
        if depth_idr is None or float(depth_idr) < 0:
            log.warning("Auto-trade lewati %s: kedalaman buku tidak diketahui.", display)
            return {"ok": False, "skipped": "kedalaman buku tidak diketahui"}
        if float(depth_idr) < p["min_depth_idr"]:
            log.info("Auto-trade lewati %s: depth %s di bawah minimum %s.",
                     display, format_idr(depth_idr), format_idr(p["min_depth_idr"]))
            return {"ok": False, "skipped": f"depth di bawah {format_idr(p['min_depth_idr'])}"}

    # --- guard tunggal: sudah pegang coin ini? (dari saldo Indodax) ---
    try:
        if holding(pair, price):
            log.info("Auto-trade lewati %s: coin sudah dipegang (saldo di atas debu).", display)
            return {"ok": False, "skipped": "sudah pegang coin ini"}
    except indodax_api.IndodaxAPIError as exc:
        # Saldo tidak terbaca -> TIDAK boleh beli. Menganggap "berarti belum
        # pegang" persis membalik arti guard-nya di saat kita paling buta.
        log.error("Auto-trade lewati %s: saldo tidak terbaca (%s).", display, exc)
        return {"ok": False, "skipped": f"saldo tidak terbaca: {exc}"}

    if p["max_spread_pct"] > 0 and spread_pct is not None and spread_pct > p["max_spread_pct"]:
        log.info("Auto-trade lewati %s: spread %.2f%% > batas %.2f%%.",
                 display, spread_pct, p["max_spread_pct"])
        return {"ok": False, "skipped": f"spread {spread_pct:.2f}% di atas batas"}

    modal = float(p["modal"])
    minimum = indodax_api.min_order_idr(pair)
    if minimum and modal < minimum:
        log.error("Auto-trade lewati %s: modal %s di bawah minimum order pair (%s).",
                  display, format_idr(modal), format_idr(minimum))
        return {"ok": False, "skipped": f"modal di bawah minimum {format_idr(minimum)}"}

    # --- cukup IDR? ---
    try:
        idr_saldo = float(balances().get(config.QUOTE_CURRENCY, 0.0) or 0.0)
    except indodax_api.IndodaxAPIError as exc:
        return {"ok": False, "skipped": f"saldo tidak terbaca: {exc}"}
    if not p["dry_run"] and idr_saldo < modal:
        log.warning("Auto-trade lewati %s: saldo IDR %s < modal %s.",
                    display, format_idr(idr_saldo), format_idr(modal))
        return {"ok": False, "skipped": f"saldo IDR kurang ({format_idr(idr_saldo)})"}

    return _buy(pair, display, price, modal, p, fomo_pct, fomo_vol_mult, spread_pct)


def _buy(pair, display, price, modal, p, fomo_pct, fomo_vol_mult, spread_pct) -> Dict[str, Any]:
    """Kirim order beli, tunggu isi, catat posisi, lalu pasang limit sell."""
    sp = float(spread_pct or 0.0)
    dry = p["dry_run"]
    now = time.time()

    if p["order_type"] == "limit":
        # Limit agresif di atas harga acuan: terisi seperti market tapi berplafon.
        limit_px = indodax_api.round_price(pair, price * (1.0 + (sp / 200.0) + p["slip_pct"] / 100.0))
        order_args = dict(order_type="limit", price=limit_px, idr=modal)
        est_fill = limit_px
    else:
        order_args = dict(order_type="market", idr=modal)
        est_fill = costs.fill_price(price, sp, "buy")

    coid = f"ews-b-{int(now)}-{pair.split('_')[0][:6]}"
    if dry:
        res = {"order_id": 0, "receive_" + pair.split("_")[0]: 0.0, "spend_rp": modal, "fee": 0.0}
        log.info("[DRY RUN] BELI %s %s @ %s (%s) — order TIDAK dikirim.",
                 display, format_idr(modal), format_idr(est_fill), p["order_type"])
    else:
        try:
            res = indodax_api.trade(pair, "buy", client_order_id=coid, **order_args)
        except indodax_api.IndodaxAPIError as exc:
            log.error("Auto-trade GAGAL beli %s: %s", display, exc)
            return {"ok": False, "skipped": f"order beli gagal: {exc}"}
        invalidate_balances()
        log.info("Auto-trade BELI %s — order_id=%s (%s %s)",
                 display, res.get("order_id"), p["order_type"], format_idr(modal))

    order_id = res.get("order_id")
    filled_qty, avg_px, spent = _resolve_buy_fill(pair, order_id, res, est_fill, modal, dry, p)

    if filled_qty <= 0:
        # Bukan cuma "gagal": kalau order sempat terkirim, uangnya mungkin sudah
        # keluar. Diamkan saja dan tidak akan pernah ada order jual untuk itu.
        if not dry:
            _notify_orphan(pair, display, order_id, modal)
        log.warning("Auto-trade %s: order beli tidak terisi sama sekali.", display)
        return {"ok": False, "skipped": "order beli tidak terisi / tidak terkonfirmasi"}

    tgt = indodax_api.round_price(pair, target_price(avg_px, p, sp))

    with _LOCK:
        _data["seq"] += 1
        pos = {
            "id": _data["seq"],
            "pair": pair,
            "display": display,
            "status": "open",
            "dry_run": dry,
            "buy_order_id": order_id,
            "buy_client_id": coid,
            "buy_order_type": p["order_type"],
            "entry": avg_px,               # harga isi rata-rata SEBENARNYA
            "entry_ref": price,            # harga acuan saat pump terdeteksi
            "entry_ts": now,
            "modal": spent,
            "qty": filled_qty,
            "spread_pct": round(sp, 4),
            "margin_pct": p["margin_pct"],
            "margin_basis": p["margin_basis"],
            "target": tgt,
            "sell_order_id": None,
            "sell_ts": None,
            "sell_error": "",
            "exit": None,
            "exit_ts": None,
            "exit_reason": "",
            "pnl": 0.0,
            "pnl_pct": 0.0,
            "pnl_net": 0.0,
            "pnl_net_pct": 0.0,
            "fomo_pct": round(float(fomo_pct or 0.0), 2),
            "fomo_vol_mult": round(float(fomo_vol_mult or 0.0), 1),
        }
        _data["positions"].append(pos)
        _save_locked()

    log.info(
        "Auto-trade posisi #%s %s: qty %.8f @ %s (modal %s) -> target jual %s (+%.2f%% %s)",
        pos["id"], display, filled_qty, format_idr(avg_px), format_idr(spent),
        format_idr(tgt), p["margin_pct"], p["margin_basis"],
    )

    if p["sell"]:
        place_sell(pos["id"])
    return {"ok": True, "position": _row(_get(pos["id"]) or pos)}


_ORPHANS: List[dict] = []


def _notify_orphan(pair, display, order_id, modal) -> None:
    """Catat order beli yang nasibnya tidak bisa dipastikan.

    Dibaca `summary()` supaya muncul di dashboard sebagai peringatan, bukan
    cuma tenggelam di app.log yang mungkin tidak dibaca siapa pun sampai
    rekonsiliasi bulan depan.
    """
    rec = {"pair": pair, "display": display, "order_id": order_id,
           "modal": modal, "ts": time.time()}
    with _LOCK:
        _ORPHANS.append(rec)
        del _ORPHANS[:-20]


def orphans() -> List[dict]:
    with _LOCK:
        return [dict(o) for o in _ORPHANS]


def _resolve_buy_fill(pair, order_id, res, est_fill, modal, dry, p):
    """Tentukan qty & harga isi rata-rata SEBENARNYA dari balasan API.

    Balasan `trade` sudah membawa `receive_<coin>` / `spend_rp` untuk market
    order, tapi untuk limit order isinya bisa bertahap — jadi kalau angkanya
    belum lengkap kita tanya `getOrder` sampai `AUTO_TRADE_FILL_TIMEOUT`.
    Yang dipakai selalu angka dari bursa, tidak pernah estimasi lokal, karena
    harga target jual dihitung dari sini.
    """
    sym = pair.split("_")[0]
    if dry:
        qty = (modal * (1 - costs.fee_pct(True) / 100.0)) / est_fill if est_fill > 0 else 0.0
        return qty, est_fill, modal

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    qty = _f(res.get(f"receive_{sym}"))
    spent = _f(res.get("spend_rp"))
    if qty > 0 and spent > 0:
        return qty, spent / qty, spent

    deadline = time.time() + config.AUTO_TRADE_FILL_TIMEOUT
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            last = indodax_api.get_order(pair, order_id)
        except indodax_api.IndodaxAPIError as exc:
            log.warning("getOrder %s gagal: %s", order_id, exc)
            continue
        order_rp = _f(last.get("order_rp"))
        remain_rp = _f(last.get("remain_rp"))
        spent = max(0.0, order_rp - remain_rp)
        qty = _f(last.get(f"receive_{sym}")) or _f(last.get(f"order_{sym}")) - _f(last.get(f"remain_{sym}"))
        status = str(last.get("status", "")).lower()
        if status == "filled" or (qty > 0 and remain_rp <= 0):
            break
        if status == "cancelled":
            break

    if qty > 0 and spent > 0:
        return qty, spent / qty, spent

    # Balasan tidak informatif. Jatuh ke SALDO COIN SESUNGGUHNYA — bukan selisih
    # terhadap cache, yang bisa kosong atau basi. Ini sah justru karena guard
    # pembelian: kita hanya sampai di sini kalau coin ini TIDAK dipegang di atas
    # ambang debu sebelum order dikirim, jadi apa pun yang ada di saldo sekarang
    # berasal dari order barusan.
    try:
        after = balances(force=True)
        saldo = float(after.get(sym, 0.0) or 0.0)
        if saldo > 0:
            spent = spent or modal
            log.warning(
                "Auto-trade %s: balasan order %s tidak memuat jumlah isi — qty diambil "
                "dari saldo (%.8f %s).", pair, order_id, saldo, sym,
            )
            return saldo, spent / saldo, spent
    except indodax_api.IndodaxAPIError as exc:
        log.error("Auto-trade %s: saldo pun tidak terbaca setelah order %s: %s",
                  pair, order_id, exc)

    log.error(
        "Auto-trade %s: TIDAK BISA memastikan isi order %s dan saldo coin nol "
        "(respons: %s / %s). Bila order ternyata terisi, coin akan terlihat di "
        "saldo dan pembelian berikutnya untuk pair ini otomatis terblokir — "
        "periksa manual di Indodax.", pair, order_id, res, last,
    )
    return 0.0, est_fill, modal


# --------------------------------------------------------------------------- #
# Jual (limit GTC menggantung di target)
# --------------------------------------------------------------------------- #
def place_sell(pos_id: int, price: Optional[float] = None) -> Dict[str, Any]:
    """Pasang limit sell untuk satu posisi. Idempotent: kalau sudah ada order
    jual aktif, tidak memasang yang kedua."""
    pos = _get(pos_id)
    if not pos:
        return {"ok": False, "error": "posisi tidak ditemukan"}
    if pos["status"] != "open":
        return {"ok": False, "error": "posisi sudah tertutup"}
    if pos.get("sell_order_id"):
        return {"ok": False, "error": "order jual sudah terpasang"}

    p = params()
    pair = pos["pair"]
    sym = pair.split("_")[0]
    px = indodax_api.round_price(pair, float(price or pos["target"]))

    # Qty yang dijual = minimum(qty tercatat, saldo nyata). Fee beli dipotong
    # dari coin yang diterima, jadi saldo bisa sedikit di bawah qty tercatat —
    # dan menjual lebih dari yang dimiliki pasti ditolak bursa.
    qty = float(pos["qty"])
    if not pos.get("dry_run"):
        try:
            saldo = float(balances(force=True).get(sym, 0.0) or 0.0)
            qty = min(qty, saldo)
        except indodax_api.IndodaxAPIError as exc:
            return {"ok": False, "error": f"saldo tidak terbaca: {exc}"}
    qty = indodax_api.round_volume(pair, qty)
    if qty <= 0:
        return {"ok": False, "error": "qty nol setelah pembulatan"}

    coid = f"ews-s-{int(time.time())}-{sym[:6]}"
    if pos.get("dry_run") or p["dry_run"]:
        log.info("[DRY RUN] JUAL %s %.8f @ %s (target +%.2f%%) — order TIDAK dikirim.",
                 pos["display"], qty, format_idr(px), pos["margin_pct"])
        oid = 0
    else:
        try:
            res = indodax_api.trade(pair, "sell", order_type="limit", price=px,
                                    coin_amount=qty, client_order_id=coid)
        except indodax_api.IndodaxAPIError as exc:
            log.error("Auto-trade GAGAL pasang jual %s: %s", pos["display"], exc)
            _patch(pos_id, sell_error=str(exc))
            return {"ok": False, "error": str(exc)}
        oid = res.get("order_id")
        invalidate_balances()
        log.info("Auto-trade JUAL terpasang %s: %.8f @ %s (order_id=%s)",
                 pos["display"], qty, format_idr(px), oid)

    _patch(pos_id, sell_order_id=oid, sell_client_id=coid, sell_ts=time.time(),
           sell_qty=qty, target=px, sell_error="")
    return {"ok": True, "order_id": oid, "price": px, "qty": qty}


def cancel_sell(pos_id: int) -> Dict[str, Any]:
    """Batalkan order jual yang menggantung (posisi tetap terbuka)."""
    pos = _get(pos_id)
    if not pos or not pos.get("sell_order_id"):
        return {"ok": False, "error": "tidak ada order jual aktif"}
    if not pos.get("dry_run"):
        try:
            indodax_api.cancel_order(pos["pair"], pos["sell_order_id"], "sell")
        except indodax_api.IndodaxAPIError as exc:
            return {"ok": False, "error": str(exc)}
        invalidate_balances()
    _patch(pos_id, sell_order_id=None, sell_ts=None)
    log.info("Auto-trade batalkan order jual %s.", pos["display"])
    return {"ok": True}


def sell_now(pos_id: int) -> Dict[str, Any]:
    """Jual sisa posisi di harga pasar sekarang (tombol manual di dashboard).

    Bukan bagian dari strategi otomatis — aturannya memang membiarkan posisi
    menggantung — tapi user butuh jalan keluar tanpa membuka aplikasi Indodax.
    """
    pos = _get(pos_id)
    if not pos:
        return {"ok": False, "error": "posisi tidak ditemukan"}
    if pos["status"] != "open":
        return {"ok": False, "error": "posisi sudah tertutup"}
    if pos.get("sell_order_id"):
        c = cancel_sell(pos_id)
        if not c["ok"]:
            return {"ok": False, "error": f"gagal batalkan order jual: {c['error']}"}
    pair, sym = pos["pair"], pos["pair"].split("_")[0]
    qty = float(pos["qty"])
    if not pos.get("dry_run"):
        try:
            qty = min(qty, float(balances(force=True).get(sym, 0.0) or 0.0))
        except indodax_api.IndodaxAPIError as exc:
            return {"ok": False, "error": f"saldo tidak terbaca: {exc}"}
    qty = indodax_api.round_volume(pair, qty)
    if qty <= 0:
        return {"ok": False, "error": "qty nol"}
    if pos.get("dry_run"):
        log.info("[DRY RUN] JUAL MARKET %s %.8f — order TIDAK dikirim.", pos["display"], qty)
        return {"ok": True, "dry_run": True}
    try:
        indodax_api.trade(pair, "sell", order_type="market", coin_amount=qty)
    except indodax_api.IndodaxAPIError as exc:
        return {"ok": False, "error": str(exc)}
    invalidate_balances()
    log.info("Auto-trade jual market manual %s (%.8f).", pos["display"], qty)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Sinkronisasi: apakah limit sell sudah terisi? (ditanya ke API)
# --------------------------------------------------------------------------- #
def sync(prices: Optional[Dict[str, float]] = None) -> List[dict]:
    """Periksa status tiap posisi terbuka lewat `getOrder`. Kembalikan posisi
    yang BARU tertutup pada siklus ini (untuk notifikasi Telegram)."""
    if not active():
        return []
    closed: List[dict] = []
    for pos in open_positions():
        pid = pos["id"]
        if pos.get("dry_run"):
            # Tanpa order sungguhan, penutupan disimulasikan dari harga terkini
            # supaya panel dry-run tetap memperlihatkan apa yang AKAN terjadi.
            px = (prices or {}).get(pos["pair"])
            if px and pos.get("target") and float(px) >= float(pos["target"]):
                closed.append(_close(pid, float(pos["target"]), "target_dry"))
            continue
        oid = pos.get("sell_order_id")
        if not oid:
            # Posisi terbuka tanpa order jual: coba pasang lagi (mis. gagal
            # sebelumnya karena saldo belum settle).
            if params()["sell"]:
                place_sell(pid)
            continue
        try:
            order = indodax_api.get_order(pos["pair"], oid)
        except indodax_api.IndodaxAPIError as exc:
            log.warning("Auto-trade sync %s gagal: %s", pos["display"], exc)
            continue
        status = str(order.get("status", "")).lower()
        if status == "filled":
            px = _f(order.get("price")) or float(pos["target"])
            got = _f(order.get("receive_idr"))
            closed.append(_close(pid, px, "target", proceeds=got or None))
        elif status == "cancelled":
            # Dibatalkan dari aplikasi Indodax oleh user — hormati, jangan
            # diam-diam memasang ulang. Posisi jadi "manual".
            _patch(pid, sell_order_id=None, exit_reason="sell_cancelled")
            log.info("Auto-trade %s: order jual dibatalkan di luar bot.", pos["display"])
    return closed


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _close(pos_id: int, price: float, reason: str, proceeds: Optional[float] = None) -> dict:
    with _LOCK:
        for pos in _data["positions"]:
            if pos["id"] != pos_id:
                continue
            modal = float(pos.get("modal") or 0.0)
            qty = float(pos.get("qty") or 0.0)
            gross_out = proceeds if proceeds is not None else qty * price
            # Jual lewat limit yang menggantung = MAKER (fee 0% di Indodax).
            rt = costs.round_trip(modal, pos["entry"], price, pos.get("spread_pct", 0.0),
                                  entry_taker=True, exit_taker=False)
            pos["status"] = "closed"
            pos["exit"] = price
            pos["exit_ts"] = time.time()
            pos["exit_reason"] = reason
            pos["proceeds"] = gross_out
            pos["pnl"] = gross_out - modal if proceeds is not None else rt["pnl_gross"]
            pos["pnl_pct"] = round(pos["pnl"] / modal * 100.0, 2) if modal else 0.0
            pos["pnl_net"] = rt["pnl_net"] if proceeds is None else gross_out - modal
            pos["pnl_net_pct"] = round(pos["pnl_net"] / modal * 100.0, 2) if modal else 0.0
            _save_locked()
            log.info("Auto-trade TUTUP %s @ %s (%s) -> %s (%.2f%%)",
                     pos["display"], format_idr(price), reason,
                     format_idr(pos["pnl_net"]), pos["pnl_net_pct"])
            return dict(pos)
    return {}


# --------------------------------------------------------------------------- #
# Akses state
# --------------------------------------------------------------------------- #
def _get(pos_id: int) -> Optional[dict]:
    with _LOCK:
        for p in _data["positions"]:
            if p["id"] == int(pos_id):
                return dict(p)
    return None


def _patch(pos_id: int, **fields) -> None:
    with _LOCK:
        for p in _data["positions"]:
            if p["id"] == int(pos_id):
                p.update(fields)
                _save_locked()
                return


def open_positions() -> List[dict]:
    with _LOCK:
        return [dict(p) for p in _data["positions"] if p["status"] == "open"]


def open_pairs() -> List[str]:
    with _LOCK:
        return sorted({p["pair"] for p in _data["positions"] if p["status"] == "open"})


def clear_closed() -> int:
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
def _row(pos: dict, price: Optional[float] = None) -> dict:
    entry = float(pos.get("entry") or 0.0)
    last = float(price or pos.get("exit") or entry)
    modal = float(pos.get("modal") or 0.0)
    if pos["status"] == "open":
        rt = costs.round_trip(modal, entry, last, pos.get("spread_pct", 0.0),
                              entry_taker=True, exit_taker=False)
        pnl, pnl_pct = rt["pnl_gross"], rt["pnl_gross_pct"]
        pnl_net, pnl_net_pct = rt["pnl_net"], rt["pnl_net_pct"]
    else:
        pnl, pnl_pct = pos.get("pnl", 0.0), pos.get("pnl_pct", 0.0)
        pnl_net, pnl_net_pct = pos.get("pnl_net", 0.0), pos.get("pnl_net_pct", 0.0)
    tgt = float(pos.get("target") or 0.0)
    return {
        "id": pos["id"],
        "pair": pos["pair"],
        "display": pos["display"],
        "status": pos["status"],
        "dry_run": bool(pos.get("dry_run")),
        "entry": format_idr(entry),
        "entry_raw": entry,
        "entry_ref": format_idr(pos.get("entry_ref") or entry),
        "entry_ts": pos.get("entry_ts"),
        "qty": pos.get("qty", 0.0),
        "modal": round(modal),
        "target": format_idr(tgt),
        "target_raw": tgt,
        "margin_pct": pos.get("margin_pct", 0.0),
        "margin_basis": pos.get("margin_basis", "gross"),
        "last": format_idr(last),
        "last_raw": last,
        "to_target_pct": round((tgt - last) / last * 100.0, 2) if last and tgt else 0.0,
        "buy_order_id": pos.get("buy_order_id"),
        "sell_order_id": pos.get("sell_order_id"),
        "sell_error": pos.get("sell_error", ""),
        "exit": format_idr(pos["exit"]) if pos.get("exit") else "—",
        "exit_ts": pos.get("exit_ts"),
        "exit_reason": pos.get("exit_reason", ""),
        "pnl": round(pnl),
        "pnl_pct": round(pnl_pct, 2),
        "pnl_net": round(pnl_net),
        "pnl_net_pct": round(pnl_net_pct, 2),
        "spread_pct": round(float(pos.get("spread_pct", 0.0)), 2),
        "fomo_pct": pos.get("fomo_pct", 0.0),
        "fomo_vol_mult": pos.get("fomo_vol_mult", 0.0),
    }


def summary(prices: Optional[Dict[str, float]] = None) -> dict:
    p = params()
    with _LOCK:
        positions = [dict(x) for x in _data["positions"]]
    prices = prices or {}
    rows = [_row(x, prices.get(x["pair"])) for x in positions]
    open_rows = [r for r in rows if r["status"] == "open"]
    closed_rows = [r for r in rows if r["status"] == "closed"]
    open_rows.sort(key=lambda r: r["entry_ts"] or 0, reverse=True)
    closed_rows.sort(key=lambda r: r["exit_ts"] or 0, reverse=True)

    wins = sum(1 for r in closed_rows if r["pnl_net"] > 0)
    idr_saldo = None
    held: List[str] = []
    err = ""
    if indodax_api.configured():
        try:
            b = balances()
            idr_saldo = float(b.get(config.QUOTE_CURRENCY, 0.0) or 0.0)
            held = sorted(s for s, q in b.items() if s != config.QUOTE_CURRENCY and q > 0)
        except indodax_api.IndodaxAPIError as exc:
            err = str(exc)

    return {
        "open": open_rows,
        "closed": closed_rows[:80],
        "open_count": len(open_rows),
        "closed_count": len(closed_rows),
        "realized_net": round(sum(r["pnl_net"] for r in closed_rows)),
        "unrealized_net": round(sum(r["pnl_net"] for r in open_rows)),
        "modal_open": round(sum(r["modal"] for r in open_rows)),
        "wins": wins,
        "losses": len(closed_rows) - wins,
        "win_rate": round(wins / len(closed_rows) * 100.0, 1) if closed_rows else 0.0,
        "enabled": p["enabled"],
        "buy": p["buy"],
        "sell": p["sell"],
        "dry_run": p["dry_run"],
        "margin_pct": p["margin_pct"],
        "margin_basis": p["margin_basis"],
        "modal": p["modal"],
        "order_type": p["order_type"],
        "configured": indodax_api.configured(),
        "cred_source": indodax_api.credential_source(),
        "idr_balance": idr_saldo,
        "held_coins": held,
        "orphans": orphans(),
        "balance_error": err or balance_error(),
        "updated_ts": time.time(),
    }


def status_text() -> str:
    """Ringkasan untuk command Telegram /autotrade."""
    if not settings_store.module_enabled("auto_trade"):
        return "🤖 <b>Auto-trade</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."
    s = summary()
    if not s["configured"]:
        return ("🤖 <b>Auto-trade</b>: kredensial Indodax belum diset.\n"
                f"<i>Isi env EWS_INDODAX_KEY/EWS_INDODAX_SECRET atau file "
                f"{indodax_api.CRED_FILE}.</i>")
    head = "🟢 AKTIF" if s["enabled"] else "🔴 NONAKTIF"
    mode = "🧪 DRY RUN (tidak ada order dikirim)" if s["dry_run"] else "💰 <b>LIVE — uang sungguhan</b>"
    lines = [
        f"🤖 <b>Auto-trade</b> — {head}",
        f"{mode}",
        f"Beli {'ON' if s['buy'] else 'OFF'} · jual {'ON' if s['sell'] else 'OFF'} · "
        f"target +{s['margin_pct']:g}% ({s['margin_basis']}) · modal {format_idr(s['modal'])}",
    ]
    if s["idr_balance"] is not None:
        lines.append(f"Saldo IDR: <b>{format_idr(s['idr_balance'])}</b>")
    if s["balance_error"]:
        lines.append(f"⚠️ {s['balance_error']}")
    lines.append(
        f"Posisi terbuka: <b>{s['open_count']}</b> · realized "
        f"<b>{'+' if s['realized_net'] >= 0 else ''}{format_idr(s['realized_net'])}</b>"
        + (f" · WR {s['win_rate']}%" if s["closed_count"] else "")
    )
    for r in s["open"][:10]:
        lines.append(
            f"• <b>{r['display']}</b> entry {r['entry']} → target {r['target']} "
            f"(+{r['margin_pct']:g}%) · sekarang {r['last']} "
            f"({'+' if r['pnl_net_pct'] >= 0 else ''}{r['pnl_net_pct']}%)"
        )
    return "\n".join(lines)


def format_buy(pos_row: dict) -> str:
    tag = "🧪 <i>DRY RUN</i>\n" if pos_row.get("dry_run") else ""
    return (
        f"{tag}🛒 <b>AUTO-BUY</b> — {pos_row['display']}\n"
        f"Entry <b>{pos_row['entry']}</b> · modal {format_idr(pos_row['modal'])}\n"
        f"Limit sell dipasang di <b>{pos_row['target']}</b> "
        f"(+{pos_row['margin_pct']:g}% {pos_row['margin_basis']})\n"
        f"<i>pump +{pos_row['fomo_pct']:.1f}% · vol {pos_row['fomo_vol_mult']:.1f}×</i>"
    )


def format_close(pos: dict) -> str:
    row = _row(pos)
    tag = "🧪 <i>DRY RUN</i>\n" if row["dry_run"] else ""
    up = row["pnl_net"] >= 0
    sign = "+" if up else ""
    return (
        f"{tag}{'🟢💰' if up else '🔴'} <b>AUTO-SELL TERISI</b> — {row['display']}\n"
        f"Entry {row['entry']} → Exit {row['exit']}\n"
        f"<b>P&amp;L bersih:</b> {sign}{format_idr(row['pnl_net'])} "
        f"({sign}{row['pnl_net_pct']}%)\n"
        f"<i>jual sebagai maker (fee 0%) · beli taker {costs.FEE_TAKER_PCT:.1f}%</i>"
    )
