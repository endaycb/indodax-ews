"""
main.py
=======

Entry point Indodax Early Warning System.

Menjalankan loop scan setiap INTERVAL_SCAN detik memakai `schedule`, dengan
graceful shutdown pada Ctrl+C / SIGTERM.

Jalankan:
    Windows : python main.py
    Linux   : python3 main.py
"""

from __future__ import annotations

import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from types import FrameType
from typing import Optional

import schedule

import config
import settings_store
import auto_trade
import fomo_sim
import fomo_history
import paper_trade
from scanner import Scanner, pair_volume_24h
from telegram import TelegramNotifier
from utils import setup_logging, format_idr

log = setup_logging()

_running = True


def _handle_signal(signum: int, frame: Optional[FrameType]) -> None:
    global _running
    log.info("Menerima sinyal %s, mematikan dengan rapi...", signum)
    _running = False


def _install_signal_handlers() -> None:
    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _handle_signal)
        except (ValueError, OSError):  # pragma: no cover (Windows service context)
            pass


# Sekali saja: peringatan auto-buy pump diabaikan (jangan spam tiap scan).
_WARNED_AUTO_BUY_OFF = False
_LAST_OPEN_SCAN_DATE = ""


def _maybe_open_time_scan(scanner: Scanner, notifier: TelegramNotifier) -> None:
    """Full scan tambahan sekali sehari tepat di jam buka (default 07:00 WIB),
    dibaca via offset UTC tetap (bukan timezone mesin) agar tidak meleset saat
    bot dijalankan dari server di zona waktu lain."""
    global _LAST_OPEN_SCAN_DATE
    if not settings_store.get("enabled", True):
        return
    if not bool(settings_store.get("open_time_enabled", config.OPEN_TIME_ENABLED)):
        return
    offset_min = int(settings_store.get("open_time_utc_offset_min", config.OPEN_TIME_UTC_OFFSET_MIN))
    hour = int(settings_store.get("open_time_hour", config.OPEN_TIME_HOUR))
    minute = int(settings_store.get("open_time_minute", config.OPEN_TIME_MINUTE))
    local_dt = datetime.now(timezone.utc) + timedelta(minutes=offset_min)
    today = local_dt.strftime("%Y-%m-%d")
    if _LAST_OPEN_SCAN_DATE == today:
        return
    if local_dt.hour != hour or local_dt.minute != minute:
        return
    _LAST_OPEN_SCAN_DATE = today
    log.info(
        "Waktu buka %02d:%02d (UTC%+d) tercapai — full scan tambahan.",
        hour, minute, offset_min // 60,
    )
    _safe_scan(scanner, notifier)


def _fomo_auto_buy(scanner: Scanner, notifier: TelegramNotifier, signals) -> None:
    """Buka posisi FOMO-sim otomatis tiap pump baru (bila mode auto ON)."""
    if not settings_store.module_enabled("fomo_sim"):
        return
    if not bool(settings_store.get("fomo_sim_auto", config.FOMO_SIM_AUTO_BUY)):
        return
    # Sama seperti engine._maybe_auto_buy_fomo: selama pump diperlakukan sebagai
    # sinyal JUAL, jangan pernah auto-buy walau flag lama masih ON. Membeli pump
    # terukur kalah 1,85pp/trade dibanding entry acak.
    #
    # PENGECUALIAN sama: mode "target" adalah bayangan uang-bohongan dari
    # `auto_trade`, yang memang sengaja membeli pump.
    shadow = fomo_sim.strategy() == "target"
    if config.FOMO_AS_SELL_SIGNAL and not shadow:
        global _WARNED_AUTO_BUY_OFF
        if not _WARNED_AUTO_BUY_OFF:
            _WARNED_AUTO_BUY_OFF = True
            log.warning(
                "Auto-buy FOMO diabaikan: FOMO_AS_SELL_SIGNAL aktif (pump = sinyal "
                "jual/hindari). Matikan 'fomo_sim_auto' di dashboard, set "
                "EWS_FOMO_AS_SELL=0, atau pakai strategi 'target' (bayangan auto-trade)."
            )
        return
    for sig in signals or []:
        if not getattr(sig, "is_fomo", False) or fomo_sim.has_open(sig.pair_key):
            continue
        # Mode bayangan: uji "new entry" yang SAMA dengan auto_trade — termasuk
        # saat auto_trade dibolehkan beli berulang (lihat engine._maybe_auto_buy_fomo).
        if (shadow and not auto_trade.repeat_buy_enabled()
                and fomo_history.is_scanning(sig.pair_key)):
            continue
        sp = getattr(sig, "spread_pct", -1.0)
        pos = fomo_sim.open_position(
            sig.pair_key, sig.display, sig.price, sig.fomo_pct, sig.fomo_vol_mult,
            spread_pct=(sp if sp >= 0 else None),
        )
        if pos and notifier.enabled:
            notifier.send(
                f"🟢 <b>FOMO-SIM BELI (auto)</b> — {sig.display}\n"
                f"Entry {format_idr(sig.price)} · pump +{sig.fomo_pct:.1f}%\n"
                f"<i>lacak tiap {int(settings_store.get('fomo_sim_interval', 10))}s · simulasi</i>"
            )


