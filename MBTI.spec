# -*- mode: python ; coding: utf-8 -*-

import sys
from PyInstaller.utils.win32 import versioninfo as vi

sys.path.insert(0, SPECPATH)
from mbti_version import VERSION

app_name = f'MBTI-{VERSION}'
version_tuple = tuple(map(int, VERSION.split('.'))) + (0,)
win_version = vi.VSVersionInfo(
    ffi=vi.FixedFileInfo(filevers=version_tuple, prodvers=version_tuple,
                         mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        vi.StringFileInfo([vi.StringTable('040904B0', [
            vi.StringStruct('FileDescription', 'MBTI Behavior annotation'),
            vi.StringStruct('FileVersion', VERSION),
            vi.StringStruct('InternalName', 'MBTI'),
            vi.StringStruct('OriginalFilename', app_name + '.exe'),
            vi.StringStruct('ProductName', 'MBTI'),
            vi.StringStruct('ProductVersion', VERSION),
        ])]),
        vi.VarFileInfo([vi.VarStruct('Translation', [1033, 1200])]),
    ],
)

a = Analysis(
    ['MBTI.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=['cv2'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PyQt5.QtWebEngineWidgets', 'PyQt5.QtWebEngineCore', 'PyQt5.QtWebEngine', 'PyQt5.QtWebKit', 'PyQt5.QtWebKitWidgets', 'PyQt5.QtMultimedia', 'PyQt5.QtNetwork', 'PyQt5.QtSql', 'PyQt5.QtPrintSupport', 'PyQt5.QtSvg', 'PyQt5.QtOpenGL', 'PyQt5.QtQml', 'PyQt5.QtQuick', 'PyQt5.QtCharts', 'PyQt5.QtTest', 'PyQt5.QtBluetooth', 'PyQt5.QtPositioning', 'PyQt5.QtSensors', 'PyQt5.QtSerialPort'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    version=win_version,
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
    name=app_name,
)
