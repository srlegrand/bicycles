# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Material and world Settings (Emission Sampling, Transparent Shadows, Bump
Map Correction, volume Sampling, Interpolation and Step Rate), Render >
Volumes, View Layer > Override (Material Override, World Override, Samples)
and a Fur object's AO Distance and shadow caustics, in the Blender addon tests
(test_addon.py runs them): against stock Cycles in the same Blender, each
setting also checked to change the picture where it should, on fur,
cancelled, under a tiny memory cap, and malformed settings handed to the
module."""

import os

import bpy
import numpy as np

from bicycles import engine, sync
import test_lightpaths
import test_passes
import test_visibility

MATERIAL_KEYS = ("emission_sampling", "use_bump_map_correction", "volume_sampling", "volume_interpolation",
                 "volume_step_rate")
WORLD_KEYS = ("volume_sampling", "volume_interpolation", "volume_step_size")
SCENE_KEYS = ("volume_biased", "volume_step_rate", "volume_max_steps", "use_layer_samples")


def to_cycles(scene, samples=64):
    """The same scene in stock Cycles, these settings copied into Cycles' own."""
    test_lightpaths.to_cycles(scene, samples)
    for k in SCENE_KEYS:
        setattr(scene.cycles, k, getattr(scene.bicycles, k))
    for mat in bpy.data.materials:
        for k in MATERIAL_KEYS:
            setattr(mat.cycles, k, getattr(mat.bicycles, k))
    for world in bpy.data.worlds:
        for k in WORLD_KEYS:
            setattr(world.cycles, k, getattr(world.bicycles, k))


def both(scene, out, name, render, names=("Combined",), samples=64):
    """Bicycles and stock Cycles renders of the scene, compared pass by pass.
    Returns (ok, notes, Bicycles' result, Bicycles' passes, Bicycles' EXR
    attributes, Cycles' EXR attributes)."""
    path = os.path.join(out, name + ".exr")
    res, ours, attrs = test_passes.exr_render(scene, path, render)
    to_cycles(scene, samples)
    ref, theirs, cattrs = test_passes.exr_render(scene, path.replace(".exr", "_cycles.exr"), render)
    scene.render.engine = 'BICYCLES'
    if not ours or not theirs:
        return False, ["%s: missing image: %s" % (name, res.get("error") or ref.get("error"))], res, ours, \
            attrs, cattrs
    ok, notes = test_visibility.compare(ours, theirs, list(names))
    ok = ok and not res["error"]
    return ok, ["%s: %s" % (name, ", ".join(notes))], res, ours, attrs, cattrs


