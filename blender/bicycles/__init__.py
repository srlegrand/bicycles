# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Bicycles: Cycles 5.2.0 for dense fur on CPU render farms, as a render engine
for stock Blender 5.2.0.

The Blender scene is read here at every motion step and handed to the compiled
module (lib/_bicycles*.so, built by bicycles' build.sh), which renders it with
Bicycles. Fur comes from groom files bound to a skin mesh at render time; all
fur work happens on the Bicycles side, the same as from Gaffer.
"""

bl_info = {
    "name": "Bicycles",
    "author": "Bicycles authors",
    "version": (0, 1, 0),
    "blender": (5, 2, 0),
    "location": "Render Properties > Render Engine > Bicycles",
    "description": "Cycles 5.2.0 fork for dense fur, CPU only",
    "category": "Render",
}

if "bpy" in locals():
    import importlib
    importlib.reload(properties)
    importlib.reload(passes)
    importlib.reload(sync)
    importlib.reload(viewport)
    importlib.reload(engine)
    importlib.reload(ui)
else:
    from . import properties, passes, sync, viewport, engine, ui

import bpy  # noqa: E402

_classes = properties.classes + engine.classes + ui.classes


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    properties.register()
    ui.register()


def unregister():
    viewport.stop_all()
    ui.unregister()
    properties.unregister()
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
