"""
price_alert.py
==============

Alert harga manual buatan user ("beri tahu bila XRP >= 10.000"), terpisah dari
scoring teknikal. Disimpan runtime di settings_store (`price_alerts`), dievaluasi
tiap scan memakai harga *last* dari summaries.

Tiap alert:
  {id, pair, op (">="|"<="), price, note, triggered(bool), triggered_ts}

Bersifat **one-shot**: setelah kena, `triggered=True` dan tidak berbunyi lagi
sampai user re-arm (toggle) atau menghapusnya dari dashboard.
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional

import settings_store
from utils import get_logger, format_idr

log = get_logger("price_alert")

_VALID_OPS = (">=", "<=")


def _next_id(items: List[dict]) -> int:
    return max((int(i.get("id", 0)) for i in items), default=0) + 1


def list_alerts() -> List[dict]:
    return settings_store.get_price_alerts()


def add_alert(pair: str, op: str, price: float, note: str = "") -> List[dict]:
    op = op if op in _VALID_OPS else ">="
    pair = str(pair).strip().lower()
    items = settings_store.get_price_alerts()
    items.append({
        "id": _next_id(items),
        "pair": pair,
        "op": op,
        "price": float(price),
        "note": str(note)[:80],
        "triggered": False,
        "triggered_ts": 0.0,
    })
    return settings_store.set_price_alerts(items)


def remove_alert(alert_id: int) -> List[dict]:
    items = [i for i in settings_store.get_price_alerts() if int(i.get("id", 0)) != int(alert_id)]
    return settings_store.set_price_alerts(items)


def rearm_alert(alert_id: int) -> List[dict]:
    """Aktifkan lagi alert yang sudah triggered."""
    items = settings_store.get_price_alerts()
    for i in items:
        if int(i.get("id", 0)) == int(alert_id):
            i["triggered"] = False
            i["triggered_ts"] = 0.0
    return settings_store.set_price_alerts(items)


def _fires(op: str, last: float, target: float) -> bool:
    return (op == ">=" and last >= target) or (op == "<=" and last <= target)


def evaluate(price_map: Dict[str, float], notifier) -> int:
    """Cek semua alert manual terhadap harga terkini; kirim Telegram bila kena.

    `price_map`: {pair: harga_last}. Kembalikan jumlah alert yang baru berbunyi.
    """
    items = settings_store.get_price_alerts()
    if not items:
        return 0
    fired = 0
    changed = False
    for it in items:
        if it.get("triggered"):
            continue
        last = float(price_map.get(it["pair"], 0.0) or 0.0)
        if last <= 0:
            continue
        if _fires(it["op"], last, float(it["price"])):
            it["triggered"] = True
            it["triggered_ts"] = time.time()
            changed = True
            fired += 1
            _send(notifier, it, last)
    if changed:
        settings_store.set_price_alerts(items)
    return fired


def _send(notifier, it: dict, last: float) -> None:
    # Segmen Alert: kirim-Telegram independen dari deteksi. `triggered` di
    # evaluate() sudah tercatat sebelum sampai sini, jadi mematikan ini
    # cuma menahan pesannya — status one-shot & dashboard tetap berubah.
    if not settings_store.get("alert_price_enabled", True):
        return
    from telegram import esc
    note = f"\n<i>{esc(it['note'])}</i>" if it.get("note") else ""
    disp = it["pair"].replace("_", "/").upper()
    msg = (
        "🔔 <b>ALERT HARGA MANUAL</b>\n"
        f"<b>{esc(disp)}</b> {esc(it['op'])} {format_idr(it['price'])}\n"
        f"Harga sekarang: <b>{format_idr(last)}</b>{note}"
    )
    try:
        notifier.send(msg)
    except Exception as exc:  # noqa: BLE001
        log.warning("Gagal kirim alert harga: %s", exc)
