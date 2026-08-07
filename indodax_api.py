"""
indodax_api.py
==============

Klien **API privat Indodax (TAPI)** — satu-satunya modul di repo ini yang
memakai kredensial dan bisa memindahkan uang sungguhan.

Seluruh sisa aplikasi memakai endpoint publik tanpa API key (lihat `scanner.py`).
Modul ini sengaja dipisah total supaya batas itu tetap terlihat: kalau sebuah
modul tidak mengimpor `indodax_api`, modul itu tidak mungkin mengirim order.

Protokol (dari btcid/indodax-official-api-docs, Private-RestAPI.md):

    POST https://indodax.com/tapi
    Header:  Key  = <api key>
             Sign = HMAC-SHA512(body_form_encoded, <api secret>) hex
    Body  :  method=<...>&timestamp=<epoch_ms>&recvWindow=<ms>&<param lain>
    Balasan: {"success":1,"return":{...}} atau {"success":0,"error":"..."}

**Sign dihitung atas body yang PERSIS dikirim**, jadi body dirakit sekali
sebagai string terurut lalu string yang sama itu yang ditandatangani dan
dikirim — bukan dict yang di-encode ulang oleh requests. Encoding ulang bisa
mengubah urutan atau escaping dan membuat tanda tangan tidak cocok.

Kredensial
----------
Dibaca dari (urutan prioritas):

  1. env `EWS_INDODAX_KEY` / `EWS_INDODAX_SECRET`
  2. file JSON `indodax_api.json` di sebelah exe/repo:
     `{"key": "...", "secret": "..."}`

**Tidak pernah dari `settings.json`.** File itu ikut diunggah ke Google Drive
oleh `cloud_sync` (lihat `config.GDRIVE_SYNC_FILES`), jadi menaruh secret di
sana berarti menyalin kunci penarikan dana ke penyimpanan cloud pihak ketiga.
`indodax_api.json` ada di `.gitignore` dan tidak ikut daftar sync.

Catatan permission API key: untuk bot ini cukup **view + trade**. JANGAN
aktifkan permission `withdraw` pada key yang dipakai di sini — tidak ada satu
pun kode di modul ini yang memanggil `withdrawCoin`, dan key tanpa permission
itu membuat kebocoran kunci jauh lebih tidak fatal.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

import config
from utils import build_session, get_logger, record_trade_result

log = get_logger("indodax_api")

TAPI_URL: str = os.getenv("EWS_TAPI_URL", "https://indodax.com/tapi")
PAIRS_URL: str = os.getenv("EWS_PAIRS_URL", "https://indodax.com/api/pairs")

# Berapa lama (ms) request dianggap masih sah oleh server sejak `timestamp`.
RECV_WINDOW_MS: int = int(os.getenv("EWS_TAPI_RECV_WINDOW", "5000"))
# Nama file kredensial lokal (di sebelah exe; lihat launcher.py yang chdir).
CRED_FILE: str = os.getenv("EWS_INDODAX_CRED_FILE", "indodax_api.json")


class IndodaxAPIError(RuntimeError):
    """Balasan `success: 0` dari TAPI, atau kegagalan transport."""

    def __init__(self, message: str, code: str = "", method: str = ""):
        super().__init__(message)
        self.code = code
        self.method = method


# --------------------------------------------------------------------------- #
# Kredensial
# --------------------------------------------------------------------------- #
_cred_lock = threading.Lock()
_cred: Optional[Dict[str, str]] = None


def _load_cred() -> Dict[str, str]:
    """Baca kredensial (env menang atas file). Hasilnya di-cache di memori."""
    global _cred
    with _cred_lock:
        if _cred is not None:
            return _cred
        key = (os.getenv("EWS_INDODAX_KEY") or "").strip()
        secret = (os.getenv("EWS_INDODAX_SECRET") or "").strip()
        src = "env"
        if not (key and secret) and os.path.exists(CRED_FILE):
            try:
                with open(CRED_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                key = str(raw.get("key", "")).strip() or key
                secret = str(raw.get("secret", "")).strip() or secret
                src = CRED_FILE
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
                log.error("Gagal baca %s: %s", CRED_FILE, exc)
        _cred = {"key": key, "secret": secret, "source": src if (key and secret) else ""}
        if key and secret:
            log.info("Kredensial Indodax dimuat dari %s (key ...%s).", src, key[-4:])
        return _cred


def configured() -> bool:
    """True bila key & secret tersedia. Dipakai sebagai gate sebelum apa pun."""
    c = _load_cred()
    return bool(c["key"] and c["secret"])


def credential_source() -> str:
    """'env' / nama file / '' bila belum diset — untuk ditampilkan di dashboard."""
    return _load_cred()["source"]


def reload_credentials() -> bool:
    """Buang cache kredensial & baca ulang (dipakai tombol dashboard setelah
    file diisi, supaya tidak perlu restart aplikasi)."""
    global _cred
    with _cred_lock:
        _cred = None
    return configured()


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #
_session: Optional[requests.Session] = None
_session_lock = threading.Lock()

# Pacer khusus endpoint privat, terpisah dari pacer scan publik di utils.
# Indodax membatasi 20 request trade/detik per akun+pair; kita jauh di bawahnya,
# tapi jarak minimum ini mencegah loop yang salah membanjiri endpoint order.
_call_lock = threading.Lock()
_last_call_ts = 0.0
MIN_CALL_INTERVAL: float = float(os.getenv("EWS_TAPI_MIN_INTERVAL", "0.25"))


def _get_session() -> requests.Session:
    global _session
    with _session_lock:
        if _session is None:
            _session = build_session()
        return _session


def _nonce_ms() -> int:
    """Timestamp milidetik yang dijamin naik secara monoton dalam satu proses.

    Dua order yang dikirim dalam milidetik yang sama akan memakai timestamp
    identik; Indodax menolaknya sebagai replay. Penghitung ini memaksa maju.
    """
    global _last_ts_ms
    with _call_lock:
        ts = int(time.time() * 1000)
        if ts <= _last_ts_ms:
            ts = _last_ts_ms + 1
        _last_ts_ms = ts
        return ts


_last_ts_ms = 0


def call(method: str, **params: Any) -> Dict[str, Any]:
    """Panggil satu method TAPI. Kembalikan isi `return`, atau lempar IndodaxAPIError."""
    cred = _load_cred()
    if not (cred["key"] and cred["secret"]):
        raise IndodaxAPIError(
            f"Kredensial Indodax belum diset (env EWS_INDODAX_KEY/EWS_INDODAX_SECRET "
            f"atau file {CRED_FILE}).",
            code="no_credentials", method=method,
        )

    body: Dict[str, Any] = {"method": method}
    for k, v in params.items():
        if v is not None:
            body[k] = v
    body["timestamp"] = _nonce_ms()
    body["recvWindow"] = RECV_WINDOW_MS

    # String yang ditandatangani HARUS identik dengan yang dikirim.
    payload = urlencode(body)
    sign = hmac.new(
        cred["secret"].encode("utf-8"), payload.encode("utf-8"), hashlib.sha512
    ).hexdigest()
    headers = {
        "Key": cred["key"],
        "Sign": sign,
        "Content-Type": "application/x-www-form-urlencoded",
    }

    global _last_call_ts
    with _call_lock:
        wait = _last_call_ts + MIN_CALL_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call_ts = time.monotonic()

    try:
        resp = _get_session().post(
            TAPI_URL, data=payload, headers=headers, timeout=config.HTTP_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 - catat lalu bungkus
        record_trade_result(False, f"{type(exc).__name__}: {exc}")
        raise IndodaxAPIError(f"{method}: {type(exc).__name__}: {exc}", method=method) from exc

    if not isinstance(data, dict) or data.get("success") != 1:
        err = (data or {}).get("error", "balasan tidak dikenal")
        code = str((data or {}).get("error_code", ""))
        record_trade_result(False, f"{method}: {err}")
        raise IndodaxAPIError(f"{method}: {err}", code=code, method=method)

    record_trade_result(True)
    return data.get("return", {}) or {}


# --------------------------------------------------------------------------- #
# Method yang dipakai bot
# --------------------------------------------------------------------------- #
def get_info() -> Dict[str, Any]:
    """Saldo + saldo tertahan. Inilah SUMBER KEBENARAN 'coin apa yang dipegang'."""
    return call("getInfo")


def balances() -> Dict[str, float]:
    """{simbol_coin: saldo_total} — saldo bebas + yang tertahan di order terbuka.

    `balance_hold` WAJIB ikut dijumlahkan: begitu limit sell dipasang, coin-nya
    pindah ke hold dan `balance` jadi 0. Tanpa ini bot akan mengira coin sudah
    tidak dipegang lalu membeli lagi pada pump berikutnya — persis kondisi yang
    aturannya melarang.
    """
    info = get_info()
    out: Dict[str, float] = {}
    for field in ("balance", "balance_hold"):
        for sym, val in (info.get(field) or {}).items():
            try:
                out[str(sym).lower()] = out.get(str(sym).lower(), 0.0) + float(val)
            except (TypeError, ValueError):
                continue
    return out


def trade(
    pair: str,
    side: str,
    order_type: str = "limit",
    price: Optional[float] = None,
    idr: Optional[float] = None,
    coin_amount: Optional[float] = None,
    coin_symbol: Optional[str] = None,
    client_order_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Kirim order. `coin_amount` dikirim pada field bernama simbol coin (mis. `btc`).

    Kombinasi yang sah (lihat docs):
      * market buy  -> order_type="market", idr=<rupiah>, tanpa price
      * limit  buy  -> order_type="limit", price=<harga>, idr=<rupiah>
      * limit  sell -> order_type="limit", price=<harga>, coin_amount=<qty>
      * market sell -> order_type="market", coin_amount=<qty>, tanpa price
    """
    pair = str(pair).strip().lower()
    sym = (coin_symbol or pair.split("_")[0]).lower()
    params: Dict[str, Any] = {"pair": pair, "type": side, "order_type": order_type}
    if price is not None:
        params["price"] = _num(price)
    if idr is not None:
        params["idr"] = _num(idr)
    if coin_amount is not None:
        params[sym] = _num(coin_amount)
    if client_order_id:
        params["client_order_id"] = client_order_id[:36]
    return call("trade", **params)


