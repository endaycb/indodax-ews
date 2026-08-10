"""
radar.py
========

**Pra-saring SELURUH pasar dari satu request `summaries` yang sudah diambil.**

Alasan modul ini ada, terukur dari log sendiri (7 Agustus 2026): filter volume
universe scan menyisakan **35 dari 503 pair**, dan pair yang paling sering pump
justru yang volumenya masih kecil SEBELUM pump. Dari 14 pump terakhir, **6
(43%) terjadi di coin yang volume 24 jamnya di bawah ambang scan saat itu** —
CTSI 36 jt → 1.812 jt, ACE 17 jt → 592 jt, PRCL 13 jt → 1.343 jt. Coin-coin itu
baru masuk universe *karena pump-nya sendiri* menaikkan volume, jadi secara
struktural mustahil dialert lebih awal: saat mereka terlihat, gerakannya sudah
selesai.

Radar menutup lubang itu tanpa satu pun request tambahan. `summaries`
mengembalikan **505 pair sekaligus** (harga, volume 24 jam, best bid/ask) dalam
satu panggilan yang `Scanner` sudah lakukan tiap scan. Dengan menyimpan snapshot
sebelumnya dan mengurangkannya, kita dapat delta harga + volume untuk seluruh
pasar setiap siklus — gratis.

**Radar tidak pernah mengirim alert.** Ia hanya *mempromosikan* pair ke scan
penuh, tempat indikator asli di atas candle yang memutuskan. Delta 60 detik dari
harga `last` terlalu berisik untuk jadi sinyal: satu trade kecil di buku yang
tipis sudah menggerakkan `last` beberapa persen. Yang murah di sini adalah
*cakupannya*, bukan kualitasnya — jadi perannya menunjuk ke mana teleskop
diarahkan, bukan menggantikan teleskopnya.

Catatan `vol_idr`: angkanya volume **24 jam berjalan (rolling)**, bukan volume
sejak snapshot lalu. Selisihnya karena itu = volume baru masuk **dikurangi**
volume yang keluar dari jendela 24 jam, sehingga bisa **negatif** untuk coin
yang sepi. Untuk keperluan modul ini itu tidak apa-apa: lonjakan beli sungguhan
selalu membuat selisihnya positif besar, dan yang kita cari cuma peringkat
relatif "mana yang paling hidup sekarang".

Leaf: hanya bergantung `config` + `utils`. Tidak mengimpor `scanner`,
`settings_store`, maupun modul lain — supaya bisa dipakai (dan diuji) tanpa
menyeret apa pun.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import config
from utils import get_logger

log = get_logger("radar")


# --------------------------------------------------------------------------- #
# Hasil
# --------------------------------------------------------------------------- #
@dataclass
class RadarHit:
    """Satu pair yang bergerak sejak snapshot sebelumnya."""

    pair_key: str
    reason: str          # "harga" | "volume" | "akumulasi"
    price_pct: float     # % perubahan harga sejak snapshot lalu (bukan per menit)
    vol_delta_idr: float # kenaikan volume 24j (IDR) sejak snapshot lalu
    price_rate: float    # % per menit (dinormalkan terhadap jeda nyata)
    vol_rate: float      # IDR per menit
    last: float
    vol_idr: float
    spread_pct: float    # dari best bid/ask di summaries (-1 = tak terbaca)
    elapsed: float       # detik antara dua snapshot

    @property
    def strength(self) -> float:
        """Skor pengurutan saat kandidat lebih banyak dari kuota promosi.

        Harga dan volume disatukan supaya keduanya bisa dibandingkan: tiap 1%
        per menit setara dengan Rp 50 jt/menit volume baru. Angka ini murni
        untuk MENGURUTKAN kandidat, tidak pernah dibandingkan dengan ambang,
        jadi skalanya tidak perlu punya arti ekonomi.
        """
        return abs(self.price_rate) + (self.vol_rate / 50_000_000.0)

    def to_row(self) -> Dict[str, object]:
        return {
            "pair": self.pair_key,
            "reason": self.reason,
            "price_pct": round(self.price_pct, 2),
            "price_rate": round(self.price_rate, 2),
            "vol_delta_idr": round(self.vol_delta_idr),
            "vol_idr": round(self.vol_idr),
            "spread_pct": round(self.spread_pct, 2),
            "elapsed": round(self.elapsed, 1),
        }


@dataclass
class _Snap:
    """Snapshot ringkas satu pair (hanya yang dipakai menghitung delta)."""

    last: float
    vol_idr: float


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _parse(summaries: dict, quote: str) -> Tuple[Dict[str, _Snap], Dict[str, float], float]:
    """Ambil {pair: _Snap}, {pair: spread_pct}, dan server_time terbaru.

    `server_time` dipakai mendeteksi payload yang identik (cache summaries
    dikembalikan dua kali) — tanpa itu delta-nya nol dan kita membuang satu
    siklus radar tanpa sadar.
    """
    snaps: Dict[str, _Snap] = {}
    spreads: Dict[str, float] = {}
    server_ts = 0.0
    tickers = summaries.get("tickers", {}) if isinstance(summaries, dict) else {}
    if not isinstance(tickers, dict):
        return snaps, spreads, server_ts

    suffix = f"_{quote}"
    vol_key = f"vol_{quote}"
    for key, info in tickers.items():
        if not isinstance(info, dict) or not key.endswith(suffix):
            continue
        try:
            last = float(info.get("last", 0.0))
            vol = float(info.get(vol_key, 0.0))
        except (TypeError, ValueError):
            continue
        if last <= 0:
            continue
        snaps[key] = _Snap(last=last, vol_idr=vol)

        try:
            server_ts = max(server_ts, float(info.get("server_time", 0.0)))
        except (TypeError, ValueError):
            pass

        # Spread dari best bid/ask — ikut gratis di payload yang sama.
        try:
            buy = float(info.get("buy", 0.0))
            sell = float(info.get("sell", 0.0))
        except (TypeError, ValueError):
            buy = sell = 0.0
        if buy > 0 and sell > 0 and sell >= buy:
            mid = (buy + sell) / 2.0
            spreads[key] = (sell - buy) / mid * 100.0 if mid > 0 else -1.0
        else:
            spreads[key] = -1.0

    return snaps, spreads, server_ts


# --------------------------------------------------------------------------- #
# Radar
# --------------------------------------------------------------------------- #
class MarketRadar:
    """Pembanding snapshot `summaries` berurutan untuk seluruh pasar."""

    def __init__(self, quote: Optional[str] = None):
        self._quote = (quote or config.QUOTE_CURRENCY).lower()
        self._prev: Dict[str, _Snap] = {}
        self._prev_ts: float = 0.0
        self._prev_server_ts: float = 0.0
        # Diagnostik untuk dashboard/log (bukan state yang dipakai logika).
        self.last_hits: List[RadarHit] = []
        self.last_update_ts: float = 0.0
        self.total_updates: int = 0
        self.total_hits: int = 0

    # ------------------------------------------------------------------ #
    def update(self, summaries: dict) -> List[RadarHit]:
        """Bandingkan `summaries` dengan snapshot sebelumnya.

        Kembalikan pair yang bergerak, terurut dari yang paling kuat. Kembalikan
        daftar kosong pada panggilan pertama (belum ada pembanding), saat jeda
        terlalu pendek untuk berarti, atau saat payload-nya identik.
        """
        if not bool(getattr(config, "RADAR_ENABLED", True)):
            return []

        now = time.time()
        snaps, spreads, server_ts = _parse(summaries, self._quote)
        if not snaps:
            return []

        prev, prev_ts = self._prev, self._prev_ts
        # Snapshot pertama: simpan sebagai pembanding, belum bisa menyimpulkan.
        if not prev:
            self._prev, self._prev_ts, self._prev_server_ts = snaps, now, server_ts
            log.debug("Radar: snapshot awal %d pair.", len(snaps))
            return []

        elapsed = now - prev_ts
        min_gap = float(getattr(config, "RADAR_MIN_GAP_SECONDS", 20.0))
        if elapsed < min_gap:
            return []
        # Payload identik (cache summaries dilayani ulang): delta pasti nol,
        # dan menimpa snapshot dengan data yang sama akan MEMPERPENDEK jeda
        # berikutnya secara palsu. Biarkan pembanding lama berdiri.
        if server_ts and server_ts <= self._prev_server_ts:
            return []

        hits = self._diff(prev, snaps, spreads, elapsed)

        self._prev, self._prev_ts, self._prev_server_ts = snaps, now, server_ts
        self.last_hits = hits
        self.last_update_ts = now
        self.total_updates += 1
        self.total_hits += len(hits)
        return hits

    # ------------------------------------------------------------------ #
    def _diff(
        self,
        prev: Dict[str, _Snap],
        cur: Dict[str, _Snap],
        spreads: Dict[str, float],
        elapsed: float,
    ) -> List[RadarHit]:
        """Hitung delta per pair dan saring yang melewati ambang."""
        per_min = 60.0 / max(elapsed, 1.0)

        min_vol = float(getattr(config, "RADAR_MIN_VOL_IDR", 10_000_000.0))
        price_thr = float(getattr(config, "RADAR_PRICE_PCT_PER_MIN", 1.0))
        vol_thr = float(getattr(config, "RADAR_VOL_SURGE_IDR", 75_000_000.0))
        accum_vol_thr = float(getattr(config, "RADAR_ACCUM_VOL_IDR", 50_000_000.0))
        accum_price_max = float(getattr(config, "RADAR_ACCUM_PRICE_PCT", 1.0))

        hits: List[RadarHit] = []
        for pair, now_s in cur.items():
            old = prev.get(pair)
            if old is None or old.last <= 0:
                continue
            # Lantai volume: coin yang benar-benar mati bisa melompat puluhan
            # persen karena satu order receh. Menyaringnya di sini lebih murah
            # daripada membiarkannya memakan kuota promosi.
            if now_s.vol_idr < min_vol:
                continue

            price_pct = (now_s.last - old.last) / old.last * 100.0
            vol_delta = now_s.vol_idr - old.vol_idr
            price_rate = price_pct * per_min
            vol_rate = vol_delta * per_min

            reason = ""
            # Urutan sengaja: lonjakan harga lebih mendesak daripada volume,
            # dan akumulasi menurut definisinya baru berlaku kalau harga DIAM.
            if price_rate >= price_thr:
                reason = "harga"
            elif vol_rate >= vol_thr:
                reason = "volume"
            elif vol_rate >= accum_vol_thr and abs(price_rate) < accum_price_max:
                reason = "akumulasi"
            if not reason:
                continue

            hits.append(
                RadarHit(
                    pair_key=pair,
                    reason=reason,
                    price_pct=price_pct,
                    vol_delta_idr=vol_delta,
                    price_rate=price_rate,
                    vol_rate=vol_rate,
                    last=now_s.last,
                    vol_idr=now_s.vol_idr,
                    spread_pct=spreads.get(pair, -1.0),
                    elapsed=elapsed,
                )
            )

        hits.sort(key=lambda h: h.strength, reverse=True)
        return hits

    # ------------------------------------------------------------------ #
    def promote(self, hits: List[RadarHit], exclude: Optional[set] = None) -> List[str]:
        """Pilih pair yang layak naik ke scan penuh siklus ini.

        Dibatasi `RADAR_MAX_PROMOTE` karena tiap pair yang dipromosikan berharga
        dua request candle: tanpa batas ini satu menit yang ramai bisa
        meledakkan durasi scan melewati interval-nya sendiri.
        """
        cap = int(getattr(config, "RADAR_MAX_PROMOTE", 12))
        skip = exclude or set()
        out: List[str] = []
        for h in hits:
            if h.pair_key in skip:
                continue
            out.append(h.pair_key)
            if len(out) >= cap:
                break
        return out

    # ------------------------------------------------------------------ #
    def stats(self) -> Dict[str, object]:
        """Ringkasan untuk dashboard / log."""
        return {
            "tracked": len(self._prev),
            "updates": self.total_updates,
            "hits_total": self.total_hits,
            "last_update_ts": self.last_update_ts,
            "last_hits": [h.to_row() for h in self.last_hits[:20]],
        }
