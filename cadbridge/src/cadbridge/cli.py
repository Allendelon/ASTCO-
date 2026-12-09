"""cadbridge serve | status | token | install <blender|sketchup|revit> | config"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
from importlib import resources
from pathlib import Path

from . import bridge_core


def _pkg(*parts: str) -> Path:
    return Path(str(resources.files("cadbridge").joinpath(*parts)))


def _blender_addon_dirs() -> list[Path]:
    home = Path.home()
    patterns = [
        str(Path(os.environ.get("APPDATA", home / "AppData/Roaming")) / "Blender Foundation/Blender/*/scripts/addons"),
        str(home / ".config/blender/*/scripts/addons"),
        str(home / "Library/Application Support/Blender/*/scripts/addons"),
    ]
    return [Path(p) for pat in patterns for p in sorted(glob.glob(pat))]


def install(app: str, dest: str | None) -> list[str]:
    bridge_core.read_token()  # create the shared secret now, owner-only
    core = _pkg("bridge_core.py")
    if app == "blender":
        targets = [Path(dest)] if dest else _blender_addon_dirs()
        if not targets:
            raise SystemExit("No Blender addons folder found. Start Blender once, or pass --dest <addons dir>.")
        out = []
        for root in targets:
            folder = root / "cadbridge"
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_pkg("bridges", "blender", "__init__.py"), folder / "__init__.py")
            shutil.copy2(core, folder / "bridge_core.py")
            out.append(f"installed {folder}")
        return out + ["Enable it: Edit > Preferences > Add-ons > search 'CadBridge'."]
    if app == "sketchup":
        if not dest:
            raise SystemExit("Pass --dest <SketchUp Plugins folder>, e.g. "
                             "%APPDATA%\\SketchUp\\SketchUp 2025\\SketchUp\\Plugins")
        Path(dest).mkdir(parents=True, exist_ok=True)
        shutil.copy2(_pkg("bridges", "sketchup", "cadbridge.rb"), Path(dest) / "cadbridge.rb")
        return [f"installed {Path(dest) / 'cadbridge.rb'}", "Restart SketchUp."]
    if app == "revit":
        folder = Path(dest) if dest else bridge_core_home() / "pyrevit" / "CadBridge.extension"
        (folder / "lib").mkdir(parents=True, exist_ok=True)
        shutil.copy2(_pkg("bridges", "revit", "startup.py"), folder / "startup.py")
        shutil.copy2(core, folder / "lib" / "bridge_core.py")
        return [f"installed {folder}",
                "Register the parent folder as a pyRevit extensions path, then reload pyRevit. UNTESTED."]
    raise SystemExit("autocad needs no install: it is driven over COM (pip install pywin32 on Windows).")


def bridge_core_home() -> Path:
    return Path(bridge_core.home_dir())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="cadbridge")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the MCP server over stdio (default)")
    sub.add_parser("status", help="show which apps are reachable")
    sub.add_parser("config", help="print the MCP client config snippet")
    inst = sub.add_parser("install", help="install an in-app bridge")
    inst.add_argument("app", choices=["blender", "sketchup", "revit", "autocad"])
    inst.add_argument("--dest", help="override the install folder")
    args = parser.parse_args(argv)

    if args.cmd in (None, "serve"):
        from .server import main as serve

        serve()
    elif args.cmd == "status":
        from .server import _status

        print(json.dumps(_status(), indent=1))
    elif args.cmd == "config":
        print(json.dumps({"mcpServers": {"cadbridge": {"command": sys.argv[0] if args.cmd else "cadbridge",
                                                        "args": ["serve"]}}}, indent=2))
    elif args.cmd == "install":
        print("\n".join(install(args.app, args.dest)))


if __name__ == "__main__":
    main()
