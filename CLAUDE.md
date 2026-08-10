# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

**Indodax Early Warning System (EWS)** — a 24/7 Python service that scans **all IDR
pairs** on Indodax's public API (no API key), computes multi-timeframe technical
indicators, scores each pair, and pushes strong BUY/SELL alerts to **Telegram**.
Ships with an optional Flask **web dashboard** for control + monitoring.

Python **3.12+**. On this machine the working interpreter is the **`py`** launcher
(the bare `python` resolves to an unrelated uv tool env without the deps).

## Commands

```bash
py -m pip install -r requirements.txt   # install deps
py main.py                              # headless mode (no UI, scans continuously)
py webapp.py                            # web dashboard at http://127.0.0.1:8000
```

Run **either** `main.py` **or** `webapp.py` (or the `.exe`), never two at once (double scan).
Stop with `Ctrl+C`. Logs stream to `out/log/app.log` (rotating).

**Sync folder:** `G:\My Drive\ews-sync` — the local Google Drive Desktop sync folder that
hosts the deployed `ews.exe` plus its runtime files (`settings.json`, `out/`). It is a plain
synced folder on disk, distinct from the Google Drive **API** sync driven by `cloud_sync.py`
(service account, `GDRIVE_FOLDER_ID`, only `settings.json`/`alert_history.json`) — the two
mechanisms overlap in *what* they sync but not *how*.

**Where to actually read/edit from, as Claude:**
- **`settings.json`** — read/edit the copy in the **repo root**, not the one under the sync
  folder. `settings_store._load()` calls `cloud_sync.pull()` automatically on import, so the
  repo-root copy is refreshed from the same Drive API source the running instance pushes to —
  no need to open the `G:\` copy or inspect the running `ews.exe` to know current settings.
- **Logs / `out/`** (`app.log`, `alert_history.json`, `fomo_scan_history.json`, etc.) — read
  from **`G:\My Drive\ews-sync\out\`**, the deployed instance's actual output. `cloud_sync` only
  syncs `settings.json`/`alert_history.json` (`GDRIVE_SYNC_FILES`) — logs and the rest of `out/`
  are never pulled into the repo root, so the repo's own `out/` reflects whatever *this checkout*
  produced locally (e.g. from a test run), not what the deployed instance is actually doing.

**Standalone `.exe` (Windows, no Python on target):** `build_exe.bat` runs PyInstaller
(`--onefile --noconsole --icon NONE`) over `launcher.py` (spec: `ews.spec`). PyInstaller always
writes to `dist\` first, then the script **moves** the exe to the sync folder above if it
exists (override with `EWS_BUILD_DEST`), else leaves it in `dist\`. Building straight into
the synced folder is what the two-step avoids: Drive can hold a lock on the target and fail the
build after the whole pandas/numpy pass. On a move failure (usually the destination `ews.exe`
still running) the script exits 1 and leaves the fresh build in `dist\` rather than losing it.
Note the runtime files land **next to the exe**, so a Drive-hosted exe syncs `settings.json` and
all of `out/` too — running it from two devices at once produces Drive conflict copies.
Silent-only: double-click and it runs in the background with **no console and no window**, using
the **default Windows exe icon** — the only trace is `ews.exe` in Task Manager, which is also how
you stop it (End Task). There is no `Ctrl+C` path; logs go **only** to `out/log/app.log`. Dashboard at
`http://127.0.0.1:8000` (or set `EWS_OPEN_BROWSER=1`); tune via `EWS_WEB_PORT` / `EWS_WEB_HOST`.
Google Drive sync modules are `--exclude-module`d from the build (offline mode; `cloud_sync`
guards the import and no-ops). Runtime files are written next to the exe:
`settings.json` beside it, everything else under `out/`. `pyinstaller` is in `requirements.txt` (build-only; not needed to run
from source).

There is no test suite; verify changes by running a live scan (`py main.py`) or the
dashboard and watching `out/log/app.log`.

## Output layout (`out/`)

Every file the app **produces** lives under one folder, so the repo root stays clean
and `out/` is the single thing to back up or delete:

```
out/log/     app.log + app.log.YYYY-MM-DD (rotasi tengah malam)
out/alert/   alert_history.json, alert_history_YYYYMMDD.json, *_hourly_backup.json
out/cache/   cache_alerts.json, cache_fomo.json   (state anti-spam)
out/state/   fomo_sim.json, fomo_scan_history.json, paper_trades.json (+ .csv ekspor)
out/daily/   summary harian per coin
```

Paths are defined in the **"Direktori output"** section of `config.py` (`OUT_DIR`,
`LOG_DIR`, `ALERT_DIR`, `CACHE_DIR`, `STATE_DIR`, `DAILY_DIR`), each overridable via
`EWS_*`. Set `EWS_OUT_DIR` to relocate the whole tree.

> **`settings.json` deliberately stays in the repo root**, not in `out/` — it is user
> *config* (Telegram token, chat id, tuning), not output. Wiping `out/` to reset data
> must never take the credentials with it.

**`out_migrate.py`** (leaf module, depends only on `config`) creates those folders and
performs a **one-time move** of legacy root files (`alert_history.json`, `cache_*.json`,
`fomo_*.json`, `logs/`) into `out/`, so upgrading does not reset win-rate history or
simulator state. It is idempotent, never overwrites an existing destination, and never
deletes. It is called from **`utils.setup_logging()`** — the earliest point every
entrypoint passes through, and necessarily *before* the file handler opens
`out/log/app.log` (moving the old `logs/app.log` afterwards would clash with the open
handle). `setup_logging` logs what moved once the logger is up.

## Architecture

Clean **layered DAG — no import cycles** (verified). Data flows one direction:
config/utils at the base, two entrypoints at the top.

```mermaid
graph TD
    launcher[launcher.py<br/>.exe entrypoint] --> webapp
    main[main.py<br/>headless entrypoint] --> scanner
    main --> telegram
    main --> settings_store
    webapp[webapp.py<br/>dashboard entrypoint] --> engine
    webapp --> settings_store
    webapp --> paper_trade
    webapp --> auto_trade
    engine[engine.py] --> scanner
    engine --> settings_store
    engine --> fomo_sim
    engine --> fomo_history
    engine --> paper_trade
    engine --> auto_trade
    main --> paper_trade
    main --> fomo_history
    main --> auto_trade
    auto_trade[auto_trade.py<br/>UANG SUNGGUHAN] --> indodax_api
    auto_trade --> costs
    auto_trade --> settings_store
    indodax_api[indodax_api.py<br/>API PRIVAT/TAPI] --> utils
    scanner -.-> fomo_history
    paper_trade[paper_trade.py] --> fomo_sim
    paper_trade --> costs
    paper_trade --> utils
    scanner[scanner.py] --> indicator
    scanner --> cache
    scanner --> telegram
    scanner --> daily_summary
    scanner --> costs
    scanner --> radar
    fomo_sim --> costs
    daily_summary[daily_summary.py] --> utils
    telegram[telegram.py] --> settings_store
    fomo_sim[fomo_sim.py] --> settings_store
    fomo_history[fomo_history.py] --> settings_store
    subgraph shared [Shared foundation]
        utils[utils.py]
        config[config.py]
        costs[costs.py]
        settings_store[settings_store.py]
        out_migrate[out_migrate.py]
    end
    scanner --> utils
    indicator[indicator.py] --> config
    cache[cache.py] --> utils
    radar[radar.py] --> config
    radar --> utils
    settings_store --> config
    utils --> config
    utils --> out_migrate
    out_migrate --> config
    engine --> utils
    webapp --> utils
    fomo_sim --> utils
    fomo_history --> utils
```

