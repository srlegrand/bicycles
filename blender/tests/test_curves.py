# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Curves objects (Blender's hair curves, as ALab's whiskers come from USD) in
the Blender addon tests (test_addon.py runs them), against stock Cycles in the
same Blender, the right way and the wrong way: Catmull-Rom, NURBS, Bezier and
poly curves, radii and the default radius, materials per curve, Hair Info and
generic attributes, deformation and object motion blur, instances, empty
Curves, curves of 0 and 1 point, points that are not numbers, the view
layer's Filter > Curves, a cancel, a memory cap far too small and malformed
descriptions handed to the module."""

import math
import os

import bpy
import numpy as np

from bicycles import engine, sync

# Stock Cycles renders curves as 3D curves here, the shape the addon renders
# fur and curves with (Blender's Cycles defaults to Rounded Ribbons).
CYCLES_SHAPE = 'THICK'


def curves_scene(setup, samples=64, width=160, height=120):
    """An empty scene seen through an orthographic camera, a sun and a grey
    world, ready for Curves objects."""
    scene = setup(samples=samples, width=width, height=height)
    for ob in list(scene.objects):
        if ob.type == 'MESH':
            bpy.data.objects.remove(ob)
    cam = scene.camera
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = 5.0
    cam.location = (0.0, -10.0, 0.0)
    cam.rotation_euler = (math.pi / 2, 0.0, 0.0)
    light = next(o for o in scene.objects if o.type == 'LIGHT')
    light.data.type = 'SUN'
    light.data.energy = 3.0
    light.rotation_euler = (0.6, 0.3, 0.2)
    if scene.world is None:
        scene.world = bpy.data.worlds.new("world")
    scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.2, 0.2, 0.25, 1.0)
    scene.bicycles.use_adaptive_sampling = False
    return scene


def add_curves(scene, name, points_per_curve, positions, radius=None, curve_type=None, material=None):
    """A Curves object of curves with these point counts and positions; radii
    per point (None leaves the Curves without a radius attribute)."""
    data = bpy.data.hair_curves.new(name)
    if len(points_per_curve):
        data.add_curves(list(points_per_curve))
    pos = np.asarray(positions, dtype=np.float32).reshape(-1)
    if len(pos):
        data.position_data.foreach_set("vector", pos)
    if radius is None:
        if "radius" in data.attributes:
            data.attributes.remove(data.attributes["radius"])
    else:
        r = np.broadcast_to(np.asarray(radius, dtype=np.float32), (len(pos) // 3,)).copy()
        if "radius" not in data.attributes:
            data.attributes.new("radius", 'FLOAT', 'POINT')
        data.attributes["radius"].data.foreach_set("value", r)
    if curve_type is not None and len(points_per_curve):
        data.set_types(type=curve_type)
    if material is not None:
        data.materials.append(material)
    ob = bpy.data.objects.new(name, data)
    scene.collection.objects.link(ob)
    return ob


def wave(x0, x1, z, n, amp=0.6, phase=0.0):
    xs = np.linspace(x0, x1, n)
    return np.stack([xs, np.zeros(n), z + amp * np.sin(np.linspace(0, 2 * math.pi, n) + phase)], 1)


def principled(name, color):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = color + (1.0,)
    return mat


def emission(name, build):
    """A material whose surface is an emission of strength 1 coloured by
    `build(nodes, links)`'s output socket."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    for n in list(nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nodes.remove(n)
    em = nodes.new("ShaderNodeEmission")
    links.new(build(nodes, links), em.inputs["Color"])
    links.new(em.outputs[0], nodes["Material Output"].inputs["Surface"])
    return mat


def pixels(path):
    img = bpy.data.images.load(path)
    px = np.empty(len(img.pixels), dtype=np.float32)
    img.pixels.foreach_get(px)
    w, h = img.size
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)[:, :, :3]


