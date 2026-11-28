@echo off
rem build_app.bat  -  builds Intercom for Windows into dist\Intercom (Intercom.exe is inside).
rem Double-click it, or run it from a Command Prompt in this folder.
rem Needs Python from python.org (3.12 or 3.13) with "Add python.exe to PATH" ticked.
setlocal
cd /d "%~dp0"

rem the tools live in .venv-win, kept apart from your normal Python (and from the Mac's .venv)
if exist .venv-win\Scripts\python.exe goto :have_venv
echo Setting up - first time only...
py -3 -m venv .venv-win 2>nul || python -m venv .venv-win
if not exist .venv-win\Scripts\python.exe (
  echo.
  echo Couldn't find Python. Install it from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" in the installer, then run this again.
  pause
  exit /b 1
)
:have_venv

.venv-win\Scripts\python -m pip install -q --upgrade pip
.venv-win\Scripts\python -m pip install -q sounddevice numpy qrcode pywebview pyinstaller pillow zeroconf psutil || goto :failed

.venv-win\Scripts\python make_icon.py || goto :failed
.venv-win\Scripts\python -m PyInstaller --noconfirm --clean --log-level WARN Intercom.spec || goto :failed

echo.
echo Built: dist\Intercom\Intercom.exe
echo Copy the whole dist\Intercom folder wherever you like (e.g. C:\Program Files\Intercom) and make a shortcut to Intercom.exe.
pause
exit /b 0

:failed
echo.
echo The build failed - see the messages above.
pause
exit /b 1
