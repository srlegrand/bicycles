# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Blender -b tests of the Bicycles addon, one case per Blender process:

  blender -b --factory-startup --python blender/tests/test_addon.py -- CASE OUT_DIR

Prints "RESULT <json>" and exits 0 when the case behaved as expected, 1 when
not. run_tests.sh runs every case, the right way and the wrong way."""

import json
import math
import os
import struct
import sys

import bpy
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import bicycles  # noqa: E402
from bicycles import engine  # noqa: E402


# Memory above Blender's own for the ladder case: the fur's BVH needs more with
# 33 motion keys, less with 2.
LADDER_CAP_MB = int(os.environ.get("BICYCLES_TEST_LADDER_CAP_MB", "400"))


def setup(samples=8, width=160, height=120):
    bpy.ops.wm.read_factory_settings()
    if not hasattr(bpy.types.Scene, "bicycles"):
        bicycles.register()
    scene = bpy.context.scene
    scene.render.engine = 'BICYCLES'
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.resolution_percentage = 100
    scene.bicycles.samples = samples
    scene.render.image_settings.file_format = 'PNG'
    return scene


def render(scene, path):
    scene.render.filepath = path
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError as e:
        engine.LAST.setdefault("error", str(e))
    result = dict(engine.LAST)
    result["image"] = path if os.path.isfile(path) else None
    if result["image"]:
        img = bpy.data.images.load(path)
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        result["mean"] = float(px.reshape(-1, 4)[:, :3].mean())
        bpy.data.images.remove(img)
        os.remove(path) if path.endswith(".tmp.png") else None
    return result


def write_groom(path, verts_world, tris, strands, cvs=4, length=0.3, counts=None, truncate=0):
    """A test groom (alab_export.py layout, version 1) on the given skin: one
    strand straight out of each of the first `strands` vertices."""
    verts_world = np.asarray(verts_world, dtype=np.float32).reshape(-1, 3)
    tris = np.asarray(tris, dtype=np.int32).reshape(-1, 3)
    n = min(strands, len(verts_world))
    centre = verts_world.mean(0)
    counts = np.full(n, cvs, dtype=np.int32) if counts is None else np.asarray(counts, dtype=np.int32)
    pts = []
    for s in range(n):
        root = verts_world[s]
        d = root - centre
        d = d / max(np.linalg.norm(d), 1e-6)
        for k in range(int(counts[s])):
            pts.append(root + d * length * k / max(int(counts[s]) - 1, 1))
    pts = np.asarray(pts, dtype=np.float32).reshape(-1, 3)
    out = bytearray()
    out += b"BALB" + struct.pack("<II", 1, bpy.context.scene.frame_current)
    out += struct.pack("<16d", *np.eye(4).flatten()) + struct.pack("<5f", 35, 36, 24, 0.1, 1000)
    out += struct.pack("<I", 1)
    name = b"skin"
    out += struct.pack("<I", len(name)) + name + struct.pack("<I3f", 1, 0.5, 0.5, 0.5)
    out += struct.pack("<I", len(verts_world)) + verts_world.astype("<f4").tobytes()
    out += struct.pack("<I", len(tris)) + tris.astype("<i4").tobytes()
    out += struct.pack("<I", n) + counts.astype("<i4").tobytes()
    out += struct.pack("<Q", len(pts)) + pts.astype("<f4").tobytes()
    out += np.full(len(pts), 0.004, dtype="<f4").tobytes()
    out += np.tile(np.array([0.9, 0.5, 0.2], dtype="<f4"), n).tobytes()
    out += np.zeros(n, dtype="<i4").tobytes() + np.zeros(2 * n, dtype="<f4").tobytes()
    if truncate:
        out = out[:-truncate]
    with open(path, "wb") as f:
        f.write(out)
    return n


def skin_sphere(scene):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=1.0, location=(0.3, 0.2, 0.1),
                                         rotation=(0.3, 0.1, 0.7), scale=(1.2, 1.0, 0.9))
    skin = bpy.context.active_object
    skin.name = "skin"
    for o in list(scene.objects):
        if o.type == 'MESH' and o is not skin:
            bpy.data.objects.remove(o)
    mesh = skin.data
    mesh.calc_loop_triangles()
    local = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", local)
    local = local.reshape(-1, 3)
    m = np.array(skin.matrix_world)
    world = local @ m[:3, :3].T + m[:3, 3]
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", tris)
    return skin, world, tris


def add_fur(scene, path, skin):
    fur = bpy.data.objects.new("fur", None)
    scene.collection.objects.link(fur)
    fur.bicycles_fur.enabled = True
    fur.bicycles_fur.filepath = path
    fur.bicycles_fur.skin = skin
    return fur


# Strand LOD cases: strands of this many points, under a cap this much above
# Blender's own memory, where even 2 motion keys of every strand do not fit.
LOD_CVS = int(os.environ.get("BICYCLES_TEST_LOD_CVS", "96"))
LOD_CAP_MB = int(os.environ.get("BICYCLES_TEST_LOD_CAP_MB", "250"))


def ladder_scene(scene, groom, cvs):
    """A dense sphere puffing out between frames 1 and 3, a strand of `cvs`
    points from every vertex, 33 motion steps. Returns the strands."""
    bpy.ops.mesh.primitive_uv_sphere_add(segments=256, ring_count=128, radius=1.0)
    skin = bpy.context.active_object
    skin.name = "skin"
    for o in list(scene.objects):
        if o.type == 'MESH' and o is not skin:
            bpy.data.objects.remove(o)
    mesh = skin.data
    mesh.calc_loop_triangles()
    world = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", world)
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", tris)
    n = write_groom(groom, world, tris, len(mesh.vertices), cvs=cvs)
    add_fur(scene, groom, skin)
    skin.shape_key_add(name="basis")
    key = skin.shape_key_add(name="puff")
    for v in key.data:
        v.co = v.co * 1.3
    key.value = 0.0
    key.keyframe_insert("value", frame=1)
    key.value = 1.0
    key.keyframe_insert("value", frame=3)
    scene.frame_set(1)
    scene.render.use_motion_blur = True
    scene.bicycles.motion_steps = 33
    return n


def ladder_cap(above_mb):
    """A memory cap `above_mb` above what Blender holds now, set before the
    first render reads it, a small headroom and no scratch directory."""
    with open("/proc/self/status") as f:
        rss = next(int(line.split()[1]) * 1024 for line in f if line.startswith("VmRSS:"))
    os.environ["BICYCLES_MEMORY_CAP_GB"] = "%.3f" % ((rss + (above_mb << 20)) / float(1 << 30))
    os.environ["BICYCLES_MEMORY_HEADROOM_GB"] = "0.05"
    os.environ["BICYCLES_SCRATCH"] = ""


def has_warning(result, text):
    return any(text in line for line in result.get("log", []))


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    case, out = argv[0], argv[1]
    os.makedirs(out, exist_ok=True)
    img = os.path.join(out, case + ".png")
    groom = os.path.join(out, case + ".balb")
    ok, note = False, ""
    res = {}

    if case.startswith("passes_"):
        import test_passes
        ok, note, res = test_passes.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                        has_warning)
    elif case.startswith("crypto_"):
        import test_cryptomatte
        ok, note, res = test_cryptomatte.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                             has_warning)
    elif case.startswith(("aov_", "lightgroups_")):
        import test_aov
        ok, note, res = test_aov.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                     has_warning)
    elif case.startswith("vis_"):
        import test_visibility
        ok, note, res = test_visibility.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                            has_warning)
    elif case.startswith("paths_"):
        import test_lightpaths
        ok, note, res = test_lightpaths.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                            has_warning)
    elif case.startswith("settings_"):
        import test_settings
        ok, note, res = test_settings.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                          has_warning)
    elif case.startswith("inst_"):
        import test_instances
        ok, note, res = test_instances.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                           has_warning)
    elif case.startswith("info_"):
        import test_objectinfo
        ok, note, res = test_objectinfo.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                            has_warning)
    elif case.startswith("curves_"):
        import test_curves
        ok, note, res = test_curves.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                        has_warning)
    elif case.startswith("presets_"):
        import test_presets
        ok, note, res = test_presets.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                         has_warning)
    elif case.startswith("viewport_"):
        import test_viewport
        ok, note, res = test_viewport.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                          has_warning)
    elif case.startswith("shading_"):
        import test_shading
        ok, note, res = test_shading.run(case, out, img, setup, render, skin_sphere, write_groom, add_fur,
                                         has_warning)
    elif case == "basic":
        # The default scene, against stock Cycles in the same Blender.
        scene = setup(samples=16)
        res = render(scene, img)
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 16
        scene.cycles.use_denoising = False
        ref = render(scene, os.path.join(out, "basic_cycles.png"))
        res["cycles_mean"] = ref.get("mean")
        ok = not res["error"] and res.get("mean") and ref.get("mean") and \
            abs(res["mean"] - ref["mean"]) < 0.1 * ref["mean"]
        note = "mean %.4f, stock Cycles %.4f" % (res.get("mean") or 0, ref.get("mean") or 0)
    elif case == "motion_blur":
        scene = setup(samples=16)
        cube = scene.objects["Cube"]
        cube.location = (-1.0, 0, 0)
        cube.keyframe_insert("location", frame=1)
        cube.location = (1.0, 0, 0)
        cube.keyframe_insert("location", frame=2)
        scene.frame_set(1)
        scene.render.motion_blur_shutter = 1.0
        scene.render.use_motion_blur = False
        sharp = render(scene, os.path.join(out, "motion_blur_off.png"))
        scene.render.use_motion_blur = True
        res = render(scene, img)
        a = bpy.data.images.load(os.path.join(out, "motion_blur_off.png"))
        b = bpy.data.images.load(img)
        pa, pb = np.array(a.pixels[:]), np.array(b.pixels[:])
        res["diff"] = float(np.abs(pa - pb).mean())
        ok = not res["error"] and not sharp["error"] and res["diff"] > 0.002
        note = "mean abs difference with and without blur %.4f" % res["diff"]
    elif case == "fur_deforming_kept":
        # Run with BICYCLES_KEEP_FUR_HOST_DATA=1, after fur_deforming: the
        # fur keeps its host copy of its keys through the render (renders
        # free it by default once the scene is updated, plan item 4). The
        # same image as fur_deforming's: run to run, that case itself differs
        # on 1 or 2 of its 19,200 pixels by 1 to 5 of 255 (seen 19/12/2026,
        # both freeing the copy), so up to 0.2 % of pixels may differ and
        # 0.1 % by more than 0.05; the fur changes 3.4 % by more than 0.05.
        scene = setup(samples=8)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        skin.shape_key_add(name="basis")
        key = skin.shape_key_add(name="puff")
        for v in key.data:
            v.co = v.co * 1.3
        key.value = 0.0
        key.keyframe_insert("value", frame=1)
        key.value = 1.0
        key.keyframe_insert("value", frame=3)
        scene.frame_set(2)
        scene.render.use_motion_blur = True
        scene.render.dither_intensity = 0.0
        res = render(scene, img)
        fur = res.get("fur") or [{}]
        released = os.path.join(out, "fur_deforming.png")
        diff, apart, far = None, None, None
        if res.get("image") and os.path.exists(released):
            a = np.array(bpy.data.images.load(res["image"]).pixels[:]).reshape(-1, 4)
            b = np.array(bpy.data.images.load(released).pixels[:]).reshape(-1, 4)
            if a.shape == b.shape:
                d = np.abs(a - b).max(1)
                diff, apart, far = float(d.max()), float((d > 1e-6).mean()), float((d > 0.05).mean())
        ok = os.environ.get("BICYCLES_KEEP_FUR_HOST_DATA") == "1" and not res["error"] and \
            fur[0].get("rendered") == n and diff is not None and apart <= 0.002 and far <= 0.001
        note = "%s strands rendered of %d, against fur_deforming: largest difference %s, %s of pixels" % (
            fur[0].get("rendered"), n, diff, apart)
    elif case in ("fur", "fur_deforming"):
        scene = setup(samples=8)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        if case == "fur_deforming":
            # Skin deforms through a shape key, bound at frame 1, rendered at
            # frame 2 with motion blur.
            skin.shape_key_add(name="basis")
            key = skin.shape_key_add(name="puff")
            for v in key.data:
                v.co = v.co * 1.3
            key.value = 0.0
            key.keyframe_insert("value", frame=1)
            key.value = 1.0
            key.keyframe_insert("value", frame=3)
            scene.frame_set(2)
            scene.render.use_motion_blur = True
            # No dither noise in the PNG, so fur_deforming_kept can compare
            # its image with this one bit for bit.
            scene.render.dither_intensity = 0.0
        res = render(scene, img)
        scene.objects["fur"].bicycles_fur.enabled = False
        bald = render(scene, os.path.join(out, case + "_bald.png"))
        fur = res.get("fur") or [{}]
        changed = 0.0
        if res.get("image") and bald.get("image"):
            a = np.array(bpy.data.images.load(res["image"]).pixels[:]).reshape(-1, 4)[:, :3]
            b = np.array(bpy.data.images.load(bald["image"]).pixels[:]).reshape(-1, 4)[:, :3]
            changed = float((np.abs(a - b).max(1) > 0.05).mean())
        ok = not res["error"] and fur[0].get("rendered") == n and fur[0].get("dropped") == 0 and changed > 0.01
        note = "%s strands rendered of %d, %.1f%% of pixels changed by the fur" % (
            fur[0].get("rendered"), n, 100 * changed)
    elif case == "fur_no_skin":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 100)
        add_fur(scene, groom, None)
        res = render(scene, img)
        ok = not res["error"] and res.get("fur") == [{"rendered": 0, "dropped": 0, "linear": 0, "lod": 0, "placements": 0}] and \
            has_warning(res, "no skin mesh") and res.get("image")
        note = "renders without fur and warns"
    elif case == "fur_skin_hidden":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 100)
        add_fur(scene, groom, skin)
        skin.hide_render = True
        res = render(scene, img)
        ok = not res["error"] and res.get("fur") == [{"rendered": 0, "dropped": 0, "linear": 0, "lod": 0, "placements": 0}] and \
            has_warning(res, "no skin mesh")
        note = "skin left out of the render: renders without fur and warns"
    elif case == "fur_empty":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 0)
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = not res["error"] and has_warning(res, "no strands") and res.get("image")
        note = "empty groom renders without fur and warns"
    elif case in ("fur_zero_cv", "fur_one_cv"):
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        k = 0 if case == "fur_zero_cv" else 1
        write_groom(groom, world, tris, 10, counts=[4] * 9 + [k])
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = "fewer than 2 control points" in res["error"]
        note = "stops with: %s" % res["error"]
    elif case == "fur_missing_file":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        add_fur(scene, os.path.join(out, "does_not_exist.balb"), skin)
        res = render(scene, img)
        ok = "does not exist" in res["error"]
        note = res["error"]
    elif case in ("fur_truncated", "fur_corrupt"):
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 50, truncate=7 if case == "fur_truncated" else 0)
        if case == "fur_corrupt":
            with open(groom, "r+b") as f:
                f.seek(0)
                f.write(b"JUNK")
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = bool(res["error"]) and not res.get("image")
        note = res["error"]
    elif case == "fur_wrong_skin":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 50)
        bpy.ops.mesh.primitive_cube_add()
        cube = bpy.context.active_object
        add_fur(scene, groom, cube)
        res = render(scene, img)
        ok = "not the same mesh" in res["error"]
        note = res["error"]
    elif case == "fur_moved_skin":
        # Same mesh, but a vertex moved after the groom was written.
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 50)
        skin.data.vertices[5].co.x += 0.5
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = "does not match" in res["error"]
        note = res["error"]
    elif case == "no_camera":
        scene = setup()
        bpy.data.objects.remove(scene.objects["Camera"])
        res = render(scene, img)
        ok = "no camera" in res["error"]
        note = res["error"]
    elif case == "cancel":
        scene = setup(samples=100000, width=320, height=240)
        engine.TEST_CANCEL_AFTER = 1.0
        res = render(scene, img)
        ok = res.get("cancelled") and not res["error"]
        note = "cancelled after %.1f s" % res.get("time", 0.0)
    elif case == "progressive":
        # Display updates while rendering, as in the UI (blender -b updates
        # only every 30 s): partial results come in and brighten towards the
        # final image, which matches a render without updates.
        scene = setup(samples=1500, width=320, height=240)
        scene.bicycles.use_adaptive_sampling = False
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        engine.TEST_HEADLESS = False
        res = render(scene, img)
        means = res.get("update_means") or []
        final = res.get("final_mean") or 0.0  # Linear, as the updates.
        ok = not res["error"] and res.get("updates", 0) >= 3 and all(m > 0.0 for m in means) and \
            abs(means[-1] - final) < 0.05 * final and res["fur"][0]["rendered"] == n
        note = "%d display updates in %.1f s, last update mean %.4f, final %.4f" % (
            res.get("updates", 0), res.get("time", 0.0), means[-1] if means else 0.0, final)
    elif case in ("tiles", "tiles_cancel", "tiles_temp_missing"):
        # Tiled renders, as Blender's Cycles: 64 pixel tiles kept in a file in
        # the temporary directory and read back at the end.
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        if case == "tiles":
            scene.bicycles.use_auto_tile = False
            whole = render(scene, os.path.join(out, "tiles_whole.png"))
            scene.bicycles.use_auto_tile = True
            scene.bicycles.tile_size = 64
            engine.TEST_HEADLESS = False
            res = render(scene, img)
            diff = 1.0
            if res.get("image") and whole.get("image"):
                a = np.array(bpy.data.images.load(res["image"]).pixels[:])
                b = np.array(bpy.data.images.load(whole["image"]).pixels[:])
                diff = float(np.abs(a - b).mean())
            ok = not res["error"] and not whole["error"] and diff < 0.002 and not os.listdir(tmp) and \
                res["fur"][0]["rendered"] == n
            note = "tiled against whole: mean abs difference %.5f, %d updates, %d files left" % (
                diff, res.get("updates", 0), len(os.listdir(tmp)))
        elif case == "tiles_cancel":
            scene.bicycles.samples = 100000
            scene.bicycles.use_adaptive_sampling = False
            scene.bicycles.tile_size = 64
            engine.TEST_CANCEL_AFTER = 2.0
            engine.TEST_HEADLESS = False  # As in the UI, where Esc cancels.
            res = render(scene, img)
            ok = res.get("cancelled") and not res["error"] and not os.listdir(tmp) and res.get("time", 99) < 10
            note = "cancelled after %.1f s, %d tile files left" % (res.get("time", 0.0), len(os.listdir(tmp)))
        else:
            scene.bicycles.tile_size = 64
            engine.TEST_TEMP_DIR = os.path.join(out, "no", "such", "dir")
            res = render(scene, img)
            ok = bool(res["error"]) and not res.get("image")
            note = res["error"]
    elif case in ("border", "border_crop"):
        # A border render gives the pixels of the whole render inside the
        # border, placed where Blender's Cycles places them.
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        whole = render(scene, os.path.join(out, case + "_whole.png"))
        r = scene.render
        r.use_border = True
        r.use_crop_to_border = case == "border_crop"
        r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y = 0.23, 0.71, 0.31, 0.88
        res = render(scene, img)
        # Blender's rounding: single precision, truncated.
        x0, x1 = (int(np.float32(v) * np.float32(200)) for v in (0.23, 0.71))
        y0, y1 = (int(np.float32(v) * np.float32(150)) for v in (0.31, 0.88))
        diff, outside, size = 1.0, 1.0, None
        if res.get("image") and whole.get("image"):
            bi = bpy.data.images.load(res["image"])
            size = tuple(bi.size)
            b = np.array(bi.pixels[:]).reshape(size[1], size[0], 4)
            a = np.array(bpy.data.images.load(whole["image"]).pixels[:]).reshape(150, 200, 4)
            if case == "border_crop":
                diff = float(np.abs(b - a[y0:y1, x0:x1]).mean())
                outside = 0.0
            else:
                diff = float(np.abs(b[y0:y1, x0:x1] - a[y0:y1, x0:x1]).mean())
                # Outside the border: transparent, as Blender pads it.
                mask = np.ones((150, 200), dtype=bool)
                mask[y0:y1, x0:x1] = False
                outside = float(b[mask][:, 3].max()) + float(b[mask][:, :3].max() > 0.01)
        # Stock Cycles gives an image of the same size.
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 4
        scene.cycles.use_denoising = False
        ref = render(scene, os.path.join(out, case + "_cycles.png"))
        ref_size = None
        if ref.get("image"):
            ref_size = tuple(bpy.data.images.load(ref["image"]).size)
        ok = not res["error"] and size is not None and size == ref_size and diff < 0.002 and outside == 0.0 and \
            res.get("width") == x1 - x0 and res.get("height") == y1 - y0
        note = "image %s (stock Cycles %s), border %dx%d, mean abs difference with the whole render %.5f" % (
            size, ref_size, res.get("width", 0), res.get("height", 0), diff)
    elif case == "border_empty":
        scene = setup()
        r = scene.render
        r.use_border = True
        r.border_min_x, r.border_max_x = 0.5, 0.502
        res = render(scene, img)
        # Blender itself refuses it ("Image too small") before the engine
        # runs; the addon refuses it as well when called another way.
        from bicycles import sync
        try:
            sync.render_border(r, 160, 120)
            own = ""
        except sync.SyncError as e:
            own = str(e)
        ok = bool(res["error"]) and not res.get("image") and "no pixels" in own
        note = "Blender: %s; addon: %s" % (res["error"].strip(), own)
    elif case == "ladder_default_keeps_picture":
        # Plan item 0: the ladder_motion_keys scene and cap without the
        # opt-ins. The fur's keys at 33 steps do not fit and nothing can move
        # (no scratch directory): the render stops with a clean error and the
        # memory report, and writes no changed picture.
        scene = setup(samples=4)
        ladder_scene(scene, groom, 32)
        ladder_cap(LADDER_CAP_MB)
        res = render(scene, img)
        meta = res.get("metadata") or {}
        ok = bool(res["error"]) and "The picture is kept" in res["error"] and \
            "Memory: process" in res["error"] and \
            not has_warning(res, "fur uses 2 motion keys") and \
            "motion_keys" not in meta.get("bicycles.ViewLayer.degradation", "")
        note = "cap %s GB, %s" % (os.environ["BICYCLES_MEMORY_CAP_GB"], (res["error"] or "rendered")[:300])
    elif case == "ladder_motion_keys":
        # Degradation ladder: fur on a deforming skin with 33 motion steps,
        # under a memory cap a little above what Blender itself holds (set
        # here, before the first render reads it), without a scratch
        # directory. The fur's keys at 33 steps do not fit: Bicycles takes 2
        # keys before making them (so Blender never holds the 33), renders,
        # warns, and writes the rung into the metadata.
        scene = setup(samples=4)
        n = ladder_scene(scene, groom, 32)
        ladder_cap(LADDER_CAP_MB)
        res = render(scene, img)
        meta = res.get("metadata") or {}
        fur = res.get("fur") or [{}]
        ok = not res["error"] and fur[0].get("rendered") == n and res.get("image") and \
            meta.get("bicycles.ViewLayer.degradation") == "motion_keys" and \
            meta.get("bicycles.ViewLayer.fur.fur.lod") == "0" and \
            has_warning(res, "fur uses 2 motion keys") and \
            has_warning(res, "chosen before its keys were made") and \
            not has_warning(res, "Stepping down the degradation ladder")
        note = "%s strands, cap %s GB, degradation %s, %s" % (
            fur[0].get("rendered"), os.environ["BICYCLES_MEMORY_CAP_GB"],
            meta.get("bicycles.ViewLayer.degradation"), res["error"] or "rendered")
    elif case in ("ladder_strand_lod", "ladder_strand_lod_off", "ladder_strand_lod_bad",
                  "ladder_strand_lod_cancel", "ladder_vertex_buffer_refused"):
        # Degradation ladder, last rung: the same deforming skin with longer
        # strands, under a cap where even 2 motion keys do not fit. With
        # BICYCLES_STRAND_LOD_KEEP allowing a quarter of the strands, the fur
        # renders fewer, wider strands, and the metadata says how many were
        # left out (fur.<name>.lod) beside those rendered. Without the
        # variable, or with a value that is not a fraction, the render stops
        # with a clean error, as before; a cancel while the fur steps down
        # keeps Blender running. Under a 150 MB cap without strand LOD
        # (ladder_vertex_buffer_refused) the budget refuses Embree the linear
        # curves' vertex buffer: before 19/12/2026 Bicycles committed the
        # curves without it and Blender crashed in rtcCommitGeometry.
        scene = setup(samples=4)
        n = ladder_scene(scene, groom, LOD_CVS)
        ladder_cap(150 if case == "ladder_vertex_buffer_refused" else LOD_CAP_MB)
        if case == "ladder_strand_lod_cancel":
            os.environ["BICYCLES_STRAND_LOD_KEEP"] = "0.25"
            scene.bicycles.samples = 100000
            scene.bicycles.use_adaptive_sampling = False
            engine.TEST_CANCEL_AFTER = 1.0
        elif case == "ladder_strand_lod_bad":
            os.environ["BICYCLES_STRAND_LOD_KEEP"] = "1.5"
        elif case == "ladder_strand_lod":
            os.environ["BICYCLES_STRAND_LOD_KEEP"] = "0.25"
        res = render(scene, img)
        meta = res.get("metadata") or {}
        fur = res.get("fur") or [{}]
        rendered, lod = fur[0].get("rendered", 0), fur[0].get("lod", 0)
        degradation = meta.get("bicycles.ViewLayer.degradation", "")
        if case == "ladder_strand_lod":
            ok = not res["error"] and bool(res.get("image")) and lod > 0 and rendered + lod == n and \
                rendered >= n // 4 and degradation.split(",")[-1] == "strand_lod" and \
                "motion_keys" in degradation and \
                meta.get("bicycles.ViewLayer.fur.fur.lod") == str(lod) and \
                meta.get("bicycles.ViewLayer.fur.fur.strands") == str(rendered) and \
                has_warning(res, "strand LOD level")
        elif case == "ladder_strand_lod_cancel":
            ok = res.get("cancelled") and not res["error"]
        else:
            ok = bool(res["error"]) and not res.get("image") and lod == 0 and \
                ("is not a fraction of strands" in " ".join(res.get("log", []))) == (case == "ladder_strand_lod_bad")
        note = "%d of %d strands rendered, %d left out, cap %s GB, degradation %s, %s" % (
            rendered, n, lod, os.environ["BICYCLES_MEMORY_CAP_GB"], degradation or "-",
            res["error"].splitlines()[0] if res["error"] else ("cancelled" if res.get("cancelled") else "rendered"))
    elif case in ("fur_heap_kept", "fur_heap_released", "fur_heap_capped", "fur_heap_cancel"):
        # Stock Blender 5.2.0's malloc is TBB's scalable allocator (Blender
        # links TBB's malloc proxy), which keeps freed blocks, large ones too,
        # in caches of its own. A final render frees the fur's host copy of
        # its keys once the scene is updated (plan item 4); before 19/12/2026
        # only glibc's malloc_trim was called after that, which gives back
        # none of TBB's caches, so Blender held the freed keys while it
        # sampled. fur_heap_kept (BICYCLES_KEEP_FUR_HOST_DATA=1) writes what
        # Blender held at the end of its render; fur_heap_released, run after
        # it, renders the same fur, frees its host data and holds less by
        # most of that data (chunks of 4,000 strands, so every buffer is
        # under BICYCLES_SPILL_MIN_MB's 64 MB and goes through TBB). The same
        # picture, but for this dense, motion-blurred scene's run to run noise:
        # two fur_heap_kept runs differ on 0.3 % of pixels, 0.07 % by more
        # than 0.05 (19/12/2026), and what Blender holds by about 20 MiB.
        # fur_heap_capped: under a cap far too small, a clean error;
        # fur_heap_cancel: cancelled while rendering, Blender carries on.
        scene = setup(samples=4)
        n = ladder_scene(scene, groom, 48)
        scene.bicycles.motion_steps = 3
        scene.objects["fur"].bicycles_fur.chunk = 4000
        scene.render.dither_intensity = 0.0
        host_mb = n * 48 * (16 + 4 + 2 * 16) / float(1 << 20)
        if case == "fur_heap_cancel":
            engine.TEST_CANCEL_AFTER = 0.5
        res = render(scene, img)
        engine.TEST_CANCEL_AFTER = None
        held_mb = (res.get("rss_rendered") or 0) / float(1 << 20)
        allocator = res.get("heap_allocator")
        fur = res.get("fur") or [{}]
        kept_file = os.path.join(out, "fur_heap_kept.json")
        if case == "fur_heap_kept":
            with open(kept_file, "w") as f:
                json.dump({"held_mb": held_mb}, f)
            ok = os.environ.get("BICYCLES_KEEP_FUR_HOST_DATA") == "1" and not res["error"] and \
                fur[0].get("rendered") == n and held_mb > 0 and allocator == "TBB's scalable allocator"
            note = "%s strands, Blender held %.0f MiB, the fur's host data about %.0f MiB, on %s" % (
                fur[0].get("rendered"), held_mb, host_mb, allocator)
        elif case == "fur_heap_released":
            kept_mb, diff, apart, far = None, None, None, None
            if os.path.exists(kept_file):
                with open(kept_file) as f:
                    kept_mb = json.load(f)["held_mb"]
            kept_img = os.path.join(out, "fur_heap_kept.png")
            if res.get("image") and os.path.exists(kept_img):
                a = np.array(bpy.data.images.load(res["image"]).pixels[:])
                b = np.array(bpy.data.images.load(kept_img).pixels[:])
                if a.shape == b.shape:
                    d = np.abs(a - b).reshape(-1, 4).max(1)
                    diff, apart, far = float(d.max()), float((d > 1e-6).mean()), float((d > 0.05).mean())
            ok = not res["error"] and fur[0].get("rendered") == n and kept_mb is not None and \
                allocator == "TBB's scalable allocator" and held_mb < kept_mb - 0.5 * host_mb and \
                diff is not None and apart <= 0.01 and far <= 0.003
            note = "%s strands, Blender held %.0f MiB against %s MiB kept (host data about %.0f MiB), " \
                "against fur_heap_kept: largest difference %s, %s of pixels, %s by more than 0.05, on %s" % (
                    fur[0].get("rendered"), held_mb, "%.0f" % kept_mb if kept_mb else kept_mb, host_mb, diff,
                    apart, far, allocator)
        elif case == "fur_heap_capped":
            ok = bool(res["error"]) and not res.get("image")
            note = res["error"].splitlines()[0] if res["error"] else "rendered"
        else:
            ok = not res["error"] and (res.get("cancelled") or res.get("image"))
            note = "cancelled" if res.get("cancelled") else (res["error"] or "rendered before the cancel")
    elif case == "memory_cap":
        # Run with BICYCLES_MEMORY_CAP_GB far too small: a clean error.
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 500, cvs=8)
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = bool(res["error"]) and not res.get("image")
        note = res["error"].splitlines()[0] if res["error"] else "rendered"
    elif case == "scratch_missing":
        # Run with BICYCLES_SCRATCH pointing nowhere: renders as usual.
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 300)
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = not res["error"] and res.get("fur", [{}])[0].get("rendered") == n
        note = "renders with the scratch directory missing"
    else:
        note = "unknown case"
    res.pop("memory", None)
    print("RESULT " + json.dumps({"case": case, "ok": bool(ok), "note": note,
                                  "error": res.get("error", ""), "fur": res.get("fur")}))
    sys.stdout.flush()
    os._exit(0 if ok else 1)


main()
