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
import bicycles  # noqa: E402
from bicycles import engine  # noqa: E402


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

    if case == "basic":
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
        ok = not res["error"] and res.get("fur") == [{"rendered": 0, "dropped": 0}] and \
            has_warning(res, "no skin mesh") and res.get("image")
        note = "renders without fur and warns"
    elif case == "fur_skin_hidden":
        scene = setup()
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 100)
        add_fur(scene, groom, skin)
        skin.hide_render = True
        res = render(scene, img)
        ok = not res["error"] and res.get("fur") == [{"rendered": 0, "dropped": 0}] and \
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
