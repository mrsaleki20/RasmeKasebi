# PyInstaller 5.13.2 spec for the commercial Tkinter desktop application.
# Qt preview, media-player plugin and optional PDF renderer are deliberately excluded.
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
SRC_ROOT = os.path.join(PROJECT_ROOT, "src")
sys.path.insert(0, SRC_ROOT)

packages = [
    "rasme_kasebi_persian.application",
    "rasme_kasebi_persian.core",
    "rasme_kasebi_persian.ui",
    "rasme_shared_core",
    "arabic_reshaper",
    "bidi",
    "reportlab",
    "pypdf",
    "cryptography",
]
hiddenimports = []
for package in packages:
    hiddenimports += collect_submodules(package, on_error="warn")
hiddenimports += ["PIL", "PIL.Image", "PIL.ImageTk", "certifi"]

datas = []
datas += collect_data_files("rasme_kasebi_persian")
datas += collect_data_files("rasme_shared_core")
datas += [(os.path.join(PROJECT_ROOT, "VERSION.txt"), ".")]

excludes = [
    "PySide2", "PySide6", "PyQt5", "PyQt6",
    "vlc", "fitz", "PyPDF2", "pytest",
    # License issuing/registry tooling is not part of customer runtime.
    "rasme_shared_core.license_issuer", "rasme_shared_core.license_registry",
]

a = Analysis(
    [os.path.join(PROJECT_ROOT, "run_rasme.py")],
    pathex=[SRC_ROOT, PROJECT_ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RasmeKasebi",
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
    icon=os.path.join(PROJECT_ROOT, "packaging", "rasme_kasebi.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="RasmeKasebi",
)