**Dependency order (leaf-first):**
`{config, costs} → out_migrate → utils → {indodax_api, cloud_sync, radar} → settings_store → telegram → indicator → cache → daily_summary → scanner → {fomo_sim, fomo_history} → {paper_trade, auto_trade} → engine → {webapp, main} → launcher`
(`radar` duduk di tier leaf bersama `indodax_api`/`cloud_sync`: hanya `config` + `utils`, dan
sengaja **tidak** mengimpor `settings_store` — gate on/off-nya dibaca `scanner` lewat
`module_enabled("radar")`, bukan di dalam radar, supaya modulnya tetap fungsi murni atas dua
snapshot dan bisa diuji tanpa file settings.)
(`indodax_api` duduk sejajar `cloud_sync`/`settings_store` — ia hanya butuh `config` + `utils` dan
sengaja **tidak** membaca `settings_store` maupun `cloud_sync`, supaya kredensial tidak punya jalur
apa pun menuju file yang tersinkron ke Drive. `cloud_sync` sendiri juga leaf tier (cuma `config` +
`utils`); `settings_store` dan `alert_log` mengimpornya untuk push/pull `settings.json`/
`alert_history.json` ke Google Drive — `indodax_api` sengaja tetap di luar rantai itu. `auto_trade`
sejajar `paper_trade` dan sengaja **tidak** mengimpor
`fomo_history`: uji "new entry" dilakukan pemanggilnya (`engine`/`main`), sehingga
`auto_trade` tetap murni eksekutor — kebijakan *kapan* beli ada di satu tempat yang terlihat,
dan modul yang mengirim order bisa diuji tanpa menyeret state riwayat pump.)
(`fomo_sim` and `fomo_history` each depend only on `config`/`costs`/`utils`/`settings_store`, sit at the same tier, and don't depend on each other; `engine` & `main` drive both — no cycles. **`costs` is a true leaf** — it imports nothing from the repo, not even `config`, reading its two tariffs straight from env, so any module may use it without creating a tier. `paper_trade` sits one tier *above* `fomo_sim` because it reuses `eval_exit()`/`params()`; `fomo_sim` must never import it back.)

### Shared modules (import fan-in)

| Module | Imported by | Role |
|---|---|---|
| **config.py** | 8 (everything) | Static defaults, all env-overridable (`EWS_*`). Import-time constants. |
| **utils.py** | 6 | Logging setup, retrying HTTP session, IDR number formatting, pair↔symbol. |
| **out_migrate.py** | 1 (`utils`) | Buat folder `out/*` + migrasi satu kali file lama dari root. Idempoten, tidak menimpa, tidak menghapus. |
| **radar.py** | 1 (`scanner`) | **Pra-saring SELURUH pasar** dari satu payload `summaries` yang `Scanner` sudah fetch tiap scan (nol request tambahan): simpan snapshot sebelumnya, kurangkan, dapat delta harga+volume untuk ~500 pair sekaligus. Mempromosikan pair yang sedang bergerak ke scan penuh siklus itu juga. **Tidak pernah mengirim alert** — delta 60 detik atas `last` terlalu berisik untuk jadi sinyal (satu order kecil di buku tipis menggerakkannya beberapa persen); yang murah di sini cakupannya, bukan kualitasnya, jadi keputusan tetap di indikator atas candle. Leaf tier: `config` + `utils` saja. |
| **cloud_sync.py** | 2 (`settings_store`, `alert_log`) | Sinkronisasi opsional ke **Google Drive** lewat *service account*, supaya `settings.json` dan `alert_history.json` (`config.GDRIVE_SYNC_FILES` — bukan seluruh `out/`) punya satu sumber data di banyak device. `pull(name, path)` unduh sekali saat startup (blocking, sebelum pemanggil memuat filenya); `push(name, path)` menandai file "kotor" dan dijadwalkan upload lewat thread latar dengan *debounce* (`GDRIVE_PUSH_DEBOUNCE`, beberapa save beruntun jadi satu upload) supaya tidak memblokir Flask/engine; `flush()` paksa unggah sisa yang tertunda saat shutdown (`atexit`). **Aman-gagal**: library `google-api-python-client` belum terpasang, `GDRIVE_FOLDER_ID` kosong, atau kredensial hilang → `available()` False dan semua fungsi jadi no-op, aplikasi tetap jalan pakai file lokal. Leaf tier: hanya bergantung `config` + `utils`, sengaja tidak pernah pada `settings_store` (pemanggil utamanya) untuk menghindari cycle. Diasumsikan satu instance berjalan pada satu waktu (aturan yang sama dengan `main.py` vs `webapp.py`), jadi tidak ada penulisan cloud yang bertabrakan. |
| **costs.py** | 5 (`fomo_sim`, `paper_trade`, `scanner`, `webapp`, `backtest` via `BTConfig`) | **Model biaya transaksi** — fee bursa dua sisi + spread. Satu-satunya sumber kebenaran "berapa yang benar-benar sampai ke kantong". Leaf: hanya bergantung env, bahkan tidak pada `config`. |
| **settings_store.py** | 5 | **Runtime** config (`settings.json`): token/chat/interval/enabled + favorites, timeframes, log_lines, FOMO, confirmed_only, **FOMO-sim** (`fomo_sim_*`: auto-buy/**auto-sell**/modal/interval + exit-strategy tunables), **FOMO history** (`fomo_scan_keep_hours`: how long, in hours, every detected pump keeps being tracked for the history/chart panel; `fomo_takeout_button`: show/hide the per-row **Take Out** button in that panel — UI only, tracking and the `/fomotakeout` Telegram command are unaffected), **seleksi alert FOMO** (`fomo_gate_liquidity`, `fomo_alert_core_only`, `fomo_alert_min_price`/`fomo_alert_max_price` — menahan KIRIM, bukan deteksi), mutes, price_alerts, presets, **auto-trade** (`auto_trade_*`: master/buy/sell/dry-run switches + margin, modal, order type, dust threshold, dan saringan beli `min_price`/`max_price`/`min_vol_idr`/`max_spread_pct` — **never** the API key), and **`modules`** (per-panel on/off). Mutable from UI; `module_enabled(name)` gates both backend work and panel visibility; `reset_defaults()` restores tuning fields but keeps token/chat/enabled. |

> Two config layers, do not confuse them: **`config.py`** = static defaults read once at
> import. **`settings_store.py`** = live values editable at runtime via the dashboard.
> `TelegramNotifier` and `engine` read the store *live*, so UI edits take effect on the
> next scan without restart.

### Module responsibilities

- **config.py** — all tunables (thresholds, timeframes, indicator periods, endpoints).
- **utils.py** — `setup_logging`, `build_session` (retry+timeout), `format_idr`, `pair_to_symbol`.
- **indicator.py** — pure pandas/numpy indicators → `IndicatorSnapshot` dataclass. No I/O, no `ta` dependency (computed manually for version stability).
- **cache.py** — `AlertCache`, thread-safe anti-spam JSON (`out/cache/cache_alerts.json`): same direction not re-sent within cooldown unless direction flips.
- **telegram.py** — `TelegramNotifier`, sends via raw HTTP; resolves token/chat live from `settings_store`.
- **scanner.py** — the core. `IndodaxClient` (fetch tickers + candles + `summaries`), scoring (`_score_snapshot`), gating (`_gate_failures`/`_passes_level1_gates`), trade plan, `format_alert`, `Scanner.scan_once` (full, parallel `ThreadPoolExecutor`), `Scanner.scan_favorites` (fast cadence over a small pair list, shares the anti-spam cache), and `market_snapshot`/`available_pairs` (price/%change/volume for the favorites panel, short-cached). `Signal.to_row()` serializes a signal for the dashboard; `Signal.kind()` names the detector that fired it (feeds `alert_log`).
  **`Scanner._select_scan_pairs()` menyusun universe tiap siklus** dari tiga jalur: tier **inti** (vol ≥ `MIN_QUOTE_VOLUME_24H`, discan tiap siklus), **promosi radar** (jalur cepat, pair yang bergerak sekarang), dan **giliran tier luas** (`SCAN_EXTENDED_SLICE` pair per siklus, jaring pengaman untuk yang menanjak terlalu pelan hingga tak pernah tersorot radar). Selain `_detect_fomo`, ada `_detect_fomo_early` dan `_detect_accumulation`; `_mark_prealerts()` membandingkan skor antar-scan dan hanya dipanggil dari scan penuh (`track_scores=True`) — scan favorit punya cadence sendiri dan akan memalsukan rentetannya.
- **engine.py** — `Engine`: background thread running the full scan on the toggle + interval **and** a separate faster favorites cadence; caches JSON-ready `last_signals`/`last_fav_signals` snapshots for the UI.
- **main.py** — headless entrypoint (`schedule`: full scan on `INTERVAL_SCAN` + favorites on `favorites_interval`, favorites read live from `settings_store`; graceful shutdown). Also drives `fomo_history` (`_fomo_history_track` after each scan + `_safe_fomo_history_tick` on the fast cadence) — the twin of `engine._maybe_track_fomo_history`/`_do_fomo_history`. Both halves are required together: the tracker supplies the entry price the pump alert quotes, the tick is what ever closes an event, and a tracker without a tick leaves records "scanning" forever so stale entries leak into later alerts.
- **webapp.py** — Flask dashboard + REST API, self-contained HTML/CSS/JS. Routes: `/api/status`, `/api/settings` (GET/POST), `/api/settings/reset`, `/api/toggle`, `/api/signals`, `/api/favorites` (GET/POST), `/api/logs`, `/api/movers`, `/api/depth`, `/api/performance`, `/api/simulation`, `/api/fomo_sim` (GET/POST buy·sell·clear), `/api/fomo_history` (GET summary, POST clear/take_out/restore), `/api/auto_trade` (GET summary, POST sell_now/place_sell/cancel_sell/clear/reload_cred — **deliberately no `buy` action**, since a manual buy button would make the module's single rule "buy only on new entry" untrue), `/api/history`, `/api/history.csv`, `/api/price_alerts` (GET/POST), `/api/presets`. Starts the `Engine` and the `BotCommander`.
- **launcher.py** — thin entrypoint for the PyInstaller `.exe`: `chdir` to the exe folder (so runtime files persist), guards missing stdout/stderr under `--noconsole`, then runs `webapp.app`.
- **alert_log.py** — persistent JSON history of every **sent** alert (`out/alert/alert_history.json`, capped `ALERT_LOG_MAX`). Backs both the dashboard History table (+CSV export) and performance tracking; stores raw entry/SL/TP and a mutable outcome `status` (open→tp1/tp2/tp3/sl/expired).
- **performance.py** — evaluates open alerts against current `last` price each scan (TP1-first = win, SL-first = loss, else expired after `PERF_EXPIRE_HOURS`) → **win-rate** summary per level & FOMO. `summary_text()` feeds Telegram `/perf`.
- **simulation.py** — per-coin **P&L simulation** from alert history, **spot long-only inventory model**: walks each coin's alerts chronologically — a `BUY` opens a long at its entry, a `SELL` realizes P&L `(sell−buy)/buy` **only while holding** (a SELL with no open position is skipped — spot can't short; counted in `skipped_sell`). Rp 1M/coin, compound. Backs the dashboard "Simulasi P&L" panel. No real orders.
- **fomo_sim.py** — **FOMO trade simulator**, two exit strategies via `fomo_sim_strategy`. **`"target"` (default) is a fake-money shadow of `auto_trade`**: buy each new-entry pump with no open position, sell at `entry_fill × (1+margin)`, **no SL and no time cap**. Margin, basis and modal are read from the **same `auto_trade_*` settings** — deliberately not its own knobs, because a shadow with separate tuning quietly measures a different strategy than the one you think you are testing; and it does *not* import `auto_trade`, so the "only one module can place orders" property stays easy to prove (data is shared, not code). Exit is priced as **maker (fee 0%)** and fills **at the target price**, not at the tick that crossed it — a resting limit order never captures the overshoot. `FOMO_SIM_MIN_PRICE` is skipped in this mode since `auto_trade` has no such filter; screening out cheap coins would hide exactly the bot's worst cases. **`"trailing"`** is the legacy strategy (ceiling TP → hard SL → trailing-stop-from-peak via `effective_trail` → time cap).
  **Strategy dispatch lives in `tick()` only, and `eval_exit()` always means trailing** regardless of mode — it is consumed by `performance.py`, `paper_trade.py`, `backtest.py` and `run_ablation.py`, so changing its meaning would shift historical win-rate and every ablation result without one line changing in those modules. Each position freezes its own `strategy`/`target`/`exit_maker` at open, so switching modes never re-judges old positions under new rules. Execution of that exit is gated by `fomo_sim_auto_sell` (default ON, `EWS_FOMO_SIM_AUTO_SELL`): OFF still tracks price/peak/ticks but never closes — only the dashboard "Jual" button (`close_manual`) does. The gate lives in `tick()` only, so `performance.py`, which reuses `eval_exit()` to resolve FOMO alerts, is unaffected. All simulated money — no real orders. `summary()` feeds the dashboard panel; `format_close()` feeds the Telegram sell notice. Engine/main drive the cadence + auto-buy; webapp exposes `/api/fomo_sim` (GET summary, POST buy/sell/clear).
- **costs.py** — **model biaya transaksi**, leaf mutlak (tidak mengimpor apa pun dari repo). `fee_pct`, `fill_price`, `spread_cost_pct`, `round_trip_pct`/`net_pct` (ruang persen, untuk backtest), `round_trip()` (eksak dalam rupiah, untuk UI), `breakeven_pct()`. **Spread dibayar per sisi yang MENYEBERANGI buku, bukan otomatis dua sisi**: order taker mengambil harga lawan (bayar setengah spread), order maker menaruh harga sendiri dan terisi tepat di situ (nol). Jadi `exit_taker=False` berarti bebas fee *dan* bebas spread di sisi jual. Default `entry_taker=exit_taker=True` tidak berubah (satu spread penuh), jadi seluruh angka historis tetap sama; yang berubah cuma strategi "beli market, jual limit" — dan di sana selisihnya besar: pada spread 3% dengan target 10%, model lama menghitung +8,0% bersih padahal yang benar +9,7%. Default tarif spot IDR Indodax: taker 0,3%, maker 0% (`EWS_FEE_TAKER_PCT`/`EWS_FEE_MAKER_PCT` — **verifikasi untuk akunmu**). Model spread: harga acuan (`last`) diperlakukan sebagai ~mid, tiap sisi bayar setengah spread → pulang-pergi = satu spread penuh. **Tidak** memodelkan slippage ukuran order maupun gerak harga sinyal→eksekusi; keduanya menambah biaya, jadi angka modul ini tetap sisi optimis. Alasan modul ini ada: sebelumnya P&L dihitung kotor di tiga tempat dengan asumsi berbeda, dan untuk trade 30 menit yang cuannya ±2%, biaya bukan koreksi kecil — ia membalik tanda.
- **paper_trade.py** — **paper-trading log FOMO**: catat **setiap** pump terdeteksi seolah dibeli Rp 1 jt, resolusikan dengan `fomo_sim.eval_exit()` (strategi exit yang sama persis), lalu hitung P&L **bersih** lewat `costs`. Tanpa order, tanpa alert, tanpa uang. Mengisi irisan yang hilang di antara dua modul FOMO lain: `fomo_sim` hanya melacak yang kamu **pilih** beli (bias pilihan, n kecil), `fomo_history` melacak semua pump tapi tidak pernah mengambil keputusan exit (tidak menghasilkan P&L). Sengaja **juga merekam pump yang ditolak filter** (`blocked_by`: "spread"/"depth") — kalau cuma yang lolos yang dicatat, efek filter itu tidak akan pernah bisa diukur; `summary()` memisahkan keduanya supaya jawabannya berupa selisih, bukan pendapat. Agregat dipotong per tier likuiditas / spread / besar pump / alasan exit / jam WIB. State `out/state/paper_trades.json` (cap `PAPER_MAX`=5000, **tanpa tick harga** supaya ribuan record tetap ringan), ekspor `export_csv()`. Dikendalikan engine **dan** `main.py` headless — sampel yang cuma terkumpul saat dashboard kebetulan terbuka bukan sampel yang bisa dipercaya. `/api/paper_trade`, `/api/paper_trade.csv`, Telegram `/paper`.
- **fomo_history.py** — **pump history/chart**, independent of `fomo_sim`: records price + 24h volume for **every** pair that triggers `is_fomo`, bought or not, starting at detection (`start_scan`, idempotent per pair while already "scanning") and updating on the same fast cadence as `fomo_sim` (`tick`) until `fomo_scan_keep_hours` (settings) elapses, then the record flips to "done" (kept until cleared). Tracks entry/low/high/last plus `peak_vol_idr` and its timestamp — pure observation, no buy/sell decision. State in `out/state/fomo_scan_history.json`. `take_out()` closes one event early by hand; `restore()`
undoes exactly that — it puts the record back to "scanning" **until the original `keep_until_ts`**, so a
take-out costs the observation window it consumed and never buys extra time. It refuses when the window
already expired (`tick()` would just close it again), when the event finished normally rather than by
take-out, and when a newer pump for the same pair is already scanning — two "scanning" records for one
pair would make `entry_of()` ambiguous. `_row()` exposes `can_restore` so the dashboard only offers the
button where it would work. `summary()` feeds the dashboard "Riwayat Pump" panel (entry/low/high/peak-volume table + dual price+volume sparkline per event); webapp exposes `/api/fomo_history` (GET summary, POST clear/take_out/restore). `entry_of(pair)` returns the still-"scanning" entry price and is read by `scanner.format_fomo_alert` — via a **function-local** import, so `scanner` does not pull `fomo_history` at import time and the module tier order above stays as documented. Repeat alerts for one pump therefore quote how far price has run since first detection; when the pair is not in the list (first alert) entry is simply the current price.
- **daily_summary.py** — **rekap harian per coin + tick per jam**, satu file per coin di `out/daily/<SYMBOL>.jsonl` (satu baris = satu hari SELESAI, batas hari WIB). Sumbernya candle **1 jam `history_v2` yang sudah di-fetch tiap scan** sebagai `TREND_TF` → nol request tambahan dan, yang penting, **backfillable**: app mati 3 hari, scan berikutnya mengisi lubangnya sendiri (`CANDLE_LOOKBACK`=320 bar 1j ≈ 13 hari jangkauan). Karena itu file-nya cuma *cache dari sesuatu yang bisa dibangun ulang* — hapus `out/daily/` dan isinya kembali dalam beberapa scan. Kontras dengan `fomo_history.py`, yang tiap tick-nya pengamatan live tak terulang. Append-only (hanya hari immutable yang ditulis; hari berjalan tidak pernah dipersist), jadi tidak ada rewrite di tengah tulis; satu baris rusak tidak membuang seluruh riwayat. `ingest(pair, df_1h)` dipanggil `analyze_pair` **sebelum** semua early-return, jadi **setiap pair yang discan** terekam — bukan cuma yang jadi sinyal. `baseline(pair)` → median volume harian, range harian khas, p95 |perubahan| harian & **p95 gerak per jam** (angka yang bikin "+6%" punya arti berbeda di BTC vs altcoin tipis); None bila < `DAILY_MIN_DAYS` hari. Hari dengan jam < `DAILY_MIN_HOURS` disimpan tapi tidak dipakai baseline (hari tepi lookback selalu terpotong). **Pure terhadap jaringan**: candle disuapkan `scanner` — kalau modul ini fetch sendiri, `daily_summary → scanner` akan membentuk cycle.
- **indodax_api.py** — **klien API PRIVAT Indodax (TAPI)**, satu-satunya modul yang memakai kredensial dan bisa memindahkan uang. `POST /tapi`, header `Key` + `Sign` = HMAC-SHA512 atas body form-encoded; body dirakit **sekali** sebagai string dan string itu juga yang ditandatangani (meng-encode ulang lewat `requests` bisa mengubah urutan/escaping dan mematahkan tanda tangan). `timestamp` milidetik dipaksa monoton naik — dua order pada milidetik yang sama ditolak sebagai replay. `balances()` **menjumlahkan `balance` + `balance_hold`**: begitu limit sell terpasang, coin pindah ke hold dan `balance` jadi 0, dan tanpa penjumlahan itu bot akan mengira coin sudah lepas lalu membelinya lagi. Metadata pair (tick harga, presisi qty, minimum order) diambil dari endpoint **publik** `/api/pairs` dan di-cache — harga dibulatkan ke **atas** (jangan diam-diam memotong target margin), qty ke **bawah** (menjual lebih dari yang dimiliki pasti ditolak). Kredensial: env → `indodax_api.json`, **tidak pernah** `settings.json`.
- **auto_trade.py** — **auto-trade uang sungguhan**. Aturannya: pump yang coin-nya **belum dipegang** → beli → pasang **limit sell GTC** di `harga_beli × (1+margin)` (default +10%). *Pump mana* yang memenuhi syarat ditentukan `auto_trade_repeat_buy` (default **OFF**): OFF = hanya **new entry** (pair belum punya event "scanning" di `fomo_history`), satu pembelian per pump; ON = tiap deteksi boleh membeli, dan yang membatasi hanya guard `holding()` — jadi polanya beli → target terisi → boleh beli lagi. Terukur pada 165 alert 4-10 Ags 2026 (saringan 300-1500/spread≤2,0/depth≥20jt, modal Rp100rb, target +10%, biaya penuh): OFF 35 beli → **+Rp30.910**, ON 63 beli → **+Rp165.058**, dengan posisi menggantung nyaris sama (9 vs 11) karena alert susulan justru muncul saat pump memang sedang berjalan — hit +10% per notifikasi naik dari 64,3% (alert ke-1) ke 89,6% (alert ke-5+). ⚠️ Angka itu dari **7 hari pasar naik**; struktur P&L-nya rapuh secara bawaan (untung dibatasi +10%, rugi tidak dibatasi), dan bila win-rate turun ~81% → ~70% totalnya berbalik negatif. Stop-loss sudah diuji dan **memperburuk** (SL 10% → −Rp40.820, SL 15% → −Rp68.522), karena coin-coin ini gerak hariannya 26-28% sehingga stop ketat cuma memanen derau — itu membenarkan desain "tanpa SL" di bawah, bukan membatalkannya. Limit sell yang menggantung terisi sebagai **maker → fee 0%**, jadi biayanya hanya fee beli taker 0,3% + spread beli. **Tidak ada stop-loss, time-cap, maupun batas jumlah posisi** — keputusan sadar pemilik sistem: kalau target tak tersentuh, order dibiarkan menggantung sampai dijual manual. Guard tunggalnya "sudah pegang coin ini?", dan jawabannya dibaca dari **saldo Indodax**, bukan `auto_trade.json` — state lokal bisa hilang (reset `out/`), basi (app mati setelah order terkirim), atau bercabang (dua device via folder Drive yang sama), dan tiap mode gagal itu berakhir dengan membeli coin yang sudah dipegang. Saldo bursa tidak punya mode gagal itu, dan ikut menangkap coin yang dibeli manual dari aplikasi Indodax. **Fail-closed**: saldo tak terbaca → tidak beli (menganggap "berarti belum pegang" persis membalik arti guard-nya saat kita paling buta). Bila balasan order tidak memuat jumlah isi, qty diambil dari **saldo coin sesungguhnya** — sah justru karena guard-nya menjamin saldo sebelumnya di bawah ambang debu; kalau saldo pun nol, order dicatat sebagai **orphan** dan ditampilkan di dashboard, bukan didiamkan di log. Ambang debu (`auto_trade_dust_idr`) mencegah sisa receh memblokir satu pair selamanya. `auto_trade_dry_run` **default ON**: semua keputusan dihitung & dicatat, nol order terkirim.
- **price_alert.py** — user-defined manual price alerts ("XRP ≥ 10.000"), stored in `settings_store.price_alerts`, checked vs summaries each scan, one-shot (re-arm from UI). Independent of scoring.
- **bot_commands.py** — `BotCommander`: Telegram **two-way** control via `getUpdates` polling thread. Commands: `/status /perf /favorites /movers /fomo /paper /fomohistory /fomotakeout /autotrade /apihealth /modules /alerts /alert /delalert /pause /resume /scan <pair> /mute <pair> [dur] /unmute /mutes /help`. Only responds to the configured `chat_id`. Providers (status/scan/favorites/movers) injected by engine (webapp) or built inline (headless). Replies longer than Telegram's ~4096-char `sendMessage` limit are split on line boundaries (`_split_message`) and sent as multiple messages — previously `/fomo` (which concatenates `fomo_sim.status_text()` + `fomo_history.status_text()`) could silently fail to send once enough open positions/active pumps pushed it over the limit, since the HTTP 400 from Telegram was only logged as a warning, never surfaced to the user.

**Feature map (new):** **radar pasar** (`radar.py` — pra-saring ~500 pair dari `summaries` yang sudah di-fetch, nol request tambahan; mempromosikan pair yang bergerak ke scan penuh) · **universe scan diperluas** (`SCAN_MIN_VOLUME_IDR` + tier inti/luas bergilir — menutup blind spot 43% pump di coin bervolume kecil) · **peringatan pump dini** (`is_fomo_early`, +3%/2×, kanal terpisah dari `is_fomo`) · **deteksi akumulasi pra-pump** (`_detect_accumulation` — volume masuk, harga belum gerak; satu-satunya detektor yang bisa berbunyi sebelum harga bergerak; **notifikasi Telegram default MATI**, lihat `accum_notify`) · **pra-alert watchlist menanjak** (`_mark_prealerts` — 99% deteksi awal dulu berhenti di dashboard) · **auto-trade uang sungguhan** (`auto_trade.py` + `indodax_api.py` — beli tiap pump new entry yang belum dipegang, limit sell maker di +10%; dry-run default ON) · cost-aware P&L (`costs.py` — fee + spread, net is the headline number everywhere) · paper-trading log (`paper_trade.py` — every pump recorded with full costs, incl. the ones filters rejected) · **seleksi alert FOMO di lapisan kirim** (`fomo_gate_liquidity` + `fomo_alert_core_only` + band `fomo_alert_min/max_price` — deteksi tetap penuh, jadi pump yang ditahan tetap terekam & terukur; 37,3% → 85,7% hit +10% pada 7–10 Ags) · **saringan beli terpisah di `auto_trade`** (`auto_trade_min/max_price`, `auto_trade_min_vol_idr`, `auto_trade_max_spread_pct` — knob sendiri karena gate alert tidak menahan pembelian) · liquidity verdict reported inside the FOMO warning (spread · depth · breakeven) · exit-geometry sweep (`run_ablation.py --grid`) · FOMO/pump detector · watchlist (level 0) · favorites fast cadence · win-rate tracking + alert history/CSV · two-way Telegram bot + per-pair mute · Top Movers 24h · order-book liquidity lookup · RSI divergence in scoring · manual price alerts · confirmed-only mode · threshold presets · position-sizing calculator · browser notifications+sound · signal filter/search · daily summary · heartbeat stall alert · API error metrics · **FOMO trade simulator** (buy a pump → track every ~10s → auto-sell via trailing-stop-from-peak for max profit) · **FOMO pump history/chart** (`fomo_history.py` — tracks price+volume of every detected pump for `fomo_scan_keep_hours` hours regardless of buy decision; entry/low/high/peak-volume table + sparkline chart) · **summary harian per coin** (`daily_summary.py` — rekap harian + tick per jam dari candle 1j, backfillable, satu file per coin; `baseline()` menyuplai konteks per-coin ke `format_alert`/`format_fomo_alert` lewat `_konteks_harian`) · **per-segment enable/disable** (`settings.modules` — off = feature stops + panel hidden, gated in scanner/engine/webapp).

**Signal levels (`Signal.level`):** `2` EXTREME (`score ≥ LEVEL2_SCORE`), `1` URGENT
(`score ≥ LEVEL1_SCORE`, both pass **all** Level-1 gates → sent to Telegram), `0` **watchlist**
(`score ≥ WATCH_SCORE` but below alert threshold or failing some gate → shown on the dashboard
only, **never** sent to Telegram). `failed_gates` lists which gates a watchlist candidate missed.

### Core abstractions (most-connected nodes)

`analyze_pair()`, `Scanner`, `TelegramNotifier`, `AlertCache`, `IndicatorSnapshot`,
`compute_indicators()`, `IndodaxClient`, `Engine`. `Scanner` and `analyze_pair()` are the
cross-cutting bridges — most data flows through them.

## Conventions & constraints

- **Public endpoints only — except `indodax_api.py`.** Every scanning, pricing, and
  analysis path uses Indodax's public API with no key. The single exception is
  `indodax_api.py` (private TAPI: `getInfo`/`trade`/`getOrder`/`cancelOrder`), used only by
  `auto_trade.py`. Keep it that way: **`auto_trade.py` is the only module that calls
  `indodax_api.trade()`**, so `grep -n 'indodax_api\.trade' *.py` is the complete audit of
  every code path that can place an order. (`webapp.py` also imports `indodax_api`, but only
  for `configured()`/`credential_source()`/`reload_credentials()` — status display, no order
  methods; keep it that way.) Do not add authenticated calls anywhere else, and do not import
  `indodax_api` from `scanner`, `engine`, or any analysis module — engine reaches trading
  through `auto_trade` only.
  `withdrawCoin` is never called; the API key is meant to carry **view + trade** permission
  and nothing else.
- **API credentials never go in `settings.json`.** That file is uploaded to Google Drive by
  `cloud_sync` (`config.GDRIVE_SYNC_FILES`), so a secret placed there is copied to third-party
  storage and kept in its backups. `indodax_api.py` reads `EWS_INDODAX_KEY`/`EWS_INDODAX_SECRET`
  or a gitignored `indodax_api.json` that is not in the sync list.
- **`is_fomo` bukan label — ia sakelar.** Menyalakannya memicu `auto_trade` (**uang sungguhan**),
  `fomo_history.start_scan()`, auto-buy `fomo_sim`, `paper_trade`, dan `FOMO_BLOCK_BUY`, sementara
  `backtest.py` mereplikasi ambang `_detect_fomo` untuk mendefinisikan entry set tiap ablation.
  Karena itu **tiga kanal peringatan dini sengaja TIDAK menyentuhnya**: `is_fomo_early`
  (`_detect_fomo_early`, +3%/2×), `is_accum` (`_detect_accumulation`), dan `is_prealert`
  (`_mark_prealerts`) masing-masing punya flag, cache anti-spam, cooldown, dan pemformat sendiri.
  Melonggarkan `_detect_fomo` "supaya alert lebih awal" akan diam-diam membuat bot membeli pump
  setengah matang dan menggeser tiap angka historis tanpa satu baris pun berubah di modul-modul itu.
  Ketiganya saling eksklusif dan diperiksa dari yang paling matang ke yang paling dini, jadi satu
  pair tidak pernah membunyikan dua kanal untuk gerakan yang sama.
- **Deteksi ≠ notifikasi (akumulasi).** `accum_enabled` menggerbangi *deteksi*, `accum_notify`
  (default **MATI**, `EWS_ACCUM_NOTIFY`) menggerbangi *kirim ke Telegram*. Dipisah karena keduanya
  memang dua keputusan dengan biaya berbeda: mengamati gratis, mengganggu tidak — dan kanal ini
  menebak **sebelum** harga bergerak, sehingga "volume masuk + harga diam" terpenuhi terus-menerus
  di ~500 pair tanpa berujung pump. Mode senyap tetap menempuh cooldown dan **tetap menulis
  `AKUMULASI (senyap)` ke `app.log`**; tanpa merekam cooldown, `should_send` selamanya True dan
  tiap scan mencatat ulang pair yang sama. Sengaja **tidak** menulis `alert_log`: file itu riwayat
  alert **terkirim** (dasar win-rate + tabel History), jadi mengisinya dengan yang tak pernah
  dikirim akan menggeser angka-angka itu tanpa satu aturan pun berubah. Kanal senyap juga
  dikeluarkan dari `about_to_send`, supaya tidak menghabiskan satu request depth untuk pesan yang
  toh tidak dikirim.
- **Ambang scan ≠ ambang tradability.** `SCAN_MIN_VOLUME_IDR` (50 jt) menentukan siapa yang
  **diawasi**; `MIN_QUOTE_VOLUME_24H` (500 jt) tetap ambang tier inti + gate likuiditas saat kirim.
  Dulu satu angka merangkap keduanya, dan itulah sebab utama alert telat: terukur 7 Agu 2026,
  **35 dari 503 pair** yang discan, dan **6 dari 14 pump terakhir terjadi di coin yang volumenya
  masih di bawah ambang sebelum pump** (CTSI 36 jt → 1.812 jt, ACE 17 jt → 592 jt, PRCL 13 jt →
  1.343 jt). Coin itu baru masuk universe *karena pump-nya sendiri* menaikkan volume — mustahil
  dialert lebih awal. Menonton tidak berbiaya risiko; menradingkan iya.
- **Kanal dini dikeluarkan dari win-rate headline** (`performance.HEADS_UP_KINDS`). Ketiganya
  berbunyi sebelum syarat alert penuh terpenuhi, jadi mencampurnya akan menggeser angka historis
  tanpa aturan lama berubah — sekaligus menghapus kemampuan menjawab "apakah menambah kanal dini
  itu membantu?", karena pembandingnya ikut bergerak. `alert_log.record(sig, kind=...)` menyimpan
  detektornya; record lama tanpa field `kind` disimpulkan dari `is_fomo` (`performance._kind_of`).
- **Candle fetch**: `history_v2` uses the `tf` param (NOT `resolution`); the old `history`
  (UDF) endpoint returns "OK" and is only a fallback. See `IndodaxClient.fetch_candles`.
- **Resilience**: one pair failing must never abort a scan (`analyze_pair` swallows per-pair
  errors); all HTTP goes through the retrying session with timeouts.
- **Type hints + dataclasses** throughout; keep indicator math pure (no I/O in `indicator.py`).
- **Comments/log messages are in Indonesian** — match that style.
- **Signals repaint by default OFF**: `CONFIRMED_ONLY` defaults to **ON** — the still-forming
  last candle is dropped before computing indicators (no repaint). Live winrate data showed
  repainted signals often reversed the moment the bar closed; can be toggled back off per-run
  via `EWS_CONFIRMED_ONLY=0` or the dashboard for early-warning-at-the-cost-of-repaint behavior.
- **Level-1 gates include an "extended" filter** (`_gate_failures` in `scanner.py`): entries whose
  price is too far from EMA20 (`EXTENSION_ATR_MULT`) or whose RSI is already parabolic in the
  trade's direction (`RSI_CHASE_MAX`/`RSI_CHASE_MIN`) are rejected — targets late/chasing entries.
- **Order book depth check before send**: candidates about to become an alert (level ≥ 1 or FOMO)
  get one on-demand `fetch_depth` call; skipped if spread/depth fail `MAX_SPREAD_PCT`/
  `MIN_ORDERBOOK_DEPTH_IDR` (see `Scanner._run_scan`). Not applied to the full pair scan (cost).
- **Seleksi alert FOMO hidup di lapisan KIRIM, bukan di `_detect_fomo` dan bukan di universe.**
  Empat gate, semuanya live dari `settings_store`, semuanya default ON:
  `fomo_gate_liquidity` (tahan bila `fomo_blocked_by` terisi), `fomo_alert_core_only`
  (hanya vol 24j ≥ `MIN_QUOTE_VOLUME_24H`), dan band `fomo_alert_min_price` /
  `fomo_alert_max_price` (Rp300–800). Deteksi tetap penuh, jadi `fomo_history`,
  `paper_trade` dan riwayat tetap merekam pump yang dibungkam — itulah yang membuat
  efek gate-nya bisa **diukur** belakangan, bukan sekadar dirasakan.
  Alasannya terukur, dan penyebabnya dua perubahan yang bertumpuk: gate likuiditas
  dilepas **4 Ags 2026** (kasus COW/IDR di bawah), lalu universe melebar ~40 → 124/505 pair
  pada **7 Ags**. Sendirian yang pertama nyaris tak terasa — pada 2–3 Ags gate itu cuma
  membungkam 1 alert dari 32, karena universe saat itu sudah likuid seluruhnya. Yang
  merusak adalah urutannya: jaring pengaman dilepas tiga hari sebelum banjir yang
  seharusnya ia tahan datang. Per hari (alert_history + high 24 jam dari candle):
  **2–6 Ags 45/65 pair (69%) tembus +10%, high=0% 1,5% → 7–9 Ags 43/128 (34%), high=0% 30%**
  (p = 3,5e-06; kontrol bar-acak datar di rentang itu, jadi bukan regime).
  Prediktor terkuat adalah **harga coin**, dan batas bawahnya mekanis: di Rp3 satu tick
  = 33%, dan `indodax_api.round_price` membulatkan target jual ke ATAS, jadi limit sell
  "+10%" pada coin Rp3 baru terisi di +33% — dua pertiga coin di bawah Rp10 tercatat
  high persis 0%. Batas atas **murni empiris tanpa mekanisme**; itu yang pertama
  dilonggarkan (→1500 ≈ 8 alert/hari di 75%) kalau alert terasa terlalu jarang.
  Diukur pada seluruh 451 deteksi 7–10 Ags (hit dasar 37,3%): 2 gate → 52,7% (n=55),
  + band 300–1500 → 75,0% (n=28), + band 300–800 → **85,7%** (n=14, CI90 71–100%).
  Diuji ulang di 3–6 Ags (periode & sumber data yang tidak dipakai mencari filter):
  band 300–800 → 82,4% (n=85). **n pada setelan terketat kecil — 85,7% itu titik tengah,
  bukan jaminan.** `fomo_alert_*` ≠ `min_price_idr`: yang terakhir mencoret pair dari
  universe scan, yang ini hanya menahan alertnya.
- **Vonis likuiditas dilaporkan di dalam pesan, terpisah dari keputusan kirim.** `Signal.fomo_blocked_by`
  ("", `spread`, `depth`, `spread_umum`, `depth_umum`) adalah **vonis tradability** yang
  mengisi `paper_trade` dan `alert_log`; sejak gate di atas ia **juga** dibaca sebagai syarat
  kirim, tapi hanya lewat `fomo_gate_liquidity` — matikan flag itu dan ia kembali jadi
  label murni. It no longer appears in `format_fomo_alert` —
  since the message was cut to a plain summary the reader gets the raw `Likuiditas` line
  (spread · book depth · `costs.breakeven_pct`) and judges it themselves. The
  suffix distinguishes the general thresholds (`MAX_SPREAD_PCT` 3% / `MIN_ORDERBOOK_DEPTH_IDR`
  20 jt) from the FOMO-only ones (`FOMO_MAX_SPREAD_PCT` 1,0% / `FOMO_MIN_DEPTH_IDR` 50 jt).
  Those FOMO thresholds still exist and still describe real arithmetic — a pump trade held
  ~30 min wins +0,5%…+4%, so a 3% spread implies a 3,6% breakeven above almost that entire
  distribution — but that is an argument about a **trade**, and since `FOMO_AS_SELL_SIGNAL` the
  message is a *warning not to trade*. Itu argumen yang melahirkan pelepasan gate 4 Ags,
  dan **biayanya nyata**: COW/IDR 4 Ags 2026 — pump 06:37 (spread 3,57%), 07:25 (7,50%) dan
  07:27 (3,72%) dibungkam diam-diam, alert baru bunyi 08:02 di 14.450, **20% di atas** 11.999
  saat deteksi pertama. Yang kemudian terukur adalah bahwa argumen itu benar untuk *satu*
  pump dan salah untuk *populasinya*: di universe lebar, coin yang gagal gate likuiditas
  didominasi coin receh yang high-nya 0% (gate umum, spread median 7,32% → 52,5% high=0%),
  sehingga meneruskan semuanya menenggelamkan peringatan yang berguna. Karena itu gate-nya
  kembali sebagai **flag**, bukan sebagai keputusan permanen ke salah satu arah — `fomo_blocked_by`
  tetap terisi apa pun posisi flag-nya, jadi trade-off ini bisa diukur ulang kapan saja, bukan
  diperdebatkan. The **general** gate also still suppresses technical (level ≥ 1) alerts, which
  really are BUY signals with ATR-spaced SL/TP (`tech_blocked` in `_run_scan`).
- **Gate alert TIDAK menahan pembelian — `auto_trade` punya saringannya sendiri.**
  `engine._maybe_auto_trade` / `main._auto_trade_buy` membaca `sig.is_fomo` langsung, bukan
  "apakah alertnya jadi dikirim", jadi tanpa saringan terpisah bot akan membeli persis pump
  yang alertnya baru saja ditahan. Cerminannya: `auto_trade_min_price` / `auto_trade_max_price`
  (Rp300–**1500** sejak 10 Ags 2026), `auto_trade_min_vol_idr` (default = `MIN_QUOTE_VOLUME_24H`),
  `auto_trade_max_spread_pct` (**default kini 2,0**; 1,0 sebelum 10 Ags, 0 = mati sebelum itu), dan
  `auto_trade_min_depth_idr` (**baru 10 Ags 2026**, default 20jt = `MIN_ORDERBOOK_DEPTH_IDR`).
  Sebelum tanggal itu `auto_trade` **tidak punya saringan depth sama sekali** — celah nyata, bukan
  pilihan: order beli default bertipe market, jadi buku yang praktis kosong terisi jauh di atas
  harga sinyal dan memakan target margin sebelum posisinya sempat dibuka. Sengaja knob sendiri dan
  bukan membaca setting `fomo_alert_*`: melonggarkan notifikasi tidak boleh diam-diam ikut
  melonggarkan pembelian — angkanya kebetulan sama sejak 10 Ags, tapi itu hasil dua pengukuran
  terpisah, bukan satu knob. Gate ini ditaruh **sebelum** `holding()` karena guard itu memanggil
  API saldo — pump yang toh ditolak tidak perlu menghabiskan request. `vol_idr` di-plumb dari
  kedua entrypoint lewat `scanner.pair_volume_24h()` (cache, nol request) dan `depth_idr` dari
  `sig.depth_idr` (diukur sekali di `_run_scan`, `-1` = tak pernah diukur); bila **tidak
  diketahui → tidak beli**, fail-closed dengan alasan yang sama seperti guard saldo:
  menganggap "berarti cukup likuid" membalik arti gate-nya persis saat kita paling buta.
  ⚠️ `settings.json` yang sudah ada menyimpan nilai lama, dan nilai tersimpan menang atas
  default config — instalasi lama harus mengubahnya sendiri (lewat dashboard atau
  `settings_store.update()`, **bukan** dengan menulis `settings.json` langsung: `cloud_sync.pull()`
  akan menimpanya saat import berikutnya).
- **Auto-trade's buy hook must run BEFORE `fomo_history.start_scan()`.** "New entry" is
  defined as *a pump with no `"scanning"` event yet*, and `start_scan()` is what creates that
  event — so `engine._maybe_auto_trade` / `main._auto_trade_buy` are called immediately before
  `_maybe_track_fomo_history` / `_fomo_history_track`. Swap the order and `is_scanning()` is
  always True at the moment of the test, and **nothing is ever bought** — a silent no-op, not a
  crash. Both entrypoints need the pair (buy hook + `sync()` on the fast cadence), same twin
  rule as `fomo_history`: the buy hook without `sync()` means filled sell orders are never
  recorded, P&L never computed, and no sell notification ever sent — while the money really did
  move. **Urutan itu tetap wajib walau `auto_trade_repeat_buy` ada** — flag ON melewati uji
  `is_scanning()` sepenuhnya, tapi flag itu bisa dimatikan kapan saja dan uji tersebut langsung
  relevan lagi.
- **`fomo_sim` mode bayangan wajib ikut tiap perubahan aturan beli `auto_trade`.** Uji "new
  entry" ada di **empat** tempat: `engine._maybe_auto_trade` + `main._auto_trade_buy` (uang
  sungguhan) dan `engine._maybe_auto_buy_fomo` + `main._fomo_auto_buy` (bayangan uang palsu).
  Mengubah dua yang pertama tanpa dua yang terakhir membuat simulasinya membeli pada event yang
  berbeda dari bot — dan sejak itu angkanya berhenti menjawab "apa yang akan dilakukan bot itu",
  yang justru satu-satunya alasan mode bayangan ada. Karena itu keempatnya membaca sumber yang
  sama, `auto_trade.repeat_buy_enabled()`, bukan `settings_store.get()` masing-masing.
