# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Render pass and EXR cases of the Blender addon tests (test_addon.py runs
them): every pass against stock Cycles in the same Blender, fur in the passes,
passes with tiles, a render region, a cancel and a tiny memory cap, metadata in
the EXR header, and malformed pass lists handed to the module."""

import os

import bpy
import numpy as np
import OpenImageIO as oiio

from bicycles import engine, passes, sync

# Every view layer pass switch Bicycles renders.
ALL = [p[0] for p in passes.PASSES]


def enable_all(scene, on=True):
    vl = scene.view_layers[0]
    for prop, owner, *_ in passes.PASSES:
        setattr(vl if owner == "layer" else vl.bicycles, prop, on)
        if owner == "bicycles":
            # Stock Cycles keeps these in its own settings.
            cycles = getattr(vl, "cycles", None)
            if cycles is not None and hasattr(cycles, prop):
                setattr(cycles, prop, on)


def read_exr(path, extra_order=None):
    """{pass name: array (h, w, channels)} and the attributes of every header
    of a multilayer EXR written by Blender (one part per pass), or (None,
    None). `extra_order` gives the channel order of other passes (shader AOVs,
    light groups), by name."""
    inp = oiio.ImageInput.open(path)
    if inp is None:
        return None, None
    # Channels in Blender's order (RGBA, XYZW, UVA, ...), whatever the file's.
    order = {"Combined": "RGBA"}
    order.update({p[2]: p[3] for p in passes.PASSES})
    order.update(extra_order or {})
    out, attrs = {}, {}
    sub = 0
    while inp.seek_subimage(sub, 0):
        spec = inp.spec()
        attrs.update({a.name: a.value for a in spec.extra_attribs})
        px = inp.read_image(sub, 0, 0, spec.nchannels, oiio.FLOAT)
        if px is not None:
            px = np.asarray(px).reshape(spec.height, spec.width, spec.nchannels)
            chans = {}
            name = None
            for i, c in enumerate(spec.channelnames):
                parts = c.split(".")  # ViewLayer.Pass.Channel
                if len(parts) < 3:
                    continue
                name = ".".join(parts[1:-1])
                chans[parts[-1]] = i
            if name is not None:
                want = order.get(name, "".join(sorted(chans)))
                if name.startswith("Crypto"):
                    # Cryptomatte: ID and weight pairs, in RGBA order.
                    want = "rgba" if "r" in chans else "RGBA"
                idx = [chans[c] for c in want if c in chans]
                out[name] = px[:, :, idx][::-1]  # Rows bottom to top, as Blender.
        sub += 1
    inp.close()
    return out, attrs


def block_corr(a, b, n=8):
    """Correlation of n x n block means of two (h, w, c) arrays."""
    h, w = a.shape[:2]
    bh, bw = h // n, w // n
    ma = a[:bh * n, :bw * n].reshape(n, bh, n, bw, -1).mean((1, 3)).reshape(-1)
    mb = b[:bh * n, :bw * n].reshape(n, bh, n, bw, -1).mean((1, 3)).reshape(-1)
    if ma.std() < 1e-6 or mb.std() < 1e-6:
        return 1.0 if np.allclose(ma, mb, atol=1e-3) else 0.0
    return float(np.corrcoef(ma, mb)[0, 1])


def exr_render(scene, path, render, extra_order=None):
    scene.render.image_settings.media_type = 'MULTI_LAYER_IMAGE'  # OPEN_EXR_MULTILAYER
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.exr_codec = 'ZIP'
    scene.render.filepath = path
    engine.LAST.clear()
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError as e:
        engine.LAST.setdefault("error", str(e))
    res = dict(engine.LAST)
    res.setdefault("error", "")
    layers, attrs = read_exr(path, extra_order) if os.path.isfile(path) else (None, None)
    return res, layers, attrs


def test_scene(setup):
    """A floor, a glossy sphere and a diffuse cube with object and material
    pass indices, under a sun and a blue sky, with mist."""
    scene = setup(samples=64, width=200, height=150)
    cube = scene.objects["Cube"]
    # The cube moves (frames 0 to 2) for the Vector pass.
    cube.location = (1.0, -0.3, 0.0)
    cube.keyframe_insert("location", frame=0)
    cube.location = (1.4, 0.3, 0.0)
    cube.keyframe_insert("location", frame=2)
    for fc in cube.animation_data.action.fcurves if hasattr(cube.animation_data.action, "fcurves") else []:
        for k in fc.keyframe_points:
            k.interpolation = 'LINEAR'
    scene.frame_set(1)
    cube.pass_index = 2
    m = bpy.data.materials.new("cube")
    m.use_nodes = True
    m.pass_index = 5
    bsdf = m.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (0.8, 0.3, 0.1, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.9
    cube.data.materials.append(m)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.8, location=(-1.0, 0.5, 0.0))
    sphere = bpy.context.active_object
    sphere.pass_index = 3
    bpy.ops.object.shade_smooth()
    g = bpy.data.materials.new("glossy")
    g.use_nodes = True
    g.pass_index = 7
    b = g.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (0.2, 0.5, 0.9, 1.0)
    b.inputs["Roughness"].default_value = 0.25
    b.inputs["Metallic"].default_value = 0.5
    sphere.data.materials.append(g)
    bpy.ops.mesh.primitive_plane_add(size=12, location=(0, 0, -1.0))
    floor = bpy.context.active_object
    floor.pass_index = 1
    world = scene.world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.3, 0.45, 0.7, 1.0)
    world.mist_settings.start = 2.0
    world.mist_settings.depth = 12.0
    world.mist_settings.falloff = 'LINEAR'
    light = scene.objects["Light"]
    light.data.type = 'SUN'
    light.data.energy = 3.0
    light.data.angle = 0.1
    return scene


# Passes whose value at a pixel does not depend on light paths: they must
# match stock Cycles closely. The others match as renders do.
GEOMETRIC = {"Depth", "Mist", "Position", "Normal", "UV", "Object Index", "Material Index",
             "Diffuse Color", "Glossy Color", "Transmission Color"}


def compare_with_cycles(name, a, b):
    """True when a pass of Bicycles matches the same pass of stock Cycles."""
    if a.shape != b.shape:
        return False, "shape %s against %s" % (a.shape, b.shape)
    ma, mb = float(np.abs(a).mean()), float(np.abs(b).mean())
    if name in ("Object Index", "Material Index"):
        same = float((np.abs(a - b) < 0.5).mean())
        return same > 0.97, "%.1f%% of pixels the same" % (100 * same)
    if max(ma, mb) < 1e-3:
        return True, "empty in both"
    corr = block_corr(a, b)
    rel = abs(ma - mb) / max(ma, mb)
    if name in GEOMETRIC:
        return rel < 0.02 and corr > 0.99, "mean %.4f / %.4f, block correlation %.4f" % (ma, mb, corr)
    return rel < 0.08 and corr > 0.95, "mean %.4f / %.4f, block correlation %.4f" % (ma, mb, corr)


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "passes_cycles":
        # Every pass Bicycles renders, against stock Cycles in the same
        # Blender; Combined is the same with and without passes; metadata in
        # the EXR header.
        scene = test_scene(setup)
        res, plain, _ = exr_render(scene, os.path.join(out, case + "_plain.exr"), render)
        enable_all(scene)
        res, ours, attrs = exr_render(scene, exr, render)
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 64
        scene.cycles.use_denoising = False
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.adaptive_threshold = 0.01
        enable_all(scene)
        ref, theirs, _ = exr_render(scene, os.path.join(out, case + "_cycles.exr"), render)
        if not ours or not theirs or not plain:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        notes, ok = [], not res["error"]
        for prop, owner, name, chans, kind, ctype in passes.PASSES:
            if name not in ours or ours[name].shape[2] != len(chans):
                ok = False
                notes.append("%s missing" % name)
                continue
            if name not in theirs:
                ok = False
                notes.append("%s missing from stock Cycles" % name)
                continue
            good, note = compare_with_cycles(name, ours[name], theirs[name])
            ok = ok and good
            if not good:
                notes.append("%s: %s" % (name, note))
        same = float(np.abs(ours["Combined"] - plain["Combined"]).mean())
        ok = ok and same < 0.002
        keys = ["bicycles.version", "bicycles.ViewLayer.samples", "bicycles.ViewLayer.render_time",
                "bicycles.ViewLayer.memory_peak", "bicycles.ViewLayer.degradation"]
        meta = [k for k in keys if k not in attrs]
        ok = ok and not meta and attrs.get("bicycles.ViewLayer.degradation") == "none" and \
            attrs.get("bicycles.ViewLayer.samples") == "64"
        note = "%d passes against stock Cycles%s; Combined with and without passes differs by %.2g; " \
               "metadata %s" % (len(passes.PASSES), (": " + "; ".join(notes)) if notes else " all match", same,
                                ("missing " + ", ".join(meta)) if meta else "in the EXR header")
        return ok, note, res

    if case == "passes_fur":
        # Fur in the passes: its own object index, its strand colour in
        # Diffuse Color, the fur count in the metadata; Vector with motion blur
        # stays empty and warns, as Cycles leaves it empty.
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        fur = add_fur(scene, groom, skin)
        skin.pass_index = 2
        fur.pass_index = 9
        enable_all(scene)
        scene.render.use_motion_blur = True
        res, ours, attrs = exr_render(scene, exr, render)
        if not ours:
            return False, "no image: %s" % res.get("error"), res
        ids = ours["Object Index"][:, :, 0]
        fur_px = float((np.abs(ids - 9) < 0.5).mean())
        skin_px = float((np.abs(ids - 2) < 0.5).mean())
        dc = ours["Diffuse Color"][np.abs(ids - 9) < 0.5]
        # write_groom gives every strand the colour (0.9, 0.5, 0.2). The
        # Principled BSDF's specular layer darkens its diffuse weight on the
        # strands, so the hue is what is checked.
        fur_colour = np.median(dc, 0) if len(dc) else np.zeros(3)
        vec = float(np.abs(ours["Vector"]).max())
        ok = not res["error"] and fur_px > 0.005 and skin_px > 0.05 and \
            fur_colour[0] > 0.2 and np.allclose(fur_colour / fur_colour[0], (1.0, 0.5 / 0.9, 0.2 / 0.9), atol=0.05) and \
            vec == 0.0 and \
            has_warning(res, "Vector pass is empty with motion blur") and \
            attrs.get("bicycles.ViewLayer.fur.fur.strands") == str(n) and \
            attrs.get("bicycles.ViewLayer.fur.fur.linear") == "0" and res["fur"][0].get("linear") == 0
        note = "fur on %.1f%% of pixels (index 9), skin %.1f%% (index 2), fur Diffuse Color %s, Vector max %g, " \
               "metadata fur strands %s, linear %s" % (100 * fur_px, 100 * skin_px, np.round(fur_colour, 3).tolist(),
                                                        vec, attrs.get("bicycles.ViewLayer.fur.fur.strands"),
                                                        attrs.get("bicycles.ViewLayer.fur.fur.linear"))
        return ok, note, res

    if case == "passes_fur_vector":
        # The Vector pass without motion blur on fur whose skin moves: the fur
        # moves with it (frames before and after, as Cycles reads them).
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        fur = add_fur(scene, groom, skin)
        fur.pass_index = 9
        skin.pass_index = 2
        skin.keyframe_insert("location", frame=1)
        skin.location.x += 0.6
        skin.keyframe_insert("location", frame=3)
        scene.frame_set(2)
        vl = scene.view_layers[0]
        vl.use_pass_vector = vl.use_pass_object_index = True
        res, ours, _ = exr_render(scene, exr, render)
        if not ours:
            return False, "no image: %s" % res.get("error"), res
        ids = ours["Object Index"][:, :, 0]
        vec = np.abs(ours["Vector"][:, :, :2]).max(2)
        fur_moving = float((vec[np.abs(ids - 9) < 0.5] > 0.5).mean()) if (np.abs(ids - 9) < 0.5).any() else 0.0
        ok = not res["error"] and res["fur"][0]["rendered"] == n and fur_moving > 0.9
        return ok, "%.1f%% of fur pixels have motion vectors over half a pixel" % (100 * fur_moving), res

    if case in ("passes_tiles", "passes_border"):
        # Tiles and a cropped render region give every pass as the whole
        # render does.
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 400)
        add_fur(scene, groom, skin)
        enable_all(scene)
        scene.bicycles.use_auto_tile = False
        _, whole, _ = exr_render(scene, os.path.join(out, case + "_whole.exr"), render)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        sl = (slice(None), slice(None))
        if case == "passes_tiles":
            scene.bicycles.use_auto_tile = True
            scene.bicycles.tile_size = 64
        else:
            r = scene.render
            r.use_border = r.use_crop_to_border = True
            r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y = 0.23, 0.71, 0.31, 0.88
            x0, x1 = (int(np.float32(v) * np.float32(200)) for v in (0.23, 0.71))
            y0, y1 = (int(np.float32(v) * np.float32(150)) for v in (0.31, 0.88))
            sl = (slice(y0, y1), slice(x0, x1))
        res, part, _ = exr_render(scene, exr, render)
        if not whole or not part:
            return False, "missing image: %s" % res.get("error"), res
        worst, worst_name = 0.0, ""
        for name in ["Combined"] + [p[2] for p in passes.PASSES]:
            a, b = whole[name][sl], part.get(name)
            if b is None or a.shape != b.shape:
                return False, "%s missing or of the wrong size" % name, res
            d = float(np.abs(a - b).mean() / max(float(np.abs(a).mean()), 1e-3))
            if d > worst:
                worst, worst_name = d, name
        ok = not res["error"] and worst < 0.01 and not os.listdir(tmp)
        note = "%d passes, worst relative difference with the whole render %.5f (%s), %d files left" % (
            len(passes.PASSES) + 1, worst, worst_name or "none", len(os.listdir(tmp)))
        return ok, note, res

    if case == "passes_cancel":
        # Cancelled with every pass on: keeps what was rendered, every pass.
        scene = setup(samples=100000, width=320, height=240)
        scene.bicycles.use_adaptive_sampling = False
        enable_all(scene)
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False  # As in the UI, where Esc cancels.
        res, ours, _ = exr_render(scene, exr, render)
        got = sorted(ours) if ours else []
        ok = res.get("cancelled") and not res["error"] and len(got) == len(passes.PASSES) + 1 and \
            res.get("time", 99) < 10
        return ok, "cancelled after %.1f s, %d passes kept" % (res.get("time", 0.0), len(got)), res

    if case == "passes_memory_cap":
        # Run with BICYCLES_MEMORY_CAP_GB far too small and every pass on a
        # large image: a clean error, never a crash.
        scene = setup(samples=4, width=1000, height=750)
        enable_all(scene)
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 500, cvs=8)
        add_fur(scene, groom, skin)
        res, ours, _ = exr_render(scene, exr, render)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    if case == "passes_shadow":
        # The view layer's Shadow pass (an EEVEE pass): stock Cycles 5.2 has no
        # Shadow pass and leaves it out without a word; so does Bicycles.
        scene = setup(samples=8)
        vl = scene.view_layers[0]
        vl.use_pass_shadow = True
        vl.use_pass_z = True
        res, ours, _ = exr_render(scene, exr, render)
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 8
        scene.cycles.use_denoising = False
        ref, theirs, _ = exr_render(scene, os.path.join(out, case + "_cycles.exr"), render)
        ok = not res["error"] and ours is not None and theirs is not None and \
            sorted(ours) == sorted(theirs) == ["Combined", "Depth"] and \
            not any("Shadow" in line for line in res.get("log", []))
        return ok, "Bicycles passes %s, stock Cycles %s, warnings %s" % (
            sorted(ours or []), sorted(theirs or []), [l for l in res.get("log", []) if "Warning" in l]), res

    if case == "passes_bad":
        # Malformed pass lists handed to the module: ValueError, never a crash.
        scene = setup(samples=1, width=16, height=16)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        bad = ["Depth", [("Depth",)], [("Depth", "nope")], [("Combined", "depth")], [("", "depth")],
               [("Depth", "depth"), ("Depth", "depth")], [(1, "depth")], [("Depth", b"depth")]]
        outcomes = []
        for b in bad:
            d = dict(desc)
            d["passes"] = b
            try:
                module.render(d)
                outcomes.append("rendered")
            except ValueError:
                outcomes.append("ValueError")
        d = dict(desc)
        d["passes"] = [("Depth", "depth"), ("Normal", "normal")]
        r = module.render(d)
        good = sorted(r["passes"]) == ["Depth", "Normal"] and r["passes"]["Normal"][0] == 3 and \
            len(r["passes"]["Depth"][1]) == 16 * 16 * 4
        ok = outcomes == ["ValueError"] * len(bad) and good
        return ok, ", ".join(outcomes) + ("; a good list renders" if good else "; a good list fails"), res

    return False, "unknown case", res
