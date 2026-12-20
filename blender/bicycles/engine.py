# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""The BICYCLES render engine."""

import functools
import glob
import importlib.util
import os
import sys
import time

import bpy
import numpy as np

from . import passes, shading, sync, viewport

_module = None
_module_error = None

# What the last render did, for tests and scripts: error, cancelled, log,
# fur counts, time, memory.
LAST = {}

# Test hook: cancel a render after this many seconds, as Esc does in the UI.
TEST_CANCEL_AFTER = None
# Test hooks: render as in the UI (display updates every second or two instead
# of every 30 s as in blender -b), and put tile files in another directory.
TEST_HEADLESS = None
TEST_TEMP_DIR = None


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
    # Materials and worlds are Blender's own shader node trees.
    bl_use_shading_nodes_custom = False

    def _fail(self, message):
        LAST["error"] = message
        self.report({'ERROR'}, "Bicycles: " + message)
        print("Bicycles error: " + message, file=sys.stderr)

    # Rendered viewport shading (viewport.py). The session lives in a
    # ViewportState, stopped when Blender frees the engine.
    _vp = None
    _vp_draw = None

    def __del__(self):
        state = getattr(self, "_vp", None)
        if state is not None:
            state.stop()

    def _viewport_state(self):
        if self._vp is None:
            module, error = load_module()
            if module is not None and not hasattr(module, "viewport_start"):
                module, error = None, ("The Bicycles module in %s predates Rendered viewports: run ./build.sh "
                                       "again" % lib_dir())
            if module is None:
                self._viewport_fail(error)
                return None
            self._vp = viewport.ViewportState(module)
            self._vp_draw = viewport.ViewportDraw()
        return self._vp

    def _viewport_fail(self, message):
        # Shown where Blender's Cycles shows its own viewport errors, and kept
        # in LAST for scripts.
        LAST["viewport_error"] = message
        self.update_stats("", "Bicycles: " + message)

    def view_update(self, context, depsgraph):
        state = self._viewport_state()
        if state is None:
            return
        if state.ignore_updates:
            # The frame changes that read the skins' rest poses.
            state.ignore_updates = False
        else:
            kind = viewport.update_kind(depsgraph) or ""
            if kind == "scene":
                state.need_sync = True
                viewport.forget_edited_rests(depsgraph, state.synced_frame)
            else:
                state.need_shading = state.need_shading or "shading" in kind
                state.need_transform = state.need_transform or "transform" in kind or "object" in kind
        self._viewport_sync(context, depsgraph)

    def view_draw(self, context, depsgraph):
        state = self._viewport_state()
        if state is None:
            return
        self._viewport_sync(context, depsgraph)
        try:
            view = viewport.view_camera(context, depsgraph)
        except sync.SyncError as e:
            state.error = str(e)
            view = None
        if view is not None:
            state.show(view)
        if state.frame is not None:
            import gpu
            if state.frame_new:
                self._vp_draw.update(*state.frame)
                state.frame_new = False
            gpu.state.blend_set('ALPHA_PREMULT')
            self.bind_display_space_shader(depsgraph.scene)
            self._vp_draw.draw()
            self.unbind_display_space_shader()
            gpu.state.blend_set('NONE')
        for line in state.log_new:
            self.report({'WARNING'} if line.startswith("Warning") else {'ERROR'}, "Bicycles " + line)
        state.log_new = []
        LAST["viewport_log"] = list(state.log)
        message = state.error or state.rest_error
        if message:
            self._viewport_fail(message)
        elif state.reading_rests:
            self.update_stats("", "Bicycles | Reading the skins' rest poses")
        elif state.building:
            self.update_stats("", "Bicycles | Building the scene")
        else:
            self.update_stats("", "Bicycles | " + (state.status or "Starting"))
        if not state.idle():
            state.wake()

    def _viewport_sync(self, context, depsgraph):
        """Syncs the scene and builds the session again when the scene or a
        setting changed."""
        state = self._vp
        signature = viewport.settings_signature(depsgraph)
        if signature != state.signature:
            state.need_sync = True
        shading_signature = viewport.shading_signature(depsgraph)
        if shading_signature != state.shading_signature:
            # The world's or a light's own settings, or the integrator's,
            # the film's and the viewport's samples (Light Paths, Viewport
            # Sampling and their presets), which Blender changes without a
            # depsgraph update: changed in place.
            state.shading_signature = shading_signature
            state.need_shading = True
        if state.reading_rests:
            return
        if not state.need_sync:
            if state.need_shading:
                self._viewport_shade(depsgraph)
            if state.need_transform and not state.need_sync:
                self._viewport_move(depsgraph)
            if not state.need_sync:
                return
        state.signature = signature
        state.need_shading = False
        state.need_transform = False
        state.requested = sync.requested_object_attributes()
        state.synced_frame = depsgraph.scene.frame_current
        state.need_sync = False
        state.rest_error = ""
        state.error = ""
        LAST.pop("viewport_error", None)
        try:
            view = viewport.view_camera(context, depsgraph)
        except sync.SyncError as e:
            state.error = str(e)
            return
        files = shading.begin_images(TEST_TEMP_DIR)
        try:
            placements = {}
            desc, warnings = sync.scene_description(self, depsgraph, state.module, view, placements)
        except sync.NeedRest as e:
            files.cleanup()
            again = [k for k in e.keys if k in state.rests_read]
            if again:
                # Read once already and still not the skin's mesh: its vertex
                # count changes between the bind frame and this one.
                state.error = "Fur on %s: the skin's mesh at frame %d is not its mesh at this frame: the " \
                              "groom cannot be bound to it" % again[0]
                return
            state.reading_rests = True
            state.ignore_updates = True
            bpy.app.timers.register(functools.partial(viewport._read_rests, state, depsgraph.scene.name,
                                                      list(e.keys)), first_interval=0.0)
            state.wake()
            return
        except sync.SyncError as e:
            files.cleanup()
            state.error = str(e)
            return
        except Exception:
            files.cleanup()
            raise
        finally:
            shading.end_images(keep=True)
        for w in warnings:
            self.report({'WARNING'}, "Bicycles: " + w)
        LAST["viewport_warnings"] = list(warnings)
        if TEST_TEMP_DIR is not None:
            desc["temp_dir"] = TEST_TEMP_DIR
        state.placements = placements
        state.start(desc, view, files)

    def _viewport_shade(self, depsgraph):
        """Changes the session's materials, world and lights in place; asks
        for a new scene when they cannot change in place."""
        state = self._vp
        if state.building:
            # Changed in place once the scene being built is there.
            state.wake()
            return
        if sync.requested_object_attributes() != state.requested:
            # A material reads an Object or Instancer attribute the objects
            # were not given.
            state.rebuild_reason = "the materials read other object attributes"
            state.need_sync = True
            return
        files = shading.begin_images(TEST_TEMP_DIR)
        try:
            desc, warnings = sync.shading_description(depsgraph)
        except sync.SyncError as e:
            files.cleanup()
            state.need_shading = False
            state.error = str(e)
            return
        except Exception:
            files.cleanup()
            raise
        finally:
            shading.end_images(keep=True)
        r = state.update(desc, files)
        if r == "busy":
            state.wake()
            return
        state.need_shading = False
        if r == "rebuild":
            state.need_sync = True
            return
        state.error = ""
        LAST.pop("viewport_error", None)
        for w in warnings:
            self.report({'WARNING'}, "Bicycles: " + w)
        LAST["viewport_warnings"] = list(warnings)

    def _viewport_move(self, depsgraph):
        """Moves the session's objects and changes their own settings in place,
        furs following their skins; asks for a new scene when anything else
        about them changed."""
        state = self._vp
        if state.building:
            # Moved in place once the scene being built is there.
            state.wake()
            return
        if sync.requested_object_attributes() != state.requested:
            state.rebuild_reason = "the materials read other object attributes"
            state.need_sync = True
            return
        objects, placements = sync.transform_description(depsgraph)
        r = state.move(objects, placements)
        if r == "busy":
            state.wake()
            return
        state.need_transform = False
        if r == "rebuild":
            state.need_sync = True

    def update_render_passes(self, scene=None, renderlayer=None):
        passes.register_passes(self, scene, renderlayer)

    def render(self, depsgraph):
        # Packed and generated images are written to files for the render and
        # deleted when it ends, however it ends.
        shading.begin_images(TEST_TEMP_DIR)
        try:
            self._render(depsgraph)
        finally:
            shading.end_images()

    def _render(self, depsgraph):
        LAST.clear()
        LAST.update({"error": "", "cancelled": False, "log": [], "fur": [], "time": 0.0, "memory": "",
                     "updates": 0, "update_means": []})
        module, error = load_module()
        if module is None:
            self._fail(error)
            return
        try:
            desc, warnings = sync.scene_description(self, depsgraph, module)
        except sync.SyncError as e:
            self._fail(str(e))
            return
        view_layer = depsgraph.view_layer
        for w in warnings:
            LAST["log"].append("Warning: " + w)
            self.report({'WARNING'}, "Bicycles: " + w)
        if TEST_HEADLESS is not None:
            desc["headless"] = TEST_HEADLESS
        if TEST_TEMP_DIR is not None:
            desc["temp_dir"] = TEST_TEMP_DIR

        start = time.monotonic()

        def callback(progress, status):
            self.update_progress(min(max(progress, 0.0), 1.0))
            self.update_stats("", "Bicycles | " + status)
            if TEST_CANCEL_AFTER is not None and time.monotonic() - start > TEST_CANCEL_AFTER:
                return True
            return self.test_break()

        def update(x, y, w, h, pixels):
            # Progressive display: the latest partial result of the rendered
            # region (or of one tile), shown and then dropped, as Cycles does.
            px = np.frombuffer(pixels, dtype=np.float32)
            if w * h * 4 != len(px):
                return
            result = self.begin_result(x, y, w, h)
            if result is None:
                return
            try:
                result.layers[0].passes["Combined"].rect.foreach_set(px)
                self.update_result(result)
            finally:
                self.end_result(result, cancel=True)
            LAST["updates"] += 1
            if len(LAST["update_means"]) < 100:
                LAST["update_means"].append(float(px.reshape(-1, 4)[:, :3].mean()))

        try:
            res = module.render(desc, callback, update)
        except (ValueError, TypeError) as e:
            self._fail("could not read the scene: %s" % e)
            return
        LAST.update({"cancelled": res["cancelled"], "fur": res["fur"], "time": res["time"],
                     "memory": res["memory"], "rss_rendered": res.get("rss_rendered", 0),
                     "heap_allocator": res.get("heap_allocator", "")})
        fields = passes.metadata(view_layer.name, res, getattr(module, "version", "Bicycles"),
                                 [f["name"] for f in desc.get("furs", [])])
        if res.get("cryptomatte"):
            fields.update(passes.cryptomatte_metadata(view_layer.name, view_layer, res["cryptomatte"]))
        LAST["metadata"] = fields
        for line in res["log"]:
            LAST["log"].append(line)
            self.report({'WARNING'} if line.startswith("Warning") else {'INFO'}, "Bicycles " + line)
        if res["error"]:
            self._fail(res["error"])
            print(res["memory"], file=sys.stderr)
            return
        w, h = res["width"], res["height"]
        if res["cancelled"]:
            LAST["error"] = ""
            if w * h == 0:
                return  # Cancelled before anything was rendered.
            # Otherwise keep what was rendered, as Cycles does.
        elif w * h == 0:
            self._fail("the render ended without an image")
            return
        pixels = np.frombuffer(res["pixels"], dtype=np.float32)
        if w * h * 4 != len(pixels):
            self._fail("the render returned %d values for %dx%d pixels" % (len(pixels), w, h))
            return
        result = self.begin_result(0, 0, w, h)
        layer = result.layers[0]
        layer.passes["Combined"].rect.foreach_set(pixels)
        written = []
        for name, (channels, data) in res.get("passes", {}).items():
            p = layer.passes.get(name)
            values = np.frombuffer(data, dtype=np.float32)
            if p is None or p.channels != channels or len(values) != w * h * channels:
                LAST["log"].append("Warning: the %s pass could not be written" % name)
                self.report({'WARNING'}, "Bicycles: the %s pass could not be written" % name)
                continue
            p.rect.foreach_set(values)
            written.append(name)
        self.end_result(result)
        # Into the full render result, as Blender's Cycles writes its own, so
        # Blender saves them with the image (EXR headers, PNG text).
        full = self.get_result()
        if full is not None:
            for key, value in fields.items():
                full.stamp_data_add_field(key, value)
        LAST.update({"width": w, "height": h, "final_mean": float(pixels.reshape(-1, 4)[:, :3].mean()),
                     "passes": written})
        fur = ", ".join("%d strands" % f["rendered"] for f in res["fur"])
        print("Bicycles: rendered %dx%d in %.1f s%s; Blender held %d MiB at the end of the render (%s)" % (
            w, h, res["time"], (", fur " + fur) if fur else "", res.get("rss_rendered", 0) >> 20,
            res.get("heap_allocator", "")))


classes = [BicyclesRenderEngine]
