"""
webapp.py
=========

Dashboard web sederhana untuk Indodax EWS.

Fitur:
  - Input Bot Token & Chat ID (disimpan ke settings.json, berlaku live).
  - Toggle EWS ON/OFF.
  - Set interval scan (hanya bisa diubah saat EWS OFF).
  - Status engine (pair dipantau, scan terakhir, alert terkirim, uptime).
  - Log realtime: 20 baris terakhir, auto-refresh.

Jalankan:
    py webapp.py
lalu buka http://127.0.0.1:8000

Secara default hanya bisa diakses dari komputer ini (127.0.0.1). Untuk akses dari
HP/jaringan, set EWS_WEB_HOST=0.0.0.0 (hati-hati: token bot jadi terekspos di LAN).
"""

from __future__ import annotations

import os

from flask import Flask, Response, jsonify, request

import config
import costs
import settings_store
import alert_log
import performance
import simulation
import fomo_sim
import fomo_history
import paper_trade
import price_alert
import auto_trade
import indodax_api
from engine import Engine
from telegram import TelegramNotifier, esc
from utils import setup_logging, format_idr

log = setup_logging()
app = Flask(__name__)

_engine = Engine()
_engine.start_thread()

# Bot Telegram dua arah (control-on-the-go). Provider di-suntik dari engine.
from bot_commands import BotCommander  # noqa: E402

_bot = BotCommander(
    status_fn=_engine.status_text,
    scan_fn=_engine.scan_pair_text,
    favorites_fn=_engine.favorites_text,
    movers_fn=_engine.movers_text,
)
_bot.start()

# Notifier terpisah untuk pesan kontrol/konfigurasi dari dashboard. Token & chat
# di-resolve live dari settings_store, jadi setelah ganti config pesan konfirmasi
# otomatis terkirim ke tujuan yang baru (sekaligus jadi tes koneksi).
_notifier = TelegramNotifier()


