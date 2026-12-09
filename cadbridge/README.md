# CadBridge

An MCP server (`cad_apps`, `cad_read`, `cad_modify`) that runs short scripts inside Blender, SketchUp, Revit and AutoCAD.

| App | How | Language | Status |
|---|---|---|---|
| Blender | add-on, localhost TCP, `bpy.app.timers` | Python | written, **not run in Blender** |
| SketchUp | Ruby plugin, localhost TCP, `UI.start_timer` | Ruby | protocol tested against stubs, **not run in SketchUp** |
| Revit | pyRevit startup script + `ExternalEvent` | Python | written, **untested** |
| AutoCAD | COM from the server (`pywin32`), no add-in | Python | written, **untested** (Windows only) |

Tested here: the shared core, the token handling, the MCP tools over stdio, and the Ruby bridge's wire protocol.

## Install (on the machine that runs the apps)

    pip install ./cadbridge            # add [autocad] for pywin32 on Windows
    cadbridge install blender          # or: sketchup --dest <Plugins dir> | revit
    cadbridge config                   # MCP client snippet

## Security

- Each bridge listens on `127.0.0.1` only and requires the token in `~/.cadbridge/token` (created mode 0600).
- Anything holding the token can run arbitrary code in your apps. Keep your client's per-call approval on.
- `cad_read` is a label, not a sandbox. `CADBRIDGE_READONLY=1` makes the server refuse `cad_modify`.
- Scripts can be steered by what is inside an open file (prompt injection). Do not open untrusted models with this connected.
