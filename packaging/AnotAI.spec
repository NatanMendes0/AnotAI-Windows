# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import sys

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

root = Path(SPECPATH).parent
sys.path.insert(0, str(root))
from anotai import VERSION

number = tuple(map(int, VERSION.split("."))) + (0,)
def version_info(name):
    values = {"CompanyName": "Natan Mendes", "FileDescription": "AnotAI para Windows",
              "ProductName": "AnotAI", "FileVersion": VERSION, "ProductVersion": VERSION,
              "OriginalFilename": name + ".exe"}
    return VSVersionInfo(ffi=FixedFileInfo(filevers=number, prodvers=number, mask=63, flags=0,
        OS=0x40004, fileType=1, subtype=0, date=(0, 0)), kids=[
        StringFileInfo([StringTable("041604B0", [StringStruct(k, v) for k, v in values.items()])]),
        VarFileInfo([VarStruct("Translation", [1046, 1200])])])

vendor = root / "vendor"
analysis = Analysis([str(root / "launch.py")], pathex=[str(root)],
    binaries=[(str(vendor / "whisper-build/bin/Release/whisper-cli.exe"), "whisper")],
    datas=[(str(root / "ui"), "ui"), (str(root / "anotai/templates.json"), "anotai"),
           (str(root / "LICENSE"), "."), (str(vendor / "whisper.cpp/LICENSE"), "whisper"),
           (str(root / "packaging/Whisper-model-LICENSE.txt"), "models"),
           (str(vendor / "models/ggml-base.bin"), "models")],
    hiddenimports=["webview.platforms.winforms", "webview.platforms.edgechromium", "pystray._win32", "truststore"],
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide6"])
pyz = PYZ(analysis.pure)
def executable(name, console):
    return EXE(pyz, analysis.scripts, [], exclude_binaries=True, name=name, console=console,
        icon=str(root / "packaging/AnotAI.ico"), version=version_info(name), strip=False, upx=False)

gui = executable("AnotAI", False)
cli = executable("AnotAI-cli", True)
bundle = COLLECT(gui, cli, analysis.binaries, analysis.datas, strip=False, upx=False, name="AnotAI")
