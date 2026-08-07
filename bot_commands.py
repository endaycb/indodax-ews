"""
bot_commands.py
===============

Bot Telegram **dua arah**: polling `getUpdates` di thread terpisah agar kamu bisa
mengontrol EWS dari HP tanpa buka dashboard.

Perintah:
  /status            ringkasan engine
  /perf              statistik win-rate
  /favorites         harga coin favorit
  /fomo              posisi simulasi FOMO (terbuka + P&L) + Daftar FOMO aktif
  /paper             statistik paper trading FOMO (tiap pump, bersih fee+spread)
  /fomohistory [hari] <pair> riwayat pump satu pair, N hari terakhir (default 7)
  /fomotakeout <pair> stop lacak pump pair tsb lebih awal (Daftar FOMO)
  /autotrade         status auto-trade UANG SUNGGUHAN (posisi, target jual, saldo)
  /apihealth         cek kesehatan API — Indodax vs Telegram terpisah (request/error rate)
  /pause /resume     matikan / nyalakan scan
  /scan <pair>       analisa satu pair on-demand (mis. /scan xrp_idr)
  /mute <pair> [dur] bisukan alert pair (dur: 30m, 2h, 1d; default 2h)
  /unmute <pair|all> aktifkan lagi
  /help              daftar perintah

Keamanan: HANYA merespons pesan dari `chat_id` yang terkonfigurasi. Pesan dari
chat lain diabaikan (di-log). Provider status/scan/favorites bersifat opsional
(disuntik oleh engine/headless) supaya modul ini tidak bergantung pada scanner.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

import config
import settings_store
import performance
from utils import build_session, format_idr, get_logger, record_telegram_result

log = get_logger("bot")

_API = "https://api.telegram.org/bot{token}/{method}"


def parse_duration(text: str, default_seconds: float = 2 * 3600) -> float:
    """'30m'->1800, '2h'->7200, '1d'->86400, '90'->90*60 (menit). Kosong->default."""
    t = str(text or "").strip().lower()
    if not t:
        return default_seconds
    try:
        if t.endswith("m"):
            return float(t[:-1]) * 60
        if t.endswith("h"):
            return float(t[:-1]) * 3600
        if t.endswith("d"):
            return float(t[:-1]) * 86400
        return float(t) * 60  # angka telanjang dianggap menit
    except ValueError:
        return default_seconds


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


class BotCommander:
    def __init__(
        self,
        status_fn: Optional[Callable[[], str]] = None,
        scan_fn: Optional[Callable[[str], str]] = None,
        favorites_fn: Optional[Callable[[], str]] = None,
    ):
        self._status_fn = status_fn
        self._scan_fn = scan_fn
        self._favorites_fn = favorites_fn
        self._session = build_session()
        self._offset = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if not config.BOT_COMMANDS_ENABLED:
            log.info("Bot command dinonaktifkan (EWS_BOT_COMMANDS=0).")
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="bot-poll", daemon=True)
        self._thread.start()
        log.info("Bot command Telegram aktif (polling getUpdates).")

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ #
    def _creds(self) -> tuple[str, str]:
        return (
            str(settings_store.get("bot_token", "") or ""),
            str(settings_store.get("chat_id", "") or ""),
        )

    def _send(self, token: str, chat_id: str, text: str) -> None:
        try:
            resp = self._session.post(
                _API.format(token=token, method="sendMessage"),
                data={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=config.HTTP_TIMEOUT,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                record_telegram_result(True)
            else:
                record_telegram_result(False, f"HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as exc:  # noqa: BLE001
            log.warning("Bot gagal kirim balasan: %s", exc)
            record_telegram_result(False, f"{type(exc).__name__}: {exc}")

    def _loop(self) -> None:
        while not self._stop.is_set():
            token, chat_id = self._creds()
            if not token or not chat_id:
                time.sleep(5)   # kredensial belum diset — tunggu.
                continue
            try:
                resp = self._session.get(
                    _API.format(token=token, method="getUpdates"),
                    params={"offset": self._offset, "timeout": config.BOT_POLL_INTERVAL},
                    timeout=config.BOT_POLL_INTERVAL + 10,
                )
                data = resp.json()
                if not data.get("ok"):
                    record_telegram_result(False, f"getUpdates not ok: {str(data)[:200]}")
                    time.sleep(3)
                    continue
                record_telegram_result(True)
                for upd in data.get("result", []):
                    self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
                    self._handle(upd, token, chat_id)
            except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
                log.debug("Bot poll error: %s", exc)
                record_telegram_result(False, f"{type(exc).__name__}: {exc}")
                time.sleep(3)

    # ------------------------------------------------------------------ #
    def _handle(self, upd: dict, token: str, chat_id: str) -> None:
        msg = upd.get("message") or upd.get("edited_message") or {}
        text = str(msg.get("text", "")).strip()
        from_chat = str((msg.get("chat") or {}).get("id", ""))
        if not text:
            return
        # Keamanan: hanya proses pesan dari chat terkonfigurasi.
        if from_chat and from_chat != str(chat_id):
            log.warning("Bot mengabaikan pesan dari chat asing: %s", from_chat)
            return
        reply = self._dispatch(text)
        if reply:
            self._send(token, chat_id, reply)

    def _dispatch(self, text: str) -> str:
        parts = text.split()
        cmd = parts[0].lower().lstrip("/").split("@")[0]  # buang @botname
        args = parts[1:]

        if cmd in ("start", "help"):
            return self._help()
        if cmd == "status":
            return self._status_fn() if self._status_fn else "Status tidak tersedia."
        if cmd == "perf":
            return performance.summary_text()
        if cmd in ("favorites", "fav"):
            return self._favorites_fn() if self._favorites_fn else "Favorit tidak tersedia."
        if cmd in ("fomo", "fomosim"):
            import fomo_sim
            import fomo_history
            return fomo_sim.status_text() + "\n\n" + fomo_history.status_text()
        if cmd in ("paper", "papertrade"):
            import paper_trade
            import settings_store as _ss
            if not _ss.module_enabled("paper_trade"):
                return "📋 <b>Paper trading</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."
            return paper_trade.report_text()
        if cmd in ("fomohistory", "fhist"):
            import fomo_history
            if not args:
                return (
                    "Format: /fomohistory [hari] &lt;pair&gt; — mis. /fomohistory xrp_idr "
                    "atau /fomohistory 14 xrp_idr (default 7 hari)"
                )
            days = 7.0
            if len(args) >= 2 and _is_number(args[0]):
                days = float(args[0])
                pair = args[1].lower()
            else:
                pair = args[0].lower()
            return fomo_history.status_text(pair, days=days)
        if cmd in ("fomotakeout", "takeout"):
            import fomo_history
            if not args:
                return "Format: /fomotakeout &lt;pair&gt; — mis. /fomotakeout xrp_idr"
            pair = args[0].lower()
            rec = fomo_history.take_out(pair=pair)
            if not rec:
                return f"Tidak ada pump aktif untuk <b>{pair}</b> di Daftar FOMO."
            entry, last = float(rec["entry"]), float(rec["last"])
            change = (last - entry) / entry * 100.0 if entry else 0.0
            sign = "+" if change >= 0 else ""
            return (
                f"✋ <b>{rec['display']}</b> ditarik dari Daftar FOMO aktif.\n"
                f"Entry {format_idr(entry)} → terakhir {format_idr(last)} ({sign}{change:.2f}%)"
            )
        if cmd in ("autotrade", "at"):
            import auto_trade
            return auto_trade.status_text()
        if cmd in ("apihealth", "health"):
            from utils import api_stats

            def _section(title: str, s: dict) -> list[str]:
                req, err, rate = s["requests"], s["errors"], s["error_rate"]
                icon = "🟢" if rate < 2 else ("🟡" if rate < 10 else "🔴")
                out = [
                    f"{icon} <b>{title}</b>",
                    f"Request: <b>{req}</b> · Error: <b>{err}</b> (<b>{rate}%</b>)",
                ]
                if s.get("last_error"):
                    when = (
                        time.strftime("%d/%m %H:%M", time.localtime(s["last_error_ts"]))
                        if s.get("last_error_ts") else "?"
                    )
                    out.append(f"Error terakhir ({when}): {s['last_error']}")
                return out

            lines = _section("API Health — Indodax", api_stats("indodax"))
            lines.append("")
            lines += _section("API Health — Telegram", api_stats("telegram"))
            return "\n".join(lines)
        if cmd == "pause":
            settings_store.update({"enabled": False})
            return "⏸️ EWS di-<b>pause</b>. Scan dihentikan."
        if cmd == "resume":
            settings_store.update({"enabled": True})
            return "▶️ EWS di-<b>resume</b>. Scan dilanjutkan."
        if cmd == "scan":
            if not args:
                return "Format: /scan &lt;pair&gt; — mis. /scan xrp_idr"
            if not self._scan_fn:
                return "Scan on-demand tidak tersedia."
            return self._scan_fn(args[0].lower())
        if cmd == "mute":
            if not args:
                return "Format: /mute &lt;pair&gt; [durasi] — mis. /mute near_idr 2h"
            pair = args[0].lower()
            secs = parse_duration(args[1] if len(args) > 1 else "", 2 * 3600)
            until = settings_store.add_mute(pair, secs)
            mins = int(secs // 60)
            return f"🔇 <b>{pair}</b> di-mute {mins} menit (sampai {time.strftime('%H:%M', time.localtime(until))})."
        if cmd == "unmute":
            if not args:
                return "Format: /unmute &lt;pair|all&gt;"
            if args[0].lower() == "all":
                settings_store.clear_mutes()
                return "🔊 Semua mute dibersihkan."
            settings_store.remove_mute(args[0].lower())
            return f"🔊 <b>{args[0].lower()}</b> di-unmute."
        return f"Perintah tidak dikenal: {text[:40]}\nKetik /help."

    @staticmethod
    def _help() -> str:
        return (
            "🤖 <b>Indodax EWS — Bot Command</b>\n"
            "/status — ringkasan engine\n"
            "/perf — statistik win-rate\n"
            "/favorites — harga coin favorit\n"
            "/fomo — posisi simulasi FOMO (terbuka + P&amp;L) + Daftar FOMO aktif\n"
            "/paper — statistik paper trading FOMO (tiap pump, bersih fee+spread)\n"
            "/fomohistory [hari] &lt;pair&gt; — riwayat pump satu pair, N hari terakhir, default 7 "
            "(mis. /fomohistory xrp_idr atau /fomohistory 14 xrp_idr)\n"
            "/fomotakeout &lt;pair&gt; — stop lacak pump pair tsb lebih awal\n"
            "/autotrade — status auto-trade uang sungguhan (posisi, target, saldo)\n"
            "/apihealth — cek kesehatan API Indodax &amp; Telegram terpisah (request/error rate)\n"
            "/pause · /resume — matikan / nyalakan scan\n"
            "/scan &lt;pair&gt; — analisa 1 pair (mis. /scan xrp_idr)\n"
            "/mute &lt;pair&gt; [durasi] — bisukan (30m/2h/1d)\n"
            "/unmute &lt;pair|all&gt; — aktifkan lagi\n"
            "/help — bantuan ini"
        )