def node_material(name, build):
    """A material whose node tree `build(nodes, links, output)` makes."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    build(nt.nodes, nt.links, nt.nodes["Material Output"])
    return m


def emission_panel(scene):
    """A one-sided emissive panel facing the scene, its back to the camera
    side, lighting it with the sun and sky turned down."""
    bpy.ops.mesh.primitive_plane_add(size=1.2, location=(0.0, 1.8, 0.3), rotation=(1.2, 0.0, 0.0))
    panel = bpy.context.active_object
    panel.name = "panel"

    def build(nodes, links, out):
        e = nodes.new("ShaderNodeEmission")
        e.inputs["Strength"].default_value = 12.0
        e.inputs["Color"].default_value = (1.0, 0.8, 0.5, 1.0)
        links.new(e.outputs[0], out.inputs["Surface"])

    panel.data.materials.append(node_material("panel", build))
    scene.objects["Light"].data.energy = 0.3
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.1
    return panel


def leaf_screen(scene):
    """A screen half transparent through a Transparent BSDF, between the sun
    and the floor, so its shadow depends on Transparent Shadows."""
    bpy.ops.mesh.primitive_plane_add(size=2.5, location=(0.3, -0.5, 1.6))
    screen = bpy.context.active_object
    screen.name = "screen"
    screen.visible_camera = False

    def build(nodes, links, out):
        t = nodes.new("ShaderNodeBsdfTransparent")
        d = nodes.new("ShaderNodeBsdfDiffuse")
        mix = nodes.new("ShaderNodeMixShader")
        mix.inputs["Fac"].default_value = 0.3
        links.new(t.outputs[0], mix.inputs[1])
        links.new(d.outputs[0], mix.inputs[2])
        links.new(mix.outputs[0], out.inputs["Surface"])

    screen.data.materials.append(node_material("screen", build))
    return screen


def bumpy(scene):
    """A low polygon sphere with a strong bump under a grazing sun, where Bump
    Map Correction shows."""
    for o in list(scene.objects):
        if o.type == 'MESH':
            bpy.data.objects.remove(o)
    bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=1.3)
    ball = bpy.context.active_object
    bpy.ops.object.shade_smooth()

    def build(nodes, links, out):
        bsdf = nodes.new("ShaderNodeBsdfDiffuse")
        noise = nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 30.0
        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 1.0
        bump.inputs["Distance"].default_value = 0.5
        links.new(noise.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
        links.new(bsdf.outputs[0], out.inputs["Surface"])

    mat = node_material("bumpy", build)
    ball.data.materials.append(mat)
    light = scene.objects["Light"]
    light.data.type = 'SUN'
    light.data.energy = 4.0
    light.data.angle = 0.0
    light.rotation_euler = (0.0, 1.5, 0.4)
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.0
    return ball, mat


def fog_box(scene):
    """A box of Principled Volume in front of the scene, lit by a point light
    inside it."""
    bpy.ops.mesh.primitive_cube_add(size=1.6, location=(0.0, -1.2, 0.0))
    box = bpy.context.active_object
    box.name = "fog"

    def build(nodes, links, out):
        v = nodes.new("ShaderNodeVolumePrincipled")
        v.inputs["Density"].default_value = 1.5
        noise = nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 3.0
        links.new(noise.outputs["Fac"], v.inputs["Density"])
        links.new(v.outputs[0], out.inputs["Volume"])

    mat = node_material("fog", build)
    box.data.materials.append(mat)
    point = bpy.data.lights.new("lamp", 'POINT')
    point.energy = 150.0
    point.shadow_soft_size = 0.05
    p = bpy.data.objects.new("lamp", point)
    p.location = (0.2, -1.1, 0.3)
    scene.collection.objects.link(p)
    scene.bicycles.volume_bounces = 1
    return box, mat


def world_fog(scene, density=0.04):
    """The world's Volume: a thin Volume Scatter fog everywhere."""
    nt = scene.world.node_tree
    s = nt.nodes.new("ShaderNodeVolumeScatter")
    s.inputs["Density"].default_value = density
    nt.links.new(s.outputs[0], nt.nodes["World Output"].inputs["Volume"])


def samples_of(attrs, prefix):
    """The samples a render's EXR says it took, from `prefix`.<layer>.samples."""
    for k, v in (attrs or {}).items():
        if k.startswith(prefix + ".") and k.endswith(".samples"):
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
    return None


