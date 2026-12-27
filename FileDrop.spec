# -*- mode: python ; coding: utf-8 -*-
# Only use Pillow for rendering the QR matrix and Tk images, not decoding files.
# Browser preview handles uploaded images on the client.
from PyInstaller.utils.hooks import collect_submodules

unused_pillow_plugins = collect_submodules('PIL', lambda n: n.endswith('ImagePlugin'))
a = Analysis(
    ['Main.py'],
    pathex=[],
    binaries=[],
    datas=[('filedrop/web', 'web')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['numpy', 'pystray', 'scipy', 'PIL._avif', 'PIL._webp',
              'PIL.ImageCms', 'PIL._imagingcms', 'PIL.ImageQt',
              *unused_pillow_plugins],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='FileDrop',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
