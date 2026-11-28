# -*- mode: python ; coding: utf-8 -*-
# Built by build_app.sh (Mac -> dist/Intercom.app) or build_app.bat (Windows -> dist/Intercom/Intercom.exe). The Info.plist entries matter: without NSMicrophoneUsageDescription macOS silently refuses
# audio input (Dante Virtual Soundcard and interfaces count as microphones).

import sys
WINDOWS = sys.platform == 'win32'

a = Analysis(
    ['intercom.py'],
    datas=[('web', 'web')],
    hiddenimports=['qrcode.image.svg'],
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Intercom',
    console=False,
    icon=['assets/Intercom.ico' if WINDOWS else 'assets/Intercom.icns'],
)
coll = COLLECT(exe, a.binaries, a.datas, name='Intercom')
if not WINDOWS:     # the Mac .app wrapper; on Windows dist/Intercom/ (with Intercom.exe in it) is the app
    app = BUNDLE(
        coll,
        name='Intercom.app',
        icon='assets/Intercom.icns',
        bundle_identifier='local.intercom.app',
        info_plist={
            'CFBundleShortVersionString': '0.1',
            'NSMicrophoneUsageDescription': 'Intercom streams the audio input you pick (e.g. Dante Virtual Soundcard) to phones.',
            'NSLocalNetworkUsageDescription': 'Phones on your network connect to Intercom to listen.',
            'NSHighResolutionCapable': True,
        },
    )
