@echo off
chcp 65001 >nul
rem Baut SoulLink.exe und den Installer SoulLink-Setup.exe in den Ordner "ausgabe".
rem Braucht: Python (mit pip) und Inno Setup 6 (https://jrsoftware.org/isdl.php).
cd /d "%~dp0"
set PY=python
where %PY% >nul 2>nul || set PY=py
set /p SOULLINK_VERSION=<..\VERSION
set BAU=%TEMP%\soullink_app_bau
if not exist ausgabe mkdir ausgabe

echo === 1/2  SoulLink.exe bauen (Version %SOULLINK_VERSION%) ===
%PY% -m pip install --upgrade pyinstaller ndspy pywebview py7zr
set P=%~dp0..\app
%PY% -m PyInstaller --noconfirm --onefile --windowed --name SoulLink --icon "%~dp0..\starter\SoulLink.ico" --paths "%P%" --workpath "%BAU%\build" --distpath "%BAU%\dist" --specpath "%BAU%" --add-data "%P%\ui.html;." --add-data "%P%\setup.html;." --add-data "%P%\overlay.html;." --add-data "%P%\gamedata_platin_de.json;." --add-data "%P%\gamedata_b2_de.json;." --add-data "%P%\gamedata_xy_de.json;." --add-data "%P%\gamedata_usum_de.json;." --add-data "%P%\gamedata_emerald_de.json;." --add-data "%P%\gamedata_frlg_de.json;." --add-data "%P%\gamedata_hgss_de.json;." --add-data "%P%\orte_xy.json;." --collect-submodules encodings --hidden-import stringprep --hidden-import unicodedata "%~dp0..\starter\start_app.py"
if not exist "%BAU%\dist\SoulLink.exe" (
  echo Bauen fehlgeschlagen - bitte die Meldungen oben pruefen.
  pause & exit /b 1
)
copy /y "%BAU%\dist\SoulLink.exe" ausgabe\SoulLink.exe >nul
rmdir /s /q "%BAU%" 2>nul

echo === 2/2  Installer bauen ===
set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist %ISCC% set ISCC="%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist %ISCC% set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist %ISCC% (
  echo Inno Setup 6 nicht gefunden - bitte installieren: https://jrsoftware.org/isdl.php
  echo SoulLink.exe liegt trotzdem schon in "ausgabe".
  pause & exit /b 1
)
%ISCC% SoulLink.iss
echo.
echo Fertig:
echo   ausgabe\SoulLink-Setup.exe  - zum Weitergeben an Almir
echo   ausgabe\SoulLink.exe        - beim Release anhaengen, wenn sich der Starter geaendert hat
pause
