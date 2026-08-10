"""
bot_commands.py
===============

Bot Telegram **dua arah**: polling `getUpdates` di thread terpisah agar kamu bisa
mengontrol EWS dari HP tanpa buka dashboard.

Perintah:
  /status            ringkasan engine
  /perf              statistik win-rate
  /favorites         harga coin favorit
  /movers            top gainer/loser 24 jam
  /fomo              posisi simulasi FOMO (terbuka + P&L) + Daftar FOMO aktif
  /paper             statistik paper trading FOMO (tiap pump, bersih fee+spread)
  /fomohistory [hari] <pair> riwayat pump satu pair, N hari terakhir (default 7)
  /fomotakeout <pair> stop lacak pump pair tsb lebih awal (Daftar FOMO)
  /autotrade         status auto-trade UANG SUNGGUHAN (posisi, target jual, saldo)
  /apihealth         cek kesehatan API — Indodax vs Telegram terpisah (request/error rate)
  /modules           status ON/OFF tiap segmen dashboard
  /alerts            daftar alert harga manual
  /alert <pair> <op> <harga> [catatan]  tambah alert harga manual (op: >= atau <=)
  /delalert <id>     hapus alert harga manual
  /pause /resume     matikan / nyalakan scan
  /scan <pair>       analisa satu pair on-demand (mis. /scan xrp_idr)
  /mute <pair> [dur] bisukan alert pair (dur: 30m, 2h, 1d; default 2h)
  /unmute <pair|all> aktifkan lagi
  /mutes             daftar pair yang sedang di-mute
  /help              daftar perintah

Keamanan: HANYA merespons pesan dari `chat_id` yang terkonfigurasi. Pesan dari
chat lain diabaikan (di-log). Provider status/scan/favorites/movers bersifat
opsional (disuntik oleh engine/headless) supaya modul ini tidak bergantung
pada scanner. Balasan lebih panjang dari batas pesan Telegram (~4096 karakter)
dipecah otomatis jadi beberapa pesan (`_split_message`) agar perintah dengan
daftar panjang (mis. /fomo saat banyak pump aktif) tidak gagal terkirim.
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


# Telegram menolak sendMessage di atas 4096 karakter (dihitung UTF-16). Batas
# di bawah itu supaya masih ada margin untuk emoji (2 unit) dan tag HTML.
_TELEGRAM_MSG_LIMIT = 3500


def _split_message(text: str, limit: int = _TELEGRAM_MSG_LIMIT) -> list[str]:
    """Pecah pesan panjang jadi beberapa bagian pada batas baris (tidak memotong
    di tengah baris, supaya tag HTML seperti <b>...</b> tidak pernah terbelah)."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