def against_cycles(scene, out, case, render, samples=64):
    """Renders with Bicycles, then with stock Cycles (3D curves, no
    denoising, the same samples): the two results and a comparison. The
    curves' coverage is the pixels that differ from the empty background."""
    ours = render(scene, os.path.join(out, case + ".png"))
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = False
    scene.cycles_curves.shape = CYCLES_SHAPE
    ref = render(scene, os.path.join(out, case + "_cycles.png"))
    scene.render.engine = 'BICYCLES'
    cmp = {"error": ours.get("error") or ref.get("error")}
    if ours.get("image") and ref.get("image"):
        a, b = pixels(ours["image"]), pixels(ref["image"])
        bg = np.median(b.reshape(-1, 3), 0)
        ca = np.abs(a - bg).max(2) > 0.05
        cb = np.abs(b - bg).max(2) > 0.05
        union = max(int((ca | cb).sum()), 1)
        cmp.update({"mean": float(a.mean()), "cycles_mean": float(b.mean()),
                    "diff": float(np.abs(a - b).mean()), "coverage": int(ca.sum()), "cycles_coverage": int(cb.sum()),
                    "coverage_iou": float((ca & cb).sum()) / union})
    return ours, ref, cmp


def close(cmp, mean_tol=0.03, iou=0.9):
    return not cmp["error"] and "mean" in cmp and cmp["coverage"] > 0 and \
        abs(cmp["mean"] - cmp["cycles_mean"]) <= mean_tol * cmp["cycles_mean"] and cmp["coverage_iou"] >= iou


def note_of(cmp):
    if "mean" not in cmp:
        return "error: %s" % cmp["error"]
    return "mean %.4f, stock Cycles %.4f, coverage %d against %d px (overlap %.3f), mean abs difference %.4f" % (
        cmp["mean"], cmp["cycles_mean"], cmp["coverage"], cmp["cycles_coverage"], cmp["coverage_iou"], cmp["diff"])


def shapes_scene(setup, samples=64):
    """Curves of each type Blender has, as the USD importer and Geometry
    Nodes make them: Catmull-Rom curves whose radius tapers, a NURBS curve as
    ALab's whiskers are imported, a Bezier curve, poly curves, and curves
    without a radius attribute; one object rotated and scaled; two materials
    on one object and a material index per curve, which Blender's Cycles
    5.2.0 leaves unused (every curve takes the first material)."""
    scene = curves_scene(setup, samples=samples)
    warm = principled("warm", (0.8, 0.4, 0.1))
    cool = principled("cool", (0.1, 0.4, 0.8))
    cr = np.concatenate([wave(-2.2, -0.4, 1.3, 7), wave(-2.2, -0.4, 0.6, 7, phase=1.0)])
    taper = np.concatenate([np.linspace(0.09, 0.02, 7)] * 2)
    a = add_curves(scene, "catmull_rom", [7, 7], cr, taper, None, warm)
    a.data.materials.append(cool)
    a.data.attributes.new("material_index", 'INT', 'CURVE')
    a.data.attributes["material_index"].data.foreach_set("value", np.array([0, 1], dtype=np.int32))
    add_curves(scene, "nurbs", [8], wave(0.2, 2.2, 1.2, 8), 0.06, 'NURBS', warm)
    add_curves(scene, "bezier", [7], wave(0.2, 2.2, 0.3, 7), 0.05, 'BEZIER', cool)
    add_curves(scene, "poly", [6, 6], np.concatenate([wave(-2.2, -0.4, -0.5, 6), wave(-2.2, -0.4, -1.2, 6)]), 0.05,
               'POLY', cool)
    b = add_curves(scene, "no_radius", [6], wave(-0.6, 0.6, 0.0, 6, amp=0.2), None, None, warm)
    b.rotation_euler = (0.0, 0.4, 0.0)
    b.scale = (2.0, 1.0, 3.0)
    b.location = (1.2, 0.0, -1.2)
    return scene


