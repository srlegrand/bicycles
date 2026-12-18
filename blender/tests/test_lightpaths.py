# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Light Paths and the settings Blender keeps in Cycles' own world, light and
object settings, and the view layer's Filter, in the Blender addon tests
(test_addon.py runs them): against stock Cycles in the same Blender, each
setting also checked to change the picture, on fur, cancelled, under a tiny
memory cap, and malformed settings handed to the module."""

import os

import bpy
import numpy as np

from bicycles import engine, sync
import test_passes
import test_visibility

SCENE_KEYS = ("max_bounces", "diffuse_bounces", "glossy_bounces", "transmission_bounces", "volume_bounces",
              "transparent_max_bounces", "min_light_bounces", "min_transparent_bounces", "sample_clamp_direct",
              "blur_glossy", "caustics_reflective", "caustics_refractive", "use_fast_gi", "fast_gi_method",
              "ao_bounces_render", "use_light_tree", "light_sampling_threshold")
WORLD_KEYS = ("sampling_method", "sample_map_resolution", "max_bounces", "is_caustics_light", "use_shadows")
LIGHT_KEYS = ("max_bounces", "use_multiple_importance_sampling", "is_portal", "is_caustics_light")
OBJECT_KEYS = ("ao_distance", "is_caustics_caster", "is_caustics_receiver")


def to_cycles(scene, samples=64):
    """The same scene in stock Cycles: Bicycles' copies of Cycles' settings
    copied into Cycles' own."""
    test_visibility.to_cycles(scene, samples)
    for k in SCENE_KEYS:
        setattr(scene.cycles, k, getattr(scene.bicycles, k))
    scene.cycles.sample_clamp_indirect = scene.bicycles.clamp_indirect
    if scene.world is not None:
        for k in WORLD_KEYS:
            setattr(scene.world.cycles, k, getattr(scene.world.bicycles, k))
    for light in bpy.data.lights:
        for k in LIGHT_KEYS:
            setattr(light.cycles, k, getattr(light.bicycles, k))
    for ob in bpy.data.objects:
        for k in OBJECT_KEYS:
            setattr(ob.cycles, k, getattr(ob.bicycles, k))


def back_to_bicycles(scene):
    scene.render.engine = 'BICYCLES'


def glass_slab(scene):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.4, -1.5, -0.4), rotation=(0.0, 0.0, 0.5),
                                    scale=(0.8, 0.1, 0.6))
    slab = bpy.context.active_object
    slab.name = "slab"
    slab.data.materials.append(test_visibility.glass("slab_glass", 0.05))
    return slab


def enable_light_passes(scene):
    vl = scene.view_layers[0]
    for k in ("diffuse_indirect", "glossy_indirect", "transmission_indirect", "diffuse_direct"):
        setattr(vl, "use_pass_" + k, True)


def both(scene, out, name, render, names=("Combined",), samples=64):
    """Bicycles and stock Cycles renders of the scene, compared pass by pass.
    Returns (ok, notes, Bicycles' result, Bicycles' passes)."""
    path = os.path.join(out, name + ".exr")
    res, ours, attrs = test_passes.exr_render(scene, path, render)
    to_cycles(scene, samples)
    ref, theirs, _ = test_passes.exr_render(scene, path.replace(".exr", "_cycles.exr"), render)
    back_to_bicycles(scene)
    if not ours or not theirs:
        return False, ["%s: missing image: %s" % (name, res.get("error") or ref.get("error"))], res, ours
    ok, notes = test_visibility.compare(ours, theirs, list(names))
    ok = ok and not res["error"]
    return ok, ["%s: %s" % (name, ", ".join(notes))], res, ours


def changed(a, b, name="Combined", least=0.03):
    """How much a pass changed between two Bicycles renders (relative mean of
    the absolute difference), and whether that is at least `least`."""
    x, y = a[name][:, :, :3], b[name][:, :, :3]
    d = float(np.abs(x - y).mean()) / max(float(np.abs(y).mean()), 1e-6)
    return d >= least, d