class BotCommander:
    def __init__(
        self,
        status_fn: Optional[Callable[[], str]] = None,
        scan_fn: Optional[Callable[[str], str]] = None,
        favorites_fn: Optional[Callable[[], str]] = None,
        movers_fn: Optional[Callable[[], str]] = None,
    ):
        self._status_fn = status_fn
        self._scan_fn = scan_fn
        self._favorites_fn = favorites_fn
        self._movers_fn = movers_fn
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
        """Kirim balasan; pesan panjang dipecah jadi beberapa sendMessage
        (mis. /fomo saat banyak posisi/pump aktif bisa lewat 4096 karakter dan
        dulu ditolak Telegram tanpa jejak selain warning di log)."""
        for chunk in _split_message(text):
            self._send_one(token, chat_id, chunk)

    def _send_one(self, token: str, chat_id: str, text: str) -> None:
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
        if cmd == "movers":
            return self._movers_fn() if self._movers_fn else "Top movers tidak tersedia."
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
        if cmd in ("modules", "segments"):
            mods = settings_store.get_modules()
            lines = ["🧩 <b>Status Segmen</b>"]
            for name, on in mods.items():
                lines.append(f"{'🟢' if on else '⚪'} {name}")
            return "\n".join(lines)
        if cmd == "alerts":
            import price_alert
            if not settings_store.module_enabled("price_alerts"):
                return "🔔 <b>Alert harga</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."
            items = price_alert.list_alerts()
            if not items:
                return (
                    "🔔 Belum ada alert harga manual.\n"
                    "Tambah: /alert &lt;pair&gt; &lt;&gt;=|&lt;=&gt; &lt;harga&gt; [catatan]"
                )
            from telegram import esc
            lines = ["🔔 <b>Alert Harga Manual</b>"]
            for it in items:
                status = "✅ kena" if it.get("triggered") else "⏳ aktif"
                note = f" — {esc(it['note'])}" if it.get("note") else ""
                lines.append(
                    f"#{it['id']} <b>{esc(it['pair'])}</b> {esc(it['op'])} "
                    f"{format_idr(it['price'])} ({status}){note}"
                )
            return "\n".join(lines)
        if cmd == "alert":
            import price_alert
            if not settings_store.module_enabled("price_alerts"):
                return "🔔 <b>Alert harga</b>: segmen nonaktif (nyalakan di ⚙️ dashboard)."
            if len(args) < 3:
                return (
                    "Format: /alert &lt;pair&gt; &lt;&gt;=|&lt;=&gt; &lt;harga&gt; [catatan]\n"
                    "mis. /alert xrp_idr &gt;= 10000 target jual"
                )
            pair = args[0].lower()
            if not pair.endswith("_" + config.QUOTE_CURRENCY):
                pair = f"{pair}_{config.QUOTE_CURRENCY}"
            op = args[1]
            if op not in (">=", "<="):
                return "Operator harus &gt;= atau &lt;= — mis. /alert xrp_idr &gt;= 10000"
            if not _is_number(args[2]):
                return f"Harga tidak valid: {args[2]}"
            price = float(args[2])
            note = " ".join(args[3:])
            items = price_alert.add_alert(pair, op, price, note)
            new_id = items[-1]["id"]
            return f"🔔 Alert #{new_id} ditambahkan: <b>{pair}</b> {op} {format_idr(price)}"
        if cmd == "delalert":
            import price_alert
            if not args or not _is_number(args[0]):
                return "Format: /delalert &lt;id&gt; — lihat id lewat /alerts"
            alert_id = int(float(args[0]))
            before = len(price_alert.list_alerts())
            items = price_alert.remove_alert(alert_id)
            if len(items) == before:
                return f"Tidak ada alert dengan id #{alert_id}."
            return f"🗑️ Alert #{alert_id} dihapus."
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
        if cmd == "mutes":
            mutes = settings_store.muted_pairs()
            if not mutes:
                return "🔊 Tidak ada pair yang sedang di-mute."
            now = time.time()
            lines = ["🔇 <b>Pair di-mute</b>"]
            for pair, until in sorted(mutes.items(), key=lambda kv: kv[1]):
                remaining = max(0, int((float(until) - now) // 60))
                lines.append(f"• <b>{pair}</b> — sisa {remaining} menit")
            return "\n".join(lines)
        return f"Perintah tidak dikenal: {text[:40]}\nKetik /help."

    @staticmethod
    def _help() -> str:
        return (
            "🤖 <b>Indodax EWS — Bot Command</b>\n"
            "/status — ringkasan engine\n"
            "/perf — statistik win-rate\n"
            "/favorites — harga coin favorit\n"
            "/movers — top gainer/loser 24 jam\n"
            "/fomo — posisi simulasi FOMO (terbuka + P&amp;L) + Daftar FOMO aktif\n"
            "/paper — statistik paper trading FOMO (tiap pump, bersih fee+spread)\n"
            "/fomohistory [hari] &lt;pair&gt; — riwayat pump satu pair, N hari terakhir, default 7 "
            "(mis. /fomohistory xrp_idr atau /fomohistory 14 xrp_idr)\n"
            "/fomotakeout &lt;pair&gt; — stop lacak pump pair tsb lebih awal\n"
            "/autotrade — status auto-trade uang sungguhan (posisi, target, saldo)\n"
            "/apihealth — cek kesehatan API Indodax &amp; Telegram terpisah (request/error rate)\n"
            "/modules — status ON/OFF tiap segmen dashboard\n"
            "/alerts — daftar alert harga manual\n"
            "/alert &lt;pair&gt; &lt;&gt;=|&lt;=&gt; &lt;harga&gt; [catatan] — tambah alert harga "
            "(mis. /alert xrp_idr &gt;= 10000)\n"
            "/delalert &lt;id&gt; — hapus alert harga manual\n"
            "/pause · /resume — matikan / nyalakan scan\n"
            "/scan &lt;pair&gt; — analisa 1 pair (mis. /scan xrp_idr)\n"
            "/mute &lt;pair&gt; [durasi] — bisukan (30m/2h/1d)\n"
            "/unmute &lt;pair|all&gt; — aktifkan lagi\n"
            "/mutes — daftar pair yang sedang di-mute\n"
            "/help — bantuan ini"
        )