- **A new `modules` key defaults to ON, so `auto_trade` is listed in `_MODULE_DEFAULT_OFF`.**
  `module_enabled()` treats unknown keys as enabled so new panels appear after an upgrade —
  correct for panels, wrong for the one module that spends money, because every existing
  `settings.json` already has a `modules` dict without the key. Any future module that can move
  funds belongs in that set too.
- **The five auto-trade switches are deliberately excluded from `_RESETTABLE`.** That tuple
  drives both `reset_defaults()` and preset save/load; including `auto_trade_enabled` /
  `_buy` / `_sell` / `_dry_run` / `_repeat_buy` would let loading a threshold preset turn on
  real-money trading, switch off dry-run, or widen what gets bought as a side effect. They are
  runtime state, like `enabled`, not tuning. `auto_trade_min_depth_idr` **is** in `_RESETTABLE`
  — it is a threshold, not a switch, and resetting it moves toward the safer default.
- **Before that change, general-gate rejections were recorded as `blocked_by: ""`** — the `continue`
  fired before anything wrote a reason, so `paper_trade` filed them under "passed the filter". That
  silently defeated the module's only purpose. Any paper-trade aggregate produced before 4 Aug 2026
  understates the blocked population; `by_block_reason` is only trustworthy from that date on.
- **P&L is reported net, and net is what decides win/loss.** `fomo_sim` freezes the entry spread
  in each position and runs every figure through `costs`; the dashboard, `format_close`, and
  `/fomo` lead with the net number and show gross as a footnote. On the first 9 FOMO trades
  (log 2-3 Aug 2026) gross read median −1,67% at 44% WR while net read −2,46% at 22% WR — half the
  "wins" were only wins before costs. Legacy records without `spread_pct` still load: they fall
  back to fee-only and are counted in `cost_unknown_count` rather than silently looking better.
