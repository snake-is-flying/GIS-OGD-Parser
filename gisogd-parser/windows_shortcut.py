"""Create a Windows shortcut next to the unpacked parser."""

import os
from pathlib import Path
import subprocess
import sys

from app import WINDOW_TITLE


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    environment = {
        **os.environ,
        "GISOGD_SHORTCUT_PATH": str(folder / f"{WINDOW_TITLE}.lnk"),
        "GISOGD_SHORTCUT_FOLDER": str(folder),
        "GISOGD_SHORTCUT_EXECUTABLE": str(Path(sys.executable).with_name("pythonw.exe")),
    }
    script = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($env:GISOGD_SHORTCUT_PATH)
$shortcut.TargetPath = $env:GISOGD_SHORTCUT_EXECUTABLE
$shortcut.WorkingDirectory = $env:GISOGD_SHORTCUT_FOLDER
$shortcut.Arguments = 'app.py'
$shortcut.IconLocation = (Join-Path $env:GISOGD_SHORTCUT_FOLDER 'parser.ico') + ',0'
$shortcut.Save()
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=environment, check=True)
