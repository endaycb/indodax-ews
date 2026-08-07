"""
telegram.py
===========

Pengiriman pesan Telegram memakai HTTP API langsung (requests) agar dependency
minimal. Mendukung retry lewat session bersama.
"""

from __future__ import annotations

import html
from typing import Optional

import requests

import config
import settings_store
from utils import build_session, get_logger, record_telegram_result

log = get_logger("telegram")


class TelegramNotifier:
    """Wrapper sederhana untuk Telegram Bot sendMessage.

    Bila token/chat_id tidak diberikan eksplisit, nilainya diambil *live* dari
    settings_store sehingga perubahan dari UI web langsung berlaku tanpa restart.
    """

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ):
        self._bot_token_override = bot_token
        self._chat_id_override = chat_id
        self._session = session or build_session()

    def _resolve(self) -> tuple[str, str]:
        token = (
            self._bot_token_override
            if self._bot_token_override is not None
            else settings_store.get("bot_token", "")
        )
        chat = (
            self._chat_id_override
            if self._chat_id_override is not None
            else settings_store.get("chat_id", "")
        )
        return str(token or ""), str(chat or "")

    @property
    def enabled(self) -> bool:
        token, chat = self._resolve()
        return bool(token) and bool(chat)

    def send(self, text: str, parse_mode: str = "HTML", disable_preview: bool = True) -> bool:
        """Kirim pesan. Kembalikan True bila sukses."""
        token, chat = self._resolve()
        if not token or not chat:
            log.error(
                "Telegram tidak aktif (BOT_TOKEN/CHAT_ID kosong). Pesan tidak terkirim."
            )
            return False

        api = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": chat,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_preview,
        }
        try:
            resp = self._session.post(api, data=payload, timeout=config.HTTP_TIMEOUT)
            if resp.status_code == 200 and resp.json().get("ok"):
                log.info("Telegram terkirim (%d chars).", len(text))
                record_telegram_result(True)
                return True
            err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            log.error(
                "Telegram gagal: status=%s body=%s",
                resp.status_code,
                resp.text[:300],
            )
            record_telegram_result(False, err)
            return False
        except (requests.RequestException, ValueError) as exc:
            log.error("Telegram exception: %s", exc)
            record_telegram_result(False, f"{type(exc).__name__}: {exc}")
            return False

    def send_startup(self, pairs_count: int) -> bool:
        msg = (
            "✅ <b>Indodax EWS aktif</b>\n"
            f"Memantau <b>{pairs_count}</b> pair {config.QUOTE_CURRENCY.upper()}\n"
            f"Interval scan: {config.INTERVAL_SCAN}s\n"
            f"Level 1 ≥ {config.LEVEL1_SCORE} · Level 2 ≥ {config.LEVEL2_SCORE}"
        )
        return self.send(msg)


def esc(text: str) -> str:
    """Escape teks untuk parse_mode HTML."""
    return html.escape(str(text), quote=False)
