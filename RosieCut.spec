# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = []
binaries = []
hiddenimports = ['nl']
for pkg in ('imageio_ffmpeg', 'webview'):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h
# pyobjc frameworks the native WKWebView window needs
for pkg in ('objc', 'Foundation', 'AppKit', 'WebKit', 'Cocoa',
            'Quartz', 'CoreFoundation', 'Security'):
    hiddenimports += collect_submodules(pkg)


a = Analysis(
    ['gui.py'],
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
    name='RosieCut',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=True,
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
    name='RosieCut',
)
app = BUNDLE(
    coll,
    name='RosieCut.app',
    icon='RosieCut.icns',
    bundle_identifier='ai.rosiediary.rosiecut',
    info_plist={
        'CFBundleDisplayName': 'RosieCut',
        'NSHumanReadableCopyright': 'rosiediary_ai',
        'NSHighResolutionCapable': True,
    },
)
