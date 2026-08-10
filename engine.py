"""
engine.py
=========

Runner scanner berbasis thread yang dikontrol lewat settings_store:
  - Hanya scan saat `enabled == True`.
  - Interval mengikuti `interval_scan` (dibaca ulang tiap siklus).
  - Menyimpan status terakhir untuk ditampilkan di dashboard.

Dipakai oleh webapp.py (dashboard) sebagai mesin latar belakang.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import config
import settings_store
import auto_trade
import fomo_sim
import fomo_history
import paper_trade
from scanner import Scanner, pair_volume_24h
from telegram import TelegramNotifier
from utils import get_logger

log = get_logger("engine")


class Engine:
    def __init__(self, scanner: Scanner | None = None):
        self._scanner = scanner or Scanner()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        # status untuk UI
        self.scanning: bool = False
        self.last_scan_ts: float = 0.0
        self.last_duration: float = 0.0
        self.last_pairs: int = 0
        self.last_sent: int = 0
        self.total_sent: int = 0
        self.total_scans: int = 0
        self.last_error: str = ""
        self.started_ts: float = time.time()
        # Snapshot sinyal scan terakhir (JSON-friendly) untuk dashboard.
        self.last_signals: list[dict] = []
        # Snapshot sinyal favorit (cadence cepat).
        self.last_fav_signals: list[dict] = []
        self.last_fav_scan_ts: float = 0.0
        # Ops: heartbeat & ringkasan harian.
        self._notifier = TelegramNotifier()
        self._hb_warned: bool = False
        self._last_summary_date: str = ""
        self._last_open_scan_date: str = ""
        # Sekali saja: peringatan bahwa auto-buy pump diabaikan (lihat
        # _maybe_auto_buy_fomo) agar tidak membanjiri log tiap scan.
        self._warned_auto_buy_off: bool = False

    # ------------------------------------------------------------------ #
    def start_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="engine", daemon=True)
        self._thread.start()
        log.info("Engine thread dimulai.")

    def stop_thread(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ #
    def _run(self) -> None:
        next_due = 0.0
        next_fav_due = 0.0
        next_fsim_due = 0.0
        while not self._stop.is_set():
            try:
                enabled = bool(settings_store.get("enabled", False))
                interval = int(settings_store.get("interval_scan", 60))
                fav_interval = int(settings_store.get("favorites_interval", 30))
                fsim_interval = int(settings_store.get("fomo_sim_interval", 10))
                now = time.time()
                if enabled:
                    # Pelacakan FOMO-sim paling sering (cadence tercepat, ~10s) —
                    # hanya bekerja bila ada posisi terbuka (murah bila kosong).
                    if now >= next_fsim_due:
                        self._do_fomo_sim()
                        self._do_fomo_history()
                        self._do_paper_trade()
                        self._do_auto_trade()
                        next_fsim_due = time.time() + max(5, fsim_interval)
                    # Favorit lebih dulu & lebih sering (cadence terpisah).
                    if now >= next_fav_due:
                        self._do_fav_scan()
                        next_fav_due = time.time() + max(10, fav_interval)
                    if now >= next_due:
                        self._do_scan()
                        next_due = time.time() + max(10, interval)
                else:
                    # reset agar begitu dinyalakan langsung scan
                    next_due = 0.0
                    next_fav_due = 0.0
                    next_fsim_due = 0.0
                    self._hb_warned = False
                # Ops: heartbeat (deteksi macet) & ringkasan harian.
                self._maybe_heartbeat(now)
                self._maybe_daily_summary(now)
                self._maybe_open_time_scan(now)
            except Exception as exc:  # noqa: BLE001 - loop harus tetap hidup
                self.last_error = str(exc)
                log.exception("Engine loop error: %s", exc)
            self._stop.wait(1.0)
        log.info("Engine thread berhenti.")

    def _notify(self, text: str) -> None:
        try:
            self._notifier.send(text)
        except Exception as exc:  # noqa: BLE001
            log.warning("Notif ops gagal: %s", exc)

    def _maybe_heartbeat(self, now: float) -> None:
        """Peringatkan bila scan macet lebih lama dari ambang saat sistem ON."""
        if not config.HEARTBEAT_ENABLED:
            return
        if not bool(settings_store.get("enabled", False)) or self.last_scan_ts <= 0:
            self._hb_warned = False
            return
        stale = now - self.last_scan_ts
        if stale > config.HEARTBEAT_STALL_SECONDS:
            if not self._hb_warned:
                self._hb_warned = True
                self._notify(
                    f"⚠️ <b>EWS heartbeat</b>\nScan tidak selesai selama "
                    f"{int(stale)}s (ambang {config.HEARTBEAT_STALL_SECONDS}s). "
                    f"Cek koneksi / rate-limit."
                    + (f"\nError: {self.last_error}" if self.last_error else "")
                )
        elif self._hb_warned:
            self._hb_warned = False
            self._notify("✅ <b>EWS heartbeat</b>: scan pulih kembali.")

    def _maybe_daily_summary(self, now: float) -> None:
        """Kirim ringkasan harian sekali pada jam yang ditentukan."""
        if not config.DAILY_SUMMARY_ENABLED:
            return
        lt = time.localtime(now)
        today = time.strftime("%Y-%m-%d", lt)
        if self._last_summary_date == today or lt.tm_hour != config.DAILY_SUMMARY_HOUR:
            return
        self._last_summary_date = today
        try:
            self._notify(self._daily_summary_text(today))
        except Exception as exc:  # noqa: BLE001
            log.warning("Ringkasan harian gagal: %s", exc)

    def _maybe_open_time_scan(self, now: float) -> None:
        """Full scan tambahan sekali sehari tepat di jam buka (default 07:00 WIB),
        dibaca via offset UTC tetap (bukan timezone mesin) agar tidak meleset
        saat bot dijalankan dari server di zona waktu lain."""
        if not settings_store.get("enabled", False):
            return
        if not bool(settings_store.get("open_time_enabled", config.OPEN_TIME_ENABLED)):
            return
        offset_min = int(settings_store.get("open_time_utc_offset_min", config.OPEN_TIME_UTC_OFFSET_MIN))
        hour = int(settings_store.get("open_time_hour", config.OPEN_TIME_HOUR))
        minute = int(settings_store.get("open_time_minute", config.OPEN_TIME_MINUTE))
        local_dt = datetime.fromtimestamp(now, tz=timezone.utc) + timedelta(minutes=offset_min)
        today = local_dt.strftime("%Y-%m-%d")
        if self._last_open_scan_date == today:
            return
        if local_dt.hour != hour or local_dt.minute != minute:
            return
        self._last_open_scan_date = today
        log.info(
            "Waktu buka %02d:%02d (UTC%+d) tercapai — full scan tambahan.",
            hour, minute, offset_min // 60,
        )
        self._do_scan()

    def _daily_summary_text(self, today: str) -> str:
        import alert_log
        import performance
        records = alert_log.all_records()
        cnt = sum(1 for r in records if time.strftime("%Y-%m-%d", time.localtime(r["ts"])) == today)
        fomo = sum(
            1 for r in records
            if r.get("is_fomo") and time.strftime("%Y-%m-%d", time.localtime(r["ts"])) == today
        )
        lines = [
            "📰 <b>Ringkasan Harian Indodax EWS</b>",
            f"Alert hari ini: <b>{cnt}</b> (FOMO {fomo})",
        ]
        try:
            mv = self._scanner.top_movers()
            if mv.get("gainers"):
                lines.append("\n<b>Top gainer 24j:</b>")
                for r in mv["gainers"][:3]:
                    lines.append(f"🟢 {r['display']} +{r['change_24h']}%")
            if mv.get("losers"):
                lines.append("<b>Top loser 24j:</b>")
                for r in mv["losers"][:3]:
                    lines.append(f"🔴 {r['display']} {r['change_24h']}%")
        except Exception:  # noqa: BLE001
            pass
        lines.append("\n" + performance.summary_text())
        return "\n".join(lines)

    def _do_scan(self) -> None:
        self.scanning = True
        start = time.time()
        try:
            pairs = self._scanner.pairs()
            self.last_pairs = len(pairs)
            sent = self._scanner.scan_once()
            self.last_sent = sent
            self.total_sent += sent
            self.total_scans += 1
            self.last_signals = [sig.to_row() for sig in self._scanner.last_signals]
            self._maybe_auto_buy_fomo(self._scanner.last_signals)
            # WAJIB sebelum _maybe_track_fomo_history: "new entry" didefinisikan
            # sebagai pump yang belum punya event "scanning", dan fungsi itulah
            # yang membuat event-nya. Dibalik urutannya, tidak akan pernah ada
            # satu pun pembelian.
            self._maybe_auto_trade(self._scanner.last_signals)
            self._maybe_track_fomo_history(self._scanner.last_signals)
            self._maybe_paper_trade(self._scanner.last_signals)
            self.last_scan_ts = time.time()
            self.last_duration = self.last_scan_ts - start
            self.last_error = ""
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("Scan gagal: %s", exc)
        finally:
            self.scanning = False

    def _do_fav_scan(self) -> None:
        if not settings_store.module_enabled("favorites"):
            self.last_fav_signals = []
            return
        favs = list(settings_store.get("favorites", []))
        if not favs:
            self.last_fav_signals = []
            return
        try:
            self._scanner.scan_favorites(favs)
            self.last_fav_signals = [sig.to_row() for sig in self._scanner.last_fav_signals]
            self._maybe_auto_buy_fomo(self._scanner.last_fav_signals)
            self._maybe_auto_trade(self._scanner.last_fav_signals)
            self._maybe_track_fomo_history(self._scanner.last_fav_signals)
            self._maybe_paper_trade(self._scanner.last_fav_signals)
            self.last_fav_scan_ts = time.time()
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("Scan favorit gagal: %s", exc)

    # ------------------------------------------------------------------ #
    # Simulasi P&L FOMO (beli pump → lacak cepat → jual otomatis)
    # ------------------------------------------------------------------ #
    def _maybe_auto_buy_fomo(self, signals) -> None:
        """Buka posisi FOMO-sim otomatis untuk tiap pump baru (bila mode auto ON)."""
        if not settings_store.module_enabled("fomo_sim"):
            return
        if not bool(settings_store.get("fomo_sim_auto", config.FOMO_SIM_AUTO_BUY)):
            return
        shadow = fomo_sim.strategy() == "target"
        # Auto-buy pump dimatikan secara struktural selama FOMO diperlakukan
        # sebagai sinyal JUAL. Membeli pump terukur KALAH 1,85pp/trade dibanding
        # entry acak, jadi flag `fomo_sim_auto` yang tertinggal ON dari konfigurasi
        # lama tidak boleh diam-diam tetap membuka posisi. Beli manual dari
        # dashboard tetap bisa (fomo_sim_buy) — keputusan tetap di tangan user.
        #
        # PENGECUALIAN: mode "target" adalah bayangan uang-bohongan dari
        # `auto_trade`, yang memang sengaja membeli pump. Memblokir simulasinya
        # sementara bot uang sungguhannya jalan justru terbalik — simulasi
        # inilah cara paling murah memeriksa keputusan itu, dan blokir di sini
        # hanya akan membuat panelnya kosong selamanya tanpa menjelaskan kenapa.
        if config.FOMO_AS_SELL_SIGNAL and not shadow:
            if not self._warned_auto_buy_off:
                self._warned_auto_buy_off = True
                log.warning(
                    "Auto-buy FOMO diabaikan: FOMO_AS_SELL_SIGNAL aktif (pump = "
                    "sinyal jual/hindari). Matikan 'fomo_sim_auto' di dashboard "
                    "untuk menghilangkan peringatan ini, set EWS_FOMO_AS_SELL=0, "
                    "atau pakai strategi 'target' (bayangan auto-trade)."
                )
            return
        for sig in signals or []:
            if not getattr(sig, "is_fomo", False):
                continue
            if fomo_sim.has_open(sig.pair_key):
                continue
            # Di mode bayangan, pakai uji "new entry" yang SAMA dengan auto_trade
            # — kalau simulasinya membeli pada event yang berbeda, angkanya tidak
            # menjawab pertanyaan "apa yang akan dilakukan bot itu". Termasuk saat
            # auto_trade dibolehkan beli berulang: bayangannya harus ikut berulang,
            # bukan tetap sekali per pump.
            if (shadow and not auto_trade.repeat_buy_enabled()
                    and fomo_history.is_scanning(sig.pair_key)):
                continue
            # spread_pct sudah diukur saat cek depth di _run_scan (-1 = gagal ukur).
            sp = getattr(sig, "spread_pct", -1.0)
            pos = fomo_sim.open_position(
                sig.pair_key, sig.display, sig.price, sig.fomo_pct, sig.fomo_vol_mult,
                spread_pct=(sp if sp >= 0 else None),
            )
            if pos:
                tgt = (
                    f"Target jual {self._fmt(pos['target'])} (+{pos['target_pct']:g}%)\n"
                    if pos.get("target") else ""
                )
                self._notify(
                    f"🟢 <b>FOMO-SIM BELI (auto)</b> — {sig.display}\n"
                    f"Entry {self._fmt(sig.price)} · pump +{sig.fomo_pct:.1f}% · "
                    f"vol {sig.fomo_vol_mult:.1f}×\n{tgt}<i>lacak tiap "
                    f"{int(settings_store.get('fomo_sim_interval', 10))}s · "
                    f"{'bayangan auto-trade · ' if shadow else ''}simulasi</i>"
                )

    def _do_fomo_sim(self) -> None:
        """Lacak posisi FOMO terbuka pada harga terkini & jual bila strategi memicu."""
        if not settings_store.module_enabled("fomo_sim"):
            return
        pairs = fomo_sim.open_pairs()
        if not pairs:
            return
        try:
            prices = self._scanner.fomo_prices(pairs)
            closed = fomo_sim.tick(prices)
            for pos in closed:
                self._notify(fomo_sim.format_close(pos))
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("FOMO-sim tick gagal: %s", exc)

    # ------------------------------------------------------------------ #
    # Riwayat pump (fomo_history.py) — lacak harga+volume TIAP event FOMO,
    # dibeli atau tidak, terlepas dari fomo_sim.
    # ------------------------------------------------------------------ #
    def _maybe_track_fomo_history(self, signals) -> None:
        """Mulai lacak event pump baru untuk grafik historis (idempotent per pair)."""
        if not settings_store.module_enabled("fomo_history"):
            return
        for sig in signals or []:
            if not getattr(sig, "is_fomo", False):
                continue
            if fomo_history.is_scanning(sig.pair_key):
                continue
            vol_idr = 0.0
            try:
                rows = self._scanner.fomo_market([sig.pair_key])
                vol_idr = rows.get(sig.pair_key, {}).get("vol_idr", 0.0)
            except Exception:  # noqa: BLE001
                pass
            fomo_history.start_scan(
                sig.pair_key, sig.display, sig.price, sig.fomo_pct, sig.fomo_vol_mult, vol_idr
            )

    # ------------------------------------------------------------------ #
    # Paper-trading log (paper_trade.py) — tiap pump dicatat seolah dibeli,
    # lengkap dengan fee+spread. Tanpa uang asli, tanpa alert. Tujuannya satu:
    # memperbesar ukuran sampel supaya keputusan trading tidak diambil dari
    # belasan trade.
    # ------------------------------------------------------------------ #
    def _maybe_paper_trade(self, signals) -> None:
        """Catat tiap pump baru sebagai paper trade (idempotent per pair)."""
        if not settings_store.module_enabled("paper_trade") or not config.PAPER_ENABLED:
            return
        for sig in signals or []:
            if not getattr(sig, "is_fomo", False):
                continue
            if paper_trade.is_open(sig.pair_key):
                continue
            vol_idr = 0.0
            try:
                rows = self._scanner.fomo_market([sig.pair_key])
                vol_idr = rows.get(sig.pair_key, {}).get("vol_idr", 0.0)
            except Exception:  # noqa: BLE001
                pass
            # spread_pct/depth_idr = -1 berarti depth belum terukur di scan ini;
            # teruskan None supaya record ditandai cost_known=False, bukan
            # dianggap "spread nol" yang membuat P&L bersih terlihat lebih baik.
            sp = getattr(sig, "spread_pct", -1.0)
            try:
                paper_trade.record(
                    sig.pair_key, sig.display, sig.price,
                    spread_pct=(sp if sp >= 0 else None),
                    depth_idr=max(0.0, getattr(sig, "depth_idr", 0.0)),
                    vol_idr=vol_idr,
                    fomo_pct=sig.fomo_pct,
                    fomo_vol_mult=sig.fomo_vol_mult,
                    rsi=sig.rsi,
                    adx=sig.adx,
                    ext_atr=(
                        (sig.price - sig.ema_fast_raw) / sig.atr_raw if sig.atr_raw > 0 else 0.0
                    ),
                    score=sig.score,
                    failed_gates=list(sig.failed_gates or []),
                    blocked_by=getattr(sig, "fomo_blocked_by", ""),
                )
            except Exception as exc:  # noqa: BLE001 - pencatatan tidak boleh menjatuhkan scan
                log.warning("Paper trade catat %s gagal: %s", sig.display, exc)

    def _do_paper_trade(self) -> None:
        """Perbarui paper trade terbuka & resolusikan exit-nya (cadence cepat)."""
        if not settings_store.module_enabled("paper_trade") or not config.PAPER_ENABLED:
            return
        pairs = paper_trade.open_pairs()
        if not pairs:
            return
        try:
            paper_trade.tick(self._scanner.fomo_prices(pairs))
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("Paper trade tick gagal: %s", exc)

    # ------------------------------------------------------------------ #
    # Auto-trade UANG SUNGGUHAN (auto_trade.py) — beli tiap pump new entry,
    # pasang limit sell di +margin%. Satu-satunya jalur di sistem ini yang
    # menyentuh API privat Indodax.
    # ------------------------------------------------------------------ #
    def _maybe_auto_trade(self, signals) -> None:
        """Beli pump yang coin-nya belum dipegang.

        Dipanggil SEBELUM `_maybe_track_fomo_history`, jadi `is_scanning()` di
        sini masih menjawab pertanyaan "apakah pump ini baru?" — begitu fungsi
        itu jalan, jawabannya selalu True dan tidak ada yang pernah dibeli.
        Urutan itu tetap wajib selama `repeat_buy` masih bisa dimatikan.

        Dua mode, lihat config.AUTO_TRADE_REPEAT_BUY:
          * repeat_buy OFF (default) — hanya pump NEW ENTRY (belum punya event
            "scanning"). Satu pembelian per pump.
          * repeat_buy ON — tiap deteksi pump boleh membeli, asal coin-nya tidak
            sedang dipegang. Guard `holding()` di auto_trade yang membatasi,
            bukan uji new-entry ini.
        """
        if not auto_trade.active():
            return
        repeat = auto_trade.repeat_buy_enabled()
        for sig in signals or []:
            if not getattr(sig, "is_fomo", False):
                continue
            # Pump ulang selagi event lama masih dilacak = bukan new entry.
            if not repeat and fomo_history.is_scanning(sig.pair_key):
                continue
            sp = getattr(sig, "spread_pct", -1.0)
            dep = getattr(sig, "depth_idr", -1.0)
            try:
                res = auto_trade.on_new_pump(
                    sig.pair_key, sig.display, sig.price,
                    fomo_pct=sig.fomo_pct, fomo_vol_mult=sig.fomo_vol_mult,
                    spread_pct=(sp if sp >= 0 else None),
                    # Volume 24 jam dari cache scanner (diisi tiap fetch_pairs),
                    # bukan request baru. 0.0 berarti pair belum pernah ter-fetch
                    # -> None, supaya auto_trade fail-closed dan bukan membaca
                    # "belum ter-fetch" sebagai "volumenya nol".
                    vol_idr=(pair_volume_24h(sig.pair_key) or None),
                    # -1 = depth tidak pernah diukur untuk sinyal ini (bukan nol).
                    depth_idr=(dep if dep >= 0 else None),
                )
            except Exception as exc:  # noqa: BLE001 - order gagal ≠ scan gagal
                log.exception("Auto-trade %s gagal: %s", sig.display, exc)
                continue
            if res.get("ok"):
                self._notify(auto_trade.format_buy(res["position"]))

    def _do_auto_trade(self) -> None:
        """Cek apakah limit sell sudah terisi (status ditanya ke API Indodax)."""
        if not auto_trade.active():
            return
        pairs = auto_trade.open_pairs()
        if not pairs:
            return
        try:
            prices = self._scanner.fomo_prices(pairs)
            for pos in auto_trade.sync(prices):
                self._notify(auto_trade.format_close(pos))
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("Auto-trade sync gagal: %s", exc)

    def auto_trade_summary(self) -> dict:
        """Ringkasan + harga terkini posisi terbuka (untuk panel dashboard)."""
        prices = {}
        try:
            pairs = auto_trade.open_pairs()
            if pairs:
                prices = self._scanner.fomo_prices(pairs)
        except Exception as exc:  # noqa: BLE001
            log.debug("Harga auto-trade tidak tersedia: %s", exc)
        return auto_trade.summary(prices)

    def _do_fomo_history(self) -> None:
        """Perbarui event pump yang masih dilacak dengan harga+volume terkini."""
        if not settings_store.module_enabled("fomo_history"):
            return
        pairs = fomo_history.scanning_pairs()
        if not pairs:
            return
        try:
            rows = self._scanner.fomo_market(pairs)
            prices = {pk: r["last"] for pk, r in rows.items()}
            vols = {pk: r["vol_idr"] for pk, r in rows.items()}
            fomo_history.tick(prices, vols)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            log.exception("FOMO-history tick gagal: %s", exc)

    def fomo_sim_buy(self, pair: str) -> dict:
        """Buka posisi FOMO-sim on-demand dari dashboard (tombol Beli)."""
        pk = pair if pair.endswith("_" + config.QUOTE_CURRENCY) else f"{pair}_{config.QUOTE_CURRENCY}"
        pk = pk.lower()
        if fomo_sim.has_open(pk):
            return {"ok": False, "error": "posisi untuk pair ini sudah terbuka"}
        prices = self._scanner.fomo_prices([pk])
        price = prices.get(pk)
        if not price:
            return {"ok": False, "error": "harga tidak tersedia"}
        # Ambil detail FOMO dari sinyal terakhir bila ada.
        fpct = fvol = 0.0
        display = pk.upper().replace("_", "/")
        for sig in list(self._scanner.last_signals) + list(self._scanner.last_fav_signals):
            if sig.pair_key == pk:
                display, fpct, fvol = sig.display, sig.fomo_pct, sig.fomo_vol_mult
                break
        # Ukur spread langsung dari order book. Satu request tambahan per klik
        # tombol — murah, dan tanpanya P&L posisi ini tidak akan pernah tahu
        # biaya terbesarnya. None bila endpoint depth gagal (ditandai di record).
        spread = None
        try:
            ob = self._scanner.order_book(pk)
            if ob.get("available"):
                spread = float(ob["spread_pct"])
        except Exception as exc:  # noqa: BLE001
            log.debug("Depth %s gagal saat beli manual (%s) — biaya spread tak terukur.", pk, exc)
        pos = fomo_sim.open_position(pk, display, price, fpct, fvol, spread_pct=spread)
        if not pos:
            return {"ok": False, "error": "gagal buka posisi"}
        bep = pos["breakeven_pct"]
        self._notify(
            f"🟢 <b>FOMO-SIM BELI</b> — {display}\n"
            f"Entry {self._fmt(price)}\n"
            f"<i>breakeven {bep:.2f}% (fee + spread "
            f"{f'{spread:.2f}%' if spread is not None else 'tak terukur'}) · "
            f"lacak tiap {int(settings_store.get('fomo_sim_interval', 10))}s · simulasi</i>"
        )
        return {"ok": True, "position": fomo_sim._row(pos)}

    def fomo_sim_sell(self, pos_id: int) -> dict:
        """Jual paksa posisi FOMO-sim (tombol Jual sekarang)."""
        pos = fomo_sim.close_manual(int(pos_id))
        if not pos:
            return {"ok": False, "error": "posisi tidak ditemukan / sudah tertutup"}
        self._notify(fomo_sim.format_close(pos))
        return {"ok": True, "position": fomo_sim._row(pos)}

    @staticmethod
    def _fmt(price: float) -> str:
        from utils import format_idr
        return format_idr(price)

    # ------------------------------------------------------------------ #
    # Facade untuk dashboard (favorit / market)
    # ------------------------------------------------------------------ #
    def favorites_signals(self) -> list[dict]:
        return self.last_fav_signals

    def favorites_market(self, pairs: list[str]) -> list[dict]:
        return self._scanner.market_snapshot(pairs)

    def available_pairs(self) -> list[dict]:
        return self._scanner.available_pairs()

    def top_movers(self) -> dict:
        return self._scanner.top_movers()

    def order_book(self, pair: str) -> dict:
        return self._scanner.order_book(pair)

    # ------------------------------------------------------------------ #
    # Provider untuk bot Telegram dua arah (bot_commands.py)
    # ------------------------------------------------------------------ #
    def status_text(self) -> str:
        """Ringkasan status untuk command /status."""
        from utils import format_idr  # lokal untuk hindari beban impor
        enabled = bool(settings_store.get("enabled", False))
        mutes = settings_store.muted_pairs()
        alerts = sum(1 for s in self.last_signals if s.get("level", 0) >= 1)
        watch = len(self.last_signals) - alerts
        uptime = int(time.time() - self.started_ts)
        h, m = uptime // 3600, (uptime % 3600) // 60
        mute_txt = f"\nMuted: {', '.join(mutes.keys())}" if mutes else ""
        return (
            f"{'🟢 AKTIF' if enabled else '🔴 NONAKTIF'} · uptime {h}j {m}m\n"
            f"Pair dipantau: <b>{self.last_pairs}</b>\n"
            f"Sinyal terakhir: {alerts} alert · {watch} watchlist\n"
            f"Total alert terkirim: {self.total_sent} ({self.total_scans} scan)\n"
            f"Scan terakhir: {round(self.last_duration,1)}s"
            + (f"\nError terakhir: {self.last_error}" if self.last_error else "")
            + mute_txt
        )

    def scan_pair_text(self, pair: str) -> str:
        """Analisa 1 pair on-demand untuk command /scan."""
        from scanner import format_signal_brief
        pair = pair if pair.endswith("_" + config.QUOTE_CURRENCY) else f"{pair}_{config.QUOTE_CURRENCY}"
        try:
            sig = self._scanner.analyze_one(pair)
        except Exception as exc:  # noqa: BLE001
            return f"Gagal analisa {pair}: {exc}"
        if sig is None:
            return f"<b>{pair}</b>: belum ada sinyal (score di bawah ambang / data kurang)."
        return format_signal_brief(sig)

    def favorites_text(self) -> str:
        """Harga coin favorit untuk command /favorites."""
        favs = list(settings_store.get("favorites", []))
        if not favs:
            return "Belum ada coin favorit."
        rows = self._scanner.market_snapshot(favs)
        lines = ["⭐ <b>Coin Favorit</b>"]
        for r in rows:
            if not r.get("available"):
                lines.append(f"• {r['display']}: —")
                continue
            arrow = "🟢" if r["change_24h"] >= 0 else "🔴"
            lines.append(f"{arrow} <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}% 24j)")
        return "\n".join(lines)

    def movers_text(self) -> str:
        """Top gainer/loser 24 jam untuk command /movers."""
        data = self.top_movers()
        gainers, losers = data.get("gainers", []), data.get("losers", [])
        if not gainers and not losers:
            return "📊 Data top movers belum tersedia."
        lines = ["📊 <b>Top Movers 24 Jam</b>", "\n<b>Gainer:</b>"]
        for r in gainers[:5]:
            lines.append(f"🟢 <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}%)")
        lines.append("\n<b>Loser:</b>")
        for r in losers[:5]:
            lines.append(f"🔴 <b>{r['display']}</b> {r['last']} ({r['change_24h']:+.2f}%)")
        return "\n".join(lines)

    # ------------------------------------------------------------------ #
    def status(self) -> dict:
        from utils import api_stats
        api = api_stats()
        return {
            "scanning": self.scanning,
            "last_scan_ts": self.last_scan_ts,
            "last_duration": round(self.last_duration, 1),
            "last_pairs": self.last_pairs,
            # Sejak universe scan diperluas, "dipantau" dan "benar-benar discan
            # siklus ini" berbeda: tier inti discan tiap siklus, tier luas
            # bergilir, dan radar menyisipkan yang sedang bergerak.
            "last_scan_info": dict(getattr(self._scanner, "last_scan_info", {}) or {}),
            "last_sent": self.last_sent,
            "total_sent": self.total_sent,
            "total_scans": self.total_scans,
            "last_error": self.last_error,
            "uptime": int(time.time() - self.started_ts),
            "signal_count": len(self.last_signals),
            "api_requests": api["requests"],
            "api_errors": api["errors"],
            "api_error_rate": api["error_rate"],
        }

    def signals(self) -> list[dict]:
        """Snapshot sinyal (alert + watchlist) scan terakhir, urut prioritas."""
        return self.last_signals
