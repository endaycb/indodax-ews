@echo off
REM ============================================================
REM  Build Indodax EWS jadi 1 file .exe standalone (Windows).
REM  Jalankan di komputer yang ADA Python 3.12+ (pakai launcher py).
REM
REM  Mode: SENYAP (--noconsole) -- tanpa console window sama sekali.
REM        Double-klik ews.exe, jalan di background.
REM        STOP: End Task lewat Task Manager (cari "ews.exe").
REM
REM  Icon: default Windows (tanpa logo custom, --icon NONE).
REM
REM  Hasil: folder sync Google Drive kalau ada, kalau tidak dist\ews.exe.
REM         Ganti tujuannya tanpa mengedit file ini:  set EWS_BUILD_DEST=D:\folder
REM ============================================================
setlocal

REM Build SELALU ke dist\ dulu (lokal, cepat, tidak diganggu sinkronisasi Drive),
REM baru hasilnya dipindah. Kalau PyInstaller menulis langsung ke folder Drive,
REM build bisa gagal di menit terakhir gara-gara file di-lock proses sync.
set "DEST=%EWS_BUILD_DEST%"
if not defined DEST set "DEST=G:\My Drive\ews-sync"

echo.
echo Mode build: SENYAP (background, tanpa console)
if exist "%DEST%\" (
    echo Tujuan hasil: "%DEST%"  [folder sync ditemukan]
) else (
    echo Tujuan hasil: dist\  [folder sync "%DEST%" tidak ada]
)
echo.

echo [1/4] Install dependencies + PyInstaller...
py -m pip install -r requirements.txt pyinstaller || goto :err

echo [2/4] Build .exe (butuh beberapa menit, ada pandas/numpy)...
REM --icon NONE: jangan tempel icon PyInstaller, pakai icon default Windows.
REM --exclude-module: sinkronisasi Google Drive tidak dipakai (mode offline).
REM Import-nya sudah di-guard try/except ImportError di cloud_sync.py, jadi aman
REM dibuang dan .exe jadi lebih ramping. Kalau build gagal atau nanti mau pakai
REM sync lagi, hapus dua baris --exclude-module di bawah.
py -m PyInstaller --onefile --noconsole --name "ews" --icon NONE ^
    --collect-submodules pandas ^
    --collect-submodules numpy ^
    --exclude-module googleapiclient ^
    --exclude-module google.oauth2 ^
    launcher.py || goto :err

echo [3/4] Tempatkan hasil...
set "OUT=dist\ews.exe"
if exist "%DEST%\" (
    REM /Y: timpa exe lama tanpa tanya. Gagal paling sering karena ews.exe di
    REM folder tujuan MASIH JALAN -- Windows mengunci file yang sedang dieksekusi.
    move /Y "dist\ews.exe" "%DEST%\ews.exe" >nul || goto :errmove
    set "OUT=%DEST%\ews.exe"
) else (
    echo     Folder "%DEST%" tidak ada, hasil ditinggal di dist\
)

echo [4/4] Selesai. File ada di: %OUT%
echo.
echo Cara pakai: double-klik ews.exe -- jalan senyap di background,
echo tanpa window dan tanpa console.
echo.
echo CATATAN kalau exe ditaruh di folder Drive: file runtime (settings.json,
echo out\log\, out\state\, dst) dibuat DI SEBELAH exe, jadi ikut tersinkron.
echo Jangan jalankan exe-nya dari dua device sekaligus -- dua instance menulis
echo file yang sama dan Drive akan bikin salinan konflik.
echo.
echo Buka dashboard manual: http://127.0.0.1:8000
echo Untuk STOP: Task Manager -^> Details/Processes -^> ews.exe -^> End Task.
echo.
echo Opsi lewat environment variable ^(set SEBELUM menjalankan^):
echo     setx EWS_WEB_PORT 8080      ^(port dashboard^)
echo     setx EWS_OPEN_BROWSER 1     ^(browser auto-buka saat start^)
echo     setx EWS_WEB_HOST 0.0.0.0   ^(akses dari device lain^)
echo.
echo Log HANYA masuk ke out\log\app.log ^(tidak ada terminal di mode senyap^).
goto :eof

:errmove
echo.
echo *** BUILD SUKSES tapi GAGAL memindahkan ke "%DEST%". ***
echo     Penyebab paling umum: ews.exe di folder itu masih jalan.
echo     Tutup lewat Task Manager (End Task "ews.exe"), lalu:
echo         move /Y "dist\ews.exe" "%DEST%\ews.exe"
echo     Sementara ini exe hasil build ada di: dist\ews.exe
exit /b 1

:err
echo.
echo *** BUILD GAGAL. Cek pesan error di atas. ***
exit /b 1
