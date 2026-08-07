"""
cloud_sync.py
=============

Sinkronisasi file state runtime ke **Google Drive** lewat *service account*,
supaya aplikasi bisa dijalankan di banyak device dengan satu sumber data yang
sama (settings + riwayat performa).

Alur:
  * **pull(name, path)** — unduh versi cloud → tulis ke file lokal (dipanggil
    sekali saat startup, sebelum modul memuat filenya).
  * **push(name, path)** — tandai file "kotor"; sebuah thread latar mengunggahnya
    dengan *debounce* (beberapa save beruntun digabung jadi satu upload) agar
    tidak memblokir Flask/engine dan hemat kuota API.
  * **flush()** — paksa unggah semua yang tertunda (dipanggil saat shutdown /
    `atexit`).

Desain aman-gagal: bila library google belum terpasang, `FOLDER_ID` kosong, atau
jaringan error, semua fungsi jadi *no-op* (aplikasi tetap jalan pakai file lokal).
Asumsi pemakaian: **satu instance berjalan pada satu waktu** (sama seperti aturan
main.py vs webapp.py), sehingga tidak ada penulisan cloud yang bertabrakan.
"""

from __future__ import annotations

import atexit
import io
import os
import threading
import time
from typing import Dict, Optional

import config
from utils import get_logger

log = get_logger("cloud_sync")

# Impor library google di-guard: fitur opsional, jangan bikin app gagal start.
try:
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

    _LIBS_OK = True
except ImportError:  # pragma: no cover - hanya saat dependency belum dipasang
    _LIBS_OK = False

_SCOPES = ["https://www.googleapis.com/auth/drive"]
_MIME = "application/json"

_service = None
_service_lock = threading.Lock()
_file_ids: Dict[str, str] = {}          # cache: nama file -> id di Drive

_dirty: Dict[str, str] = {}             # nama file -> path lokal menunggu upload
_dirty_lock = threading.Lock()
_uploader_started = False

# Diset True sekali agar peringatan "sync nonaktif" tidak spam log.
_warned_disabled = False


def available() -> bool:
    """True bila sync siap dipakai (library ada, cred ada, folder di-set)."""
    global _warned_disabled
    if not (config.GDRIVE_ENABLED and _LIBS_OK and config.GDRIVE_FOLDER_ID
            and os.path.exists(config.GDRIVE_CREDENTIALS_FILE)):
        if not _warned_disabled:
            _warned_disabled = True
            log.info(
                "Cloud sync NONAKTIF (enabled=%s, libs=%s, folder=%s, cred=%s). "
                "Aplikasi tetap jalan memakai file lokal.",
                config.GDRIVE_ENABLED, _LIBS_OK,
                bool(config.GDRIVE_FOLDER_ID),
                os.path.exists(config.GDRIVE_CREDENTIALS_FILE),
            )
        return False
    return True


def _get_service():
    """Bangun (sekali) klien Drive dari service account. None bila gagal."""
    global _service
    if _service is not None:
        return _service
    with _service_lock:
        if _service is None:
            creds = Credentials.from_service_account_file(
                config.GDRIVE_CREDENTIALS_FILE, scopes=_SCOPES)
            _service = build("drive", "v3", credentials=creds,
                             cache_discovery=False)
    return _service


def _find_id(service, name: str) -> Optional[str]:
    """Cari id file bernama `name` di dalam folder sync. None bila belum ada."""
    if name in _file_ids:
        return _file_ids[name]
    q = (f"name = '{name}' and '{config.GDRIVE_FOLDER_ID}' in parents "
         f"and trashed = false")
    res = service.files().list(
        q=q, spaces="drive", fields="files(id)", pageSize=1).execute()
    files = res.get("files", [])
    if files:
        _file_ids[name] = files[0]["id"]
        return files[0]["id"]
    return None


def pull(name: str, local_path: str) -> bool:
    """Unduh `name` dari Drive → tulis ke `local_path` (atomik). False bila
    tidak ada/gagal (file lokal dibiarkan apa adanya)."""
    if not available():
        return False
    try:
        service = _get_service()
        fid = _find_id(service, name)
        if not fid:
            log.info("Cloud pull: %s belum ada di Drive, pakai lokal.", name)
            return False
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, service.files().get_media(fileId=fid))
        done = False
        while not done:
            _, done = downloader.next_chunk()
        data = buf.getvalue()
        dir_name = os.path.dirname(os.path.abspath(local_path)) or "."
        os.makedirs(dir_name, exist_ok=True)
        tmp = local_path + ".cloudtmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, local_path)
        log.info("Cloud pull OK: %s (%d bytes).", name, len(data))
        return True
    except Exception as exc:  # noqa: BLE001 - sync opsional, jangan gagalkan app
        log.warning("Cloud pull gagal (%s): %s", name, exc)
        return False


def _push_now(name: str, local_path: str) -> None:
    """Unggah file lokal ke Drive (update bila sudah ada, else create)."""
    service = _get_service()
    if not os.path.exists(local_path):
        return
    media = MediaFileUpload(local_path, mimetype=_MIME, resumable=False)
    fid = _find_id(service, name)
    if fid:
        service.files().update(fileId=fid, media_body=media).execute()
    else:
        meta = {"name": name, "parents": [config.GDRIVE_FOLDER_ID]}
        created = service.files().create(
            body=meta, media_body=media, fields="id").execute()
        _file_ids[name] = created["id"]
    log.debug("Cloud push OK: %s.", name)


def push(name: str, local_path: str) -> None:
    """Jadwalkan upload `name` (debounced, non-blocking). No-op bila sync mati."""
    if not available():
        return
    with _dirty_lock:
        _dirty[name] = local_path
    _ensure_uploader()


def _ensure_uploader() -> None:
    global _uploader_started
    with _dirty_lock:
        if _uploader_started:
            return
        _uploader_started = True
    t = threading.Thread(target=_uploader_loop, name="cloud_sync", daemon=True)
    t.start()


def _uploader_loop() -> None:
    debounce = max(0.5, float(config.GDRIVE_PUSH_DEBOUNCE))
    while True:
        time.sleep(debounce)
        with _dirty_lock:
            pending = dict(_dirty)
            _dirty.clear()
        for name, path in pending.items():
            try:
                _push_now(name, path)
            except Exception as exc:  # noqa: BLE001
                log.warning("Cloud push gagal (%s): %s", name, exc)


def flush() -> None:
    """Paksa unggah semua yang tertunda sekarang (dipanggil saat shutdown)."""
    if not available():
        return
    with _dirty_lock:
        pending = dict(_dirty)
        _dirty.clear()
    for name, path in pending.items():
        try:
            _push_now(name, path)
        except Exception as exc:  # noqa: BLE001
            log.warning("Cloud flush gagal (%s): %s", name, exc)


# Jaring pengaman: unggah sisa yang tertunda saat interpreter keluar normal.
atexit.register(flush)
