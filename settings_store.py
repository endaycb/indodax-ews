"""
settings_store.py
=================

Penyimpanan konfigurasi *runtime* (bisa diubah dari UI web) berbasis file JSON.

Nilai awal diambil dari `config.py`, lalu bisa dioverride & disimpan lewat
dashboard: bot token, chat id, interval scan, dan status on/off (enabled).

Thread-safe (dipakai oleh Flask + thread engine).
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict

import config
import cloud_sync

_LOCK = threading.RLock()
_PATH = os.getenv("EWS_SETTINGS_FILE", "settings.json")

_DEFAULTS: Dict[str, Any] = {
    "bot_token": config.BOT_TOKEN,
    "chat_id": config.CHAT_ID,
    "interval_scan": config.INTERVAL_SCAN,
    "enabled": False,          # default OFF; dinyalakan dari UI
    "favorites": list(config.DEFAULT_FAVORITES),   # pair key, mis. "xrp_idr"
    "favorites_interval": config.FAVORITES_INTERVAL,
    "primary_tf": config.PRIMARY_TF,               # timeframe utama (1m/5m/15m/1h)
    "trend_tf": config.TREND_TF,                   # timeframe konfirmasi tren
    "log_lines": config.LOG_TAIL_DEFAULT,          # jumlah baris log di dashboard
    "fomo_enabled": config.FOMO_ENABLED,           # deteksi pump mendadak on/off
    "fomo_price_pct": config.FOMO_PRICE_PCT,       # ambang % lonjakan harga (jendela cepat)
    "fomo_volume_mult": config.FOMO_VOLUME_MULT,   # ambang kelipatan volume (jendela cepat)
    "fomo_slow_window_hours": config.FOMO_SLOW_WINDOW_HOURS,  # lebar jendela deteksi pump bertahap (jam)
    "fomo_slow_price_pct": config.FOMO_SLOW_PRICE_PCT,        # ambang % lonjakan kumulatif (jendela bertahap)
    "fomo_slow_vol_mult": config.FOMO_SLOW_VOL_MULT,          # ambang kelipatan volume (jendela bertahap)
    # Peringatan pump DINI (+3%/2x): kanal terpisah, TIDAK menyalakan is_fomo
    # sehingga auto_trade/fomo_history/backtest tidak ikut berubah artinya.
    "fomo_early_enabled": config.FOMO_EARLY_ENABLED,
    "fomo_early_price_pct": config.FOMO_EARLY_PRICE_PCT,
    "fomo_early_vol_mult": config.FOMO_EARLY_VOLUME_MULT,
    # Akumulasi (pra-pump): volume masuk sementara harga masih diam.
    # `accum_enabled` = deteksi, `accum_notify` = kirim ke Telegram. Dua sakelar
    # karena keduanya memang dua keputusan: mengamati tidak berbiaya, memberi
    # tahu iya (default notify MATI — lihat config.ACCUM_NOTIFY).
    "accum_enabled": config.ACCUM_ENABLED,
    "accum_notify": config.ACCUM_NOTIFY,
    "accum_vol_mult": config.ACCUM_VOL_MULT,
    "accum_max_price_pct": config.ACCUM_MAX_PRICE_PCT,
    "accum_max_slow_pct": config.ACCUM_MAX_SLOW_PCT,
    "accum_rsi_max": config.ACCUM_RSI_MAX,
    # Pra-alert: watchlist yang skornya menanjak beberapa scan berturut-turut.
    "prealert_score": config.PREALERT_SCORE,
    "prealert_min_delta": config.PREALERT_MIN_DELTA,
    # Gate likuiditas KHUSUS alert FOMO — jauh lebih ketat dari MAX_SPREAD_PCT
    # umum. Trade pump ditahan ~30 menit, jadi spread lebar membuat breakeven
    # naik di atas kemenangan tipikalnya (lihat config.FOMO_MAX_SPREAD_PCT).
    "fomo_max_spread_pct": config.FOMO_MAX_SPREAD_PCT,
    "fomo_min_depth_idr": config.FOMO_MIN_DEPTH_IDR,
    # Seleksi alert FOMO (lihat config.FOMO_GATE_LIQUIDITY). Menyaring KIRIM,
    # bukan deteksi: pump yang tertahan tetap masuk fomo_history/paper_trade.
    "fomo_gate_liquidity": config.FOMO_GATE_LIQUIDITY,
    "fomo_alert_core_only": config.FOMO_ALERT_CORE_ONLY,
    # Band harga coin untuk alert FOMO (0 = mati). BEDA LAPISAN dengan
    # `min_price_idr` di bawah: yang itu mencoret pair dari universe scan,
    # yang ini hanya menahan alertnya — pump-nya tetap discan & terekam.
    "fomo_alert_min_price": config.FOMO_ALERT_MIN_PRICE,
    "fomo_alert_max_price": config.FOMO_ALERT_MAX_PRICE,
    "confirmed_only": config.CONFIRMED_ONLY,       # buang candle terakhir (no repaint)
    "min_price_idr": config.MIN_COIN_PRICE_IDR,    # abaikan coin dgn harga < ini (IDR, 0=off)
    # Jam buka pasar: tiap hari jam ini, full scan tambahan (di luar cadence normal).
    # Offset UTC tetap (bukan timezone mesin) supaya konsisten walau bot jalan di
    # server dgn zona waktu berbeda (mis. SGT vs WIB).
    "open_time_enabled": config.OPEN_TIME_ENABLED,
    "open_time_hour": config.OPEN_TIME_HOUR,
    "open_time_minute": config.OPEN_TIME_MINUTE,
    "open_time_utc_offset_min": config.OPEN_TIME_UTC_OFFSET_MIN,
    # Simulasi P&L FOMO (fomo_sim.py): beli saat pump → lacak tiap N detik → jual otomatis.
    "fomo_sim_interval": config.FOMO_SIM_INTERVAL,       # detik (cadence lacak posisi)
    "fomo_sim_auto": config.FOMO_SIM_AUTO_BUY,           # buka posisi otomatis tiap FOMO
    "fomo_sim_auto_sell": config.FOMO_SIM_AUTO_SELL,     # eksekusi exit otomatis (off = jual manual saja)
    "fomo_sim_modal": config.FOMO_SIM_MODAL,             # modal per posisi (IDR)
    "fomo_sim_trail_pct": config.FOMO_SIM_TRAIL_PCT,     # jarak trailing stop dasar (%)
    "fomo_sim_arm_pct": config.FOMO_SIM_ARM_PCT,         # trailing aktif setelah cuan puncak ≥ ini
    "fomo_sim_hard_sl_pct": config.FOMO_SIM_HARD_SL_PCT, # cut rugi (%)
    "fomo_sim_tp_pct": config.FOMO_SIM_TP_PCT,           # ceiling take-profit (%, 0=off)
    "fomo_sim_max_hold_min": config.FOMO_SIM_MAX_HOLD_MIN,  # jual paksa setelah N menit (0=off)
    "fomo_sim_min_price": config.FOMO_SIM_MIN_PRICE,     # harga minimum/unit agar posisi dibuka (0=off)
    # "target"   = bayangan auto_trade (jual di +margin%, tanpa SL/time-cap),
    #              target dibaca dari setting auto_trade_* yang SAMA.
    # "trailing" = strategi lama (trailing dari puncak + SL + TP + time cap).
    "fomo_sim_strategy": config.FOMO_SIM_STRATEGY,
    # Riwayat pump (fomo_history.py): lacak harga+volume TIAP event FOMO (dibeli atau tidak).
    "fomo_scan_keep_hours": config.FOMO_SCAN_KEEP_HOURS,  # lama lacak tiap event pump (jam)
    "fomo_takeout_button": config.FOMO_SCAN_TAKEOUT_BTN,  # tampilkan tombol Take Out di panel Daftar FOMO
    # --- Auto-trade UANG SUNGGUHAN (auto_trade.py) ---
    # Kredensial API SENGAJA TIDAK ADA DI SINI: file ini ikut diunggah ke Google
    # Drive oleh cloud_sync. Key/secret dibaca indodax_api.py dari env atau
    # indodax_api.json yang tidak ikut sync. Yang di bawah cuma tuning.
    "auto_trade_enabled": config.AUTO_TRADE_ENABLED,        # master switch (default OFF)
    "auto_trade_buy": config.AUTO_TRADE_BUY,                # beli otomatis tiap pump new entry
    "auto_trade_sell": config.AUTO_TRADE_SELL,              # pasang limit sell otomatis di target
    "auto_trade_dry_run": config.AUTO_TRADE_DRY_RUN,        # ON = hitung & catat, JANGAN kirim order
    "auto_trade_margin_pct": config.AUTO_TRADE_MARGIN_PCT,  # target jual (+% dari harga beli)
    "auto_trade_margin_basis": config.AUTO_TRADE_MARGIN_BASIS,  # gross | net
    "auto_trade_modal_idr": config.AUTO_TRADE_MODAL_IDR,    # rupiah per pembelian
    "auto_trade_order_type": config.AUTO_TRADE_ORDER_TYPE,  # market | limit
    "auto_trade_slip_pct": config.AUTO_TRADE_SLIP_PCT,      # offset limit beli di atas ask (%)
    "auto_trade_max_spread_pct": config.AUTO_TRADE_MAX_SPREAD_PCT,  # 0 = jangan pernah lewati
    "auto_trade_min_depth_idr": config.AUTO_TRADE_MIN_DEPTH_IDR,    # kedalaman buku minimum utk beli
    # Beli pair yang SAMA berulang dalam satu pump (guard saldo tetap berlaku).
    # Default OFF: menyalakannya memperluas apa yang dibeli dengan uang sungguhan,
    # jadi harus keputusan sadar. Lihat config.AUTO_TRADE_REPEAT_BUY.
    "auto_trade_repeat_buy": config.AUTO_TRADE_REPEAT_BUY,
    # Saringan pump yang layak DIBELI — cermin dari fomo_alert_* tapi knob
    # sendiri, karena gate alert tidak menahan pembelian (lihat
    # config.AUTO_TRADE_MIN_PRICE).
    "auto_trade_min_price": config.AUTO_TRADE_MIN_PRICE,
    "auto_trade_max_price": config.AUTO_TRADE_MAX_PRICE,
    "auto_trade_min_vol_idr": config.AUTO_TRADE_MIN_VOL_IDR,
    "auto_trade_dust_idr": config.AUTO_TRADE_DUST_IDR,      # ambang "masih dianggap pegang coin"
    # --- Segmen Alert: kirim-ke-Telegram independen per kanal. Mematikan salah
    # satu di sini TIDAK mematikan deteksi/backend-nya (dashboard, auto-trade,
    # fomo_sim, fomo_history, alert_log tetap jalan seperti biasa) — hanya
    # menahan pesannya sampai ke Telegram. Pola yang sama seperti accum_enabled
    # vs accum_notify (yang sudah ada), diterapkan ke seluruh kanal termasuk
    # yang sebelumnya sama sekali tidak punya sakelar kirim (teknikal, pra-alert,
    # alert harga manual). `accum_notify` di atas MELAYANI peran yang sama untuk
    # kanal akumulasi — sengaja tidak diduplikasi jadi key baru di sini.
    "alert_technical_enabled": True,   # kirim alert BUY/SELL (level>=1) ke Telegram
    "alert_fomo_enabled": True,        # kirim alert FOMO/pump ke Telegram
    "alert_fomo_early_enabled": True,  # kirim peringatan pump dini ke Telegram
    "alert_prealert_enabled": True,    # kirim pra-alert (skor menanjak) ke Telegram
    "alert_price_enabled": True,       # kirim alert harga manual (price_alert.py) ke Telegram
    "mutes": {},                                   # {pair: until_epoch} — bisukan alert
    "price_alerts": [],                            # alert harga manual (lihat price_alert.py)
    "presets": {},                                 # {nama: {field tuning}} — preset threshold
    # Toggle per segmen dashboard: off = fitur dimatikan & panel disembunyikan.
    "modules": {
        "signals": True,       # daftar sinyal BUY/SELL
        "favorites": True,     # panel + cadence scan coin favorit
        "movers": True,        # top movers 24 jam
        "orderbook": True,     # cek likuiditas / order book
        "price_alerts": True,  # alert harga manual (evaluasi + panel)
        "calculator": True,    # kalkulator position sizing
        "performance": True,   # win-rate (evaluasi + panel)
        "simulation": True,    # simulasi P&L per coin
        # Radar pasar: pra-saring SELURUH pair dari summaries yang sudah
        # di-fetch (nol request tambahan) untuk mempromosikan pair yang sedang
        # bergerak ke scan penuh. Mati = kembali ke perilaku lama, yaitu hanya
        # tier inti + giliran yang discan.
        "radar": True,
        "fomo_early": True,    # peringatan pump dini (+3%/2×), kanal terpisah dari FOMO
        "accumulation": True,  # peringatan akumulasi: volume masuk, harga belum gerak
        "prealert": True,      # pra-alert watchlist yang skornya menanjak
        "fomo_sim": True,      # simulasi P&L FOMO (beli pump → lacak 10s → jual otomatis)
        "fomo_history": True, # riwayat/grafik historis SETIAP event pump (dibeli atau tidak)
        "paper_trade": True,   # paper-trading log: tiap pump dicatat + biaya, tanpa uang asli
        # Auto-trade UANG SUNGGUHAN. Default OFF: satu-satunya segmen yang bisa
        # membelanjakan uang, jadi ia tidak pernah aktif hanya karena dipasang.
        "auto_trade": False,
        "history": True,       # riwayat alert + CSV
        "log": True,           # log realtime
    },
}

# Nama segmen yang valid (untuk validasi patch modules).
_MODULE_KEYS = tuple(_DEFAULTS["modules"].keys())

# Segmen yang defaultnya MATI untuk key yang belum tersimpan. `module_enabled()`
# menganggap key tak dikenal = ON supaya fitur baru langsung terlihat setelah
# upgrade — perilaku yang benar untuk panel, tapi salah total untuk auto_trade:
# `settings.json` yang sudah ada punya dict `modules` TANPA key ini, jadi
# default-ON berarti sekadar meng-upgrade aplikasi menyalakan modul yang bisa
# mengirim order beli. Apa pun yang membelanjakan uang harus dinyalakan sadar.
_MODULE_DEFAULT_OFF = frozenset({"auto_trade"})


def _norm_favorites(items: Any) -> list:
    """Normalisasi daftar favorit: lowercase, unik, buang kosong, jaga urutan."""
    if not isinstance(items, (list, tuple)):
        return []
    out: list = []
    for it in items:
        k = str(it).strip().lower()
        if k and k not in out:
            out.append(k)
    return out

_data: Dict[str, Any] = {}


def _load() -> None:
    global _data
    merged = dict(_DEFAULTS)
    if os.path.exists(_PATH):
        try:
            with open(_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for key in _DEFAULTS:
                    if key in saved:
                        merged[key] = saved[key]
        except (OSError, json.JSONDecodeError):
            pass
    _data = merged


def _save_locked() -> None:
    tmp = _PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _PATH)
    except OSError:
        return
    # Sinkron ke Google Drive (debounced, no-op bila sync nonaktif).
    cloud_sync.push(os.path.basename(_PATH), _PATH)


# Tarik versi cloud terbaru sebelum load pertama (multi-device). No-op bila sync
# nonaktif; file lokal dipakai apa adanya.
cloud_sync.pull(os.path.basename(_PATH), _PATH)
_load()


def get_all() -> Dict[str, Any]:
    with _LOCK:
        return dict(_data)


def get(key: str, default: Any = None) -> Any:
    with _LOCK:
        return _data.get(key, default)


def update(patch: Dict[str, Any]) -> Dict[str, Any]:
    """Perbarui sebagian setting lalu simpan. Kembalikan snapshot terbaru."""
    with _LOCK:
        for key in ("bot_token", "chat_id"):
            if key in patch and patch[key] is not None:
                _data[key] = str(patch[key]).strip()

        if patch.get("interval_scan") is not None:
            try:
                _data["interval_scan"] = max(10, int(patch["interval_scan"]))
            except (TypeError, ValueError):
                pass

        if patch.get("favorites_interval") is not None:
            try:
                _data["favorites_interval"] = max(10, int(patch["favorites_interval"]))
            except (TypeError, ValueError):
                pass

        if "favorites" in patch and patch["favorites"] is not None:
            _data["favorites"] = _norm_favorites(patch["favorites"])

        if patch.get("primary_tf") is not None:
            tf = str(patch["primary_tf"]).strip()
            if tf in config.TIMEFRAMES:
                _data["primary_tf"] = tf

        if patch.get("trend_tf") is not None:
            tf = str(patch["trend_tf"]).strip()
            if tf in config.TIMEFRAMES:
                _data["trend_tf"] = tf

        if patch.get("log_lines") is not None:
            try:
                _data["log_lines"] = max(10, min(1000, int(patch["log_lines"])))
            except (TypeError, ValueError):
                pass

        if "fomo_enabled" in patch and patch["fomo_enabled"] is not None:
            _data["fomo_enabled"] = bool(patch["fomo_enabled"])

        if "confirmed_only" in patch and patch["confirmed_only"] is not None:
            _data["confirmed_only"] = bool(patch["confirmed_only"])

        if patch.get("min_price_idr") is not None:
            try:
                _data["min_price_idr"] = max(0.0, float(patch["min_price_idr"]))
            except (TypeError, ValueError):
                pass

        if "open_time_enabled" in patch and patch["open_time_enabled"] is not None:
            _data["open_time_enabled"] = bool(patch["open_time_enabled"])

        if patch.get("open_time_hour") is not None:
            try:
                _data["open_time_hour"] = max(0, min(23, int(patch["open_time_hour"])))
            except (TypeError, ValueError):
                pass

        if patch.get("open_time_minute") is not None:
            try:
                _data["open_time_minute"] = max(0, min(59, int(patch["open_time_minute"])))
            except (TypeError, ValueError):
                pass

        if patch.get("open_time_utc_offset_min") is not None:
            try:
                _data["open_time_utc_offset_min"] = max(-720, min(840, int(patch["open_time_utc_offset_min"])))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_price_pct") is not None:
            try:
                _data["fomo_price_pct"] = max(0.5, float(patch["fomo_price_pct"]))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_volume_mult") is not None:
            try:
                _data["fomo_volume_mult"] = max(1.0, float(patch["fomo_volume_mult"]))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_slow_window_hours") is not None:
            try:
                _data["fomo_slow_window_hours"] = max(0.25, min(12.0, float(patch["fomo_slow_window_hours"])))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_slow_price_pct") is not None:
            try:
                _data["fomo_slow_price_pct"] = max(0.5, float(patch["fomo_slow_price_pct"]))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_slow_vol_mult") is not None:
            try:
                _data["fomo_slow_vol_mult"] = max(1.0, float(patch["fomo_slow_vol_mult"]))
            except (TypeError, ValueError):
                pass

        # --- Peringatan pump DINI (fomo_early) ---
        if "fomo_early_enabled" in patch and patch["fomo_early_enabled"] is not None:
            _data["fomo_early_enabled"] = bool(patch["fomo_early_enabled"])

        if patch.get("fomo_early_price_pct") is not None:
            try:
                _data["fomo_early_price_pct"] = max(0.5, float(patch["fomo_early_price_pct"]))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_early_vol_mult") is not None:
            try:
                _data["fomo_early_vol_mult"] = max(1.0, float(patch["fomo_early_vol_mult"]))
            except (TypeError, ValueError):
                pass

        # --- Akumulasi (pra-pump) ---
        if "accum_enabled" in patch and patch["accum_enabled"] is not None:
            _data["accum_enabled"] = bool(patch["accum_enabled"])

        if "accum_notify" in patch and patch["accum_notify"] is not None:
            _data["accum_notify"] = bool(patch["accum_notify"])

        if patch.get("accum_vol_mult") is not None:
            try:
                _data["accum_vol_mult"] = max(1.0, float(patch["accum_vol_mult"]))
            except (TypeError, ValueError):
                pass

        if patch.get("accum_max_price_pct") is not None:
            try:
                _data["accum_max_price_pct"] = max(0.1, float(patch["accum_max_price_pct"]))
            except (TypeError, ValueError):
                pass

        if patch.get("accum_max_slow_pct") is not None:
            try:
                _data["accum_max_slow_pct"] = max(0.1, float(patch["accum_max_slow_pct"]))
            except (TypeError, ValueError):
                pass

        if patch.get("accum_rsi_max") is not None:
            try:
                _data["accum_rsi_max"] = max(1.0, min(100.0, float(patch["accum_rsi_max"])))
            except (TypeError, ValueError):
                pass

        # --- Pra-alert (watchlist yang skornya menanjak) ---
        if patch.get("prealert_score") is not None:
            try:
                _data["prealert_score"] = max(0, min(100, int(patch["prealert_score"])))
            except (TypeError, ValueError):
                pass

        if patch.get("prealert_min_delta") is not None:
            try:
                _data["prealert_min_delta"] = max(1, int(patch["prealert_min_delta"]))
            except (TypeError, ValueError):
                pass

        # Gate likuiditas khusus FOMO. Batas atas 0..config.MAX_SPREAD_PCT: gate
        # ini lapis KEDUA di belakang gate umum, jadi menyetelnya di atas ambang
        # umum tidak akan pernah berpengaruh — lebih baik dijepit daripada
        # membuat user mengira sudah melonggarkan sesuatu.
        if patch.get("fomo_max_spread_pct") is not None:
            try:
                _data["fomo_max_spread_pct"] = max(
                    0.0, min(config.MAX_SPREAD_PCT, float(patch["fomo_max_spread_pct"]))
                )
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_min_depth_idr") is not None:
            try:
                _data["fomo_min_depth_idr"] = max(0.0, float(patch["fomo_min_depth_idr"]))
            except (TypeError, ValueError):
                pass

        if "fomo_gate_liquidity" in patch and patch["fomo_gate_liquidity"] is not None:
            _data["fomo_gate_liquidity"] = bool(patch["fomo_gate_liquidity"])

        if "fomo_alert_core_only" in patch and patch["fomo_alert_core_only"] is not None:
            _data["fomo_alert_core_only"] = bool(patch["fomo_alert_core_only"])

        for _k in ("fomo_alert_min_price", "fomo_alert_max_price"):
            if patch.get(_k) is not None:
                try:
                    _data[_k] = max(0.0, float(patch[_k]))
                except (TypeError, ValueError):
                    pass
        # Band terbalik (min >= max, keduanya aktif) akan menahan SEMUA alert
        # FOMO tanpa jejak yang jelas — tolak diam-diam ke default.
        if (_data["fomo_alert_min_price"] > 0 and _data["fomo_alert_max_price"] > 0
                and _data["fomo_alert_min_price"] >= _data["fomo_alert_max_price"]):
            _data["fomo_alert_min_price"] = config.FOMO_ALERT_MIN_PRICE
            _data["fomo_alert_max_price"] = config.FOMO_ALERT_MAX_PRICE

        # --- Simulasi P&L FOMO ---
        if "fomo_sim_auto" in patch and patch["fomo_sim_auto"] is not None:
            _data["fomo_sim_auto"] = bool(patch["fomo_sim_auto"])

        if "fomo_sim_auto_sell" in patch and patch["fomo_sim_auto_sell"] is not None:
            _data["fomo_sim_auto_sell"] = bool(patch["fomo_sim_auto_sell"])

        if patch.get("fomo_sim_strategy") is not None:
            v = str(patch["fomo_sim_strategy"]).strip().lower()
            if v in ("target", "trailing"):
                _data["fomo_sim_strategy"] = v

        if patch.get("fomo_sim_interval") is not None:
            try:
                _data["fomo_sim_interval"] = max(5, int(patch["fomo_sim_interval"]))
            except (TypeError, ValueError):
                pass

        if patch.get("fomo_sim_modal") is not None:
            try:
                _data["fomo_sim_modal"] = max(1000, int(patch["fomo_sim_modal"]))
            except (TypeError, ValueError):
                pass

        for _k, _lo in (
            ("fomo_sim_trail_pct", 0.5),
            ("fomo_sim_arm_pct", 0.0),
            ("fomo_sim_hard_sl_pct", 0.5),
            ("fomo_sim_tp_pct", 0.0),
            ("fomo_sim_max_hold_min", 0.0),
            ("fomo_sim_min_price", 0.0),
        ):
            if patch.get(_k) is not None:
                try:
                    _data[_k] = max(_lo, float(patch[_k]))
                except (TypeError, ValueError):
                    pass

        # --- Riwayat pump (fomo_history.py) ---
        if patch.get("fomo_scan_keep_hours") is not None:
            try:
                _data["fomo_scan_keep_hours"] = max(0.5, min(168.0, float(patch["fomo_scan_keep_hours"])))
            except (TypeError, ValueError):
                pass

        if "fomo_takeout_button" in patch and patch["fomo_takeout_button"] is not None:
            _data["fomo_takeout_button"] = bool(patch["fomo_takeout_button"])

        # --- Segmen Alert: kirim-ke-Telegram independen per kanal ---
        for _k in (
            "alert_technical_enabled",
            "alert_fomo_enabled",
            "alert_fomo_early_enabled",
            "alert_prealert_enabled",
            "alert_price_enabled",
        ):
            if _k in patch and patch[_k] is not None:
                _data[_k] = bool(patch[_k])

        # --- Auto-trade uang sungguhan ---
        # `auto_trade_repeat_buy` ikut di sini (bukan di _RESETTABLE) karena ia
        # memperluas apa yang DIBELI, sama kategorinya dengan empat sakelar di
        # atas: memuat preset ambang tidak boleh diam-diam menyalakannya.
        for _k in ("auto_trade_enabled", "auto_trade_buy", "auto_trade_sell",
                   "auto_trade_dry_run", "auto_trade_repeat_buy"):
            if _k in patch and patch[_k] is not None:
                _data[_k] = bool(patch[_k])

        # Margin dijepit 0,5%..100%. Batas bawah bukan gaya-gayaan: target di
        # bawah biaya pulang-pergi (fee beli 0,3% + spread) rugi secara
        # struktural walau harganya bergerak persis seperti yang diharapkan.
        if patch.get("auto_trade_margin_pct") is not None:
            try:
                _data["auto_trade_margin_pct"] = max(0.5, min(100.0, float(patch["auto_trade_margin_pct"])))
            except (TypeError, ValueError):
                pass

        if patch.get("auto_trade_margin_basis") is not None:
            v = str(patch["auto_trade_margin_basis"]).strip().lower()
            if v in ("gross", "net"):
                _data["auto_trade_margin_basis"] = v

        if patch.get("auto_trade_order_type") is not None:
            v = str(patch["auto_trade_order_type"]).strip().lower()
            if v in ("market", "limit"):
                _data["auto_trade_order_type"] = v

        if patch.get("auto_trade_modal_idr") is not None:
            try:
                _data["auto_trade_modal_idr"] = max(10_000, int(patch["auto_trade_modal_idr"]))
            except (TypeError, ValueError):
                pass

        for _k, _lo, _hi in (
            ("auto_trade_slip_pct", 0.0, 5.0),
            ("auto_trade_max_spread_pct", 0.0, 50.0),
            ("auto_trade_dust_idr", 0.0, 10_000_000.0),
            ("auto_trade_min_price", 0.0, 1e12),
            ("auto_trade_max_price", 0.0, 1e12),
            ("auto_trade_min_vol_idr", 0.0, 1e15),
            ("auto_trade_min_depth_idr", 0.0, 1e15),
        ):
            if patch.get(_k) is not None:
                try:
                    _data[_k] = max(_lo, min(_hi, float(patch[_k])))
                except (TypeError, ValueError):
                    pass
        # Band terbalik = tidak ada pump yang pernah lolos. Untuk jalur alert itu
        # cuma sunyi; di sini artinya bot berhenti beli tanpa sebab yang terlihat.
        if (_data["auto_trade_min_price"] > 0 and _data["auto_trade_max_price"] > 0
                and _data["auto_trade_min_price"] >= _data["auto_trade_max_price"]):
            _data["auto_trade_min_price"] = config.AUTO_TRADE_MIN_PRICE
            _data["auto_trade_max_price"] = config.AUTO_TRADE_MAX_PRICE

        if isinstance(patch.get("modules"), dict):
            mods = dict(_data.get("modules", {}))
            for k, v in patch["modules"].items():
                if k in _MODULE_KEYS:
                    mods[k] = bool(v)
            _data["modules"] = mods

        if "enabled" in patch and patch["enabled"] is not None:
            _data["enabled"] = bool(patch["enabled"])

        _save_locked()
        return dict(_data)


def module_enabled(name: str) -> bool:
    """True bila segmen `name` aktif. Default True untuk key yang belum
    tersimpan, kecuali yang terdaftar di `_MODULE_DEFAULT_OFF`."""
    with _LOCK:
        mods = _data.get("modules", {}) or {}
        return bool(mods.get(name, name not in _MODULE_DEFAULT_OFF))


def get_modules() -> Dict[str, bool]:
    """Salinan status semua segmen (lengkap dengan default untuk key baru)."""
    with _LOCK:
        mods = dict(_data.get("modules", {}) or {})
    return {k: bool(mods.get(k, k not in _MODULE_DEFAULT_OFF)) for k in _MODULE_KEYS}


# Field tuning yang dikembalikan ke default saat reset. Kredensial (bot_token,
# chat_id) dan status runtime (enabled) sengaja TIDAK direset agar reset tidak
# memutus Telegram atau mematikan sistem yang sedang berjalan.
_RESETTABLE = (
    "interval_scan",
    "favorites_interval",
    "primary_tf",
    "trend_tf",
    "log_lines",
    "favorites",
    "fomo_enabled",
    "fomo_price_pct",
    "fomo_volume_mult",
    "fomo_slow_window_hours",
    "fomo_slow_price_pct",
    "fomo_slow_vol_mult",
    "fomo_early_enabled",
    "fomo_early_price_pct",
    "fomo_early_vol_mult",
    "accum_enabled",
    "accum_notify",
    "accum_vol_mult",
    "accum_max_price_pct",
    "accum_max_slow_pct",
    "accum_rsi_max",
    "prealert_score",
    "prealert_min_delta",
    "fomo_max_spread_pct",
    "fomo_min_depth_idr",
    "fomo_gate_liquidity",
    "fomo_alert_core_only",
    "fomo_alert_min_price",
    "fomo_alert_max_price",
    "confirmed_only",
    "min_price_idr",
    "open_time_enabled",
    "open_time_hour",
    "open_time_minute",
    "open_time_utc_offset_min",
    "fomo_sim_interval",
    "fomo_sim_auto",
    "fomo_sim_auto_sell",
    "fomo_sim_modal",
    "fomo_sim_trail_pct",
    "fomo_sim_arm_pct",
    "fomo_sim_hard_sl_pct",
    "fomo_sim_tp_pct",
    "fomo_sim_max_hold_min",
    "fomo_sim_min_price",
    "fomo_sim_strategy",
    "fomo_scan_keep_hours",
    "fomo_takeout_button",
    "alert_technical_enabled",
    "alert_fomo_enabled",
    "alert_fomo_early_enabled",
    "alert_prealert_enabled",
    "alert_price_enabled",
    # Tuning auto-trade ikut direset/disimpan preset. Empat SAKLARNYA
    # (auto_trade_enabled/buy/sell/dry_run) SENGAJA TIDAK ada di sini: itu status
    # runtime seperti `enabled`, bukan tuning. Kalau ikut, memuat preset lama
    # bisa menyalakan perdagangan uang sungguhan sebagai efek samping dari
    # mengganti profil threshold — dan mematikan dry-run tanpa diminta.
    "auto_trade_margin_pct",
    "auto_trade_margin_basis",
    "auto_trade_modal_idr",
    "auto_trade_order_type",
    "auto_trade_slip_pct",
    "auto_trade_max_spread_pct",
    "auto_trade_min_price",
    "auto_trade_max_price",
    "auto_trade_min_vol_idr",
    "auto_trade_min_depth_idr",
    "auto_trade_dust_idr",
    "modules",
)


def reset_defaults() -> Dict[str, Any]:
    """Kembalikan field tuning ke nilai default. Token/chat/enabled dipertahankan."""
    with _LOCK:
        for key in _RESETTABLE:
            default = _DEFAULTS[key]
            if isinstance(default, list):
                _data[key] = list(default)
            elif isinstance(default, dict):
                _data[key] = dict(default)
            else:
                _data[key] = default
        _save_locked()
        return dict(_data)


def add_favorite(pair: str) -> list:
    """Tambah satu pair ke favorit (idempotent). Kembalikan daftar terbaru."""
    with _LOCK:
        favs = _norm_favorites(_data.get("favorites", []))
        k = str(pair).strip().lower()
        if k and k not in favs:
            favs.append(k)
        _data["favorites"] = favs
        _save_locked()
        return list(favs)


def remove_favorite(pair: str) -> list:
    """Hapus satu pair dari favorit. Kembalikan daftar terbaru."""
    with _LOCK:
        k = str(pair).strip().lower()
        favs = [f for f in _norm_favorites(_data.get("favorites", [])) if f != k]
        _data["favorites"] = favs
        _save_locked()
        return list(favs)


# --------------------------------------------------------------------------- #
# Mute (bisukan alert per pair, mis. via command Telegram /mute)
# --------------------------------------------------------------------------- #
import time as _time  # noqa: E402  (impor lokal agar modul tetap ringan)


def _prune_mutes_locked() -> dict:
    now = _time.time()
    mutes = _data.get("mutes", {}) or {}
    mutes = {k: v for k, v in mutes.items() if float(v) > now}
    _data["mutes"] = mutes
    return mutes


def add_mute(pair: str, seconds: float) -> float:
    """Bisukan alert pair selama `seconds` detik. Kembalikan epoch berakhir."""
    with _LOCK:
        k = str(pair).strip().lower()
        until = _time.time() + max(1.0, float(seconds))
        mutes = _prune_mutes_locked()
        mutes[k] = until
        _data["mutes"] = mutes
        _save_locked()
        return until


def remove_mute(pair: str) -> None:
    with _LOCK:
        k = str(pair).strip().lower()
        mutes = _prune_mutes_locked()
        mutes.pop(k, None)
        _data["mutes"] = mutes
        _save_locked()


def clear_mutes() -> None:
    with _LOCK:
        _data["mutes"] = {}
        _save_locked()


def is_muted(pair: str) -> bool:
    with _LOCK:
        mutes = _prune_mutes_locked()
        return str(pair).strip().lower() in mutes


def muted_pairs() -> dict:
    """Salinan {pair: until_epoch} yang masih aktif."""
    with _LOCK:
        return dict(_prune_mutes_locked())


# --------------------------------------------------------------------------- #
# Alert harga manual (dipakai price_alert.py) — daftar dict
# --------------------------------------------------------------------------- #
def set_price_alerts(items: list) -> list:
    with _LOCK:
        _data["price_alerts"] = list(items or [])
        _save_locked()
        return list(_data["price_alerts"])


def get_price_alerts() -> list:
    with _LOCK:
        return list(_data.get("price_alerts", []))


# --------------------------------------------------------------------------- #
# Preset profil threshold (scalping vs swing, dsb.)
# --------------------------------------------------------------------------- #
def save_preset(name: str) -> list:
    """Simpan nilai field tuning saat ini sebagai preset bernama `name`."""
    name = str(name).strip()[:40]
    if not name:
        return list_presets()
    with _LOCK:
        snap = {}
        for key in _RESETTABLE:
            v = _data.get(key)
            snap[key] = list(v) if isinstance(v, list) else v
        presets = dict(_data.get("presets", {}))
        presets[name] = snap
        _data["presets"] = presets
        _save_locked()
        return sorted(presets.keys())


def load_preset(name: str) -> Dict[str, Any]:
    """Terapkan preset ke field tuning aktif. Kembalikan settings terbaru."""
    with _LOCK:
        preset = dict(_data.get("presets", {})).get(str(name).strip())
        if preset:
            for key in _RESETTABLE:
                if key in preset:
                    v = preset[key]
                    _data[key] = list(v) if isinstance(v, list) else v
            _save_locked()
        return dict(_data)


def delete_preset(name: str) -> list:
    with _LOCK:
        presets = dict(_data.get("presets", {}))
        presets.pop(str(name).strip(), None)
        _data["presets"] = presets
        _save_locked()
        return sorted(presets.keys())


def list_presets() -> list:
    with _LOCK:
        return sorted(_data.get("presets", {}).keys())