def varying_world(scene, strength=1.0):
    """A world that varies (a noise texture into the background), so Cycles
    samples it as a light."""
    nt = scene.world.node_tree
    bg = nt.nodes["Background"]
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 2.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.05, 0.1, 0.3, 1.0)
    ramp.color_ramp.elements[1].color = (2.0, 1.8, 1.2, 1.0)
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bg.inputs["Color"])
    bg.inputs["Strength"].default_value = strength


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "paths_bounces":
        # Max Bounces, Filter Glossy and Caustics: Blender's defaults and a
        # low set, each against stock Cycles, in Combined and the indirect
        # passes; the low set changes the picture.
        scene = test_passes.test_scene(setup)
        glass_slab(scene)
        enable_light_passes(scene)
        names = ("Combined", "Diffuse Indirect", "Glossy Indirect", "Transmission Indirect")
        ok, notes, res, default = both(scene, out, case + "_defaults", render, names)
        s = scene.bicycles
        s.max_bounces, s.diffuse_bounces, s.glossy_bounces, s.transmission_bounces = 3, 1, 0, 2
        s.transparent_max_bounces, s.blur_glossy = 2, 0.0
        s.caustics_reflective = s.caustics_refractive = False
        good, n, res, low = both(scene, out, case + "_low", render, names)
        ok, notes = ok and good, notes + n
        if default and low:
            moved, d = changed(low, default, "Diffuse Indirect", 0.1)
            moved_g, dg = changed(low, default, "Glossy Indirect", 0.1)
            ok = ok and moved and moved_g
            notes.append("low bounces change Diffuse Indirect by %.0f%%, Glossy Indirect by %.0f%%"
                         % (100 * d, 100 * dg))
        defaults = (s.bl_rna.properties["max_bounces"].default, s.bl_rna.properties["diffuse_bounces"].default,
                    s.bl_rna.properties["glossy_bounces"].default,
                    s.bl_rna.properties["transmission_bounces"].default,
                    s.bl_rna.properties["volume_bounces"].default,
                    s.bl_rna.properties["transparent_max_bounces"].default)
        c = scene.cycles.bl_rna.properties
        cycles_defaults = tuple(c[k].default for k in ("max_bounces", "diffuse_bounces", "glossy_bounces",
                                                       "transmission_bounces", "volume_bounces",
                                                       "transparent_max_bounces"))
        ok = ok and defaults == cycles_defaults
        notes.append("defaults %s, Blender's Cycles' %s" % (defaults, cycles_defaults))
        return ok, "; ".join(notes), res

    if case == "paths_lights":
        # Lights: Temperature, Exposure, Normalize off, Spread, a light's Max
        # Bounces, Clamp Direct, the light tree off with a threshold, against
        # stock Cycles; Exposure and Max Bounces change the picture.
        scene = test_passes.test_scene(setup)
        enable_light_passes(scene)
        area = bpy.data.lights.new("area", 'AREA')
        area.shape = 'RECTANGLE'
        area.size, area.size_y = 1.5, 0.5
        area.energy = 150.0
        area.use_temperature = True
        area.temperature = 3200.0
        area.spread = 1.2
        lamp = bpy.data.objects.new("area", area)
        lamp.location = (1.5, -1.5, 1.5)
        lamp.rotation_euler = (0.8, 0.0, 0.6)
        scene.collection.objects.link(lamp)
        point = bpy.data.lights.new("point", 'POINT')
        point.energy = 200.0
        p = bpy.data.objects.new("point", point)
        p.location = (-2.0, -1.0, 1.0)
        scene.collection.objects.link(p)
        names = ("Combined", "Diffuse Direct", "Diffuse Indirect")
        ok, notes, res, base = both(scene, out, case + "_base", render, names)
        area.exposure = 1.5
        area.normalize = False
        point.bicycles.max_bounces = 0
        scene.bicycles.sample_clamp_direct = 2.0
        scene.bicycles.use_light_tree = False
        scene.bicycles.light_sampling_threshold = 0.05
        good, n, res, set_ = both(scene, out, case + "_set", render, names)
        ok, notes = ok and good, notes + n
        if base and set_:
            moved, d = changed(set_, base, "Diffuse Direct", 0.1)
            ok = ok and moved
            notes.append("settings change Diffuse Direct by %.0f%%" % (100 * d))
        return ok, "; ".join(notes), res

    if case == "paths_world":
        # The world's Settings: Sampling Auto, Manual at 64 and None, Max
        # Bounces 0, Cast Shadow off, and an area light Portal, against stock
        # Cycles; Max Bounces 0 and Cast Shadow off change the picture.
        scene = test_passes.test_scene(setup)
        scene.objects["Light"].data.energy = 0.0
        varying_world(scene)
        enable_light_passes(scene)
        names = ("Combined", "Diffuse Indirect")
        ok, notes, res, auto = both(scene, out, case + "_auto", render, names)
        w = scene.world.bicycles
        w.sampling_method, w.sample_map_resolution = 'MANUAL', 64
        good, n, res, _ = both(scene, out, case + "_manual", render, names)
        ok, notes = ok and good, notes + n
        w.sampling_method = 'NONE'
        good, n, res, none = both(scene, out, case + "_none", render, names)
        ok, notes = ok and good, notes + n
        if auto and none:
            # Unbiased either way: the same mean, other noise.
            moved, d = changed(none, auto, "Combined", 0.002)
            ok = ok and moved
            notes.append("Sampling None changes Combined's pixels by %.1f%%" % (100 * d))
        w.sampling_method = 'AUTOMATIC'
        w.max_bounces, w.use_shadows = 0, False
        good, n, res, nob = both(scene, out, case + "_no_bounce_no_shadow", render, names)
        ok, notes = ok and good, notes + n
        if auto and nob:
            moved, d = changed(nob, auto, "Diffuse Indirect", 0.1)
            ok = ok and moved
            notes.append("Max Bounces 0 and no shadows change Diffuse Indirect by %.0f%%" % (100 * d))
        w.max_bounces, w.use_shadows = 1024, True
        portal = bpy.data.lights.new("portal", 'AREA')
        portal.size = 4.0
        portal.bicycles.is_portal = True
        po = bpy.data.objects.new("portal", portal)
        po.location = (0.0, 0.0, 3.0)
        scene.collection.objects.link(po)
        good, n, res, _ = both(scene, out, case + "_portal", render, names)
        ok, notes = ok and good, notes + n
        return ok, "; ".join(notes), res

    if case == "paths_fast_gi":
        # Fast GI Approximation, Replace and Add, with World > AO Factor and
        # Distance and an object's own AO Distance, against stock Cycles; it
        # changes the picture.
        scene = test_passes.test_scene(setup)
        enable_light_passes(scene)
        scene.world.light_settings.ao_factor = 0.6
        scene.world.light_settings.distance = 2.0
        scene.objects["Cube"].bicycles.ao_distance = 0.4
        names = ("Combined", "Diffuse Indirect")
        ok, notes, res, off = both(scene, out, case + "_off", render, names)
        scene.bicycles.use_fast_gi = True
        scene.bicycles.max_bounces = 4
        for method in ('REPLACE', 'ADD'):
            scene.bicycles.fast_gi_method = method
            good, n, res, on = both(scene, out, case + "_" + method.lower(), render, names)
            ok, notes = ok and good, notes + n
            if off and on:
                moved, d = changed(on, off, "Combined", 0.03)
                ok = ok and moved
                notes.append("%s changes Combined by %.0f%%" % (method, 100 * d))
        return ok, "; ".join(notes), res

    if case == "paths_terminator":
        # Shadow terminator Geometry and Shading Offsets on a low polygon
        # sphere under a grazing sun, against stock Cycles; they change the
        # picture.
        scene = setup(samples=64, width=200, height=150)
        for o in list(scene.objects):
            if o.type == 'MESH':
                bpy.data.objects.remove(o)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=10, ring_count=6, radius=1.3)
        ball = bpy.context.active_object
        bpy.ops.object.shade_smooth()
        light = scene.objects["Light"]
        light.data.type = 'SUN'
        light.data.energy = 4.0
        light.data.angle = 0.0
        light.rotation_euler = (0.0, 1.35, 0.4)
        ok, notes, res, base = True, [], {}, None
        for name, geometry, shading in (("default", 0.1, 0.0), ("none", 0.0, 0.0), ("shading", 0.0, 0.8)):
            ball.shadow_terminator_geometry_offset = geometry
            ball.shadow_terminator_shading_offset = shading
            good, n, res, ours = both(scene, out, "%s_%s" % (case, name), render)
            ok, notes = ok and good, notes + n
            if base is None:
                base = ours
            elif ours:
                moved, d = changed(ours, base, least=0.005)
                ok = ok and moved
                notes.append("%s changes Combined by %.1f%%" % (name, 100 * d))
        return ok, "; ".join(notes), res

    if case == "paths_caustics":
        # Shadow caustics: a glass sphere casting them, the floor receiving
        # them, a point light making them, against stock Cycles; they change
        # the picture.
        scene = setup(samples=64, width=200, height=150)
        for o in list(scene.objects):
            if o.type == 'MESH':
                bpy.data.objects.remove(o)
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.8, location=(0.0, 0.0, 0.2))
        ball = bpy.context.active_object
        bpy.ops.object.shade_smooth()
        ball.data.materials.append(test_visibility.glass("caustic_glass", 0.0))
        bpy.ops.mesh.primitive_plane_add(size=10, location=(0, 0, -1.0))
        floor = bpy.context.active_object
        light = scene.objects["Light"]
        light.data.type = 'POINT'
        light.data.energy = 800.0
        light.data.shadow_soft_size = 0.05
        light.location = (0.3, -0.2, 3.5)
        scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.05
        ok, notes, res, plain = both(scene, out, case + "_off", render)
        ball.bicycles.is_caustics_caster = True
        floor.bicycles.is_caustics_receiver = True
        light.data.bicycles.is_caustics_light = True
        good, n, res, mnee = both(scene, out, case + "_on", render)
        ok, notes = ok and good, notes + n
        if plain and mnee:
            moved, d = changed(mnee, plain, least=0.03)
            ok = ok and moved
            notes.append("shadow caustics change Combined by %.0f%%" % (100 * d))
        return ok, "; ".join(notes), res

    if case == "paths_filter":
        # The view layer's Filter: Environment and Surfaces off against stock
        # Cycles; the view layer's Motion Blur off against stock Cycles on a
        # moving cube; Curves off leaves the fur out; Surfaces off keeps the
        # fur on its unseen skin.
        notes, ok = [], True
        for name in ("sky", "solid", "motion"):
            scene = test_passes.test_scene(setup)
            vl = scene.view_layers[0]
            if name == "sky":
                vl.use_sky = False
            elif name == "solid":
                vl.use_solid = False
            else:
                scene.render.use_motion_blur = True
                vl.use_motion_blur = False
            good, n, res, _ = both(scene, out, "%s_%s" % (case, name), render)
            ok, notes = ok and good, notes + n
        scene, skin, fur, floor, n_strands = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur,
                                                                       groom)
        scene.render.film_transparent = False
        skin.pass_index, fur.pass_index = 2, 9
        scene.view_layers[0].use_pass_object_index = True
        r1, with_fur, _ = test_passes.exr_render(scene, os.path.join(out, case + "_fur.exr"), render)
        scene.view_layers[0].use_strand = False
        r2, no_curves, _ = test_passes.exr_render(scene, os.path.join(out, case + "_no_curves.exr"), render)
        scene.view_layers[0].use_strand = True
        scene.view_layers[0].use_solid = False
        r3, no_solid, _ = test_passes.exr_render(scene, os.path.join(out, case + "_no_solid.exr"), render)
        res = r3
        if not (with_fur and no_curves and no_solid):
            return False, "missing image: %s" % (r1.get("error") or r2.get("error") or r3.get("error")), res

        def share(p, i):
            return float((np.abs(p["Object Index"][:, :, 0] - i) < 0.5).mean())

        f1, f2, f3 = share(with_fur, 9), share(no_curves, 9), share(no_solid, 9)
        s1, s3 = share(with_fur, 2), share(no_solid, 2)
        good = not (r1["error"] or r2["error"] or r3["error"]) and f1 > 0.005 and f2 == 0.0 and f3 > 0.005 and \
            s1 > 0.02 and s3 == 0.0 and not r2.get("fur") and r3.get("fur") and \
            r3["fur"][0].get("rendered") == n_strands
        ok = ok and good
        notes.append("fur on %.1f%% of pixels, %.1f%% with Curves off, %.1f%% with Surfaces off (skin %.1f%% then "
                     "%.1f%%)" % (100 * f1, 100 * f2, 100 * f3, 100 * s1, 100 * s3))
        return ok, "; ".join(notes), res

    if case == "paths_fur":
        # Fur under low bounces, Fast GI and the light tree off: it renders,
        # bound and lit, with every strand.
        scene, skin, fur, floor, n = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom)
        scene.render.film_transparent = False
        s = scene.bicycles
        s.max_bounces, s.diffuse_bounces, s.transparent_max_bounces = 2, 1, 1
        s.use_fast_gi, s.use_light_tree, s.light_sampling_threshold = True, False, 0.1
        fur.bicycles.ao_distance = 0.2
        res = render(scene, img)
        strands = res["fur"][0].get("rendered") if res.get("fur") else None
        ok = not res["error"] and res.get("mean", 0) > 0.02 and strands == n
        return ok, "mean %.4f, %s of %d strands" % (res.get("mean", 0), strands, n), res

    if case == "paths_cancel":
        # Cancelled with many bounces, Fast GI and fur: keeps what was
        # rendered.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000,
                                              width=320, height=240)
        s = scene.bicycles
        s.max_bounces = s.diffuse_bounces = s.glossy_bounces = 64
        s.use_fast_gi = True
        s.use_adaptive_sampling = False
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = res.get("cancelled") and not res["error"] and ours and "Combined" in ours and res.get("time", 99) < 10
        return ok, "cancelled after %.1f s, image kept: %s" % (res.get("time", 0.0), bool(ours)), res

    if case == "paths_bad":
        # The wrong way: settings out of range or of the wrong type handed to
        # the module give ValueError, never a crash; a good description still
        # renders.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=1,
                                              width=16, height=16, strands=20)
        varying_world(scene)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        nobool = np.array([1, 2])
        bad = [(None, "max_bounces", -1), (None, "diffuse_bounces", 2000), (None, "glossy_bounces", "x"),
               (None, "transmission_bounces", 1.5), (None, "volume_bounces", -3),
               (None, "transparent_max_bounces", 99999), (None, "min_light_bounces", -1),
               (None, "blur_glossy", 11.0), (None, "blur_glossy", -0.5), (None, "blur_glossy", float("nan")),
               (None, "clamp_direct", -1.0), (None, "light_sampling_threshold", 2.0),
               (None, "caustics_reflective", nobool), (None, "use_light_tree", nobool),
               (None, "fast_gi", "BOTH"), (None, "fast_gi", 3), (None, "ao_bounces", -1),
               (None, "ao_factor", -1.0), (None, "use_sky", nobool),
               ("world", "sampling_method", "SOME"), ("world", "map_resolution", 2),
               ("world", "max_bounces", 5000), ("world", "use_shadows", nobool),
               ("world", "is_caustics_light", nobool),
               ("lights", "max_bounces", -1), ("lights", "is_caustics_light", nobool),
               ("lights", "normalize", nobool), ("lights", "energy", float("inf")),
               ("meshes", "shadow_terminator_geometry_offset", 2.0),
               ("meshes", "shadow_terminator_shading_offset", -0.1), ("meshes", "ao_distance", -1.0),
               ("meshes", "is_caustics_caster", nobool), ("meshes", "is_caustics_receiver", nobool)]
        desc["world"]["sampling_method"] = 'MANUAL'
        outcomes = []
        for where, key, value in bad:
            d = dict(desc)
            if where is None:
                d[key] = value
            elif where == "world":
                d["world"] = dict(desc["world"])
                d["world"][key] = value
            else:
                d[where] = [dict(x) for x in desc[where]]
                d[where][0][key] = value
            try:
                r = module.render(d)
                outcomes.append("%s rendered%s" % (key, " with an error" if r["error"] else ""))
            except ValueError:
                outcomes.append("ValueError")
        portal = [dict(x) for x in desc["lights"]]
        d = dict(desc)
        d["lights"] = portal
        r = module.render(d)
        good = not r["error"]
        ok = outcomes == ["ValueError"] * len(bad) and good
        wrong = [o for o in outcomes if o != "ValueError"]
        return ok, "%d of %d gave ValueError%s; a good description %s" % (
            len(bad) - len(wrong), len(bad), (" (" + ", ".join(wrong) + ")") if wrong else "",
            "renders" if good else "fails: " + r["error"]), res

    if case == "paths_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small with many bounces, Fast GI, a
        # world sampled at the largest map and fur on a large image: a clean
        # error, never a crash.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=4,
                                              width=1000, height=750, strands=500)
        varying_world(scene)
        scene.world.bicycles.sampling_method = 'MANUAL'
        scene.world.bicycles.sample_map_resolution = 8192
        scene.bicycles.use_fast_gi = True
        scene.bicycles.max_bounces = 1024
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res