- **FOMO alerts use trailing-stop evaluation, not static ATR SL/TP**: records where `is_fomo` and
  `action == "BUY"` get `exit_style: "trailing"` in `alert_log` and are resolved by
  `performance.evaluate()` using `fomo_sim.eval_exit()` — the same trailing-stop-from-peak logic
  the FOMO P&L simulator uses — instead of the fixed TP1/2/3/SL thresholds used for technical
  alerts. `fomo_sim.params()`/`eval_exit()`/`effective_trail()` are shared public API for this.
- **⚠️ FOMO is a SELL/AVOID signal, not a BUY trigger** (`FOMO_AS_SELL_SIGNAL`, default on).
  Measured over 4,170 pump events (148 pairs, 60 days, ~2.5M 5m bars) with `backtest.py`:
  random entry **beats** entry-on-FOMO by **1.85pp per trade**, and forward returns after a
  pump run −2.0 to −7.6pp below random bars depending on liquidity tier. Holds in all five
  sub-periods including a rising one, so it is not a bear-market artifact. Consequences in code:
  `format_fomo_alert` is a **warning**, headed `⚠️ NEW PUMP` when the pair is not yet tracked in
  `fomo_history` (first alert for this pump, so entry = harga sekarang) and `⚠️ PUMP` on repeats
  — the header alone tells you whether the quoted `(+x%)` distance is meaningful or trivially
  zero; `_entry_pump()` returns `(entry, baru)` for exactly that. On user request it was cut down
  (5 Aug 2026) to a plain summary — harga/entry/lonjakan/volume/RSI/ADX + tier + liquidity. The
  per-tier forward-return numbers and the action advice were dropped from the message; the
  measurements still live in `config.FOMO_TIER_PROFILE` and `fomo_confidence` still returns them
  under `"profile"`, so re-adding a line costs nothing. Auto-buy is refused in **both**
  `engine._maybe_auto_buy_fomo` and `main._fomo_auto_buy` even when `fomo_sim_auto` is still on;
  `FOMO_BLOCK_BUY` appends a `"Pump aktif (jangan kejar)"` gate failure to technical BUYs during
  a pump (defensive — measured overlap was zero over 60 days). Manual buy from the dashboard is
  deliberately still allowed: **the system advises, the human decides.**
  Effect size shrinks with liquidity (−5.0pp thin vs −2.1pp liquid) — most of the thin-coin gap
  is spread/microstructure, not capturable. On liquid pairs the effect **disappears by 24h**.