def fur_pixels(with_fur, without_fur):
    """Pixels where the fur shows: where removing it changes the picture."""
    return np.abs(with_fur["Combined"][:, :, :3] - without_fur["Combined"][:, :, :3]).max(2) > 0.05


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "settings_surface":
        # Material > Settings > Surface: Emission Sampling (each choice),
        # Transparent Shadows off and Bump Map Correction off, each against
        # stock Cycles; Emission Sampling None and Transparent Shadows off
        # change the picture.
        scene = test_passes.test_scene(setup)
        panel = emission_panel(scene)
        leaf_screen(scene)
        names = ("Combined", "Diffuse Direct")
        scene.view_layers[0].use_pass_diffuse_direct = True
        ok, notes, res, auto, *_ = both(scene, out, case + "_auto", render, names)
        pm = panel.data.materials[0].bicycles
        for choice in ("NONE", "FRONT", "BACK", "FRONT_BACK"):
            pm.emission_sampling = choice
            good, n, res, ours, *_ = both(scene, out, "%s_%s" % (case, choice.lower()), render, names)
            ok, notes = ok and good, notes + n
            if choice == "NONE" and auto and ours:
                # Unbiased either way: the same mean, other noise.
                moved, d = test_lightpaths.changed(ours, auto, "Diffuse Direct", 0.01)
                ok = ok and moved
                notes.append("Emission Sampling None changes Diffuse Direct's pixels by %.0f%%" % (100 * d))
        pm.emission_sampling = 'AUTO'
        screen = bpy.data.materials["screen"]
        screen.use_transparent_shadow = False
        good, n, res, opaque, *_ = both(scene, out, case + "_opaque_shadow", render, names)
        ok, notes = ok and good, notes + n
        if auto and opaque:
            moved, d = test_lightpaths.changed(opaque, auto, "Combined", 0.01)
            darker = opaque["Combined"][:, :, :3].mean() < auto["Combined"][:, :, :3].mean()
            ok = ok and moved and darker
            notes.append("Transparent Shadows off changes Combined by %.0f%% (darker: %s)" % (100 * d, darker))
        screen.use_transparent_shadow = True
        scene2 = setup(samples=64, width=200, height=150)
        ball, mat = bumpy(scene2)
        good, n, res, corrected, *_ = both(scene2, out, case + "_bump", render)
        ok, notes = ok and good, notes + n
        mat.bicycles.use_bump_map_correction = False
        good, n, res, plain, *_ = both(scene2, out, case + "_bump_uncorrected", render)
        ok, notes = ok and good, notes + n
        if corrected and plain:
            moved, d = test_lightpaths.changed(plain, corrected, "Combined", 0.002)
            ok = ok and moved
            notes.append("Bump Map Correction off changes Combined by %.1f%%" % (100 * d))
        # Blender's Cycles' defaults.
        own = mat.bicycles.bl_rna.properties
        theirs = mat.cycles.bl_rna.properties
        same = all(own[k].default == theirs[k].default for k in ("emission_sampling", "use_bump_map_correction",
                                                                  "volume_sampling", "volume_interpolation",
                                                                  "volume_step_rate"))
        ok = ok and same
        notes.append("defaults as Blender's Cycles: %s" % same)
        return ok, "; ".join(notes), res

    if case == "settings_volume":
        # Material > Settings > Volume (Sampling Distance, Equiangular,
        # Multiple Importance, Interpolation Cubic), the world's Volume
        # (Sampling Distance and Multiple Importance) and Render > Volumes
        # (Biased with Step Rate, Max Steps and the world's Step Size), each
        # against stock Cycles; a coarse biased Step Rate changes the picture.
        scene = test_passes.test_scene(setup)
        box, fog = fog_box(scene)
        names = ("Combined",)
        ok, notes, res, mis, *_ = both(scene, out, case + "_mis", render, names)
        own = fog.bicycles
        for choice in ("DISTANCE", "EQUIANGULAR"):
            own.volume_sampling = choice
            good, n, res, _, *_ = both(scene, out, "%s_%s" % (case, choice.lower()), render, names)
            ok, notes = ok and good, notes + n
        own.volume_sampling, own.volume_interpolation = 'MULTIPLE_IMPORTANCE', 'CUBIC'
        good, n, res, _, *_ = both(scene, out, case + "_cubic", render, names)
        ok, notes = ok and good, notes + n
        world_fog(scene)
        w = scene.world.bicycles
        for choice in ("DISTANCE", "MULTIPLE_IMPORTANCE"):
            w.volume_sampling = choice
            good, n, res, _, *_ = both(scene, out, "%s_world_%s" % (case, choice.lower()), render, names)
            ok, notes = ok and good, notes + n
        s = scene.bicycles
        s.volume_biased = True
        s.volume_step_rate, own.volume_step_rate, w.volume_step_size = 1.0, 0.5, 0.5
        good, n, res, biased, *_ = both(scene, out, case + "_biased", render, names)
        ok, notes = ok and good, notes + n
        s.volume_step_rate, s.volume_max_steps, own.volume_step_rate = 40.0, 2, 20.0
        good, n, res, coarse, *_ = both(scene, out, case + "_coarse", render, names)
        ok, notes = ok and good, notes + n
        if biased and coarse:
            moved, d = test_lightpaths.changed(coarse, biased, "Combined", 0.01)
            ok = ok and moved
            notes.append("a coarse biased Step Rate and 2 Max Steps change Combined by %.0f%%" % (100 * d))
        own_d, theirs_d = w.bl_rna.properties, scene.world.cycles.bl_rna.properties
        same = all(own_d[k].default == theirs_d[k].default for k in WORLD_KEYS) and all(
            s.bl_rna.properties[k].default == scene.cycles.bl_rna.properties[k].default
            for k in ("volume_biased", "volume_step_rate", "volume_max_steps"))
        ok = ok and same
        notes.append("defaults as Blender's Cycles: %s" % same)
        return ok, "; ".join(notes), res

    if case == "settings_layer_samples":
        # View Layer > Override > Samples with Sampling > Advanced > Layer
        # Samples Use, Bounded and Ignore: the samples taken, against the
        # samples stock Cycles writes in its image.
        scene = test_passes.test_scene(setup)
        scene.render.resolution_x, scene.render.resolution_y = 64, 48
        scene.bicycles.use_adaptive_sampling = False
        scene.bicycles.samples = 16
        vl = scene.view_layers[0]
        ok, notes = True, []
        for layer, mode in ((0, 'USE'), (4, 'USE'), (4, 'BOUNDED'), (40, 'BOUNDED'), (40, 'USE'), (40, 'IGNORE')):
            vl.samples = layer
            scene.bicycles.use_layer_samples = mode
            path = os.path.join(out, "%s_%d_%s.exr" % (case, layer, mode.lower()))
            res, ours, attrs = test_passes.exr_render(scene, path, render)
            to_cycles(scene, 16)
            scene.cycles.use_adaptive_sampling = False
            _, theirs, cattrs = test_passes.exr_render(scene, path.replace(".exr", "_cycles.exr"), render)
            scene.render.engine = 'BICYCLES'
            a, b = samples_of(attrs, "bicycles"), samples_of(cattrs, "cycles")
            good = not res["error"] and a is not None and a == b
            ok = ok and good
            notes.append("%d %s: %s / %s" % (layer, mode, a, b))
        return ok, "samples (Bicycles / Cycles): " + ", ".join(notes), res

    if case == "settings_override":
        # View Layer > Override > Material Override and World Override against
        # stock Cycles; both change the picture, and the Fur object takes the
        # override material.
        scene = test_passes.test_scene(setup)
        names = ("Combined", "Material Index")
        scene.view_layers[0].use_pass_material_index = True
        ok, notes, res, base, *_ = both(scene, out, case + "_none", render, names)

        def red(nodes, links, out_):
            b = nodes.new("ShaderNodeBsdfPrincipled")
            b.inputs["Base Color"].default_value = (0.9, 0.05, 0.05, 1.0)
            links.new(b.outputs[0], out_.inputs["Surface"])

        override = node_material("override", red)
        override.pass_index = 11
        scene.view_layers[0].material_override = override
        good, n, res, mat_over, *_ = both(scene, out, case + "_material", render, names)
        ok, notes = ok and good, notes + n
        if base and mat_over:
            moved, d = test_lightpaths.changed(mat_over, base, "Combined", 0.05)
            index = float((np.abs(mat_over["Material Index"][:, :, 0] - 11) < 0.5).mean())
            ok = ok and moved and index > 0.5
            notes.append("Material Override changes Combined by %.0f%%, index 11 on %.0f%% of pixels"
                         % (100 * d, 100 * index))
        scene.view_layers[0].material_override = None
        green = bpy.data.worlds.new("green")
        green.use_nodes = True
        green.node_tree.nodes["Background"].inputs["Color"].default_value = (0.1, 0.8, 0.1, 1.0)
        green.mist_settings.start, green.mist_settings.depth = 2.0, 12.0
        scene.view_layers[0].world_override = green
        good, n, res, world_over, *_ = both(scene, out, case + "_world", render, names)
        ok, notes = ok and good, notes + n
        if base and world_over:
            g = world_over["Combined"][:, :, 1].mean() / max(world_over["Combined"][:, :, 2].mean(), 1e-6)
            g0 = base["Combined"][:, :, 1].mean() / max(base["Combined"][:, :, 2].mean(), 1e-6)
            ok = ok and g > 1.5 * g0
            notes.append("World Override: green over blue %.2f against %.2f" % (g, g0))
        # Fur under the override material.
        fscene, skin, fur, floor, n_strands = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur,
                                                                        groom, samples=16)
        fscene.render.film_transparent = False
        fscene.view_layers[0].use_pass_material_index = True
        skin.hide_render = False
        r1, plain, _ = test_passes.exr_render(fscene, os.path.join(out, case + "_fur.exr"), render)
        override = node_material("override", red)
        override.pass_index = 11
        fscene.view_layers[0].material_override = override
        r2, over, _ = test_passes.exr_render(fscene, os.path.join(out, case + "_fur_override.exr"), render)
        fscene.view_layers[0].material_override = None
        fur.hide_render = True
        r3, bald, _ = test_passes.exr_render(fscene, os.path.join(out, case + "_bald.exr"), render)
        res = r2
        if not (plain and over and bald):
            return False, "missing image: %s" % (r1.get("error") or r2.get("error") or r3.get("error")), res
        mask = fur_pixels(plain, bald)
        ratio = over["Combined"][:, :, 0][mask].mean() / max(over["Combined"][:, :, 1][mask].mean(), 1e-6)
        ratio0 = plain["Combined"][:, :, 0][mask].mean() / max(plain["Combined"][:, :, 1][mask].mean(), 1e-6)
        index = float((np.abs(over["Material Index"][:, :, 0][mask] - 11) < 0.5).mean())
        good = not r2["error"] and mask.mean() > 0.005 and ratio > 3.0 and ratio > 1.5 * ratio0 and index > 0.9
        ok = ok and good
        notes.append("fur under the override: red over green %.1f against %.1f, index 11 on %.0f%% of fur pixels"
                     % (ratio, ratio0, 100 * index))
        return ok, "; ".join(notes), res

    if case == "settings_fur":
        # A Fur object's AO Distance under Fast GI changes the fur and only
        # the fur; its shadow caustics, cast and received, render; its
        # material's Settings reach its shader: Transparent Shadows off on a
        # fur of transparent strands darkens its shadow.
        scene, skin, fur, floor, n_strands = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur,
                                                                       groom, samples=32)
        scene.render.film_transparent = False
        floor.is_shadow_catcher = False
        s = scene.bicycles
        s.use_fast_gi, s.max_bounces, s.ao_bounces_render = True, 4, 1
        scene.world.light_settings.distance = 5.0
        r0, far, _ = test_passes.exr_render(scene, os.path.join(out, case + "_ao_world.exr"), render)
        fur.bicycles.ao_distance = 0.02
        r1, near, _ = test_passes.exr_render(scene, os.path.join(out, case + "_ao_fur.exr"), render)
        fur.hide_render = True
        r2, bald, _ = test_passes.exr_render(scene, os.path.join(out, case + "_bald.exr"), render)
        fur.hide_render = False
        if not (far and near and bald):
            return False, "missing image: %s" % (r0.get("error") or r1.get("error") or r2.get("error")), r1
        mask = fur_pixels(far, bald)
        diff = np.abs(near["Combined"][:, :, :3] - far["Combined"][:, :, :3]).max(2)
        on_fur = float(diff[mask].mean())
        off_fur = float(diff[~mask].mean())
        ok = not (r0["error"] or r1["error"]) and mask.mean() > 0.005 and on_fur > 3 * off_fur and on_fur > 0.01
        notes = ["fur AO Distance changes fur pixels by %.3f, others by %.3f" % (on_fur, off_fur)]
        fur.bicycles.ao_distance = 0.0
        s.use_fast_gi = False
        # Shadow caustics: a glass ball over the fur casts, the fur receives.
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5, location=(0.3, 0.2, 2.4))
        ball = bpy.context.active_object
        bpy.ops.object.shade_smooth()
        ball.data.materials.append(test_visibility.glass("caustic_glass", 0.0))
        ball.visible_camera = False
        light = scene.objects["Light"]
        light.data.type = 'POINT'
        light.data.energy = 1500.0
        light.data.shadow_soft_size = 0.02
        light.location = (0.3, 0.2, 4.5)
        light.data.bicycles.is_caustics_light = True
        ball.bicycles.is_caustics_caster = True
        r3, plain, _ = test_passes.exr_render(scene, os.path.join(out, case + "_caustics_off.exr"), render)
        fur.bicycles.is_caustics_receiver = True
        r4, caustic, _ = test_passes.exr_render(scene, os.path.join(out, case + "_caustics_on.exr"), render)
        res = r4
        if not (plain and caustic):
            return False, "missing image: %s" % (r3.get("error") or r4.get("error")), res
        d = np.abs(caustic["Combined"][:, :, :3] - plain["Combined"][:, :, :3]).max(2)
        good = not (r3["error"] or r4["error"]) and float(d[mask].mean()) > 2 * float(d[~mask].mean()) and \
            r4["fur"][0].get("rendered") == n_strands
        ok = ok and good
        notes.append("fur receiving shadow caustics changes fur pixels by %.3f, others by %.3f"
                     % (float(d[mask].mean()), float(d[~mask].mean())))
        fur.bicycles.is_caustics_receiver = False
        bpy.data.objects.remove(ball)
        light.data.bicycles.is_caustics_light = False
        light.data.type = 'SUN'
        light.data.energy = 4.0

        def see_through(nodes, links, out_):
            t = nodes.new("ShaderNodeBsdfTransparent")
            hb = nodes.new("ShaderNodeBsdfHairPrincipled")
            mix = nodes.new("ShaderNodeMixShader")
            mix.inputs["Fac"].default_value = 0.2
            links.new(t.outputs[0], mix.inputs[1])
            links.new(hb.outputs[0], mix.inputs[2])
            links.new(mix.outputs[0], out_.inputs["Surface"])

        fm = node_material("fur_see_through", see_through)
        fur.bicycles_fur.material = fm
        fur.bicycles_fur.radius_scale = 20.0
        r5, light_shadow, _ = test_passes.exr_render(scene, os.path.join(out, case + "_shadow_on.exr"), render)
        fm.use_transparent_shadow = False
        r6, dark_shadow, _ = test_passes.exr_render(scene, os.path.join(out, case + "_shadow_off.exr"), render)
        res = r6
        if not (light_shadow and dark_shadow):
            return False, "missing image: %s" % (r5.get("error") or r6.get("error")), res
        a = light_shadow["Combined"][:, :, :3].mean()
        b = dark_shadow["Combined"][:, :, :3].mean()
        good = not (r5["error"] or r6["error"]) and b < 0.97 * a
        ok = ok and good
        notes.append("fur material's Transparent Shadows off: mean %.4f against %.4f" % (b, a))
        return ok, "; ".join(notes), res

    if case == "settings_cancel":
        # Cancelled while ray marching a volume in many small steps, with fur:
        # keeps what was rendered.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000,
                                              width=320, height=240)
        box, fog = fog_box(scene)
        world_fog(scene)
        s = scene.bicycles
        s.volume_biased, s.volume_step_rate, s.volume_max_steps = True, 0.05, 65536
        s.use_adaptive_sampling = False
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = res.get("cancelled") and not res["error"] and ours and "Combined" in ours and res.get("time", 99) < 15
        return ok, "cancelled after %.1f s, image kept: %s" % (res.get("time", 0.0), bool(ours)), res

    if case == "settings_bad":
        # The wrong way: settings out of range, unknown or of the wrong type
        # handed to the module give ValueError, never a crash; a good
        # description still renders.
        scene, skin, fur, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom,
                                                         samples=1, width=16, height=16, strands=20)
        fur.bicycles_fur.material = node_material(
            "fur_mat", lambda nodes, links, o: links.new(nodes.new("ShaderNodeBsdfHairPrincipled").outputs[0],
                                                         o.inputs["Surface"]))
        skin.data.materials.append(bpy.data.materials.new("flat"))
        world_fog(scene)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        nobool = np.array([1, 2])
        nan = float("nan")
        bad = [(None, "volume_ray_marching", nobool), (None, "volume_step_rate", 0.001),
               (None, "volume_step_rate", 101.0), (None, "volume_step_rate", nan), (None, "volume_max_steps", 1),
               (None, "volume_max_steps", 70000), (None, "volume_max_steps", "x"),
               ("world", "volume_sampling", "SOME"), ("world", "volume_sampling", 2),
               ("world", "volume_interpolation", "NEAREST"), ("world", "volume_step_rate", 0.0),
               ("world", "volume_step_rate", 1e6),
               ("material", "emission_sampling", "BOTH"), ("material", "emission_sampling", 1),
               ("material", "use_transparent_shadow", nobool), ("material", "use_bump_map_correction", nobool),
               ("material", "volume_sampling", "distance"), ("material", "volume_interpolation", "LINEAR "),
               ("material", "volume_step_rate", 0.0), ("material", "volume_step_rate", 5000.0),
               ("material", "volume_step_rate", float("inf")),
               ("furs", "ao_distance", -1.0), ("furs", "ao_distance", nan), ("furs", "is_caustics_caster", nobool),
               ("furs", "is_caustics_receiver", nobool), ("furs", "material_settings", "fast"),
               ("fur_material", "emission_sampling", "SOME"), ("fur_material", "volume_step_rate", -1.0)]
        outcomes = []
        for where, key, value in bad:
            d = dict(desc)
            if where is None:
                d[key] = value
            elif where == "world":
                d["world"] = dict(desc["world"])
                d["world"][key] = value
            elif where == "material":
                d["meshes"] = [dict(x) for x in desc["meshes"]]
                d["meshes"][0]["materials"] = [dict(m) for m in desc["meshes"][0]["materials"]]
                d["meshes"][0]["materials"][0][key] = value
            elif where == "fur_material":
                d["furs"] = [dict(x) for x in desc["furs"]]
                d["furs"][0]["material_settings"] = dict(desc["furs"][0]["material_settings"])
                d["furs"][0]["material_settings"][key] = value
            else:
                d[where] = [dict(x) for x in desc[where]]
                d[where][0][key] = value
            try:
                r = module.render(d)
                outcomes.append("%s %s rendered%s" % (where, key, " with an error" if r["error"] else ""))
            except ValueError:
                outcomes.append("ValueError")
        r = module.render(dict(desc))
        good = not r["error"]
        ok = outcomes == ["ValueError"] * len(bad) and good
        wrong = [o for o in outcomes if o != "ValueError"]
        return ok, "%d of %d gave ValueError%s; a good description %s" % (
            len(bad) - len(wrong), len(bad), (" (" + ", ".join(wrong) + ")") if wrong else "",
            "renders" if good else "fails: " + r["error"]), res

    if case == "settings_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small with a volume ray marched in
        # small steps, a world fog, overrides and fur on a large image: a clean
        # error, never a crash.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=4,
                                              width=1000, height=750, strands=500)
        fog_box(scene)
        world_fog(scene)
        scene.bicycles.volume_biased, scene.bicycles.volume_step_rate = True, 0.01
        scene.view_layers[0].samples = 2
        scene.view_layers[0].material_override = bpy.data.materials["fog"]
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res
