"""
config.py
=========

Central configuration for the Indodax Early Warning System (EWS).

Nilai default disediakan agar aplikasi bisa langsung berjalan, namun SEMUA
nilai penting dapat di-override lewat environment variable sehingga tidak perlu
mengubah source code (12-factor friendly).

Environment variable yang tersedia:
    EWS_BOT_TOKEN      -> Telegram bot token
    EWS_CHAT_ID        -> Telegram chat id tujuan (WAJIB diisi)
    EWS_INTERVAL_SCAN  -> Interval scan (detik)
    EWS_MAX_WORKERS    -> Jumlah thread paralel untuk scan
    EWS_QUOTE          -> Quote currency yang discan (default: idr)
    EWS_LOG_LEVEL      -> Level logging (DEBUG/INFO/WARNING/ERROR)
    EWS_OUT_DIR        -> Folder induk semua file output (default: out)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List


def _get_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _get_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# Direktori output
# --------------------------------------------------------------------------- #
# SEMUA file yang DIPRODUKSI aplikasi (log, riwayat alert, cache anti-spam,
# state simulasi, summary harian) ditulis di bawah satu folder `out/` supaya
# root repo tetap bersih dan gampang di-backup/hapus.
#
# `settings.json` SENGAJA TIDAK ikut ke sini: itu konfigurasi user (token
# Telegram, chat id, tuning) — bukan output. Menghapus `out/` untuk mereset
# data tidak boleh ikut menghapus kredensial.
#
# Folder dibuat lazily oleh masing-masing penulis (lihat out_migrate.ensure()),
# bukan saat import, supaya import config tetap bebas efek samping.
OUT_DIR: str = os.getenv("EWS_OUT_DIR", "out")
LOG_DIR: str = os.getenv("EWS_LOG_DIR", os.path.join(OUT_DIR, "log"))
ALERT_DIR: str = os.getenv("EWS_ALERT_DIR", os.path.join(OUT_DIR, "alert"))
CACHE_DIR: str = os.getenv("EWS_CACHE_DIR", os.path.join(OUT_DIR, "cache"))
STATE_DIR: str = os.getenv("EWS_STATE_DIR", os.path.join(OUT_DIR, "state"))
DAILY_DIR: str = os.getenv("EWS_DAILY_DIR", os.path.join(OUT_DIR, "daily"))


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
# Token default hanyalah contoh yang diberikan pada spesifikasi. Untuk produksi
# sangat disarankan mengeset environment variable EWS_BOT_TOKEN & EWS_CHAT_ID.
BOT_TOKEN: str = os.getenv(
    "EWS_BOT_TOKEN",
    "8731174460:AAEoKjWZn9CNeo2tKOLjPTDCgN1OL2OwmcU",
)

# CHAT_ID WAJIB diisi (lewat env EWS_CHAT_ID atau ubah default di bawah).
# Cara mendapatkan chat id ada di README.
CHAT_ID: str = os.getenv("EWS_CHAT_ID", "6141806866")


# --------------------------------------------------------------------------- #
# Scanner
# --------------------------------------------------------------------------- #
INTERVAL_SCAN: int = _get_int("EWS_INTERVAL_SCAN", 60)          # detik
MAX_WORKERS: int = _get_int("EWS_MAX_WORKERS", 4)               # thread paralel
QUOTE_CURRENCY: str = os.getenv("EWS_QUOTE", "idr").lower()     # scan pair *idr

# Coin favorit discan pada cadence terpisah yang lebih sering dari scan penuh.
FAVORITES_INTERVAL: int = _get_int("EWS_FAVORITES_INTERVAL", 30)  # detik
DEFAULT_FAVORITES: List[str] = ["br_idr", "ondo_idr", "near_idr", "nxa_idr", "xrp_idr"]

# Batasi jumlah candle yang diambil per timeframe.
CANDLE_LOOKBACK: int = _get_int("EWS_CANDLE_LOOKBACK", 320)

# Ambang likuiditas "layak DITRADINGKAN": dipakai gate alert & tier inti scan.
# BUKAN lagi batas universe scan — lihat SCAN_MIN_VOLUME_IDR di bawah.
MIN_QUOTE_VOLUME_24H: float = _get_float("EWS_MIN_VOLUME_IDR", 500_000_000.0)

# --- Universe scan vs universe tradable ------------------------------------ #
# Dulu satu angka (MIN_QUOTE_VOLUME_24H) merangkap dua peran yang berbeda:
# "layak ditradingkan" DAN "layak diawasi". Efeknya terukur di log sendiri —
# 35 dari 503 pair yang discan, dan 6 dari 14 pump terakhir terjadi di coin
# yang volumenya masih di bawah ambang SEBELUM pump (CTSI 36 jt, ACE 17 jt,
# PRCL 13 jt). Coin itu baru terlihat setelah pump-nya sendiri menaikkan
# volume, jadi tidak mungkin dialert lebih awal.
#
# Sekarang dipisah: ambang di bawah menentukan siapa yang DIAWASI (jauh lebih
# longgar), sementara MIN_QUOTE_VOLUME_24H tetap menjadi ambang tier inti dan
# gate likuiditas saat alert hendak dikirim. Menonton tidak berbiaya risiko;
# menradingkan iya.
#
# 2026-08-10: diperketat balik ke 500jt (disamakan dengan MIN_QUOTE_VOLUME_24H)
# atas permintaan user — sejak dilonggarkan ke 50jt pada 7 Ags, universe scan
# melebar ~40 -> 124/505 pair dan coin super-tipis (mis. NFP/IDR vol 361jt,
# C98/IDR vol 100jt) mulai membunyikan is_fomo dari lonjakan rasio volume
# terhadap SMA-nya sendiri yang juga kecil, bukan pump bervolume nyata —
# balik ke kondisi 2-3 Ags saat pump jarang tapi selalu di coin yang sudah
# likuid. Trade-off yang disengaja: blind spot pump di coin yang BARU
# menembus 500jt saat pump-nya sendiri (CTSI/ACE/PRCL, lihat catatan di atas)
# terbuka lagi. Naikkan EWS_SCAN_MIN_VOLUME_IDR bila ingin melonggarkan lagi.
SCAN_MIN_VOLUME_IDR: float = _get_float("EWS_SCAN_MIN_VOLUME_IDR", 500_000_000.0)

# Universe yang lebih luas tidak muat discan seluruhnya tiap siklus (±0,8 detik
# per pair). Pembagiannya:
#   - tier INTI  (vol >= MIN_QUOTE_VOLUME_24H) : discan TIAP siklus.
#   - promosi radar                            : ikut siklus ini juga.
#   - tier LUAS  (sisanya)                     : bergilir, N pair per siklus.
# Radar-lah jalur cepat untuk tier luas; giliran di bawah cuma jaring pengaman
# supaya tiap pair tetap kena indikator penuh secara berkala.
SCAN_EXTENDED_SLICE: int = _get_int("EWS_SCAN_EXTENDED_SLICE", 16)

# Daftar pair di-refresh sesering ini. Dulu 1800 detik hard-coded: coin yang
# volumenya baru menembus ambang harus menunggu sampai 30 menit sebelum boleh
# discan sama sekali — telat tambahan di atas telat yang sudah ada.
PAIR_REFRESH_SECONDS: int = _get_int("EWS_PAIR_REFRESH", 300)

# Skip pair yang harga terakhirnya (dalam IDR) di bawah angka ini — micro-price
# coin (mis. harga Rp 0,0001x) rentan noise persentase & sering ilikuid.
# 0 = nonaktif (tidak ada filter harga minimum).
MIN_COIN_PRICE_IDR: float = _get_float("EWS_MIN_PRICE_IDR", 0.0)


# --------------------------------------------------------------------------- #
# Endpoint Indodax (publik, tanpa API key)
# --------------------------------------------------------------------------- #
TICKERS_URL: str = "https://indodax.com/api/tickers"
# Ringkasan pasar: harga terakhir + prices_24h/prices_7d untuk hitung %change.
SUMMARIES_URL: str = "https://indodax.com/api/summaries"
HISTORY_URL: str = "https://indodax.com/tradingview/history_v2"
# Endpoint lama (UDF format) dipakai sebagai fallback bila history_v2 gagal.
HISTORY_URL_FALLBACK: str = "https://indodax.com/tradingview/history"

HTTP_TIMEOUT: float = _get_float("EWS_HTTP_TIMEOUT", 15.0)
HTTP_RETRIES: int = _get_int("EWS_HTTP_RETRIES", 2)
HTTP_BACKOFF: float = _get_float("EWS_HTTP_BACKOFF", 0.8)
# Batas atas tidur backoff antar-retry (detik). Mencegah retry menunggu lama.
HTTP_BACKOFF_MAX: float = _get_float("EWS_HTTP_BACKOFF_MAX", 8.0)
# Jarak minimum antar-request HTTP (detik), berlaku GLOBAL lintas semua worker.
# Ini "rem" utama agar burst scan tidak memicu rate-limit Cloudflare Indodax.
# 0.2s -> ~5 request/detik. Naikkan bila masih kena 429, turunkan bila terlalu lambat.
HTTP_MIN_INTERVAL: float = _get_float("EWS_HTTP_MIN_INTERVAL", 0.2)


# --------------------------------------------------------------------------- #
# Timeframe
# --------------------------------------------------------------------------- #
# key -> resolution Indodax (menit; "60" == 1 jam)
TIMEFRAMES: Dict[str, str] = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "1h": "60",
}

# Timeframe utama untuk pengambilan keputusan (bisa diubah runtime via dashboard).
PRIMARY_TF: str = os.getenv("EWS_PRIMARY_TF", "5m")
# Timeframe konfirmasi tren besar (bisa diubah runtime via dashboard).
TREND_TF: str = os.getenv("EWS_TREND_TF", "1h")


# --------------------------------------------------------------------------- #
# Parameter indikator
# --------------------------------------------------------------------------- #
EMA_FAST: int = 20
EMA_MID: int = 50
EMA_SLOW: int = 200
RSI_PERIOD: int = 14
MACD_FAST: int = 12
MACD_SLOW: int = 26
MACD_SIGNAL: int = 9
BB_PERIOD: int = 20
BB_STD: float = 2.0
ATR_PERIOD: int = 14
ADX_PERIOD: int = 14
VOL_SMA_PERIOD: int = 20
STOCH_RSI_PERIOD: int = 14
STOCH_K: int = 3
STOCH_D: int = 3


# --------------------------------------------------------------------------- #
# Scoring & level
# --------------------------------------------------------------------------- #
LEVEL1_SCORE: int = 85     # URGENT
LEVEL2_SCORE: int = 95     # EXTREME
# Ambang "watchlist": kandidat yang cukup layak ditampilkan di dashboard
# (level 0) walau belum tembus ambang alert / belum lolos semua gate. Tidak
# pernah dikirim ke Telegram — murni untuk pantauan visual.
WATCH_SCORE: int = 65

# Threshold umum
ADX_TREND_MIN: float = 25.0        # ADX > 25 dianggap trending
ADX_STRONG: float = 30.0
VOLUME_SPIKE_RATIO: float = 2.0    # volume > 200% dari SMA20
RSI_OVERSOLD: float = 32.0
RSI_OVERBOUGHT: float = 68.0
MIN_RISK_REWARD: float = 2.0       # RR minimal 1:2

# Multiplier ATR untuk Stop Loss & Take Profit
SL_ATR_MULT: float = 1.5
TP1_ATR_MULT: float = 2.0
TP2_ATR_MULT: float = 3.5
TP3_ATR_MULT: float = 5.0


# --------------------------------------------------------------------------- #
# Anti-spam
# --------------------------------------------------------------------------- #
CACHE_FILE: str = os.getenv("EWS_CACHE_FILE", os.path.join(CACHE_DIR, "cache_alerts.json"))
# Jangan kirim arah yang sama untuk pair yang sama sebelum X detik berlalu,
# kecuali arah berubah (BUY -> SELL / sebaliknya).
ALERT_COOLDOWN_SECONDS: int = _get_int("EWS_COOLDOWN", 30 * 60)  # 30 menit


# --------------------------------------------------------------------------- #
# FOMO / Pump detector
# --------------------------------------------------------------------------- #
# Deteksi coin yang SEDANG meledak (lonjakan harga + volume mendadak) — beda
# dari scoring teknikal (yang mencari setup SEBELUM gerak). FOMO menangkap yang
# sudah gerak NAIK sekarang. Nebeng candle yang sudah di-fetch analyze_pair
# (tanpa request tambahan). Arah: pump (naik) saja. Ambang bisa diubah via UI.
FOMO_ENABLED: bool = os.getenv("EWS_FOMO_ENABLED", "1") == "1"
# Timeframe & jendela pengukuran % perubahan harga. 5m x 3 bar = ~15 menit.
FOMO_TF: str = os.getenv("EWS_FOMO_TF", "5m")
FOMO_WINDOW_BARS: int = _get_int("EWS_FOMO_WINDOW_BARS", 3)
# Ambang default (standar): harga +6% dalam jendela, volume >= 3x SMA.
FOMO_PRICE_PCT: float = _get_float("EWS_FOMO_PRICE_PCT", 6.0)
FOMO_VOLUME_MULT: float = _get_float("EWS_FOMO_VOLUME_MULT", 3.0)
# Jangan picu bila RSI sudah parabolik (kemungkinan puncak) di atas ambang ini.
FOMO_RSI_MAX: float = _get_float("EWS_FOMO_RSI_MAX", 90.0)

# Jendela cepat di atas hanya menangkap lonjakan dalam SATU jendela pendek
# (~15 menit). Kenaikan BERTAHAP selama berjam-jam (mis. +77% dalam sehari
# tanpa satu pun bar 15-menit melewati ambang) tidak pernah memicu sampai
# akhirnya ada ledakan singkat di dekat puncak — telat. Jendela kedua ini
# membandingkan harga terhadap N jam lalu dengan ambang kumulatif lebih
# tinggi & syarat volume lebih longgar (naik berkelanjutan, bukan satu
# lonjakan) supaya pump bertahap tetap terdeteksi lebih awal. Ambang bisa
# diubah via UI (lihat settings_store.py).
FOMO_SLOW_WINDOW_HOURS: float = _get_float("EWS_FOMO_SLOW_WINDOW_HOURS", 1.0)
FOMO_SLOW_PRICE_PCT: float = _get_float("EWS_FOMO_SLOW_PRICE_PCT", 7.0)
FOMO_SLOW_VOL_MULT: float = _get_float("EWS_FOMO_SLOW_VOL_MULT", 1.5)

# Anti-spam FOMO terpisah dari alert teknikal (cooldown lebih pendek: pump
# bersifat time-sensitive). File & cooldown sendiri.
FOMO_CACHE_FILE: str = os.getenv("EWS_FOMO_CACHE_FILE", os.path.join(CACHE_DIR, "cache_fomo.json"))
FOMO_COOLDOWN_SECONDS: int = _get_int("EWS_FOMO_COOLDOWN", 15 * 60)  # 15 menit

# --- Tingkat EARLY: peringatan pump lebih dini ----------------------------- #
# Ambang FOMO di atas (+6%/15 menit) menurut definisinya baru berbunyi setelah
# 6% terjadi — terukur, median pump sudah naik 7,3% saat alertnya keluar.
# Tingkat ini berbunyi di separuh jalan. Karena FOMO_AS_SELL_SIGNAL membuat
# pesannya berupa PERINGATAN "jangan dikejar", peringatan yang lebih awal
# justru lebih berguna, bukan lebih berisiko: makin dini pembaca tahu, makin
# kecil kerugian mengejarnya.
#
# ⚠️ EARLY SENGAJA TIDAK MENYALAKAN `Signal.is_fomo`. Flag itu memicu
# `auto_trade` (UANG SUNGGUHAN), `fomo_history.start_scan()`, auto-buy
# `fomo_sim`, `paper_trade`, dan `FOMO_BLOCK_BUY` — dan `backtest.py`
# mereplikasi ambang "full"-nya untuk mendefinisikan entry set tiap ablation.
# Menyalakan is_fomo di +3% akan diam-diam mengubah semuanya sekaligus:
# bot membeli pump setengah matang, dan tiap angka historis bergeser tanpa
# satu baris pun berubah di modul-modul itu. EARLY murni kanal peringatan;
# `is_fomo_early` yang menyala, dan hanya `format_fomo_alert` yang membacanya.
FOMO_EARLY_ENABLED: bool = os.getenv("EWS_FOMO_EARLY", "1") == "1"
FOMO_EARLY_PRICE_PCT: float = _get_float("EWS_FOMO_EARLY_PRICE_PCT", 3.0)
FOMO_EARLY_VOLUME_MULT: float = _get_float("EWS_FOMO_EARLY_VOL_MULT", 2.0)
FOMO_EARLY_CACHE_FILE: str = os.getenv(
    "EWS_FOMO_EARLY_CACHE_FILE", os.path.join(CACHE_DIR, "cache_fomo_early.json")
)
FOMO_EARLY_COOLDOWN_SECONDS: int = _get_int("EWS_FOMO_EARLY_COOLDOWN", 20 * 60)

# --- Deteksi AKUMULASI (pra-pump) ------------------------------------------ #
# Satu-satunya detektor di sistem ini yang berbunyi SEBELUM harga bergerak:
# volume masuk deras sementara harga masih diam. Semua detektor lain (skoring
# teknikal maupun FOMO) mensyaratkan gerak harga yang sudah terjadi, sehingga
# tidak satu pun bisa, secara prinsip, memperingatkan lebih awal dari ini.
#
# Syarat "harga masih diam" diuji di DUA jendela. Tanpa jendela lambat, dataran
# datar di PUNCAK sebuah pump lolos sebagai "akumulasi" — volume masih tinggi,
# harga berhenti naik — yang justru kebalikan dari maksudnya.
#
# DETEKSI dan PENGIRIMAN digerbangi terpisah. `ACCUM_NOTIFY` default MATI:
# karena kanal ini menebak sebelum harga bergerak, "volume masuk + harga diam"
# terpenuhi terus-menerus di ~500 pair tanpa berujung pump, jadi sebagai alert
# Telegram ia lebih banyak berisik daripada isi. Deteksinya sendiri tetap
# menyala — hasilnya tampil di dashboard dan tercatat di app.log, sehingga
# pertanyaan "apakah akumulasi benar-benar mendahului pump?" masih bisa
# dijawab dengan data, bukan dengan mematikan pengamatannya.
ACCUM_ENABLED: bool = os.getenv("EWS_ACCUM_ENABLED", "1") == "1"
ACCUM_NOTIFY: bool = os.getenv("EWS_ACCUM_NOTIFY", "0") == "1"    # kirim ke Telegram?
ACCUM_VOL_MULT: float = _get_float("EWS_ACCUM_VOL_MULT", 2.0)     # volume >= Nx SMA
ACCUM_MAX_PRICE_PCT: float = _get_float("EWS_ACCUM_MAX_PRICE_PCT", 2.0)   # jendela cepat
ACCUM_MAX_SLOW_PCT: float = _get_float("EWS_ACCUM_MAX_SLOW_PCT", 5.0)     # jendela lambat
ACCUM_RSI_MAX: float = _get_float("EWS_ACCUM_RSI_MAX", 70.0)      # sudah panas = bukan akumulasi
ACCUM_CACHE_FILE: str = os.getenv(
    "EWS_ACCUM_CACHE_FILE", os.path.join(CACHE_DIR, "cache_accum.json")
)
ACCUM_COOLDOWN_SECONDS: int = _get_int("EWS_ACCUM_COOLDOWN", 45 * 60)

# --- Pra-alert: watchlist yang skornya MENANJAK ---------------------------- #
# Terukur dari log: 2.366 slot watchlist (level 0) berbanding 23 slot level >= 1
# dalam 1.584 scan. Artinya 99% deteksi awal berhenti di dashboard dan tidak
# pernah sampai ke Telegram — sinyal dininya ADA, cuma tidak dikirim.
#
# Mengirim semuanya jelas mustahil (banjir). Yang dikirim hanya kandidat yang
# skornya NAIK beberapa scan berturut-turut: arah perubahan skor membedakan
# setup yang sedang matang dari yang sekadar menggantung di angka yang sama
# berjam-jam. Ini peringatan dini, BUKAN ajakan masuk — gate-nya tidak lolos,
# dan pesannya menyebut gate mana yang belum lolos.
PREALERT_ENABLED: bool = os.getenv("EWS_PREALERT_ENABLED", "1") == "1"
PREALERT_SCORE: int = _get_int("EWS_PREALERT_SCORE", 75)      # ambang minimum
PREALERT_RISE_SCANS: int = _get_int("EWS_PREALERT_RISE_SCANS", 2)  # naik N scan berturut
PREALERT_MIN_DELTA: int = _get_int("EWS_PREALERT_MIN_DELTA", 3)    # total kenaikan skor
PREALERT_CACHE_FILE: str = os.getenv(
    "EWS_PREALERT_CACHE_FILE", os.path.join(CACHE_DIR, "cache_prealert.json")
)
PREALERT_COOLDOWN_SECONDS: int = _get_int("EWS_PREALERT_COOLDOWN", 45 * 60)

# --- Radar pasar (radar.py) ------------------------------------------------ #
# Pra-saring 505 pair dari `summaries` yang sudah di-fetch. Nol request
# tambahan. Ambangnya dinyatakan sebagai LAJU (per menit) supaya tidak berubah
# arti saat jeda antar-snapshot bergeser. Radar hanya MEMPROMOSIKAN pair ke
# scan penuh — ia tidak pernah mengirim alert (lihat docstring radar.py).
RADAR_ENABLED: bool = os.getenv("EWS_RADAR_ENABLED", "1") == "1"
RADAR_MIN_GAP_SECONDS: float = _get_float("EWS_RADAR_MIN_GAP", 20.0)
RADAR_MIN_VOL_IDR: float = _get_float("EWS_RADAR_MIN_VOL_IDR", 10_000_000.0)
RADAR_PRICE_PCT_PER_MIN: float = _get_float("EWS_RADAR_PRICE_PCT", 1.0)
RADAR_VOL_SURGE_IDR: float = _get_float("EWS_RADAR_VOL_SURGE_IDR", 75_000_000.0)
RADAR_ACCUM_VOL_IDR: float = _get_float("EWS_RADAR_ACCUM_VOL_IDR", 50_000_000.0)
RADAR_ACCUM_PRICE_PCT: float = _get_float("EWS_RADAR_ACCUM_PRICE_PCT", 1.0)
RADAR_MAX_PROMOTE: int = _get_int("EWS_RADAR_MAX_PROMOTE", 12)

# --- Arah sinyal FOMO: JUAL/HINDARI, bukan BELI ---------------------------- #
# Diukur atas 4.170 event pump (148 pair, 60 hari, ~2,5 juta bar 5m). Imbal
# hasil rata-rata SETELAH pump terdeteksi, dibanding bar acak pada periode &
# pair yang sama (selisih ini membatalkan efek rezim pasar):
#
#     horizon   setelah pump   bar acak   selisih
#     1 jam        -3,81%        +0,22%    -4,03pp
#     4 jam        -4,57%        +0,45%    -5,02pp
#     24 jam       -6,28%        +0,33%    -6,61pp   (68,6% berakhir negatif)
#
# Bertahan di kelima sub-periode termasuk saat pasar NAIK (+1,4%), jadi ini
# bukan artefak bear market. Uji banding: entry acak justru MENGALAHKAN entry
# saat FOMO sebesar 1,85pp per trade — sinyalnya bukan cuma tak berguna,
# arahnya terbalik. Karena itu FOMO dipakai sebagai peringatan, bukan pemicu beli.
FOMO_AS_SELL_SIGNAL: bool = os.getenv("EWS_FOMO_AS_SELL", "1") == "1"
# Tolak alert BUY teknikal selama pump aktif pada pair yang sama (anti-kejar).
FOMO_BLOCK_BUY: bool = os.getenv("EWS_FOMO_BLOCK_BUY", "1") == "1"

# Tier likuiditas -> seberapa besar efek yang benar-benar bisa ditangkap.
# Efek terukur JAUH lebih besar di koin tipis (-5,17pp) dibanding koin likuid
# (-2,11pp), yang berarti sebagian besar selisih di koin tipis adalah
# mikrostruktur (pump mencetak di ask lalu "turun" balik ke mid) — bukan
# pergerakan yang bisa dieksekusi. Ambang diambil dari volume 24 jam nyata:
# ~Rp 1 M = peringkat 20 besar, ~Rp 200 jt = peringkat 60 besar.
FOMO_VOL_TIER_HIGH: float = _get_float("EWS_FOMO_VOL_TIER_HIGH", 1_000_000_000.0)
FOMO_VOL_TIER_MID: float = _get_float("EWS_FOMO_VOL_TIER_MID", 200_000_000.0)

# Profil terukur per tier: (imbal hasil FOMO %, imbal hasil bar acak %) pada
# 1 jam / 4 jam / 24 jam, plus % event yang berakhir negatif di 24 jam.
# Angka gabungan menyesatkan bila ditempel ke tier tertentu, jadi disimpan
# terpisah. Catatan penting yang terbaca dari tabel ini:
#   * TINGGI: efeknya HABIS di 24 jam (+0,23pp) — dip-nya pulih. Sinyal jual
#     hanya berlaku horizon pendek (1-4 jam), bukan "jual lalu lupakan".
#   * Semua tier: ~67-71% event berakhir negatif di 24 jam meski rata-rata tier
#     TINGGI positif -> median turun dengan ekor kanan gemuk (sesekali pump itu
#     memang awal rally sungguhan). Karena itu ini saran, bukan perintah.
FOMO_TIER_PROFILE: Dict[str, dict] = {
    "TINGGI": {"h1": (-2.20, -0.14), "h4": (-1.69, +0.14), "h24": (+0.39, +0.16),
               "neg24": 70.9, "n": 223},
    "SEDANG": {"h1": (-1.87, +0.13), "h4": (-2.22, +0.49), "h24": (-3.97, +0.99),
               "neg24": 66.7, "n": 1203},
    "RENDAH": {"h1": (-4.76, +0.28), "h4": (-5.79, +0.29), "h24": (-7.80, -0.18),
               "neg24": 69.2, "n": 2744},
}


# --------------------------------------------------------------------------- #
# Simulasi P&L FOMO (buy saat pump → lacak 10 detik → jual otomatis maks. cuan)
# --------------------------------------------------------------------------- #
# Saat sebuah coin terdeteksi FOMO/pump dan kita "beli" (manual dari dashboard
# atau otomatis), posisi simulasi dibuka pada harga saat itu. Coin tsb lalu
# dilacak pada cadence CEPAT (default 10 detik) sampai strategi exit memutuskan
# jual. Semua uang simulasi — tidak menyentuh API order Indodax.
FOMO_SIM_INTERVAL: int = _get_int("EWS_FOMO_SIM_INTERVAL", 10)       # detik (lacak posisi)
FOMO_SIM_AUTO_BUY: bool = os.getenv("EWS_FOMO_SIM_AUTO", "0") == "1"  # buka posisi otomatis tiap FOMO
# Jual otomatis saat strategi exit memicu. OFF = posisi HANYA ditutup manual dari
# dashboard (`Jual sekarang`) — harga/puncak tetap dilacak, exit cuma tidak dieksekusi.
FOMO_SIM_AUTO_SELL: bool = os.getenv("EWS_FOMO_SIM_AUTO_SELL", "1") == "1"
FOMO_SIM_MODAL: int = _get_int("EWS_FOMO_SIM_MODAL", 1_000_000)      # modal per posisi (IDR)
FOMO_SIM_FILE: str = os.getenv("EWS_FOMO_SIM_FILE", os.path.join(STATE_DIR, "fomo_sim.json"))
FOMO_SIM_MAX: int = _get_int("EWS_FOMO_SIM_MAX", 200)               # simpan N posisi terakhir
FOMO_SIM_MAX_TICKS: int = _get_int("EWS_FOMO_SIM_TICKS", 90)        # titik harga tersimpan/posisi
# --- Strategi exit (kapan jual biar cuan maksimal) ---
# Trailing stop dari PUNCAK: ikut naik selama pump, jual saat harga jatuh sekian
# persen dari harga tertinggi sejak beli. Semakin besar cuan puncak, trailing
# makin RAPAT (kunci profit — reversal FOMO biasanya kasar). Lihat fomo_sim.py.
FOMO_SIM_TRAIL_PCT: float = _get_float("EWS_FOMO_SIM_TRAIL", 6.0)   # jarak trailing dasar (%)
FOMO_SIM_ARM_PCT: float = _get_float("EWS_FOMO_SIM_ARM", 2.0)       # trailing aktif setelah cuan puncak ≥ ini
FOMO_SIM_HARD_SL_PCT: float = _get_float("EWS_FOMO_SIM_HARD_SL", 5.0)  # cut rugi bila turun ≥ ini dari entry
FOMO_SIM_TP_PCT: float = _get_float("EWS_FOMO_SIM_TP", 30.0)        # kunci cuan besar bila naik ≥ ini (0=off)
FOMO_SIM_MAX_HOLD_MIN: float = _get_float("EWS_FOMO_SIM_MAX_HOLD_MIN", 30.0)  # jual paksa setelah N menit (0=off)
# Harga minimum per unit coin agar posisi FOMO-sim dibuka (harga receh/sub-100 IDR
# rawan noise persentase & presisi qty). 0 = nonaktifkan filter ini.
FOMO_SIM_MIN_PRICE: float = _get_float("EWS_FOMO_SIM_MIN_PRICE", 100.0)
# --- Strategi exit yang dipakai simulator ---
#   "target"   : BAYANGAN dari auto_trade.py — beli pump new entry, jual di
#                harga beli +margin%, tanpa SL & tanpa batas waktu. Target &
#                basisnya dibaca dari setting `auto_trade_*` YANG SAMA, jadi
#                mengubah tuning bot live otomatis mengubah simulasinya juga.
#                Inilah cara menguji strategi uang sungguhan tanpa uang.
#   "trailing" : strategi lama (trailing stop dari puncak + hard SL + ceiling
#                TP + time cap). Tetap ada karena `eval_exit()` dipakai
#                performance.py, paper_trade.py, backtest.py & run_ablation.py.
# Ganti mode ini TIDAK mengubah `eval_exit()` — dispatch-nya cuma di `tick()`,
# jadi win-rate, paper trade, dan hasil ablation tidak ikut bergeser.
FOMO_SIM_STRATEGY: str = os.getenv("EWS_FOMO_SIM_STRATEGY", "target").lower()


# --------------------------------------------------------------------------- #
# Riwayat pump (fomo_history.py) — grafik historis SETIAP pump terdeteksi
# --------------------------------------------------------------------------- #
# Berbeda dari simulasi P&L (fomo_sim.py, cuma melacak posisi yang "dibeli"),
# modul ini merekam harga+volume tiap pair yang terdeteksi FOMO — dibeli atau
# TIDAK — selama `FOMO_SCAN_KEEP_HOURS` jam, untuk grafik & analisa "apa yang
# terjadi setelah pump" (entry, low, high, peak volume, dst).
FOMO_SCAN_KEEP_HOURS: float = _get_float("EWS_FOMO_SCAN_KEEP_HOURS", 6.0)  # lama lacak tiap event pump (jam)
FOMO_SCAN_FILE: str = os.getenv("EWS_FOMO_SCAN_FILE", os.path.join(STATE_DIR, "fomo_scan_history.json"))
FOMO_SCAN_MAX: int = _get_int("EWS_FOMO_SCAN_MAX", 200)             # simpan N event pump terakhir
FOMO_SCAN_MAX_TICKS: int = _get_int("EWS_FOMO_SCAN_TICKS", 300)     # titik harga+volume tersimpan/event
# Tampilkan tombol "Take Out" (stop lacak satu pump lebih awal) di panel Daftar
# FOMO. Default ON. Mematikannya hanya menyembunyikan tombol di dashboard —
# pelacakan tetap berjalan normal dan command Telegram /fomotakeout tetap ada.
FOMO_SCAN_TAKEOUT_BTN: bool = os.getenv("EWS_FOMO_TAKEOUT_BTN", "1") == "1"


# --------------------------------------------------------------------------- #
# Summary harian per coin (daily_summary.py)
# --------------------------------------------------------------------------- #
# Rekap harian tiap coin + riwayat tick PER JAM, satu file per coin di
# `out/daily/<SYMBOL>.jsonl` (satu baris = satu hari yang sudah SELESAI).
#
# Sumber datanya candle 1 jam dari `history_v2` — yang MEMANG sudah di-fetch
# tiap scan sebagai TREND_TF, jadi nol request tambahan. Konsekuensi penting:
# seri ini **backfillable**. Kalau app mati 3 hari, scan berikutnya mengisi
# lubangnya sendiri secara deterministik (CANDLE_LOOKBACK=320 bar 1 jam ≈ 13
# hari jangkauan mundur). File-nya cache dari sesuatu yang bisa dibangun ulang,
# bukan log yang kalau rusak hilang selamanya — beda dari fomo_history.py yang
# merekam pengamatan live dan tidak bisa diulang.
DAILY_ENABLED: bool = os.getenv("EWS_DAILY_ENABLED", "1") == "1"
DAILY_KEEP_DAYS: int = _get_int("EWS_DAILY_KEEP_DAYS", 90)   # retensi hari per coin
# Baseline (median/persentil) baru dianggap layak pakai setelah sekian hari data.
# Di bawah ini `baseline()` mengembalikan None supaya tidak ada alert yang
# dibumbui statistik dari sampel 2 hari.
DAILY_MIN_DAYS: int = _get_int("EWS_DAILY_MIN_DAYS", 7)
# Hari dengan jam terisi < ini tetap DISIMPAN tapi tidak dipakai menghitung
# baseline. Dua sebabnya: (1) hari paling tua di jendela lookback selalu
# terpotong (candle mulai di tengah hari) dan tidak akan pernah dilengkapi
# karena file bersifat append-only; (2) coin tipis benar-benar bolong jamnya —
# lebih baik baseline-nya None daripada median volume yang terlalu rendah.
DAILY_MIN_HOURS: int = _get_int("EWS_DAILY_MIN_HOURS", 20)
# Zona waktu batas hari (WIB = UTC+7) — samakan dengan alert_log.
DAILY_UTC_OFFSET_MIN: int = _get_int("EWS_DAILY_UTC_OFFSET_MIN", 7 * 60)


# --------------------------------------------------------------------------- #
# Riwayat alert & pelacakan performa (win-rate)
# --------------------------------------------------------------------------- #
# Setiap alert yang TERKIRIM dicatat ke file ini, lalu hasilnya (TP/SL) dievaluasi
# ulang tiap scan memakai harga terkini → statistik win-rate per level & coin.
ALERT_LOG_FILE: str = os.getenv("EWS_ALERT_LOG_FILE", os.path.join(ALERT_DIR, "alert_history.json"))
ALERT_LOG_MAX: int = _get_int("EWS_ALERT_LOG_MAX", 500)     # simpan N record terakhir
# Alert yang belum kena TP1/SL setelah X jam ditandai "expired" (tidak dihitung W/L).
PERF_EXPIRE_HOURS: float = _get_float("EWS_PERF_EXPIRE_HOURS", 24.0)


# --------------------------------------------------------------------------- #
# Bot Telegram dua arah (command)
# --------------------------------------------------------------------------- #
# Polling getUpdates agar bisa balas /status /favorites /pause /resume /scan dll.
BOT_COMMANDS_ENABLED: bool = os.getenv("EWS_BOT_COMMANDS", "1") == "1"
BOT_POLL_INTERVAL: int = _get_int("EWS_BOT_POLL_INTERVAL", 3)     # detik (long-poll timeout)


# --------------------------------------------------------------------------- #
# Market intel (top movers, order book, divergensi)
# --------------------------------------------------------------------------- #
TOP_MOVERS_COUNT: int = _get_int("EWS_TOP_MOVERS", 8)            # jumlah gainer/loser
# Order book publik (kedalaman/spread). {sym} = symbol tanpa underscore (btcidr).
DEPTH_URL: str = "https://indodax.com/api/depth/{sym}"
# Divergensi RSI vs harga dihitung atas N bar terakhir pada TF utama.
DIVERGENCE_LOOKBACK: int = _get_int("EWS_DIVERGENCE_LOOKBACK", 14)


# --------------------------------------------------------------------------- #
# Alert harga manual & mode konfirmasi
# --------------------------------------------------------------------------- #
# Alert harga manual ("beri tahu bila XRP >= 10000") disimpan runtime di settings.
# Mode confirmed-only: buang candle terakhir yang masih terbentuk sebelum hitung
# indikator (sinyal tidak "repaint"). Default ON — data winrate menunjukkan sinyal
# yang repaint di tengah candle sering berbalik arah begitu bar close.
CONFIRMED_ONLY: bool = os.getenv("EWS_CONFIRMED_ONLY", "1") == "1"


# --------------------------------------------------------------------------- #
# Filter "extended" — tolak entry yang mengejar pergerakan yang sudah terlalu jauh
# --------------------------------------------------------------------------- #
# Jarak harga dari EMA20 dalam satuan ATR. Lewat ambang ini di arah sinyal berarti
# harga sudah jauh dari rata-rata bergerak — kemungkinan besar entry telat (dekat
# puncak/dasar pergerakan), bukan awal tren baru.
EXTENSION_ATR_MULT: float = _get_float("EWS_EXTENSION_ATR_MULT", 3.0)
# RSI sudah terlalu parabolik searah aksi -> kemungkinan besar sedang mengejar puncak.
RSI_CHASE_MAX: float = _get_float("EWS_RSI_CHASE_MAX", 78.0)   # BUY ditolak bila RSI >= ini
RSI_CHASE_MIN: float = _get_float("EWS_RSI_CHASE_MIN", 22.0)   # SELL ditolak bila RSI <= ini


# --------------------------------------------------------------------------- #
# Filter likuiditas order book — sebelum kirim alert (bukan saat scan semua pair)
# --------------------------------------------------------------------------- #
# Volume 24 jam saja tidak cukup (bisa "gembung" gara-gara pump itu sendiri). Cek
# kedalaman & spread order book riil untuk sinyal yang SUDAH lolos scoring dan akan
# dikirim (level>=1 atau FOMO), agar tidak alert di coin yang bukunya tipis/rawan slip.
MIN_ORDERBOOK_DEPTH_IDR: float = _get_float("EWS_MIN_ORDERBOOK_DEPTH_IDR", 20_000_000.0)
MAX_SPREAD_PCT: float = _get_float("EWS_MAX_SPREAD_PCT", 3.0)

# --- Ambang KHUSUS FOMO, jauh lebih ketat dari ambang umum di atas ---------- #
# Alasannya aritmetika, bukan selera. Trade FOMO ditahan ~30 menit dan exit-nya
# trailing stop, jadi kemenangan tipikalnya +0,5%…+4%. Spread 3% (ambang umum)
# berarti breakeven ada di 3,6% pulang-pergi (lihat costs.round_trip_pct) —
# di atas hampir seluruh distribusi kemenangan. Ambang umum 3% dirancang untuk
# alert teknikal yang SL/TP-nya berjarak beberapa ATR; menerapkannya ke trade
# 30 menit sama dengan mengirim alert yang rugi bahkan saat arahnya benar.
#
# Terukur pada 9 trade FOMO (log 2-3 Ags 2026, hold ≤30 menit): tiga trade
# dengan spread >1,5% (KOMA 1,53% & 1,67%, CST 2,06%) semuanya "menang" kotor
# (+1,70%, −6,30%, +3,88%) tapi dua dari tiga jadi merah setelah biaya. Sampel
# kecil — ambang 1,0% dipilih dari aritmetika breakeven (0,6% fee + 1,0% spread
# = 1,6% breakeven, masih di bawah kemenangan tipikal), bukan dari 9 trade itu.
# Bisa diubah runtime lewat dashboard (`fomo_max_spread_pct`).
#
# 2026-08-10: 1,0 → 2,0. Diukur ulang atas 220 pump 4-10 Ags (grouping coin×hari,
# high 24 jam dari candle 5m asli): spread ≤1,0% memberi 50,8% hit +10% (n=59),
# sementara ≤2,0% memberi 56,5% (n=85) — memotong di 1% membuang pump bagus tanpa
# membuang yang jelek. Aritmetika breakeven di atas tetap benar untuk SATU trade;
# yang salah adalah memakainya sebagai ambang SELEKSI, karena spread rapat juga
# menyaring keluar pump yang bergerak paling jauh.
FOMO_MAX_SPREAD_PCT: float = _get_float("EWS_FOMO_MAX_SPREAD_PCT", 2.0)
# Kedalaman buku minimum khusus FOMO — lebih tinggi dari ambang umum karena
# pump menarik peserta lain ke buku yang sama pada saat yang sama.
#
# 2026-08-10: 50jt → 20jt (= ambang umum, jadi gate khusus FOMO ini efektif mati).
# Pada 220 pump yang sama, depth ≥50jt memberi 43,1% vs baseline 40,5% — tidak
# diskriminatif, tapi memotong sepertiga populasi. Gate umum MIN_ORDERBOOK_DEPTH_IDR
# tetap berlaku, jadi buku yang benar-benar kosong masih tertahan.
FOMO_MIN_DEPTH_IDR: float = _get_float("EWS_FOMO_MIN_DEPTH_IDR", 20_000_000.0)

# --- Seleksi alert FOMO: kembalikan perilaku 2-3 Ags 2026 ------------------ #
# Dua ambang di atas dulu MENAHAN kirim, lalu diubah jadi sekadar dilaporkan di
# dalam pesan (kasus COW/IDR, 4 Ags). Sendirian perubahan itu nyaris tak terasa:
# pada 2-3 Ags gate likuiditas cuma membungkam 1 alert dari 32, karena universe
# saat itu (~39 pair, semuanya vol ≥ MIN_QUOTE_VOLUME_24H) memang sudah likuid.
# Yang membuatnya merusak adalah 7-8 Ags, saat SCAN_MIN_VOLUME_IDR melebarkan
# universe ke 505 pair: jaring pengamannya sudah dilepas tiga hari sebelum
# banjir yang seharusnya ia tahan datang.
#
# Terukur per hari (alert_history + high 24 jam dari candle):
#   2-6 Ags  45 dari 65 pair (69%) tembus +10%, high=0% cuma 1,5%
#   7-9 Ags  43 dari 128 (34%), high=0% 30%   (p = 3,5e-06)
#
# Dua flag ini menyaring di lapisan KIRIM, bukan di `_detect_fomo` dan bukan di
# universe scan. Deteksi tetap berjalan penuh, jadi `fomo_history`, `paper_trade`
# dan `alert_log` tetap merekam seluruh pump — termasuk yang tidak dibunyikan.
# Itu yang membuat efek kedua flag ini bisa diukur belakangan, bukan sekadar
# dirasakan. Matikan keduanya untuk kembali ke perilaku 7 Ags ke atas.
FOMO_GATE_LIQUIDITY: bool = os.getenv("EWS_FOMO_GATE_LIQUIDITY", "1") == "1"
# Hanya pair tier INTI (vol 24j ≥ MIN_QUOTE_VOLUME_24H) yang boleh membunyikan
# alert FOMO. Tier luas & promosi radar tetap DISCAN — sumber utama kohort
# "high = 0%" ada di sana (8 Ags: 16 dari 52 pair yang dialert harganya < Rp50,
# dan 2/3 coin di bawah Rp10 high-nya persis 0% karena satu tick saja sudah
# belasan persen), tapi temuannya sekarang berhenti di dashboard/riwayat.
FOMO_ALERT_CORE_ONLY: bool = os.getenv("EWS_FOMO_ALERT_CORE_ONLY", "1") == "1"

# --- Band harga coin untuk alert FOMO (0 = mati) --------------------------- #
# Prediktor terkuat dari semua yang diukur, dan satu-satunya yang bercakupan
# penuh di seluruh data. Terukur pada 845 pump 3-10 Ags (hit = high 24 jam
# mencapai +10%):
#     < Rp10   22,9%      Rp200-1k   67,3%
#     Rp10-50  33,9%      Rp1k-10k   57,9%
#     Rp50-200 44,8%      > Rp10k    37,2%
#
# BATAS BAWAH punya sebab mekanis, bukan sekadar korelasi: tick size. Di harga
# Rp3 satu tick = Rp1 = 33%, jadi harga TIDAK BISA naik sedikit — dan
# indodax_api.round_price membulatkan target jual ke ATAS, sehingga limit sell
# "+10%" pada coin Rp3 sesungguhnya baru terisi di +33%. Itu sebabnya dua
# pertiga coin di bawah Rp10 tercatat high persis 0%.
#
# BATAS ATAS murni empiris — tidak ada mekanisme di baliknya, dan sampelnya
# jauh lebih kecil. Ini bagian pertama yang harus dilonggarkan (naikkan ke 1500
# atau 0) kalau alert terasa terlalu jarang; jangan sentuh batas bawah dulu.
#
# Efek gabungan dengan dua gate di atas, diukur pada SELURUH deteksi 7-10 Ags
# (n=451, periode terburuk — 132 pump/hari, hit dasar 37,3%):
#     2 gate saja          n=55  52,7%  (CI90 42-64%)  ~16 alert/hari
#     + band 300-1500      n=28  75,0%  (CI90 61-89%)  ~8 alert/hari
#     + band 300-800       n=14  85,7%  (CI90 71-100%) ~4 alert/hari
# Diuji ulang di 3-6 Ags (periode & sumber data yang TIDAK dipakai mencari
# filter): band 300-800 -> 82,4% (n=85), band 300-1500 -> 85,1% (n=121).
#
# Peringatan yang jujur: n pada konfigurasi paling ketat kecil (14-28), jadi
# batas bawah selang kepercayaannya masih 61-71%. Angka 85% adalah titik
# tengah, bukan jaminan.
#
# 2026-08-10: BATAS ATAS 800 → 1500, persis pelonggaran yang dianjurkan di atas.
# Diukur ulang atas 220 pump 4-10 Ags dengan metode yang lebih ketat dari
# pengukuran sebelumnya (grouping coin×hari supaya satu pump beruntun tidak
# dihitung 9 kali, high 24 jam dari candle 5m asli, bukan `peak` posisi simulasi
# yang berhenti tercatat begitu trailing-stop menutup):
#     setelan lama (300-800, spread<=1,0, depth>=50jt)   n=13  61,5%  ~1,9/hari
#     setelan baru (300-1500, spread<=2,0, depth>=20jt)  n=31  71,0%  ~4,4/hari
# Dicari di 4-7 Ags lalu diuji di 8-10 Ags: 71,0% vs 71,0% — tidak ada satu hari
# pun yang menyeret rata-rata. Pelonggaran ini menaikkan hit-rate DAN jumlah
# alert sekaligus, jadi ketatnya setelan lama memang merugikan diri sendiri.
# n=31 -> CI90 58-84%: 71% titik tengah, bukan jaminan.
FOMO_ALERT_MIN_PRICE: float = _get_float("EWS_FOMO_ALERT_MIN_PRICE", 300.0)
FOMO_ALERT_MAX_PRICE: float = _get_float("EWS_FOMO_ALERT_MAX_PRICE", 1500.0)


# --------------------------------------------------------------------------- #
# Paper-trading log FOMO (paper_trade.py)
# --------------------------------------------------------------------------- #
# Catat SETIAP pump terdeteksi seolah-olah dibeli — dibeli sungguhan atau tidak,
# alert terkirim atau tidak — lalu resolusikan dengan strategi exit yang sama
# persis dengan `fomo_sim`, TAPI dengan biaya nyata (fee + spread saat deteksi).
#
# Kenapa perlu, padahal sudah ada fomo_sim dan fomo_history:
#   * `fomo_sim`  hanya melacak yang KAMU putuskan beli -> sampelnya bias pilihan
#                 dan kecil (3 posisi dalam 2 hari pertama).
#   * `fomo_history` melacak semua pump tapi tidak pernah mengambil keputusan
#                 exit, jadi tidak menghasilkan distribusi P&L.
#   * `paper_trade` = irisan yang hilang: setiap pump, keputusan exit penuh,
#                 biaya penuh. Inilah yang mengubah "9 trade" jadi "ratusan
#                 trade" dalam beberapa minggu tanpa satu rupiah pun berisiko.
# Murni pengamatan — tidak pernah mengirim order, tidak pernah mengirim alert.
PAPER_ENABLED: bool = os.getenv("EWS_PAPER_ENABLED", "1") == "1"
PAPER_FILE: str = os.getenv("EWS_PAPER_FILE", os.path.join(STATE_DIR, "paper_trades.json"))
# Sengaja jauh lebih besar dari FOMO_SIM_MAX: seluruh gunanya modul ini adalah
# ukuran sampel. Satu record ~400 byte tanpa tick, jadi 5.000 record ≈ 2 MB.
PAPER_MAX: int = _get_int("EWS_PAPER_MAX", 5_000)
PAPER_MODAL: int = _get_int("EWS_PAPER_MODAL", 1_000_000)   # notional per paper trade (IDR)
# Paper trade mengabaikan FOMO_SIM_MIN_PRICE & gate spread produksi dengan
# sengaja: yang ingin diukur justru termasuk pump yang sistem tolak, supaya
# efek filternya bisa dihitung belakangan (bandingkan subset, bukan cuma yang lolos).
PAPER_CSV: str = os.getenv("EWS_PAPER_CSV", os.path.join(STATE_DIR, "paper_trades.csv"))


# --------------------------------------------------------------------------- #
# Auto-trade UANG SUNGGUHAN (auto_trade.py + indodax_api.py)
# --------------------------------------------------------------------------- #
# SATU-SATUNYA bagian sistem ini yang mengirim order sungguhan ke Indodax lewat
# API privat. Aturannya sengaja sesederhana mungkin:
#
#   pump NEW ENTRY di daftar FOMO  ->  beli  ->  pasang limit sell di +margin%
#
# "New entry" = pump pada pair yang belum punya event "scanning" di
# `fomo_history` (pump ulang selagi masih dilacak diabaikan). Pembelian
# dilewati bila coin tsb SUDAH dipegang — dan "dipegang" dibaca dari saldo
# Indodax (`getInfo`), bukan dari state lokal, supaya coin yang dibeli manual
# atau posisi yang sell-nya belum terisi ikut menghalangi.
#
# Tidak ada stop-loss, tidak ada time-cap, tidak ada batas jumlah posisi: bila
# target margin tak pernah tersentuh, limit sell dibiarkan menggantung dan
# ditutup manual oleh user. Ini keputusan sadar pemilik sistem, bukan kelalaian.
AUTO_TRADE_ENABLED: bool = os.getenv("EWS_AUTO_TRADE", "0") == "1"     # master switch
AUTO_TRADE_BUY: bool = os.getenv("EWS_AUTO_TRADE_BUY", "1") == "1"    # auto beli saat new entry
AUTO_TRADE_SELL: bool = os.getenv("EWS_AUTO_TRADE_SELL", "1") == "1"  # auto pasang limit sell
# DRY RUN: semua keputusan dihitung & dicatat, TAPI order tidak pernah dikirim.
# Default ON dengan sengaja — supaya menyalakan modul ini tidak pernah bisa
# membelanjakan uang sebagai efek samping. Wajib dimatikan eksplisit untuk live.
AUTO_TRADE_DRY_RUN: bool = os.getenv("EWS_AUTO_TRADE_DRY_RUN", "1") == "1"
AUTO_TRADE_MARGIN_PCT: float = _get_float("EWS_AUTO_TRADE_MARGIN", 10.0)   # target jual (+% dari harga beli)
AUTO_TRADE_MODAL_IDR: int = _get_int("EWS_AUTO_TRADE_MODAL", 100_000)      # rupiah per pembelian
# Basis margin: "gross" = harga_beli x (1+margin) apa adanya. "net" = tambahkan
# biaya pulang-pergi (fee beli + fee jual + spread) di atas target, sehingga
# margin% benar-benar yang masuk kantong. Beli taker + jual maker => selisihnya
# kecil (~0,3%), tapi eksplisit lebih baik daripada asumsi diam-diam.
AUTO_TRADE_MARGIN_BASIS: str = os.getenv("EWS_AUTO_TRADE_MARGIN_BASIS", "gross").lower()
# Tipe order beli: "market" (pasti terisi, harga isi mengikuti buku) atau
# "limit" (dipasang di ask + slip%, ada plafon harga tapi bisa tidak terisi).
# Spread saat pump terukur median 3% dan p90 ~11% pada log 4-6 Ags 2026, jadi
# market buy bisa mahal — tapi ia satu-satunya yang dijamin terisi.
AUTO_TRADE_ORDER_TYPE: str = os.getenv("EWS_AUTO_TRADE_ORDER_TYPE", "market").lower()
AUTO_TRADE_SLIP_PCT: float = _get_float("EWS_AUTO_TRADE_SLIP", 0.3)  # hanya utk order_type=limit
# Lewati pembelian bila spread order book melebihi ini (0 = jangan pernah
# lewati, sesuai aturan "selalu buy"). Tersedia bila suatu saat mau direm.
#
# 2026-08-10: 1,0 -> 2,0, disamakan dengan FOMO_MAX_SPREAD_PCT. Alasannya sama
# dengan yang di sana: pada 220 pump 4-10 Ags, spread <=1,0% memberi 50,8% hit
# +10% (n=59) sedangkan <=2,0% memberi 56,5% (n=85) — memotong di 1% membuang
# pump bagus tanpa membuang yang jelek.
AUTO_TRADE_MAX_SPREAD_PCT: float = _get_float("EWS_AUTO_TRADE_MAX_SPREAD", 2.0)
# Kedalaman buku order minimum untuk boleh MEMBELI (0 = mati). Sebelumnya
# auto_trade sama sekali tidak punya saringan depth — celah nyata, bukan
# pilihan: bot bisa mengirim market buy ke buku yang praktis kosong lalu
# terisi jauh di atas harga sinyal. Disamakan dengan MIN_ORDERBOOK_DEPTH_IDR
# (gate umum) dan FOMO_MIN_DEPTH_IDR, bukan angka baru.
#
# Fail-closed seperti guard volume & saldo: depth tidak terukur -> TIDAK beli.
AUTO_TRADE_MIN_DEPTH_IDR: float = _get_float("EWS_AUTO_TRADE_MIN_DEPTH", 20_000_000.0)
# Boleh beli pair yang SAMA berulang kali dalam satu pump?
#
# OFF (default) = aturan lama: hanya pump "new entry" (pair belum punya event
# "scanning" di fomo_history). Satu pembelian per pump, apa pun yang terjadi
# sesudahnya.
# ON = beli lagi tiap kali pump terdeteksi, ASAL coin-nya tidak sedang dipegang
# (guard `holding()` dari saldo Indodax tetap berlaku penuh). Polanya jadi
# beli -> target +margin% terisi -> boleh beli lagi.
#
# Terukur pada 165 alert 4-10 Ags 2026 (modal Rp100rb/beli, target +10%, jual
# limit maker, biaya penuh, jendela saringan 300-1500/spread<=2,0/depth>=20jt):
#     OFF : 35 beli, 26 terisi, 9 menggantung -> P&L total +Rp30.910
#     ON  : 63 beli, 52 terisi, 11 menggantung -> P&L total +Rp165.058
# Posisi menggantung hampir tidak bertambah (9 -> 11) karena alert susulan
# justru muncul saat pump memang sedang berjalan: hit +10% per notifikasi naik
# dari 64,3% (alert ke-1) ke 89,6% (alert ke-5+).
#
# Entry-dari-alert terisi 81,2% vs entry di waktu ACAK 70,4% (+10,8pp), jadi
# sinyalnya menambah sesuatu di atas gerak pasar. TAPI angka absolutnya berasal
# dari 7 hari pasar NAIK, dan struktur P&L-nya rapuh secara bawaan: untung
# dibatasi +10%, rugi tidak dibatasi apa pun (tidak ada SL, lihat di bawah).
# Bila win-rate turun dari ~81% ke ~70%, totalnya berbalik negatif.
#
# Stop-loss sudah diuji dan JUSTRU merusak — coin-coin ini gerak hariannya
# 26-28%, jadi stop 10-15% cuma memanen derau lalu harganya pulih dan tembus
# target: SL 10% -> -Rp40.820, SL 15% -> -Rp68.522, tanpa SL -> +Rp165.058.
# Itu membenarkan desain "tanpa SL" yang sudah ada, bukan membatalkannya.
AUTO_TRADE_REPEAT_BUY: bool = os.getenv("EWS_AUTO_TRADE_REPEAT_BUY", "0") == "1"

# --- Saringan pump yang layak DIBELI --------------------------------------- #
# Cerminan dari FOMO_ALERT_MIN_PRICE/MAX_PRICE + FOMO_ALERT_CORE_ONLY, tapi
# untuk jalur UANG. Sengaja knob sendiri, bukan membaca setting alert: yang
# satu memutuskan apa yang mengganggu Telegram, yang satu lagi memutuskan apa
# yang dibeli — menyatukannya berarti melonggarkan notifikasi ikut
# melonggarkan pembelian, diam-diam.
#
# Perlu ada karena gate alert TIDAK menahan pembelian: `engine._maybe_auto_trade`
# membaca `sig.is_fomo` langsung, bukan "apakah alertnya jadi dikirim".
# Tanpa ini bot tetap membeli persis pump yang alertnya baru saja kita tahan.
#
# Angkanya dari pengukuran yang sama (845 pump 3-10 Ags, hit = high 24 jam
# tembus +10%): band Rp300-800 -> 85,7% pada seluruh deteksi 7-10 Ags (n=14)
# dan 82,4% pada 3-6 Ags (n=85). Batas bawah punya sebab mekanis (tick size:
# di Rp3 satu tick = 33%, dan round_price membulatkan target jual ke ATAS,
# jadi "+10%" baru terisi di +33%); batas atas murni empiris.
#
# 2026-08-10: batas atas 800 -> 1500, disamakan dengan FOMO_ALERT_MAX_PRICE.
# Bukan karena knob-nya digabung — keduanya tetap terpisah, dan alasan di atas
# tetap berlaku — tapi karena keduanya kebetulan menunjuk angka yang sama
# setelah diukur ulang dengan metode yang lebih ketat (grouping coin x hari,
# high 24 jam dari candle 5m asli). Pada simulasi beli-jual 4-10 Ags, menaikkan
# batas ini dari 800 ke 1500 mengubah P&L total dari +Rp141.917 ke +Rp165.058
# dengan posisi menggantung nyaris sama (10 -> 11).
#
# PERINGATAN: batas atas TETAP tanpa mekanisme dan p-nya 0,121 (belum terbukti
# beda dari tanpa plafon). Ini parameter paling rapuh di seluruh konfigurasi.
AUTO_TRADE_MIN_PRICE: float = _get_float("EWS_AUTO_TRADE_MIN_PRICE", 300.0)
AUTO_TRADE_MAX_PRICE: float = _get_float("EWS_AUTO_TRADE_MAX_PRICE", 1500.0)
# Volume 24 jam minimum coin yang boleh dibeli (0 = mati). Default disamakan
# dengan MIN_QUOTE_VOLUME_24H — ambang "cukup likuid untuk ditradingkan" yang
# sudah dipakai tier inti, bukan angka baru.
AUTO_TRADE_MIN_VOL_IDR: float = _get_float("EWS_AUTO_TRADE_MIN_VOL", MIN_QUOTE_VOLUME_24H)
# Ambang "masih dianggap memegang coin" dalam IDR. Sisa debu dari penjualan
# sebelumnya (pembulatan qty ke `volume_precision`, sisa jual manual, airdrop
# receh) tidak boleh memblokir sebuah pair selamanya.
#
# Dijepit dari DUA arah, dan arah keduanya yang menentukan angkanya:
#   * terlalu RENDAH -> sisa 30 perak bikin coin itu tak pernah dibeli lagi.
#   * terlalu TINGGI -> posisi yang sedang anjlok dibaca sebagai "debu", lalu
#     bot beli lagi di atas bag yang masih nyangkut. Pada modal Rp 100.000,
#     ambang Rp 20.000 berarti posisi yang turun 80% sudah dianggap lepas —
#     untuk pump yang berbalik tajam itu bukan skenario mustahil.
# Patokan: ~1-5% dari `AUTO_TRADE_MODAL_IDR`. Naikkan bila modal dinaikkan.
AUTO_TRADE_DUST_IDR: float = _get_float("EWS_AUTO_TRADE_DUST_IDR", 5_000.0)
# Berapa lama menunggu order beli terisi sebelum sisanya dianggap batal.
AUTO_TRADE_FILL_TIMEOUT: float = _get_float("EWS_AUTO_TRADE_FILL_TIMEOUT", 20.0)
AUTO_TRADE_FILE: str = os.getenv("EWS_AUTO_TRADE_FILE", os.path.join(STATE_DIR, "auto_trade.json"))
AUTO_TRADE_MAX: int = _get_int("EWS_AUTO_TRADE_MAX", 500)   # simpan N posisi terakhir
# Umur cache saldo (detik). getInfo dipanggil tiap keputusan beli; cache pendek
# menahan burst saat satu scan memunculkan banyak pump sekaligus.
AUTO_TRADE_BALANCE_TTL: float = _get_float("EWS_AUTO_TRADE_BALANCE_TTL", 10.0)


# --------------------------------------------------------------------------- #
# Ops: ringkasan harian & heartbeat
# --------------------------------------------------------------------------- #
DAILY_SUMMARY_ENABLED: bool = os.getenv("EWS_DAILY_SUMMARY", "1") == "1"
DAILY_SUMMARY_HOUR: int = _get_int("EWS_DAILY_SUMMARY_HOUR", 8)   # jam lokal (0-23)
# Heartbeat: peringatkan bila scan macet lebih lama dari X detik saat sistem ON.
HEARTBEAT_ENABLED: bool = os.getenv("EWS_HEARTBEAT", "1") == "1"
HEARTBEAT_STALL_SECONDS: int = _get_int("EWS_HEARTBEAT_STALL", 600)  # 10 menit

# Jam "buka pasar" — tiap hari pada jam ini, pemicu FULL SCAN tambahan (di luar
# cadence normal), supaya pump yang mulai bergerak sejak awal hari (mis. W3F
# naik dari 67.722 sejak pagi) tertangkap lebih awal, bukan menunggu siklus
# scan berikutnya. Terpisah dari scan-langsung-saat-start (main.py/engine.py
# sudah scan begitu app/exe dijalankan) — ini scan HARIAN terjadwal.
#
# Jam & menit di bawah dibaca pada OFFSET UTC TETAP (bukan timezone mesin yang
# menjalankan bot), supaya "jam 07:00" selalu berarti 07:00 WIB walau mesinnya
# berjalan di zona waktu lain (mis. server di Singapura/SGT = UTC+8, beda 1 jam
# dari WIB = UTC+7 — kalau dibaca dari jam lokal mesin, "07:00" versi WIB baru
# akan meleset ke 06:00 SGT atau sebaliknya). Indonesia tidak pakai DST jadi
# offset tetap ini valid sepanjang tahun. Semua nilai bisa diubah via UI.
#   WIB (default) = +420 menit · WITA = +480 · WIT = +540 · SGT = +480 · UTC = 0
OPEN_TIME_ENABLED: bool = os.getenv("EWS_OPEN_TIME_ENABLED", "1") == "1"
OPEN_TIME_HOUR: int = _get_int("EWS_OPEN_TIME_HOUR", 7)                 # jam (0-23)
OPEN_TIME_MINUTE: int = _get_int("EWS_OPEN_TIME_MINUTE", 0)             # menit (0-59)
OPEN_TIME_UTC_OFFSET_MIN: int = _get_int("EWS_OPEN_TIME_UTC_OFFSET_MIN", 7 * 60)  # WIB = UTC+7


# --------------------------------------------------------------------------- #
# Sinkronisasi Google Drive (multi-device)
# --------------------------------------------------------------------------- #
# Simpan state runtime (settings.json + alert_history.json) di Google Drive lewat
# service account, agar bisa dijalankan di banyak device tanpa reconfigure.
# Cara pakai:
#   1. Buat folder di Google Drive, share ke email service account (Editor).
#      Email ada di service_account.json -> "client_email".
#   2. Ambil FOLDER ID dari URL folder (…/folders/<INI>), isi EWS_GDRIVE_FOLDER_ID
#      atau ganti default GDRIVE_FOLDER_ID di bawah.
# Bila FOLDER_ID kosong ATAU library google belum terpasang, sync otomatis nonaktif.
GDRIVE_ENABLED: bool = os.getenv("EWS_GDRIVE_SYNC", "1") == "1"
GDRIVE_CREDENTIALS_FILE: str = os.getenv("EWS_GDRIVE_CRED", "service_account.json")
GDRIVE_FOLDER_ID: str = os.getenv("EWS_GDRIVE_FOLDER_ID", "1G71eFGQA675bEMUWsPMBixACJMvc0Pjw")
# File state yang ikut disinkronkan (nama di Drive = basename lokal).
GDRIVE_SYNC_FILES: List[str] = ["settings.json", "alert_history.json"]
# Jeda debounce (detik) sebelum upload — beberapa save beruntun digabung 1 upload.
GDRIVE_PUSH_DEBOUNCE: float = _get_float("EWS_GDRIVE_DEBOUNCE", 3.0)


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #
# LOG_DIR didefinisikan di section "Direktori output" (default: out/log).
LOG_FILE: str = os.getenv("EWS_LOG_FILE", os.path.join(LOG_DIR, "app.log"))
LOG_LEVEL: str = os.getenv("EWS_LOG_LEVEL", "INFO").upper()
# Jumlah baris log terakhir yang ditampilkan di dashboard (bisa diubah via UI).
LOG_TAIL_DEFAULT: int = _get_int("EWS_LOG_TAIL", 100)
# app.log di-reset (rotate) tiap tengah malam lokal -> app.log.yyyy-mm-dd untuk N
# hari terakhir, app.log aktif selalu mulai kosong tiap hari baru.
LOG_BACKUP_COUNT: int = _get_int("EWS_LOG_BACKUP", 7)


@dataclass(frozen=True)
class Settings:
    """Snapshot konfigurasi (berguna untuk logging / debugging)."""

    bot_token_set: bool = field(default=bool(BOT_TOKEN))
    chat_id_set: bool = field(default=bool(CHAT_ID))
    interval_scan: int = field(default=INTERVAL_SCAN)
    max_workers: int = field(default=MAX_WORKERS)
    quote: str = field(default=QUOTE_CURRENCY)
    timeframes: List[str] = field(default_factory=lambda: list(TIMEFRAMES.keys()))


def validate() -> List[str]:
    """Kembalikan daftar peringatan konfigurasi (kosong == aman)."""
    warnings: List[str] = []
    if not BOT_TOKEN:
        warnings.append("BOT_TOKEN kosong. Set env EWS_BOT_TOKEN.")
    if not CHAT_ID:
        warnings.append(
            "CHAT_ID kosong. Set env EWS_CHAT_ID atau ubah config.py agar "
            "alert bisa terkirim."
        )
    if INTERVAL_SCAN < 10:
        warnings.append("INTERVAL_SCAN sangat kecil (<10s), berisiko rate-limit.")
    return warnings
