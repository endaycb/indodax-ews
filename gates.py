"""
gates.py
========

**Lapisan aturan keras (R1–R6)** yang berdiri di depan eksekusi sinyal.

Tiap aturan lahir dari kelemahan yang terukur di riwayat trading, bukan dari
teori. Semua **default OFF** supaya baseline backtest = perilaku produksi apa
adanya, dan tiap gate bisa dinyalakan sendiri-sendiri (ablation) untuk tahu
kontribusi masing-masing terhadap expectancy.

| Gate | Isi | Bukti yang mendasari |
|------|-----|----------------------|
| R1 | FOMO wajib lolos gate teknikal + RSI ≤ 72 | Alert FOMO melewati `_gate_failures` sepenuhnya; `FOMO_RSI_MAX=90` jauh lebih longgar dari `RSI_CHASE_MAX=78` |
| R2 | Tolak pump yang sudah terlalu jauh (`fomo_pct`/`vol_mult`) | Pump +24% → rata-rata −7,69%; +9,6% → −6,84%; +7,7% → −0,81% (monoton) |
| R3 | Entry lewat **limit di retest**, bukan market-buy | 6 dari 14 entry BUY punya MFE ≤ 0,5% (beli tepat di pucuk) |
| R4 | 1 posisi per pair per 60 menit | KOMA dibeli 4× dalam 4,4 menit → −Rp 307.682 |
| R5 | SL/trailing rapat + **lantai SL** | Payoff 0,73 (butuh ≥3,0 pada WR 25%); 3 trade ber-SL < 1% = di dalam noise |
| R6 | Blokir sesi 00:00–09:00 WIB | 9 trade, 1 menang, −27,49% |

Dipakai oleh `backtest.py` (lewat `BTConfig.gates`) dan — setelah terbukti
out-of-sample — bisa dipasang di jalur produksi (`scanner`/`engine`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class GateConfig:
    """Sakelar + ambang tiap aturan. Semua OFF = perilaku produksi sekarang."""

    # --- R1: FOMO tidak boleh melewati gate teknikal --------------------- #
    r1_fomo_gates: bool = False
    r1_rsi_max: float = 72.0          # lebih ketat dari RSI_CHASE_MAX (78)
    r1_max_ext_atr: float = 1.5       # jarak maks harga ke EMA20 (satuan ATR)
    # Gate yang ditoleransi untuk FOMO — pump memang lahir dari kondisi
    # "belum tenang", jadi menuntut SEMUA gate teknikal lolos akan menolak
    # 100% pump. Yang wajib lolos hanya gate anti-telat & likuiditas.
    r1_required_gates: List[str] = field(
        default_factory=lambda: ["Sudah extended (telat)", "Dekat resistance"]
    )

    # --- R2: plafon kejaran ---------------------------------------------- #
    r2_max_chase: bool = False
    r2_max_fomo_pct: float = 12.0     # tolak bila pump sudah > ini
    r2_max_vol_mult: float = 6.0      # volume > 6x SMA = kapitulasi, bukan awal

    # --- R3: entry lewat limit di retest --------------------------------- #
    r3_retest: bool = False
    r3_pullback_pct: float = 2.0      # limit di harga_sinyal × (1 - ini/100)
    r3_ttl_bars: int = 2              # 2 bar 5m = 10 menit; tidak fill -> batal
    r3_use_ema20: bool = True         # pakai max(limit, EMA20) bila EMA20 lebih dekat

    # --- R4: anti re-entry ------------------------------------------------ #
    r4_reentry: bool = False
    r4_cooldown_sec: float = 3600.0   # 1 posisi/pair per 60 menit
    r4_max_consecutive_loss: int = 2  # 2 rugi beruntun -> blacklist pair
    r4_blacklist_sec: float = 86400.0

    # --- R5: geometri risiko ---------------------------------------------- #
    r5_tight_exit: bool = False
    r5_hard_sl_pct: float = 3.0       # dari 5.0
    r5_trail_pct: float = 2.5         # dari 6.0
    r5_arm_pct: float = 1.5           # dari 2.0
    r5_tp_pct: float = 30.0
    r5_max_hold_min: float = 15.0     # dari 30
    r5_min_sl_dist_pct: float = 1.0   # lantai: SL < ini = trading di dalam noise

    # --- R6: filter sesi --------------------------------------------------- #
    r6_session: bool = False
    r6_block_hours: List[int] = field(
        default_factory=lambda: [0, 1, 2, 3, 4, 5, 6, 7, 8]
    )
    r6_fomo_only: bool = True         # blokir jam ini untuk FOMO saja

    # --- state internal (diisi saat replay) -------------------------------- #
    _last_entry_ts: Dict[str, float] = field(default_factory=dict, repr=False)
    _loss_streak: Dict[str, int] = field(default_factory=dict, repr=False)
    _blacklist_until: Dict[str, float] = field(default_factory=dict, repr=False)

    # ------------------------------------------------------------------ #
    def reset_state(self) -> None:
        """Bersihkan state antar-run (wajib dipanggil tiap mulai backtest)."""
        self._last_entry_ts.clear()
        self._loss_streak.clear()
        self._blacklist_until.clear()

    # ------------------------------------------------------------------ #
    def allow(self, t) -> bool:
        """True bila kandidat `Trade` boleh dieksekusi. Urutan cek: paling murah
        dulu (sesi/waktu), paling mahal terakhir."""
        # R6 — sesi
        if self.r6_session and int(t.hour_wib) in self.r6_block_hours:
            if t.is_fomo or not self.r6_fomo_only:
                return False

        # R4 — anti re-entry & blacklist beruntun
        if self.r4_reentry:
            if t.ts < self._blacklist_until.get(t.pair, -1e18):
                return False
            if t.ts - self._last_entry_ts.get(t.pair, -1e18) < self.r4_cooldown_sec:
                return False

        # R5 — lantai SL (berlaku untuk alert teknikal; FOMO pakai trailing)
        if self.r5_tight_exit and t.exit_style == "fixed":
            if t.sl_dist_pct < self.r5_min_sl_dist_pct:
                return False

        if t.is_fomo:
            # R1 — FOMO wajib lolos gate anti-telat + RSI belum parabolik
            if self.r1_fomo_gates:
                if t.rsi > self.r1_rsi_max:
                    return False
                if t.ext_atr > self.r1_max_ext_atr:
                    return False
                if any(g in t.failed_gates for g in self.r1_required_gates):
                    return False
            # R2 — plafon kejaran
            if self.r2_max_chase:
                if t.fomo_pct > self.r2_max_fomo_pct:
                    return False
                if t.fomo_vol_mult > self.r2_max_vol_mult:
                    return False
        return True

    # ------------------------------------------------------------------ #
    def on_opened(self, t) -> None:
        """Catat posisi yang jadi dibuka (untuk cooldown R4)."""
        if self.r4_reentry:
            self._last_entry_ts[t.pair] = t.ts

    def on_closed(self, t) -> None:
        """Perbarui rentetan rugi -> blacklist pair (R4)."""
        if not self.r4_reentry:
            return
        if t.pnl_pct > 0:
            self._loss_streak[t.pair] = 0
        else:
            n = self._loss_streak.get(t.pair, 0) + 1
            self._loss_streak[t.pair] = n
            if n >= self.r4_max_consecutive_loss:
                self._blacklist_until[t.pair] = t.exit_ts + self.r4_blacklist_sec
                self._loss_streak[t.pair] = 0

    # ------------------------------------------------------------------ #
    def exit_params(self) -> Dict[str, float]:
        """Override parameter exit fomo_sim (R5). Kosong bila R5 mati."""
        if not self.r5_tight_exit:
            return {}
        return {
            "hard_sl_pct": self.r5_hard_sl_pct,
            "trail_pct": self.r5_trail_pct,
            "arm_pct": self.r5_arm_pct,
            "tp_pct": self.r5_tp_pct,
            "max_hold_sec": self.r5_max_hold_min * 60.0,
        }

    # ------------------------------------------------------------------ #
    def retest_limit(self, signal_price: float, ema20: float, action: str = "BUY") -> Optional[float]:
        """Harga limit untuk entry retest (R3). None bila R3 mati.

        Jangan market-buy di harga sinyal — itu harga SETELAH pump terjadi.
        Pasang limit di seberangnya dan biarkan pasar yang datang; kalau tidak
        datang dalam `r3_ttl_bars`, trade-nya memang tidak layak dikejar.
        Simetris untuk SELL (limit di ATAS harga sinyal, menunggu bounce).
        """
        if not self.r3_retest or signal_price <= 0:
            return None
        if action == "BUY":
            limit = signal_price * (1.0 - self.r3_pullback_pct / 100.0)
            if self.r3_use_ema20 and ema20 > 0:
                # EMA20 di antara limit dan harga sinyal -> pakai EMA20: lebih
                # mungkin terisi, dan itu memang level retest yang wajar.
                limit = max(limit, min(ema20, signal_price * 0.999))
        else:
            limit = signal_price * (1.0 + self.r3_pullback_pct / 100.0)
            if self.r3_use_ema20 and ema20 > 0:
                limit = min(limit, max(ema20, signal_price * 1.001))
        return limit


# --------------------------------------------------------------------------- #
# Preset siap pakai untuk ablation
# --------------------------------------------------------------------------- #
def preset(name: str) -> Optional[GateConfig]:
    """Konfigurasi bernama. `baseline` = None (tanpa gate sama sekali)."""
    g = GateConfig()
    if name == "baseline":
        return None
    if name == "R1":
        g.r1_fomo_gates = True
    elif name == "R2":
        g.r2_max_chase = True
    elif name == "R3":
        g.r3_retest = True
    elif name == "R4":
        g.r4_reentry = True
    elif name == "R5":
        g.r5_tight_exit = True
    elif name == "R6":
        g.r6_session = True
    elif name == "ALL":
        g.r1_fomo_gates = g.r2_max_chase = g.r3_retest = True
        g.r4_reentry = g.r5_tight_exit = g.r6_session = True
    elif name == "NO_FOMO":
        # Pembanding paling keras: matikan seluruh jalur FOMO.
        g.r2_max_chase = True
        g.r2_max_fomo_pct = -1.0
        g.r2_max_vol_mult = -1.0
    else:
        return None
    return g


ABLATION = ["baseline", "R1", "R2", "R3", "R4", "R5", "R6", "ALL", "NO_FOMO"]
