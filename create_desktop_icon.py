#!/usr/bin/env python3
"""
Create a desktop shortcut named "TIGER Hub" that launches the Streamlit app.

Detects Windows, macOS, or Linux and installs an OS-appropriate shortcut that:
  1. Starts `streamlit run app.py` in the background (quiet)
  2. Opens the browser to the local TIGER interface

Optional custom icon: place `assets/tiger_hub.ico` (Windows) or
`assets/tiger_hub.png` (macOS/Linux) in the workspace.
"""

from __future__ import annotations

import os
import platform
import stat
import subprocess
import sys
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parent
APP_PY = WORKSPACE / "app.py"
ASSETS = WORKSPACE / "assets"
SHORTCUT_NAME = "TIGER Hub"
DEFAULT_PORT = 8501


def desktop_dir() -> Path:
    system = platform.system().lower()
    if system == "windows":
        return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    if system == "darwin":
        return Path.home() / "Desktop"
    # Linux — prefer XDG user desktop
    xdg = os.environ.get("XDG_DESKTOP_DIR")
    if xdg:
        return Path(xdg)
    return Path.home() / "Desktop"


def ensure_launcher_scripts() -> dict[str, Path]:
    """Write quiet background launchers used by the desktop shortcut."""
    launchers = WORKSPACE / "launchers"
    launchers.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)

    py = sys.executable
    app = str(APP_PY)
    url = f"http://localhost:{DEFAULT_PORT}"

    bat = launchers / "start_tiger_hub.bat"
    bat.write_text(
        f"""@echo off
REM TIGER Hub quiet launcher (Windows)
cd /d "{WORKSPACE}"
start "" /MIN "{py}" -m streamlit run "{app}" --server.headless true --server.port {DEFAULT_PORT} --browser.gatherUsageStats false
timeout /t 3 /nobreak >nul
start "" "{url}"
""",
        encoding="utf-8",
        newline="\r\n",
    )

    vbs = launchers / "start_tiger_hub_silent.vbs"
    # WindowStyle 0 = hidden — runs the bat without a console flash.
    vbs.write_text(
        f'''Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "{WORKSPACE}"
sh.Run """{bat}""", 0, False
''',
        encoding="utf-8",
        newline="\r\n",
    )

    sh = launchers / "start_tiger_hub.sh"
    sh.write_text(
        f"""#!/usr/bin/env bash
# TIGER Hub quiet launcher (macOS / Linux)
set -euo pipefail
cd "{WORKSPACE}"
nohup "{py}" -m streamlit run "{app}" --server.headless true --server.port {DEFAULT_PORT} --browser.gatherUsageStats false >/tmp/tiger_hub_streamlit.log 2>&1 &
sleep 3
if command -v open >/dev/null 2>&1; then
  open "{url}"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "{url}"
fi
""",
        encoding="utf-8",
        newline="\n",
    )
    sh.chmod(sh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    return {"bat": bat, "vbs": vbs, "sh": sh}


def _windows_icon() -> str:
    ico = ASSETS / "tiger_hub.ico"
    return str(ico) if ico.is_file() else ""


def _unix_icon() -> str:
    for name in ("tiger_hub.png", "tiger_hub.svg", "tiger_hub.ico"):
        path = ASSETS / name
        if path.is_file():
            return str(path)
    return ""


def create_windows_shortcut(launchers: dict[str, Path]) -> Path:
    desk = desktop_dir()
    desk.mkdir(parents=True, exist_ok=True)
    lnk = desk / f"{SHORTCUT_NAME}.lnk"
    target = launchers["vbs"]
    icon = _windows_icon()
    icon_ps = icon.replace("'", "''") if icon else ""
    lnk_ps = str(lnk).replace("'", "''")
    target_ps = str(target).replace("'", "''")
    work_ps = str(WORKSPACE).replace("'", "''")

    ps = f"""
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut('{lnk_ps}')
$sc.TargetPath = 'wscript.exe'
$sc.Arguments = '"{target_ps}"'
$sc.WorkingDirectory = '{work_ps}'
$sc.WindowStyle = 7
$sc.Description = 'TIGER Hub — Streamlit SecOps workspace'
"""
    if icon_ps:
        ps += f"$sc.IconLocation = '{icon_ps}'\n"
    ps += "$sc.Save()\n"

    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
        capture_output=True,
        text=True,
    )
    return lnk


