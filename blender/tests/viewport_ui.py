# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Rendered viewport in Blender's UI (under Xvfb, see viewport_ui.sh): the 3D
viewport switched to Rendered shading with Bicycles, driven by timers as a user
would drive it. Settings come from the environment:

  BICYCLES_UI_OUT       folder for the screenshots, the log and RESULT
  BICYCLES_UI_SCENE     "sphere" (the test scene, made here) or "alab" (the scene
                        blender/alab_scene.py --viewport sets up, run before this)
  BICYCLES_UI_TIMEOUT   seconds to wait for each picture (default 600)

Checked, in order: looking through the camera, the viewport's picture inside
the camera frame against a final render (sphere), the same with the view zoomed
and panned in camera view (Blender's own projection of the camera frame against
Bicycles'); an orbit keeps the scene (no rebuild); a fur material and a light
edited change the scene in place (no rebuild, the fur kept); the furred
character moved (its topmost parent, under an Empty added for the test) moves in
place, the fur following its skin (no rebuild); meshes other than the skin
hidden from camera rays (or the skin's pass index, on the sphere) change in
place (no rebuild); an edit builds it again;
Solid shading stops the session; Rendered again, then quitting Blender while it
builds. Prints "RESULT <json>"; Blender's exit code is 0 when every check
passed."""

import json
import math
import os
import subprocess
import sys
import time

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

OUT = os.environ.get("BICYCLES_UI_OUT", "/tmp/bicycles_ui")
SCENE = os.environ.get("BICYCLES_UI_SCENE", "sphere")
TIMEOUT = float(os.environ.get("BICYCLES_UI_TIMEOUT", "600"))
HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(OUT, exist_ok=True)
RESULT = {"scene": SCENE, "checks": {}}
FAILED = []
DRIVER = None


def check(name, ok, **detail):
    if DRIVER is not None:
        detail["seconds"] = round(time.monotonic() - DRIVER.t0, 1)
    RESULT["checks"][name] = dict(detail, ok=bool(ok))
    if not ok:
        FAILED.append(name)
    print("UI check %s: %s %s" % (name, "ok" if ok else "FAILED", json.dumps(detail, default=str)), flush=True)


def finish():
    import resource
    RESULT["peak_rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss >> 10
    RESULT["ok"] = not FAILED
    RESULT["failed"] = FAILED
    print("RESULT " + json.dumps(RESULT, default=str), flush=True)
    with open(os.path.join(OUT, "result.json"), "w") as f:
        json.dump(RESULT, f, indent=1, default=str)


def screenshot(name):
    path = os.path.join(OUT, name)
    subprocess.run(["import", "-window", "root", path], check=False)
    return path


def view3d():
    for win in bpy.context.window_manager.windows:
        areas = [a for a in win.screen.areas if a.type == 'VIEW_3D']
        if areas:
            area = max(areas, key=lambda a: a.width * a.height)
            region = next(r for r in area.regions if r.type == 'WINDOW')
            return win, area, region, area.spaces.active
    return None


def states():
    from bicycles import viewport
    return list(viewport._STATES)


def to_display(px):
    c = np.clip(px[:, :, :3], 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def camera_rect(scene, region, rv3d):
    """The camera frame in region pixels, as Blender itself projects it."""
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    cam = scene.camera
    corners = [cam.matrix_world @ v for v in cam.data.view_frame(scene=scene)]
    pts = [location_3d_to_region_2d(region, rv3d, c) for c in corners]
    xs, ys = [p.x for p in pts], [p.y for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def resample(img, rect, w, h):
    """The rect of img (rows bottom to top) as w x h pixels, each the mean of
    the pixels it covers (a box filter, close to a final render's pixel
    filter at this size)."""
    x0, y0, x1, y1 = rect
    xb = np.clip(np.round(x0 + np.arange(w + 1) * (x1 - x0) / w).astype(int), 0, img.shape[1])
    yb = np.clip(np.round(y0 + np.arange(h + 1) * (y1 - y0) / h).astype(int), 0, img.shape[0])
    sub = img[yb[0]:yb[-1], xb[0]:xb[-1]].astype(np.float64)
    sums = np.add.reduceat(np.add.reduceat(sub, yb[:-1] - yb[0], axis=0), xb[:-1] - xb[0], axis=1)
    counts = np.outer(np.diff(yb), np.diff(xb))[:, :, None]
    return (sums / np.maximum(counts, 1)).astype(np.float32)


def centroid(mask):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return float(xs.mean()), float(ys.mean())


class Driver:
    def __init__(self):
        self.stage = "setup"
        self.t0 = time.monotonic()
        self.final = None
        self.generation = None
        self.frames = {}

    def wait_done(self):
        """The viewport's state once its picture is finished, else None."""
        st = states()
        if len(st) != 1:
            return None
        s = st[0]
        if s.error or s.rest_error:
            return s
        if s.frame is not None and s.done and not s.building and not s.need_sync and not s.need_shading and \
                not s.need_transform and not s.reading_rests:
            return s
        return None

    def timed_out(self):
        return time.monotonic() - self.t0 > TIMEOUT

    def next(self, stage):
        self.stage = stage
        self.t0 = time.monotonic()

    def __call__(self):
        try:
            return self.step()
        except Exception as e:  # noqa: BLE001 - reported, then Blender quits
            import traceback
            traceback.print_exc()
            check("no exception", False, error=str(e), stage=self.stage)
            finish()
            bpy.ops.wm.quit_blender()
            return None

    def frame_of(self, s):
        w, h, px = s.frame[:3]
        return np.frombuffer(px, dtype=np.float32).reshape(h, w, 4)

    def step(self):
        v = view3d()
        if v is None:
            return 0.5
        win, area, region, space = v
        rv3d = space.region_3d
        scene = bpy.context.scene

        if self.stage == "setup":
            if SCENE == "sphere" and self.final is None:
                self.setup_sphere()
                return 0.5
            if SCENE == "sphere":
                pass
            elif not any(getattr(o, "bicycles_fur", None) and o.bicycles_fur.enabled for o in scene.objects):
                return 1.0  # alab_scene.py sets the scene up from a timer of its own
            # The furred character under an Empty of its own, moved later
            # ("move"): an animated character's own transforms may come from
            # its cache, so the test moves a parent.
            root = self.fur(scene).bicycles_fur.skin
            while root.parent is not None:
                root = root.parent
            self.mover = bpy.data.objects.new("bicycles_ui_mover", None)
            scene.collection.objects.link(self.mover)
            root.parent = self.mover
            space.shading.type = 'RENDERED'
            rv3d.view_perspective = 'CAMERA'
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.view3d.view_center_camera()
            self.next("camera")
            return 0.5

        if self.stage == "camera":
            s = self.wait_done()
            if s is None:
                if self.timed_out():
                    check("camera view renders", False, status=[x.status for x in states()])
                    return self.end()
                return 0.5
            px = self.frame_of(s)
            self.generation = s.generation
            screenshot("viewport_camera.png")
            # A new session's first passes render at an eighth of the
            # resolution (Cycles' first guess), the last at full.
            frames = list(s.frames_since_reset)
            check("camera view's first pictures at a lower resolution, the last at full",
                  bool(frames) and frames[0][0] < frames[0][2] and frames[-1][0] == frames[-1][2] and
                  all(f[2:4] == (region.width, region.height) for f in frames),
                  frames=[[f[0], f[1], f[2], f[3], round(f[4], 2)] for f in frames[:8]])
            self.frames["camera"] = px
            check("camera view renders", not s.error and not s.rest_error and px.shape[:2] ==
                  (region.height, region.width), error=s.error or s.rest_error, status=s.status,
                  size=list(px.shape), log=s.log[-5:])
            if self.final is not None:
                self.compare_final("camera frame", px, scene, region, rv3d)
            # Zoomed and panned in camera view: Bicycles' viewplane against
            # Blender's projection of the camera frame.
            rv3d.view_camera_zoom = 12.0
            rv3d.view_camera_offset = (0.06, -0.04)
            self.next("camera_zoomed")
            return 0.5

        if self.stage == "camera_zoomed":
            s = self.wait_done()
            if s is None:
                if self.timed_out():
                    check("camera zoomed renders", False)
                    return self.end()
                return 0.5
            px = self.frame_of(s)
            screenshot("viewport_camera_zoomed.png")
            check("camera zoom keeps the scene", s.generation == self.generation, generation=s.generation)
            if self.final is not None:
                self.compare_final("camera zoomed", px, scene, region, rv3d)
            # Orbit: out of the camera, around the skin's centre, turned 35
            # degrees about Z, a little closer than the camera.
            skin = self.fur(scene).bicycles_fur.skin
            ev = skin.evaluated_get(bpy.context.evaluated_depsgraph_get())
            centre = sum((ev.matrix_world @ Vector(c) for c in ev.bound_box), Vector()) / 8.0
            cam = scene.camera.matrix_world
            rv3d.view_perspective = 'PERSP'
            rv3d.view_location = centre
            rv3d.view_distance = (cam.translation - centre).length * 0.8
            rv3d.view_rotation = Quaternion((0, 0, 1), math.radians(35)) @ cam.to_quaternion()
            self.next("orbit")
            return 0.5

        if self.stage == "orbit":
            s = self.wait_done()
            if s is None:
                st = states()
                # The first pictures after the orbit come at a lower
                # resolution (Cycles' resolution divider), drawn over the
                # whole viewport: one screenshot of them.
                if st and st[0].frame is not None and "orbit_low" not in self.frames:
                    w, h, _, fw, fh = st[0].frame
                    if st[0].frames_since_reset and w < fw:
                        self.frames["orbit_low"] = (w, h, fw, fh)
                        screenshot("viewport_orbit_low_resolution.png")
                if self.timed_out():
                    check("orbit renders", False)
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            screenshot("viewport_orbit.png")
            diff = float(np.abs(px[:, :, :3] - self.frames["camera"][:, :, :3]).mean())
            check("orbit keeps the scene", s.generation == self.generation and diff > 1e-3 and not s.error,
                  generation=s.generation, first=self.generation, diff=diff, status=s.status)
            frames = list(s.frames_since_reset)
            low = [f for f in frames if f[0] < f[2] and f[1] < f[3]]
            # Cycles picks the resolution of the first passes after a move
            # from how long a sample took: the sphere renders fast enough at
            # full resolution, the ALab stoat does not.
            check("orbit's pictures drawn over the viewport" + (", the first at a lower resolution"
                                                               if SCENE == "alab" else ""),
                  (bool(low) and frames[0][0] < frames[0][2] or SCENE != "alab") and
                  px.shape[:2] == (region.height, region.width) and
                  all(f[2:4] == (region.width, region.height) for f in frames),
                  frames=[[f[0], f[1], f[2], f[3], round(f[4], 2)] for f in frames[:8]],
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  full_picture_seconds=next((round(f[4], 2) for f in frames if f[0] == f[2]), None))
            if self.final is not None:
                self.compare_free_view(px, scene, region, space, rv3d, 'PERSP')
                rv3d.view_perspective = 'ORTHO'
                self.next("ortho")
                return 0.5
            self.material_edit(scene, s, px)
            # As the Properties editor does after an edit.
            area.tag_redraw()
            self.next("material")
            return 0.5

        if self.stage == "ortho":
            s = self.wait_done()
            if s is None:
                if self.timed_out():
                    check("orthographic view renders", False)
                    return self.end()
                return 0.5
            px = self.frame_of(s)
            screenshot("viewport_ortho.png")
            self.compare_free_view(px, scene, region, space, rv3d, 'ORTHO')
            # Performance > Viewport > Pixel Size 2: a new session whose
            # every pass renders at half the resolution, drawn over the whole
            # viewport, as Blender's Cycles.
            self.generation = s.generation
            scene.render.preview_pixel_size = '2'
            area.tag_redraw()
            self.next("pixel_size")
            return 0.5

        if self.stage == "pixel_size":
            s = self.wait_done()
            if s is None or s.generation == self.generation:
                if self.timed_out():
                    check("pixel size 2 renders at half resolution", False)
                    return self.end()
                return 0.5
            screenshot("viewport_pixel_size_2.png")
            w, h, _, fw, fh = s.frame
            check("pixel size 2 renders at half resolution",
                  s.generation > self.generation and not s.error and (w, h) == (region.width // 2, region.height // 2)
                  and (fw, fh) == (region.width, region.height),
                  frame=[w, h, fw, fh], region=[region.width, region.height], status=s.status)
            self.generation = s.generation
            # Back to Automatic: a new session again, then the material edit.
            scene.render.preview_pixel_size = 'AUTO'
            area.tag_redraw()
            self.next("pixel_size_back")
            return 0.5

        if self.stage == "pixel_size_back":
            s = self.wait_done()
            if s is None or s.generation == self.generation:
                if self.timed_out():
                    check("pixel size back to Automatic renders", False)
                    return self.end()
                return 0.5
            self.material_edit(scene, s, self.frame_of(s).copy())
            area.tag_redraw()
            self.next("material")
            return 0.5

        if self.stage == "material":
            s = self.wait_done()
            if s is None or s.updates == self.updates:
                if self.timed_out():
                    check("a material and a light edited change the scene in place", False,
                          status=[x.status for x in states()], updates=[x.updates for x in states()],
                          rebuild=[x.rebuild_reason for x in states()])
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            screenshot("viewport_material_edit.png")
            seconds = time.monotonic() - self.t0
            frames = list(s.frames_since_reset)
            diff = float(np.abs(px[:, :, :3] - self.before_material[:, :, :3]).mean())
            check("a material and a light edited change the scene in place",
                  s.generation == self.generation and s.builds == self.builds and s.updates == self.updates + 1 and
                  diff > 1e-3 and not s.error,
                  generation=s.generation, first=self.generation, builds=s.builds, updates=s.updates, diff=diff,
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
            # The character moved to the right as the camera sees it, by a
            # tenth of its width: moved in place, the fur following its skin.
            self.moves, self.before_move = s.moves, px.copy()
            skin = self.fur(scene).bicycles_fur.skin
            ev = skin.evaluated_get(bpy.context.evaluated_depsgraph_get())
            right = (scene.camera.matrix_world.to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
            along = [(ev.matrix_world @ Vector(c)).dot(right) for c in ev.bound_box]
            self.mover.location = self.mover.location + right * (max(along) - min(along)) * 0.1
            area.tag_redraw()
            self.next("move")
            return 0.5

        if self.stage == "move":
            s = self.wait_done()
            if s is None or s.moves == self.moves:
                if self.timed_out():
                    check("the furred character moved moves in place", False,
                          status=[x.status for x in states()], moves=[x.moves for x in states()],
                          rebuild=[x.rebuild_reason for x in states()])
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            screenshot("viewport_move.png")
            seconds = time.monotonic() - self.t0
            frames = list(s.frames_since_reset)
            diff = float(np.abs(px[:, :, :3] - self.before_move[:, :, :3]).mean())
            # The fur's own colour moved right: the centroid of what differs
            # from the background shifts right on screen.
            bg = px[0, 0, :3]
            c0 = centroid(np.abs(self.before_move[:, :, :3] - bg).sum(2) > 0.05)
            c1 = centroid(np.abs(px[:, :, :3] - bg).sum(2) > 0.05)
            shift = None if c0 is None or c1 is None else c1[0] - c0[0]
            check("the furred character moved moves in place",
                  s.generation == self.generation and s.builds == self.builds and s.moves == self.moves + 1 and
                  diff > 1e-3 and shift is not None and shift > 1.0 and not s.error,
                  generation=s.generation, first=self.generation, builds=s.builds, moves=s.moves, diff=diff,
                  centroid_shift_px=shift,
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
            # An object's own settings changed: the meshes other than the
            # fur's skin (the stoat's eyes, teeth, claws) hidden from camera
            # rays, or on the test sphere (no other mesh) the skin's pass
            # index. Changed in place, the fur kept.
            self.moves, self.before_settings = s.moves, px.copy()
            skin = self.fur(scene).bicycles_fur.skin
            self.hidden = [o.name for o in scene.objects if o.type == 'MESH' and o != skin and o.name != "ground"
                           and o.visible_camera]
            for name in self.hidden:
                scene.objects[name].visible_camera = False
            if not self.hidden:
                skin.pass_index = 5
            area.tag_redraw()
            self.next("settings")
            return 0.5

        if self.stage == "settings":
            s = self.wait_done()
            if s is None or s.moves == self.moves:
                if self.timed_out():
                    check("an object's settings changed change in place", False,
                          status=[x.status for x in states()], moves=[x.moves for x in states()],
                          rebuild=[x.rebuild_reason for x in states()])
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            screenshot("viewport_settings.png")
            seconds = time.monotonic() - self.t0
            frames = list(s.frames_since_reset)
            diff = float(np.abs(px[:, :, :3] - self.before_settings[:, :, :3]).mean())
            check("an object's settings changed change in place",
                  s.generation == self.generation and s.builds == self.builds and s.moves == self.moves + 1 and
                  (diff > 1e-4 or not self.hidden) and not s.error,
                  generation=s.generation, first=self.generation, builds=s.builds, moves=s.moves, diff=diff,
                  hidden=self.hidden,
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
            # A warm rim light added beside the furred character: the lights
            # change in place, the fur and the BVHs kept.
            self.updates, self.before_light = s.updates, px.copy()
            self.add_rim_light(scene)
            area.tag_redraw()
            self.next("light")
            return 0.5

        if self.stage in ("light", "light_hidden"):
            s = self.wait_done()
            if s is None or s.updates == self.updates:
                if self.timed_out():
                    check("a light added or hidden changes in place" if self.stage == "light" else
                          "a light hidden changes in place", False,
                          status=[x.status for x in states()], updates=[x.updates for x in states()],
                          builds=[x.builds for x in states()], rebuild=[x.rebuild_reason for x in states()])
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            seconds = time.monotonic() - self.t0
            frames = list(s.frames_since_reset)
            same = s.generation == self.generation and s.builds == self.builds and \
                s.updates == self.updates + 1 and not s.error
            if self.stage == "light":
                screenshot("viewport_light.png")
                diff = float(np.abs(px[:, :, :3] - self.before_light[:, :, :3]).mean())
                check("a light added changes in place", same and diff > 1e-3,
                      generation=s.generation, first=self.generation, builds=s.builds, updates=s.updates,
                      diff=diff, first_picture_seconds=round(frames[0][4], 2) if frames else None,
                      done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
                # Hidden again (Disable in Viewports; Disable in Renders
                # leaves it in the viewport, as in Blender's Cycles): the
                # picture before it.
                self.updates, self.light_diff = s.updates, diff
                scene.objects["bicycles_ui_rim"].hide_viewport = True
                area.tag_redraw()
                self.next("light_hidden")
                return 0.5
            screenshot("viewport_light_hidden.png")
            back = float(np.abs(px[:, :, :3] - self.before_light[:, :, :3]).mean())
            check("a light hidden changes in place, giving the picture before it", same and back < 1e-3,
                  generation=s.generation, first=self.generation, builds=s.builds, updates=s.updates,
                  diff_to_before_light=back, light_diff=self.light_diff,
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
            # Fewer viewport samples, then a Light Paths preset (Direct Light)
            # from the menus' operator, as a click on the preset runs it: the
            # addon sees the settings change (the operator's depsgraph update,
            # or the next redraw) and changes the integrator and the samples
            # in place, in one update, the fur and the BVHs kept.
            self.updates, self.before_paths, self.fur_made = s.updates, px.copy(), s.fur_made
            from bicycles import ui
            scene.bicycles.preview_samples = max(1, scene.bicycles.preview_samples // 2)
            bpy.ops.script.execute_preset(
                filepath=os.path.join(ui.PRESETS_ROOT, "presets", "bicycles", "integrator", "Direct_Light.py"),
                menu_idname="RENDER_PT_bicycles_integrator_presets")
            area.tag_redraw()
            self.next("light_paths")
            return 0.5

        if self.stage == "light_paths":
            s = self.wait_done()
            if s is None or s.updates == self.updates:
                if self.timed_out():
                    check("a Light Paths preset changes in place", False,
                          status=[x.status for x in states()], updates=[x.updates for x in states()],
                          builds=[x.builds for x in states()], rebuild=[x.rebuild_reason for x in states()])
                    return self.end()
                return 0.1
            px = self.frame_of(s)
            screenshot("viewport_light_paths.png")
            seconds = time.monotonic() - self.t0
            frames = list(s.frames_since_reset)
            diff = float(np.abs(px[:, :, :3] - self.before_paths[:, :, :3]).mean())
            check("a Light Paths preset and the viewport's samples change in place",
                  s.generation == self.generation and s.builds == self.builds and s.updates == self.updates + 1
                  and s.fur_made == self.fur_made and diff > 1e-4 and not s.error,
                  generation=s.generation, first=self.generation, builds=s.builds, updates=s.updates, diff=diff,
                  fur_made=s.fur_made, fur_made_before=self.fur_made,
                  mean_before=float(self.before_paths[:, :, :3].mean()), mean_after=float(px[:, :, :3].mean()),
                  samples=scene.bicycles.preview_samples,
                  first_picture_seconds=round(frames[0][4], 2) if frames else None,
                  done_seconds=round(seconds, 1), status=s.status, log=s.log[-5:])
            self.edit(scene)
            area.tag_redraw()
            self.next("edit")
            return 0.5

        if self.stage == "edit":
            s = self.wait_done()
            if s is None or s.generation == self.generation:
                if self.timed_out():
                    check("an edit builds the scene again", False)
                    return self.end()
                return 0.5
            screenshot("viewport_edit.png")
            check("an edit builds the scene again", s.generation > self.generation and not s.error,
                  generation=s.generation, status=s.status)
            space.shading.type = 'SOLID'
            self.next("solid")
            return 1.0

        if self.stage == "solid":
            st = states()
            if st and not self.timed_out():
                return 0.5
            check("Solid shading stops the session", not st, states=len(st))
            space.shading.type = 'RENDERED'
            self.next("quit_while_building")
            return 1.5

        if self.stage == "quit_while_building":
            st = states()
            check("Rendered again starts a session", len(st) == 1,
                  building=[x.building for x in st], status=[x.status for x in st])
            return self.end()
        return None

    def end(self):
        finish()
        # Quit with the session still running: Blender frees the engine, which
        # stops the session; the exit code says whether every check passed.
        sys.stdout.flush()
        if FAILED:
            bpy.app.timers.register(lambda: os._exit(1), first_interval=0.0)
            return None
        bpy.ops.wm.quit_blender()
        return None

    def fur(self, scene):
        return next(o for o in scene.objects if getattr(o, "bicycles_fur", None) and o.bicycles_fur.enabled)

    def compare_free_view(self, px, scene, region, space, rv3d, kind):
        """The free view against a final render through the scene camera set
        to it: the view's matrix, lens and clipping, Blender's 72 mm viewport
        sensor (36 mm at zoom 2), the region's size. Cameras are not part of
        what the viewport syncs, so this changes nothing there."""
        cam = scene.camera
        cam.matrix_world = rv3d.view_matrix.inverted()
        cam.data.type = kind
        # Blender's orthographic view: rv3d.view_distance * 72 / lens wide.
        cam.data.ortho_scale = rv3d.view_distance * 72.0 / space.lens
        cam.data.lens = space.lens
        cam.data.sensor_fit = 'AUTO'
        cam.data.sensor_width = 72.0
        cam.data.shift_x = cam.data.shift_y = 0.0
        cam.data.clip_start, cam.data.clip_end = space.clip_start, space.clip_end
        if kind == 'ORTHO':
            # The viewport sees from half the far clip behind the view to half
            # in front of it: the camera moves back by that much.
            back = 0.5 * space.clip_end
            m = rv3d.view_matrix.inverted()
            cam.matrix_world = Matrix.Translation(m.col[2].xyz.normalized() * back) @ m
            cam.data.clip_start, cam.data.clip_end = 1e-3, space.clip_end
        r = scene.render
        old = (r.resolution_x, r.resolution_y)
        r.resolution_x, r.resolution_y = region.width, region.height
        path = os.path.join(OUT, "final_free_view_%s.png" % kind.lower())
        r.filepath = path
        bpy.ops.render.render(write_still=True)
        r.resolution_x, r.resolution_y = old
        import OpenImageIO as oiio
        ref = oiio.ImageBuf(path).get_pixels(oiio.FLOAT)[::-1, :, :3]
        mine = to_display(px)
        bg = ref[0, 0]
        c_mine = centroid(np.abs(mine - bg).sum(2) > 0.1)
        c_ref = centroid(np.abs(ref - bg).sum(2) > 0.1)
        diff = float(np.abs(mine - ref).mean())
        offset = None if c_mine is None or c_ref is None else math.hypot(c_mine[0] - c_ref[0], c_mine[1] - c_ref[1])
        check("free %s view matches the final render" % kind.lower(), offset is not None and offset < 0.5 and diff < 0.01,
              mean_abs_diff=diff, centroid_offset_px=offset, centroids=[c_mine, c_ref])

    def material_edit(self, scene, s, px):
        """Tints the fur's material (its Base Color times a pale blue, through
        a Mix node added to its node tree) and dims the key light: edits made
        in place."""
        self.generation, self.builds, self.updates = s.generation, s.builds, s.updates
        self.before_material = px
        mat = self.fur(scene).bicycles_fur.material
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        base = bsdf.inputs["Base Color"]
        tint = nt.nodes.new("ShaderNodeMix")
        tint.data_type = 'RGBA'
        tint.blend_type = 'MULTIPLY'
        sock = {x.identifier: x for x in tint.inputs}
        sock["Factor_Float"].default_value = 1.0
        sock["B_Color"].default_value = (0.45, 0.65, 1.0, 1.0)
        if base.is_linked:
            nt.links.new(base.links[0].from_socket, sock["A_Color"])
        else:
            sock["A_Color"].default_value = base.default_value
        nt.links.new(next(x for x in tint.outputs if x.identifier == "Result_Color"), base)
        light = next(o for o in scene.objects if o.type == 'LIGHT')
        light.data.energy *= 0.6

    def add_rim_light(self, scene):
        """A warm point light beside the furred character, between it and
        the camera's left, about as strong there as the scene's key."""
        skin = self.fur(scene).bicycles_fur.skin
        corners = [skin.matrix_world @ Vector(c) for c in skin.bound_box]
        lo = Vector([min(c[i] for c in corners) for i in range(3)])
        hi = Vector([max(c[i] for c in corners) for i in range(3)])
        center, size = (lo + hi) * 0.5, (hi - lo).length
        cam = scene.camera.matrix_world
        right = cam.to_3x3() @ Vector((1.0, 0.0, 0.0))
        toward = (cam.translation - center).normalized()
        up = cam.to_3x3() @ Vector((0.0, 1.0, 0.0))
        location = center + (toward * 0.6 - right * 0.8 + up * 0.3).normalized() * size
        data = bpy.data.lights.new("bicycles_ui_rim", 'POINT')
        data.color = (1.0, 0.45, 0.2)
        data.shadow_soft_size = size * 0.1
        # Watts: a point light lights at 1/(4 pi d^2) of its power.
        data.energy = 4.0 * math.pi * size * size * 8.0
        ob = bpy.data.objects.new("bicycles_ui_rim", data)
        ob.location = location
        scene.collection.objects.link(ob)

    def edit(self, scene):
        fur = self.fur(scene)
        if SCENE == "sphere":
            fur.bicycles_fur.color = (0.2, 0.6, 1.0)
        else:
            fur.bicycles_fur.radius_scale = fur.bicycles_fur.radius_scale * 1.5

    def setup_sphere(self):
        # test_addon.py's scene helpers, without running its main().
        path = os.path.join(HERE, "test_addon.py")
        with open(path) as f:
            src = f.read().rsplit("\nmain()", 1)[0]
        t = {"__file__": path, "__name__": "test_addon_helpers"}
        exec(compile(src, path, "exec"), t)
        scene = bpy.context.scene
        scene.render.engine = 'BICYCLES'
        scene.render.resolution_x, scene.render.resolution_y = 200, 150
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        scene.bicycles.samples = 32
        scene.view_settings.view_transform = 'Standard'
        test_addon = type("helpers", (), {k: staticmethod(t[k]) for k in ("skin_sphere", "write_groom", "add_fur")})
        scene.bicycles.preview_samples = 32
        scene.bicycles.use_preview_adaptive_sampling = scene.bicycles.use_adaptive_sampling
        scene.bicycles.preview_adaptive_threshold = scene.bicycles.adaptive_threshold
        skin, world, tris = test_addon.skin_sphere(scene)
        groom = os.path.join(OUT, "sphere.balb")
        test_addon.write_groom(groom, world, tris, 400)
        fur = test_addon.add_fur(scene, groom, skin)
        # A material on the fur, edited in place later on.
        mat = bpy.data.materials.new("fur_material")
        mat.use_nodes = True
        mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.9, 0.75, 0.5, 1.0)
        fur.bicycles_fur.material = mat
        path = os.path.join(OUT, "final.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(path)
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        w, h = img.size
        bpy.data.images.remove(img)
        self.final = px.reshape(h, w, 4)

    def compare_final(self, name, px, scene, region, rv3d):
        """The viewport's picture inside the camera frame, sampled at the final
        render's size, against the final render: the same picture but for the
        sampling of the finer viewport, and the sphere and its fur in the same
        place within a pixel."""
        h, w = self.final.shape[:2]
        rect = camera_rect(scene, region, rv3d)
        mine = resample(to_display(px), rect, w, h)
        ref = self.final[:, :, :3]
        bg_mine, bg_ref = mine[0, 0], ref[0, 0]
        c_mine = centroid(np.abs(mine - bg_mine).sum(2) > 0.1)
        c_ref = centroid(np.abs(ref - bg_ref).sum(2) > 0.1)
        diff = float(np.abs(mine - ref).mean())
        offset = None if c_mine is None or c_ref is None else math.hypot(c_mine[0] - c_ref[0], c_mine[1] - c_ref[1])
        # Side by side for a look: the viewport's camera frame, then the final
        # render.
        # (Written with OpenImageIO: a new Blender image would be a scene
        # change the viewport syncs again for.)
        import OpenImageIO as oiio
        both = np.ascontiguousarray(np.concatenate([mine, ref], axis=1)[::-1], dtype=np.float32)
        out = oiio.ImageBuf(oiio.ImageSpec(both.shape[1], both.shape[0], 3, "uint8"))
        out.set_pixels(oiio.ROI(), both)
        out.write(os.path.join(OUT, name.replace(" ", "_") + "_vs_final.png"))
        check(name + " matches the final render", offset is not None and offset < 0.5 and diff < 0.01,
              rect=[round(x, 1) for x in rect], mean_abs_diff=diff, centroid_offset_px=offset,
              centroids=[c_mine, c_ref],
              means=[float(mine.mean()), float(ref.mean())])


if SCENE == "sphere":
    # The addon as test_addon.py loads it.
    sys.path.insert(0, os.path.dirname(HERE))
    import bicycles  # noqa: E402
    if not hasattr(bpy.types.Scene, "bicycles"):
        bicycles.register()
bpy.context.preferences.view.show_splash = False
DRIVER = Driver()
bpy.app.timers.register(DRIVER, first_interval=1.0)
