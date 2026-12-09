# -*- coding: utf-8 -*-
"""pyRevit extension startup script: runs the CadBridge listener inside Revit.

UNTESTED against a real Revit. Revit's API may only be touched on its own thread,
so scripts are queued and run from an ExternalEvent handler.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "lib"))

import bridge_core  # noqa: E402
from Autodesk.Revit.DB import Transaction  # noqa: E402
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler  # noqa: E402

PORT = 47823
_state = {"uiapp": None}


def _namespace():
    uiapp = _state["uiapp"]
    uidoc = uiapp.ActiveUIDocument
    return {"uiapp": uiapp, "uidoc": uidoc, "doc": uidoc.Document if uidoc else None}


def _wrap(fn):
    doc = _state["uiapp"].ActiveUIDocument.Document
    transaction = Transaction(doc, "CadBridge")
    transaction.Start()
    try:
        value = fn()
        transaction.Commit()
        return value
    except BaseException:
        transaction.RollBack()
        raise


class _Handler(IExternalEventHandler):
    def Execute(self, uiapp):
        _state["uiapp"] = uiapp
        _bridge.pump()

    def GetName(self):
        return "CadBridge"


_handler = _Handler()
_event = ExternalEvent.Create(_handler)
_bridge = bridge_core.Bridge(
    "revit", PORT, namespace=_namespace, wrap=_wrap, wake=lambda: _event.Raise(),
)
_bridge.start()
