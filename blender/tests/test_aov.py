# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Shader AOV and light group cases of the Blender addon tests (test_addon.py
runs them): both against stock Cycles in the same Blender, on fur, in tiles
and a cropped render region, cancelled, under a tiny memory cap, and malformed
lists handed to the module."""

import os

import bpy
import numpy as np

from bicycles import engine, sync
import test_passes


def add_aov(scene, name, kind):
    aov = scene.view_layers[0].aovs.add()
    aov.name, aov.type = name, kind
    return aov


def add_lightgroup(scene, name):
    scene.view_layers[0].lightgroups.add(name=name)


def order(scene):
    """Channel order of the shader AOV and light group passes, for
    read_exr."""
    vl = scene.view_layers[0]
    o = {aov.name: ("X" if aov.type == 'VALUE' else "RGBA") for aov in vl.aovs}
    o.update({"Combined_" + lg.name: "RGB" for lg in vl.lightgroups})
    return o


def aov_node(nt, name, value=None):
    n = nt.nodes.new("ShaderNodeOutputAOV")
    n.aov_name = name
    if value is not None:
        n.inputs["Value"].default_value = value
    return n


def to_cycles(scene, samples=64):
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.01
    scene.cycles.device = 'CPU'


def aov_scene(setup):
    """test_passes' scene with shader AOVs: a colour and a value AOV written by
    the cube's material, the sphere's through a node group, the world's own,
    an AOV nothing writes, an AOV node naming no AOV and a muted one."""
    scene = test_passes.test_scene(setup)
    add_aov(scene, "col", 'COLOR')
    add_aov(scene, "val", 'VALUE')
    add_aov(scene, "world_col", 'COLOR')
    add_aov(scene, "unused", 'VALUE')
    cube = bpy.data.materials["cube"].node_tree
    noise = cube.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 4.0
    cube.links.new(noise.outputs["Color"], aov_node(cube, "col").inputs["Color"])
    lw = cube.nodes.new("ShaderNodeLayerWeight")
    cube.links.new(lw.outputs["Facing"], aov_node(cube, "val").inputs["Value"])
    aov_node(cube, "nope", 5.0)
    muted = aov_node(cube, "val", 9.0)
    muted.mute = True
    # The sphere writes its AOVs from inside a node group.
    group = bpy.data.node_groups.new("aov_group", "ShaderNodeTree")
    geo = group.nodes.new("ShaderNodeNewGeometry")
    group.links.new(geo.outputs["Normal"], aov_node(group, "col").inputs["Color"])
    aov_node(group, "val", 0.25)
    sphere = bpy.data.materials["glossy"].node_tree
    gnode = sphere.nodes.new("ShaderNodeGroup")
    gnode.node_tree = group
    world = scene.world.node_tree
    w = aov_node(world, "world_col")
    w.inputs["Color"].default_value = (0.1, 0.2, 0.3, 1.0)
    return scene


def lightgroup_scene(setup):
    """test_passes' scene lit by a sun in 'key', a point light in 'fill', the
    sky in 'sky' and an emissive panel in 'glow': every emitter in a group."""
    scene = test_passes.test_scene(setup)
    for name in ("key", "fill", "sky", "glow"):
        add_lightgroup(scene, name)
    scene.objects["Light"].lightgroup = "key"
    fill = bpy.data.lights.new("fill", 'POINT')
    fill.energy = 400.0
    fill.shadow_soft_size = 0.3
    fob = bpy.data.objects.new("fill", fill)
    fob.location = (-2.5, -3.0, 2.5)
    fob.lightgroup = "fill"
    scene.collection.objects.link(fob)
    scene.world.lightgroup = "sky"
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0.2, 1.8, 0.2), rotation=(1.2, 0.0, 0.0))
    panel = bpy.context.active_object
    panel.lightgroup = "glow"
    m = bpy.data.materials.new("glow")
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (1.0, 0.5, 0.15, 1.0)
    em.inputs["Strength"].default_value = 8.0
    nt.links.new(em.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
    panel.data.materials.append(m)
    return scene


def fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=16, width=200, height=150, strands=400):
    """Fur on a sphere: AOV 'mask' 1 on the fur and 0.25 on the skin, AOV
    'tint' the strand colour; the fur and the skin emit a little, the default
    light and the sky lighting them in their own groups."""
    scene = setup(samples=samples, width=width, height=height)
    skin, world, tris = skin_sphere(scene)
    n = write_groom(groom, world, tris, strands)
    fur = add_fur(scene, groom, skin)
    # Strands wider than a pixel, so some pixels are fur alone.
    fur.bicycles_fur.radius_scale = 10.0
    skin.pass_index, fur.pass_index = 2, 9
    vl = scene.view_layers[0]
    vl.use_pass_object_index = True
    add_aov(scene, "mask", 'VALUE')
    add_aov(scene, "tint", 'COLOR')
    for name in ("key", "sky", "skin", "furglow"):
        add_lightgroup(scene, name)
    scene.objects["Light"].lightgroup = "key"
    scene.world.use_nodes = True
    scene.world.lightgroup = "sky"

    def emissive(name, colour, strength, mask, strand):
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        nt = m.node_tree
        bsdf = nt.nodes["Principled BSDF"]
        bsdf.inputs["Emission Color"].default_value = colour
        bsdf.inputs["Emission Strength"].default_value = strength
        aov_node(nt, "mask", mask)
        if strand:
            attr = nt.nodes.new("ShaderNodeAttribute")
            attr.attribute_name = "strand_color"
            nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
            nt.links.new(attr.outputs["Color"], aov_node(nt, "tint").inputs["Color"])
        return m

    skin.data.materials.append(emissive("skin", (0.2, 0.4, 1.0, 1.0), 0.3, 0.25, False))
    skin.lightgroup = "skin"
    fur.bicycles_fur.material = emissive("fur", (1.0, 0.4, 0.1, 1.0), 2.0, 1.0, True)
    fur.lightgroup = "furglow"
    return scene, skin, fur, n


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "aov_cycles":
        # Shader AOVs against stock Cycles in the same Blender; Combined the
        # same with and without them.
        scene = test_passes.test_scene(setup)
        res, plain, _ = test_passes.exr_render(scene, os.path.join(out, case + "_plain.exr"), render)
        scene = aov_scene(setup)
        o = order(scene)
        res, ours, _ = test_passes.exr_render(scene, exr, render, o)
        to_cycles(scene)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render, o)
        if not ours or not theirs or not plain:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = not res["error"], []
        for name in ("col", "val", "world_col", "unused"):
            a, b = ours.get(name), theirs.get(name)
            if a is None or b is None or a.shape != b.shape:
                ok = False
                notes.append("%s missing or of another size" % name)
                continue
            ma, mb = float(np.abs(a).mean()), float(np.abs(b).mean())
            corr = test_passes.block_corr(a, b)
            good = (max(ma, mb) < 1e-4) or (abs(ma - mb) / max(ma, mb) < 0.03 and corr > 0.99)
            ok = ok and good
            notes.append("%s mean %.4f / %.4f corr %.4f" % (name, ma, mb, corr))
        vmax = float(ours["val"].max()) if "val" in ours else 99.0
        same = float(np.abs(ours["Combined"] - plain["Combined"]).mean())
        ok = ok and vmax <= 1.0 + 1e-4 and same < 0.002 and not any("AOV" in l for l in res.get("log", []))
        note = "; ".join(notes) + "; val max %.3f (muted node left out); Combined with and without AOVs " \
                                  "differs by %.2g" % (vmax, same)
        return ok, note, res

    if case == "lightgroups_cycles":
        # Light groups against stock Cycles in the same Blender; with every
        # emitter in a group, the groups add up to Combined; Combined is the
        # same with and without light groups.
        scene = lightgroup_scene(setup)
        vl = scene.view_layers[0]
        saved = [lg.name for lg in vl.lightgroups]
        while len(vl.lightgroups):
            vl.active_lightgroup_index = 0
            bpy.ops.scene.view_layer_remove_lightgroup()
        res, plain, _ = test_passes.exr_render(scene, os.path.join(out, case + "_plain.exr"), render)
        for name in saved:
            add_lightgroup(scene, name)
        o = order(scene)
        res, ours, attrs = test_passes.exr_render(scene, exr, render, o)
        to_cycles(scene)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render, o)
        if not ours or not theirs or not plain:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = not res["error"], []
        total = np.zeros_like(ours["Combined"][:, :, :3])
        for name in saved:
            p = "Combined_" + name
            a, b = ours.get(p), theirs.get(p)
            if a is None or b is None or a.shape != b.shape or a.shape[2] != 3:
                ok = False
                notes.append("%s missing or of another size" % p)
                continue
            good, n = test_passes.compare_with_cycles(p, a, b)
            ok = ok and good and float(a.mean()) > 1e-3
            notes.append("%s %s" % (name, n))
            total += a
        comb = ours["Combined"][:, :, :3]
        add_up = float(np.abs(total - comb).mean() / max(float(comb.mean()), 1e-6))
        same = float(np.abs(ours["Combined"] - plain["Combined"]).mean())
        ok = ok and add_up < 0.01 and same < 0.002
        note = "; ".join(notes) + "; groups add up to Combined within %.4f; Combined with and without light " \
                                  "groups differs by %.2g" % (add_up, same)
        return ok, note, res

    if case == "aov_fur":
        # Fur writes its AOVs and its emission goes to its light group; a Fur
        # object without a light group takes its skin's.
        scene, skin, fur, n = fur_scene(setup, write_groom, skin_sphere, add_fur, groom)
        o = order(scene)
        res, ours, _ = test_passes.exr_render(scene, exr, render, o)
        if not ours:
            return False, "no image: %s" % res.get("error"), res
        fur.lightgroup = ""
        res2, inherit, _ = test_passes.exr_render(scene, os.path.join(out, case + "_inherit.exr"), render, o)
        if not inherit:
            return False, "no image without the fur's light group: %s" % res2.get("error"), res
        # AOVs are filtered like Combined: a pixel the fur covers in part mixes
        # its value with what lies beside it. Pixels whose mask is 1 are fur
        # alone, 0.25 skin alone, 0 nothing (the sky).
        ids = ours["Object Index"][:, :, 0]
        mask = ours["mask"][:, :, 0]
        on_fur = (np.abs(ids - 9) < 0.5) & (mask > 0.999)
        on_skin, empty = np.abs(ids - 2) < 0.5, mask == 0.0
        fur_mask = float(mask.max())
        skin_mask = float(np.median(mask[on_skin])) if on_skin.any() else 0.0
        tint = np.median(ours["tint"][on_fur][:, :3], 0) if on_fur.any() else np.zeros(3)
        glow = ours["Combined_furglow"].sum(2)
        glow_fur = float(np.median(glow[on_fur])) if on_fur.any() else 0.0
        glow_bg = float(glow[empty].max()) if empty.any() else 1.0
        inh_glow = float(inherit["Combined_furglow"].max())
        skin_on_fur = float(inherit["Combined_skin"].sum(2)[on_fur].mean() - ours["Combined_skin"].sum(2)[on_fur].mean())
        ok = not res["error"] and not res2["error"] and res["fur"][0]["rendered"] == n and \
            on_fur.mean() > 0.002 and empty.mean() > 0.05 and abs(fur_mask - 1.0) < 1e-3 and abs(skin_mask - 0.25) < 1e-3 and \
            np.allclose(tint, (0.9, 0.5, 0.2), atol=0.02) and glow_fur > 0.05 and glow_bg < 1e-6 and \
            inh_glow < 1e-6 and skin_on_fur > 0.05
        note = "fur alone on %.1f%% of pixels: mask at most %.3f, %.3f on skin, tint %s on fur; fur's own group " \
               "%.3f on fur, %.2g where the mask is 0; without its own group the fur's emission goes to the skin's (+%.3f on fur " \
               "pixels, its own group %.2g)" % (100 * on_fur.mean(), fur_mask, skin_mask,
                                                np.round(tint, 3).tolist(), glow_fur, glow_bg, skin_on_fur, inh_glow)
        return ok, note, res

    if case in ("aov_tiles", "aov_border"):
        # Tiles and a cropped render region give the AOVs and light groups as
        # the whole render does.
        scene, *_ = fur_scene(setup, write_groom, skin_sphere, add_fur, groom)
        o = order(scene)
        scene.bicycles.use_auto_tile = False
        _, whole, _ = test_passes.exr_render(scene, os.path.join(out, case + "_whole.exr"), render, o)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        sl = (slice(None), slice(None))
        if case == "aov_tiles":
            scene.bicycles.use_auto_tile = True
            scene.bicycles.tile_size = 64
        else:
            r = scene.render
            r.use_border = r.use_crop_to_border = True
            r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y = 0.23, 0.71, 0.31, 0.88
            x0, x1 = (int(np.float32(v) * np.float32(200)) for v in (0.23, 0.71))
            y0, y1 = (int(np.float32(v) * np.float32(150)) for v in (0.31, 0.88))
            sl = (slice(y0, y1), slice(x0, x1))
        res, part, _ = test_passes.exr_render(scene, exr, render, o)
        if not whole or not part:
            return False, "missing image: %s" % res.get("error"), res
        names = ["Combined", "mask", "tint"] + ["Combined_" + g for g in ("key", "sky", "skin", "furglow")]
        worst, worst_name = 0.0, ""
        for name in names:
            a, b = whole.get(name), part.get(name)
            if a is None or b is None or a[sl].shape != b.shape:
                return False, "%s missing or of the wrong size" % name, res
            d = float(np.abs(a[sl] - b).mean() / max(float(np.abs(a[sl]).mean()), 1e-3))
            if d > worst:
                worst, worst_name = d, name
        ok = not res["error"] and worst < 0.01 and not os.listdir(tmp)
        note = "%d passes, worst relative difference with the whole render %.5f (%s), %d files left" % (
            len(names), worst, worst_name or "none", len(os.listdir(tmp)))
        return ok, note, res

    if case == "aov_cancel":
        # Cancelled with AOVs and light groups on: keeps what was rendered,
        # every pass.
        scene, *_ = fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000, width=320,
                              height=240)
        scene.bicycles.use_adaptive_sampling = False
        o = order(scene)
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False  # As in the UI, where Esc cancels.
        res, ours, _ = test_passes.exr_render(scene, exr, render, o)
        got = sorted(ours) if ours else []
        want = sorted(["Combined", "Object Index", "mask", "tint"] +
                      ["Combined_" + g for g in ("key", "sky", "skin", "furglow")])
        ok = res.get("cancelled") and not res["error"] and got == want and res.get("time", 99) < 10 and \
            float(np.abs(ours["Combined_key"]).mean()) > 0.0
        return ok, "cancelled after %.1f s, passes kept: %s" % (res.get("time", 0.0), ", ".join(got)), res

    if case == "aov_bad":
        # The wrong way. Malformed light group lists handed to the module:
        # ValueError each, never a crash. An AOV whose name clashes with a pass
        # is not valid and left out, as in stock Cycles; an object in a light
        # group the view layer lacks renders as if it had none; a group no
        # emitter is in renders black.
        scene = setup(samples=1, width=16, height=16)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        bad = [("lightgroups", "key"), ("lightgroups", [1]), ("lightgroups", [""]), ("lightgroups", ["a", "a"]),
               ("lightgroups", [b"a"]), ("passes", [("Combined_a", "aov_color")], ["a"]),
               ("passes", [("x", "aov_colour")])]
        outcomes = []
        for b in bad:
            d = dict(desc)
            d[b[0]] = b[1]
            if len(b) > 2:
                d["lightgroups"] = b[2]
            try:
                module.render(d)
                outcomes.append("rendered")
            except ValueError:
                outcomes.append("ValueError")
        d = dict(desc)
        d["passes"] = [("a", "aov_color"), ("b", "aov_value")]
        d["lightgroups"] = ["key"]
        r = module.render(d)
        good = sorted(r["passes"]) == ["Combined_key", "a", "b"] and r["passes"]["a"][0] == 4 and \
            r["passes"]["b"][0] == 1 and r["passes"]["Combined_key"][0] == 3
        ok = outcomes == ["ValueError"] * len(bad) and good
        notes = [", ".join(outcomes) + ("; a good list renders" if good else "; a good list fails")]

        # Blender side, against stock Cycles: an AOV named as another pass.
        scene = setup(samples=8, width=64, height=48)
        scene.view_layers[0].use_pass_z = True
        clash = add_aov(scene, "Depth", 'VALUE')
        add_aov(scene, "fine", 'VALUE')
        add_lightgroup(scene, "lonely")
        scene.objects["Light"].lightgroup = "elsewhere"
        res, ours, _ = test_passes.exr_render(scene, exr, render, order(scene))
        to_cycles(scene, 8)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render,
                                                order(scene))
        names_ok = ours is not None and theirs is not None and sorted(ours) == sorted(theirs) and \
            "fine" in ours and not clash.is_valid
        lonely = float(np.abs(ours["Combined_lonely"]).max()) if ours and "Combined_lonely" in ours else 1.0
        lit = float(ours["Combined"].mean()) if ours else 0.0
        ok = ok and names_ok and not res["error"] and lonely == 0.0 and lit > 0.01
        notes.append("passes %s as stock Cycles %s, clashing AOV left out; empty group max %g; light in a group "
                     "the view layer lacks still lights (mean %.3f)" % (sorted(ours or []), sorted(theirs or []),
                                                                       lonely, lit))
        return ok, "; ".join(notes), res

    if case == "aov_hair_info":
        # Hair Info on fur (Intercept, Length, Random), through AOVs, against
        # stock Cycles rendering the same strand as a Blender Curves object
        # (Catmull-Rom, same points and radius) in the same Blender: a strand
        # 3 long lying over a gently curved skin, seen from above through an
        # orthographic camera, compared pixel by pixel along it. Before,
        # Bicycles' fur had none of these and Hair Info gave 0.
        scene = setup(samples=16, width=300, height=20)
        for o in list(scene.objects):
            if o.type == 'MESH':
                bpy.data.objects.remove(o)
        xs, ys = np.linspace(-4.0, 0.0, 9), np.linspace(-2.0, 2.0, 9)
        grid = sorted(((x, y) for x in xs for y in ys), key=lambda p: (p[0], p[1]) != (0.0, 0.0))
        index = {p: i for i, p in enumerate(grid)}
        faces = []
        for i in range(8):
            for j in range(8):
                a, b = index[(xs[i], ys[j])], index[(xs[i + 1], ys[j])]
                c, d = index[(xs[i + 1], ys[j + 1])], index[(xs[i], ys[j + 1])]
                faces += [(a, b, c), (a, c, d)]
        verts = [(float(x), float(y), -1.0 - 0.025 * ((x + 2.0) ** 2 + y * y)) for x, y in grid]
        mesh = bpy.data.meshes.new("skin")
        mesh.from_pydata(verts, [], faces)
        skin = bpy.data.objects.new("skin", mesh)
        scene.collection.objects.link(skin)
        world = np.asarray(verts, dtype=np.float32)
        # One strand from the grid's corner vertex, away from its centre.
        n = write_groom(groom, world, np.asarray(faces).ravel(), 1, cvs=4, length=3.0)
        fur = add_fur(scene, groom, skin)
        fur.bicycles_fur.radius_scale = 50.0  # 0.2
        names = ("Intercept", "Length", "Random")
        for name in names:
            add_aov(scene, name.lower(), 'VALUE')
        m = bpy.data.materials.new("hair_info")
        m.use_nodes = True
        nt = m.node_tree
        info = nt.nodes.new("ShaderNodeHairInfo")
        for name in names:
            nt.links.new(info.outputs[name], aov_node(nt, name.lower()).inputs["Value"])
        fur.bicycles_fur.material = m
        cam = bpy.data.cameras.new("top")
        cam.type, cam.ortho_scale = 'ORTHO', 3.0
        top = bpy.data.objects.new("top", cam)
        top.location = (1.5, 0.0, 5.0)
        scene.collection.objects.link(top)
        scene.camera = top
        o = order(scene)
        res, ours, _ = test_passes.exr_render(scene, exr, render, o)
        # The same strand, as write_groom makes it, as a Curves object.
        centre = world.mean(0)
        d = (world[0] - centre) / np.linalg.norm(world[0] - centre)
        pts = np.array([world[0] + d * 3.0 * k / 3 for k in range(4)], dtype=np.float32)
        curves = bpy.data.hair_curves.new("ref")
        curves.add_curves([4])
        curves.attributes["position"].data.foreach_set("vector", pts.ravel())
        rad = curves.attributes.new("radius", 'FLOAT', 'POINT')
        rad.data.foreach_set("value", np.full(4, 0.2, dtype=np.float32))
        curves.materials.append(m)
        scene.collection.objects.link(bpy.data.objects.new("ref", curves))
        fur.bicycles_fur.enabled = False
        to_cycles(scene, 16)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render, o)
        if not ours or not theirs:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = not res["error"] and res["fur"][0]["rendered"] == n, []
        for name in names:
            # Along the middle row, leaving out the strand's ends, where the
            # two round off their caps differently.
            a, b = ours[name.lower()][10, 10:-10, 0], theirs[name.lower()][10, 10:-10, 0]
            worst = float(np.abs(a - b).max())
            ok = ok and worst < 0.01 and float(np.abs(b).max()) > 1e-3
            notes.append("%s %.3f to %.3f along the strand, at most %.4f from stock Cycles" % (
                name, float(a[2]), float(a[-3]), worst))
        return ok, "; ".join(notes), res

    if case == "aov_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small, with AOVs, light groups and
        # fur on a large image: a clean error, never a crash.
        scene, *_ = fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=4, width=1000, height=750,
                              strands=500)
        res, ours, _ = test_passes.exr_render(scene, exr, render, order(scene))
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res
