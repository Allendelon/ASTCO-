"""CadBridge MCP server: three tools for Blender, SketchUp, Revit and AutoCAD.

Blender, SketchUp and Revit run a bridge inside the app (TCP, localhost).
AutoCAD is driven over COM from this process (Windows + pywin32, no add-in).
Set CADBRIDGE_READONLY=1 to refuse cad_modify.
"""
from __future__ import annotations

import json
import os
import socket
import sys

import anyio
from mcp.server.fastmcp import FastMCP

from . import bridge_core

PORTS = {"blender": 47821, "sketchup": 47822, "revit": 47823}
COM_APPS = ("autocad",)
ALL_APPS = tuple(PORTS) + COM_APPS

mcp = FastMCP(
    "CadBridge",
    instructions=(
        "Drives CAD/3D apps on the user's PC by running short scripts inside them. "
        "Call cad_apps first. Blender, AutoCAD and Revit scripts are Python (names "
        "already defined: blender: bpy; autocad: app, doc, msp; revit: uiapp, doc). "
        "SketchUp scripts are Ruby. Set `result = ...` to return data. Use cad_read to "
        "inspect, cad_modify to change the model, then verify with a read."
    ),
)


class BridgeError(RuntimeError):
    pass


def call_bridge(port: int, payload: dict, timeout: float) -> dict:
    payload = dict(payload, token=bridge_core.read_token(create=False))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
            sock.settimeout(timeout + 5)
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
    except OSError as error:
        raise BridgeError(f"not reachable on 127.0.0.1:{port} ({error})") from None
    try:
        return json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
    except ValueError:
        raise BridgeError("the bridge sent an invalid reply") from None


# ---- AutoCAD over COM, on one dedicated thread that owns COM -----------------------
_com_pool = None


def _com_executor():
    global _com_pool
    if _com_pool is None:
        from concurrent.futures import ThreadPoolExecutor

        def init():
            import pythoncom  # pywin32

            pythoncom.CoInitialize()

        _com_pool = ThreadPoolExecutor(max_workers=1, initializer=init)
    return _com_pool


def _autocad_namespace() -> dict:
    import win32com.client  # pywin32

    app = win32com.client.GetActiveObject("AutoCAD.Application")
    doc = app.ActiveDocument
    return {"app": app, "doc": doc, "msp": doc.ModelSpace}


def _autocad_run(code: str, mode: str) -> dict:
    wrap = None
    if mode == "modify":
        def wrap(fn):  # noqa: E306  one undo step for the whole script
            doc = _autocad_namespace()["doc"]
            doc.StartUndoMark()
            try:
                return fn()
            finally:
                doc.EndUndoMark()
    return bridge_core.run_script(code, _autocad_namespace(), wrap)


def _autocad_available() -> str | None:
    if sys.platform != "win32":
        return "AutoCAD runs over COM and needs Windows"
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        return "pywin32 is not installed (pip install pywin32)"
    return None


# ---- tools --------------------------------------------------------------------------
def _status() -> dict:
    out = {}
    for app, port in PORTS.items():
        try:
            reply = call_bridge(port, {"op": "ping"}, 3)
            out[app] = {"connected": bool(reply.get("ok")), **(reply.get("result") or {}),
                        **({"error": reply["error"]} if not reply.get("ok") else {})}
        except BridgeError as error:
            out[app] = {"connected": False, "detail": str(error)}
    problem = _autocad_available()
    out["autocad"] = {"connected": problem is None,
                      **({"detail": problem} if problem else {"detail": "COM; connects when AutoCAD is running"})}
    return out


def _run(app: str, code: str, mode: str, timeout: int) -> str:
    app = app.lower().strip()
    if app not in ALL_APPS:
        raise ValueError(f"unknown app {app!r}; use one of {', '.join(ALL_APPS)}")
    if mode == "modify" and os.environ.get("CADBRIDGE_READONLY") == "1":
        raise PermissionError("CADBRIDGE_READONLY=1: cad_modify is disabled")
    if app in COM_APPS:
        problem = _autocad_available()
        if problem:
            raise BridgeError(problem)
        reply = _com_executor().submit(_autocad_run, code, mode).result(timeout)
    else:
        reply = call_bridge(PORTS[app], {"op": "exec", "code": code, "mode": mode,
                                         "timeout": timeout}, timeout)
    if not reply.get("ok"):
        text = f"script failed in {app}: {reply.get('error')}"
        for key in ("traceback", "stdout"):
            if reply.get(key):
                text += f"\n\n{key}:\n{str(reply[key]).strip()[-3000:]}"
        raise RuntimeError(text)
    keep = {k: reply[k] for k in ("result", "stdout", "elapsed_ms") if reply.get(k) not in (None, "")}
    return json.dumps(keep, ensure_ascii=False, indent=1, default=str)


@mcp.tool()
async def cad_apps() -> str:
    """List which apps are reachable now (Blender, SketchUp, Revit, AutoCAD)."""
    return json.dumps(await anyio.to_thread.run_sync(_status), indent=1)


@mcp.tool()
async def cad_read(app: str, code: str, timeout: int = 60) -> str:
    """Run a script that should only inspect the model. NOT sandboxed: the script
    can do anything; 'read' only means no undo step is opened for it."""
    return await anyio.to_thread.run_sync(_run, app, code, "read", timeout)


@mcp.tool()
async def cad_modify(app: str, code: str, timeout: int = 60) -> str:
    """Run a script that changes the model, wrapped in one undo step / transaction."""
    return await anyio.to_thread.run_sync(_run, app, code, "modify", timeout)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
