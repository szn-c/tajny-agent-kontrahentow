# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent

ddgs_datas, ddgs_binaries, ddgs_hiddenimports = collect_all("ddgs")
primp_datas, primp_binaries, primp_hiddenimports = collect_all("primp")
ddgs_submodules = collect_submodules("ddgs")

a = Analysis(
    [str(ROOT / "src" / "tak" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=ddgs_binaries + primp_binaries,
    datas=[
        (str(ROOT / "src" / "tak" / "web" / "static"), "tak/web/static"),
        *ddgs_datas,
        *primp_datas,
    ],
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "olefile",
        "openpyxl",
        "docx",
        "pypdf",
        "lxml.etree",
        "lxml.html",
        "asn1crypto",
        "cryptography",
        "httpx",
        "pydantic",
        "multipart",
        "python_multipart",
        "ddgs",
        "primp",
        *ddgs_hiddenimports,
        *primp_hiddenimports,
        *ddgs_submodules,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TAK",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    version=str(ROOT / "packaging" / "version_info.txt") if sys.platform == "win32" else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TAK",
)
