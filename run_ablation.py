"""
run_ablation.py
===============

Runner backtest: tarik history banyak pair, jalankan tiap preset gate, laporkan
metrik **in-sample vs out-of-sample**.

Pakai:
    py run_ablation.py                  # 120 pair teratas, 60 hari
    py run_ablation.py --pairs 200 --days 45
    py run_ablation.py --fee 0.3        # mode realistis (fee masuk+keluar)
    py run_ablation.py --grid           # sweep geometri exit FOMO (lihat bawah)

Aturan main: keputusan HANYA boleh diambil dari kolom `test` (out-of-sample).
Kolom `train` ditampilkan supaya jarak keduanya — gejala overfitting — terlihat.

Mode `--grid`: asimetri exit
----------------------------
Menjawab satu pertanyaan spesifik: **apakah bentuk distribusi P&L FOMO bisa
diperbaiki dengan geometri exit yang berbeda?** Data live menunjukkan
distribusinya timpang ke arah yang salah — kemenangan dipotong `time_cap`
(+0,5%…+3,9%) sementara kekalahan dibiarkan penuh sampai `hard_sl` (−5%…−6%).
Sweep ini menyapu `max_hold` × `hard_sl` × `trail` dan melaporkan expectancy
**out-of-sample, bersih biaya, khusus trade FOMO**.

Yang dilaporkan adalah **Δ terhadap konfigurasi produksi saat ini**, bukan level
absolutnya. Jendela backtest kebetulan bear market (median altcoin −19,9%), jadi
level absolut bergantung rezim dan tidak bisa dipercaya; selisih antar-kombinasi
pada entry set yang sama jauh lebih tahan rezim. Kombinasi produksi ditandai ◄.

Catatan penting yang gampang terlewat: mengubah `max_hold` **mengubah himpunan
entry**, bukan cuma exit-nya — `busy_until` di `replay_pair` menahan posisi baru
selama posisi lama masih terbuka, jadi hold yang lebih pendek = lebih banyak
trade. Karena itu tiap kombinasi harus di-replay penuh; yang di-cache cuma
indikatornya (`backtest.prepare_pair`), bukan trade-nya. Konsekuensinya kolom
`n` ikut berubah antar-baris, dan itu bukan bug — perbandingan yang adil tetap
`expectancy` (rata-rata per trade), bukan total P&L.

Jalankan dengan biaya nyata, kalau tidak hasilnya bohong ke arah yang bisa
ditebak: `--fee 0.3 --spread 0.5` minimal. Tanpa spread, kombinasi hold pendek
(lebih banyak trade → lebih banyak kali bayar biaya) terlihat lebih baik dari
kenyataannya.
"""

from __future__ import annotations

import argparse
import itertools
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

import backtest
import costs
import fomo_sim
import gates
import scanner
from utils import build_session, get_logger

log = get_logger("ablation")


def top_pairs(limit: int) -> List[str]:
    """Pair IDR diurutkan volume 24 jam (turun) — di situ sinyal benar-benar hidup."""
    client = scanner.IndodaxClient()
    summaries = client.fetch_summaries()
    tickers = (summaries or {}).get("tickers", {}) or {}
    rows: List[Tuple[str, float]] = []
    for key, tick in tickers.items():
        if not key.endswith("_idr"):
            continue
        try:
            rows.append((key, float(tick.get("vol_idr", 0) or 0)))
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda kv: -kv[1])
    return [k for k, _ in rows[:limit]]


def load_history(pairs: List[str], days: int, workers: int = 8) -> Dict[str, tuple]:
    """Tarik 5m + 1h tiap pair (paralel, hasil di-cache ke disk)."""
    session_pool = [build_session() for _ in range(workers)]

    def go(idx_pair):
        idx, pk = idx_pair
        s = session_pool[idx % workers]
        try:
            p = backtest.fetch_history(pk, "5m", days, session=s)
            t = backtest.fetch_history(pk, "1h", days, session=s)
            return pk, (p, t)
        except Exception as exc:  # noqa: BLE001
            log.debug("history %s gagal: %s", pk, exc)
            return pk, (None, None)

    out: Dict[str, tuple] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for pk, val in ex.map(go, enumerate(pairs)):
            if val[0] is not None and len(val[0]) > 300:
                out[pk] = val
    return out