def _safe_fomo_sim(scanner: Scanner, notifier: TelegramNotifier) -> None:
    """Lacak posisi FOMO terbuka pada harga terkini & jual bila strategi memicu."""
    if not settings_store.get("enabled", True) or not settings_store.module_enabled("fomo_sim"):
        return
    pairs = fomo_sim.open_pairs()
    if not pairs:
        return
    try:
        closed = fomo_sim.tick(scanner.fomo_prices(pairs))
        for pos in closed:
            if notifier.enabled:
                notifier.send(fomo_sim.format_close(pos))
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("FOMO-sim tick gagal pada putaran ini: %s", exc)


def _paper_record(scanner: Scanner, signals) -> None:
    """Catat tiap pump ke paper-trading log (tanpa uang asli, tanpa alert).

    Sengaja dipanggil dari mode headless juga: seluruh gunanya modul itu adalah
    ukuran sampel, dan sampel yang cuma terkumpul saat dashboard kebetulan
    terbuka bukan sampel yang bisa dipercaya.
    """
    if not settings_store.module_enabled("paper_trade") or not config.PAPER_ENABLED:
        return
    for sig in signals or []:
        if not getattr(sig, "is_fomo", False) or paper_trade.is_open(sig.pair_key):
            continue
        vol_idr = 0.0
        try:
            vol_idr = scanner.fomo_market([sig.pair_key]).get(sig.pair_key, {}).get("vol_idr", 0.0)
        except Exception:  # noqa: BLE001
            pass
        sp = getattr(sig, "spread_pct", -1.0)
        try:
            paper_trade.record(
                sig.pair_key, sig.display, sig.price,
                spread_pct=(sp if sp >= 0 else None),
                depth_idr=max(0.0, getattr(sig, "depth_idr", 0.0)),
                vol_idr=vol_idr,
                fomo_pct=sig.fomo_pct, fomo_vol_mult=sig.fomo_vol_mult,
                rsi=sig.rsi, adx=sig.adx,
                ext_atr=((sig.price - sig.ema_fast_raw) / sig.atr_raw if sig.atr_raw > 0 else 0.0),
                score=sig.score, failed_gates=list(sig.failed_gates or []),
                blocked_by=getattr(sig, "fomo_blocked_by", ""),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Paper trade catat %s gagal: %s", sig.display, exc)


def _auto_trade_buy(notifier: TelegramNotifier, signals) -> None:
    """Beli pump yang coin-nya belum dipegang (uang sungguhan).

    Kembar dari `engine._maybe_auto_trade`. Harus dipanggil SEBELUM
    `_fomo_history_track`: "new entry" berarti pair-nya belum punya event
    "scanning", dan fungsi itulah yang membuat event tsb. Urutan itu tetap
    wajib selama `repeat_buy` masih bisa dimatikan.

    Dua mode — lihat catatan lengkap di `engine._maybe_auto_trade`.
    """
    if not auto_trade.active():
        return
    repeat = auto_trade.repeat_buy_enabled()
    for sig in signals or []:
        if not getattr(sig, "is_fomo", False):
            continue
        if not repeat and fomo_history.is_scanning(sig.pair_key):
            continue
        sp = getattr(sig, "spread_pct", -1.0)
        dep = getattr(sig, "depth_idr", -1.0)
        try:
            res = auto_trade.on_new_pump(
                sig.pair_key, sig.display, sig.price,
                fomo_pct=sig.fomo_pct, fomo_vol_mult=sig.fomo_vol_mult,
                spread_pct=(sp if sp >= 0 else None),
                # Kembar dari engine._maybe_auto_trade — lihat catatan di sana.
                vol_idr=(pair_volume_24h(sig.pair_key) or None),
                depth_idr=(dep if dep >= 0 else None),
            )
        except Exception as exc:  # noqa: BLE001 - order gagal ≠ scan gagal
            log.exception("Auto-trade %s gagal: %s", sig.display, exc)
            continue
        if res.get("ok") and notifier.enabled:
            notifier.send(auto_trade.format_buy(res["position"]))


def _safe_auto_trade_tick(scanner: Scanner, notifier: TelegramNotifier) -> None:
    """Cek apakah limit sell sudah terisi (status ditanya ke API Indodax).

    Wajib berpasangan dengan `_auto_trade_buy`, persis seperti pasangan
    track/tick di `fomo_history`: tanpa tick ini posisi yang sudah laku tidak
    pernah ditutup di catatan, P&L tidak pernah terhitung, dan notifikasi jual
    tidak pernah terkirim — padahal uangnya sudah benar-benar berpindah.
    """
    if not settings_store.get("enabled", True) or not auto_trade.active():
        return
    pairs = auto_trade.open_pairs()
    if not pairs:
        return
    try:
        for pos in auto_trade.sync(scanner.fomo_prices(pairs)):
            if notifier.enabled:
                notifier.send(auto_trade.format_close(pos))
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("Auto-trade sync gagal pada putaran ini: %s", exc)


def _fomo_history_track(scanner: Scanner, signals) -> None:
    """Mulai lacak tiap pump baru di daftar FOMO (idempotent per pair).

    Kembar dari `engine._maybe_track_fomo_history`, dan headless memang butuh
    sendiri: harga entry di alert pump dibaca dari daftar ini, jadi tanpa ini
    `main.py` selalu melaporkan entry = harga sekarang dan kolom itu kehilangan
    seluruh gunanya.
    """
    if not settings_store.module_enabled("fomo_history"):
        return
    for sig in signals or []:
        if not getattr(sig, "is_fomo", False):
            continue
        if fomo_history.is_scanning(sig.pair_key):
            continue
        vol_idr = 0.0
        try:
            rows = scanner.fomo_market([sig.pair_key])
            vol_idr = rows.get(sig.pair_key, {}).get("vol_idr", 0.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            fomo_history.start_scan(
                sig.pair_key, sig.display, sig.price, sig.fomo_pct,
                sig.fomo_vol_mult, vol_idr,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("FOMO-history lacak %s gagal: %s", sig.display, exc)


def _safe_fomo_history_tick(scanner: Scanner) -> None:
    """Perbarui event pump yang masih dilacak dengan harga+volume terkini.

    Wajib berpasangan dengan `_fomo_history_track`: tick inilah yang menutup
    event setelah `fomo_scan_keep_hours` lewat. Tanpanya record akan berstatus
    "scanning" selamanya dan entry basi ikut terpakai di alert berikutnya.
    """
    if not settings_store.module_enabled("fomo_history"):
        return
    pairs = fomo_history.scanning_pairs()
    if not pairs:
        return
    try:
        rows = scanner.fomo_market(pairs)
        prices = {pk: r["last"] for pk, r in rows.items()}
        vols = {pk: r["vol_idr"] for pk, r in rows.items()}
        fomo_history.tick(prices, vols)
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("FOMO-history tick gagal pada putaran ini: %s", exc)


def _safe_paper_tick(scanner: Scanner) -> None:
    """Resolusikan paper trade terbuka pada cadence cepat yang sama dgn FOMO-sim."""
    if not settings_store.get("enabled", True) or not settings_store.module_enabled("paper_trade"):
        return
    if not config.PAPER_ENABLED:
        return
    pairs = paper_trade.open_pairs()
    if not pairs:
        return
    try:
        paper_trade.tick(scanner.fomo_prices(pairs))
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("Paper trade tick gagal pada putaran ini: %s", exc)


def _safe_scan(scanner: Scanner, notifier: TelegramNotifier) -> None:
    """Bungkus scan_once agar exception tidak menghentikan scheduler."""
    if not settings_store.get("enabled", True):
        return  # di-pause via dashboard / bot /pause
    try:
        scanner.scan_once()
        _fomo_auto_buy(scanner, notifier, scanner.last_signals)
        _auto_trade_buy(notifier, scanner.last_signals)
        _paper_record(scanner, scanner.last_signals)
        # Sesudah scan (alert sudah terkirim), supaya alert PERTAMA sebuah pump
        # melapor entry = harga sekarang, bukan entry dari record yang baru saja
        # dibuat oleh scan yang sama.
        _fomo_history_track(scanner, scanner.last_signals)
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("Scan gagal total pada putaran ini: %s", exc)


def _safe_scan_favorites(scanner: Scanner, notifier: TelegramNotifier) -> None:
    """Scan cepat khusus coin favorit (cadence terpisah, lebih sering dari full
    scan). Daftar favorit dibaca live dari settings_store agar konsisten dengan
    dashboard; berbagi anti-spam cache dengan full scan (tidak dobel kirim)."""
    if not settings_store.get("enabled", True) or not settings_store.module_enabled("favorites"):
        return
    try:
        favs = list(settings_store.get("favorites", []))
        if favs:
            scanner.scan_favorites(favs)
            _fomo_auto_buy(scanner, notifier, scanner.last_fav_signals)
            _auto_trade_buy(notifier, scanner.last_fav_signals)
            _paper_record(scanner, scanner.last_fav_signals)
            _fomo_history_track(scanner, scanner.last_fav_signals)
    except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
        log.exception("Scan favorit gagal pada putaran ini: %s", exc)


def main() -> int:
    log.info("=" * 60)
    log.info("Indodax Early Warning System starting...")
    log.info("Interval scan: %ss | Workers: %s | Quote: %s",
             config.INTERVAL_SCAN, config.MAX_WORKERS, config.QUOTE_CURRENCY.upper())

    for warn in config.validate():
        log.warning("KONFIG: %s", warn)

    notifier = TelegramNotifier()
    if not notifier.enabled:
        log.error(
            "Telegram tidak aktif. Set EWS_CHAT_ID (dan EWS_BOT_TOKEN bila perlu). "
            "Aplikasi tetap berjalan namun alert tidak akan terkirim."
        )

    scanner = Scanner(notifier=notifier)

    # Muat daftar pair & kirim notifikasi startup.
    try:
        pairs = scanner.pairs()
        log.info("Memantau %d pair.", len(pairs))
        if notifier.enabled:
            notifier.send_startup(len(pairs))
    except Exception as exc:  # noqa: BLE001
        log.error("Gagal inisialisasi daftar pair: %s", exc)

    _install_signal_handlers()

    # Headless dirancang untuk jalan terus → nyalakan enabled saat start supaya
    # scan berjalan, sekaligus agar /pause /resume dari bot berfungsi.
    settings_store.update({"enabled": True})

    # Bot Telegram dua arah (control-on-the-go) juga aktif di mode headless.
    try:
        from bot_commands import BotCommander
        from scanner import format_signal_brief

        def _status_text() -> str:
            mutes = settings_store.muted_pairs()
            on = bool(settings_store.get("enabled", True))
            mute_txt = f"\nMuted: {', '.join(mutes.keys())}" if mutes else ""
            return (
                f"{'🟢 AKTIF' if on else '🔴 NONAKTIF'} (headless)\n"
                f"Pair dipantau: {len(scanner.pairs())}{mute_txt}"
            )

        def _scan_text(pair: str) -> str:
            pk = pair if pair.endswith("_" + config.QUOTE_CURRENCY) else f"{pair}_{config.QUOTE_CURRENCY}"
            sig = scanner.analyze_one(pk)
            return format_signal_brief(sig) if sig else f"<b>{pk}</b>: belum ada sinyal."

        def _fav_text() -> str:
            favs = list(settings_store.get("favorites", []))
            rows = scanner.market_snapshot(favs) if favs else []
            if not rows:
                return "Belum ada coin favorit."
            out = ["⭐ <b>Coin Favorit</b>"]
            for r in rows:
                if r.get("available"):
                    out.append(f"• <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}% 24j)")
            return "\n".join(out)

        def _movers_text() -> str:
            data = scanner.top_movers()
            gainers, losers = data.get("gainers", []), data.get("losers", [])
            if not gainers and not losers:
                return "📊 Data top movers belum tersedia."
            out = ["📊 <b>Top Movers 24 Jam</b>", "\n<b>Gainer:</b>"]
            for r in gainers[:5]:
                out.append(f"🟢 <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}%)")
            out.append("\n<b>Loser:</b>")
            for r in losers[:5]:
                out.append(f"🔴 <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}%)")
            return "\n".join(out)

        _bot = BotCommander(
            status_fn=_status_text, scan_fn=_scan_text, favorites_fn=_fav_text,
            movers_fn=_movers_text,
        )
        _bot.start()
    except Exception as exc:  # noqa: BLE001 - bot opsional, jangan gagalkan startup
        log.warning("Bot command tidak aktif: %s", exc)

    # Scan pertama langsung, lalu terjadwal.
    _safe_scan(scanner, notifier)
    schedule.every(config.INTERVAL_SCAN).seconds.do(_safe_scan, scanner, notifier)

    # Cadence favorit terpisah (lebih sering). Hanya aktif bila ada favorit.
    fav_interval = max(10, int(settings_store.get("favorites_interval", config.FAVORITES_INTERVAL)))
    schedule.every(fav_interval).seconds.do(_safe_scan_favorites, scanner, notifier)
    log.info(
        "Cadence favorit: tiap %ss (%d coin).",
        fav_interval,
        len(settings_store.get("favorites", [])),
    )

    # Cadence FOMO-sim (paling cepat, ~10s): lacak posisi pump terbuka & jual otomatis.
    fsim_interval = max(5, int(settings_store.get("fomo_sim_interval", config.FOMO_SIM_INTERVAL)))
    schedule.every(fsim_interval).seconds.do(_safe_fomo_sim, scanner, notifier)
    schedule.every(fsim_interval).seconds.do(_safe_paper_tick, scanner)
    schedule.every(fsim_interval).seconds.do(_safe_fomo_history_tick, scanner)
    schedule.every(fsim_interval).seconds.do(_safe_auto_trade_tick, scanner, notifier)
    log.info(
        "Cadence FOMO-sim, paper trade, riwayat pump & auto-trade: tiap %ss "
        "(lacak posisi pump terbuka).",
        fsim_interval,
    )

    # Peringatan sekali di startup: uang sungguhan sedang aktif.
    if auto_trade.active():
        p = auto_trade.params()
        log.warning(
            "AUTO-TRADE AKTIF — mode %s · beli %s · jual %s · modal %s · target +%.1f%% (%s).",
            "DRY RUN (order tidak dikirim)" if p["dry_run"] else "LIVE (UANG SUNGGUHAN)",
            "ON" if p["buy"] else "OFF", "ON" if p["sell"] else "OFF",
            format_idr(p["modal"]), p["margin_pct"], p["margin_basis"],
        )

    # Cek waktu buka tiap 20s (full scan tambahan sekali/hari, lihat fungsi di atas).
    schedule.every(20).seconds.do(_maybe_open_time_scan, scanner, notifier)

    log.info("Scheduler aktif. Tekan Ctrl+C untuk berhenti.")
    while _running:
        try:
            schedule.run_pending()
            time.sleep(1)
        except KeyboardInterrupt:
            break

    schedule.clear()
    log.info("Indodax EWS berhenti. Sampai jumpa.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
