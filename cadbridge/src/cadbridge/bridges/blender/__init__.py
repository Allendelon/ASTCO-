bl_info = {
    "name": "CadBridge",
    "author": "CadBridge",
    "version": (0, 1, 0),
    "blender": (3, 0, 0),
    "category": "Development",
    "description": "Lets an MCP server run Python scripts in Blender (localhost only).",
}

import bpy

from . import bridge_core

PORT = 47821
_bridge = None


def _wrap(fn):
    try:
        return fn()
    finally:
        bpy.ops.ed.undo_push(message="CadBridge")


def _pump():
    _bridge.pump()
    return 0.1  # seconds until the next call


def register():
    global _bridge
    _bridge = bridge_core.Bridge(
        "blender", PORT,
        namespace=lambda: {"bpy": bpy, "C": bpy.context, "D": bpy.data},
        wrap=_wrap,
        info=lambda: {"blender": bpy.app.version_string},
        log=print,
    )
    if _bridge.start():
        bpy.app.timers.register(_pump, first_interval=0.1, persistent=True)


def unregister():
    global _bridge
    if bpy.app.timers.is_registered(_pump):
        bpy.app.timers.unregister(_pump)
    if _bridge is not None:
        _bridge.stop()
        _bridge = None
