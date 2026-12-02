# -*- mode: python ; coding: utf-8 -*-
"""SensorzUpdateHelper.exe: installs a downloaded update after the app has exited (update_helper.py).

Standard library only, one file, no window. Both app builds bundle the result
(dist\\SensorzUpdateHelper.exe) and refuse to build without it.

Build:  venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean update_helper.spec
"""

from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

root = Path(SPECPATH)
VERSION = (1, 0, 0, 0)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=VERSION, prodvers=VERSION, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "Sensorz"),
                        StringStruct("FileDescription", "Sensorz update helper"),
                        StringStruct("FileVersion", "1.0.0"),
                        StringStruct("InternalName", "SensorzUpdateHelper"),
                        StringStruct("LegalCopyright", "Copyright (c) Sensorz"),
                        StringStruct("OriginalFilename", "SensorzUpdateHelper.exe"),
                        StringStruct("ProductName", "Sensorz update helper"),
                        StringStruct("ProductVersion", "1.0.0"),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

a = Analysis(
    [str(root / "update_helper.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "numpy", "matplotlib", "scipy", "PIL", "PySide6", "unittest", "pydoc", "email", "http", "xml"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
icon = root / "assets" / "sensorz_icon.ico"
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SensorzUpdateHelper",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    version=version_info,
    icon=[str(icon)] if icon.is_file() else None,
)
