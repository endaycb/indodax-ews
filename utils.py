"""
utils.py
========

Utility bersama: setup logging, HTTP session dengan retry & timeout, dan helper
pemformatan angka gaya Indonesia (ribuan dengan titik).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from logging.handlers import TimedRotatingFileHandler
from typing import Any, Optional

import requests
from requests.adapters import HTTPAdapter

try:  # urllib3 lokasi Retry bisa berbeda antar versi
    from urllib3.util.retry import Retry
except Exception:  # pragma: no cover
    from requests.packages.urllib3.util.retry import Retry  # type: ignore

import config
import out_migrate


_LOGGER_CONFIGURED = False


def setup_logging() -> logging.Logger:
    """Konfigurasi root logger sekali saja (file + console)."""
    global _LOGGER_CONFIGURED
    logger = logging.getLogger("ews")

    if _LOGGER_CONFIGURED:
        return logger

    # Siapkan folder out/* dan pindahkan file lama dari root SEBELUM handler file
    # dibuat — memindah logs/app.log sesudahnya akan bentrok dengan handler yang
    # sudah memegang out/log/app.log. Ini titik paling awal yang dilewati SEMUA
    # entrypoint (main.py, webapp.py, launcher.py lewat webapp), jadi tidak ada
    # jalur start yang bisa melewatkannya.
    _moved, _failed = out_migrate.ensure()

    level = getattr(logging, config.LOG_LEVEL, logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(threadName)-12s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Reset (rotate) tiap tengah malam lokal -> app.log selalu mulai kosong tiap
    # hari baru; N hari terakhir disimpan sebagai app.log.yyyy-mm-dd.
    file_handler = TimedRotatingFileHandler(
        config.LOG_FILE,
        when="midnight",
        interval=1,
        backupCount=config.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(level)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    console_handler.setLevel(level)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    _LOGGER_CONFIGURED = True
    logger.debug("Logging terkonfigurasi (level=%s).", config.LOG_LEVEL)

    # Laporkan hasil migrasi sekarang, setelah logger siap.
    for baris in _moved:
        logger.info("Migrasi ke %s: %s", config.OUT_DIR, baris)
    for baris in _failed:
        logger.warning("Migrasi ke %s GAGAL: %s", config.OUT_DIR, baris)

    return logger


def get_logger(name: str) -> logging.Logger:
    """Kembalikan child logger dari namespace 'ews'."""
    if not _LOGGER_CONFIGURED:
        setup_logging()
    return logging.getLogger(f"ews.{name}")


def build_session() -> requests.Session:
    """Buat requests.Session dengan strategi retry & backoff."""
    session = requests.Session()
    retry = Retry(
        total=config.HTTP_RETRIES,
        connect=config.HTTP_RETRIES,
        read=config.HTTP_RETRIES,
        backoff_factor=config.HTTP_BACKOFF,
        backoff_max=config.HTTP_BACKOFF_MAX,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
        # PENTING: jangan tidur mengikuti header Retry-After dari Cloudflare.
        # Saat kena 429, Indodax mengirim Retry-After ratusan detik; bila dipatuhi
        # urllib3 akan membekukan thread scan selama itu (× jumlah retry). Kita
        # pakai backoff singkat sendiri dan biarkan pair yang gagal terlewati.
        respect_retry_after_header=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=config.MAX_WORKERS,
                          pool_maxsize=config.MAX_WORKERS * 2)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "User-Agent": "IndodaxEWS/1.0 (+public-endpoints)",
            "Accept": "application/json",
        }
    )
    return session


# --------------------------------------------------------------------------- #
# Global rate limiter (pacer)
# --------------------------------------------------------------------------- #
# Semua worker scan berbagi satu pacer ini sehingga total request/detik ke
# Indodax tetap terkendali berapa pun jumlah thread. Inilah rem utama terhadap
# rate-limit Cloudflare: bukan interval antar-scan, tapi jarak antar-request.
_pace_lock = threading.Lock()
_last_request_ts = 0.0


def _throttle() -> None:
    """Tahan request sampai jarak minimum sejak request terakhir terpenuhi."""
    global _last_request_ts
    min_interval = config.HTTP_MIN_INTERVAL
    if min_interval <= 0:
        return
    # Lock ditahan selama sleep agar antrean request benar-benar terurut rapi
    # (pacing global, bukan per-thread).
    with _pace_lock:
        now = time.monotonic()
        wait = _last_request_ts + min_interval - now
        if wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        _last_request_ts = now


# --------------------------------------------------------------------------- #
# Metrik API (request/error) untuk dashboard & heartbeat
# --------------------------------------------------------------------------- #
# Dipisah per sumber ('indodax' vs 'telegram') sejak keduanya gagal untuk
# alasan yang sama sekali berbeda (rate-limit Cloudflare vs token/chat_id
# salah) dan sebelumnya tercampur di satu counter — /apihealth tidak bisa
# bilang mana yang bermasalah.
_metrics_lock = threading.Lock()
_metrics: dict[str, dict] = {
    "indodax": {"requests": 0, "errors": 0, "last_error": "", "last_error_ts": 0.0},
    "telegram": {"requests": 0, "errors": 0, "last_error": "", "last_error_ts": 0.0},
    # Endpoint PRIVAT (order sungguhan, indodax_api.py) dipisah dari endpoint
    # publik: keduanya gagal karena sebab yang sama sekali berbeda (rate-limit
    # Cloudflare vs key/secret/permission salah), dan yang satu ini menyangkut
    # uang — errornya tidak boleh tenggelam di antara ribuan request scan.
    "trade": {"requests": 0, "errors": 0, "last_error": "", "last_error_ts": 0.0},
}


def api_stats(source: str = "indodax") -> dict:
    """Salinan metrik HTTP kumulatif untuk satu sumber (dipakai dashboard/status)."""
    with _metrics_lock:
        m = dict(_metrics[source])
    req = m["requests"] or 1
    m["error_rate"] = round(m["errors"] / req * 100.0, 2)
    return m


def _record_request(ok: bool, err: str = "", source: str = "indodax") -> None:
    with _metrics_lock:
        m = _metrics[source]
        m["requests"] += 1
        if not ok:
            m["errors"] += 1
            m["last_error"] = err[:200]
            m["last_error_ts"] = time.time()


def record_telegram_result(ok: bool, err: str = "") -> None:
    """Catat hasil satu request ke Telegram Bot API, terpisah dari metrik Indodax."""
    _record_request(ok, err, source="telegram")


def record_trade_result(ok: bool, err: str = "") -> None:
    """Catat hasil satu request ke TAPI privat Indodax (order sungguhan)."""
    _record_request(ok, err, source="trade")


def http_get_json(
    session: requests.Session,
    url: str,
    params: Optional[dict] = None,
    timeout: Optional[float] = None,
) -> Any:
    """GET JSON dengan timeout & pacing global. Melempar exception bila gagal."""
    _throttle()
    try:
        resp = session.get(
            url,
            params=params,
            timeout=timeout or config.HTTP_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        _record_request(True)
        return data
    except Exception as exc:  # noqa: BLE001 - catat lalu lempar ulang
        _record_request(False, f"{type(exc).__name__}: {exc}")
        raise


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #
def format_idr(value: float) -> str:
    """
    Format angka gaya Indonesia (pemisah ribuan '.').

    - Nilai >= 1000  -> tanpa desimal  (1.725.000.000)
    - Nilai >= 1     -> 2 desimal      (1.234,56)
    - Nilai < 1      -> hingga 8 desimal signifikan (0,00001234)
    """
    if value is None:
        return "-"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)

    if v == 0:
        return "0"

    negative = v < 0
    v = abs(v)

    if v >= 1000:
        s = f"{v:,.0f}".replace(",", ".")
    elif v >= 1:
        s = f"{v:,.2f}"
        # ubah 1,234.56 -> 1.234,56
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    else:
        s = f"{v:.8f}".rstrip("0").rstrip(".")
        s = s.replace(".", ",")

    return f"-{s}" if negative else s


def pct(value: float, digits: int = 1) -> str:
    """Format persen ringkas."""
    try:
        return f"{float(value):.{digits}f}%"
    except (TypeError, ValueError):
        return "-"


def pair_to_symbol(pair_key: str) -> str:
    """
    Konversi key ticker Indodax menjadi symbol TradingView.

    'btc_idr' -> 'BTCIDR', 'btcidr' -> 'BTCIDR'
    """
    return pair_key.replace("_", "").upper()


def pair_display(pair_key: str, quote: str) -> str:
    """'btc_idr' -> 'BTC/IDR'."""
    base = pair_key.replace("_", "").upper()
    q = quote.upper()
    if base.endswith(q):
        base = base[: -len(q)]
    return f"{base}/{q}"
