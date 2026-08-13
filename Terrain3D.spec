# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Terrain3D — the single source of truth for the build.

Run it with the project venv active:

    .venv\\Scripts\\pyinstaller --noconfirm Terrain3D.spec

Paths are resolved from the interpreter running PyInstaller, so the build works
from any clone and any virtualenv location.
"""
import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

datas = [('viewer_template.html', '.'), ('vendor/three.min.js', 'vendor')]
binaries = []
hiddenimports = ['lazrs', 'tkintermapview', 'pyogrio']

# pyogrio ships its GDAL/PROJ DLLs in a sibling ".libs" folder (delvewheel
# layout) that collect_all does not pick up. Locate it from the installed
# package rather than assuming a .venv path.
_spec = importlib.util.find_spec('pyogrio')
if _spec is None or not _spec.origin:
    raise SystemExit("pyogrio introuvable : installez packaging/requirements.txt "
                     "dans le venv utilise pour la construction.")
_libs = Path(_spec.origin).parent.parent / 'pyogrio.libs'
if _libs.is_dir():
    datas.append((str(_libs), 'pyogrio.libs'))

tmp_ret = collect_all('pyogrio')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['app.py'],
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
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Terrain3D',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Terrain3D',
)