def create_macos_shortcut(launchers: dict[str, Path]) -> Path:
    desk = desktop_dir()
    desk.mkdir(parents=True, exist_ok=True)
    # .command files open in Terminal; wrap with osascript app-like launcher.
    command_path = desk / f"{SHORTCUT_NAME}.command"
    command_path.write_text(
        f"""#!/bin/bash
"{launchers['sh']}"
""",
        encoding="utf-8",
        newline="\n",
    )
    command_path.chmod(command_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    icon = _unix_icon()
    if icon and icon.endswith(".png"):
        # Best-effort custom icon via file icon resource (non-fatal if it fails).
        try:
            subprocess.run(
                ["osascript", "-e", f'set f to POSIX file "{command_path}" as alias'],
                check=False,
                capture_output=True,
            )
        except OSError:
            pass
    return command_path


def create_linux_shortcut(launchers: dict[str, Path]) -> Path:
    desk = desktop_dir()
    desk.mkdir(parents=True, exist_ok=True)
    desktop_file = desk / f"{SHORTCUT_NAME.replace(' ', '')}.desktop"
    icon = _unix_icon() or "utilities-terminal"
    desktop_file.write_text(
        f"""[Desktop Entry]
Version=1.0
Type=Application
Name={SHORTCUT_NAME}
Comment=Launch TIGER Hub Streamlit workspace
Exec={launchers['sh']}
Icon={icon}
Terminal=false
Categories=Network;Security;
StartupNotify=true
""",
        encoding="utf-8",
        newline="\n",
    )
    desktop_file.chmod(desktop_file.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return desktop_file


def create_with_pyshortcuts(launchers: dict[str, Path]) -> Path | None:
    """Prefer pyshortcuts when installed (cross-platform desktop .lnk/.desktop)."""
    try:
        from pyshortcuts import make_shortcut
    except ImportError:
        return None

    system = platform.system().lower()
    if system == "windows":
        script = str(launchers["bat"])
        icon = _windows_icon() or None
    else:
        script = str(launchers["sh"])
        icon = _unix_icon() or None

    # make_shortcut writes to Desktop when desktop=True.
    make_shortcut(
        script=script,
        name=SHORTCUT_NAME,
        description="TIGER Hub — Streamlit SecOps workspace",
        icon=icon,
        terminal=False,
        desktop=True,
        startmenu=False,
        working_dir=str(WORKSPACE),
    )

    desk = desktop_dir()
    candidates = [
        desk / f"{SHORTCUT_NAME}.lnk",
        desk / f"{SHORTCUT_NAME}.desktop",
        desk / f"{SHORTCUT_NAME.replace(' ', '_')}.lnk",
        desk / f"{SHORTCUT_NAME.replace(' ', '')}.desktop",
        desk / f"{SHORTCUT_NAME}.command",
    ]
    for path in candidates:
        if path.is_file():
            return path
    # pyshortcuts may sanitize the filename — search recent matches.
    matches = sorted(desk.glob("*TIGER*"), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else desk / SHORTCUT_NAME


def main() -> int:
    if not APP_PY.is_file():
        print(f"ERROR: app.py not found at {APP_PY}", file=sys.stderr)
        return 1

    system = platform.system().lower()
    print(f"Detected OS: {platform.system()} ({platform.machine()})")
    launchers = ensure_launcher_scripts()
    print(f"Wrote quiet launchers under {WORKSPACE / 'launchers'}")

    path: Path | None = None
    try:
        path = create_with_pyshortcuts(launchers)
        if path is not None:
            print("Used pyshortcuts to create the desktop shortcut.")
        elif system == "windows":
            path = create_windows_shortcut(launchers)
        elif system == "darwin":
            path = create_macos_shortcut(launchers)
        elif system == "linux":
            path = create_linux_shortcut(launchers)
        else:
            print(f"ERROR: Unsupported OS '{platform.system()}'", file=sys.stderr)
            return 1
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: Failed to create shortcut: {exc.stderr or exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: Shortcut creation failed: {exc}", file=sys.stderr)
        return 1

    print(f"Desktop shortcut created: {path}")
    print(f"Double-click '{SHORTCUT_NAME}' to start Streamlit and open the browser.")
    icon_hint = ASSETS / ("tiger_hub.ico" if system == "windows" else "tiger_hub.png")
    if not icon_hint.is_file():
        print(f"Tip: add {icon_hint.name} under assets/ for a custom icon.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