## Backtesting (`backtest.py` / `gates.py` / `run_ablation.py`)

Not part of the app or the `.exe` — research tooling. `history_v2` has **no server-side depth
limit** (`CANDLE_LOOKBACK` is our own cap), so 60 days × 5m ≈ 17k bars/pair is fetchable;
`run_ablation.py --pairs 150 --days 60` replays ~2.5M bars in ~11 min (disk-cached in `.bt_cache/`).

- `build_frame()` computes indicators once per pair — valid because every indicator in
  `indicator.py` is causal. **`validate_frame()` must pass before trusting any result** (alert-level
  agreement vs the real `compute_indicators` was 100% over 360 samples).
- `prepare_pair()` → `Prepared` splits that indicator pass out of `replay_pair` so a sweep can
  reuse it (`replay_pair(..., prepared=...)`). Verified behaviour-identical (45/45 trades, same
  ts/status/pnl). Measured on 5 pairs × 17k 5m bars: prepare 48 ms/pair vs replay loop
  245 ms/pair — so this saves **~16%**, not multiples. The per-bar loop is the real cost and it
  genuinely must rerun per combination, because `max_hold` changes the *entry set* through
  `busy_until` (shorter holds free the pair sooner → more trades), not just the exit.
- `BTConfig.spread_pct` is a flat round-trip spread assumption, separate from `fee_pct`. There is
  no historical order-book data, so it must be *stated* rather than silently zero. Leaving it at 0
  flatters short-hold configurations specifically, since they pay the cost more times.
