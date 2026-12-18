# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""The BICYCLES render engine."""

import glob
import importlib.util
import os
import sys
import time

import bpy
import numpy as np

from . import sync

_module = None
_module_error = None

# What the last render did, for tests and scripts: error, cancelled, log,
# fur counts, time, memory.
LAST = {}

# Test hook: cancel a render after this many seconds, as Esc does in the UI.
TEST_CANCEL_AFTER = None


def lib_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")


def load_module():
    """The compiled module, or None with a message saying how to get it."""
    global _module, _module_error
    if _module is not None or _module_error is not None:
        return _module, _module_error
    if sys.version_info[:2] != (3, 13):
        _module_error = ("Bicycles is built for Blender 5.2.0 (Python 3.13); this Blender runs Python %d.%d"
                         % sys.version_info[:2])
        return None, _module_error
    found = sorted(glob.glob(os.path.join(lib_dir(), "_bicycles.cpython-313*.so")))
    if not found:
        _module_error = ("The Bicycles module is not built: run ./build.sh in the bicycles repository, which "
                         "puts it in %s" % lib_dir())
        return None, _module_error
    try:
        spec = importlib.util.spec_from_file_location("_bicycles", found[0])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except ImportError as e:
        _module_error = "The Bicycles module %s does not load: %s" % (found[0], e)
        return None, _module_error
    _module = mod
    return _module, None


class BicyclesRenderEngine(bpy.types.RenderEngine):
    bl_idname = "BICYCLES"
    bl_label = "Bicycles"
    bl_use_preview = False
    bl_use_eevee_viewport = True

    def _fail(self, message):
        LAST["error"] = message
        self.report({'ERROR'}, "Bicycles: " + message)
        print("Bicycles error: " + message, file=sys.stderr)

    def render(self, depsgraph):
        LAST.clear()
        LAST.update({"error": "", "cancelled": False, "log": [], "fur": [], "time": 0.0, "memory": ""})
        module, error = load_module()
        if module is None:
            self._fail(error)
            return
        try:
            desc, warnings = sync.scene_description(self, depsgraph, module)
        except sync.SyncError as e:
            self._fail(str(e))
            return
        for w in warnings:
            LAST["log"].append("Warning: " + w)
            self.report({'WARNING'}, "Bicycles: " + w)

        start = time.monotonic()

        def callback(progress, status):
            self.update_progress(min(max(progress, 0.0), 1.0))
            self.update_stats("", "Bicycles | " + status)
            if TEST_CANCEL_AFTER is not None and time.monotonic() - start > TEST_CANCEL_AFTER:
                return True
            return self.test_break()

        try:
            res = module.render(desc, callback)
        except (ValueError, TypeError) as e:
            self._fail("could not read the scene: %s" % e)
            return
        LAST.update({"cancelled": res["cancelled"], "fur": res["fur"], "time": res["time"],
                     "memory": res["memory"]})
        for line in res["log"]:
            LAST["log"].append(line)
            self.report({'WARNING'} if line.startswith("Warning") else {'INFO'}, "Bicycles " + line)
        if res["error"]:
            self._fail(res["error"])
            print(res["memory"], file=sys.stderr)
            return
        if res["cancelled"]:
            LAST["error"] = ""
            return
        w, h = res["width"], res["height"]
        pixels = np.frombuffer(res["pixels"], dtype=np.float32)
        if w * h * 4 != len(pixels):
            self._fail("the render returned %d values for %dx%d pixels" % (len(pixels), w, h))
            return
        result = self.begin_result(0, 0, w, h)
        result.layers[0].passes["Combined"].rect.foreach_set(pixels)
        self.end_result(result)
        fur = ", ".join("%d strands" % f["rendered"] for f in res["fur"])
        print("Bicycles: rendered %dx%d in %.1f s%s" % (w, h, res["time"], (", fur " + fur) if fur else ""))


classes = [BicyclesRenderEngine]
