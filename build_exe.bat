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
REM         settings.json ikut DISALIN ke folder sync kalau di sana belum ada
REM         (exe membacanya dari sebelah exe; tanpa file itu start = default,
REM          tanpa token Telegram). Timpa yang sudah ada: EWS_BUILD_COPY_SETTINGS=force
REM ============================================================
setlocal

REM Build SELALU ke dist\ dulu (lokal, cepat, tidak diganggu sinkronisasi Drive),
REM baru hasilnya dipindah. Kalau PyInstaller menulis langsung ke folder Drive,
REM build bisa gagal di menit terakhir gara-gara file di-lock proses sync.
set "DEST=%EWS_BUILD_DEST%"
if not defined DEST set "DEST=G:\My Drive\ews-sync"

REM Port dashboard TIDAK dibakar ke dalam exe -- launcher.py membacanya dari
REM env var EWS_WEB_PORT saat exe jalan (default 8000). Baris di bawah cuma
REM men-setx env var itu di mesin build ini, supaya exe hasil build langsung
REM pakai port ini begitu dijalankan DI MESIN INI. Kalau exe dipindah/dijalankan
REM di device lain, setx ini tidak ikut -- setx env var lagi di device itu.
REM Prioritas: argumen posisi (build_exe.bat 8080) > EWS_BUILD_PORT > default 8000.
set "PORT=%~1"
if not defined PORT set "PORT=%EWS_BUILD_PORT%"
if not defined PORT set "PORT=8000"

echo.
echo Mode build: SENYAP (background, tanpa console)
if exist "%DEST%\" (
    echo Tujuan hasil: "%DEST%"  [folder sync ditemukan]
) else (
    echo Tujuan hasil: dist\  [folder sync "%DEST%" tidak ada]
)
echo Port dashboard: %PORT%  [ganti: build_exe.bat 8080  atau  set EWS_BUILD_PORT=8080]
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
    call :copysettings
) else (
    echo     Folder "%DEST%" tidak ada, hasil ditinggal di dist\
)

echo [4/4] Selesai. File ada di: %OUT%
setx EWS_WEB_PORT %PORT% >nul
echo.
echo Env var EWS_WEB_PORT di-set permanen ke %PORT% di mesin ini (setx) --
echo berlaku untuk proses BARU (termasuk exe ini saat dijalankan), shell yang
echo sedang terbuka sekarang tidak ikut berubah.
echo.
echo Cara pakai: double-klik ews.exe -- jalan senyap di background,
echo tanpa window dan tanpa console.
echo.
echo CATATAN kalau exe ditaruh di folder Drive: file runtime (settings.json,
echo out\log\, out\state\, dst) dibuat DI SEBELAH exe, jadi ikut tersinkron.
echo settings.json dari repo ikut disalin ke sana HANYA kalau belum ada di tujuan.
echo indodax_api.json (API key auto-trade) SENGAJA tidak ikut -- folder itu
echo tersinkron ke Drive, salin manual sendiri kalau memang mau auto-trade di sana.
echo Jangan jalankan exe-nya dari dua device sekaligus -- dua instance menulis
echo file yang sama dan Drive akan bikin salinan konflik.
echo.
echo Buka dashboard manual: http://127.0.0.1:%PORT%
echo Untuk STOP: Task Manager -^> Details/Processes -^> ews.exe -^> End Task.
echo.
echo Opsi lewat environment variable lain ^(set SEBELUM menjalankan^):
echo     setx EWS_OPEN_BROWSER 1     ^(browser auto-buka saat start^)
echo     setx EWS_WEB_HOST 0.0.0.0   ^(akses dari device lain^)
echo     build_exe.bat 8080          ^(atau set EWS_BUILD_PORT=8080^) untuk ganti port build ini.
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

REM ------------------------------------------------------------
REM  :copysettings -- salin settings.json repo -> folder tujuan.
REM
REM  SALIN, bukan MOVE: settings.json harus tetap ada di root repo (dipakai
REM  saat jalan dari source, `py main.py` / `py webapp.py`), dan itu juga file
REM  yang dibaca/diedit saat kerja di repo ini.
REM
REM  TIDAK MENIMPA kalau di tujuan sudah ada: file di sana adalah konfigurasi
REM  instance yang sedang jalan -- bisa memuat editan dari dashboard yang lebih
REM  baru daripada salinan repo, dan menimpanya = mengembalikan tuning/token
REM  ke versi lama tanpa peringatan. Paksa timpa: set EWS_BUILD_COPY_SETTINGS=force
REM ------------------------------------------------------------
:copysettings
if not exist "settings.json" (
    echo     settings.json tidak ada di repo -- dilewati.
    goto :eof
)
if exist "%DEST%\settings.json" goto :cs_exists
copy /Y "settings.json" "%DEST%\settings.json" >nul
if errorlevel 1 (
    echo     *** GAGAL menyalin settings.json ke "%DEST%" ***
) else (
    echo     settings.json disalin ke "%DEST%"
)
goto :eof

:cs_exists
REM ": =" membuang spasi: "set EWS_BUILD_COPY_SETTINGS=force " (spasi ikut ketelan
REM di cmd) kalau tidak ditangani akan gagal cocok dan diam-diam TIDAK menimpa.
if /I not "%EWS_BUILD_COPY_SETTINGS: =%"=="force" (
    echo     settings.json sudah ada di tujuan -- TIDAK ditimpa.
    echo     ^(editan dashboard di sana bisa lebih baru; paksa timpa dengan:
    echo      set EWS_BUILD_COPY_SETTINGS=force^)
    goto :eof
)
copy /Y "%DEST%\settings.json" "%DEST%\settings.json.bak" >nul
copy /Y "settings.json" "%DEST%\settings.json" >nul
if errorlevel 1 (
    echo     *** GAGAL menimpa settings.json di "%DEST%" ***
) else (
    echo     settings.json DITIMPA di "%DEST%" ^(cadangan: settings.json.bak^)
)
goto :eof
