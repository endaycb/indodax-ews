"""
launcher.py
===========

Entrypoint untuk versi *standalone .exe* (di-build dengan PyInstaller).

Tujuan: sekali klik langsung jalan tanpa perlu install Python.
  1. Menyalakan dashboard web EWS (Flask) di 127.0.0.1:8000.
  2. Jalan senyap di background — tanpa console, tanpa window (di-build dengan
     PyInstaller --noconsole, hasilnya dist\\ews.exe). Prosesnya cuma kelihatan
     di Task Manager sebagai "ews.exe" — di situ juga cara stop-nya (End Task),
     tidak ada Ctrl+C karena tidak ada console.
     Buka dashboard manual di http://127.0.0.1:8000, atau set EWS_OPEN_BROWSER=1
     supaya browser terbuka otomatis saat start.
     Log hanya masuk ke out\\log\\app.log.

File runtime dibuat di folder yang sama dengan lokasi .exe sehingga konfigurasi
& log tersimpan permanen: settings.json langsung di sebelah exe, sisanya (log,
riwayat alert, cache, state simulasi, summary harian) di bawah out\\.

Jangan jalankan main.py / webapp.py bersamaan dengan .exe ini (double scan).
"""

from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser

# Saat dibundel PyInstaller (onefile), pastikan file runtime dibuat di folder
# tempat .exe berada, bukan di direktori sementara _MEIPASS.
if getattr(sys, "frozen", False):
    os.chdir(os.path.dirname(sys.executable))

# Build --noconsole: tidak ada console window, jadi sys.stdout/stderr = None.
# Arahkan ke devnull supaya library yang nulis ke stdout/stderr tidak crash.
if sys.stdout is None or sys.stderr is None:
    _null = open(os.devnull, "w")
    sys.stdout = sys.stdout or _null
    sys.stderr = sys.stderr or _null

HOST = os.getenv("EWS_WEB_HOST", "127.0.0.1")
PORT = int(os.getenv("EWS_WEB_PORT", "8000"))
URL = f"http://{HOST if HOST != '0.0.0.0' else '127.0.0.1'}:{PORT}"

# Import setelah chdir supaya settings.json dsb. mengacu ke folder .exe.
from webapp import app, log  # noqa: E402


def _open_browser() -> None:
    # Beri jeda agar server Flask sempat listen sebelum browser dibuka.
    time.sleep(1.5)
    try:
        webbrowser.open(URL)
    except Exception:
        pass


def main() -> None:
    log.info("Indodax EWS (standalone) — dashboard di %s", URL)
    # Mode background/senyap: browser TIDAK auto-buka. Set EWS_OPEN_BROWSER=1
    # kalau mau dashboard terbuka otomatis saat start.
    if os.getenv("EWS_OPEN_BROWSER", "0") == "1":
        threading.Thread(target=_open_browser, daemon=True).start()
    # use_reloader wajib False di dalam bundel (tidak ada interpreter untuk re-exec).
    app.run(host=HOST, port=PORT, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