- `replay_pair()` must mirror `analyze_pair` exactly. It once passed `short=None`, which silently
  made `momentum_ok` always False and produced **zero** technical alerts across 2.5M bars — a
  whole-signal-class blind spot that the indicator-level validation could not see. When changing
  scoring/gating in `scanner.py`, change `replay_pair` too.
- Report **out-of-sample only** (`split_metrics`, time-based split). Ablation result: no gate
  configuration reached positive expectancy; the window was a −19.9% median altcoin bear market,
  so absolute levels are regime-conditional — only differenced comparisons (vs random-entry
  controls) are regime-safe.

### `--grid`: exit-geometry sweep

```bash
py run_ablation.py --grid --pairs 150 --days 60 --fee 0.3 --spread 0.5
```

Answers one question: **can the shape of the FOMO P&L distribution be fixed by different exit
geometry?** Live data showed it skewed the wrong way — wins clipped by `time_cap` (+0,5%…+3,9%),
losses run full to `hard_sl` (−5%…−6%). Sweeps `max_hold` × `hard_sl` × `trail`
(default 4×4×3 = 48 combos, ~30 min at 150 pairs/60 days), FOMO trades only, net of costs.

Reports **Δ expectancy against the live production config** (marked ◄, read from
`fomo_sim.params()` and appended to the grid if absent) rather than absolute levels — the test
window is a bear market, so only differences on the same entry set are regime-safe. Also prints
the train↔test gap per top combo, since a combination that wins out-of-sample but diverges wildly
from in-sample is unstable no matter how good the number looks. Warns explicitly when the winner
has small `n` or still-negative expectancy ("losing more slowly" is not a strategy).

