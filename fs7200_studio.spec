# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for portable, zero-Python-required FS7200 Studio (Windows x64)."""

import os
from pathlib import Path

import libusb_package

ROOT = Path(SPECPATH).resolve()  # noqa: F821  # Injected by PyInstaller

_argyll_candidates = []
if os.environ.get("ARGYLL_DIR"):
    _argyll_candidates.append(Path(os.environ["ARGYLL_DIR"]).expanduser())
if os.environ.get("FS7200_ARGYLL_DIR"):
    _argyll_candidates.append(Path(os.environ["FS7200_ARGYLL_DIR"]).expanduser())
_argyll_candidates.extend([ROOT / "tools" / "argyll", ROOT.parent / "tools" / "argyll"])

ARGYLL = next((p for p in _argyll_candidates if (p / "bin" / "scanin.exe").is_file()), None)
if ARGYLL is None and os.environ.get("FS7200_REQUIRE_ARGYLL", "0") == "1":
    raise SystemExit(
        "ArgyllCMS binaries not found. Set ARGYLL_DIR or place ArgyllCMS in ./tools/argyll "
        "(required when FS7200_REQUIRE_ARGYLL=1)."
    )

LIBUSB_DLL = libusb_package.get_library_path()
assert LIBUSB_DLL is not None and LIBUSB_DLL.is_file(), "libusb-1.0.dll missing from libusb_package"

datas = [
    (
        str(ROOT / "src" / "pyopticfilm" / "device" / "data" / "opticfilm_7600i_v1.json.gz"),
        "pyopticfilm/device/data",
    ),
    (str(LIBUSB_DLL), "libusb_package"),
]

binaries = []

if ARGYLL is not None:
    for ref_name in ("it8.cht", "it8Wolf.cht"):
        ref_file = ARGYLL / "ref" / ref_name
        if ref_file.is_file():
            datas.append((str(ref_file), "argyll/ref"))
    argyll_license = ARGYLL / "bin" / "License.txt"
    if argyll_license.is_file():
        datas.append((str(argyll_license), "argyll"))
    for tool_name in ("scanin.exe", "colprof.exe", "profcheck.exe", "icclu.exe"):
        tool_file = ARGYLL / "bin" / tool_name
        if tool_file.is_file():
            binaries.append((str(tool_file), "argyll/bin"))

hiddenimports = [
    "pyopticfilm.usb.win_usbscan",
    "pyopticfilm.device.data",
    "usb",
    "usb.core",
    "usb.util",
    "usb.backend.libusb1",
    "libusb_package",
    "importlib_resources",
    "PIL.Image",
    "PIL.JpegImagePlugin",
    "PIL.PngImagePlugin",
    "tifffile",
    "cv2",
    "PyQt6.sip",
]

excludes = [
    "scipy",
    "rawpy",
    "tkinter",
    "_tkinter",
    "matplotlib",
    "pandas",
    "IPython",
    "pytest",
    "PyQt6.QtBluetooth",
    "PyQt6.QtDBus",
    "PyQt6.QtDesigner",
    "PyQt6.QtHelp",
    "PyQt6.QtMultimedia",
    "PyQt6.QtMultimediaWidgets",
    "PyQt6.QtNetwork",
    "PyQt6.QtNfc",
    "PyQt6.QtOpenGL",
    "PyQt6.QtOpenGLWidgets",
    "PyQt6.QtPdf",
    "PyQt6.QtPdfWidgets",
    "PyQt6.QtPositioning",
    "PyQt6.QtPrintSupport",
    "PyQt6.QtQml",
    "PyQt6.QtQuick",
    "PyQt6.QtQuick3D",
    "PyQt6.QtQuickWidgets",
    "PyQt6.QtRemoteObjects",
    "PyQt6.QtSensors",
    "PyQt6.QtSerialPort",
    "PyQt6.QtSpatialAudio",
    "PyQt6.QtSql",
    "PyQt6.QtStateMachine",
    "PyQt6.QtSvg",
    "PyQt6.QtSvgWidgets",
    "PyQt6.QtTest",
    "PyQt6.QtTextToSpeech",
    "PyQt6.QtWebChannel",
    "PyQt6.QtWebSockets",
    "PyQt6.QtXml",
]

a = Analysis(
    [str(ROOT / "studio_entry.py")],
    pathex=[str(ROOT / "src"), str(ROOT)],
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

# Strip unused giant optional plugins (~66 MB saved; zero video/OpenGL/AVIF used)
_DROP_BINARIES = ("opencv_videoio_ffmpeg", "opengl32sw.dll", "_avif")
a.binaries = [b for b in a.binaries if not any(tok in b[0].lower() for tok in _DROP_BINARIES)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FS7200 Studio",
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
    icon=str(ROOT / "studio" / "fs7200_studio.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FS7200_Studio_Portable",
)