def prepare_all(hist: Dict[str, tuple], cfg: backtest.BTConfig) -> Dict[str, backtest.Prepared]:
    """Hitung indikator sekali untuk semua pair (dipakai ulang tiap kombinasi grid)."""
    out: Dict[str, backtest.Prepared] = {}
    for pk, (p, t) in hist.items():
        try:
            prep = backtest.prepare_pair(pk, p, t, cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("prepare %s gagal: %s", pk, exc)
            continue
        if prep is not None:
            out[pk] = prep
    return out


def _replay_all(
    cfg: backtest.BTConfig,
    hist: Dict[str, tuple],
    prep: Optional[Dict[str, backtest.Prepared]] = None,
) -> List[backtest.Trade]:
    trades: List[backtest.Trade] = []
    for pk, (p, t) in hist.items():
        try:
            trades += backtest.replay_pair(
                pk, p, t, cfg, prepared=(prep or {}).get(pk)
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("replay %s gagal: %s", pk, exc)
    return trades


def run_preset(
    name: str,
    hist: Dict[str, tuple],
    days: int,
    fee: float,
    spread: float = 0.0,
    prep: Optional[Dict[str, backtest.Prepared]] = None,
) -> dict:
    g = gates.preset(name)
    if g is not None:
        g.reset_state()
    cfg = backtest.BTConfig(days=days, fee_pct=fee, spread_pct=spread, gates=g)
    trades = _replay_all(cfg, hist, prep)
    split = backtest.split_metrics(trades, train_frac=0.6)
    return {
        "name": name,
        "all": backtest.metrics(trades),
        "train": split["train"],
        "test": split["test"],
        "fomo_n": sum(1 for x in trades if x.is_fomo),
        "tech_n": sum(1 for x in trades if not x.is_fomo),
        "trades": trades,
    }


# --------------------------------------------------------------------------- #
# Mode grid: sweep geometri exit FOMO (hold × hard-SL × trailing)
# --------------------------------------------------------------------------- #
# 4×4×3 = 48 kombinasi. Terukur ~245ms/pair/kombinasi di mesin ini, jadi 150 pair
# × 60 hari ≈ 30 menit sekali jalan. Grid dirapatkan di sisi KETAT (hold 10m,
# SL 2%, trail 2%) karena di situlah hipotesisnya: kalau kekalahan −5% bisa
# dipotong lebih awal tanpa ikut membunuh kemenangan +2%, asimetrinya membaik.
# Perbesar/persempit lewat --grid-hold/--grid-sl/--grid-trail.
GRID_HOLD = [10.0, 15.0, 30.0, 60.0]   # menit
GRID_SL = [2.0, 3.0, 5.0, 8.0]         # % dari entry
GRID_TRAIL = [2.0, 3.0, 6.0]           # % dari puncak (dasar; mengetat sendiri saat cuan besar)


def _csv_floats(raw: str, fallback: List[float]) -> List[float]:
    if not raw:
        return list(fallback)
    out: List[float] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(float(part))
        except ValueError:
            log.warning("Nilai grid '%s' diabaikan (bukan angka).", part)
    return out or list(fallback)


def run_grid(
    hist: Dict[str, tuple],
    days: int,
    fee: float,
    spread: float,
    holds: List[float],
    sls: List[float],
    trails: List[float],
) -> int:
    """Sweep geometri exit FOMO, laporkan Δ expectansi out-of-sample vs produksi."""
    base = backtest.BTConfig(days=days, fee_pct=fee, spread_pct=spread)
    t0 = time.time()
    print("Menghitung indikator sekali untuk semua pair (dipakai ulang tiap kombinasi)...")
    prep = prepare_all(hist, base)
    print(f"Siap: {len(prep)} pair ({time.time() - t0:.1f}s)\n")

    # Titik acuan = parameter exit yang BENAR-BENAR berjalan di produksi sekarang,
    # bukan tengah-tengah grid. Semua Δ diukur terhadap ini.
    live = fomo_sim.params()
    ref = (
        round(live["max_hold_sec"] / 60.0, 1),
        round(live["hard_sl_pct"], 1),
        round(live["trail_pct"], 1),
    )
    combos = list(itertools.product(holds, sls, trails))
    if ref not in combos:
        combos.append(ref)   # acuan wajib ikut, kalau tidak Δ tidak punya makna
        print(f"Kombinasi produksi {ref} tidak ada di grid — ditambahkan sebagai acuan.\n")

    print(f"Sweep {len(combos)} kombinasi · fee {fee}%/sisi · spread {spread}% "
          f"· breakeven {costs.round_trip_pct(spread, True, True) if fee else 0:.2f}%")
    print(f"Acuan produksi: hold {ref[0]}m · SL {ref[1]}% · trail {ref[2]}%\n")

    results: List[dict] = []
    for idx, (hold, sl, trail) in enumerate(combos, 1):
        cfg = backtest.BTConfig(
            days=days, fee_pct=fee, spread_pct=spread,
            exit_override={
                "max_hold_sec": hold * 60.0,
                "hard_sl_pct": sl,
                "trail_pct": trail,
            },
        )
        t1 = time.time()
        trades = _replay_all(cfg, hist, prep)
        fomo = [x for x in trades if x.is_fomo]
        split = backtest.split_metrics(fomo, train_frac=0.6)
        results.append({
            "combo": (hold, sl, trail),
            "test": split["test"],
            "train": split["train"],
            "all": backtest.metrics(fomo),
            "is_ref": (hold, sl, trail) == ref,
        })
        print(f"  [{idx}/{len(combos)}] hold={hold:g}m sl={sl:g}% trail={trail:g}% "
              f"→ n_test={split['test']['n']} exp={split['test']['expectancy']:+.4f}% "
              f"({time.time() - t1:.1f}s)")

    ref_row = next((r for r in results if r["is_ref"]), None)
    ref_exp = ref_row["test"]["expectancy"] if ref_row else 0.0

    print("\n" + "=" * 104)
    print("SWEEP GEOMETRI EXIT FOMO — OUT-OF-SAMPLE, BERSIH BIAYA. Δ diukur vs konfigurasi produksi (◄)")
    print("=" * 104)
    hdr = (f"{'hold':>7}{'SL%':>7}{'trail%':>8}{'n':>7}{'WR%':>8}"
           f"{'expect%':>11}{'Δexp':>10}{'payoff':>9}{'avgWin':>9}{'avgLoss':>9}{'maxDD%':>9}")
    print(hdr)
    print("-" * len(hdr))
    for r in sorted(results, key=lambda x: -x["test"]["expectancy"]):
        m, (h, s, tr) = r["test"], r["combo"]
        mark = " ◄" if r["is_ref"] else ""
        print(
            f"{h:>6g}m{s:>7g}{tr:>8g}{m['n']:>7}{m['winrate']:>8.2f}"
            f"{m['expectancy']:>11.4f}{m['expectancy'] - ref_exp:>+10.4f}"
            f"{m['payoff']:>9.3f}{m['avg_win']:>9.3f}{m['avg_loss']:>9.3f}{m['max_dd']:>9.2f}"
            + mark
        )

    # Jarak train-test = alarm overfit. Kombinasi yang menang di test tapi jauh
    # lebih buruk di train (atau sebaliknya) tidak stabil, sebagus apa pun angkanya.
    print("\nJarak train↔test (gejala overfit; makin kecil makin stabil):")
    for r in sorted(results, key=lambda x: -x["test"]["expectancy"])[:5]:
        h, s, tr = r["combo"]
        gap = r["test"]["expectancy"] - r["train"]["expectancy"]
        print(f"  hold={h:g}m sl={s:g}% trail={tr:g}%  "
              f"train={r['train']['expectancy']:+.4f}%  test={r['test']['expectancy']:+.4f}%  "
              f"selisih={gap:+.4f}pp")

    best = max(results, key=lambda x: x["test"]["expectancy"])
    print("\n" + "-" * 104)
    if best["is_ref"]:
        print("Kesimpulan: TIDAK ADA kombinasi yang mengalahkan konfigurasi produksi "
              "out-of-sample. Asimetri exit bukan penyebab utamanya.")
    else:
        h, s, tr = best["combo"]
        d = best["test"]["expectancy"] - ref_exp
        print(f"Terbaik out-of-sample: hold={h:g}m sl={s:g}% trail={tr:g}% "
              f"({d:+.4f}pp vs produksi, n={best['test']['n']}).")
        if best["test"]["n"] < 100:
            print(f"  ⚠️ n={best['test']['n']} kecil — bisa jadi kebetulan. Ulangi dengan "
                  f"--pairs/--days lebih besar sebelum dipakai.")
        if best["test"]["expectancy"] <= 0:
            print("  ⚠️ Expectancy-nya masih NEGATIF: ini cuma 'kalah lebih pelan', "
                  "bukan strategi yang menguntungkan.")
    print("Level absolut bergantung rezim (jendela uji = bear market). Hanya kolom "
          "Δexp yang aman dibandingkan.")
    return 0


def _row(label: str, m: dict) -> str:
    return (
        f"  {label:<8} n={m['n']:<6} WR={m['winrate']:>6.2f}%  "
        f"exp={m['expectancy']:+8.4f}%  payoff={m['payoff']:<7.3f} "
        f"PF={m['profit_factor']:<7.3f} maxDD={m['max_dd']:>9.2f}%"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=120)
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--fee", type=float, default=0.0, help="fee per sisi (%%), 0.3 = realistis")
    ap.add_argument(
        "--spread", type=float, default=0.0,
        help="asumsi spread pulang-pergi (%%). Untuk trade FOMO 30 menit ini "
             "biasanya biaya TERBESAR — 0 berarti hasilnya terlalu optimis.",
    )
    ap.add_argument("--only", type=str, default="", help="preset tertentu, pisah koma")
    ap.add_argument(
        "--grid", action="store_true",
        help="sweep geometri exit FOMO (hold × hard-SL × trailing) alih-alih preset gate",
    )
    ap.add_argument("--grid-hold", type=str, default="", help="daftar max_hold menit, pisah koma")
    ap.add_argument("--grid-sl", type=str, default="", help="daftar hard_sl %%, pisah koma")
    ap.add_argument("--grid-trail", type=str, default="", help="daftar trail %%, pisah koma")
    args = ap.parse_args()

    t0 = time.time()
    pairs = top_pairs(args.pairs)
    print(f"Pair terpilih (volume 24j teratas): {len(pairs)}")
    hist = load_history(pairs, args.days)
    bars = sum(len(p) for p, _ in hist.values())
    print(f"History siap: {len(hist)} pair, {bars:,} bar 5m ({time.time() - t0:.1f}s)\n")

    if args.grid:
        rc = run_grid(
            hist, args.days, args.fee, args.spread,
            _csv_floats(args.grid_hold, GRID_HOLD),
            _csv_floats(args.grid_sl, GRID_SL),
            _csv_floats(args.grid_trail, GRID_TRAIL),
        )
        print(f"\nTotal waktu: {time.time() - t0:.1f}s")
        return rc

    presets = [x for x in (args.only.split(",") if args.only else gates.ABLATION) if x]
    # Indikator dihitung sekali, dipakai semua preset (dulu diulang tiap preset).
    prep = prepare_all(hist, backtest.BTConfig(days=args.days))
    results = []
    for name in presets:
        t1 = time.time()
        r = run_preset(name, hist, args.days, args.fee, args.spread, prep)
        results.append(r)
        print(f"[{name}] fomo={r['fomo_n']} teknikal={r['tech_n']}  ({time.time() - t1:.1f}s)")
        print(_row("ALL", r["all"]))
        print(_row("train", r["train"]))
        print(_row("TEST", r["test"]))
        print()

    print("=" * 108)
    print("RINGKASAN — urut expectancy OUT-OF-SAMPLE (hanya kolom ini yang boleh dipakai memutuskan)")
    print("=" * 108)
    hdr = f"{'preset':<10}{'n_test':>8}{'WR%':>9}{'expectancy%':>14}{'payoff':>9}{'PF':>8}{'maxDD%':>10}"
    print(hdr)
    print("-" * len(hdr))
    for r in sorted(results, key=lambda x: -x["test"]["expectancy"]):
        m = r["test"]
        print(
            f"{r['name']:<10}{m['n']:>8}{m['winrate']:>9.2f}{m['expectancy']:>14.4f}"
            f"{m['payoff']:>9.3f}{m['profit_factor']:>8.3f}{m['max_dd']:>10.2f}"
        )
    print(f"\nTotal waktu: {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