Note `n` legitimately varies between rows (see `busy_until` above) — compare `expectancy`, never
total P&L. A 12-pair smoke run found `trail` dominating `max_hold`, with every 3% trailing config
beating its 6% twin and the production config finishing last of eight; unverified at full scale.

## Graphify knowledge graph

A structural graph of this codebase lives in `graphify-out/`:
- `graph.html` — interactive dependency graph (open in a browser)
- `GRAPH_REPORT.md` — audit report (god nodes, communities, cycle check)
- `module_deps.json` — module-level import edges, fan-in/out, cycle result
- `graph.json` — raw graph data

Regenerate after structural changes: `/graphify . --update`. Note that `--update` does
**not** refresh `module_deps.json` (produced by a separate pass) — if you rely on it as
the authoritative module view, check its date.

### Reading GRAPH_REPORT.md critically

The graph is good for orientation and bad for verdicts. **Its metrics are computed on an
undirected graph, but almost everything that separates good architecture from bad is edge
direction.** Verify any claim against direction and relation type before acting on it.
Three concrete false positives, all found by checking the underlying edges:

- **Sinks look like bridges.** `format_idr()` is offered as a top cross-community bridge
  (betweenness 0.082, touching 8 communities). It has **zero outgoing edges** — all 34 are
  inbound (24 `calls`, 8 `imports`). It is a leaf utility every display path calls, so it sits
  on shortest paths mechanically while nothing flows *through* it. `get_logger()` is the same
  pattern, even more extreme: degree 18 but 10 communities. Contrast `Engine`, whose bridging
  is real (it owns scan cadence and reads settings live) — though **its** degree is inflated
  the opposite way, by 28 `method` edges to its own methods.
