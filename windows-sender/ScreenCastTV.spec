# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

block_cipher = None
root = Path(SPECPATH)
apk = None
for candidate in (
    root / "ScreenCastTV.apk",
    root.parent / "сборки" / "ScreenCastTV.apk",
    root.parent / "сборки" / "Windows" / "ScreenCastTV.apk",
    root.parent / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk",
):
    if candidate.is_file():
        apk = candidate
        break

datas = [(str(apk), ".")] if apk else []
binaries = []
hiddenimports = ["soundcard", "numpy", "cffi", "tkinterdnd2"]
for pkg in ("tkinterdnd2", "soundcard"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    ["sender.py"],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ScreenCastTV",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