def get_order(pair: str, order_id: Any) -> Dict[str, Any]:
    """Detail satu order. Kembalikan isi `return.order` (bukan pembungkusnya)."""
    res = call("getOrder", pair=str(pair).lower(), order_id=order_id)
    return res.get("order", res) or {}


def open_orders(pair: Optional[str] = None) -> List[Dict[str, Any]]:
    """Order terbuka. Tanpa `pair`, balasan dikelompokkan per pair — diratakan."""
    res = call("openOrders", pair=(str(pair).lower() if pair else None))
    orders = res.get("orders", [])
    if isinstance(orders, dict):
        flat: List[Dict[str, Any]] = []
        for pk, lst in orders.items():
            for o in lst or []:
                o = dict(o)
                o.setdefault("pair", pk)
                flat.append(o)
        return flat
    return list(orders or [])


def cancel_order(pair: str, order_id: Any, side: str) -> Dict[str, Any]:
    return call("cancelOrder", pair=str(pair).lower(), order_id=order_id, type=side)


def _num(v: float) -> str:
    """Format angka untuk body: desimal biasa, tanpa notasi ilmiah.

    `str(1e-07)` menghasilkan "1e-07" dan ditolak Indodax. Coin receh di IDR
    memang bisa sekecil itu, jadi ini bukan kasus teoretis.
    """
    s = f"{float(v):.8f}".rstrip("0").rstrip(".")
    return s or "0"


