# -*- mode: python ; coding: utf-8 -*-
"""
DocFill 网页版（一键启动包）打包配置
====================================

与 build.spec（桌面 GUI）刻意分开：

* 入口是 webapp/launcher.py，只带标准库 + python-docx/openpyxl，
  **不打包 PySide6**，体积比桌面版小得多；
* Windows 打成单文件 exe，双击即用；Linux 打成 onedir 绿色目录；
* webapp/static 是运行必需的静态资源，必须作为 datas 带上；
* config 下的默认规则随包携带，首次运行时由 app_paths 复制到 exe 同级，
  之后用户改的是外部那份，升级覆盖 exe 不会丢配置。

用法：
    python -m PyInstaller build_webapp.spec --noconfirm
产物：
    dist/DocFill-Web.exe          （Windows）
    dist/DocFill-Web/DocFill-Web  （Linux）
"""

import os
import sys

APP_NAME = "DocFill-Web"
IS_WINDOWS = sys.platform.startswith("win")

SPEC_DIR = globals().get("SPECPATH", os.path.abspath("."))
ICON_PATH = os.path.join(SPEC_DIR, "assets", "docfill.ico")
VERSION_PATH = os.path.join(SPEC_DIR, "version_info.txt")

# 静态页面与内置默认配置
datas = [(os.path.join(SPEC_DIR, "webapp", "static"), "webapp/static")]
for _name in ("aliases.json", "defaults.json", "rules.json"):
    _path = os.path.join(SPEC_DIR, "config", _name)
    if os.path.exists(_path):
        datas.append((_path, "config"))

# 这些模块是运行时按需导入的（函数内 import / 动态分发），静态分析可能漏
hiddenimports = [
    "webapp", "webapp.api", "webapp.share", "webapp.workspace", "webapp.server",
    "core", "config", "output",
]

# 桌面 GUI 的依赖与用不上的大库统统不要：网页版一个都不需要
excludes = [
    "PySide6", "PyQt5", "PyQt6", "shiboken6",
    "numpy", "pandas", "scipy", "matplotlib", "PIL",
    "pytest", "playwright",
    "unittest", "pydoc", "doctest", "lib2to3",
]

a = Analysis(
    [os.path.join(SPEC_DIR, "webapp", "launcher.py")],
    pathex=[SPEC_DIR],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

if IS_WINDOWS:
    # 单文件：下载一个 exe 就能跑，符合"小白只需要一个文件"的预期
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=APP_NAME,
        icon=ICON_PATH if os.path.exists(ICON_PATH) else None,
        version=VERSION_PATH if os.path.exists(VERSION_PATH) else None,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,                 # 不压 UPX，避免内网杀软误报
        console=False,             # 双击不弹黑框；日志写文件
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
else:
    # Linux / 信创：onedir 绿色目录（onefile 每次启动要解压到 /tmp，慢且占空间）
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=APP_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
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
        upx=False,
        name=APP_NAME,
    )
