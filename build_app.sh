#!/bin/bash
# build_app.sh  -  builds "Intercom.app" into the dist folder.
# Run it from Terminal:   ./build_app.sh
# Then drag dist/Intercom.app into Applications. The first time, right-click it and choose Open.
set -e
cd "$(dirname "$0")"

# the tools live in .venv, kept apart from your normal Python
if [ ! -x .venv/bin/python ]; then
  echo "Setting up (first time only)..."
  python3 -m venv .venv
fi
.venv/bin/python -m pip install -q sounddevice numpy qrcode pywebview pyinstaller pillow psutil

.venv/bin/python make_icon.py
.venv/bin/python -m PyInstaller --noconfirm --clean --log-level WARN Intercom.spec

echo
echo "Built: dist/Intercom.app"
echo "Drag it into Applications. The first time, right-click it and choose Open."