# --------------------------------------------------------------------------- #
# Metadata pair (endpoint PUBLIK) — tick harga, presisi qty, minimum order
# --------------------------------------------------------------------------- #
# Order akan ditolak bila harga tidak kelipatan tick atau qty melebihi presisi,
# dan tiap pair beda. Diambil sekali lalu di-cache (data ini praktis statis).
_pairs_lock = threading.Lock()
_pairs_cache: Dict[str, dict] = {}
_pairs_ts = 0.0
PAIRS_TTL = 6 * 3600.0


def _load_pairs(force: bool = False) -> Dict[str, dict]:
    global _pairs_cache, _pairs_ts
    with _pairs_lock:
        if not force and _pairs_cache and (time.time() - _pairs_ts) < PAIRS_TTL:
            return _pairs_cache
    try:
        resp = _get_session().get(PAIRS_URL, timeout=config.HTTP_TIMEOUT)
        resp.raise_for_status()
        rows = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("Gagal ambil %s: %s", PAIRS_URL, exc)
        with _pairs_lock:
            return dict(_pairs_cache)
    out: Dict[str, dict] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        tid = str(r.get("ticker_id") or "").lower()
        if tid:
            out[tid] = r
    with _pairs_lock:
        if out:
            _pairs_cache = out
            _pairs_ts = time.time()
        return dict(_pairs_cache)


def pair_meta(pair: str) -> dict:
    """Metadata satu pair; dict kosong bila tidak dikenal."""
    return _load_pairs().get(str(pair).strip().lower(), {})


def min_order_idr(pair: str) -> float:
    """Minimum nilai order dalam IDR untuk pair ini (`trade_min_base_currency`)."""
    try:
        return float(pair_meta(pair).get("trade_min_base_currency") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def round_price(pair: str, price: float) -> float:
    """Bulatkan harga ke tick pair (`price_precision`), jatuh ke `price_round`.

    Untuk sell kita bulatkan ke ATAS supaya target margin tidak diam-diam
    terpotong oleh pembulatan; selisih satu tick di coin receh bisa berarti
    beberapa persen.
    """
    meta = pair_meta(pair)
    try:
        tick = float(meta.get("price_precision") or 0)
    except (TypeError, ValueError):
        tick = 0.0
    if tick > 0:
        import math
        return math.ceil(float(price) / tick) * tick
    try:
        nd = int(meta.get("price_round"))
    except (TypeError, ValueError):
        nd = 8
    import math
    f = 10 ** max(0, nd)
    return math.ceil(float(price) * f) / f


def round_volume(pair: str, qty: float) -> float:
    """Bulatkan qty coin ke BAWAH sesuai `volume_precision` — menjual lebih dari
    yang dimiliki pasti ditolak, jadi pembulatan selalu ke bawah."""
    meta = pair_meta(pair)
    try:
        nd = int(meta.get("volume_precision"))
    except (TypeError, ValueError):
        nd = 8
    import math
    f = 10 ** max(0, nd)
    return math.floor(float(qty) * f) / f


def describe() -> str:
    """Satu baris status kredensial untuk log & panel dashboard."""
    src = credential_source()
    return f"kredensial dari {src}" if src else "kredensial BELUM diset"
