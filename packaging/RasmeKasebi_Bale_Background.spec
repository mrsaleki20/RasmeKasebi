# One-file, headless PyInstaller worker so the Bale service needs no installed Python.
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
SRC_ROOT = os.path.join(PROJECT_ROOT, "src")
sys.path.insert(0, SRC_ROOT)

packages = [
    "rasme_kasebi_persian.application",
    "rasme_kasebi_persian.core",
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
hiddenimports += ["certifi", "PIL", "PIL.Image"]

datas = []
datas += collect_data_files("rasme_kasebi_persian")
datas += collect_data_files("rasme_shared_core")

excludes = [
    "PySide2", "PySide6", "PyQt5", "PyQt6",
    "vlc", "fitz", "PyPDF2", "pytest",
]

a = Analysis(
    [os.path.join(PROJECT_ROOT, "run_bale_background.py")],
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
    a.binaries,
    a.datas,
    [],
    name="RasmeKasebi_Bale_Background",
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
