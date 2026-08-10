# Graph Report - .  (2026-08-07)

## Corpus Check
- 22 files · ~68,550 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 799 nodes · 1801 edges · 45 communities (41 shown, 4 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 18 edges (avg confidence: 0.52)
- Token cost: 113,244 input · 0 output

## Community Hubs (Navigation)
- Runtime Settings & Dashboard API
- Backtesting & Ablation
- Engine Scan Orchestration
- Alert History & P&L Simulation
- Private API Client & Credentials
- Daily Summary Aggregation
- Auto-Trade Config & Headless Entry
- FOMO Pump History Tracking
- Telegram Bot Commands
- Transaction Costs & Paper Trading
- Auto-Trade Execution
- Static Config & Anti-Spam Cache
- Signal Scoring & Gating
- Technical Indicators
- Auto-Trade Order Placement
- Google Drive Cloud Sync
- FOMO Trade Simulator
- Indodax Public API Client
- Market Snapshot & Movers
- Paper Trade Aggregation
- FOMO Position Summary
- Backtest Gate Config
- FOMO Alert Formatting
- Alert Anti-Spam Cache
- Output Directory Migration
- Manual Price Alerts
- Order Book Depth & Liquidity
- FOMO/Paper Trade Shared Params
- Alert Cache & Telegram Notify
- Scan Loop & Evaluation
- Auto-Trade Balance & Holding
- FOMO Auto-Buy Flow
- FOMO Position Open/Target
- Win-Rate Performance Summary
- Pair Metadata & Rounding
- Available Pairs Listing
- FOMO Confidence & Context
- Exe Launcher Entrypoint
- Logging Setup
- Credential Configuration Check
- API Error Type
- Percent Formatting
- Ghost Node (TelegramNotifier)
- Ghost Node (TelegramNotifier)
- Ghost Node (TelegramNotifier)

## God Nodes (most connected - your core abstractions)
1. `CLAUDE.md — Project Guidance` - 61 edges
2. `format_idr()` - 52 edges
3. `Engine` - 42 edges
4. `Scanner` - 36 edges
5. `get()` - 31 edges
6. `module_enabled()` - 30 edges
7. `TelegramNotifier` - 28 edges
8. `get_logger()` - 23 edges
9. `README.md — User-facing Documentation` - 21 edges
10. `analyze_pair()` - 20 edges

## Surprising Connections (you probably didn't know these)
- `CLAUDE.md — Project Guidance` --references--> `AlertCache`  [EXTRACTED]
  CLAUDE.md → cache.py
- `CLAUDE.md — Project Guidance` --references--> `IndicatorSnapshot`  [EXTRACTED]
  CLAUDE.md → indicator.py
- `CLAUDE.md — Project Guidance` --references--> `compute_indicators()`  [EXTRACTED]
  CLAUDE.md → indicator.py
- `CLAUDE.md — Project Guidance` --references--> `build_frame()`  [EXTRACTED]
  CLAUDE.md → backtest.py
- `CLAUDE.md — Project Guidance` --references--> `validate_frame()`  [EXTRACTED]
  CLAUDE.md → backtest.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Core abstractions (most-connected nodes)** — scanner_analyze_pair, scanner_scanner, telegram_telegramnotifier, cache_alertcache, indicator_indicatorsnapshot, indicator_compute_indicators, scanner_indodaxclient, engine_engine [EXTRACTED 1.00]
- **Auto-trade buy-before-track ordering flow** — engine_engine, main, fomo_history, auto_trade [EXTRACTED 1.00]
- **Leaf-first module dependency order (DAG)** — config, costs, out_migrate, utils, settings_store, indodax_api, telegram, indicator, cache, daily_summary, scanner, fomo_sim, fomo_history, paper_trade, auto_trade, engine, webapp, main, launcher [EXTRACTED 1.00]

## Communities (45 total, 4 thin omitted)

### Community 0 - "Runtime Settings & Dashboard API"
Cohesion: 0.06
Nodes (78): get, Query: Should the Runtime Settings & Dashboard API community be split?, credential_source(), env' / nama file / '' bila belum diset — untuk ditampilkan di dashboard., post, add_favorite(), add_mute(), clear_mutes() (+70 more)

### Community 1 - "Backtesting & Ablation"
Cohesion: 0.07
Nodes (52): _align_trend(), BTConfig, build_frame(), _cache_path(), feature_split(), fetch_history(), frame_arrays(), metrics() (+44 more)

### Community 2 - "Engine Scan Orchestration"
Cohesion: 0.06
Nodes (20): Auto-trade buy hook must run before fomo_history.start_scan(), Engine, Peringatkan bila scan macet lebih lama dari ambang saat sistem ON., Kirim ringkasan harian sekali pada jam yang ditentukan., Full scan tambahan sekali sehari tepat di jam buka (default 07:00 WIB),, Buka posisi FOMO-sim otomatis untuk tiap pump baru (bila mode auto ON)., Lacak posisi FOMO terbuka pada harga terkini & jual bila strategi memicu., Mulai lacak event pump baru untuk grafik historis (idempotent per pair). (+12 more)

### Community 3 - "Alert History & P&L Simulation"
Cohesion: 0.08
Nodes (41): all_records(), all_records_full(), apply_updates(), _archive_path_for(), _base_dir(), _base_name(), _checkpoint_locked(), _instrumentation() (+33 more)

### Community 4 - "Private API Client & Credentials"
Cohesion: 0.10
Nodes (30): API credentials never in settings.json (Drive-sync leak prevention), balances(), call(), cancel_order(), indodax_api deliberately does not read settings_store (credential isolation), describe(), get_info(), get_order() (+22 more)

### Community 5 - "Daily Summary Aggregation"
Cohesion: 0.11
Nodes (29): _append(), baseline(), coverage(), _day_start_ts(), _day_str(), days(), _hour_wib(), ingest() (+21 more)

### Community 6 - "Auto-Trade Config & Headless Entry"
Cohesion: 0.11
Nodes (28): active(), format_buy(), True bila modul boleh bekerja sama sekali (segmen ON + master switch ON)., Kembalikan daftar peringatan konfigurasi (kosong == aman)., validate(), FrameType, _auto_trade_buy(), _handle_signal() (+20 more)

### Community 7 - "FOMO Pump History Tracking"
Cohesion: 0.10
Nodes (26): auto_trade deliberately does not import fomo_history (policy stays in caller), clear_done(), entry_info(), entry_of(), keep_hours(), previous_event(), Any, fomo_history.py ================  Riwayat/grafik historis **setiap** event FOMO/ (+18 more)

### Community 8 - "Telegram Bot Commands"
Cohesion: 0.12
Nodes (14): BotCommander, _is_number(), parse_duration(), bot_commands.py ===============  Bot Telegram **dua arah**: polling `getUpdates`, 30m'->1800, '2h'->7200, '1d'->86400, '90'->90*60 (menit). Kosong->default., Session, api_stats(), build_session() (+6 more)

### Community 9 - "Transaction Costs & Paper Trading"
Cohesion: 0.11
Nodes (23): breakeven_pct(), describe(), _empty_round_trip(), fee_pct(), fill_price(), half_spread_pct(), Transaction cost model (fee + spread, net over gross), net_pct() (+15 more)

### Community 10 - "Auto-Trade Execution"
Cohesion: 0.15
Nodes (19): balance_error(), clear_closed(), _close(), _f(), format_close(), open_pairs(), open_positions(), orphans() (+11 more)

### Community 11 - "Static Config & Anti-Spam Cache"
Cohesion: 0.16
Nodes (15): cache.py ========  Anti-spam cache berbasis file JSON. Menyimpan alert terakhir, CLAUDE.md — Project Guidance, config.py =========  Central configuration for the Indodax Early Warning System, Snapshot konfigurasi (berguna untuk logging / debugging)., Settings, Confirmed-only mode (no-repaint), engine.py =========  Runner scanner berbasis thread yang dikontrol lewat setting, Indodax Early Warning System (EWS) (+7 more)

### Community 12 - "Signal Scoring & Gating"
Cohesion: 0.19
Nodes (20): analyze_pair(), _atr_label(), _build_trade_plan(), _confidence(), _detect_fomo(), _gate_failures(), _macd_label(), _passes_level1_gates() (+12 more)

### Community 13 - "Technical Indicators"
Cohesion: 0.21
Nodes (19): _adx(), _atr(), compute_indicators(), _divergence(), _ema(), IndicatorSnapshot, DataFrame, indicator.py ============  Perhitungan indikator teknikal murni menggunakan pand (+11 more)

### Community 14 - "Auto-Trade Order Placement"
Cohesion: 0.17
Nodes (19): _buy(), cancel_sell(), _get(), invalidate_balances(), _notify_orphan(), _patch(), place_sell(), Any (+11 more)

### Community 15 - "Google Drive Cloud Sync"
Cohesion: 0.17
Nodes (18): available(), _ensure_uploader(), _find_id(), flush(), _get_service(), pull(), push(), _push_now() (+10 more)

### Community 16 - "FOMO Trade Simulator"
Cohesion: 0.13
Nodes (17): Exit-geometry sweep (--grid: max_hold x hard_sl x trail), clear_closed(), _close_locked(), close_manual(), effective_trail(), eval_exit(), open_pairs(), _pnl_pair() (+9 more)

### Community 17 - "Indodax Public API Client"
Cohesion: 0.12
Nodes (15): IndodaxClient, DataFrame, Session, Client tipis untuk endpoint publik Indodax., Ambil semua pair yang berakhiran quote (mis. *_idr) beserta filter volume., Ambil candle satu timeframe. Kembalikan DataFrame OHLCV atau None., Parse dua format Indodax: list-of-dict (v2) & UDF dict (t/o/h/l/c/v)., http_get_json() (+7 more)

### Community 18 - "Market Snapshot & Movers"
Cohesion: 0.13
Nodes (12): _available_pair_keys(), _market_rows(), Ambil ringkasan pasar dengan cache singkat (thread-safe)., Harga/%change/volume untuk daftar pair (dipakai panel favorit)., Harga terakhir (raw) untuk daftar pair — dipakai pelacakan FOMO-sim         cade, Harga terakhir + volume 24j (raw) untuk daftar pair — dipakai         `fomo_hist, Gainer/loser 24 jam teratas untuk panel market movers., Ambil ringkasan pasar (tickers + prices_24h + prices_7d) dalam 1 request. (+4 more)

### Community 19 - "Paper Trade Aggregation"
Cohesion: 0.18
Nodes (15): paper_trade sits one tier above fomo_sim (reuses eval_exit, no back-import), _agg(), all_trades(), export_csv(), _group(), open_pairs(), _pump_bucket(), paper_trade.py ==============  **Paper-trading log FOMO** — catat SETIAP pump te (+7 more)

### Community 20 - "FOMO Position Summary"
Cohesion: 0.15
Nodes (16): format_close(), Perbarui posisi terbuka dengan harga terbaru & evaluasi exit.      `prices`: {pa, Serialisasi 1 posisi (harga diformat IDR; unrealized dihitung utk open)., Ringkasan posisi FOMO: open (unrealized) + closed (realized) + total., Ringkasan posisi FOMO-sim untuk command Telegram /fomo., Pesan Telegram saat posisi FOMO-sim ditutup (jual)., _row(), status_text() (+8 more)

### Community 21 - "Backtest Gate Config"
Cohesion: 0.12
Nodes (10): GateConfig, preset(), Catat posisi yang jadi dibuka (untuk cooldown R4)., Perbarui rentetan rugi -> blacklist pair (R4)., Override parameter exit fomo_sim (R5). Kosong bila R5 mati., Harga limit untuk entry retest (R3). None bila R3 mati.          Jangan market-b, Konfigurasi bernama. `baseline` = None (tanpa gate sama sekali)., Sakelar + ambang tiap aturan. Semua OFF = perilaku produksi sekarang. (+2 more)

### Community 22 - "FOMO Alert Formatting"
Cohesion: 0.16
Nodes (13): _blok_likuiditas(), _entry_pump(), format_fomo_alert(), _pump_sebelumnya(), Baris likuiditas untuk pesan FOMO — spread, kedalaman buku, breakeven.      Ini, `(harga, epoch, baru)` saat pump ini PERTAMA terdeteksi — acuan alert.      Diam, Baris konteks: bagaimana pump TERAKHIR pair ini berakhir (entry +     perubahan, Peringatan pump — **sinyal JUAL/HINDARI, bukan ajakan beli**.      Diubah arahny (+5 more)

### Community 23 - "Alert Anti-Spam Cache"
Cohesion: 0.20
Nodes (6): AlertCache, AlertRecord, Bersihkan entri yang jauh lebih tua dari cooldown untuk menjaga file kecil., Cache anti-spam persistent (JSON)., Tulis atomik (tulis ke temp lalu replace)., True bila alert boleh dikirim.          Aturan:           - Belum pernah dikirim

### Community 24 - "Output Directory Migration"
Cohesion: 0.21
Nodes (13): Leaf-first module dependency order (no import cycles), out/ output directory layout, _dirs(), ensure(), _file_moves(), _glob_moves(), _migrate_logs(), _move() (+5 more)

### Community 25 - "Manual Price Alerts"
Cohesion: 0.24
Nodes (12): add_alert(), evaluate(), _fires(), list_alerts(), _next_id(), price_alert.py ==============  Alert harga manual buatan user ("beri tahu bila X, Aktifkan lagi alert yang sudah triggered., Cek semua alert manual terhadap harga terkini; kirim Telegram bila kena.      `p (+4 more)

### Community 26 - "Order Book Depth & Liquidity"
Cohesion: 0.18
Nodes (8): format_alert(), _order_book_summary(), Ringkasan likuiditas (spread & kedalaman) satu pair, on-demand., Analisa daftar pair paralel, kirim alert (level>=1, anti-spam), lalu         kem, Scan cepat khusus coin favorit (cadence terpisah). Anti-spam sama         dengan, Ambil order book (kedalaman) satu pair. {buy:[[harga,jml]], sell:[...]}., Ringkas order book: best bid/ask, spread %, kedalaman IDR beberapa level., Alert teknikal — ringkas, hanya yang dipakai untuk mengambil keputusan.      Yan

### Community 27 - "FOMO/Paper Trade Shared Params"
Cohesion: 0.20
Nodes (11): params(), clear(), is_open(), liquidity_tier(), Tier likuiditas mengikuti ambang yang sama dengan `config.FOMO_TIER_PROFILE`,, Catat satu pump sebagai paper trade (idempotent per pair selama masih open)., Perbarui paper trade terbuka & resolusikan exit-nya.      Memakai `fomo_sim.eval, Hapus semua paper trade yang sudah tertutup. Kembalikan jumlah dihapus. (+3 more)

### Community 28 - "Alert Cache & Telegram Notify"
Cohesion: 0.27
Nodes (4): AlertCache, Wrapper sederhana untuk Telegram Bot sendMessage.      Bila token/chat_id tidak, Kirim pesan. Kembalikan True bila sukses., TelegramNotifier

### Community 29 - "Scan Loop & Evaluation"
Cohesion: 0.29
Nodes (5): Refresh daftar pair paling banyak sekali per ~30 menit., Evaluasi ulang hasil (TP/SL) semua alert yang masih open memakai harga         t, Cek alert harga manual buatan user terhadap harga terkini (summaries)., Satu putaran scan penuh. Kembalikan jumlah alert terkirim., Scanner

### Community 30 - "Auto-Trade Balance & Holding"
Cohesion: 0.31
Nodes (9): balances(), held_pairs(), holding(), on_new_pump(), params(), Saldo coin (bebas + hold) dari `getInfo`, di-cache singkat.      Cache-nya pende, True bila coin `pair` sedang dipegang di atas ambang debu.      `price` dipakai, Simbol coin yang saldonya di atas debu (untuk panel dashboard).      Tanpa `pric (+1 more)

### Community 31 - "FOMO Auto-Buy Flow"
Cohesion: 0.25
Nodes (9): is_scanning(), Mulai lacak event pump baru (idempotent selagi pair tsb masih "scanning").     N, start_scan(), target' (bayangan auto_trade) atau 'trailing' (strategi lama)., strategy(), _fomo_auto_buy(), _fomo_history_track(), Mulai lacak tiap pump baru di daftar FOMO (idempotent per pair).      Kembar dar (+1 more)

### Community 32 - "FOMO Position Open/Target"
Cohesion: 0.32
Nodes (8): has_open(), open_position(), Any, Target jual mode "target" — dibaca dari setting **auto_trade yang sama**.      S, Harga jual target dari harga isi beli — rumus yang sama dengan     `auto_trade.t, Buka posisi FOMO baru (idempotent per pair). None bila harga tak valid atau, target_of(), target_params()

### Community 33 - "Win-Rate Performance Summary"
Cohesion: 0.38
Nodes (6): _blank(), performance.py ==============  Evaluasi hasil tiap alert (dari `alert_log`) mema, Ringkasan statistik untuk dashboard / command Telegram., Ringkasan performa versi teks (untuk command Telegram /perf)., summary(), summary_text()

### Community 34 - "Pair Metadata & Rounding"
Cohesion: 0.33
Nodes (6): min_order_idr(), pair_meta(), Metadata satu pair; dict kosong bila tidak dikenal., Minimum nilai order dalam IDR untuk pair ini (`trade_min_base_currency`)., Bulatkan harga ke tick pair (`price_precision`), jatuh ke `price_round`.      Un, round_price()

### Community 35 - "Available Pairs Listing"
Cohesion: 0.33
Nodes (5): _available_pairs(), Semua pair yang tersedia untuk dropdown tambah favorit., Daftar semua pair *_quote yang tersedia (untuk dropdown tambah favorit)., pair_display(), btc_idr' -> 'BTC/IDR'.

### Community 36 - "FOMO Confidence & Context"
Cohesion: 0.33
Nodes (6): fomo_confidence(), _konteks_harian(), pair_volume_24h(), Volume 24 jam (IDR) pair, 0.0 bila belum pernah ter-fetch., Satu baris konteks dari summary harian coin ini (`daily_summary`).      Menjawab, Tier keyakinan sinyal FOMO berdasar likuiditas pair.      Efek terukur jauh lebi

### Community 37 - "Exe Launcher Entrypoint"
Cohesion: 0.50
Nodes (4): main(), _open_browser(), launcher.py ===========  Entrypoint untuk versi *standalone .exe* (di-build deng, Optional Dependency Groups (Drive Sync, PyInstaller)

### Community 38 - "Logging Setup"
Cohesion: 0.50
Nodes (5): Logger, get_logger(), Konfigurasi root logger sekali saja (file + console)., Kembalikan child logger dari namespace 'ews'., setup_logging()

### Community 39 - "Credential Configuration Check"
Cohesion: 0.50
Nodes (4): configured(), True bila key & secret tersedia. Dipakai sebagai gate sebelum apa pun., Buang cache kredensial & baca ulang (dipakai tombol dashboard setelah     file d, reload_credentials()

### Community 40 - "API Error Type"
Cohesion: 0.50
Nodes (3): IndodaxAPIError, Balasan `success: 0` dari TAPI, atau kegagalan transport., RuntimeError

## Knowledge Gaps
- **1 isolated node(s):** `Graphify knowledge graph of the codebase`
  These have ≤1 connection - possible missing edges or undocumented components.
- **4 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `CLAUDE.md — Project Guidance` connect `Static Config & Anti-Spam Cache` to `Runtime Settings & Dashboard API`, `Backtesting & Ablation`, `Engine Scan Orchestration`, `Alert History & P&L Simulation`, `Private API Client & Credentials`, `Daily Summary Aggregation`, `Auto-Trade Config & Headless Entry`, `FOMO Pump History Tracking`, `Telegram Bot Commands`, `Transaction Costs & Paper Trading`, `Auto-Trade Execution`, `Signal Scoring & Gating`, `Technical Indicators`, `Google Drive Cloud Sync`, `FOMO Trade Simulator`, `Indodax Public API Client`, `Paper Trade Aggregation`, `Alert Anti-Spam Cache`, `Output Directory Migration`, `Manual Price Alerts`, `Alert Cache & Telegram Notify`, `Scan Loop & Evaluation`, `Win-Rate Performance Summary`, `Exe Launcher Entrypoint`?**
  _High betweenness centrality (0.279) - this node is a cross-community bridge._
- **Why does `Engine` connect `Engine Scan Orchestration` to `Runtime Settings & Dashboard API`, `Static Config & Anti-Spam Cache`, `FOMO Position Summary`, `Alert Cache & Telegram Notify`, `Scan Loop & Evaluation`?**
  _High betweenness centrality (0.116) - this node is a cross-community bridge._
- **Why does `format_idr()` connect `FOMO Position Summary` to `Runtime Settings & Dashboard API`, `Engine Scan Orchestration`, `Auto-Trade Config & Headless Entry`, `FOMO Pump History Tracking`, `Telegram Bot Commands`, `Auto-Trade Execution`, `Static Config & Anti-Spam Cache`, `Signal Scoring & Gating`, `Auto-Trade Order Placement`, `FOMO Trade Simulator`, `Market Snapshot & Movers`, `Paper Trade Aggregation`, `FOMO Alert Formatting`, `Manual Price Alerts`, `Order Book Depth & Liquidity`, `FOMO/Paper Trade Shared Params`, `Auto-Trade Balance & Holding`, `FOMO Auto-Buy Flow`, `FOMO Position Open/Target`?**
  _High betweenness centrality (0.085) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `Engine` (e.g. with `Scanner` and `TelegramNotifier`) actually correct?**
  _`Engine` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Are the 2 inferred relationships involving `Scanner` (e.g. with `Engine` and `TelegramNotifier`) actually correct?**
  _`Scanner` has 2 INFERRED edges - model-reasoned connections that need verification._
- **What connects `Graphify knowledge graph of the codebase` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Runtime Settings & Dashboard API` be split into smaller, more focused modules?**
  _Cohesion score 0.05925925925925926 - nodes in this community are weakly interconnected._