def _notify(text: str) -> None:
    """Kirim notif kontrol/konfigurasi; kegagalan tidak boleh menggagalkan request."""
    try:
        _notifier.send(text)
    except Exception as exc:  # noqa: BLE001 - request harus tetap sukses
        log.warning("Notif Telegram (kontrol) gagal: %s", exc)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def tail(path: str, n: int = 20, block: int = 16384) -> list[str]:
    """Baca n baris terakhir dari file secara efisien (dari ujung)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            data = b""
            while size > 0 and data.count(b"\n") <= n:
                read = min(block, size)
                size -= read
                f.seek(size)
                data = f.read(read) + data
            lines = data.decode("utf-8", "replace").splitlines()
            return lines[-n:]
    except OSError:
        return []


def _mask(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 10:
        return "•" * len(token)
    return token[:6] + "…" + token[-4:]


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
@app.get("/api/status")
def api_status():
    s = settings_store.get_all()
    st = _engine.status()
    return jsonify(
        {
            "enabled": s["enabled"],
            "interval_scan": s["interval_scan"],
            "bot_token": s["bot_token"],
            "bot_token_masked": _mask(s["bot_token"]),
            "chat_id": s["chat_id"],
            "telegram_ready": bool(s["bot_token"]) and bool(s["chat_id"]),
            "favorites_interval": s["favorites_interval"],
            "primary_tf": s["primary_tf"],
            "trend_tf": s["trend_tf"],
            "timeframes": list(config.TIMEFRAMES.keys()),
            "log_lines": s["log_lines"],
            "fomo_enabled": s["fomo_enabled"],
            "fomo_price_pct": s["fomo_price_pct"],
            "fomo_volume_mult": s["fomo_volume_mult"],
            "fomo_slow_window_hours": s["fomo_slow_window_hours"],
            "fomo_slow_price_pct": s["fomo_slow_price_pct"],
            "fomo_slow_vol_mult": s["fomo_slow_vol_mult"],
            "fomo_early_enabled": s["fomo_early_enabled"],
            "fomo_early_price_pct": s["fomo_early_price_pct"],
            "fomo_early_vol_mult": s["fomo_early_vol_mult"],
            "accum_enabled": s["accum_enabled"],
            "accum_notify": s["accum_notify"],
            "accum_vol_mult": s["accum_vol_mult"],
            "accum_max_price_pct": s["accum_max_price_pct"],
            "accum_max_slow_pct": s["accum_max_slow_pct"],
            "accum_rsi_max": s["accum_rsi_max"],
            "prealert_score": s["prealert_score"],
            "prealert_min_delta": s["prealert_min_delta"],
            "fomo_max_spread_pct": s["fomo_max_spread_pct"],
            "fomo_min_depth_idr": s["fomo_min_depth_idr"],
            "alert_technical_enabled": s["alert_technical_enabled"],
            "alert_fomo_enabled": s["alert_fomo_enabled"],
            "alert_fomo_early_enabled": s["alert_fomo_early_enabled"],
            "alert_prealert_enabled": s["alert_prealert_enabled"],
            "alert_price_enabled": s["alert_price_enabled"],
            "max_spread_pct_cap": config.MAX_SPREAD_PCT,
            "fee_taker_pct": costs.FEE_TAKER_PCT,
            "open_time_enabled": s["open_time_enabled"],
            "open_time_hour": s["open_time_hour"],
            "open_time_minute": s["open_time_minute"],
            "open_time_utc_offset_min": s["open_time_utc_offset_min"],
            "confirmed_only": s["confirmed_only"],
            "min_price_idr": s["min_price_idr"],
            "fomo_sim_auto": s["fomo_sim_auto"],
            "fomo_sim_auto_sell": s["fomo_sim_auto_sell"],
            "fomo_sim_modal": s["fomo_sim_modal"],
            "fomo_sim_interval": s["fomo_sim_interval"],
            "fomo_sim_trail_pct": s["fomo_sim_trail_pct"],
            "fomo_sim_hard_sl_pct": s["fomo_sim_hard_sl_pct"],
            "fomo_sim_tp_pct": s["fomo_sim_tp_pct"],
            "fomo_sim_arm_pct": s["fomo_sim_arm_pct"],
            "fomo_sim_max_hold_min": s["fomo_sim_max_hold_min"],
            "fomo_sim_strategy": s["fomo_sim_strategy"],
            "fomo_scan_keep_hours": s["fomo_scan_keep_hours"],
            "fomo_takeout_button": s["fomo_takeout_button"],
            "auto_trade_enabled": s["auto_trade_enabled"],
            "auto_trade_buy": s["auto_trade_buy"],
            "auto_trade_sell": s["auto_trade_sell"],
            "auto_trade_dry_run": s["auto_trade_dry_run"],
            "auto_trade_margin_pct": s["auto_trade_margin_pct"],
            "auto_trade_margin_basis": s["auto_trade_margin_basis"],
            "auto_trade_modal_idr": s["auto_trade_modal_idr"],
            "auto_trade_order_type": s["auto_trade_order_type"],
            "auto_trade_slip_pct": s["auto_trade_slip_pct"],
            "auto_trade_max_spread_pct": s["auto_trade_max_spread_pct"],
            "auto_trade_min_depth_idr": s["auto_trade_min_depth_idr"],
            "auto_trade_repeat_buy": s["auto_trade_repeat_buy"],
            "auto_trade_dust_idr": s["auto_trade_dust_idr"],
            "auto_trade_configured": indodax_api.configured(),
            "auto_trade_cred_source": indodax_api.credential_source(),
            "auto_trade_cred_file": indodax_api.CRED_FILE,
            "presets": settings_store.list_presets(),
            "modules": settings_store.get_modules(),
            **st,
        }
    )


@app.post("/api/settings")
def api_settings():
    body = request.get_json(force=True, silent=True) or {}
    patch: dict = {}
    if "bot_token" in body:
        patch["bot_token"] = body["bot_token"]
    if "chat_id" in body:
        patch["chat_id"] = body["chat_id"]
    if "interval_scan" in body:
        if settings_store.get("enabled", False):
            return (
                jsonify({"ok": False, "error": "Matikan EWS dulu untuk mengubah interval."}),
                400,
            )
        patch["interval_scan"] = body["interval_scan"]
    if "favorites_interval" in body:
        patch["favorites_interval"] = body["favorites_interval"]
    if "primary_tf" in body:
        patch["primary_tf"] = body["primary_tf"]
    if "trend_tf" in body:
        patch["trend_tf"] = body["trend_tf"]
    if "log_lines" in body:
        patch["log_lines"] = body["log_lines"]
    if "fomo_enabled" in body:
        patch["fomo_enabled"] = body["fomo_enabled"]
    if "fomo_price_pct" in body:
        patch["fomo_price_pct"] = body["fomo_price_pct"]
    if "fomo_volume_mult" in body:
        patch["fomo_volume_mult"] = body["fomo_volume_mult"]
    if "confirmed_only" in body:
        patch["confirmed_only"] = body["confirmed_only"]
    if "open_time_enabled" in body:
        patch["open_time_enabled"] = body["open_time_enabled"]
    if "fomo_takeout_button" in body:
        patch["fomo_takeout_button"] = body["fomo_takeout_button"]
    for _k in (
        "fomo_slow_window_hours", "fomo_slow_price_pct", "fomo_slow_vol_mult",
        "open_time_hour", "open_time_minute", "open_time_utc_offset_min",
        "fomo_sim_auto", "fomo_sim_auto_sell", "fomo_sim_modal", "fomo_sim_interval",
        "fomo_sim_trail_pct", "fomo_sim_hard_sl_pct", "fomo_sim_tp_pct",
        "fomo_sim_arm_pct", "fomo_sim_max_hold_min", "fomo_sim_strategy",
        "fomo_scan_keep_hours",
        "fomo_early_enabled", "fomo_early_price_pct", "fomo_early_vol_mult",
        "accum_enabled", "accum_notify", "accum_vol_mult", "accum_max_price_pct",
        "accum_max_slow_pct", "accum_rsi_max",
        "prealert_score", "prealert_min_delta",
        "min_price_idr", "fomo_max_spread_pct", "fomo_min_depth_idr",
        "alert_technical_enabled", "alert_fomo_enabled",
        "alert_fomo_early_enabled", "alert_prealert_enabled", "alert_price_enabled",
        "auto_trade_enabled", "auto_trade_buy", "auto_trade_sell",
        "auto_trade_dry_run", "auto_trade_margin_pct", "auto_trade_margin_basis",
        "auto_trade_modal_idr", "auto_trade_order_type", "auto_trade_slip_pct",
        "auto_trade_max_spread_pct", "auto_trade_min_depth_idr",
        "auto_trade_repeat_buy", "auto_trade_dust_idr",
    ):
        if _k in body:
            patch[_k] = body[_k]
    if isinstance(body.get("modules"), dict):
        patch["modules"] = body["modules"]
    settings_store.update(patch)
    log.info("Settings diperbarui via UI (keys=%s).", list(patch.keys()))

    # Notif konfirmasi ke Telegram (token/chat kosong tidak masalah: diabaikan).
    changed: list[str] = []
    if "interval_scan" in patch:
        changed.append(f"Interval scan → <b>{esc(patch['interval_scan'])}s</b>")
    if "favorites_interval" in patch:
        changed.append(f"Interval favorit → <b>{esc(patch['favorites_interval'])}s</b>")
    if "primary_tf" in patch:
        changed.append(f"Timeframe utama → <b>{esc(patch['primary_tf'])}</b>")
    if "trend_tf" in patch:
        changed.append(f"Timeframe tren → <b>{esc(patch['trend_tf'])}</b>")
    if "fomo_enabled" in patch:
        changed.append(f"FOMO detector → <b>{'ON' if patch['fomo_enabled'] else 'OFF'}</b>")
    if "fomo_price_pct" in patch:
        changed.append(f"Ambang FOMO harga → <b>+{esc(patch['fomo_price_pct'])}%</b>")
    if "fomo_volume_mult" in patch:
        changed.append(f"Ambang FOMO volume → <b>{esc(patch['fomo_volume_mult'])}×</b>")
    if "fomo_slow_window_hours" in patch:
        changed.append(f"Jendela FOMO bertahap → <b>{esc(patch['fomo_slow_window_hours'])} jam</b>")
    if "fomo_slow_price_pct" in patch:
        changed.append(f"Ambang FOMO bertahap harga → <b>+{esc(patch['fomo_slow_price_pct'])}%</b>")
    if "fomo_slow_vol_mult" in patch:
        changed.append(f"Ambang FOMO bertahap volume → <b>{esc(patch['fomo_slow_vol_mult'])}×</b>")
    if "fomo_max_spread_pct" in patch:
        _sp = float(settings_store.get("fomo_max_spread_pct", config.FOMO_MAX_SPREAD_PCT))
        changed.append(
            f"Spread maks alert FOMO → <b>{_sp:.2f}%</b> "
            f"(breakeven {costs.breakeven_pct(_sp):.2f}%)"
        )
    if "fomo_min_depth_idr" in patch:
        changed.append(
            f"Kedalaman buku min FOMO → <b>{format_idr(settings_store.get('fomo_min_depth_idr', 0))}</b>"
        )
    if "open_time_enabled" in patch:
        changed.append(f"Full scan waktu buka → <b>{'ON' if patch['open_time_enabled'] else 'OFF'}</b>")
    if "open_time_hour" in patch or "open_time_minute" in patch:
        _oh = int(settings_store.get("open_time_hour", config.OPEN_TIME_HOUR))
        _om = int(settings_store.get("open_time_minute", config.OPEN_TIME_MINUTE))
        changed.append(f"Jam buka → <b>{_oh:02d}:{_om:02d}</b>")
    if "open_time_utc_offset_min" in patch:
        changed.append(f"Offset UTC jam buka → <b>{esc(patch['open_time_utc_offset_min'])} menit</b>")
    if "fomo_sim_auto" in patch:
        changed.append(f"FOMO-sim auto-buy → <b>{'ON' if patch['fomo_sim_auto'] else 'OFF'}</b>")
    if "fomo_sim_auto_sell" in patch:
        changed.append(f"FOMO-sim auto-sell → <b>{'ON' if patch['fomo_sim_auto_sell'] else 'OFF'}</b>")
    if "fomo_scan_keep_hours" in patch:
        changed.append(f"Keep scan riwayat pump → <b>{esc(patch['fomo_scan_keep_hours'])}j</b>")
    if "fomo_takeout_button" in patch:
        changed.append(f"Tombol Take Out Daftar FOMO → <b>{'ON' if patch['fomo_takeout_button'] else 'OFF'}</b>")
    if "min_price_idr" in patch:
        changed.append(f"Harga minimum coin → <b>Rp {esc(patch['min_price_idr'])}</b>")
    _ALERT_LABELS = {
        "alert_technical_enabled": "🔔 Alert Teknikal (BUY/SELL)",
        "alert_fomo_enabled": "🔔 Alert FOMO",
        "alert_fomo_early_enabled": "🔔 Peringatan pump dini",
        "alert_prealert_enabled": "🔔 Pra-alert",
        "alert_price_enabled": "🔔 Alert harga manual",
    }
    for _k, _lbl in _ALERT_LABELS.items():
        if _k in patch:
            changed.append(f"{_lbl} → <b>{'ON' if patch[_k] else 'OFF (deteksi tetap jalan)'}</b>")
    # Perubahan saklar auto-trade selalu diumumkan ke Telegram: ini satu-satunya
    # setting yang bisa membelanjakan uang, jadi tidak boleh berubah diam-diam
    # dari browser yang kebetulan masih terbuka.
    if "auto_trade_enabled" in patch:
        changed.append(
            f"🤖 AUTO-TRADE → <b>{'AKTIF' if patch['auto_trade_enabled'] else 'NONAKTIF'}</b>"
        )
    if "auto_trade_dry_run" in patch:
        changed.append(
            "🤖 Mode auto-trade → <b>"
            + ("DRY RUN (order tidak dikirim)" if patch["auto_trade_dry_run"]
               else "⚠️ LIVE — UANG SUNGGUHAN")
            + "</b>"
        )
    if "auto_trade_buy" in patch:
        changed.append(f"🤖 Auto-buy → <b>{'ON' if patch['auto_trade_buy'] else 'OFF'}</b>")
    if "auto_trade_sell" in patch:
        changed.append(f"🤖 Auto-sell → <b>{'ON' if patch['auto_trade_sell'] else 'OFF'}</b>")
    # Memperluas APA yang dibeli, jadi diberitahukan seperti sakelar uang lainnya.
    if "auto_trade_repeat_buy" in patch:
        changed.append(
            "🤖 Beli berulang per pump → <b>"
            + ("ON (beli lagi tiap deteksi, asal tidak sedang pegang)"
               if patch["auto_trade_repeat_buy"] else "OFF (hanya pump new entry)")
            + "</b>"
        )
    if "auto_trade_margin_pct" in patch:
        changed.append(f"🤖 Target margin → <b>+{esc(patch['auto_trade_margin_pct'])}%</b>")
    if "auto_trade_modal_idr" in patch:
        changed.append(f"🤖 Modal per beli → <b>{format_idr(patch['auto_trade_modal_idr'])}</b>")
    if "auto_trade_order_type" in patch:
        changed.append(f"🤖 Tipe order beli → <b>{esc(patch['auto_trade_order_type'])}</b>")
    if "bot_token" in patch:
        # Jangan pernah cetak token ke pesan.
        changed.append("Bot token diperbarui")
    if "chat_id" in patch:
        changed.append(f"Chat ID → <b>{esc(patch['chat_id'])}</b>")
    if changed:
        _notify("⚙️ <b>Konfigurasi EWS diperbarui via dashboard</b>\n"
                + "\n".join("• " + c for c in changed))
    return jsonify({"ok": True})


@app.post("/api/settings/reset")
def api_settings_reset():
    settings_store.reset_defaults()
    log.info("Settings tuning direset ke default via UI.")
    _notify("♻️ <b>Konfigurasi EWS direset ke default</b> via dashboard.\n"
            "<i>(Bot token, Chat ID, & status ON/OFF dipertahankan.)</i>")
    return jsonify({"ok": True})


@app.post("/api/toggle")
def api_toggle():
    body = request.get_json(force=True, silent=True) or {}
    if "enabled" in body:
        enabled = bool(body["enabled"])
    else:
        enabled = not settings_store.get("enabled", False)
    settings_store.update({"enabled": enabled})
    log.info("EWS di-%s via UI.", "ON" if enabled else "OFF")

    interval = int(settings_store.get("interval_scan", config.INTERVAL_SCAN))
    if enabled:
        pairs = _engine.last_pairs
        _notify(
            "✅ <b>EWS dinyalakan</b> via dashboard\n"
            f"Interval scan: <b>{interval}s</b>\n"
            f"Pair dipantau: <b>{pairs or '—'}</b> {config.QUOTE_CURRENCY.upper()}\n"
            f"Level 1 ≥ {config.LEVEL1_SCORE} · Level 2 ≥ {config.LEVEL2_SCORE}"
        )
    else:
        _notify("⏸️ <b>EWS dimatikan</b> via dashboard.")
    return jsonify({"ok": True, "enabled": enabled})


@app.get("/api/signals")
def api_signals():
    return jsonify(
        {
            "signals": _engine.signals(),
            "scan_ts": _engine.last_scan_ts,
        }
    )


@app.get("/api/favorites")
def api_favorites():
    if not settings_store.module_enabled("favorites"):
        return jsonify({"favorites": [], "market": [], "available": [], "disabled": True})
    favs = list(settings_store.get("favorites", []))
    market: list = []
    available: list = []
    error = ""
    try:
        market = _engine.favorites_market(favs)
    except Exception as exc:  # noqa: BLE001 - jangan gagalkan panel
        error = str(exc)
    try:
        available = _engine.available_pairs()
    except Exception as exc:  # noqa: BLE001
        error = error or str(exc)

    # Tempelkan sinyal aktif (bila ada) ke tiap baris pasar favorit.
    sig_by_pair = {s["pair"]: s for s in _engine.favorites_signals()}
    for row in market:
        s = sig_by_pair.get(row["pair"])
        if s:
            row["signal"] = {
                "action": s["action"],
                "level": s["level"],
                "score": s["score"],
                "confidence": s["confidence"],
            }

    return jsonify(
        {
            "favorites": favs,
            "market": market,
            "available": available,
            "favorites_interval": settings_store.get(
                "favorites_interval", config.FAVORITES_INTERVAL
            ),
            "fav_scan_ts": _engine.last_fav_scan_ts,
            "error": error,
        }
    )


@app.post("/api/favorites")
def api_favorites_edit():
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    pair = str(body.get("pair", "")).strip().lower()
    if action == "add" and pair:
        favs = settings_store.add_favorite(pair)
    elif action == "remove" and pair:
        favs = settings_store.remove_favorite(pair)
    else:
        return jsonify({"ok": False, "error": "action/pair tidak valid"}), 400
    log.info("Favorit di-%s: %s (total=%d).", action, pair, len(favs))
    return jsonify({"ok": True, "favorites": favs})


@app.get("/api/movers")
def api_movers():
    if not settings_store.module_enabled("movers"):
        return jsonify({"gainers": [], "losers": [], "disabled": True})
    try:
        return jsonify(_engine.top_movers())
    except Exception as exc:  # noqa: BLE001
        return jsonify({"gainers": [], "losers": [], "error": str(exc)})


@app.get("/api/depth")
def api_depth():
    if not settings_store.module_enabled("orderbook"):
        return jsonify({"available": False, "disabled": True})
    pair = str(request.args.get("pair", "")).strip().lower()
    if not pair:
        return jsonify({"available": False, "error": "pair kosong"}), 400
    d = _engine.order_book(pair)
    # Formatkan angka untuk tampilan.
    if d.get("available"):
        d["best_bid_fmt"] = format_idr(d["best_bid"])
        d["best_ask_fmt"] = format_idr(d["best_ask"])
        d["bid_depth_fmt"] = format_idr(d["bid_depth_idr"])
        d["ask_depth_fmt"] = format_idr(d["ask_depth_idr"])
    return jsonify(d)


@app.get("/api/performance")
def api_performance():
    return jsonify(performance.summary())


@app.get("/api/simulation")
def api_simulation():
    if not settings_store.module_enabled("simulation"):
        return jsonify({"disabled": True, "coins": [], "total_coins": 0})
    open_pairs = simulation.open_pairs()
    price_map: dict = {}
    if open_pairs:
        rows = _engine.favorites_market(open_pairs)
        price_map = {r["pair"]: r["last_raw"] for r in rows if r.get("available")}
    return jsonify(simulation.summary(price_map))


@app.get("/api/auto_trade")
def api_auto_trade():
    if not settings_store.module_enabled("auto_trade"):
        return jsonify({"disabled": True, "open": [], "closed": []})
    return jsonify(_engine.auto_trade_summary())


@app.post("/api/auto_trade")
def api_auto_trade_edit():
    """Aksi manual atas posisi auto-trade.

    Sengaja TIDAK ada aksi "buy": pembelian hanya boleh lahir dari pump new
    entry lewat engine/main. Tombol beli manual akan membuat aturan tunggal
    modul ini ("beli hanya saat new entry") tidak lagi benar.
    """
    if not settings_store.module_enabled("auto_trade"):
        return jsonify({"ok": False, "error": "segmen auto-trade nonaktif"}), 400
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action == "sell_now":
        return jsonify(auto_trade.sell_now(int(body.get("id", 0))))
    if action == "place_sell":
        return jsonify(auto_trade.place_sell(int(body.get("id", 0)), body.get("price")))
    if action == "cancel_sell":
        return jsonify(auto_trade.cancel_sell(int(body.get("id", 0))))
    if action == "clear":
        return jsonify({"ok": True, "removed": auto_trade.clear_closed()})
    if action == "reload_cred":
        ok = indodax_api.reload_credentials()
        auto_trade.invalidate_balances()
        return jsonify({"ok": ok, "source": indodax_api.credential_source()})
    return jsonify({"ok": False, "error": "aksi tidak dikenal"}), 400


@app.get("/api/fomo_sim")
def api_fomo_sim():
    if not settings_store.module_enabled("fomo_sim"):
        return jsonify({"disabled": True, "open": [], "closed": []})
    return jsonify(fomo_sim.summary())


@app.post("/api/fomo_sim")
def api_fomo_sim_edit():
    if not settings_store.module_enabled("fomo_sim"):
        return jsonify({"ok": False, "error": "segmen FOMO-sim nonaktif"}), 400
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action == "buy":
        pair = str(body.get("pair", "")).strip().lower()
        if not pair:
            return jsonify({"ok": False, "error": "pair kosong"}), 400
        return jsonify(_engine.fomo_sim_buy(pair))
    if action == "sell":
        try:
            pos_id = int(body.get("id", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "id tidak valid"}), 400
        return jsonify(_engine.fomo_sim_sell(pos_id))
    if action == "clear":
        removed = fomo_sim.clear_closed()
        return jsonify({"ok": True, "removed": removed})
    return jsonify({"ok": False, "error": "action tidak valid"}), 400


@app.get("/api/fomo_history")
def api_fomo_history():
    if not settings_store.module_enabled("fomo_history"):
        return jsonify({"disabled": True, "scanning": [], "done": []})
    data = fomo_history.summary()
    # Setting UI, bukan urusan modul — dititipkan di sini supaya panel tidak
    # perlu polling /api/settings sendiri untuk tahu tombolnya ditampilkan atau tidak.
    data["takeout_button"] = bool(
        settings_store.get("fomo_takeout_button", config.FOMO_SCAN_TAKEOUT_BTN)
    )
    return jsonify(data)


@app.post("/api/fomo_history")
def api_fomo_history_edit():
    if not settings_store.module_enabled("fomo_history"):
        return jsonify({"ok": False, "error": "segmen riwayat pump nonaktif"}), 400
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action == "clear":
        removed = fomo_history.clear_done()
        return jsonify({"ok": True, "removed": removed})
    if action == "take_out":
        rec_id = body.get("id")
        try:
            rec_id = int(rec_id) if rec_id is not None else None
        except (TypeError, ValueError):
            rec_id = None
        rec = fomo_history.take_out(pair=body.get("pair"), rec_id=rec_id)
        if not rec:
            return jsonify({"ok": False, "error": "event tidak ditemukan / sudah selesai"}), 404
        return jsonify({"ok": True, "record": rec})
    if action == "restore":
        rec_id = body.get("id")
        try:
            rec_id = int(rec_id) if rec_id is not None else None
        except (TypeError, ValueError):
            rec_id = None
        res = fomo_history.restore(rec_id=rec_id, pair=body.get("pair"))
        return jsonify(res) if res.get("ok") else (jsonify(res), 400)
    return jsonify({"ok": False, "error": "action tidak valid"}), 400


@app.get("/api/paper_trade")
def api_paper_trade():
    if not settings_store.module_enabled("paper_trade"):
        return jsonify({"disabled": True})
    return jsonify(paper_trade.summary())


@app.post("/api/paper_trade")
def api_paper_trade_edit():
    if not settings_store.module_enabled("paper_trade"):
        return jsonify({"ok": False, "error": "segmen paper trading nonaktif"}), 400
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action == "clear":
        return jsonify({"ok": True, "removed": paper_trade.clear()})
    if action == "export":
        path = paper_trade.export_csv()
        if not path:
            return jsonify({"ok": False, "error": "belum ada trade selesai"}), 400
        return jsonify({"ok": True, "path": path})
    return jsonify({"ok": False, "error": "action tidak valid"}), 400


@app.get("/api/paper_trade.csv")
def api_paper_trade_csv():
    """Unduh seluruh paper trade sebagai CSV (analisa di luar app)."""
    if not settings_store.module_enabled("paper_trade"):
        return jsonify({"ok": False, "error": "segmen paper trading nonaktif"}), 400
    path = paper_trade.export_csv()
    if not path:
        return Response("", mimetype="text/csv")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = f.read()
    except OSError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return Response(
        data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=paper_trades.csv"},
    )


@app.get("/api/history")
def api_history():
    limit = request.args.get("limit", default=100, type=int)
    rows = alert_log.recent(max(1, min(500, limit)))
    # Formatkan harga untuk tampilan; sisakan status mentah.
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "ts": r["ts"], "pair": r["pair"], "display": r["display"],
            "action": r["action"], "level": r["level"], "score": r["score"],
            "is_fomo": r.get("is_fomo", False), "status": r.get("status", "open"),
            "entry": format_idr(r["entry"]), "sl": format_idr(r["sl"]),
            "tp1": format_idr(r["tp1"]), "last_price": format_idr(r.get("last_price", 0)),
            "rr": r.get("rr", 0),
        })
    return jsonify({"history": out})


@app.get("/api/history.csv")
def api_history_csv():
    csv_text = alert_log.to_csv()
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=alert_history.csv"},
    )


@app.get("/api/price_alerts")
def api_price_alerts():
    items = []
    for a in price_alert.list_alerts():
        items.append({**a, "price_fmt": format_idr(a["price"]),
                      "display": a["pair"].replace("_", "/").upper()})
    return jsonify({"alerts": items})


@app.post("/api/price_alerts")
def api_price_alerts_edit():
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action == "add":
        pair = str(body.get("pair", "")).strip().lower()
        op = body.get("op", ">=")
        try:
            price = float(body.get("price"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "harga tidak valid"}), 400
        if not pair or price <= 0:
            return jsonify({"ok": False, "error": "pair/harga tidak valid"}), 400
        alerts = price_alert.add_alert(pair, op, price, str(body.get("note", "")))
    elif action == "remove":
        alerts = price_alert.remove_alert(int(body.get("id", 0)))
    elif action == "rearm":
        alerts = price_alert.rearm_alert(int(body.get("id", 0)))
    else:
        return jsonify({"ok": False, "error": "action tidak valid"}), 400
    return jsonify({"ok": True, "count": len(alerts)})


@app.post("/api/presets")
def api_presets():
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    name = str(body.get("name", "")).strip()
    if action == "save" and name:
        names = settings_store.save_preset(name)
    elif action == "load" and name:
        settings_store.load_preset(name)
        names = settings_store.list_presets()
        _notify(f"🎚️ Preset <b>{esc(name)}</b> dimuat via dashboard.")
    elif action == "delete" and name:
        names = settings_store.delete_preset(name)
    else:
        return jsonify({"ok": False, "error": "action/name tidak valid"}), 400
    return jsonify({"ok": True, "presets": names})


@app.get("/api/logs")
def api_logs():
    n = int(settings_store.get("log_lines", config.LOG_TAIL_DEFAULT))
    return jsonify({"lines": tail(config.LOG_FILE, n), "log_lines": n})


@app.get("/")
def index():
    return Response(INDEX_HTML, mimetype="text/html")


# --------------------------------------------------------------------------- #
# UI (HTML + CSS + JS, self-contained)
# --------------------------------------------------------------------------- #
INDEX_HTML = r"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Indodax EWS Dashboard</title>
<style>
  :root{
    --bg:#0b0f14; --panel:#141b24; --panel2:#0f151d; --border:#233042;
    --text:#e6edf3; --muted:#8598ad; --accent:#22d3a6; --accent2:#0ea5e9;
    --danger:#f0506e; --warn:#f5a623; --ok:#22d3a6;
  }
  *{box-sizing:border-box}
  body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#12202b 0,var(--bg) 60%);
    color:var(--text);font:14px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
    min-height:100vh}
  .wrap{max-width:980px;margin:0 auto;padding:24px 18px 60px}
  header{display:flex;align-items:center;justify-content:space-between;gap:16px;
    margin-bottom:22px;flex-wrap:wrap}
  .brand{display:flex;align-items:center;gap:12px}
  .logo{width:38px;height:38px;border-radius:10px;
    background:linear-gradient(135deg,var(--accent),var(--accent2));
    display:grid;place-items:center;font-size:20px}
  h1{font-size:18px;margin:0;letter-spacing:.2px}
  .sub{color:var(--muted);font-size:12px}
  .state{display:flex;align-items:center;gap:10px;background:var(--panel);
    border:1px solid var(--border);padding:8px 14px;border-radius:999px}
  .dot{width:10px;height:10px;border-radius:50%;background:#3a4a5c;flex:none}
  .dot.on{background:var(--ok);box-shadow:0 0 0 0 rgba(34,211,166,.6);animation:pulse 1.6s infinite}
  @keyframes pulse{0%{box-shadow:0 0 0 0 rgba(34,211,166,.5)}70%{box-shadow:0 0 0 10px rgba(34,211,166,0)}100%{box-shadow:0 0 0 0 rgba(34,211,166,0)}}
  .state small{color:var(--muted)}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
  @media(max-width:760px){.grid{grid-template-columns:1fr}}
  .card{background:linear-gradient(180deg,var(--panel),var(--panel2));
    border:1px solid var(--border);border-radius:14px;padding:18px}
  .card h2{font-size:13px;text-transform:uppercase;letter-spacing:.8px;
    color:var(--muted);margin:0 0 14px}
  label{display:block;font-size:12px;color:var(--muted);margin:0 0 6px}
  .field{margin-bottom:14px}
  input[type=text],input[type=password],input[type=number]{
    width:100%;background:#0b1119;border:1px solid var(--border);color:var(--text);
    padding:10px 12px;border-radius:9px;font:inherit;outline:none;transition:border .15s}
  input:focus{border-color:var(--accent2)}
  input:disabled{opacity:.5;cursor:not-allowed}
  .row{display:flex;gap:10px;align-items:flex-end}
  .row .field{flex:1;margin-bottom:0}
  button{cursor:pointer;font:inherit;border:none;border-radius:9px;padding:10px 16px;
    font-weight:600;transition:transform .08s,filter .15s}
  button:active{transform:translateY(1px)}
  .btn-primary{background:linear-gradient(135deg,var(--accent),var(--accent2));color:#04120e}
  .btn-primary:hover{filter:brightness(1.08)}
  .btn-ghost{background:#1b2531;color:var(--text);border:1px solid var(--border)}
  .toggle{display:inline-flex;align-items:center;gap:12px;cursor:pointer;user-select:none}
  .switch{width:52px;height:28px;border-radius:999px;background:#2a3644;position:relative;
    transition:background .2s;flex:none}
  .switch::after{content:"";position:absolute;top:3px;left:3px;width:22px;height:22px;
    border-radius:50%;background:#fff;transition:left .2s}
  .switch.on{background:var(--accent)}
  .switch.on::after{left:27px}
  .stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
  .stat{background:#0b1119;border:1px solid var(--border);border-radius:10px;padding:12px}
  .stat .k{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.5px}
  .stat .v{font-size:18px;font-weight:700;margin-top:3px}
  .full{grid-column:1/-1}
  /* Baris atas: Performa (kiri, lebar) + Status Engine (kanan, kompak) */
  .top-row{grid-column:1/-1;display:grid;grid-template-columns:2fr 1fr;gap:16px;align-items:start}
  @media(max-width:760px){.top-row{grid-template-columns:1fr}}
  /* Status Engine versi ringkas: kartu kecil di sisi kanan, tidak makan page */
  #card-engine .stats{grid-template-columns:repeat(auto-fit,minmax(88px,1fr));gap:8px}
  #card-engine .stat{padding:8px}
  #card-engine .stat .v{font-size:15px}
  .table-wrap{overflow:auto}
  /* Tabel panjang dipotong di TABLE_MAX_ROWS baris (tinggi diukur di JS, karena
     baris bersparkline lebih tinggi dari baris teks); sisanya di-scroll. */
  .table-wrap.capped{overflow-y:auto;
    box-shadow:inset 0 -14px 14px -14px rgba(0,0,0,.75);border-radius:10px}
  /* border-collapse bikin border-bottom th ikut ter-scroll — pakai inset shadow. */
  .table-wrap.capped thead th{position:sticky;top:0;z-index:2;background:#131a23;
    box-shadow:inset 0 -1px 0 var(--border)}
  .histtable{width:100%;border-collapse:collapse;font-size:12px}
  .histtable th,.histtable td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--border);white-space:nowrap}
  .histtable th{color:var(--muted);font-weight:600;text-transform:uppercase;font-size:10px;letter-spacing:.5px}
  .histtable tbody tr:hover{background:#0b1119}
  .histtable th.sortable{cursor:pointer;user-select:none}
  .histtable th.sortable:hover{color:var(--text)}
  .histtable th .sort-arrow{display:inline-block;margin-left:4px;font-size:9px;opacity:.6}
  .histtable th.sort-asc .sort-arrow,.histtable th.sort-desc .sort-arrow{opacity:1;color:var(--accent)}
  .st-pill{font-size:10px;font-weight:700;padding:2px 7px;border-radius:999px}
  .st-open{background:#1b2531;color:var(--muted)}
  .st-win{background:rgba(34,211,166,.15);color:var(--ok)}
  .st-loss{background:rgba(240,80,110,.15);color:var(--danger)}
  .st-exp{background:rgba(245,166,35,.12);color:var(--warn)}
  .logbox{background:#05090d;border:1px solid var(--border);border-radius:12px;
    padding:14px;font:12px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;
    height:320px;overflow:auto;white-space:pre-wrap;color:#b9c7d6}
  .logline{padding:1px 0}
  .lvl-INFO{color:#b9c7d6}.lvl-WARNING{color:var(--warn)}.lvl-ERROR{color:var(--danger)}
  .badge{font-size:11px;padding:3px 8px;border-radius:999px;border:1px solid var(--border)}
  .badge.ok{color:var(--ok);border-color:rgba(34,211,166,.4)}
  .badge.bad{color:var(--danger);border-color:rgba(240,80,110,.4)}
  .hint{color:var(--muted);font-size:11px;margin-top:8px}
  .toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%) translateY(20px);
    background:var(--panel);border:1px solid var(--border);color:var(--text);
    padding:10px 16px;border-radius:10px;opacity:0;transition:.25s;pointer-events:none}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
  .toast.err{border-color:var(--danger);color:var(--danger)}
  .toolbar{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;gap:12px;flex-wrap:wrap}
  /* Segmen sinyal */
  .signals{display:flex;flex-direction:column;gap:10px}
  .sig{background:#0b1119;border:1px solid var(--border);border-left-width:4px;
    border-radius:10px;padding:12px 14px}
  .sig.buy{border-left-color:var(--ok)}
  .sig.sell{border-left-color:var(--danger)}
  .sig.watch{opacity:.6}
  .sig.l2{box-shadow:0 0 0 1px rgba(240,80,110,.35),0 0 18px rgba(240,80,110,.15)}
  .sig.fomo{opacity:1;border-left-color:var(--warn);box-shadow:0 0 0 1px rgba(245,166,35,.4),0 0 18px rgba(245,166,35,.18)}
  .fomo-card{border-top:2px solid var(--warn)}
  .fomo-card h2{color:var(--warn)}
  .sig-head{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
  .sig-pair{font-weight:700;font-size:15px}
  .sig-tag{font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;white-space:nowrap}
  .tag-buy{background:rgba(34,211,166,.15);color:var(--ok)}
  .tag-sell{background:rgba(240,80,110,.15);color:var(--danger)}
  .tag-l{background:#1b2531;color:var(--muted);border:1px solid var(--border)}
  .tag-l.l1{color:var(--warn);border-color:rgba(245,166,35,.45)}
  .tag-l.l2{color:var(--danger);border-color:rgba(240,80,110,.5)}
  .tag-fomo{background:rgba(245,166,35,.18);color:var(--warn);border:1px solid rgba(245,166,35,.5)}
  .sig-price{margin-left:auto;color:var(--muted);font-size:12px}
  .sig-plan{margin-top:8px;font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;color:#b9c7d6}
  .sig-meta{margin-top:6px;color:var(--muted);font-size:12px;display:flex;gap:12px;flex-wrap:wrap}
  .sig-fail{margin-top:6px;font-size:11px;color:var(--warn)}
  .empty{color:var(--muted);text-align:center;padding:26px 0}
  .mini-toggle{display:inline-flex;align-items:center;gap:8px;cursor:pointer;user-select:none;
    font-size:12px;color:var(--muted)}
  .switch.sm{width:40px;height:22px}
  .switch.sm::after{width:16px;height:16px}
  .switch.sm.on::after{left:21px}
  /* Panel favorit */
  .fav-add{display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap}
  .fav-add select{flex:1;min-width:200px;background:#0b1119;border:1px solid var(--border);
    color:var(--text);padding:10px 12px;border-radius:9px;font:inherit;outline:none}
  .fav-add select:focus{border-color:var(--accent2)}
  .fav-list{display:flex;flex-direction:column;gap:8px}
  .fav{display:flex;align-items:center;gap:12px;background:#0b1119;border:1px solid var(--border);
    border-radius:10px;padding:10px 12px;flex-wrap:wrap}
  .fav-rm{cursor:pointer;color:var(--muted);border:none;background:transparent;font-size:15px;
    padding:2px 7px;border-radius:6px;line-height:1}
  .fav-rm:hover{color:var(--danger);background:rgba(240,80,110,.12)}
  .fav-name{font-weight:700;min-width:104px}
  .fav-price{font-variant-numeric:tabular-nums;font-weight:600}
  .chg{font-weight:700;font-size:12px;padding:2px 8px;border-radius:999px;white-space:nowrap}
  .chg.up{color:var(--ok);background:rgba(34,211,166,.12)}
  .chg.down{color:var(--danger);background:rgba(240,80,110,.12)}
  .chg.flat{color:var(--muted);background:#1b2531}
  .fav-meta{color:var(--muted);font-size:12px;display:flex;gap:14px;flex-wrap:wrap;margin-left:auto}
  .fav-sig{font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px}
  .fav-sig.buy{color:var(--ok);background:rgba(34,211,166,.15)}
  .fav-sig.sell{color:var(--danger);background:rgba(240,80,110,.15)}
  /* Header kanan: gear + state pill klikable */
  .hdr-right{display:flex;align-items:center;gap:12px}
  .gear{background:var(--panel);border:1px solid var(--border);color:var(--text);
    width:42px;height:42px;border-radius:12px;font-size:18px;display:grid;place-items:center;padding:0}
  .gear:hover{filter:brightness(1.15);border-color:var(--accent2)}
  .state{cursor:pointer;transition:border .15s}
  .state:hover{border-color:var(--accent2)}
  /* Modal konfigurasi (floating form).
     Tata letak: kepala tetap + nav kiri + pane bergulir + aksi tetap di kaki.
     Dulu 13 seksi ditumpuk dalam satu kolom 460px, jadi tombol "Simpan" berada
     ~390 baris di bawah field pertama — sekarang keduanya selalu terlihat. */
  .overlay{position:fixed;inset:0;background:rgba(4,8,12,.66);backdrop-filter:blur(3px);
    display:none;align-items:flex-start;justify-content:center;padding:24px 16px;z-index:50;overflow:auto}
  .overlay.show{display:flex}
  /* Tinggi dikunci, bukan mengikuti isi: tanpa ini modal mengkerut ke 430px di
     tab pendek (Telegram) lalu melar lagi di tab panjang, jadi dialognya
     melompat tiap kali nav diklik dan posisi tombol Simpan ikut berpindah. */
  .modal{background:linear-gradient(180deg,var(--panel),var(--panel2));border:1px solid var(--border);
    border-radius:16px;padding:0;width:100%;max-width:940px;box-shadow:0 24px 60px rgba(0,0,0,.5);
    display:flex;flex-direction:column;height:min(780px,calc(100vh - 48px));overflow:hidden}
  .modal-head{display:flex;align-items:center;gap:14px;flex:0 0 auto;
    padding:15px 18px;border-bottom:1px solid var(--border)}
  .modal-head h2{margin:0;font-size:15px;letter-spacing:.3px;color:var(--text);white-space:nowrap}
  .modal-close{background:transparent;border:none;color:var(--muted);font-size:16px;padding:4px 8px;
    margin-left:auto}
  .modal-close:hover{color:var(--danger)}
  .modal select,.modal input{width:100%}
  .modal select{background:#0b1119;border:1px solid var(--border);color:var(--text);
    padding:10px 12px;border-radius:9px;font:inherit;outline:none}
  .modal select:focus{border-color:var(--accent2)}
  .modal-actions{display:flex;gap:10px;justify-content:space-between;align-items:center;
    flex:0 0 auto;flex-wrap:wrap;padding:13px 18px;border-top:1px solid var(--border);
    background:rgba(0,0,0,.18)}
  .btn-danger{background:transparent;color:var(--danger);border:1px solid rgba(240,80,110,.4)}
  .btn-danger:hover{background:rgba(240,80,110,.1)}
  /* Kotak cari: menyaring field di SEMUA tab sekaligus (lihat cfgSearch di JS) */
  .cfg-find{flex:1 1 auto;max-width:260px;position:relative}
  .cfg-find input{background:#0b1119;border:1px solid var(--border);color:var(--text);
    padding:8px 12px 8px 30px;border-radius:9px;font:inherit;font-size:13px;outline:none}
  .cfg-find input:focus{border-color:var(--accent2)}
  .cfg-find::before{content:"🔍";position:absolute;left:9px;top:50%;transform:translateY(-50%);
    font-size:11px;opacity:.6;pointer-events:none}
  /* Badan: nav kiri + isi kanan */
  .cfg-body{display:flex;flex:1 1 auto;min-height:0}
  .cfg-nav{flex:0 0 210px;border-right:1px solid var(--border);padding:10px;overflow-y:auto;
    background:rgba(0,0,0,.14)}
  .cfg-nav button{display:flex;align-items:center;gap:10px;width:100%;text-align:left;
    background:transparent;border:1px solid transparent;color:var(--muted);padding:9px 11px;
    border-radius:9px;font:inherit;font-size:13px;font-weight:600;margin-bottom:2px}
  .cfg-nav button:hover{background:#0b1119;color:var(--text)}
  .cfg-nav button.on{background:rgba(34,211,166,.12);border-color:rgba(34,211,166,.35);color:var(--accent)}
  .cfg-nav button.risk.on{background:rgba(240,80,110,.12);border-color:rgba(240,80,110,.38);color:var(--danger)}
  .cfg-nav .ico{font-size:14px;width:18px;text-align:center;flex:0 0 auto}
  .cfg-main{flex:1 1 auto;overflow-y:auto;padding:16px 20px;min-width:0}
  .cfg-pane{display:none}
  .cfg-pane.on{display:block}
  /* Field lebih lega: baris membungkus, tidak lagi berdesakan di kolom sempit */
  .cfg-pane .row{flex-wrap:wrap;gap:12px}
  .cfg-pane .row .field{flex:1 1 190px;margin-bottom:0}
  .cfg-pane .field{margin-bottom:0}
  .cfg-group{background:#0b1119;border:1px solid var(--border);border-radius:12px;
    padding:14px 16px;margin-bottom:12px}
  .cfg-group.risk{border-color:rgba(240,80,110,.32);background:rgba(240,80,110,.045)}
  .cfg-group>.field+.field,.cfg-group>.row+.field,.cfg-group>.field+.row,
  .cfg-group>.row+.row,.cfg-group>.hint+.field,.cfg-group>.hint+.row{margin-top:13px}
  .cfg-group>.cfg-sec+.hint{margin-top:-2px}
  /* Modal: section header & grid toggle segmen */
  .cfg-sec{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.6px;
    color:var(--accent);margin:0 0 11px;padding-bottom:7px;border-bottom:1px solid var(--border)}
  .cfg-group.risk .cfg-sec{color:var(--danger);border-bottom-color:rgba(240,80,110,.28)}
  .cfg-lead{color:var(--muted);font-size:12px;line-height:1.55;margin:0 0 14px}
  .cfg-lead b{color:var(--text)}
  /* Checkbox jadi baris yang bisa diklik penuh, bukan kotak kecil di tepi */
  .chk{display:flex;align-items:flex-start;gap:10px;cursor:pointer;font-size:13px;
    color:var(--text);margin:0;padding:9px 11px;background:#0f1620;border:1px solid var(--border);
    border-radius:9px;line-height:1.35}
  .chk:hover{border-color:var(--accent2)}
  .chk input{width:auto;flex:0 0 auto;margin-top:1px}
  .chk .hint{margin-top:3px}
  .chk-txt{display:block;font-weight:600}
  .mod-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
  @media(max-width:520px){.mod-grid{grid-template-columns:1fr}}
  .mod-grid label{display:flex;align-items:center;gap:8px;cursor:pointer;font-size:13px;
    padding:8px 10px;background:#0b1119;border:1px solid var(--border);border-radius:9px}
  .mod-grid label:hover{border-color:var(--accent2)}
  .mod-grid input{width:auto}
  /* Layar sempit: nav jadi deretan tab yang bisa digeser mendatar */
  @media(max-width:720px){
    .overlay{padding:0}
    .modal{max-width:100%;height:100vh;border-radius:0;border:none}
    .cfg-body{flex-direction:column}
    .cfg-nav{flex:0 0 auto;display:flex;gap:6px;overflow-x:auto;border-right:none;
      border-bottom:1px solid var(--border);padding:9px 10px}
    .cfg-nav button{width:auto;white-space:nowrap;margin-bottom:0;flex:0 0 auto}
    .cfg-nav .lbl{display:none}
    .cfg-nav button.on .lbl{display:inline}
    .modal-head{flex-wrap:wrap}
    .cfg-find{max-width:none;order:3;flex-basis:100%}
  }
  /* Log: baris alert (sinyal terkirim) — bold kuning */
  .logline.alert{color:#ffd93d;font-weight:700}
  /* Top movers */
  .movers{display:grid;grid-template-columns:1fr 1fr;gap:16px}
  @media(max-width:640px){.movers{grid-template-columns:1fr}}
  .movhdr{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px}
  .movhdr.up{color:var(--ok)} .movhdr.down{color:var(--danger)}
  .movlist{display:flex;flex-direction:column;gap:4px}
  .movrow{display:flex;align-items:center;gap:8px;padding:5px 8px;border-radius:8px;background:#0b1119;font-size:13px}
  .movrow .mp{font-weight:600} .movrow .mv{margin-left:auto;color:var(--muted);font-size:11px}
  .movchg{font-weight:700;min-width:64px;text-align:right}
  .movchg.up{color:var(--ok)} .movchg.down{color:var(--danger)}
  .depth-result{margin-top:6px;font:13px/1.7 ui-monospace,SFMono-Regular,Consolas,monospace}
  .depth-result b{color:var(--text)}
  /* Alert harga manual */
  .pa-add{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .pa-add input,.pa-add select{background:#0b1119;border:1px solid var(--border);color:var(--text);
    padding:9px 11px;border-radius:9px;font:inherit;outline:none}
  .pa-add #paPair{flex:1;min-width:120px} .pa-add #paPrice{width:130px} .pa-add #paNote{flex:1;min-width:120px}
  .pa-list{display:flex;flex-direction:column;gap:6px}
  .pa-row{display:flex;align-items:center;gap:10px;padding:8px 10px;border:1px solid var(--border);
    border-radius:9px;background:#0b1119;font-size:13px}
  .pa-row.fired{border-color:rgba(34,211,166,.4);background:rgba(34,211,166,.06)}
  .pa-row .pa-x,.pa-row .pa-re{cursor:pointer;background:none;border:none;color:var(--muted);font-size:15px}
  .pa-row .pa-x:hover{color:var(--danger)} .pa-row .pa-re:hover{color:var(--accent)}
  .pa-badge{font-size:10px;font-weight:700;padding:2px 7px;border-radius:999px;background:#1b2531;color:var(--muted)}
  .pa-badge.on{background:rgba(34,211,166,.15);color:var(--ok)}
  /* Kalkulator posisi */
  .calc-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:10px}
  .calc-grid label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--muted)}
  .calc-grid input{background:#0b1119;border:1px solid var(--border);color:var(--text);
    padding:9px 11px;border-radius:9px;font:inherit;outline:none}
  .calc-grid input:focus{border-color:var(--accent2)}
  /* Kontrol filter sinyal */
  .sig-controls{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .sig-controls input,.sig-controls select{background:#0b1119;border:1px solid var(--border);
    color:var(--text);padding:7px 10px;border-radius:8px;font:inherit;font-size:12px;outline:none}
  .sig-controls #sigSearch{width:130px}
  .sig-controls input:focus,.sig-controls select:focus{border-color:var(--accent2)}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">📡</div>
      <div>
        <h1>Indodax Early Warning System</h1>
        <div class="sub">Dashboard kontrol &amp; monitoring</div>
      </div>
    </div>
    <div class="hdr-right">
      <button class="gear" id="gearBtn" title="Konfigurasi">⚙️</button>
      <div class="state" id="statePill" title="Klik untuk nyalakan / matikan EWS">
        <span id="dot" class="dot"></span>
        <div><b id="stateText">—</b><br><small id="tgState">telegram: —</small></div>
      </div>
    </div>
  </header>

  <div class="grid">
    <!-- Baris atas: Performa Sinyal (kiri) + Status Engine ringkas (kanan) -->
    <div class="top-row">
      <!-- Performa (win-rate) -->
      <div class="card" id="card-performance">
        <div class="toolbar">
          <h2 style="margin:0">📊 Performa Sinyal <span id="perfRate" class="sub"></span></h2>
          <span class="sub">TP1 duluan = menang · SL duluan = kalah</span>
        </div>
        <div class="stats" id="perfStats">
          <div class="stat"><div class="k">Win-rate</div><div class="v" id="pfWinRate">—</div></div>
          <div class="stat"><div class="k">Menang</div><div class="v" id="pfWin">—</div></div>
          <div class="stat"><div class="k">Kalah</div><div class="v" id="pfLoss">—</div></div>
          <div class="stat"><div class="k">Open</div><div class="v" id="pfOpen">—</div></div>
          <div class="stat"><div class="k">Level 1</div><div class="v" id="pfL1">—</div></div>
          <div class="stat"><div class="k">Level 2</div><div class="v" id="pfL2">—</div></div>
          <div class="stat"><div class="k">FOMO</div><div class="v" id="pfFomo">—</div></div>
          <div class="stat"><div class="k">Total</div><div class="v" id="pfTotal">—</div></div>
        </div>
        <div class="hint">Statistik memakai harga <i>last</i> tiap scan (bukan backtest presisi). Kadaluarsa setelah 24 jam tanpa hasil.</div>
      </div>

      <!-- Status Engine (ringkas, sisi kanan) -->
      <div class="card" id="card-engine">
        <h2>Status Engine</h2>
        <div class="stats">
          <div class="stat"><div class="k">Pair dipantau</div><div class="v" id="pairs">—</div><div class="hint" id="pairsBreak" style="margin-top:2px"></div></div>
          <div class="stat"><div class="k">Scan terakhir</div><div class="v" id="lastScan">—</div></div>
          <div class="stat"><div class="k">Durasi scan</div><div class="v" id="dur">—</div></div>
          <div class="stat"><div class="k">Alert terkirim</div><div class="v" id="sent">—</div></div>
          <div class="stat"><div class="k">Total scan</div><div class="v" id="scans">—</div></div>
          <div class="stat"><div class="k">Uptime</div><div class="v" id="uptime">—</div></div>
          <div class="stat"><div class="k">API health</div><div class="v" id="apiHealth">—</div></div>
        </div>
      </div>
    </div>

    <!-- Coin Favorit -->
    <div class="card full" id="card-favorites">
      <div class="toolbar">
        <h2 style="margin:0">Coin Favorit <span id="favCount" class="sub"></span></h2>
        <span class="sub" id="favMeta"></span>
      </div>
      <div class="fav-add">
        <select id="favSelect"><option value="">Memuat daftar coin…</option></select>
        <button class="btn-primary" id="favAdd">+ Tambah</button>
      </div>
      <div class="fav-list" id="favList"></div>
      <div class="hint">Coin favorit di-scan lebih sering (interval terpisah). Harga, %24 jam, dan volume diperbarui berkala.</div>
    </div>

    <!-- Top Movers 24 jam -->
    <div class="card full" id="card-movers">
      <div class="toolbar"><h2 style="margin:0">📈 Top Movers 24 Jam</h2><span class="sub">gainer & loser likuid</span></div>
      <div class="movers">
        <div><div class="movhdr up">Top Gainer</div><div id="gainers" class="movlist"></div></div>
        <div><div class="movhdr down">Top Loser</div><div id="losers" class="movlist"></div></div>
      </div>
    </div>

    <!-- Order book / likuiditas (on-demand) -->
    <div class="card full" id="card-orderbook">
      <div class="toolbar"><h2 style="margin:0">💧 Likuiditas / Order Book</h2><span class="sub">cek spread sebelum entry</span></div>
      <div class="fav-add">
        <input id="depthPair" placeholder="pair, mis. xrp_idr" list="depthList" style="flex:1">
        <datalist id="depthList"></datalist>
        <button class="btn-primary" id="depthBtn">Cek</button>
      </div>
      <div id="depthResult" class="depth-result sub">Masukkan pair lalu klik Cek.</div>
    </div>

    <!-- Alert harga manual -->
    <div class="card full" id="card-price_alerts">
      <div class="toolbar"><h2 style="margin:0">🔔 Alert Harga Manual <span id="paCount" class="sub"></span></h2></div>
      <div class="pa-add">
        <input id="paPair" placeholder="pair (xrp_idr)" list="depthList">
        <select id="paOp"><option value="&gt;=">≥ naik ke</option><option value="&lt;=">≤ turun ke</option></select>
        <input id="paPrice" type="number" step="any" placeholder="harga">
        <input id="paNote" placeholder="catatan (opsional)">
        <button class="btn-primary" id="paAdd">+ Tambah</button>
      </div>
      <div class="pa-list" id="paList"></div>
      <div class="hint">Dikirim ke Telegram saat harga menyentuh target. Sekali picu → nonaktif; klik ⟳ untuk aktifkan lagi.</div>
    </div>

    <!-- Kalkulator position sizing -->
    <div class="card full" id="card-calculator">
      <div class="toolbar"><h2 style="margin:0">🧮 Kalkulator Posisi</h2><span class="sub">ukuran posisi dari risiko</span></div>
      <div class="calc-grid">
        <label>Modal (IDR)<input type="number" id="cModal" step="any" placeholder="10000000"></label>
        <label>Risiko %<input type="number" id="cRisk" step="any" value="1"></label>
        <label>Entry<input type="number" id="cEntry" step="any" placeholder="harga entry"></label>
        <label>Stop Loss<input type="number" id="cSL" step="any" placeholder="harga SL"></label>
      </div>
      <div id="calcResult" class="depth-result sub">Isi modal, risiko %, entry & SL.</div>
    </div>

    <!-- FOMO / Pump (hanya tampil bila detektor FOMO aktif) -->
    <div class="card full fomo-card" id="fomoCard" style="display:none">
      <div class="toolbar">
        <h2 style="margin:0">🚀 FOMO / Pump <span id="fomoCount" class="sub"></span></h2>
        <span class="sub" id="fomoMeta"></span>
      </div>
      <div class="signals" id="fomoBox"></div>
      <div class="hint">Coin yang sedang <b>meledak</b> (harga + volume naik mendadak). Alert 🚀 juga dikirim ke Telegram. Atur ambang & matikan di ⚙️ Konfigurasi.</div>
    </div>

    <!-- AUTO-TRADE UANG SUNGGUHAN: beli tiap pump new entry → limit sell di +margin% -->
    <div class="card full" id="card-auto_trade">
      <div class="toolbar">
        <h2 style="margin:0">🤖 Auto-Trade <span id="atCount" class="sub"></span></h2>
        <span class="sub" id="atMode"></span>
      </div>
      <div id="atBanner" class="hint" style="margin-top:4px"></div>
      <div class="stats" style="margin-top:10px">
        <div class="stat"><div class="k">Posisi terbuka</div><div class="v" id="atOpen">—</div></div>
        <div class="stat"><div class="k">Modal terpakai</div><div class="v" id="atModal">—</div></div>
        <div class="stat"><div class="k">Unrealized</div><div class="v" id="atUnreal">—</div></div>
        <div class="stat"><div class="k">Realized</div><div class="v" id="atReal">—</div></div>
        <div class="stat"><div class="k">Win-rate</div><div class="v" id="atWR">—</div></div>
        <div class="stat"><div class="k">Saldo IDR</div><div class="v" id="atIdr">—</div></div>
      </div>
      <div class="table-wrap" style="margin-top:12px">
        <table class="histtable" id="atOpenTable">
          <thead><tr>
            <th>Coin</th><th>Beli @</th><th>Qty</th><th>Target jual</th>
            <th>Harga kini</th><th>ke target</th><th>P&amp;L bersih</th>
            <th>Order jual</th><th></th>
          </tr></thead>
          <tbody id="atOpenBody"></tbody>
        </table>
      </div>
      <div class="toolbar" style="margin-top:14px">
        <h2 style="margin:0;font-size:15px">Riwayat <span id="atClosedCount" class="sub"></span></h2>
        <button class="btn-ghost" id="atClear">🧹 Bersihkan</button>
      </div>
      <div class="table-wrap">
        <table class="histtable" id="atClosedTable">
          <thead><tr>
            <th>Coin</th><th>Beli @</th><th>Jual @</th><th>Alasan</th>
            <th>P&amp;L bersih</th><th>%</th><th>Waktu</th>
          </tr></thead>
          <tbody id="atClosedBody"></tbody>
        </table>
      </div>
      <div class="hint">Tiap pump <b>new entry</b> (belum ada di tabel Daftar FOMO) yang coin-nya <b>belum kamu pegang</b> → beli otomatis, lalu limit sell dipasang di harga beli +<span id="atMarginHint">10</span>%. "Sudah pegang" dibaca dari <b>saldo Indodax</b>, bukan catatan lokal, jadi coin yang kamu beli manual pun ikut memblokir. Tidak ada stop-loss & tidak ada batas waktu: kalau target tak tersentuh, order jual dibiarkan menggantung sampai kamu jual sendiri. Jual = <b>maker, fee 0%</b>.</div>
    </div>

    <!-- Simulasi P&L FOMO: beli pump → lacak 10 detik → jual otomatis maks. cuan -->
    <div class="card full" id="card-fomo_sim">
      <div class="toolbar">
        <h2 style="margin:0">🎯 Simulasi FOMO <span id="fsimCount" class="sub"></span></h2>
        <span class="sub" id="fsimMeta"></span>
      </div>
      <div class="stats" id="fsimStats">
        <div class="stat"><div class="k">Posisi terbuka</div><div class="v" id="fsimOpen">—</div></div>
        <div class="stat"><div class="k">Unrealized <b>bersih</b></div><div class="v" id="fsimUnreal">—</div></div>
        <div class="stat"><div class="k">Realized <b>bersih</b></div><div class="v" id="fsimReal">—</div></div>
        <div class="stat"><div class="k">Win-rate bersih</div><div class="v" id="fsimWR">—</div></div>
        <div class="stat"><div class="k">Biaya dibayar</div><div class="v" id="fsimCost">—</div></div>
      </div>
      <div class="hint" id="fsimCostHint" style="margin-top:8px"></div>
      <div class="row" style="margin-top:12px;align-items:flex-end;gap:10px">
        <div class="field" style="margin:0;flex:1;min-width:160px">
          <label>Beli manual (pair)</label>
          <input id="fsimPair" placeholder="mis. xrp_idr" list="depthList">
        </div>
        <button class="btn-ghost" id="fsimBuy" style="color:var(--ok)">🟢 Beli (sim)</button>
      </div>
      <div class="table-wrap" style="margin-top:12px">
        <table class="histtable" id="fsimOpenTable">
          <thead><tr>
            <th>Coin</th><th>Entry</th><th>Harga kini</th><th>Puncak</th>
            <th>BEP</th><th>P&amp;L bersih</th><th>%</th><th>kotor</th>
            <th class="no-sort">Jejak harga</th><th></th>
          </tr></thead>
          <tbody id="fsimOpenBody"></tbody>
        </table>
      </div>
      <div class="toolbar" style="margin-top:14px">
        <h2 style="margin:0;font-size:15px">Riwayat jual <span id="fsimClosedCount" class="sub"></span></h2>
        <button class="btn-ghost" id="fsimClear">🧹 Bersihkan</button>
      </div>
      <div class="table-wrap">
        <table class="histtable" id="fsimClosedTable">
          <thead><tr>
            <th>Coin</th><th>Entry</th><th>Exit</th><th>Alasan</th>
            <th>P&amp;L bersih</th><th>%</th><th>kotor %</th><th>biaya</th><th>Waktu</th>
          </tr></thead>
          <tbody id="fsimClosedBody"></tbody>
        </table>
      </div>
      <div class="hint" id="fsimHint"></div>
    </div>

    <!-- Paper trading: SETIAP pump dicatat seolah dibeli, dengan biaya penuh -->
    <div class="card full" id="card-paper_trade">
      <div class="toolbar">
        <h2 style="margin:0">📋 Paper trading FOMO <span id="paperCount" class="sub"></span></h2>
        <span class="sub" id="paperMeta"></span>
      </div>
      <div class="stats">
        <div class="stat"><div class="k">Trade selesai</div><div class="v" id="paperN">—</div></div>
        <div class="stat"><div class="k">Median bersih</div><div class="v" id="paperNetMed">—</div></div>
        <div class="stat"><div class="k">Win-rate bersih</div><div class="v" id="paperWR">—</div></div>
        <div class="stat"><div class="k">Total bersih</div><div class="v" id="paperNetIdr">—</div></div>
        <div class="stat"><div class="k">Median kotor</div><div class="v" id="paperGrossMed">—</div></div>
      </div>
      <div id="paperWarn" class="hint" style="margin-top:8px"></div>
      <div class="row" style="gap:16px;flex-wrap:wrap;margin-top:12px">
        <div style="flex:1;min-width:260px">
          <h2 style="font-size:14px;margin:0 0 6px">Per tier likuiditas</h2>
          <div class="table-wrap"><table class="histtable"><thead><tr>
            <th>Tier</th><th>n</th><th>bersih med.</th><th>WR</th><th>kotor med.</th>
          </tr></thead><tbody id="paperTierBody"></tbody></table></div>
        </div>
        <div style="flex:1;min-width:260px">
          <h2 style="font-size:14px;margin:0 0 6px">Per spread saat entry</h2>
          <div class="table-wrap"><table class="histtable"><thead><tr>
            <th>Spread</th><th>n</th><th>bersih med.</th><th>WR</th><th>kotor med.</th>
          </tr></thead><tbody id="paperSpreadBody"></tbody></table></div>
        </div>
      </div>
      <div class="row" style="gap:16px;flex-wrap:wrap;margin-top:12px">
        <div style="flex:1;min-width:260px">
          <h2 style="font-size:14px;margin:0 0 6px">Per besar pump</h2>
          <div class="table-wrap"><table class="histtable"><thead><tr>
            <th>Pump</th><th>n</th><th>bersih med.</th><th>WR</th><th>kotor med.</th>
          </tr></thead><tbody id="paperPumpBody"></tbody></table></div>
        </div>
        <div style="flex:1;min-width:260px">
          <h2 style="font-size:14px;margin:0 0 6px">Per alasan exit</h2>
          <div class="table-wrap"><table class="histtable"><thead><tr>
            <th>Exit</th><th>n</th><th>bersih med.</th><th>WR</th><th>hold</th>
          </tr></thead><tbody id="paperExitBody"></tbody></table></div>
        </div>
      </div>
      <div class="toolbar" style="margin-top:14px">
        <h2 style="margin:0;font-size:15px">Trade terakhir</h2>
        <span>
          <a class="btn-ghost" href="/api/paper_trade.csv" download style="text-decoration:none">⬇️ CSV</a>
          <button class="btn-ghost" id="paperClear">🧹 Bersihkan</button>
        </span>
      </div>
      <div class="table-wrap">
        <table class="histtable">
          <thead><tr>
            <th>Coin</th><th>Waktu</th><th>Pump</th><th>Spread</th><th>BEP</th>
            <th>kotor %</th><th>bersih %</th><th>Exit</th><th>Hold</th><th>Filter</th>
          </tr></thead>
          <tbody id="paperRecentBody"></tbody>
        </table>
      </div>
      <div class="hint"><b>Setiap</b> pump terdeteksi dicatat di sini seolah-olah dibeli Rp <span id="paperModal">1.000.000</span> — dibeli sungguhan atau tidak — lalu ditutup dengan strategi exit yang sama persis dengan Simulasi FOMO, tapi <b>setelah fee + spread</b>. Tanpa uang asli, tanpa order, tanpa alert. Gunanya cuma satu: <b>memperbesar ukuran sampel</b>, supaya keputusan trading tidak diambil dari belasan trade. Pump yang <i>ditolak</i> filter juga tetap dicatat (kolom Filter) — kalau tidak, efek filternya tidak akan pernah bisa diukur.</div>
    </div>

    <!-- Daftar FOMO: grafik historis SETIAP event FOMO terdeteksi, dibeli atau tidak -->
    <div class="card full" id="card-fomo_history">
      <div class="toolbar">
        <h2 style="margin:0">📈 Daftar FOMO <span id="fhistCount" class="sub"></span></h2>
        <span class="sub" id="fhistMeta"></span>
      </div>
      <div class="table-wrap">
        <table class="histtable" id="fhistScanningTable">
          <thead><tr>
            <th>Coin</th><th>Entry</th><th>Low</th><th>High</th><th>Terkini</th>
            <th>Peak volume</th><th>Sisa lacak</th><th class="no-sort">Grafik harga &amp; volume</th><th>Aksi</th>
          </tr></thead>
          <tbody id="fhistScanningBody"></tbody>
        </table>
      </div>
      <div class="toolbar" style="margin-top:14px">
        <h2 style="margin:0;font-size:15px">Selesai dilacak <span id="fhistDoneCount" class="sub"></span></h2>
      </div>
      <div class="table-wrap">
        <table class="histtable" id="fhistDoneTable">
          <thead><tr>
            <th>Coin</th><th>Entry</th><th>Low</th><th>High</th><th>Akhir</th>
            <th>Peak volume</th><th>Durasi</th><th class="no-sort">Grafik harga &amp; volume</th><th>Aksi</th>
          </tr></thead>
          <tbody id="fhistDoneBody"></tbody>
        </table>
      </div>
      <div class="hint">Tiap pump 🚀 terdeteksi (dibeli atau <b>tidak</b>) otomatis dilacak harga + volume 24j selama <span id="fhistKeepHint">6</span> jam — buat lihat "apa yang terjadi setelah pump", terlepas dari keputusan beli. Tombol <b>Take Out</b> menghentikan pelacakan satu coin lebih awal (bisa disembunyikan di ⚙️ Konfigurasi); yang ditarik manual bisa di-<b>Pulihkan</b> selama sisa jendela pelacakannya belum habis. Atur lama pelacakan di ⚙️ Konfigurasi.</div>
    </div>

    <!-- Sinyal BUY / SELL -->
    <div class="card full" id="card-signals">
      <div class="toolbar">
        <h2 style="margin:0">Sinyal BUY / SELL <span id="sigCount" class="sub"></span></h2>
        <div class="sig-controls">
          <input id="sigSearch" placeholder="cari coin…">
          <select id="sigAction"><option value="">Semua</option><option value="BUY">BUY</option><option value="SELL">SELL</option></select>
          <select id="sigLevel"><option value="">Semua level</option><option value="2">L2</option><option value="1">L1+</option><option value="0">Watchlist</option></select>
          <label class="mini-toggle" title="Notifikasi browser + suara saat alert baru">
            <input type="checkbox" id="notifChk" style="width:auto"> 🔔
          </label>
          <div class="mini-toggle" id="prioToggle" title="Urutkan sinyal terpenting di atas">
            <span class="switch sm" id="prioSwitch"></span>
            <span id="prioLabel">Prioritas: OFF</span>
          </div>
        </div>
      </div>
      <div class="signals" id="signalsBox"></div>
      <div class="hint">Level 1/2 = alert terkirim ke Telegram · <b>WATCH</b> = kandidat (belum lolos semua syarat, tidak dikirim). Prioritas ON: yang terkuat di atas.</div>
    </div>

    <!-- Simulasi P&L per coin -->
    <div class="card full" id="card-simulation">
      <div class="toolbar">
        <h2 style="margin:0">💰 Simulasi P&amp;L <span id="simCount" class="sub"></span></h2>
        <span class="sub">Modal awal Rp 1 juta per coin &middot; compound (profit/loss dipakai modal trade berikutnya)</span>
      </div>
      <div class="stats" id="simStats">
        <div class="stat"><div class="k">Total Modal</div><div class="v" id="simTotalModal">—</div></div>
        <div class="stat"><div class="k">Total Ekuitas</div><div class="v" id="simTotalEquity">—</div></div>
        <div class="stat"><div class="k">Total P&amp;L</div><div class="v" id="simTotalPL">—</div></div>
        <div class="stat"><div class="k">Realized / Unrealized</div><div class="v" id="simRealizedUnreal" style="font-size:14px">—</div></div>
        <div class="stat"><div class="k">Return Keseluruhan</div><div class="v" id="simTotalPct">—</div></div>
      </div>
      <div class="table-wrap" style="margin-top:12px">
        <table class="histtable" id="simTable">
          <thead><tr>
            <th>Coin</th><th>Modal</th><th>Ekuitas</th>
            <th>P&amp;L (IDR)</th><th>%</th>
            <th>Unrealized</th>
            <th>Win</th><th>Loss</th><th>Open</th><th>Win-rate</th><th class="no-sort">Tren Ekuitas</th>
          </tr></thead>
          <tbody id="simBody"></tbody>
        </table>
      </div>
      <div class="hint">Model spot <b>long-only</b>: beli saat sinyal <b>BUY</b>, jual saat sinyal <b>SELL</b> berikutnya — <b>hanya bisa jual bila sedang holding</b> (tak bisa short). SELL tanpa posisi dilewati. Modal Rp 1 juta/coin, <b>compound</b>. Posisi yang masih <b>open</b> ditandai ke harga pasar saat ini (mark-to-market) — kolom <b>Unrealized</b> bergerak mengikuti harga selagi menunggu sinyal SELL. Diupdate otomatis dari riwayat alert.</div>
    </div>

    <!-- Riwayat alert -->
    <div class="card full" id="card-history">
      <div class="toolbar">
        <h2 style="margin:0">🧾 Riwayat Alert <span id="histCount" class="sub"></span></h2>
        <a class="btn-ghost" href="/api/history.csv" download>⬇ Export CSV</a>
      </div>
      <div class="table-wrap"><table class="histtable" id="histTable">
        <thead><tr><th>Waktu</th><th>Pair</th><th>Aksi</th><th>Lvl</th><th>Score</th><th>Entry</th><th>Harga kini</th><th>Status</th></tr></thead>
        <tbody id="histBody"></tbody>
      </table></div>
    </div>

    <!-- Log -->
    <div class="card full" id="card-log">
      <div class="toolbar">
        <h2 style="margin:0" id="logTitle">Log realtime</h2>
        <label style="margin:0"><input type="checkbox" id="autoscroll" checked> auto-scroll</label>
      </div>
      <div class="logbox" id="logbox"></div>
    </div>
  </div>
</div>

<!-- Modal konfigurasi (floating) -->
<div class="overlay" id="overlay">
  <div class="modal">
    <div class="modal-head">
      <h2>⚙️ Konfigurasi</h2>
      <div class="cfg-find">
        <input type="search" id="cfgSearch" placeholder="Cari setting…" autocomplete="off">
      </div>
      <button class="modal-close" id="cfgClose" title="Tutup">✕</button>
    </div>
    <div class="cfg-body">
      <nav class="cfg-nav" id="cfgNav">
        <button type="button" class="on" data-tab="umum"><span class="ico">⚙️</span><span class="lbl">Umum</span></button>
        <button type="button" data-tab="segmen"><span class="ico">🎛️</span><span class="lbl">Segmen</span></button>
        <button type="button" data-tab="deteksi"><span class="ico">🚀</span><span class="lbl">Deteksi</span></button>
        <button type="button" data-tab="alert"><span class="ico">🔔</span><span class="lbl">Alert</span></button>
        <button type="button" data-tab="simulasi"><span class="ico">🎯</span><span class="lbl">Simulasi</span></button>
        <button type="button" class="risk" data-tab="autotrade"><span class="ico">🤖</span><span class="lbl">Auto-Trade</span></button>
        <button type="button" data-tab="telegram"><span class="ico">📨</span><span class="lbl">Telegram</span></button>
      </nav>
      <div class="cfg-main" id="cfgMain">
      <div class="empty" id="cfgNoHit" style="display:none">Tidak ada setting yang cocok.</div>

      <!-- ===== Tab: Umum ===== -->
      <section class="cfg-pane on" data-pane="umum">
        <p class="cfg-lead">Cadence scan, timeframe, dan preferensi tampilan. Setelan di sini memengaruhi <b>semua</b> detektor.</p>
        <div class="cfg-group">
        <div class="cfg-sec">⏱️ Scan &amp; Timeframe</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Timeframe utama</label>
        <select id="primaryTf"></select>
        <div class="hint">Dasar keputusan sinyal (entry).</div>
      </div>
      <div class="field">
        <label>Timeframe konfirmasi tren</label>
        <select id="trendTf"></select>
        <div class="hint">Filter arah tren besar. Idealnya lebih tinggi dari TF utama.</div>
      </div>
    </div>
    <div class="field">
      <label>Interval scan penuh (detik)</label>
      <input type="number" id="interval" min="10" step="5">
      <div class="hint" id="intervalHint">Hanya bisa diubah saat EWS <b>OFF</b>.</div>
    </div>
    <div class="field">
      <label>Interval scan favorit (detik)</label>
      <input type="number" id="favInterval" min="10" step="5">
      <div class="hint">Coin favorit di-scan lebih sering dari scan penuh.</div>
    </div>
        </div>

        <div class="cfg-group">
        <div class="cfg-sec">🎚️ Tuning &amp; Tampilan</div>
    <div class="field">
      <label>Preset threshold</label>
      <div class="fav-add">
        <select id="presetSel"><option value="">— pilih preset —</option></select>
        <button class="btn-ghost" id="presetLoad">Muat</button>
        <button class="btn-ghost" id="presetSave">Simpan…</button>
        <button class="btn-danger" id="presetDel">Hapus</button>
      </div>
      <div class="hint">Simpan set tuning saat ini (scalping/swing) & muat kapan saja.</div>
    </div>
    <div class="field">
      <label>Jumlah baris log</label>
      <input type="number" id="logLines" min="10" max="1000" step="10">
    </div>
    <div class="field">
      <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
        <input type="checkbox" id="confirmedOnly" style="width:auto">
        ✅ Confirmed-only (buang candle terbentuk)
      </label>
      <div class="hint">Sinyal tidak repaint (lebih pasti) tapi telat 1 bar. Default OFF (early-warning).</div>
    </div>
    <div class="field">
      <label>Harga minimum coin (IDR)</label>
      <input type="number" id="minPriceIdr" min="0" step="any">
      <div class="hint">Abaikan coin dengan harga terakhir di bawah ini (mis. micro-price/receh). 0 = nonaktif.</div>
    </div>
        </div>

        <div class="cfg-group">
        <div class="cfg-sec">🕖 Waktu Buka (Open Time)</div>
    <label class="chk">
      <input type="checkbox" id="openTimeEnabled">
      <span><span class="chk-txt">🕖 Full scan tambahan tiap jam buka</span>
      <span class="hint">Sekali sehari, di luar cadence normal, supaya pump yang mulai bergerak sejak pagi tertangkap lebih awal.</span></span>
    </label>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Jam</label>
        <input type="number" id="openTimeHour" min="0" max="23" step="1">
      </div>
      <div class="field">
        <label>Menit</label>
        <input type="number" id="openTimeMinute" min="0" max="59" step="1">
      </div>
      <div class="field">
        <label>Offset UTC (menit)</label>
        <input type="number" id="openTimeOffset" min="-720" max="840" step="15">
        <div class="hint">WIB=420 · WITA=480 · WIT=540 · SGT=480 · UTC=0. Dibaca dari offset tetap ini, <b>bukan</b> timezone mesin — jam buka tetap benar walau bot dijalankan dari server di zona waktu lain.</div>
      </div>
    </div>
        </div>
      </section>

      <!-- ===== Tab: Segmen dashboard ===== -->
      <section class="cfg-pane" data-pane="segmen">
        <p class="cfg-lead">Matikan segmen → fiturnya <b>berhenti bekerja</b> dan panelnya disembunyikan. Empat segmen berikon tidak punya panel; semuanya bekerja di latar: <b>📡 Radar</b> memindai ±500 pair tiap scan (tanpa request tambahan) lalu mempromosikan yang bergerak ke scan penuh, dan tiga sisanya kanal peringatan <b>dini</b> yang berbunyi <i>sebelum</i> syarat alert penuh terpenuhi.</p>
        <div class="cfg-group">
        <div class="cfg-sec">🎛️ Segmen Dashboard</div>
        <div class="mod-grid" id="modGrid">
          <label><input type="checkbox" id="mod_signals"> Sinyal BUY/SELL</label>
          <label><input type="checkbox" id="mod_favorites"> Coin Favorit</label>
          <label><input type="checkbox" id="mod_movers"> Top Movers 24j</label>
          <label><input type="checkbox" id="mod_orderbook"> Likuiditas / Order Book</label>
          <label><input type="checkbox" id="mod_price_alerts"> Alert Harga Manual</label>
          <label><input type="checkbox" id="mod_calculator"> Kalkulator Posisi</label>
          <label><input type="checkbox" id="mod_performance"> Performa (win-rate)</label>
          <label><input type="checkbox" id="mod_simulation"> Simulasi P&amp;L</label>
          <label><input type="checkbox" id="mod_radar"> 📡 Radar pasar (pra-saring semua pair)</label>
          <label><input type="checkbox" id="mod_fomo_early"> ⚠️ Peringatan pump dini</label>
          <label><input type="checkbox" id="mod_accumulation"> 👀 Deteksi akumulasi</label>
          <label><input type="checkbox" id="mod_prealert"> 🔎 Pra-alert (skor menanjak)</label>
          <label><input type="checkbox" id="mod_fomo_sim"> Simulasi FOMO</label>
          <label><input type="checkbox" id="mod_fomo_history"> Daftar FOMO</label>
          <label><input type="checkbox" id="mod_paper_trade"> Paper Trading</label>
          <label><input type="checkbox" id="mod_auto_trade"> 🤖 Auto-Trade (uang asli)</label>
          <label><input type="checkbox" id="mod_history"> Riwayat Alert</label>
          <label><input type="checkbox" id="mod_log"> Log Realtime</label>
        </div>
        </div>
      </section>

      <!-- ===== Tab: Deteksi ===== -->
      <section class="cfg-pane" data-pane="deteksi">
        <p class="cfg-lead">Empat kanal, diperiksa dari yang paling <b>matang</b> ke yang paling <b>dini</b>, dan saling eksklusif — satu pair tidak pernah membunyikan dua kanal untuk gerakan yang sama. Hanya <b>FOMO Detector</b> yang menyalakan <code>is_fomo</code>; tiga kanal dini di bawahnya murni peringatan dan tidak menyentuh auto-trade, riwayat pump, maupun backtest.</p>
        <div class="cfg-group">
        <div class="cfg-sec">🚀 FOMO Detector <span class="tag-l" style="padding:1px 7px;border-radius:999px;font-size:9px">MEMICU AUTO-TRADE</span></div>
    <label class="chk">
      <input type="checkbox" id="fomoEnabled">
      <span><span class="chk-txt">🚀 FOMO / Pump detector</span>
      <span class="hint">Deteksi coin yang sedang <b>meledak</b> (harga + volume naik mendadak) &amp; kirim alert 🚀 ke Telegram. Independen dari sinyal BUY/SELL.</span></span>
    </label>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Ambang lonjakan harga (%)</label>
        <input type="number" id="fomoPct" min="0.5" step="0.5">
        <div class="hint">Default +6% dalam ~15 menit.</div>
      </div>
      <div class="field">
        <label>Ambang volume (×)</label>
        <input type="number" id="fomoVol" min="1" step="0.5">
        <div class="hint">Default 3× rata-rata.</div>
      </div>
    </div>
    <div class="hint">🐢 Jendela di atas cuma menangkap lonjakan CEPAT. Pump yang naik <b>bertahap</b> berjam-jam (mis. +77% seharian tanpa satu bar 15-menit pun melewati ambang) baru kedeteksi lewat jendela kedua di bawah — supaya tidak telat sampai dekat puncak.</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Jendela bertahap (jam)</label>
        <input type="number" id="fomoSlowHours" min="0.25" max="12" step="0.25">
        <div class="hint">Default 1 jam.</div>
      </div>
      <div class="field">
        <label>Ambang lonjakan kumulatif (%)</label>
        <input type="number" id="fomoSlowPct" min="0.5" step="0.5">
        <div class="hint">Default +7% dalam jendela di atas.</div>
      </div>
      <div class="field">
        <label>Ambang volume bertahap (×)</label>
        <input type="number" id="fomoSlowVol" min="1" step="0.5">
        <div class="hint">Default 1.5× rata-rata (lebih longgar dari jendela cepat).</div>
      </div>
    </div>

        </div>

        <div class="cfg-group">
        <div class="cfg-sec">⚠️ Peringatan pump DINI</div>
    <div class="hint">Ambang FOMO di atas menurut definisinya baru berbunyi <i>setelah</i> +6% terjadi — terukur, median pump sudah naik <b>7,3%</b> saat alertnya keluar. Kanal ini berbunyi di separuh jalan.</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label class="chk"><input type="checkbox" id="fomoEarlyEnabled"> <span class="chk-txt">Aktifkan peringatan dini</span></label>
      </div>
      <div class="field">
        <label>Ambang lonjakan dini (%)</label>
        <input type="number" id="fomoEarlyPct" min="0.5" step="0.5">
        <div class="hint">Default +3% (separuh ambang FOMO penuh).</div>
      </div>
      <div class="field">
        <label>Ambang volume dini (×)</label>
        <input type="number" id="fomoEarlyVol" min="1" step="0.5">
        <div class="hint">Default 2× rata-rata.</div>
      </div>
    </div>

        </div>

        <div class="cfg-group">
        <div class="cfg-sec">👀 Deteksi AKUMULASI (pra-pump)</div>
    <div class="hint">Satu-satunya detektor yang bisa berbunyi <b>sebelum harga bergerak</b>: volume masuk deras sementara harga masih diam. Karena paling dini, ia juga paling sering salah — perlakukan sebagai petunjuk, bukan sinyal.</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label class="chk"><input type="checkbox" id="accumEnabled">
          <span><span class="chk-txt">Aktifkan deteksi</span>
          <span class="hint">Tetap jalan &amp; tercatat di log walau notifikasi mati. Sakelar kirim-Telegram-nya pindah ke tab <b>🔔 Alert</b>.</span></span></label>
      </div>
      <div class="field">
        <label>Ambang volume (×)</label>
        <input type="number" id="accumVol" min="1" step="0.5">
        <div class="hint">Default 2× rata-rata.</div>
      </div>
      <div class="field">
        <label>Gerak harga maks — jendela cepat (%)</label>
        <input type="number" id="accumMaxPct" min="0.1" step="0.5">
        <div class="hint">Default 2%. Di atas ini harganya sudah gerak = bukan akumulasi.</div>
      </div>
      <div class="field">
        <label>Gerak harga maks — jendela lambat (%)</label>
        <input type="number" id="accumMaxSlowPct" min="0.1" step="0.5">
        <div class="hint">Default 5%. Tanpa syarat kedua ini, dataran datar di <b>puncak</b> pump ikut lolos sebagai "akumulasi".</div>
      </div>
      <div class="field">
        <label>RSI maksimum</label>
        <input type="number" id="accumRsiMax" min="1" max="100" step="1">
        <div class="hint">Default 70. RSI panas = gerakan sudah dimulai.</div>
      </div>
    </div>

        </div>

        <div class="cfg-group">
        <div class="cfg-sec">🔎 Pra-alert (watchlist yang skornya menanjak)</div>
    <div class="hint">Terukur dari log: <b>2.366</b> slot watchlist berbanding <b>23</b> slot alert penuh dalam 1.584 scan — 99% deteksi awal berhenti di dashboard dan tidak pernah sampai Telegram. Yang dikirim hanya kandidat yang skornya <b>naik berturut-turut</b>, karena arah perubahan skor membedakan setup yang matang dari yang cuma menggantung di angka sama.</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Skor minimum</label>
        <input type="number" id="prealertScore" min="0" max="100" step="1">
        <div class="hint">Default 75 (alert penuh butuh <span id="lvl1Hint">85</span>).</div>
      </div>
      <div class="field">
        <label>Kenaikan skor minimum</label>
        <input type="number" id="prealertMinDelta" min="1" step="1">
        <div class="hint">Default 3 poin selama rentetan naik.</div>
      </div>
    </div>
        </div>

        <div class="cfg-group">
        <div class="cfg-sec">💧 Likuiditas — vonis tradability FOMO</div>
    <div class="hint">Dua angka ini <b>tidak lagi menahan</b> alert 🚀 — sejak FOMO jadi sinyal <i>peringatan</i>, hasil ukurnya dibawa <b>di dalam</b> pesan (spread · depth · breakeven) supaya kamu yang memutuskan. Keduanya tetap jadi vonis layak-trading yang dibaca <code>paper_trade</code> &amp; riwayat alert.</div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Spread maksimum alert FOMO (%)</label>
        <input type="number" id="fomoMaxSpread" min="0" step="0.1">
        <div class="hint">Default <b>1,0%</b>. Aritmetikanya: breakeven = fee <span id="feeHint">0,3</span>%×2 + spread, sedangkan trade pump ~30 menit cuannya biasa +0,5…+4%. Spread 2% berarti breakeven 2,6% — di atas hampir seluruh distribusi itu. Alert teknikal dibatasi ambang umum <span id="capHint">3</span>%.</div>
      </div>
      <div class="field">
        <label>Kedalaman buku minimum FOMO (IDR)</label>
        <input type="number" id="fomoMinDepth" min="0" step="10000000">
        <div class="hint">Default 50 jt (10 level teratas, bid+ask). Pump menarik banyak peserta ke buku yang sama sekaligus.</div>
      </div>
    </div>
        </div>
      </section>

      <!-- ===== Tab: Alert (kirim ke Telegram) ===== -->
      <section class="cfg-pane" data-pane="alert">
        <p class="cfg-lead">Sakelar khusus <b>pengiriman ke Telegram</b>, satu per kanal. Mematikan salah satu di sini <b>tidak</b> mematikan deteksinya — dashboard, auto-trade, FOMO-sim, riwayat pump, dan riwayat alert/win-rate tetap jalan persis seperti biasa, cuma pesannya yang ditahan.</p>
        <div class="cfg-group">
        <div class="cfg-sec">🔔 Kirim ke Telegram per kanal</div>
        <label class="chk">
          <input type="checkbox" id="alertTechnicalEnabled">
          <span><span class="chk-txt">Alert Teknikal (BUY/SELL)</span>
          <span class="hint">Sinyal level ≥1 (URGENT/EXTREME) tetap dihitung &amp; tampil di dashboard walau ini mati.</span></span>
        </label>
        <label class="chk">
          <input type="checkbox" id="alertFomoEnabled">
          <span><span class="chk-txt">🚀 Alert FOMO / Pump</span>
          <span class="hint">Deteksi (dan pemicu auto-trade/fomo-sim/riwayat pump) tetap jalan; ini cuma pesan 🚀 ke Telegram.</span></span>
        </label>
        <label class="chk">
          <input type="checkbox" id="alertFomoEarlyEnabled">
          <span><span class="chk-txt">⚠️ Peringatan pump dini</span>
          <span class="hint">Kanal dini (+3%/2×), independen dari FOMO penuh di atas.</span></span>
        </label>
        <label class="chk">
          <input type="checkbox" id="accumNotify">
          <span><span class="chk-txt">👀 Deteksi Akumulasi</span>
          <span class="hint">Default <b>mati</b>: kanal ini menebak sebelum harga gerak, jadi paling sering bunyi tanpa berujung pump. Deteksinya sendiri diatur di tab Deteksi.</span></span>
        </label>
        <label class="chk">
          <input type="checkbox" id="alertPrealertEnabled">
          <span><span class="chk-txt">🔎 Pra-alert (skor menanjak)</span>
          <span class="hint">99% kandidat pra-alert berhenti di dashboard; ini menahan sisanya yang lolos syarat kirim.</span></span>
        </label>
        <label class="chk">
          <input type="checkbox" id="alertPriceEnabled">
          <span><span class="chk-txt">🔔 Alert Harga Manual</span>
          <span class="hint">Status "kena" tiap alert harga tetap tercatat di panelnya; ini cuma menahan notifikasi Telegram-nya.</span></span>
        </label>
        </div>
      </section>

      <!-- ===== Tab: Simulasi (uang bohongan) ===== -->
      <section class="cfg-pane" data-pane="simulasi">
        <p class="cfg-lead">Semua di tab ini <b>uang simulasi</b> — nol order dikirim ke Indodax. Gunanya mengukur strategi sebelum menaruh uang sungguhan di tab Auto-Trade.</p>
        <div class="cfg-group">
        <div class="cfg-sec">🎯 Simulasi FOMO (beli pump → jual otomatis)</div>
    <div class="field">
      <label>Strategi exit</label>
      <select id="fsimStrategy">
        <option value="target">🪞 Bayangan Auto-Trade (jual di +margin%, tanpa SL)</option>
        <option value="trailing">Trailing stop dari puncak (+ SL, TP, time cap)</option>
      </select>
      <div class="hint" id="fsimStrategyHint"></div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label class="chk"><input type="checkbox" id="fsimAuto">
          <span><span class="chk-txt">🤖 Auto-buy tiap FOMO</span>
          <span class="hint">Otomatis buka posisi simulasi tiap pump baru terdeteksi. OFF = beli manual dari panel.</span></span></label>
      </div>
      <div class="field">
        <label class="chk"><input type="checkbox" id="fsimAutoSell">
          <span><span class="chk-txt">🤖 Auto-sell (eksekusi strategi exit)</span>
          <span class="hint">Jual otomatis saat TP/SL/trailing/time-cap kena. OFF = harga tetap dilacak tapi posisi hanya ditutup lewat tombol "Jual".</span></span></label>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Modal per posisi (IDR)</label>
        <input type="number" id="fsimModal" min="1000" step="1000">
      </div>
      <div class="field">
        <label>Lacak tiap (detik)</label>
        <input type="number" id="fsimInterval" min="5" step="1">
        <div class="hint">Cadence cek harga posisi terbuka. Default 10s.</div>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Trailing stop (%)</label>
        <input type="number" id="fsimTrail" min="0.5" step="0.5">
        <div class="hint">Jual bila turun sekian % dari puncak. Mengetat otomatis saat cuan besar.</div>
      </div>
      <div class="field">
        <label>Hard stop-loss (%)</label>
        <input type="number" id="fsimHardSl" min="0.5" step="0.5">
        <div class="hint">Cut rugi bila turun ≥ ini dari entry.</div>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Ceiling take-profit (%)</label>
        <input type="number" id="fsimTp" min="0" step="1">
        <div class="hint">Kunci cuan besar bila naik ≥ ini. 0 = off.</div>
      </div>
      <div class="field">
        <label>Trailing aktif setelah cuan (%)</label>
        <input type="number" id="fsimArm" min="0" step="0.5">
        <div class="hint">Trailing baru menyala setelah cuan puncak ≥ ini.</div>
      </div>
    </div>
    <div class="field">
      <label>Tahan maksimal (menit)</label>
      <input type="number" id="fsimMaxHold" min="0" step="1">
      <div class="hint">Jual paksa setelah sekian menit (momentum habis). 0 = off.</div>
    </div>

        </div>

        <div class="cfg-group">
        <div class="cfg-sec">📈 Daftar FOMO (grafik historis semua event FOMO)</div>
    <div class="field">
      <label>Keep scan (jam)</label>
      <input type="number" id="fhistKeepHours" min="0.5" max="168" step="0.5">
      <div class="hint">Lama pelacakan harga &amp; volume tiap pump terdeteksi — <b>dibeli atau tidak</b>. Dipakai untuk grafik historis (entry/low/high/peak volume) di panel Daftar FOMO. Default 6 jam.</div>
    </div>
    <label class="chk" style="margin-top:13px">
      <input type="checkbox" id="fhistTakeoutBtn">
      <span><span class="chk-txt">Tampilkan tombol "Take Out"</span>
      <span class="hint">Tombol untuk menghentikan pelacakan satu pump lebih awal di panel Daftar FOMO. Matikan kalau tidak ingin tak sengaja memotong pengamatan. Pelacakan tetap jalan normal; command Telegram <code>/fomotakeout</code> tidak terpengaruh.</span></span>
    </label>
        </div>
      </section>

      <!-- ===== Tab: Auto-Trade (UANG SUNGGUHAN) ===== -->
      <section class="cfg-pane" data-pane="autotrade">
        <p class="cfg-lead">⚠️ Satu-satunya tab yang bisa <b>memindahkan uang sungguhan</b>. Aturannya cuma satu: pump <b>new entry</b> yang coin-nya belum dipegang → beli → pasang limit sell di +margin. Tidak ada stop-loss dan tidak ada batas jumlah posisi.</p>
        <div class="cfg-group risk">
        <div class="cfg-sec">🤖 Auto-Trade (ORDER SUNGGUHAN ke Indodax)</div>
    <div id="atCredBox" class="hint" style="margin-bottom:10px"></div>
    <label class="chk">
      <input type="checkbox" id="atEnabled">
      <span><span class="chk-txt">Aktifkan auto-trade</span>
      <span class="hint">Master switch. OFF = tidak ada order apa pun, apa pun isi setting di bawah.</span></span>
    </label>
    <label class="chk" style="margin-top:13px">
      <input type="checkbox" id="atDryRun">
      <span><span class="chk-txt">🧪 Dry run (jangan kirim order)</span>
      <span class="hint"><b>Biarkan ON dulu.</b> Semua keputusan dihitung &amp; dicatat di panel + log, tapi tidak satu pun order dikirim ke Indodax. Matikan hanya kalau kamu sudah lihat keputusannya benar.</span></span>
    </label>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label class="chk"><input type="checkbox" id="atBuy">
          <span><span class="chk-txt">Auto-buy</span>
          <span class="hint">Beli tiap pump new entry yang coin-nya belum dipegang.</span></span></label>
      </div>
      <div class="field">
        <label class="chk"><input type="checkbox" id="atSell">
          <span><span class="chk-txt">Auto-sell</span>
          <span class="hint">Pasang limit sell di target begitu pembelian terisi.</span></span></label>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Target margin jual (%)</label>
        <input type="number" id="atMargin" min="0.5" max="100" step="0.5">
        <div class="hint">Limit sell dipasang di harga beli +sekian persen.</div>
      </div>
      <div class="field">
        <label>Basis margin</label>
        <select id="atBasis">
          <option value="gross">Kotor (gerak harga)</option>
          <option value="net">Bersih (setelah fee+spread)</option>
        </select>
        <div class="hint">Kotor = harga beli × (1+margin). Bersih = tambah biaya di atasnya.</div>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Modal per beli (IDR)</label>
        <input type="number" id="atModalCfg" min="10000" step="10000">
        <div class="hint">Ditolak bila di bawah minimum order pair.</div>
      </div>
      <div class="field">
        <label>Tipe order beli</label>
        <select id="atOrderType">
          <option value="market">Market (pasti terisi)</option>
          <option value="limit">Limit agresif (berplafon)</option>
        </select>
        <div class="hint">Spread saat pump terukur median 3%, p90 ~11% — market bisa isi jauh di atas harga acuan.</div>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Slip limit beli (%)</label>
        <input type="number" id="atSlip" min="0" max="5" step="0.1">
        <div class="hint">Hanya dipakai bila tipe order = limit.</div>
      </div>
      <div class="field">
        <label>Ambang debu (IDR)</label>
        <input type="number" id="atDust" min="0" step="1000">
        <div class="hint">Saldo coin di bawah ini dianggap "tidak dipegang", supaya sisa receh tidak memblokir pair selamanya.</div>
      </div>
    </div>
    <div class="row" style="align-items:flex-start">
      <div class="field">
        <label>Lewati beli bila spread &gt; (%)</label>
        <input type="number" id="atMaxSpread" min="0" max="50" step="0.5">
        <div class="hint"><b>0 = jangan pernah lewati.</b> Diukur pada 220 pump 4-10 Ags: &le;1% memberi 50,8%, &le;2% memberi 56,5% hit +10%.</div>
      </div>
      <div class="field">
        <label>Depth buku minimum (IDR)</label>
        <input type="number" id="atMinDepth" min="0" step="1000000">
        <div class="hint"><b>0 = mati.</b> Depth tidak terukur &rarr; tidak beli (fail-closed). Order market ke buku tipis terisi jauh di atas harga sinyal.</div>
      </div>
    </div>
    <div class="field">
      <label><input type="checkbox" id="atRepeatBuy"> Boleh beli pair yang sama berulang dalam satu pump</label>
      <div class="hint">
        <b>OFF</b> = hanya pump "new entry" (satu beli per pump).
        <b>ON</b> = beli lagi tiap deteksi, asal coin tidak sedang dipegang &mdash; guard saldo tetap berlaku, jadi polanya beli &rarr; target terisi &rarr; boleh beli lagi.<br>
        Simulasi 165 alert 4-10 Ags (modal Rp100rb, target +10%, biaya penuh):
        OFF <b>+Rp30.910</b> (35 beli) &middot; ON <b>+Rp165.058</b> (63 beli).
        Hit per notifikasi naik dari 64,3% (alert ke-1) ke 89,6% (alert ke-5+).<br>
        <b>Peringatan:</b> angka itu dari 7 hari pasar NAIK. Untung dibatasi +10%, rugi tidak dibatasi (tidak ada stop-loss).
        Bila win-rate turun ~81% &rarr; ~70%, totalnya berbalik negatif.
      </div>
    </div>

        </div>
      </section>

      <!-- ===== Tab: Telegram ===== -->
      <section class="cfg-pane" data-pane="telegram">
        <p class="cfg-lead">Tujuan pengiriman semua alert. Dua field ini <b>tidak</b> ikut ter-reset dan tidak ikut tersimpan ke preset.</p>
        <div class="cfg-group">
        <div class="cfg-sec">📨 Telegram</div>
    <div class="field">
      <label>Bot Token</label>
      <input type="password" id="botToken" placeholder="123456:ABC-...">
    </div>
    <div class="field" style="margin-top:13px">
      <label>Chat ID</label>
      <input type="text" id="chatId" placeholder="123456789">
    </div>
        </div>
      </section>

      </div><!-- /cfg-main -->
    </div><!-- /cfg-body -->
    <div class="modal-actions">
      <button class="btn-danger" id="cfgReset">↺ Reset default</button>
      <div class="hint" style="margin:0;flex:1 1 auto;min-width:170px">Reset hanya field tuning. Bot Token, Chat ID, status ON/OFF &amp; sakelar auto-trade tetap.</div>
      <div style="display:flex;gap:10px">
        <button class="btn-ghost" id="cfgCancel">Tutup</button>
        <button class="btn-primary" id="cfgSave">Simpan semua</button>
      </div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
let cfgOpen = false;     // saat modal konfigurasi terbuka, jangan timpa field-nya
// Status live auto-trade saat form dibuka. Konfirmasi "uang sungguhan" hanya
// muncul saat BERPINDAH ke live — kalau muncul tiap simpan, ia berubah jadi
// dialog yang di-klik OK tanpa dibaca, dan justru berhenti melindungi apa pun.
let liveWasOn = false;
let enabledState = false;
let tfLoaded = false;
let priority = localStorage.getItem("ews_priority") === "1";
let fomoEnabled = false;   // panel FOMO hanya tampil bila detektor aktif
let signals = [];
let favData = {favorites:[], available:[], market:[]};

// Toggle per segmen: sembunyikan panel & lewati polling saat off.
// "radar", "fomo_early", "accumulation" dan "prealert" tidak punya panel sendiri
// — keempatnya murni segmen BACKEND (deteksi & kanal alert). applyModules() aman
// untuk key tanpa panel karena penjaga `if(el)` di bawah.
const MODULE_KEYS = ["signals","favorites","movers","orderbook","price_alerts","calculator","performance","simulation","radar","fomo_early","accumulation","prealert","fomo_sim","fomo_history","paper_trade","auto_trade","history","log"];
let modules = {};
function modEnabled(name){ return modules[name] !== false; }
function applyModules(m){
  modules = m || {};
  MODULE_KEYS.forEach(name=>{
    const el = $("card-"+name);
    if(el) el.style.display = (modules[name]===false) ? "none" : "";
  });
}

// ── Batas tinggi tabel ────────────────────────────────────────────────────
// Semua tabel maksimal 20 baris terlihat; sisanya di-scroll di dalam panel.
// Tingginya diukur, bukan dihitung dari px konstan: baris di Simulasi FOMO /
// Daftar FOMO / Simulasi P&L memuat sparkline, jadi jauh lebih tinggi dari
// baris teks biasa dan satu angka max-height untuk semua tabel pasti meleset.
const TABLE_MAX_ROWS = 20;
function capTable(wrap){
  const tb = wrap.querySelector("tbody");
  if(!tb) return;
  const rows = tb.rows;
  if(rows.length <= TABLE_MAX_ROWS){          // muat semua → tanpa scroll
    wrap.classList.remove("capped");
    wrap.style.maxHeight = "";
    return;
  }
  const head = wrap.querySelector("thead");
  // offsetTop keduanya relatif ke offsetParent yang sama → selisihnya = tinggi
  // 20 baris pertama, apa pun isinya.
  const body = rows[TABLE_MAX_ROWS].offsetTop - rows[0].offsetTop;
  if(body <= 0) return;                       // tabel tersembunyi: ukur nanti
  wrap.style.maxHeight = ((head ? head.offsetHeight : 0) + body) + "px";
  wrap.classList.add("capped");
}
let capQueued = false;
function capAllTables(){
  if(capQueued) return;
  capQueued = true;
  // setTimeout, bukan requestAnimationFrame: dashboard ini sering ditinggal di
  // tab latar dan rAF tidak pernah jalan di sana — tabelnya akan tetap panjang
  // sampai tab dilihat lagi.
  setTimeout(()=>{
    capQueued = false;
    document.querySelectorAll(".table-wrap").forEach(capTable);
  }, 0);
}
// Isi tabel ditulis oleh belasan fungsi refresh dengan cadence berbeda-beda;
// mengamati DOM sekali jauh lebih tahan lama daripada menempelkan panggilan di
// tiap innerHTML (dan otomatis mencakup tabel yang ditambahkan nanti).
// Disaring ke mutasi di dalam .table-wrap saja: log realtime menulis ulang
// isinya tiap 2 detik dan itu tidak perlu memicu pengukuran layout.
new MutationObserver((muts)=>{
  for(const m of muts){
    const t = m.target;
    if(t && t.nodeType === 1 && t.closest && t.closest(".table-wrap")){
      capAllTables(); return;
    }
  }
}).observe(document.documentElement, {childList:true, subtree:true});
window.addEventListener("resize", capAllTables);

// ── Kolom tabel bisa disortir ────────────────────────────────────────────
// Klik header untuk urutkan; klik lagi untuk balik arah. State disimpan per
// tabel (kunci dari id tbody, karena beberapa tabel tak punya id sendiri) dan
// diterapkan ulang otomatis tiap tbody-nya ditulis ulang oleh salah satu dari
// belasan fungsi refresh — lewat observer global yang sama polanya dengan
// capAllTables di atas, supaya sort tidak "lupa" tiap kali data diperbarui.
const tableSortState = {};
function tableSortKey(table){
  if(!table.dataset.sortKey){
    const tb = table.querySelector("tbody");
    table.dataset.sortKey = (tb && tb.id) ? tb.id : "t" + Math.random().toString(36).slice(2);
  }
  return table.dataset.sortKey;
}
// Angka Indonesia pakai "." ribuan + "," desimal; angka mentah dari JS (persen,
// qty) pakai "." desimal apa adanya. "%" di akhir teks asli membedakan mana
// yang mana, supaya "8.005%" tidak salah dibaca sebagai "8005".
function numberFromCellText(orig){
  const isPct = /%$/.test(orig);
  let s = orig.replace(/Rp\s*/g,"").replace(/[%+]/g,"").trim();
  if(!/^-?[\d.,]+$/.test(s)) return NaN;
  if(s.includes(",")) s = s.replace(/\./g,"").replace(",", ".");
  else if(!isPct && /^-?\d{1,3}(\.\d{3})+$/.test(s)) s = s.replace(/\./g,"");
  return parseFloat(s);
}
function cellSortValue(td){
  if(!td) return null;
  if(td.dataset.sort !== undefined){
    const raw = td.dataset.sort.trim();
    if(raw === "") return null;
    const n = Number(raw);
    return isNaN(n) ? raw.toLowerCase() : n;
  }
  const txt = td.textContent.trim();
  if(!txt || txt === "—" || txt === "-") return null;
  const n = numberFromCellText(txt);
  return isNaN(n) ? txt.toLowerCase() : n;
}
function updateSortIndicators(table){
  const state = tableSortState[tableSortKey(table)];
  table.querySelectorAll("thead th.sortable").forEach((th,i)=>{
    const real = Number(th.dataset.colIdx);
    th.classList.toggle("sort-asc", !!state && state.col===real && state.dir==="asc");
    th.classList.toggle("sort-desc", !!state && state.col===real && state.dir==="desc");
    const arrow = th.querySelector(".sort-arrow");
    if(arrow){
      const want = (state && state.col===real) ? (state.dir==="asc"?"▲":"▼") : "▲▼";
      // Set hanya kalau berubah — textContent selalu ganti text node (childList
      // mutation) walau isinya sama, dan observer di bawah mengamati childList:
      // set tanpa syarat berarti observer melihat "ada mutasi" → panggil ulang
      // fungsi ini → set lagi → mutasi lagi → loop tak berhenti, UI hang.
      if(arrow.textContent !== want) arrow.textContent = want;
    }
  });
}
function applyTableSort(table){
  const state = tableSortState[tableSortKey(table)];
  if(!state) return;
  const tbody = table.querySelector("tbody");
  if(!tbody) return;
  const rows = Array.from(tbody.children).filter(r=>r.tagName==="TR");
  // Baris placeholder ("Belum ada …") pakai 1 sel colspan — jangan diacak.
  if(rows.length < 2 || rows.some(r=>r.children.length<=1)) { updateSortIndicators(table); return; }
  const withVal = rows.map(r => ({r, v: cellSortValue(r.children[state.col])}));
  withVal.sort((a,b)=>{
    if(a.v===null && b.v===null) return 0;
    if(a.v===null) return 1;
    if(b.v===null) return -1;
    let cmp = (typeof a.v==="number" && typeof b.v==="number")
      ? a.v-b.v : String(a.v).localeCompare(String(b.v), "id-ID");
    return state.dir==="asc" ? cmp : -cmp;
  });
  // Idempoten dengan sengaja: kalau urutan sudah sesuai, jangan sentuh DOM —
  // ini yang mencegah observer di atas memicu dirinya sendiri berulang saat
  // reorder-nya sendiri terdeteksi sebagai mutasi baru.
  const already = withVal.every((x,i)=> x.r === rows[i]);
  if(!already) withVal.forEach(x => tbody.appendChild(x.r));
  updateSortIndicators(table);
}
function initSortableTables(){
  document.querySelectorAll("table.histtable").forEach(table=>{
    const thead = table.querySelector("thead"), tbody = table.querySelector("tbody");
    if(!thead || !tbody) return;
    thead.querySelectorAll("th").forEach((th,i)=>{
      if(th.classList.contains("no-sort") || !th.textContent.trim()) return;
      th.classList.add("sortable");
      th.dataset.colIdx = i;
      th.appendChild(Object.assign(document.createElement("span"), {className:"sort-arrow", textContent:"▲▼"}));
      th.addEventListener("click", ()=>{
        const key = tableSortKey(table);
        const cur = tableSortState[key];
        const dir = (cur && cur.col===i && cur.dir==="asc") ? "desc" : "asc";
        tableSortState[key] = {col:i, dir};
        applyTableSort(table);
      });
    });
  });
}
new MutationObserver((muts)=>{
  const tables = new Set();
  for(const m of muts){
    const t = m.target;
    if(!t || t.nodeType!==1 || !t.closest) continue;
    // Hanya mutasi di dalam <tbody> (baris data ditulis ulang oleh refresh*())
    // yang perlu memicu sort ulang — perubahan di <thead> (label kolom, panah
    // sort) sengaja diabaikan, supaya updateSortIndicators() di atas tidak
    // memicu observer ini memanggil dirinya sendiri lagi.
    if(!t.closest("tbody")) continue;
    const table = t.closest("table.histtable");
    if(table && tableSortState[tableSortKey(table)]) tables.add(table);
  }
  tables.forEach(applyTableSort);
}).observe(document.documentElement, {childList:true, subtree:true});

function toast(msg, err){
  const t = $("toast"); t.textContent = msg;
  t.className = "toast show" + (err ? " err" : "");
  setTimeout(()=>{ t.className = "toast"; }, 2200);
}
function fmtTime(ts){
  if(!ts) return "—";
  const d = new Date(ts*1000);
  return d.toLocaleTimeString("id-ID",{hour:"2-digit",minute:"2-digit",second:"2-digit"});
}
function fmtUptime(s){
  if(!s) return "0s";
  const h=Math.floor(s/3600), m=Math.floor(s%3600/60), sec=s%60;
  return (h?h+"j ":"")+(m?m+"m ":"")+sec+"s";
}

async function refreshStatus(){
  try{
    const r = await fetch("/api/status"); const d = await r.json();
    const on = d.enabled; enabledState = on;
    $("dot").className = "dot" + (on ? " on" : "");
    $("stateText").textContent = on ? "AKTIF" : "NONAKTIF";
    $("tgState").textContent = "telegram: " + (d.telegram_ready ? "siap ✓" : "belum diset");

    // Panel FOMO hanya tampil bila detektor FOMO aktif.
    fomoEnabled = !!d.fomo_enabled;
    $("fomoCard").style.display = fomoEnabled ? "" : "none";
    if(fomoEnabled) renderFomo();

    // Terapkan visibilitas segmen (selalu, walau modal terbuka).
    applyModules(d.modules);

    // Isi dropdown timeframe sekali (utama + tren).
    if(!tfLoaded && Array.isArray(d.timeframes)){
      const opts = d.timeframes.map(t=>`<option value="${esc(t)}">${esc(t)}</option>`).join("");
      $("primaryTf").innerHTML = opts;
      $("trendTf").innerHTML = opts;
      tfLoaded = true;
    }

    // Prefill field modal hanya saat modal tertutup (agar tidak menimpa input user).
    if(!cfgOpen){
      $("interval").value = d.interval_scan;
      $("interval").disabled = on;                 // interval penuh hanya saat OFF
      $("intervalHint").style.opacity = on ? ".5" : "1";
      $("favInterval").value = d.favorites_interval;
      $("logLines").value = d.log_lines;
      $("primaryTf").value = d.primary_tf;
      $("trendTf").value = d.trend_tf;
      $("fomoEnabled").checked = !!d.fomo_enabled;
      $("fomoPct").value = d.fomo_price_pct;
      $("fomoVol").value = d.fomo_volume_mult;
      $("fomoSlowHours").value = d.fomo_slow_window_hours;
      $("fomoSlowPct").value = d.fomo_slow_price_pct;
      $("fomoSlowVol").value = d.fomo_slow_vol_mult;
      $("fomoEarlyEnabled").checked = !!d.fomo_early_enabled;
      $("fomoEarlyPct").value = d.fomo_early_price_pct;
      $("fomoEarlyVol").value = d.fomo_early_vol_mult;
      $("accumEnabled").checked = !!d.accum_enabled;
      $("accumNotify").checked = !!d.accum_notify;
      $("accumVol").value = d.accum_vol_mult;
      $("accumMaxPct").value = d.accum_max_price_pct;
      $("accumMaxSlowPct").value = d.accum_max_slow_pct;
      $("accumRsiMax").value = d.accum_rsi_max;
      $("prealertScore").value = d.prealert_score;
      $("prealertMinDelta").value = d.prealert_min_delta;
      $("fomoMaxSpread").value = d.fomo_max_spread_pct;
      $("fomoMinDepth").value = d.fomo_min_depth_idr;
      $("alertTechnicalEnabled").checked = !!d.alert_technical_enabled;
      $("alertFomoEnabled").checked = !!d.alert_fomo_enabled;
      $("alertFomoEarlyEnabled").checked = !!d.alert_fomo_early_enabled;
      $("alertPrealertEnabled").checked = !!d.alert_prealert_enabled;
      $("alertPriceEnabled").checked = !!d.alert_price_enabled;
      $("feeHint").textContent = String(d.fee_taker_pct).replace(".",",");
      $("capHint").textContent = String(d.max_spread_pct_cap).replace(".",",");
      $("fomoMaxSpread").max = d.max_spread_pct_cap;
      $("openTimeEnabled").checked = !!d.open_time_enabled;
      $("openTimeHour").value = d.open_time_hour;
      $("openTimeMinute").value = d.open_time_minute;
      $("openTimeOffset").value = d.open_time_utc_offset_min;
      $("confirmedOnly").checked = !!d.confirmed_only;
      $("minPriceIdr").value = d.min_price_idr;
      $("fsimAuto").checked = !!d.fomo_sim_auto;
      $("fsimAutoSell").checked = !!d.fomo_sim_auto_sell;
      $("fsimModal").value = d.fomo_sim_modal;
      $("fsimInterval").value = d.fomo_sim_interval;
      $("fsimTrail").value = d.fomo_sim_trail_pct;
      $("fsimHardSl").value = d.fomo_sim_hard_sl_pct;
      $("fsimTp").value = d.fomo_sim_tp_pct;
      $("fsimArm").value = d.fomo_sim_arm_pct;
      $("fsimMaxHold").value = d.fomo_sim_max_hold_min;
      $("fsimStrategy").value = d.fomo_sim_strategy || "target";
      fsimStrategyHint();
      $("fhistKeepHours").value = d.fomo_scan_keep_hours;
      $("fhistTakeoutBtn").checked = !!d.fomo_takeout_button;
      $("atEnabled").checked = !!d.auto_trade_enabled;
      $("atDryRun").checked = !!d.auto_trade_dry_run;
      liveWasOn = !!d.auto_trade_enabled && !d.auto_trade_dry_run;
      $("atBuy").checked = !!d.auto_trade_buy;
      $("atSell").checked = !!d.auto_trade_sell;
      $("atMargin").value = d.auto_trade_margin_pct;
      $("atBasis").value = d.auto_trade_margin_basis || "gross";
      $("atModalCfg").value = d.auto_trade_modal_idr;
      $("atOrderType").value = d.auto_trade_order_type || "market";
      $("atSlip").value = d.auto_trade_slip_pct;
      $("atMaxSpread").value = d.auto_trade_max_spread_pct;
      $("atMinDepth").value = d.auto_trade_min_depth_idr;
      $("atRepeatBuy").checked = !!d.auto_trade_repeat_buy;
      $("atDust").value = d.auto_trade_dust_idr;
      $("atCredBox").innerHTML = d.auto_trade_configured
        ? ("✅ Kredensial Indodax terbaca dari <b>" + esc(d.auto_trade_cred_source) + "</b>.")
        : ("⚠️ <b>Kredensial Indodax belum diset</b> — tidak ada order yang bisa dikirim. Isi env "
           + "<code>EWS_INDODAX_KEY</code> / <code>EWS_INDODAX_SECRET</code>, atau buat file <code>"
           + esc(d.auto_trade_cred_file) + "</code> di folder aplikasi berisi "
           + "<code>{\"key\":\"…\",\"secret\":\"…\"}</code>, lalu klik <b>Muat ulang kredensial</b> "
           + "di panel Auto-Trade. Cukup permission <b>view + trade</b> — jangan aktifkan withdraw.");
      MODULE_KEYS.forEach(k=>{ const c=$("mod_"+k); if(c) c.checked = (d.modules||{})[k] !== false; });
      $("botToken").value = d.bot_token || "";
      $("chatId").value = d.chat_id || "";
    }

    $("pairs").textContent = d.last_pairs || (on ? "…" : 0);
    // "Dipantau" = universe; yang benar-benar discan tiap siklus lebih sedikit
    // (inti tiap siklus + promosi radar + giliran tier luas).
    const si = d.last_scan_info || {};
    $("pairsBreak").textContent = si.scanned
      ? ("discan/siklus: " + si.scanned + " (inti " + (si.core||0)
         + " + radar " + (si.promoted||0) + " + gilir " + (si.rotating||0) + ")")
      : "";
    $("lastScan").textContent = fmtTime(d.last_scan_ts);
    $("dur").textContent = d.last_duration ? d.last_duration + "s" : "—";
    $("sent").textContent = d.total_sent ?? 0;
    $("scans").textContent = d.total_scans ?? 0;
    $("uptime").textContent = fmtUptime(d.uptime);
    if(d.api_requests!=null){
      const er = d.api_error_rate||0;
      const el = $("apiHealth");
      el.textContent = er + "% err";
      el.style.color = er < 2 ? "var(--ok)" : (er < 10 ? "var(--warn)" : "var(--danger)");
    }
  }catch(e){ /* diam */ }
}

function sigHtml(s){
  const buy = s.action === "BUY";
  const lvlTag = s.level>=2 ? '<span class="sig-tag tag-l l2">L2 EXTREME</span>'
              : s.level>=1 ? '<span class="sig-tag tag-l l1">L1 URGENT</span>'
              :              '<span class="sig-tag tag-l">WATCH</span>';
  const cls = "sig " + (buy?"buy":"sell") + (s.level===0?" watch":"") + (s.level>=2?" l2":"") + (s.is_fomo?" fomo":"");
  const fail = (s.failed_gates && s.failed_gates.length)
    ? `<div class="sig-fail">⚠ Belum lolos: ${s.failed_gates.map(esc).join(" · ")}</div>` : "";
  const fomoTag = s.is_fomo
    ? `<span class="sig-tag tag-fomo">🚀 FOMO +${esc(s.fomo_pct)}% · ${esc(s.fomo_vol_mult)}× vol</span>` : "";
  return `<div class="${cls}">
    <div class="sig-head">
      <span class="sig-tag ${buy?'tag-buy':'tag-sell'}">${buy?'🟢 BUY':'🔴 SELL'}</span>
      <span class="sig-pair">${esc(s.display)}</span>
      ${lvlTag}${fomoTag}
      <span class="sub">score ${s.score} · conf ${s.confidence}% · RR 1:${esc(s.rr)}</span>
      <span class="sig-price">Harga ${esc(s.price)}</span>
    </div>
    <div class="sig-plan">Entry ${esc(s.entry)} · SL ${esc(s.sl)} · TP ${esc(s.tp1)} / ${esc(s.tp2)} / ${esc(s.tp3)}</div>
    <div class="sig-meta">
      <span>${esc(s.trend)}</span><span>RSI ${esc(s.rsi)}</span><span>ADX ${esc(s.adx)}</span>
      <span>Vol ${esc(s.volume_pct)}%</span><span>MACD ${esc(s.macd)}</span><span>ATR ${esc(s.atr)}</span>
      ${s.divergence ? `<span style="color:${s.divergence==='bullish'?'var(--ok)':'var(--danger)'}">⚡ Div ${esc(s.divergence)}</span>` : ''}
    </div>
    ${fail}
  </div>`;
}

function renderSignals(){
  const box = $("signalsBox");
  let rows = signals.slice();
  // Filter: cari coin, aksi, level minimum.
  const q = ($("sigSearch").value||"").trim().toLowerCase();
  const fa = $("sigAction").value, fl = $("sigLevel").value;
  if(q)  rows = rows.filter(s => s.display.toLowerCase().includes(q) || s.pair.includes(q));
  if(fa) rows = rows.filter(s => s.action === fa);
  if(fl !== "") rows = rows.filter(s => s.level >= parseInt(fl,10));
  // Server sudah urut prioritas (level→score→conf). Prioritas OFF: urut A–Z pair.
  if(!priority) rows.sort((a,b)=> a.display.localeCompare(b.display));
  const total = signals.length;
  $("sigCount").textContent = rows.length!==total ? `(${rows.length}/${total})` : (total?`(${total})`:"");
  box.innerHTML = rows.length
    ? rows.map(sigHtml).join("")
    : '<div class="empty">Tidak ada sinyal cocok filter.</div>';
  renderFomo();
}

function renderFomo(){
  if(!fomoEnabled) return;                 // panel disembunyikan saat detektor off
  const box = $("fomoBox");
  if(!box) return;
  const rows = signals.filter(s => s.is_fomo)
                      .sort((a,b) => (b.fomo_pct||0) - (a.fomo_pct||0));
  $("fomoCount").textContent = rows.length ? `(${rows.length})` : "";
  box.innerHTML = rows.length
    ? rows.map(s=>{
        const btn = modEnabled("fomo_sim")
          ? `<div style="margin:-6px 0 12px"><button class="btn-ghost fomo-buy" data-pair="${esc(s.pair)}" style="color:var(--ok)">🎯 Beli (sim) & lacak 10s</button></div>`
          : "";
        return sigHtml(s) + btn;
      }).join("")
    : '<div class="empty">Belum ada pump terdeteksi. Detektor aktif &amp; memantau.</div>';
  box.querySelectorAll(".fomo-buy").forEach(b=>b.onclick=()=>fomoSimBuy(b.dataset.pair));
}

function applyPrioUI(){
  $("prioSwitch").className = "switch sm" + (priority ? " on" : "");
  $("prioLabel").textContent = "Prioritas: " + (priority ? "ON" : "OFF");
}

async function refreshSignals(){
  try{
    const r = await fetch("/api/signals"); const d = await r.json();
    signals = d.signals || [];
    checkNewAlerts();
    renderSignals();
  }catch(e){ /* diam */ }
}

// --- Notifikasi browser + suara saat alert baru ---
let notifSeen = new Set();
let notifFirst = true;
let audioCtx = null;
function beep(){
  try{
    audioCtx = audioCtx || new (window.AudioContext||window.webkitAudioContext)();
    const o=audioCtx.createOscillator(), g=audioCtx.createGain();
    o.connect(g); g.connect(audioCtx.destination);
    o.type="sine"; o.frequency.value=880; g.gain.value=0.07;
    o.start(); o.frequency.setValueAtTime(1180, audioCtx.currentTime+0.09);
    o.stop(audioCtx.currentTime+0.18);
  }catch(e){}
}
function checkNewAlerts(){
  const cur = new Set();
  const fresh = [];
  signals.filter(s=>s.level>=1).forEach(s=>{
    const k=s.pair+"|"+s.action; cur.add(k);
    if(!notifSeen.has(k)) fresh.push(s);
  });
  notifSeen = cur;
  if(notifFirst){ notifFirst=false; return; }        // jangan bunyi saat load pertama
  if(!$("notifChk").checked || !fresh.length) return;
  beep();
  if(window.Notification && Notification.permission==="granted"){
    fresh.slice(0,3).forEach(s=> new Notification(
      (s.action==="BUY"?"🟢 BUY ":"🔴 SELL ")+s.display,
      {body:`Level ${s.level} · score ${s.score} · ${s.price}`}));
  }
}

// --- Kalkulator position sizing ---
function fmtIDR(v){ return "Rp " + Math.round(v).toLocaleString("id-ID"); }
function calcPosition(){
  const modal=parseFloat($("cModal").value), risk=parseFloat($("cRisk").value),
        entry=parseFloat($("cEntry").value), sl=parseFloat($("cSL").value);
  const box=$("calcResult");
  if(!(modal>0&&risk>0&&entry>0&&sl>0)){ box.innerHTML="Isi modal, risiko %, entry & SL."; return; }
  const dist=Math.abs(entry-sl);
  if(dist<=0){ box.innerHTML="Entry & SL tidak boleh sama."; return; }
  const riskAmt=modal*risk/100, size=riskAmt/dist, posValue=size*entry, slPct=dist/entry*100;
  box.innerHTML =
    `Risiko: <b>${fmtIDR(riskAmt)}</b> (${risk}% modal) · Jarak SL: <b>${slPct.toFixed(2)}%</b><br>`+
    `Ukuran posisi: <b>${size.toLocaleString("id-ID",{maximumFractionDigits:8})}</b> coin<br>`+
    `Nilai posisi: <b>${fmtIDR(posValue)}</b>`+
    (posValue>modal?` <span style="color:var(--warn)">(melebihi modal — kurangi risiko%)</span>`:``);
}

function compact(n){
  n = Number(n) || 0; const a = Math.abs(n);
  if(a>=1e12) return (n/1e12).toFixed(2).replace(".",",")+" T";
  if(a>=1e9)  return (n/1e9).toFixed(2).replace(".",",")+" M";
  if(a>=1e6)  return (n/1e6).toFixed(2).replace(".",",")+" jt";
  if(a>=1e3)  return (n/1e3).toFixed(1).replace(".",",")+" rb";
  return String(n);
}

function favRowHtml(r){
  if(!r.available){
    return `<div class="fav">
      <button class="fav-rm" data-pair="${esc(r.pair)}" title="Hapus dari favorit">✕</button>
      <span class="fav-name">${esc(r.display)}</span>
      <span class="sub">data pasar tidak tersedia</span></div>`;
  }
  const c = Number(r.change_24h) || 0;
  const cls = c>0 ? "up" : (c<0 ? "down" : "flat");
  const arrow = c>0 ? "▲" : (c<0 ? "▼" : "—");
  const c7 = Number(r.change_7d) || 0;
  const sig = r.signal
    ? `<span class="fav-sig ${r.signal.action==='BUY'?'buy':'sell'}">${r.signal.action==='BUY'?'🟢':'🔴'} ${esc(r.signal.action)} L${esc(r.signal.level)} · ${esc(r.signal.confidence)}%</span>`
    : "";
  return `<div class="fav">
    <button class="fav-rm" data-pair="${esc(r.pair)}" title="Hapus dari favorit">✕</button>
    <span class="fav-name">${esc(r.display)}</span>
    <span class="fav-price">${esc(r.last)}</span>
    <span class="chg ${cls}">${arrow} ${c>0?'+':''}${esc(c)}% <span style="opacity:.7">24j</span></span>
    ${sig}
    <span class="fav-meta">
      <span>Vol ${compact(r.vol_idr)} IDR</span>
      <span>7h ${c7>0?'+':''}${esc(c7)}%</span>
      <span>H ${esc(r.high)} · L ${esc(r.low)}</span>
    </span>
  </div>`;
}

function renderFav(){
  const list = $("favList");
  const m = favData.market || [];
  $("favCount").textContent = favData.favorites.length ? `(${favData.favorites.length})` : "";
  list.innerHTML = m.length
    ? m.map(favRowHtml).join("")
    : '<div class="empty">Belum ada coin favorit. Tambah lewat dropdown di atas.</div>';
  list.querySelectorAll(".fav-rm").forEach(b =>
    b.addEventListener("click", () => editFav("remove", b.dataset.pair)));
}

function populateSelect(){
  const sel = $("favSelect");
  if(document.activeElement === sel) return;   // jangan ganggu saat user memilih
  const favSet = new Set(favData.favorites);
  const opts = (favData.available || []).filter(a => !favSet.has(a.pair));
  sel.innerHTML = '<option value="">Pilih coin untuk ditambah…</option>' +
    opts.map(a => `<option value="${esc(a.pair)}">${esc(a.display)}</option>`).join("");
  // Isi juga datalist untuk input cek likuiditas (order book).
  const dl = $("depthList");
  if(dl) dl.innerHTML = (favData.available||[]).map(a=>`<option value="${esc(a.pair)}">`).join("");
}

async function refreshFavorites(){
  if(!modEnabled("favorites")) return;
  try{
    const r = await fetch("/api/favorites"); const d = await r.json();
    favData = {favorites:d.favorites||[], available:d.available||[], market:d.market||[]};
    $("favMeta").textContent = "scan favorit tiap " + d.favorites_interval + "s"
      + (d.fav_scan_ts ? " · terakhir " + fmtTime(d.fav_scan_ts) : "");
    renderFav(); populateSelect();
  }catch(e){ /* diam */ }
}

async function editFav(action, pair){
  if(!pair) return;
  try{
    await fetch("/api/favorites",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:action, pair:pair})});
    toast(action==="add" ? "Favorit ditambah" : "Favorit dihapus");
    refreshFavorites();
  }catch(e){ toast("Gagal ubah favorit", true); }
}

async function refreshLogs(){
  if(!modEnabled("log")) return;
  try{
    const r = await fetch("/api/logs"); const d = await r.json();
    const box = $("logbox");
    if(d.log_lines) $("logTitle").textContent = "Log realtime · " + d.log_lines + " baris terakhir";
    box.innerHTML = (d.lines||[]).map(line=>{
      let cls = "logline";
      if(line.includes("| ERROR")) cls += " lvl-ERROR";
      else if(line.includes("| WARNING")) cls += " lvl-WARNING";
      else cls += " lvl-INFO";
      if(line.includes("ALERT L")) cls += " alert";   // sinyal terkirim → bold kuning
      const safe = line.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
      return `<div class="${cls}">${safe}</div>`;
    }).join("");
    if($("autoscroll").checked) box.scrollTop = box.scrollHeight;
  }catch(e){ /* diam */ }
}

async function refreshPerformance(){
  if(!modEnabled("performance")) return;
  try{
    const d = await (await fetch("/api/performance")).json();
    $("perfRate").textContent = d.resolved ? `· ${d.win_rate}% dari ${d.resolved} resolve` : "";
    $("pfWinRate").textContent = d.resolved ? d.win_rate + "%" : "—";
    $("pfWin").textContent = d.win; $("pfLoss").textContent = d.loss;
    $("pfOpen").textContent = d.open; $("pfTotal").textContent = d.total;
    const l1=d.by_level["1"], l2=d.by_level["2"], f=d.fomo;
    $("pfL1").textContent = (l1.win+l1.loss) ? `${l1.rate}% (${l1.win}/${l1.win+l1.loss})` : "—";
    $("pfL2").textContent = (l2.win+l2.loss) ? `${l2.rate}% (${l2.win}/${l2.win+l2.loss})` : "—";
    $("pfFomo").textContent = (f.win+f.loss) ? `${f.rate}% (${f.win}/${f.win+f.loss})` : "—";
  }catch(e){ /* diam */ }
}

function sparkline(daily, w, h){
  if(!daily || daily.length < 2) return '<span class="sub" style="color:var(--muted)">—</span>';
  const vals = daily.map(d => d.equity);
  const mn = Math.min(...vals), mx = Math.max(...vals), rng = mx - mn || 1;
  const pts = vals.map((v,i) => {
    const x = (i/(vals.length-1))*w;
    const y = h - ((v-mn)/rng)*h;
    return x.toFixed(1)+","+y.toFixed(1);
  }).join(" ");
  const up = vals[vals.length-1] >= vals[0];
  const col = up ? "var(--ok)" : "var(--danger)";
  return `<svg width="${w}" height="${h}" style="display:block;overflow:visible">
    <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round"/>
  </svg>`;
}

async function refreshSimulation(){
  if(!modEnabled("simulation")) return;
  try{
    const d = await (await fetch("/api/simulation")).json();
    if(d.disabled) return;
    $("simCount").textContent = d.total_coins ? `(${d.total_coins} coin)` : "";
    $("simTotalModal").textContent = fmtIDR(d.total_modal||0);
    const tpl = d.total_pl||0, tpct = d.total_pl_pct||0;
    $("simTotalEquity").textContent = fmtIDR(d.total_equity||0);
    const plEl = $("simTotalPL");
    plEl.textContent = (tpl>=0?"+":"")+fmtIDR(tpl);
    plEl.style.color = tpl>=0 ? "var(--ok)" : "var(--danger)";
    const tr = d.total_realized_pl||0, tu = d.total_unrealized_pl||0;
    const ruEl = $("simRealizedUnreal");
    ruEl.innerHTML = `<span style="color:${tr>=0?"var(--ok)":"var(--danger)"}">${tr>=0?"+":""}${fmtIDR(tr)}</span>`
      + ` <span class="sub">/</span> `
      + `<span style="color:${tu>=0?"var(--ok)":"var(--danger)"}">${tu>=0?"+":""}${fmtIDR(tu)}</span>`;
    const pctEl = $("simTotalPct");
    pctEl.textContent = (tpct>=0?"+":"")+tpct+"%";
    pctEl.style.color = tpct>=0 ? "var(--ok)" : "var(--danger)";

    const coins = d.coins||[];
    $("simBody").innerHTML = coins.length ? coins.map(c=>{
      const up = c.total_pl >= 0, col = up?"var(--ok)":"var(--danger)", sign=up?"+":"";
      const wr = (c.win+c.loss) ? c.win_rate+"%" : "—";
      const uPl = c.unrealized_pl||0;
      const uCell = c.open
        ? (c.mark_price
            ? `<span style="color:${uPl>=0?"var(--ok)":"var(--danger)"}">${uPl>=0?"+":""}${fmtIDR(uPl)}</span>`
            : `<span class="sub" title="Harga live belum tersedia">—</span>`)
        : `<span class="sub">—</span>`;
      return `<tr>
        <td><b>${esc(c.display)}</b></td>
        <td class="sub">${fmtIDR(c.modal_awal)}</td>
        <td>${fmtIDR(c.equity)}</td>
        <td style="color:${col};font-weight:700">${sign}${fmtIDR(c.total_pl)}</td>
        <td style="color:${col};font-weight:700">${sign}${c.total_pl_pct}%</td>
        <td>${uCell}</td>
        <td style="color:var(--ok)">${c.win}</td>
        <td style="color:var(--danger)">${c.loss}</td>
        <td style="color:var(--muted)">${c.open}</td>
        <td>${wr}</td>
        <td>${sparkline(c.daily,72,26)}</td>
      </tr>`;
    }).join("")
    : '<tr><td colspan="10" class="sub" style="padding:14px">Belum ada data simulasi — tunggu alert pertama resolve (TP/SL).</td></tr>';
  }catch(e){ /* diam */ }
}

// Jejak harga (mini sparkline) dari ticks [[ts,price],...] + garis entry.
function pricePath(ticks, entry, w, h){
  if(!ticks || ticks.length<2) return '<span class="sub">—</span>';
  const ys = ticks.map(t=>t[1]).concat([entry]);
  const min=Math.min(...ys), max=Math.max(...ys), rng=(max-min)||1;
  const n=ticks.length;
  const pts = ticks.map((t,i)=>{
    const x=(i/(n-1))*(w-2)+1;
    const y=h-1-((t[1]-min)/rng)*(h-2);
    return x.toFixed(1)+","+y.toFixed(1);
  }).join(" ");
  const ey=h-1-((entry-min)/rng)*(h-2);
  const up = ticks[n-1][1] >= entry;
  const col = up ? "var(--ok)" : "var(--danger)";
  return `<svg width="${w}" height="${h}" style="display:block;overflow:visible">
    <line x1="1" y1="${ey.toFixed(1)}" x2="${w-1}" y2="${ey.toFixed(1)}" stroke="var(--muted)" stroke-width="0.7" stroke-dasharray="2,2"/>
    <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round"/>
  </svg>`;
}

// Grafik historis dual-pane (harga di atas, volume 24j sebagai bar di bawah)
// dipakai panel Daftar FOMO. ticks: [[ts, price, vol_idr], ...]
function histChart(ticks, entry, w, h){
  if(!ticks || ticks.length<2) return '<span class="sub">—</span>';
  const n = ticks.length;
  const priceH = Math.round(h*0.7), volH = h - priceH - 2;
  const prices = ticks.map(t=>t[1]).concat([entry]);
  const pmin = Math.min(...prices), pmax = Math.max(...prices), prng = (pmax-pmin)||1;
  const vols = ticks.map(t=>Number(t[2])||0);
  const vmax = Math.max(...vols, 1);
  const pts = ticks.map((t,i)=>{
    const x = (i/(n-1))*(w-2)+1;
    const y = priceH-1-((t[1]-pmin)/prng)*(priceH-2);
    return x.toFixed(1)+","+y.toFixed(1);
  }).join(" ");
  const ey = priceH-1-((entry-pmin)/prng)*(priceH-2);
  const up = ticks[n-1][1] >= entry;
  const col = up ? "var(--ok)" : "var(--danger)";
  const barW = Math.max(1, (w-2)/n - 1);
  const bars = ticks.map((t,i)=>{
    const x = (i/(n-1))*(w-2)+1;
    const bh = Math.max(0.5, (vols[i]/vmax)*(volH-1));
    return `<rect x="${x.toFixed(1)}" y="${(priceH+2+volH-1-bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="var(--muted)" opacity="0.55"/>`;
  }).join("");
  return `<svg width="${w}" height="${h}" style="display:block;overflow:visible">
    <line x1="1" y1="${ey.toFixed(1)}" x2="${w-1}" y2="${ey.toFixed(1)}" stroke="var(--muted)" stroke-width="0.7" stroke-dasharray="2,2"/>
    <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round"/>
    ${bars}
  </svg>`;
}

// Penjelasan strategi simulasi FOMO, ikut nilai target auto-trade yg live.
function fsimStrategyHint(){
  const el = $("fsimStrategyHint"); if(!el) return;
  if($("fsimStrategy").value === "target"){
    const m = $("atMargin") ? $("atMargin").value : "10";
    el.innerHTML = "Menjalankan <b>aturan Auto-Trade persis</b> dengan uang bohongan: beli tiap pump "
      + "<b>new entry</b> yang belum punya posisi, jual di <b>+" + esc(m) + "%</b> dari harga beli, "
      + "<b>tanpa stop-loss &amp; tanpa batas waktu</b>. Target, basis, dan modalnya dibaca dari setting "
      + "<b>Auto-Trade yang sama</b> — jadi ini benar-benar bayangan bot-nya, bukan strategi lain. "
      + "Jual dihitung sebagai maker (fee 0%). Ambang harga minimum di bawah tidak berlaku di mode ini.";
  } else {
    el.innerHTML = "Strategi lama: trailing stop dari puncak (makin rapat saat cuan besar) + hard SL + "
      + "ceiling TP + time cap. Field di bawah ini yang dipakai. <b>Tidak</b> mencerminkan Auto-Trade.";
  }
}

// ---------------- Auto-trade (UANG SUNGGUHAN) ---------------- //
async function autoTradePost(body, okMsg){
  try{
    const r = await fetch("/api/auto_trade",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(body)});
    const d = await r.json();
    if(d.ok){ toast(okMsg); refreshAutoTrade(); }
    else toast(d.error||"Gagal", true);
  }catch(e){ toast("Gagal", true); }
}
function atSellNow(id, disp){
  if(!confirm("Jual "+disp+" SEKARANG di harga pasar?\n\nOrder jual yang menggantung akan dibatalkan dulu. Ini order sungguhan.")) return;
  autoTradePost({action:"sell_now", id}, "Order jual market dikirim");
}
function atCancelSell(id){
  if(!confirm("Batalkan order jual yang menggantung? Posisi tetap terbuka tanpa target.")) return;
  autoTradePost({action:"cancel_sell", id}, "Order jual dibatalkan");
}
function atPlaceSell(id){ autoTradePost({action:"place_sell", id}, "Order jual dipasang"); }

async function refreshAutoTrade(){
  if(!modEnabled("auto_trade")) return;
  try{
    const d = await (await fetch("/api/auto_trade")).json();
    if(d.disabled) return;
    $("atCount").textContent = d.open_count ? `(${d.open_count} terbuka)` : "";
    const live = d.enabled && !d.dry_run;
    $("atMode").innerHTML = !d.enabled ? "🔴 nonaktif"
      : (d.dry_run ? "🧪 DRY RUN" : "<b style='color:var(--danger)'>💰 LIVE — uang sungguhan</b>");
    $("atMarginHint").textContent = String(d.margin_pct).replace(".",",");

    let banner = "";
    if(!d.configured){
      banner = "⚠️ <b>Kredensial Indodax belum diset</b> — tidak ada order yang bisa dikirim. "
        + "Isi env <code>EWS_INDODAX_KEY</code>/<code>EWS_INDODAX_SECRET</code> atau file kredensial, lalu "
        + "<button class='btn-ghost' onclick=\"autoTradePost({action:'reload_cred'},'Kredensial dimuat ulang')\">Muat ulang kredensial</button>";
    } else if(!d.enabled){
      banner = "Auto-trade nonaktif. Nyalakan di ⚙️ Konfigurasi → Auto-Trade.";
    } else if(d.dry_run){
      banner = "🧪 <b>Dry run</b> — keputusan dihitung &amp; dicatat di sini, tapi <b>tidak ada order dikirim</b> ke Indodax. "
        + "Matikan dry run di ⚙️ Konfigurasi kalau sudah yakin.";
    } else {
      banner = "💰 <b>LIVE</b> — beli " + fmtIDR(d.modal) + " tiap pump new entry di coin yang belum dipegang, "
        + "limit sell di +" + String(d.margin_pct).replace(".",",") + "% (" + esc(d.margin_basis) + "), order beli " + esc(d.order_type) + ".";
    }
    if(d.balance_error) banner += "<br>⚠️ Saldo tidak terbaca: " + esc(d.balance_error);
    (d.orphans||[]).forEach(o=>{
      banner += "<br>🚨 <b>Order beli " + esc(o.display) + " tidak terkonfirmasi</b> (order #"
        + esc(o.order_id) + ", " + fmtIDR(o.modal) + ") — tidak ada order jual yang dipasang untuk itu. "
        + "<b>Periksa manual di Indodax.</b>";
    });
    $("atBanner").innerHTML = banner;
    $("atBanner").style.color = live ? "var(--danger)" : "";

    const setPL=(el,v)=>{ el.textContent=(v>=0?"+":"")+fmtIDR(v); el.style.color=v>=0?"var(--ok)":"var(--danger)"; };
    $("atOpen").textContent = d.open_count;
    $("atModal").textContent = d.modal_open ? fmtIDR(d.modal_open) : "—";
    setPL($("atUnreal"), d.unrealized_net||0);
    setPL($("atReal"), d.realized_net||0);
    $("atWR").textContent = d.closed_count ? d.win_rate+"% ("+d.wins+"W/"+d.losses+"L)" : "—";
    $("atIdr").textContent = (d.idr_balance===null||d.idr_balance===undefined) ? "—" : fmtIDR(d.idr_balance);

    const open = d.open||[];
    $("atOpenBody").innerHTML = open.length ? open.map(p=>{
      const col = p.pnl_net>=0 ? "var(--ok)" : "var(--danger)";
      const sellCell = p.sell_order_id
        ? ("#"+esc(p.sell_order_id)+" <button class='btn-ghost' onclick='atCancelSell("+p.id+")'>batal</button>")
        : (p.sell_error
            ? ("<span style='color:var(--danger)'>"+esc(p.sell_error)+"</span> <button class='btn-ghost' onclick='atPlaceSell("+p.id+")'>coba lagi</button>")
            : "<button class='btn-ghost' onclick='atPlaceSell("+p.id+")'>pasang</button>");
      return `<tr>
        <td><b>${esc(p.display)}</b>${p.dry_run?" <span class='sub'>🧪</span>":""}</td>
        <td>${esc(p.entry)}</td>
        <td class="sub">${Number(p.qty).toFixed(8)}</td>
        <td data-sort="${p.margin_pct}"><b>${esc(p.target)}</b> <span class="sub">+${String(p.margin_pct).replace(".",",")}%</span></td>
        <td>${esc(p.last)}</td>
        <td class="sub">${p.to_target_pct>0?"+":""}${String(p.to_target_pct).replace(".",",")}%</td>
        <td data-sort="${p.pnl_net_pct}" style="color:${col}">${p.pnl_net>=0?"+":""}${fmtIDR(p.pnl_net)} <span class="sub">(${p.pnl_net_pct}%)</span></td>
        <td class="sub">${sellCell}</td>
        <td><button class="btn-ghost" style="color:var(--danger)" onclick='atSellNow(${p.id}, ${JSON.stringify(p.display)})'>Jual pasar</button></td>
      </tr>`;
    }).join("") : `<tr><td colspan="9" class="sub">Belum ada posisi terbuka.</td></tr>`;

    const closed = d.closed||[];
    $("atClosedCount").textContent = closed.length ? `(${d.closed_count})` : "";
    $("atClosedBody").innerHTML = closed.length ? closed.map(p=>{
      const col = p.pnl_net>=0 ? "var(--ok)" : "var(--danger)";
      return `<tr>
        <td><b>${esc(p.display)}</b>${p.dry_run?" <span class='sub'>🧪</span>":""}</td>
        <td>${esc(p.entry)}</td><td>${esc(p.exit)}</td>
        <td class="sub">${esc(p.exit_reason||"—")}</td>
        <td style="color:${col}">${p.pnl_net>=0?"+":""}${fmtIDR(p.pnl_net)}</td>
        <td style="color:${col}">${p.pnl_net_pct}%</td>
        <td class="sub">${fmtTime(p.exit_ts)}</td>
      </tr>`;
    }).join("") : `<tr><td colspan="7" class="sub">Belum ada riwayat.</td></tr>`;
  }catch(e){}
}

async function fomoSimBuy(pair){
  if(!pair){ toast("Isi pair dulu", true); return; }
  try{
    const r = await fetch("/api/fomo_sim",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"buy", pair})});
    const d = await r.json();
    if(d.ok){ toast("🎯 Beli sim "+pair+" — dilacak"); refreshFomoSim(); }
    else toast(d.error||"Gagal beli", true);
  }catch(e){ toast("Gagal beli", true); }
}
async function fomoSimSell(id){
  if(!confirm("Jual posisi ini sekarang?")) return;
  try{
    const r = await fetch("/api/fomo_sim",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"sell", id})});
    const d = await r.json();
    if(d.ok){ toast("Posisi dijual"); refreshFomoSim(); }
    else toast(d.error||"Gagal jual", true);
  }catch(e){ toast("Gagal jual", true); }
}

async function refreshFomoSim(){
  if(!modEnabled("fomo_sim")) return;
  try{
    const d = await (await fetch("/api/fomo_sim")).json();
    if(d.disabled) return;
    $("fsimCount").textContent = d.open_count ? `(${d.open_count} terbuka)` : "";
    $("fsimMeta").textContent = (d.strategy==="target"
        ? `🪞 bayangan Auto-Trade · jual +${d.target_pct}% (${d.target_basis}) · tanpa SL`
        : "trailing stop dari puncak")
      + " · " + (d.auto ? "🤖 Auto-buy ON" : "beli manual")
      + " · " + (d.auto_sell ? "auto-sell ON" : "⚠️ jual manual")
      + " · lacak tiap "+d.interval+"s";
    // Kolom ke-4 berganti arti antar strategi — headernya ikut, kalau tidak
    // "Puncak" akan menampilkan harga target dan diam-diam salah dibaca.
    const th = document.querySelector("#fsimOpenTable thead th:nth-child(4)");
    if(th){
      const arrow = th.querySelector(".sort-arrow");
      th.textContent = d.strategy==="target" ? "Target jual" : "Puncak";
      if(arrow) th.appendChild(arrow);
    }
    const bep = "<br><b>BEP</b> = breakeven: kenaikan harga yang cuma menutup fee + spread. "
      + "Kalau BEP lebih besar dari cuan yang biasa kamu ambil, posisinya rugi secara struktural "
      + "sebelum arahnya benar atau salah.";
    $("fsimHint").innerHTML = (d.strategy==="target"
      ? ("🪞 <b>Bayangan Auto-Trade dengan uang bohongan.</b> Aturannya identik dengan bot uang "
         + "sungguhan: beli tiap pump <b>new entry</b> yang belum punya posisi → jual di <b>+"
         + d.target_pct + "%</b> dari harga beli (" + esc(d.target_basis) + "), <b>tanpa stop-loss "
         + "dan tanpa batas waktu</b>. Target, basis, dan modalnya dibaca dari setting <b>Auto-Trade "
         + "yang sama</b>, jadi angka di sini benar-benar memperkirakan apa yang bot itu lakukan — "
         + "bukan strategi lain. Jual dihitung sebagai <b>maker (fee 0%)</b>, seperti limit sell yang "
         + "menggantung di buku. Nol order sungguhan. Ganti strategi di ⚙️ Konfigurasi.")
      : ("Beli saat pump (manual di sini/tombol di panel FOMO, atau <b>auto</b>) → coin dilacak tiap "
         + d.interval + "s → dijual otomatis dengan <b>trailing stop dari puncak</b> (makin rapat saat "
         + "cuan besar) + hard-SL + ceiling TP. Semua <b>simulasi</b>, tanpa order sungguhan. "
         + "Atur strategi di ⚙️ Konfigurasi.")) + bep;
    $("fsimOpen").textContent = d.open_count;
    const setPL=(el,v)=>{ el.textContent=(v>=0?"+":"")+fmtIDR(v); el.style.color=v>=0?"var(--ok)":"var(--danger)"; };
    // Angka utama = BERSIH. Yang kotor tetap ada, tapi sebagai catatan kaki:
    // yang kotor tidak pernah masuk rekening siapa pun.
    setPL($("fsimUnreal"), d.unrealized_net||0);
    setPL($("fsimReal"), d.realized_net||0);
    $("fsimWR").textContent = d.closed_count
      ? d.win_rate_net+"% ("+d.wins_net+"W/"+d.losses_net+"L)" : "—";
    $("fsimCost").textContent = d.cost_total ? "−"+fmtIDR(d.cost_total) : "—";
    $("fsimCost").style.color = "var(--danger)";
    let hint = d.cost_model || "";
    if(d.closed_count) hint += ` · kotor realized ${d.realized_pl>=0?"+":""}${fmtIDR(d.realized_pl)} (WR ${d.win_rate}%) — selisihnya biaya, bukan arah tebakan`;
    if(d.cost_unknown_count) hint += ` · ⚠️ ${d.cost_unknown_count} posisi tanpa spread terukur (biaya di bawah perkiraan)`;
    $("fsimCostHint").innerHTML = hint;

    const open = d.open||[];
    $("fsimOpenBody").innerHTML = open.length ? open.map(p=>{
      const up=p.pnl_net>=0, col=up?"var(--ok)":"var(--danger)", sign=up?"+":"";
      const gsign=p.pnl_pct>=0?"+":"";
      return `<tr>
        <td><b>${esc(p.display)}</b>${p.fomo_pct?` <span class="sub">🚀+${p.fomo_pct}%</span>`:""}</td>
        <td class="sub">${esc(p.entry)}</td>
        <td>${esc(p.last)}</td>
        ${p.strategy==="target"
          ? `<td class="sub" data-sort="${p.to_target_pct}"><b>${esc(p.target)}</b> <span style="color:var(--muted)">+${p.target_pct}%</span><br><span class="sub">sisa ${p.to_target_pct>0?"+":""}${p.to_target_pct}%</span></td>`
          : `<td class="sub" data-sort="${p.peak_gain_pct}">${esc(p.peak)} <span style="color:var(--ok)">+${p.peak_gain_pct}%</span></td>`}
        <td class="sub" title="${p.cost_known?"spread "+p.spread_pct+"%":"spread tidak terukur"}">${p.breakeven_pct}%${p.cost_known?"":" ⚠️"}</td>
        <td style="color:${col};font-weight:700">${sign}${fmtIDR(p.pnl_net)}</td>
        <td style="color:${col};font-weight:700">${sign}${p.pnl_net_pct}%</td>
        <td class="sub">${gsign}${p.pnl_pct}%</td>
        <td>${pricePath(p.ticks, p.entry_raw, 90, 26)}</td>
        <td><button class="btn-ghost fsim-sell" data-id="${p.id}" style="color:var(--danger);padding:4px 10px">Jual</button></td>
      </tr>`;
    }).join("") : '<tr><td colspan="10" class="sub" style="padding:14px">Belum ada posisi terbuka. Beli saat ada pump 🚀 (panel FOMO) atau manual di atas.</td></tr>';
    $("fsimOpenBody").querySelectorAll(".fsim-sell").forEach(b=>b.onclick=()=>fomoSimSell(b.dataset.id));

    const closed = d.closed||[];
    $("fsimClosedCount").textContent = closed.length ? `(${closed.length})` : "";
    $("fsimClosedBody").innerHTML = closed.length ? closed.map(p=>{
      const up=p.pnl_net>=0, col=up?"var(--ok)":"var(--danger)", sign=up?"+":"";
      const gsign=p.pnl_pct>=0?"+":"";
      return `<tr>
        <td><b>${esc(p.display)}</b></td>
        <td class="sub">${esc(p.entry)}</td>
        <td>${esc(p.exit)}</td>
        <td class="sub">${esc(p.exit_label)}</td>
        <td style="color:${col};font-weight:700">${sign}${fmtIDR(p.pnl_net)}</td>
        <td style="color:${col};font-weight:700">${sign}${p.pnl_net_pct}%</td>
        <td class="sub">${gsign}${p.pnl_pct}%</td>
        <td class="sub">−${fmtIDR(p.cost_idr)}</td>
        <td class="sub">${p.exit_ts?fmtTime(p.exit_ts):"—"}</td>
      </tr>`;
    }).join("") : '<tr><td colspan="9" class="sub" style="padding:14px">Belum ada posisi tertutup.</td></tr>';
  }catch(e){ /* diam */ }
}

async function refreshPaperTrade(){
  if(!modEnabled("paper_trade")) return;
  try{
    const d = await (await fetch("/api/paper_trade")).json();
    if(d.disabled) return;
    const o = d.overall||{};
    $("paperCount").textContent = d.open_count ? `(${d.open_count} berjalan)` : "";
    $("paperMeta").textContent = `${d.days_running} hari · ~${d.per_day}/hari · ${d.cost_model}`;
    $("paperModal").textContent = fmtIDR(d.modal).replace("Rp ","");
    $("paperN").textContent = o.n||0;
    const sgn=(v)=>(v>=0?"+":"")+v+"%";
    const col=(el,v)=>{ el.style.color = v>=0?"var(--ok)":"var(--danger)"; };
    $("paperNetMed").textContent = o.n?sgn(o.net_med):"—"; col($("paperNetMed"), o.net_med||0);
    $("paperGrossMed").textContent = o.n?sgn(o.gross_med):"—"; col($("paperGrossMed"), o.gross_med||0);
    $("paperWR").textContent = o.n?(o.wr_net+"%"):"—";
    $("paperNetIdr").textContent = o.n?((o.net_idr>=0?"+":"")+fmtIDR(o.net_idr)):"—";
    col($("paperNetIdr"), o.net_idr||0);

    // Peringatan ukuran sampel: tanpa ini angka di atas terlihat seolah kesimpulan.
    let warn = [];
    if(!o.n) warn.push("Belum ada trade selesai — biarkan sistem jalan beberapa hari.");
    else if(o.n < 30) warn.push(`⚠️ n=${o.n} masih terlalu kecil untuk disimpulkan (butuh ≥30, idealnya ratusan). Angka di atas boleh dilihat, belum boleh dipercaya.`);
    if(d.cost_unknown_count) warn.push(`${d.cost_unknown_count} trade tanpa spread terukur — biaya sebenarnya lebih tinggi dari yang tampil.`);
    if(d.blocked && d.blocked.n) warn.push(`Yang ditolak filter: n=${d.blocked.n}, bersih median ${sgn(d.blocked.net_med)} vs ${sgn(o.net_med||0)} yang lolos (selisih ${(d.blocked.net_med-(o.net_med||0)).toFixed(2)}pp).`);
    $("paperWarn").innerHTML = warn.join("<br>");

    const grp=(rows,extra)=> (rows&&rows.length) ? rows.map(r=>`<tr>
      <td><b>${esc(r.key)}</b></td><td>${r.n}</td>
      <td style="color:${r.net_med>=0?"var(--ok)":"var(--danger)"};font-weight:700">${sgn(r.net_med)}</td>
      <td class="sub">${r.wr_net}%</td>
      <td class="sub">${extra==="hold"?(r.avg_hold_min+"m"):sgn(r.gross_med)}</td>
    </tr>`).join("") : '<tr><td colspan="5" class="sub" style="padding:10px">—</td></tr>';
    $("paperTierBody").innerHTML   = grp(d.by_tier);
    $("paperSpreadBody").innerHTML = grp(d.by_spread);
    $("paperPumpBody").innerHTML   = grp(d.by_pump);
    $("paperExitBody").innerHTML   = grp(d.by_exit,"hold");

    const rec = d.recent||[];
    $("paperRecentBody").innerHTML = rec.length ? rec.map(t=>{
      const nc = t.pnl_net_pct>=0?"var(--ok)":"var(--danger)";
      return `<tr>
        <td><b>${esc(t.display)}</b></td>
        <td class="sub">${fmtTime(t.entry_ts)}</td>
        <td class="sub">+${t.fomo_pct}%</td>
        <td class="sub">${t.cost_known?(t.spread_pct+"%"):"—"}</td>
        <td class="sub">${t.breakeven_pct}%</td>
        <td class="sub">${t.pnl_pct>=0?"+":""}${t.pnl_pct.toFixed(2)}%</td>
        <td style="color:${nc};font-weight:700">${t.pnl_net_pct>=0?"+":""}${t.pnl_net_pct.toFixed(2)}%</td>
        <td class="sub">${esc(t.exit_reason)}</td>
        <td class="sub">${Math.round(t.hold_sec/60)}m</td>
        <td class="sub">${t.blocked_by?("🚫 "+esc(t.blocked_by)):"lolos"}</td>
      </tr>`;
    }).join("") : '<tr><td colspan="10" class="sub" style="padding:14px">Belum ada trade selesai.</td></tr>';
  }catch(e){ /* diam */ }
}

async function refreshFomoHistory(){
  if(!modEnabled("fomo_history")) return;
  try{
    const d = await (await fetch("/api/fomo_history")).json();
    if(d.disabled) return;
    $("fhistCount").textContent = d.scanning_count ? `(${d.scanning_count} dilacak)` : "";
    $("fhistMeta").textContent = "keep scan " + d.keep_hours + "j";
    $("fhistKeepHint").textContent = d.keep_hours;

    const fmtVol = v => v ? fmtIDR(v) : "—";
    const changeCell = r => {
      const up = r.change_pct >= 0, col = up?"var(--ok)":"var(--danger)", sign = up?"+":"";
      return `<span style="color:${col};font-weight:700">${sign}${r.change_pct}%</span>`;
    };

    // Tombol Take Out bisa disembunyikan lewat ⚙️ Konfigurasi (fomo_takeout_button).
    const showTakeout = d.takeout_button !== false;

    const scanning = d.scanning||[];
    $("fhistScanningBody").innerHTML = scanning.length ? scanning.map(r=>`<tr>
        <td><b>${esc(r.display)}</b>${r.fomo_pct?` <span class="sub">🚀+${r.fomo_pct}%</span>`:""}</td>
        <td class="sub">${esc(r.entry)}</td>
        <td data-sort="${r.low_pct}">${esc(r.low)} <span class="sub">${r.low_pct}%</span></td>
        <td data-sort="${r.high_pct}">${esc(r.high)} <span style="color:var(--ok)">+${r.high_pct}%</span></td>
        <td data-sort="${r.change_pct}">${esc(r.last)} ${changeCell(r)}</td>
        <td class="sub">${fmtVol(r.peak_vol_idr)}</td>
        <td class="sub">${r.remaining_hours}j / ${r.keep_hours}j</td>
        <td>${histChart(r.ticks, r.entry_raw, 150, 40)}</td>
        <td>${showTakeout?`<button class="btn-ghost fhist-takeout" data-id="${r.id}" style="color:var(--danger);padding:4px 10px">Take Out</button>`:'<span class="sub">—</span>'}</td>
      </tr>`).join("") : '<tr><td colspan="9" class="sub" style="padding:14px">Belum ada pump yang sedang dilacak. Muncul otomatis tiap 🚀 terdeteksi.</td></tr>';
    $("fhistScanningBody").querySelectorAll(".fhist-takeout").forEach(b=>b.onclick=()=>fomoHistoryTakeOut(b.dataset.id));

    const done = d.done||[];
    $("fhistDoneCount").textContent = done.length ? `(${done.length})` : "";
    $("fhistDoneBody").innerHTML = done.length ? done.map(r=>`<tr>
        <td><b>${esc(r.display)}</b>${r.fomo_pct?` <span class="sub">🚀+${r.fomo_pct}%</span>`:""}${r.taken_out?' <span class="sub">✋ take out</span>':""}</td>
        <td class="sub">${esc(r.entry)}</td>
        <td data-sort="${r.low_pct}">${esc(r.low)} <span class="sub">${r.low_pct}%</span></td>
        <td data-sort="${r.high_pct}">${esc(r.high)} <span style="color:var(--ok)">+${r.high_pct}%</span></td>
        <td data-sort="${r.change_pct}">${esc(r.last)} ${changeCell(r)}</td>
        <td class="sub">${fmtVol(r.peak_vol_idr)}</td>
        <td class="sub">${r.elapsed_hours}j</td>
        <td>${histChart(r.ticks, r.entry_raw, 150, 40)}</td>
        <td>${r.can_restore?`<button class="btn-ghost fhist-restore" data-id="${r.id}" style="color:var(--ok);padding:4px 10px">↩ Pulihkan</button>`:'<span class="sub">—</span>'}</td>
      </tr>`).join("") : '<tr><td colspan="9" class="sub" style="padding:14px">Belum ada entri Daftar FOMO yang selesai.</td></tr>';
    $("fhistDoneBody").querySelectorAll(".fhist-restore").forEach(b=>b.onclick=()=>fomoHistoryRestore(b.dataset.id));
  }catch(e){ /* diam */ }
}

async function fomoHistoryTakeOut(id){
  if(!confirm("Stop lacak coin ini sekarang (take out dari Daftar FOMO aktif)?")) return;
  try{
    const r = await fetch("/api/fomo_history",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"take_out", id:Number(id)})});
    const d = await r.json();
    if(d.ok){ toast("Ditarik dari Daftar FOMO aktif"); refreshFomoHistory(); }
    else toast(d.error||"Gagal take out", true);
  }catch(e){ toast("Gagal take out", true); }
}

// Batalkan take-out manual: lanjut lacak sampai batas keep semula (bukan diperpanjang).
async function fomoHistoryRestore(id){
  try{
    const r = await fetch("/api/fomo_history",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action:"restore", id:Number(id)})});
    const d = await r.json();
    if(d.ok){ toast("Dipulihkan — lacak lagi sampai batas keep semula"); refreshFomoHistory(); }
    else toast(d.error||"Gagal pulihkan", true);
  }catch(e){ toast("Gagal pulihkan", true); }
}

function stPill(st){
  const map={open:["st-open","OPEN"],tp1:["st-win","TP1 ✓"],tp2:["st-win","TP2 ✓"],
    tp3:["st-win","TP3 ✓"],sl:["st-loss","SL ✗"],expired:["st-exp","EXPIRED"],
    trail_win:["st-win","TRAIL ✓"],trail_loss:["st-loss","TRAIL ✗"]};
  const [c,t]=map[st]||map.open; return `<span class="st-pill ${c}">${t}</span>`;
}

async function refreshHistory(){
  if(!modEnabled("history")) return;
  try{
    const d = await (await fetch("/api/history?limit=100")).json();
    const rows = d.history||[];
    $("histCount").textContent = rows.length ? `(${rows.length})` : "";
    $("histBody").innerHTML = rows.map(r=>{
      const buy = r.action==="BUY";
      const fomo = r.is_fomo ? ' 🚀' : '';
      return `<tr>
        <td>${fmtTime(r.ts)}</td>
        <td>${esc(r.display)}${fomo}</td>
        <td style="color:${buy?'var(--ok)':'var(--danger)'}">${buy?'BUY':'SELL'}</td>
        <td>${r.level}</td><td>${r.score}</td>
        <td>${esc(r.entry)}</td><td>${esc(r.last_price)}</td>
        <td>${stPill(r.status)}</td></tr>`;
    }).join("") || '<tr><td colspan="8" class="sub" style="padding:14px">Belum ada alert tercatat.</td></tr>';
  }catch(e){ /* diam */ }
}

function movRow(r){
  const up = r.change_24h >= 0;
  return `<div class="movrow"><span class="mp">${esc(r.display)}</span>
    <span class="movchg ${up?'up':'down'}">${up?'+':''}${r.change_24h}%</span>
    <span class="mv">${esc(r.last)}</span></div>`;
}
async function refreshMovers(){
  if(!modEnabled("movers")) return;
  try{
    const d = await (await fetch("/api/movers")).json();
    $("gainers").innerHTML = (d.gainers||[]).map(movRow).join("") || '<div class="sub">—</div>';
    $("losers").innerHTML  = (d.losers||[]).map(movRow).join("")  || '<div class="sub">—</div>';
  }catch(e){ /* diam */ }
}

async function checkDepth(){
  const pair = $("depthPair").value.trim().toLowerCase();
  if(!pair){ toast("Isi pair dulu", true); return; }
  $("depthResult").innerHTML = "Memuat…";
  try{
    const d = await (await fetch("/api/depth?pair="+encodeURIComponent(pair))).json();
    if(!d.available){ $("depthResult").innerHTML = "Data order book tidak tersedia untuk <b>"+esc(pair)+"</b>."; return; }
    const tight = d.spread_pct <= 0.3;
    $("depthResult").innerHTML =
      `<b>${esc(d.display)}</b><br>`+
      `Best bid: <b>${esc(d.best_bid_fmt)}</b> · Best ask: <b>${esc(d.best_ask_fmt)}</b><br>`+
      `Spread: <b style="color:${tight?'var(--ok)':'var(--warn)'}">${d.spread_pct}%</b> ${tight?'(likuid)':'(lebar — hati-hati slippage)'}<br>`+
      `Kedalaman 10 lvl — Beli: ${esc(d.bid_depth_fmt)} · Jual: ${esc(d.ask_depth_fmt)}`;
  }catch(e){ $("depthResult").innerHTML = "Gagal ambil order book."; }
}

async function refreshPriceAlerts(){
  if(!modEnabled("price_alerts")) return;
  try{
    const d = await (await fetch("/api/price_alerts")).json();
    const items = d.alerts||[];
    $("paCount").textContent = items.length ? `(${items.length})` : "";
    $("paList").innerHTML = items.map(a=>{
      const op = a.op===">=" ? "≥" : "≤";
      const badge = a.triggered ? '<span class="pa-badge">TERPICU</span>' : '<span class="pa-badge on">AKTIF</span>';
      const re = a.triggered ? `<button class="pa-re" data-id="${a.id}" title="Aktifkan lagi">⟳</button>` : '';
      const note = a.note ? ` · <span class="sub">${esc(a.note)}</span>` : '';
      return `<div class="pa-row ${a.triggered?'fired':''}">
        <b>${esc(a.display)}</b> ${op} ${esc(a.price_fmt)}${note}
        <span style="margin-left:auto"></span>${badge}${re}
        <button class="pa-x" data-id="${a.id}" title="Hapus">✕</button></div>`;
    }).join("") || '<div class="sub">Belum ada alert harga.</div>';
    $("paList").querySelectorAll(".pa-x").forEach(b=>b.onclick=()=>editPA("remove",{id:b.dataset.id}));
    $("paList").querySelectorAll(".pa-re").forEach(b=>b.onclick=()=>editPA("rearm",{id:b.dataset.id}));
  }catch(e){ /* diam */ }
}
async function editPA(action, extra){
  try{
    await fetch("/api/price_alerts",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action, ...extra})});
    refreshPriceAlerts();
  }catch(e){ toast("Gagal ubah alert", true); }
}

async function loadPresetList(){
  try{
    const d = await (await fetch("/api/status")).json();
    const cur = $("presetSel").value;
    $("presetSel").innerHTML = '<option value="">— pilih preset —</option>' +
      (d.presets||[]).map(n=>`<option value="${esc(n)}">${esc(n)}</option>`).join("");
    if(cur) $("presetSel").value = cur;
  }catch(e){ /* diam */ }
}
async function presetAction(action, name){
  try{
    const r = await fetch("/api/presets",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action, name})});
    const d = await r.json();
    if(!d.ok){ toast(d.error||"Gagal", true); return false; }
    return true;
  }catch(e){ toast("Gagal preset", true); return false; }
}

// State pill = toggle ON/OFF
$("statePill").addEventListener("click", async ()=>{
  try{
    const r = await fetch("/api/toggle",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({enabled:!enabledState})});
    const d = await r.json();
    toast("EWS di-" + (d.enabled ? "ON" : "OFF"));
    refreshStatus();
  }catch(e){ toast("Gagal toggle", true); }
});

// Modal konfigurasi (gear)
function openCfg(){ cfgOpen = true; $("overlay").classList.add("show"); }
function closeCfg(){ cfgOpen = false; $("overlay").classList.remove("show"); refreshStatus(); }
$("gearBtn").addEventListener("click", openCfg);
$("cfgClose").addEventListener("click", closeCfg);
$("cfgCancel").addEventListener("click", closeCfg);
$("overlay").addEventListener("click", (e)=>{ if(e.target === $("overlay")) closeCfg(); });
document.addEventListener("keydown", (e)=>{ if(e.key === "Escape" && cfgOpen) closeCfg(); });

// --- Tab konfigurasi -------------------------------------------------------
// Tab terakhir diingat di localStorage: menyetel satu angka lalu membukanya
// lagi untuk mengecek hasilnya adalah pola pemakaian yang normal, dan kembali
// ke tab pertama tiap kali membuat itu terasa seperti kehilangan tempat.
function showTab(name){
  document.querySelectorAll("#cfgNav button").forEach(b=>{
    b.classList.toggle("on", b.dataset.tab === name);
  });
  document.querySelectorAll(".cfg-pane").forEach(p=>{
    p.classList.toggle("on", p.dataset.pane === name);
  });
  $("cfgMain").scrollTop = 0;
  try{ localStorage.setItem("ews_cfg_tab", name); }catch(e){}
}
document.querySelectorAll("#cfgNav button").forEach(b=>{
  b.addEventListener("click", ()=>{
    const s = $("cfgSearch");
    if(s.value){ s.value = ""; cfgSearch(""); }   // pindah tab = keluar dari mode cari
    showTab(b.dataset.tab);
  });
});
(function(){
  let saved = null;
  try{ saved = localStorage.getItem("ews_cfg_tab"); }catch(e){}
  if(saved && document.querySelector('.cfg-pane[data-pane="'+saved+'"]')) showTab(saved);
})();

// --- Pencarian setting -----------------------------------------------------
// Menyaring LINTAS tab: dengan ~60 field, mengingat "ambang volume itu di tab
// mana" jauh lebih sulit daripada mengetik "volume". Saat mencari, seluruh
// pane ditampilkan dan hanya field yang cocok disisakan; mengosongkan kotak
// mengembalikan tampilan tab seperti semula.
// Satuan yang disaring ditandai sekali di muka. Menghitung ulang lewat selector
// per grup sempat membuat grup kosong tetap tampil: sebuah .chk BERSARANG di
// dalam .field yang sudah disembunyikan tetap punya display "" sendiri, jadi
// pengecekan "ada yang terlihat?" selalu benar. Menandai satuannya menghapus
// ambiguitas itu — yang dicek persis himpunan yang disembunyikan.
document.querySelectorAll(
  ".cfg-group .field, .cfg-group > .chk, .cfg-group .mod-grid label"
).forEach(u=> u.dataset.cfgUnit = "1");

function cfgSearch(q){
  q = (q || "").trim().toLowerCase();
  const panes = document.querySelectorAll(".cfg-pane");
  const groups = document.querySelectorAll(".cfg-group");
  const units = document.querySelectorAll("[data-cfg-unit]");
  if(!q){
    units.forEach(u=> u.style.display = "");
    groups.forEach(g=> g.style.display = "");
    document.querySelectorAll(".cfg-lead").forEach(el=> el.style.display = "");
    $("cfgNoHit").style.display = "none";
    const active = document.querySelector("#cfgNav button.on");
    showTab(active ? active.dataset.tab : "umum");
    return;
  }
  let hits = 0;
  panes.forEach(p=> p.classList.add("on"));
  document.querySelectorAll(".cfg-lead").forEach(el=> el.style.display = "none");
  units.forEach(u=>{
    const ok = u.textContent.toLowerCase().includes(q);
    u.style.display = ok ? "" : "none";
    if(ok) hits++;
  });
  groups.forEach(g=>{
    const vis = Array.from(g.querySelectorAll("[data-cfg-unit]"))
      .some(u=> u.style.display !== "none");
    g.style.display = vis ? "" : "none";
  });
  $("cfgNoHit").style.display = hits ? "none" : "";
}
$("cfgSearch").addEventListener("input", (e)=> cfgSearch(e.target.value));

$("cfgSave").addEventListener("click", async ()=>{
  const payload = {
    favorites_interval: parseInt($("favInterval").value,10),
    primary_tf: $("primaryTf").value,
    trend_tf: $("trendTf").value,
    log_lines: parseInt($("logLines").value,10),
    fomo_enabled: $("fomoEnabled").checked,
    fomo_price_pct: parseFloat($("fomoPct").value),
    fomo_volume_mult: parseFloat($("fomoVol").value),
    fomo_slow_window_hours: parseFloat($("fomoSlowHours").value),
    fomo_slow_price_pct: parseFloat($("fomoSlowPct").value),
    fomo_slow_vol_mult: parseFloat($("fomoSlowVol").value),
    fomo_early_enabled: $("fomoEarlyEnabled").checked,
    fomo_early_price_pct: parseFloat($("fomoEarlyPct").value),
    fomo_early_vol_mult: parseFloat($("fomoEarlyVol").value),
    accum_enabled: $("accumEnabled").checked,
    accum_notify: $("accumNotify").checked,
    accum_vol_mult: parseFloat($("accumVol").value),
    accum_max_price_pct: parseFloat($("accumMaxPct").value),
    accum_max_slow_pct: parseFloat($("accumMaxSlowPct").value),
    accum_rsi_max: parseFloat($("accumRsiMax").value),
    prealert_score: parseInt($("prealertScore").value,10),
    prealert_min_delta: parseInt($("prealertMinDelta").value,10),
    fomo_max_spread_pct: parseFloat($("fomoMaxSpread").value),
    fomo_min_depth_idr: parseFloat($("fomoMinDepth").value),
    alert_technical_enabled: $("alertTechnicalEnabled").checked,
    alert_fomo_enabled: $("alertFomoEnabled").checked,
    alert_fomo_early_enabled: $("alertFomoEarlyEnabled").checked,
    alert_prealert_enabled: $("alertPrealertEnabled").checked,
    alert_price_enabled: $("alertPriceEnabled").checked,
    open_time_enabled: $("openTimeEnabled").checked,
    open_time_hour: parseInt($("openTimeHour").value,10),
    open_time_minute: parseInt($("openTimeMinute").value,10),
    open_time_utc_offset_min: parseInt($("openTimeOffset").value,10),
    confirmed_only: $("confirmedOnly").checked,
    min_price_idr: parseFloat($("minPriceIdr").value),
    fomo_sim_auto: $("fsimAuto").checked,
    fomo_sim_auto_sell: $("fsimAutoSell").checked,
    fomo_sim_modal: parseInt($("fsimModal").value,10),
    fomo_sim_interval: parseInt($("fsimInterval").value,10),
    fomo_sim_trail_pct: parseFloat($("fsimTrail").value),
    fomo_sim_hard_sl_pct: parseFloat($("fsimHardSl").value),
    fomo_sim_tp_pct: parseFloat($("fsimTp").value),
    fomo_sim_arm_pct: parseFloat($("fsimArm").value),
    fomo_sim_max_hold_min: parseFloat($("fsimMaxHold").value),
    fomo_sim_strategy: $("fsimStrategy").value,
    fomo_scan_keep_hours: parseFloat($("fhistKeepHours").value),
    fomo_takeout_button: $("fhistTakeoutBtn").checked,
    auto_trade_enabled: $("atEnabled").checked,
    auto_trade_dry_run: $("atDryRun").checked,
    auto_trade_buy: $("atBuy").checked,
    auto_trade_sell: $("atSell").checked,
    auto_trade_margin_pct: parseFloat($("atMargin").value),
    auto_trade_margin_basis: $("atBasis").value,
    auto_trade_modal_idr: parseInt($("atModalCfg").value,10),
    auto_trade_order_type: $("atOrderType").value,
    auto_trade_slip_pct: parseFloat($("atSlip").value),
    auto_trade_max_spread_pct: parseFloat($("atMaxSpread").value),
    auto_trade_min_depth_idr: parseFloat($("atMinDepth").value),
    auto_trade_repeat_buy: $("atRepeatBuy").checked,
    auto_trade_dust_idr: parseFloat($("atDust").value),
    modules: Object.fromEntries(MODULE_KEYS.map(k=>[k, !!($("mod_"+k)||{}).checked])),
    bot_token: $("botToken").value.trim(),
    chat_id: $("chatId").value.trim(),
  };
  if(!$("interval").disabled) payload.interval_scan = parseInt($("interval").value,10);
  // Satu-satunya kombinasi di seluruh dashboard yang bisa membelanjakan uang.
  // Konfirmasi eksplisit, dan hanya saat benar-benar BERPINDAH ke live.
  if(payload.auto_trade_enabled && !payload.auto_trade_dry_run && !liveWasOn){
    const ok = confirm(
      "AUTO-TRADE LIVE — UANG SUNGGUHAN\n\n"
      + "Bot akan mengirim order BELI sungguhan ke Indodax sebesar "
      + (payload.auto_trade_modal_idr||0).toLocaleString("id-ID")
      + " IDR setiap ada pump new entry di coin yang belum kamu pegang, "
      + "lalu memasang limit sell di +" + payload.auto_trade_margin_pct + "%.\n\n"
      + "Tidak ada stop-loss dan tidak ada batas waktu: kalau target tidak tersentuh, "
      + "posisi dibiarkan menggantung sampai kamu jual sendiri.\n\nLanjutkan?");
    if(!ok) return;
  }
  try{
    const r = await fetch("/api/settings",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload)});
    const d = await r.json();
    if(d.ok){
      toast("Konfigurasi disimpan"); closeCfg();
      refreshLogs(); refreshFavorites(); refreshMovers();
      refreshPerformance(); refreshHistory(); refreshPriceAlerts(); refreshFomoSim(); refreshFomoHistory(); refreshPaperTrade(); refreshAutoTrade();
    }
    else toast(d.error||"Gagal simpan", true);
  }catch(e){ toast("Gagal simpan", true); }
});

$("cfgReset").addEventListener("click", async ()=>{
  if(!confirm("Reset field tuning ke default? Bot Token, Chat ID, & status ON/OFF tetap.")) return;
  try{
    const r = await fetch("/api/settings/reset",{method:"POST"});
    const d = await r.json();
    if(!d.ok){ toast(d.error||"Gagal reset", true); return; }
    toast("Konfigurasi direset ke default");
    // Modal tetap terbuka: isi ulang field tuning dari nilai default terbaru.
    const s = await (await fetch("/api/status")).json();
    $("interval").value = s.interval_scan; $("interval").disabled = s.enabled;
    $("favInterval").value = s.favorites_interval;
    $("logLines").value = s.log_lines;
    $("primaryTf").value = s.primary_tf;
    $("trendTf").value = s.trend_tf;
    $("fomoEnabled").checked = !!s.fomo_enabled;
    $("fomoPct").value = s.fomo_price_pct;
    $("fomoVol").value = s.fomo_volume_mult;
    $("fomoSlowHours").value = s.fomo_slow_window_hours;
    $("fomoSlowPct").value = s.fomo_slow_price_pct;
    $("fomoSlowVol").value = s.fomo_slow_vol_mult;
    $("fomoEarlyEnabled").checked = !!s.fomo_early_enabled;
    $("fomoEarlyPct").value = s.fomo_early_price_pct;
    $("fomoEarlyVol").value = s.fomo_early_vol_mult;
    $("accumEnabled").checked = !!s.accum_enabled;
    $("accumNotify").checked = !!s.accum_notify;
    $("accumVol").value = s.accum_vol_mult;
    $("accumMaxPct").value = s.accum_max_price_pct;
    $("accumMaxSlowPct").value = s.accum_max_slow_pct;
    $("accumRsiMax").value = s.accum_rsi_max;
    $("prealertScore").value = s.prealert_score;
    $("prealertMinDelta").value = s.prealert_min_delta;
    $("fomoMaxSpread").value = s.fomo_max_spread_pct;
    $("fomoMinDepth").value = s.fomo_min_depth_idr;
    $("alertTechnicalEnabled").checked = !!s.alert_technical_enabled;
    $("alertFomoEnabled").checked = !!s.alert_fomo_enabled;
    $("alertFomoEarlyEnabled").checked = !!s.alert_fomo_early_enabled;
    $("alertPrealertEnabled").checked = !!s.alert_prealert_enabled;
    $("alertPriceEnabled").checked = !!s.alert_price_enabled;
    $("openTimeEnabled").checked = !!s.open_time_enabled;
    $("openTimeHour").value = s.open_time_hour;
    $("openTimeMinute").value = s.open_time_minute;
    $("openTimeOffset").value = s.open_time_utc_offset_min;
    $("confirmedOnly").checked = !!s.confirmed_only;
    $("minPriceIdr").value = s.min_price_idr;
    $("fsimAuto").checked = !!s.fomo_sim_auto;
    $("fsimAutoSell").checked = !!s.fomo_sim_auto_sell;
    $("fsimModal").value = s.fomo_sim_modal;
    $("fsimInterval").value = s.fomo_sim_interval;
    $("fsimTrail").value = s.fomo_sim_trail_pct;
    $("fsimHardSl").value = s.fomo_sim_hard_sl_pct;
    $("fsimTp").value = s.fomo_sim_tp_pct;
    $("fsimArm").value = s.fomo_sim_arm_pct;
    $("fsimMaxHold").value = s.fomo_sim_max_hold_min;
    $("fhistKeepHours").value = s.fomo_scan_keep_hours;
    $("fhistTakeoutBtn").checked = !!s.fomo_takeout_button;
    MODULE_KEYS.forEach(k=>{ const c=$("mod_"+k); if(c) c.checked = (s.modules||{})[k] !== false; });
    applyModules(s.modules);
    refreshLogs(); refreshFavorites();
  }catch(e){ toast("Gagal reset", true); }
});

$("prioToggle").addEventListener("click", ()=>{
  priority = !priority;
  localStorage.setItem("ews_priority", priority ? "1" : "0");
  applyPrioUI(); renderSignals();
});

$("favAdd").addEventListener("click", ()=>{
  const p = $("favSelect").value;
  if(!p){ toast("Pilih coin dulu", true); return; }
  editFav("add", p);
});

$("depthBtn").addEventListener("click", checkDepth);
$("depthPair").addEventListener("keydown", e=>{ if(e.key==="Enter") checkDepth(); });

// Auto-trade — bersihkan riwayat posisi tertutup
$("fsimStrategy").addEventListener("change", fsimStrategyHint);
if($("atMargin")) $("atMargin").addEventListener("input", fsimStrategyHint);

$("atClear").addEventListener("click", async ()=>{
  if(!confirm("Bersihkan riwayat posisi auto-trade yang sudah tertutup?")) return;
  autoTradePost({action:"clear"}, "Riwayat dibersihkan");
});

// Simulasi FOMO — beli manual, bersihkan riwayat
$("fsimBuy").addEventListener("click", ()=>{ fomoSimBuy($("fsimPair").value.trim().toLowerCase()); $("fsimPair").value=""; });
$("fsimPair").addEventListener("keydown", e=>{ if(e.key==="Enter"){ fomoSimBuy($("fsimPair").value.trim().toLowerCase()); $("fsimPair").value=""; } });
$("fsimClear").addEventListener("click", async ()=>{
  if(!confirm("Bersihkan semua riwayat jual (posisi tertutup)?")) return;
  try{
    await fetch("/api/fomo_sim",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"clear"})});
    refreshFomoSim();
  }catch(e){ toast("Gagal bersihkan", true); }
});

// Paper trading — bersihkan trade yang sudah selesai
$("paperClear").addEventListener("click", async ()=>{
  if(!confirm("Hapus semua paper trade yang sudah selesai? Ini membuang data sampel yang justru sedang dikumpulkan — unduh CSV dulu kalau masih dibutuhkan.")) return;
  try{
    await fetch("/api/paper_trade",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"clear"})});
    refreshPaperTrade();
  }catch(e){ toast("Gagal bersihkan", true); }
});

// Filter sinyal (live)
["sigSearch","sigAction","sigLevel"].forEach(id=> $(id).addEventListener("input", renderSignals));

// Kalkulator posisi (live)
["cModal","cRisk","cEntry","cSL"].forEach(id=> $(id).addEventListener("input", calcPosition));

// Notifikasi browser + suara — restore preferensi & minta izin
if(localStorage.getItem("ews_notif")==="1") $("notifChk").checked = true;
$("notifChk").addEventListener("change", ()=>{
  if($("notifChk").checked){
    localStorage.setItem("ews_notif","1");
    if(window.Notification && Notification.permission==="default") Notification.requestPermission();
    beep();  // unlock audio context lewat interaksi user
  } else localStorage.removeItem("ews_notif");
});

// Alert harga manual — tambah
$("paAdd").addEventListener("click", ()=>{
  const pair=$("paPair").value.trim().toLowerCase();
  const op=$("paOp").value, price=parseFloat($("paPrice").value), note=$("paNote").value.trim();
  if(!pair || !(price>0)){ toast("Isi pair & harga", true); return; }
  editPA("add",{pair, op, price, note});
  $("paPrice").value=""; $("paNote").value="";
});

// Preset threshold
$("presetLoad").addEventListener("click", async ()=>{
  const n=$("presetSel").value; if(!n){ toast("Pilih preset dulu", true); return; }
  if(await presetAction("load", n)){ toast("Preset '"+n+"' dimuat"); refreshStatus(); }
});
$("presetSave").addEventListener("click", async ()=>{
  const n=(prompt("Nama preset:")||"").trim(); if(!n) return;
  if(await presetAction("save", n)){ toast("Preset '"+n+"' disimpan"); loadPresetList(); }
});
$("presetDel").addEventListener("click", async ()=>{
  const n=$("presetSel").value; if(!n){ toast("Pilih preset dulu", true); return; }
  if(!confirm("Hapus preset '"+n+"'?")) return;
  if(await presetAction("delete", n)){ toast("Preset dihapus"); loadPresetList(); }
});

applyPrioUI();
initSortableTables();
refreshStatus(); refreshLogs(); refreshSignals(); refreshFavorites();
refreshPerformance(); refreshSimulation(); refreshHistory(); refreshMovers(); refreshPriceAlerts(); refreshFomoSim(); refreshFomoHistory(); refreshPaperTrade(); refreshAutoTrade(); loadPresetList();
setInterval(refreshStatus, 2000);
setInterval(refreshLogs, 2000);
setInterval(refreshSignals, 3000);
setInterval(refreshFavorites, 5000);
setInterval(refreshPerformance, 8000);
setInterval(refreshSimulation, 15000);
setInterval(refreshHistory, 8000);
setInterval(refreshMovers, 15000);
setInterval(refreshPriceAlerts, 6000);
setInterval(refreshFomoSim, 5000);
setInterval(refreshFomoHistory, 8000);
// Agregat, bukan harga live — 20s sudah lebih dari cukup.
setInterval(refreshPaperTrade, 20000);
// Auto-trade memanggil getInfo lewat backend (dibatasi cache saldo ~10s), jadi
// 10s adalah cadence tercepat yang tidak sekadar menembak API tanpa data baru.
setInterval(refreshAutoTrade, 10000);
</script>
</body>
</html>"""


if __name__ == "__main__":
    host = os.getenv("EWS_WEB_HOST", "127.0.0.1")
    port = int(os.getenv("EWS_WEB_PORT", "8000"))
    log.info("Dashboard EWS di http://%s:%s", host, port)
    app.run(host=host, port=port, threaded=True)