def write_moving_curves(path):
    """A USD file of three cubic curves of 7 points whose points move at
    every frame (1 to 3) under a transform moving along x, as ALab's whiskers
    are cached."""
    from pxr import Gf, Sdf, Usd, UsdGeom, Vt
    stage = Usd.Stage.CreateNew(path)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    stage.SetStartTimeCode(1)
    stage.SetEndTimeCode(3)
    xf = UsdGeom.Xform.Define(stage, "/root")
    op = xf.AddTranslateOp()
    curves = UsdGeom.BasisCurves.Define(stage, "/root/whiskers")
    curves.CreateTypeAttr(UsdGeom.Tokens.cubic)
    curves.CreateBasisAttr(UsdGeom.Tokens.catmullRom)
    curves.CreateCurveVertexCountsAttr(Vt.IntArray([7, 7, 7]))
    curves.CreateWidthsAttr(Vt.FloatArray([0.12] * 21))
    curves.SetWidthsInterpolation(UsdGeom.Tokens.vertex)
    base = np.concatenate([wave(-1.5, 1.5, z, 7) for z in (1.0, 0.0, -1.0)])
    for t in (1, 2, 3):
        p = base.copy()
        p[:, 2] += 0.4 * np.sin(t * 2.0 + p[:, 0])
        curves.GetPointsAttr().Set(Vt.Vec3fArray([Gf.Vec3f(*map(float, q)) for q in p]), t)
        op.Set(Gf.Vec3d(-0.3 + 0.3 * (t - 1), 0.0, 0.0), t)
    stage.GetRootLayer().Save()


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    res = {}
    module, _ = engine.load_module()

    if case == "curves_cycles":
        # Every curve type, radii and the default radius, two material slots
        # and a moved object: the picture stock Cycles gives.
        scene = shapes_scene(setup)
        ours, ref, cmp = against_cycles(scene, out, case, render)
        res = dict(ours, compare=cmp)
        return close(cmp), note_of(cmp), res

    if case == "curves_shapes_each":
        # Each type alone (so a type that renders wrong cannot hide behind the
        # others): Catmull-Rom, NURBS and Bezier through their points, poly
        # curves as straight segments, as stock Cycles.
        notes, ok = [], True
        for t in ('CATMULL_ROM', 'NURBS', 'BEZIER', 'POLY'):
            scene = curves_scene(setup)
            add_curves(scene, "c", [5, 5], np.concatenate([wave(-2, 2, 0.8, 5, amp=1.0), wave(-2, 2, -0.8, 5)]),
                       0.06, t, principled("m", (0.7, 0.7, 0.7)))
            ours, ref, cmp = against_cycles(scene, out, case + "_" + t.lower(), render)
            # The coverage of thin curves differs at their edges by the
            # sampling noise: the pictures agree to well under 1 %.
            good = close(cmp, iou=0.85) and cmp["diff"] < 0.005
            ok = ok and good
            notes.append("%s: %s" % (t, note_of(cmp)))
            res[t] = cmp
        return ok, "; ".join(notes), res

    if case == "curves_hair_info":
        # Hair Info (Intercept, Length, Random) and generic attributes per
        # point and per curve, through Attribute nodes: as stock Cycles.
        scene = curves_scene(setup)

        def info(nodes, links):
            hi = nodes.new("ShaderNodeHairInfo")
            comb = nodes.new("ShaderNodeCombineXYZ")
            length = nodes.new("ShaderNodeMath")
            length.operation = 'MULTIPLY'
            length.inputs[1].default_value = 0.2
            links.new(hi.outputs["Intercept"], comb.inputs[0])
            links.new(hi.outputs["Length"], length.inputs[0])
            links.new(length.outputs[0], comb.inputs[1])
            links.new(hi.outputs["Random"], comb.inputs[2])
            return comb.outputs[0]

        def attrs(nodes, links):
            tint = nodes.new("ShaderNodeAttribute")
            tint.attribute_name = "tint"
            fac = nodes.new("ShaderNodeAttribute")
            fac.attribute_name = "fac"
            mul = nodes.new("ShaderNodeVectorMath")
            mul.operation = 'SCALE'
            links.new(tint.outputs["Color"], mul.inputs[0])
            links.new(fac.outputs["Fac"], mul.inputs["Scale"])
            return mul.outputs[0]
        pts = np.concatenate([wave(-2.2, -0.2, z, 8) for z in (1.4, 0.4, -0.6, -1.6)])
        add_curves(scene, "info", [8] * 4, pts, 0.08, None, emission("info", info))
        pts2 = np.concatenate([wave(0.2, 2.2, z, 8) for z in (1.4, 0.4, -0.6, -1.6)])
        b = add_curves(scene, "attrs", [8] * 4, pts2, 0.08, None, emission("attrs", attrs))
        tint = b.data.attributes.new("tint", 'FLOAT_COLOR', 'POINT')
        tint.data.foreach_set("color", np.tile(np.linspace([1, 0, 0, 1], [0, 1, 1, 1], 8), (4, 1)).reshape(-1)
                              .astype(np.float32))
        fac = b.data.attributes.new("fac", 'FLOAT', 'CURVE')
        fac.data.foreach_set("value", np.array([1.0, 0.7, 0.4, 0.15], dtype=np.float32))
        ours, ref, cmp = against_cycles(scene, out, case, render)
        res = dict(ours, compare=cmp)
        # Emission only: the pictures agree to the noise.
        ok = close(cmp, mean_tol=0.02) and cmp["diff"] < 0.02
        return ok, note_of(cmp), res

    if case == "curves_motion":
        # Curves deforming and moving with motion blur, as ALab's whiskers
        # come to Blender: USD BasisCurves with points at every frame under an
        # animated transform, through Blender's USD importer (a Mesh Sequence
        # Cache modifier reads the points). Blurred as stock Cycles blurs
        # them, and differing from the render without blur.
        scene = curves_scene(setup)
        usd = os.path.join(out, case + ".usda")
        write_moving_curves(usd)
        bpy.ops.wm.usd_import(filepath=usd, set_frame_range=False, import_cameras=False, import_lights=False,
                              import_materials=False)
        moving = [o for o in scene.objects if o.type == 'CURVES']
        mat = principled("m", (0.8, 0.8, 0.8))
        for o in moving:
            o.data.materials.append(mat)
        scene.frame_set(2)
        scene.render.motion_blur_shutter = 1.0
        scene.render.use_motion_blur = False
        sharp = render(scene, os.path.join(out, case + "_sharp.png"))
        scene.render.use_motion_blur = True
        ours, ref, cmp = against_cycles(scene, out, case, render)
        diff_sharp = float(np.abs(pixels(ours["image"]) - pixels(sharp["image"])).mean()) \
            if ours.get("image") and sharp.get("image") else None
        modifiers = sorted({m.type for o in moving for m in o.modifiers})
        res = dict(ours, compare=cmp, diff_to_sharp=diff_sharp, objects=len(moving), modifiers=modifiers)
        ok = len(moving) == 1 and close(cmp, iou=0.85) and cmp["diff"] < 0.005 and diff_sharp is not None and \
            diff_sharp > 0.005 and not sharp["error"]
        return ok, "%s; mean abs difference with the render without blur %.4f; read through %s" % (
            note_of(cmp), diff_sharp or 0, ", ".join(modifiers) or "no modifier"), res

    if case == "curves_instances":
        # A Curves object in a collection instanced twice: one Hair placed
        # three times (the original and two instances), as stock Cycles.
        scene = curves_scene(setup)
        coll = bpy.data.collections.new("whiskers")
        scene.collection.children.link(coll)
        ob = add_curves(scene, "whisker", [7, 7], np.concatenate([wave(-0.8, 0.8, 0.3, 7), wave(-0.8, 0.8, -0.3, 7)]),
                        0.05, 'NURBS', principled("m", (0.9, 0.6, 0.3)))
        scene.collection.objects.unlink(ob)
        coll.objects.link(ob)
        for i, x in enumerate((-1.5, 1.5)):
            inst = bpy.data.objects.new("inst%d" % i, None)
            inst.instance_type = 'COLLECTION'
            inst.instance_collection = coll
            inst.location = (x, 0.0, 0.8 * (i - 0.5))
            inst.rotation_euler = (0.0, 0.3 * (i + 1), 0.0)
            scene.collection.objects.link(inst)
        desc, _ = sync.scene_description(_Frames(scene), bpy.context.evaluated_depsgraph_get(), module)
        refs = sum(1 for c in desc["curves"] if "curves_ref" in c)
        ours, ref, cmp = against_cycles(scene, out, case, render)
        res = dict(ours, compare=cmp, entries=len(desc["curves"]), shared=refs)
        ok = close(cmp) and len(desc["curves"]) == 3 and refs == 2
        return ok, "%s; %d curves entries, %d placing a shared Hair" % (note_of(cmp), len(desc["curves"]), refs), res

    if case == "curves_wrong":
        # The wrong way: empty Curves, curves of 0 and 1 point, a point and a
        # radius that are not numbers, a negative and a zero radius, Curves
        # no ray sees, and the view layer's Filter > Curves off. Never a
        # crash: the bad curves are left out with a warning and the rest
        # renders as the good curves alone.
        scene = curves_scene(setup, samples=16)
        mat = principled("m", (0.8, 0.8, 0.8))
        add_curves(scene, "good", [6], wave(-2, 2, 0.0, 6), 0.06, None, mat)
        good = render(scene, os.path.join(out, case + "_good.png"))
        add_curves(scene, "empty", [], [], 0.05, None, mat)
        add_curves(scene, "points", [1, 1], [(0, 0, 1.5), (1, 0, 1.5)], 0.1, None, mat)
        nan = wave(-2, 2, 1.0, 5)
        nan[2, 2] = float("nan")
        add_curves(scene, "nan_point", [5, 5], np.concatenate([nan, wave(-2, 2, -1.0, 5)]),
                   [0.05] * 5 + [0.0] * 5, None, mat)
        r = add_curves(scene, "bad_radius", [5, 5], np.concatenate([wave(-2, 2, 1.6, 5), wave(-2, 2, -1.6, 5)]),
                       [float("inf")] * 5 + [-0.05] * 5, None, mat)
        hidden = add_curves(scene, "hidden", [5], wave(-2, 2, 0.5, 5), 0.2, None, mat)
        for attr in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_volume_scatter", "visible_shadow"):
            setattr(hidden, attr, False)
        del r
        bad = render(scene, img)
        scene.view_layers[0].use_strand = False
        off = render(scene, os.path.join(out, case + "_filter_off.png"))
        scene.view_layers[0].use_strand = True
        diff = float(np.abs(pixels(bad["image"]) - pixels(good["image"])).mean()) \
            if bad.get("image") and good.get("image") else None
        empty = curves_scene(setup, samples=16)
        bg = render(empty, os.path.join(out, case + "_background.png"))
        diff_off = float(np.abs(pixels(off["image"]) - pixels(bg["image"])).mean()) \
            if off.get("image") and bg.get("image") else None
        warned = has_warning(bad, "fewer than 2 points") and has_warning(bad, "not a finite number")
        res = dict(bad, diff_to_good=diff, diff_filter_off_to_background=diff_off, warned=warned)
        # The negative and zero radii render as 0 wide: nothing. Only the good
        # curve shows.
        ok = not bad["error"] and not good["error"] and not off["error"] and diff is not None and diff < 0.01 \
            and diff_off is not None and diff_off < 0.002 and warned
        return ok, "bad curves left out (mean abs difference with the good curve alone %s), Filter > Curves off " \
            "as an empty scene (%s), warned: %s" % (diff, diff_off, warned), res

    if case == "curves_many":
        # A huge Curves object: 300,000 curves of 8 points (2.4 million keys).
        scene = curves_scene(setup, samples=4, width=320, height=240)
        rng = np.random.default_rng(1)
        n, k = 300000, 8
        roots = np.stack([rng.uniform(-2.3, 2.3, n), rng.uniform(-1, 1, n), rng.uniform(-1.7, 1.7, n)], 1)
        steps = np.linspace(0, 0.15, k)[None, :, None] * rng.normal(size=(n, 1, 3))
        pts = (roots[:, None, :] + steps).reshape(-1, 3)
        add_curves(scene, "many", [k] * n, pts, 0.004, None, principled("m", (0.6, 0.5, 0.4)))
        res = render(scene, img)
        ok = not res["error"] and res.get("image") is not None and res.get("mean", 0) > 0
        return ok, "%d curves of %d points: %s" % (n, k, "rendered" if ok else res["error"]), res

    if case == "curves_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small (run_tests.sh sets it) with the
        # huge Curves object: a clean error, never a crash or an OOM kill.
        scene = curves_scene(setup, samples=4, width=320, height=240)
        n, k = 300000, 8
        rng = np.random.default_rng(2)
        pts = rng.uniform(-2, 2, (n * k, 3))
        add_curves(scene, "many", [k] * n, pts, 0.004, None, principled("m", (0.6, 0.5, 0.4)))
        res = render(scene, img)
        ok = bool(res["error"]) and not res.get("image")
        return ok, (res["error"] or "rendered").splitlines()[0], res

    if case == "curves_cancel":
        # Cancelled while rendering many samples of curves: keeps what was
        # rendered, no error.
        scene = shapes_scene(setup, samples=100000)
        scene.render.resolution_x, scene.render.resolution_y = 320, 240
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res = render(scene, img)
        ok = res.get("cancelled") and not res["error"] and res.get("time", 99) < 15
        return ok, "cancelled after %.1f s" % res.get("time", 0.0), res

    if case == "curves_bad_desc":
        # The wrong way: malformed curves descriptions handed to the module
        # give ValueError, never a crash; the good description renders.
        scene = shapes_scene(setup, samples=1)
        scene.render.resolution_x, scene.render.resolution_y = 32, 24
        desc, _ = sync.scene_description(_Frames(scene), bpy.context.evaluated_depsgraph_get(), module)
        good = module.render(desc)

        def with_curves(i, **kw):
            d = dict(desc)
            d["curves"] = [dict(c) for c in desc["curves"]]
            d["curves"][i].update(kw)
            return d
        c0 = desc["curves"][0]
        nk = len(c0["radius"])
        bad = [with_curves(0, curve_counts=np.array([3, 4], dtype=np.int32)),
               with_curves(0, curve_counts=np.array([-7, 21], dtype=np.int32)),
               with_curves(0, curve_counts="x"),
               with_curves(0, keys=c0["keys"][:-3]),
               with_curves(0, keys=c0["keys"][:-1]),
               with_curves(0, radius=c0["radius"][:-1]),
               with_curves(0, curve_material=np.zeros(5, dtype=np.int32)),
               with_curves(0, uv=np.zeros(3, dtype=np.float32)),
               with_curves(0, attributes="x"),
               with_curves(0, attributes=[{"name": "a", "domain": "FACE", "values": np.zeros(nk, np.float32)}]),
               with_curves(0, attributes=[{"name": "a", "domain": "POINT", "type": "FLOAT",
                                           "values": np.zeros(nk + 1, np.float32)}]),
               with_curves(0, attributes=[{"name": "a", "domain": "CURVE", "type": "FLOAT_COLOR",
                                           "values": np.zeros(3, np.float32)}]),
               with_curves(0, curves_ref=0), with_curves(1, curves_ref=5), with_curves(1, curves_ref=-1),
               with_curves(0, matrices=np.zeros(5, dtype=np.float32)),
               with_curves(0, materials="x")]
        d = dict(desc)
        d["curves"] = "x"
        bad.append(d)
        moving = dict(desc, motion_blur=True, motion_steps=3)
        moving["curves"] = [dict(c) for c in desc["curves"]]
        moving["curves"][0].update(motion_keys=[c0["keys"]] * 2, motion_radius=[c0["radius"]] * 2)
        bad.append(moving)
        moving2 = dict(desc, motion_blur=True, motion_steps=3)
        moving2["curves"] = [dict(c) for c in desc["curves"]]
        moving2["curves"][0].update(motion_keys=[c0["keys"], c0["keys"][:-3], c0["keys"]],
                                     motion_radius=[c0["radius"]] * 3)
        bad.append(moving2)
        outcomes = []
        for b in bad:
            try:
                r = module.render(b)
                outcomes.append("rendered" if not r["error"] else "error")
            except (ValueError, TypeError, OverflowError):
                outcomes.append("ValueError")
        ok = not good["error"] and outcomes == ["ValueError"] * len(bad)
        return ok, "good: %s; malformed: %s" % (good["error"] or "rendered", ", ".join(outcomes)), dict(good, error="")

    return False, "unknown case", res


class _Frames:
    """Stands in for the render engine where sync only sets frames."""

    def __init__(self, scene):
        self.scene = scene

    def frame_set(self, f, sub):
        self.scene.frame_set(f, subframe=sub)
