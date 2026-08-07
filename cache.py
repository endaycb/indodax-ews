"""
cache.py
========

Anti-spam cache berbasis file JSON. Menyimpan alert terakhir per pair sehingga
arah yang sama tidak dikirim berulang sebelum cooldown berakhir, kecuali arah
berubah (BUY -> SELL / SELL -> BUY).

Thread-safe (dipakai dari ThreadPoolExecutor).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional

import config
from utils import get_logger

log = get_logger("cache")


@dataclass
class AlertRecord:
    action: str          # "BUY" / "SELL"
    level: int           # 1 / 2
    price: float
    timestamp: float     # epoch seconds

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "level": self.level,
            "price": self.price,
            "timestamp": self.timestamp,
        }

    @staticmethod
    def from_dict(d: dict) -> "AlertRecord":
        return AlertRecord(
            action=str(d.get("action", "")),
            level=int(d.get("level", 0)),
            price=float(d.get("price", 0.0)),
            timestamp=float(d.get("timestamp", 0.0)),
        )


class AlertCache:
    """Cache anti-spam persistent (JSON)."""

    def __init__(self, path: Optional[str] = None, cooldown: Optional[int] = None):
        self._path = path or config.CACHE_FILE
        self._cooldown = cooldown if cooldown is not None else config.ALERT_COOLDOWN_SECONDS
        self._lock = threading.Lock()
        self._data: Dict[str, AlertRecord] = {}
        self._load()

    # ------------------------------------------------------------------ #
    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self._data = {k: AlertRecord.from_dict(v) for k, v in raw.items()}
            log.debug("Cache dimuat: %d entri.", len(self._data))
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            log.warning("Gagal memuat cache (%s). Mulai dari kosong.", exc)
            self._data = {}

    def _save_locked(self) -> None:
        """Tulis atomik (tulis ke temp lalu replace)."""
        try:
            dir_name = os.path.dirname(os.path.abspath(self._path)) or "."
            os.makedirs(dir_name, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".alertcache_", dir=dir_name)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(
                    {k: v.to_dict() for k, v in self._data.items()},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(tmp, self._path)
        except OSError as exc:
            log.error("Gagal menyimpan cache: %s", exc)

    # ------------------------------------------------------------------ #
    def should_send(self, pair_key: str, action: str) -> bool:
        """
        True bila alert boleh dikirim.

        Aturan:
          - Belum pernah dikirim -> boleh.
          - Arah berubah dari record terakhir -> boleh.
          - Arah sama & cooldown belum lewat -> tidak boleh.
        """
        now = time.time()
        with self._lock:
            rec = self._data.get(pair_key)
            if rec is None:
                return True
            if rec.action != action:
                return True
            return (now - rec.timestamp) >= self._cooldown

    def record(self, pair_key: str, action: str, level: int, price: float) -> None:
        with self._lock:
            self._data[pair_key] = AlertRecord(
                action=action, level=level, price=price, timestamp=time.time()
            )
            self._save_locked()

    def purge_expired(self, max_age: Optional[int] = None) -> None:
        """Bersihkan entri yang jauh lebih tua dari cooldown untuk menjaga file kecil."""
        max_age = max_age if max_age is not None else self._cooldown * 4
        now = time.time()
        with self._lock:
            before = len(self._data)
            self._data = {
                k: v for k, v in self._data.items() if (now - v.timestamp) <= max_age
            }
            if len(self._data) != before:
                self._save_locked()
