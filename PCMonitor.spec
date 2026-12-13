# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置(单文件、无控制台窗口)。

用法(在项目根目录执行):
    pip install pyinstaller
    pyinstaller PCMonitor.spec
产物: dist/PCMonitor.exe
"""
import os
from PyInstaller.utils.hooks import collect_all

BASE = os.path.abspath(os.getcwd())

datas = [(os.path.join('models', 'face_detection_yunet_2023mar.onnx'), 'models')]
binaries = []
hiddenimports = ['settings_ui', 'screenshot', 'icon_gen', 'overlay']
excludes = [
    'matplotlib', 'scipy', 'pandas', 'pytest', 'unittest',
    'pydoc', 'doctest', 'IPython', 'jupyter', 'notebook',
]
icon_file = os.path.join('assets', 'icon_face.ico')
exe_icon = icon_file if os.path.isfile(icon_file) else None
onedir_mode = os.environ.get('PCMONITOR_ONEDIR', '').strip().lower() in ('1', 'true', 'yes')

for pkg in ('cv2', 'pystray'):
    tmp = collect_all(pkg)
    datas += tmp[0]
    binaries += tmp[1]
    hiddenimports += tmp[2]

a = Analysis(
    ['pc_monitor.py'],
    pathex=[BASE],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if onedir_mode:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='PCMonitor',
        icon=exe_icon,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=False,
        disable_windowed_traceback=False,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        upx_exclude=[],
        name='PCMonitor',
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name='PCMonitor',
        icon=exe_icon,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
