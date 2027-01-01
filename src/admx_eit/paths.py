from __future__ import annotations

import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile


if getattr(sys, "frozen", False):
    BUNDLED_ROOT = Path(sys._MEIPASS)
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    PROJECT_ROOT = local_app_data / "EIT-Messplatz"
else:
    BUNDLED_ROOT = None
    PROJECT_ROOT = Path(__file__).resolve().parents[2]


def install_default_files() -> None:
    """Copy bundled configuration and profiles to the Windows user directory once."""
    if BUNDLED_ROOT is None:
        return
    for folder in ("config", "calibration_profiles"):
        for source in (BUNDLED_ROOT / folder).rglob("*.json"):
            target = PROJECT_ROOT / source.relative_to(BUNDLED_ROOT)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
            try:
                temporary.write_bytes(source.read_bytes())
                # Windows rename leaves an existing destination intact.
                temporary.rename(target)
            except FileExistsError:
                pass
            finally:
                temporary.unlink(missing_ok=True)
