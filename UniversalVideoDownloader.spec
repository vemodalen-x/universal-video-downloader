# -*- mode: python ; coding: utf-8 -*-
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

version_info = Path('assets/version_info.txt')
version = re.search(r"ProductVersion', u'(\d+\.\d+\.\d+)'", version_info.read_text(encoding='utf-8'))[1]
windows = sys.platform == 'win32'
datas = [('assets/app_icon_v2.ico', 'assets'), ('assets/app_brand_v2_40.png', 'assets'), ('assets/app_icon_v2_64.png', 'assets')]
datas += [('assets/desktop_ui.png', 'assets'), ('assets/LUCIDE-LICENSE.txt', 'assets')]
if not windows:
    # Version checks also need the manifest on platforms without the Windows companion.
    datas.append(('browser_extension/manifest.json', 'browser-extension'))
binaries = []
hiddenimports = []
EXCLUDED_DATA_SUFFIXES = ('.py', '.pyc', '.dist-info/delvewheel')
# The modules are bundled through hiddenimports/PYZ. Shipping upstream .py/.pyc
# data would expose extractor fixtures and API test constants without helping runtime.
# DELVEWHEEL records third-party wheel build paths and is not required at runtime.
for package in (('yt_dlp', 'curl_cffi') if windows else ('yt_dlp',)):
    tmp_ret = collect_all(package)
    datas += [
        entry
        for entry in tmp_ret[0]
        if not entry[0].replace('\\', '/').lower().endswith(EXCLUDED_DATA_SUFFIXES)
    ]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]


a = Analysis(
    ['m3u8_desktop_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# PyInstaller auto-collects distribution metadata after the package data above.
# DELVEWHEEL contains third-party CI paths and has no runtime purpose.
a.datas = [
    entry
    for entry in a.datas
    if not entry[0].replace('\\', '/').lower().endswith('.dist-info/delvewheel')
]
if sys.platform == 'linux':
    # Use Debian-managed system libraries instead of copying the runner's.
    a.binaries = [entry for entry in a.binaries if entry[0] not in {'libX11.so.6', 'libexpat.so.1'}]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='UniversalVideoDownloader',
    debug=False,
    bootloader_ignore_signals=False,
    strip=not windows,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=os.environ.get('UVD_MAC_SIGN_IDENTITY'),
    entitlements_file=None,
    version=str(version_info) if windows else None,
    icon=['assets/app_icon_v2.ico'] if windows else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=not windows,
    upx=True,
    upx_exclude=[],
    name='UniversalVideoDownloader',
)

if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='Universal Video Downloader.app',
        icon='build/uvd.icns',
        bundle_identifier='com.vemodalenx.universal-video-downloader',
        version=version,
        info_plist={'CFBundleShortVersionString': version, 'LSMinimumSystemVersion': '15.0'},
    )
