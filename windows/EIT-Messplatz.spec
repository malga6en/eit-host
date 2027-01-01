import os
import shutil
import sys
import tkinter
from pathlib import Path


root = Path(SPECPATH).parent
try:
    tkinter.Tcl()
except tkinter.TclError:
    # Match the GUI fallback on Windows installations that need local Tcl scripts.
    tcl_directory = root / "build" / "tcl-scripts"
    shutil.copytree(Path(sys.base_prefix) / "tcl", tcl_directory, dirs_exist_ok=True)
    os.environ["TCL_LIBRARY"] = str(tcl_directory / f"tcl{tkinter.TclVersion}")
    os.environ["TK_LIBRARY"] = str(tcl_directory / f"tk{tkinter.TkVersion}")
    tkinter.Tcl()

files = [
    "config/settings.json",
    "config/eit_frequencies.json",
    "config/calibration_frequencies_calib_260911.json",
    "calibration_profiles/260911.json",
    "calibration_profiles/old/calib_mux.json",
    "calibration_profiles/old/nice.json",
    "calibration_profiles/old/nice2.json",
    "calibration_profiles/old/ohnemux.json",
]
analysis = Analysis(
    [str(root / "windows" / "launch_gui.py")],
    pathex=[str(root / "src")],
    datas=[(str(root / file), Path(file).parent.as_posix()) for file in files],
    excludes=["pandas", "pyeit", "scipy"],
    hooksconfig={"matplotlib": {"backends": ["TkAgg"]}},
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="EIT-Messplatz-Windows-x64",
    console=False,
    upx=False,
)