- **Star topologies look uncohesive.** The `settings_store.py` + `webapp.py` community scores
  cohesion 0.066 and the report asks whether to split it. Don't: all 42 cross-file edges run
  **one way** (`webapp → settings_store`, zero back-edges = clean layering), and 29 of them
  point at just `get()` (21×) and `module_enabled()` (8×). That is a star, and a star is
  uncohesive by construction — the leaves are 18 HTTP routes that correctly don't call each
  other. The score is measuring the thing you want.
- **Ghost nodes inflate communities.** Nodes with an empty `source_file` (`Any` from `typing`,
  `post` from the Flask decorator, a stray `TelegramNotifier` that forms its own 1-node
  community) are AST artifacts, not code. They contributed 14 fake edges to the
  settings/dashboard community alone.

The original co-location caveat still holds: INFERRED "surprising connections" such as
`ScoreResult --uses--> AlertCache` come from sharing `scanner.py`, not from a real dependency.
**`module_deps.json` remains authoritative for module-level structure**; treat centrality and
cohesion numbers in `GRAPH_REPORT.md` as leads to check, never as conclusions.

Answered queries are saved to `graphify-out/memory/` and rolled up into
`graphify-out/reflections/LESSONS.md` by `graphify reflect` — read it before graph work so
you don't re-derive a question already settled.
