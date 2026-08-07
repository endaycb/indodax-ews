"""
out_migrate.py
==============

Pembuatan folder `out/` + migrasi SATU KALI file lama dari root repo.

Sebelumnya semua file yang diproduksi aplikasi (log, riwayat alert, cache
anti-spam, state simulasi) berserakan di root. Sekarang semuanya di bawah
`out/` (lihat section "Direktori output" di `config.py`). Modul ini memindahkan
file lama ke tempat barunya supaya history/win-rate/simulasi TIDAK reset saat
upgrade.

Sifatnya:
  * **Idempoten** — aman dipanggil tiap start; kalau tidak ada file lama, no-op.
  * **Tidak pernah menimpa** — kalau file tujuan sudah ada, yang di root
    dibiarkan (data baru lebih berharga daripada sisa lama).
  * **Tidak pernah menghapus** — hanya `os.replace` (pindah). Kalau pindah
    gagal, file lama tetap utuh di root.
  * `settings.json` SENGAJA tidak disentuh — itu konfigurasi user, bukan output.

Tidak memakai logger: dipanggil dari `utils.setup_logging()` SEBELUM handler
file dibuat (kalau tidak, `logs/app.log` lama bentrok dengan handler baru yang
sudah memegang `out/log/app.log`). Karena itu `ensure()` mengembalikan daftar
pindahan supaya pemanggil bisa mencatatnya setelah logging siap.

Layer: leaf — hanya bergantung pada `config` + stdlib.
"""

from __future__ import annotations

import glob
import os
from typing import List, Tuple

import config


# Pindahan file tunggal: (path lama di root, path baru).
# Path baru diambil dari config supaya kalau user override lewat env var
# (mis. EWS_ALERT_LOG_FILE) migrasi ikut ke sana, bukan ke default.
def _file_moves() -> List[Tuple[str, str]]:
    return [
        ("alert_history.json", config.ALERT_LOG_FILE),
        ("cache_alerts.json", config.CACHE_FILE),
        ("cache_fomo.json", config.FOMO_CACHE_FILE),
        ("fomo_sim.json", config.FOMO_SIM_FILE),
        ("fomo_scan_history.json", config.FOMO_SCAN_FILE),
    ]


# Pindahan berpola: (glob di root, folder tujuan). Menangkap arsip harian
# `alert_history_yyyyMMdd.json`, checkpoint per jam, dan file .bak-* manual.
def _glob_moves() -> List[Tuple[str, str]]:
    alert_dir = os.path.dirname(os.path.abspath(config.ALERT_LOG_FILE)) or "."
    state_dir = os.path.dirname(os.path.abspath(config.FOMO_SIM_FILE)) or "."
    return [
        ("alert_history_*.json", alert_dir),
        ("alert_history.json.*", alert_dir),   # .bak-yyyyMMdd_hhmmss, .broken_*
        ("fomo_sim.json.*", state_dir),
        ("fomo_scan_history.json.*", state_dir),
    ]


def _dirs() -> List[str]:
    """Semua folder output yang harus ada."""
    return [
        config.OUT_DIR,
        config.LOG_DIR,
        config.ALERT_DIR,
        config.CACHE_DIR,
        config.STATE_DIR,
        config.DAILY_DIR,
        # Ikut sertakan folder turunan path yang di-override lewat env var —
        # kalau user set EWS_ALERT_LOG_FILE ke tempat lain, folder itu tetap dibuat.
        os.path.dirname(os.path.abspath(config.ALERT_LOG_FILE)) or ".",
        os.path.dirname(os.path.abspath(config.CACHE_FILE)) or ".",
        os.path.dirname(os.path.abspath(config.FOMO_SIM_FILE)) or ".",
    ]


def _move(src: str, dst: str, moved: List[str], failed: List[str]) -> None:
    """Pindahkan satu file bila layak. Tidak menimpa, tidak melempar."""
    if not os.path.isfile(src):
        return
    if os.path.exists(dst):
        # Sudah ada versi baru di out/ — jangan timpa. Biarkan yang lama di root
        # supaya user bisa memeriksa/menghapus sendiri.
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
        os.replace(src, dst)
        moved.append(f"{src} -> {dst}")
    except OSError as exc:
        failed.append(f"{src}: {exc}")


def _migrate_logs(moved: List[str], failed: List[str]) -> None:
    """Pindahkan isi folder `logs/` lama ke `config.LOG_DIR` (out/log)."""
    old_dir = "logs"
    new_dir = config.LOG_DIR
    if not os.path.isdir(old_dir):
        return
    if os.path.abspath(old_dir) == os.path.abspath(new_dir):
        return  # user set EWS_LOG_DIR=logs — tidak ada yang perlu dipindah
    for name in sorted(os.listdir(old_dir)):
        if name == ".gitkeep":
            continue
        _move(os.path.join(old_dir, name), os.path.join(new_dir, name), moved, failed)
    # Hapus folder lama HANYA kalau sudah benar-benar kosong (selain .gitkeep).
    try:
        sisa = [n for n in os.listdir(old_dir) if n != ".gitkeep"]
        if not sisa:
            gitkeep = os.path.join(old_dir, ".gitkeep")
            if os.path.exists(gitkeep):
                os.remove(gitkeep)
            os.rmdir(old_dir)
    except OSError:
        pass  # ada yang masih memegang file — biarkan, tidak fatal


def ensure() -> Tuple[List[str], List[str]]:
    """Buat folder `out/*` dan migrasikan file lama dari root.

    Kembalikan `(moved, failed)` — daftar string siap-log. Pemanggil
    (`utils.setup_logging`) mencatatnya setelah logging siap.
    """
    moved: List[str] = []
    failed: List[str] = []

    for d in _dirs():
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as exc:
            failed.append(f"mkdir {d}: {exc}")

    # Log duluan: handler file belum dibuat saat ini dipanggil, jadi memindah
    # logs/app.log masih aman.
    _migrate_logs(moved, failed)

    for src, dst in _file_moves():
        _move(src, dst, moved, failed)

    for pattern, dst_dir in _glob_moves():
        for src in sorted(glob.glob(pattern)):
            _move(src, os.path.join(dst_dir, os.path.basename(src)), moved, failed)

    return moved, failed
