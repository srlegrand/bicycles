# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Sets up the ALab stoat fur test scene in stock Blender 5.2.0 with the
Bicycles addon from this folder. Run by ./blender.sh:

  blender --python blender/alab_scene.py -- --alab DIR --groom FILE.balb [--render OUT.png]

With --custom-blender it sets up the same scene in the custom Blender build of plan
item 4 (tools/blender/build_blender.sh): Blender's own Cycles is Bicycles there
and renders the Fur object itself, without the addon.

The skin, the props of the stoat's geocache and the shot camera come from the
ALab USD files through Blender's own USD importer, animated. The fur is a
Bicycles Fur object reading the groom alab_export.py wrote, bound to the skin
at render time with the test-only closest-point binding (not the production
binding schema).

ALab: Netflix Animation Studios ALab, ASWF Asset License. Every image made from
it carries the notice below, burnt in through Blender's stamp note.
"""

import argparse
import os
import sys

import bpy

NOTICE = "Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved."
GEOCACHE = ("techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/"
            "mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda")
CAMERA = ("techvar_assets/fragment/cameracache/animbase/camera01/base/cache/"
          "mk020_0281_cameracache_animbase_camera01_base_cache.usd")
SKIN = "body_M_geo"


def fail(message):
    print("Error: " + message, file=sys.stderr)
    if bpy.app.background:
        sys.exit(1)
    raise SystemExit(1)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="alab_scene.py")
    ap.add_argument("--alab", required=True, help="folder holding the extracted ALab files")
    ap.add_argument("--groom", required=True, help="groom written by tools/bicycles/alab_export.py")
    ap.add_argument("--frame", type=int, default=1024)
    ap.add_argument("--samples", type=int, default=32)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--percentage", type=int, default=100)
    ap.add_argument("--strand-step", type=int, default=1)
    ap.add_argument("--zoom", type=float, default=2.0,
                    help="above 0 (default 2, as the Gaffer script): add a camera at the shot camera's position, aimed at the stoat, with the "
                         "focal length times this, and render through it")
    ap.add_argument("--no-motion-blur", action="store_true")
    ap.add_argument("--motion-steps", type=int, default=3,
                    help="motion steps of the scene (Bicycles > Motion Steps, odd, 3 to 129)")
    ap.add_argument("--border", type=float, nargs=4, metavar=("MIN_X", "MAX_X", "MIN_Y", "MAX_Y"),
                    help="render only this part of the image, as fractions from the bottom left (Blender's "
                         "render region); the image keeps its size unless --crop")
    ap.add_argument("--crop", action="store_true", help="with --border: the image is the border alone")
    ap.add_argument("--tile-size", type=int, default=0,
                    help="render in tiles of this many pixels (8 and up), as Cycles' tiling; 0 keeps the default")
    ap.add_argument("--fur-shader", choices=("principled", "hair"), default="principled",
                    help="fur material: the groom's strand colour into a Principled BSDF (as the Gaffer script "
                         "and bicycles_alabtest), or into a Principled Hair BSDF (Chiang, direct colouring)")
    ap.add_argument("--fur-grade", action="store_true",
                    help="grade the fur colour in its material: an RGB Curves contrast on the strand colour and "
                         "a Float Curve on Hair Info Intercept darkening the roots")
    ap.add_argument("--passes", action="store_true",
                    help="render passes as well (data, indexes, light); the skin has object index 1, the fur 2, "
                         "the props 3. A --render file ending in .exr is a multilayer EXR holding them all")
    ap.add_argument("--cryptomatte", action="store_true",
                    help="Cryptomatte Object, Material and Asset passes (Levels 6): the fur is the object "
                         "'stoat_fur', its material 'stoat_fur', its asset the skin's. A --render file ending in .exr holds "
                         "them with their manifests")
    ap.add_argument("--lightgroups", action="store_true",
                    help="light groups: the key sun in 'key', the sky in 'sky' (passes Combined_key, Combined_sky)")
    ap.add_argument("--aovs", action="store_true",
                    help="shader AOVs from the fur material: 'strand_color' (colour) and 'intercept' (Hair Info "
                         "Intercept, 0 at the root, 1 at the tip)")
    ap.add_argument("--shadow-catcher", action="store_true",
                    help="a ground under the stoat as a shadow catcher, the film transparent: the image holds the "
                         "stoat and the shadows its fur and skin cast on the ground (with an .exr, also the "
                         "Shadow Catcher pass)")
    ap.add_argument("--fast-gi", action="store_true",
                    help="Light Paths > Fast GI Approximation (Replace) after one bounce, World > AO Distance 30 "
                         "(centimetres, ALab's units); the key sun at 4500 K, its strength 0.75 at Exposure 2 (3 in all, as without the option)")
    ap.add_argument("--clay", action="store_true",
                    help="View Layer > Override > Material Override with a grey clay material: the stoat and every "
                         "strand of its fur render in it, to judge the fur's shape")
    ap.add_argument("--instance", action="store_true",
                    help="put the stoat's meshes and its Fur object in a collection and render a second stoat beside "
                         "the first as a collection instance of it, its fur instanced with it (the closeup camera "
                         "widens to hold both)")
    ap.add_argument("--instance-unseen", action="store_true",
                    help="with --instance: the second stoat's instancer is hidden from camera rays (Object > "
                         "Visibility > Ray Visibility > Camera off), so only its light and shadows show; its fur "
                         "still shares the first stoat's fur, taking the instancer's Visibility at that placement")
    ap.add_argument("--tint", action="store_true",
                    help="with --instance: tints each stoat's fur through an Instancer attribute 'tint' (a custom "
                         "property, warm on the first stoat's body, cool on the second stoat's instancer), which "
                         "the fur material multiplies the groom's colour by; the two stoats still share one fur")
    ap.add_argument("--fur-tint", action="store_true",
                    help="with --instance --tint: the Fur object carries a 'tint' of its own (pale green), which the "
                         "first stoat's fur takes instead of its body's; the second stoat's fur still takes its "
                         "instancer's, and the two still share one fur, the Fur object's own tint given per placement")
    ap.add_argument("--fur-no-shadow", action="store_true",
                    help="the Fur object's own Ray Visibility > Shadow off: the fur casts no shadow, the skin still "
                         "does. With --instance --instance-unseen the two stoats' instancers differ too, and they "
                         "still share one fur, the Fur object's settings given per placement")
    ap.add_argument("--chunk", type=int, default=0,
                    help="strands per chunk of the Fur object (each chunk its own Hair node and BVH; default the "
                         "Fur object's own, 500,000)")
    ap.add_argument("--render", help="render to this file and quit (.exr: multilayer EXR with every pass)")
    ap.add_argument("--light-paths", metavar="PRESET",
                    help="apply one of Render > Light Paths' presets (Direct Light, Limited Global Illumination, "
                         "Fast Global Illumination, Full Global Illumination, Default), as its menu does")
    ap.add_argument("--custom-blender", action="store_true",
                    help="the custom Blender build (tools/blender/build_blender.sh): render with its own Cycles, "
                         "which is Bicycles, instead of the addon")
    ap.add_argument("--viewport", action="store_true",
                    help="open with the 3D viewport in Rendered shading, looking through the camera: Bicycles "
                         "renders the viewport, fur included (no motion blur there, as in Cycles' viewport)")
    a = ap.parse_args(argv)
    if a.chunk and a.chunk < 1000:
        fail("--chunk takes 1000 strands or more")
    if a.instance_unseen and not a.instance:
        fail("--instance-unseen needs --instance")
    if a.tint and not a.instance:
        fail("--tint needs --instance")
    if a.fur_tint and not a.tint:
        fail("--fur-tint needs --instance --tint")
    if a.viewport and a.render:
        fail("--viewport is for the UI; --render renders without it")
    a.light_paths_file = None
    if a.light_paths:
        # The Light Paths presets the addon ships.
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bicycles", "presets", "bicycles",
                              "integrator")
        names = {f[:-3].replace("_", " ").lower(): os.path.join(folder, f)
                 for f in sorted(os.listdir(folder)) if f.endswith(".py")}
        a.light_paths_file = names.get(a.light_paths.replace("_", " ").lower())
        if a.light_paths_file is None:
            fail("--light-paths takes one of: %s" % ", ".join(n.title() for n in sorted(names)))

    for rel in (GEOCACHE, CAMERA):
        if not os.path.isfile(os.path.join(a.alab, rel)):
            fail("ALab file missing: %s" % os.path.join(a.alab, rel))
    if not os.path.isfile(a.groom):
        fail("groom missing: %s" % a.groom)

    if a.custom_blender:
        if "bicycles_fur" not in bpy.types.Object.bl_rna.properties:
            fail("--custom-blender needs the custom Blender build (tools/blender/build_blender.sh); this Blender's "
                 "Cycles has no Fur objects")
        if a.instance:
            fail("--instance is not in the custom Blender build yet: instanced Fur objects are not followed there")
        steps = a.motion_steps - 1
        if steps < 2 or steps & (steps - 1):
            fail("--motion-steps with --custom-blender takes 3, 5, 9, 17, 33, 65 or 129 (Cycles' motion steps)")
        if a.light_paths:
            folder = None
            for p in bpy.utils.preset_paths("cycles/integrator"):
                folder = p
            names = {f[:-3].replace("_", " ").lower(): os.path.join(folder, f)
                     for f in sorted(os.listdir(folder)) if f.endswith(".py")} if folder else {}
            a.light_paths_file = names.get(a.light_paths.replace("_", " ").lower())
            if a.light_paths_file is None:
                fail("--light-paths takes one of: %s" % ", ".join(n.title() for n in sorted(names)))
    else:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import bicycles
        if not hasattr(bpy.types.Scene, "bicycles"):
            bicycles.register()

    if bpy.app.background:
        setup(a)
        return
    # No splash screen over the scene (--factory-startup would show it).
    bpy.context.preferences.view.show_splash = False
    # With the UI, the importers need a window: set up once it is there.
    def later():
        wm = bpy.context.window_manager
        if not wm.windows:
            return 0.2
        window = wm.windows[0]
        area = max(window.screen.areas, key=lambda ar: ar.width * ar.height)
        try:
            with bpy.context.temp_override(window=window, area=area):
                setup(a)
        except SystemExit:
            pass
        return None
    bpy.app.timers.register(later, first_interval=0.1)


def setup(a):
    # Start from the factory scene without its cube, light and camera.
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for coll in (bpy.data.meshes, bpy.data.lights, bpy.data.cameras, bpy.data.materials):
        for d in list(coll):
            if d.users == 0:
                coll.remove(d)
    scene = bpy.context.scene

    # USD units as they are (centimetres), so the groom file and the skin agree.
    common = dict(scale=1.0, apply_unit_conversion_scale=False, import_materials=False,
                  import_subdivision=False, import_proxy=False, import_guide=False, import_render=True,
                  import_lights=False)
    bpy.ops.wm.usd_import(filepath=os.path.join(a.alab, GEOCACHE), set_frame_range=False, import_cameras=False,
                          **common)
    skin = bpy.data.objects.get(SKIN)
    if skin is None or skin.type != 'MESH':
        fail("the geocache has no %s mesh" % SKIN)
    bpy.ops.wm.usd_import(filepath=os.path.join(a.alab, CAMERA), set_frame_range=False, import_cameras=True,
                          **common)
    cams = [o for o in scene.objects if o.type == 'CAMERA']
    if not cams:
        fail("the camera cache has no camera")
    shot = cams[0]
    scene.camera = shot
    scene.frame_start, scene.frame_end = a.frame - 10, a.frame + 10
    scene.frame_set(a.frame)

    if a.zoom > 0.0:
        # Same position as the shot camera, aimed at the skin's centre.
        import mathutils
        dg = bpy.context.evaluated_depsgraph_get()
        skin_eval = skin.evaluated_get(dg)
        corners = [skin_eval.matrix_world @ mathutils.Vector(c) for c in skin_eval.bound_box]
        centre = sum(corners, mathutils.Vector()) / 8.0
        cam_data = shot.data.copy()
        cam_data.lens = shot.data.lens * a.zoom
        close = bpy.data.objects.new("fur_closeup", cam_data)
        scene.collection.objects.link(close)
        pos = shot.matrix_world.translation.copy()
        close.location = pos
        close.rotation_mode = 'QUATERNION'
        close.rotation_quaternion = (centre - pos).to_track_quat('-Z', 'Y')
        scene.camera = close

    # Light as bicycles_alabtest: a soft sky and a key sun.
    world = bpy.data.worlds.new("sky")
    if not world.node_tree:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.55, 0.6, 0.7, 1.0)
    bg.inputs["Strength"].default_value = 0.6
    scene.world = world
    sun_data = bpy.data.lights.new("key", 'SUN')
    sun_data.energy = 3.0
    sun_data.color = (1.0, 0.95, 0.88)
    sun_data.angle = 0.15
    sun = bpy.data.objects.new("key", sun_data)
    scene.collection.objects.link(sun)
    # Shine down and away from the camera's side of the set (USD is Y up; the
    # importer turns the stage Z up).
    import mathutils
    travel = mathutils.Vector((0.4, 0.45, -0.8)).normalized()
    sun.rotation_mode = 'QUATERNION'
    sun.rotation_quaternion = travel.to_track_quat('-Z', 'Y')

    # Meshes in mid grey, as bicycles_alabtest and the Gaffer script give them.
    grey = bpy.data.materials.new("mesh_grey")
    grey.diffuse_color = (0.5, 0.5, 0.5, 1.0)
    if grey.node_tree is None:
        grey.use_nodes = True
    for node in grey.node_tree.nodes:
        if node.type == 'BSDF_PRINCIPLED':
            node.inputs["Base Color"].default_value = (0.5, 0.5, 0.5, 1.0)
    # The whiskers (Curves objects from the geocache's BasisCurves) too, as the
    # Gaffer script gives every location under /root.
    for o in scene.objects:
        if o.type in {'MESH', 'CURVES'}:
            o.data.materials.clear()
            o.data.materials.append(grey)

    if a.shadow_catcher:
        # A ground at the stoat's lowest point, wide enough for its shadow,
        # catching the shadows on a transparent film.
        import mathutils
        dg = bpy.context.evaluated_depsgraph_get()
        skin_eval = skin.evaluated_get(dg)
        corners = [skin_eval.matrix_world @ mathutils.Vector(c) for c in skin_eval.bound_box]
        lo = mathutils.Vector([min(c[i] for c in corners) for i in range(3)])
        hi = mathutils.Vector([max(c[i] for c in corners) for i in range(3)])
        half = 3.0 * max(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)
        cx, cy = 0.5 * (lo.x + hi.x), 0.5 * (lo.y + hi.y)
        ground_mesh = bpy.data.meshes.new("ground")
        ground_mesh.from_pydata([(cx - half, cy - half, lo.z), (cx + half, cy - half, lo.z),
                                 (cx + half, cy + half, lo.z), (cx - half, cy + half, lo.z)], [], [(0, 1, 2, 3)])
        ground_mesh.materials.append(grey)
        ground = bpy.data.objects.new("ground", ground_mesh)
        scene.collection.objects.link(ground)
        ground.is_shadow_catcher = True
        scene.render.film_transparent = True

    fur = bpy.data.objects.new("stoat_fur", None)
    fur.empty_display_type = 'SPHERE'
    scene.collection.objects.link(fur)
    fur.bicycles_fur.enabled = True
    fur.bicycles_fur.filepath = os.path.abspath(a.groom)
    fur.bicycles_fur.skin = skin
    fur.bicycles_fur.strand_step = a.strand_step
    if a.chunk:
        fur.bicycles_fur.chunk = a.chunk
    fur.location = skin.matrix_world.translation
    # The fur's material, a node tree reading the groom's per-strand colour.
    fur_mat = bpy.data.materials.new("stoat_fur")
    if fur_mat.node_tree is None:
        fur_mat.use_nodes = True
    nt = fur_mat.node_tree
    strand = nt.nodes.new("ShaderNodeAttribute")
    strand.attribute_name = "strand_color"
    strand.location = (-450, 300)
    color = strand.outputs["Color"]
    if a.fur_grade:
        strand.location = (-1100, 420)
        curves = nt.nodes.new("ShaderNodeRGBCurve")
        curves.location = (-900, 420)
        c = curves.mapping.curves[3]
        c.points.new(0.25, 0.17)
        c.points.new(0.7, 0.82)
        nt.links.new(color, curves.inputs["Color"])
        info = nt.nodes.new("ShaderNodeHairInfo")
        info.location = (-1100, 60)
        ramp = nt.nodes.new("ShaderNodeFloatCurve")
        ramp.location = (-900, 60)
        rc = ramp.mapping.curves[0]
        rc.points[0].location = (0.0, 0.3)
        rc.points.new(0.35, 0.85)
        rc.points[len(rc.points) - 1].location = (1.0, 1.0)
        nt.links.new(info.outputs["Intercept"], ramp.inputs["Value"])
        mul = nt.nodes.new("ShaderNodeMix")
        mul.data_type = 'RGBA'
        mul.blend_type = 'MULTIPLY'
        mul.inputs["Factor"].default_value = 1.0
        mul.location = (-550, 300)
        nt.links.new(curves.outputs["Color"], mul.inputs[6])
        nt.links.new(ramp.outputs["Value"], mul.inputs[7])
        color = mul.outputs[2]
    if a.tint:
        # Attribute of type Instancer: the instancer's custom property for an
        # instance, else the object's (for the fur: its skin's, at each
        # placement), as Blender's Cycles looks it up.
        tint = nt.nodes.new("ShaderNodeAttribute")
        tint.attribute_type = 'INSTANCER'
        tint.attribute_name = "tint"
        tint.location = (-900, 40)
        strand.location = (strand.location.x - 450, strand.location.y)
        mul = nt.nodes.new("ShaderNodeMix")
        mul.data_type = 'RGBA'
        mul.blend_type = 'MULTIPLY'
        mul.inputs["Factor"].default_value = 1.0
        mul.location = (-500, 300)
        nt.links.new(color, mul.inputs[6])
        nt.links.new(tint.outputs["Color"], mul.inputs[7])
        color = mul.outputs[2]
    if a.fur_shader == "hair":
        for n in [n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED']:
            nt.nodes.remove(n)
        nt.nodes["Material Output"].location = (300, 300)
        hair = nt.nodes.new("ShaderNodeBsdfHairPrincipled")
        hair.model = 'CHIANG'
        hair.parametrization = 'COLOR'
        hair.inputs["Roughness"].default_value = 0.4
        hair.inputs["Radial Roughness"].default_value = 0.6
        hair.location = (-150, 300)
        nt.links.new(color, hair.inputs["Color"])
        nt.links.new(hair.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
    else:
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Roughness"].default_value = 1.0
        nt.links.new(color, bsdf.inputs["Base Color"])
    fur.bicycles_fur.material = fur_mat

    r = scene.render
    r.engine = 'CYCLES' if a.custom_blender else 'BICYCLES'
    # The custom build's Cycles settings carry the names the addon's took from them.
    settings = scene.cycles if a.custom_blender else scene.bicycles
    if a.custom_blender:
        scene.cycles.device = 'CPU'
    sensor_ratio = shot.data.sensor_height / shot.data.sensor_width if shot.data.sensor_width > 0 else 9 / 16
    r.resolution_x = a.width
    r.resolution_y = max(16, int(round(a.width * sensor_ratio)))
    r.resolution_percentage = a.percentage
    r.use_motion_blur = not a.no_motion_blur
    r.motion_blur_shutter = 0.5
    if a.custom_blender:
        # Cycles' motion steps are per object: 2^(steps - 1) + 1.
        level = (a.motion_steps - 1).bit_length()
        for o in scene.objects:
            if o.type == 'MESH':
                o.cycles.motion_steps = level
    else:
        scene.bicycles.motion_steps = a.motion_steps
    settings.samples = a.samples
    # The Rendered viewport's samples, the same.
    settings.preview_samples = a.samples
    if a.border:
        x0, x1, y0, y1 = a.border
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            fail("--border needs 0 <= MIN_X < MAX_X <= 1 and 0 <= MIN_Y < MAX_Y <= 1")
        r.use_border = True
        r.use_crop_to_border = a.crop
        r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y = x0, x1, y0, y1
    if a.tile_size:
        if a.tile_size < 8:
            fail("--tile-size must be 8 or more")
        settings.use_auto_tile = True
        settings.tile_size = a.tile_size
    scene.view_settings.view_transform = 'Standard'
    r.use_stamp = True
    for flag in ("use_stamp_date", "use_stamp_time", "use_stamp_render_time", "use_stamp_frame",
                 "use_stamp_camera", "use_stamp_lens", "use_stamp_scene", "use_stamp_filename",
                 "use_stamp_memory", "use_stamp_hostname", "use_stamp_marker", "use_stamp_frame_range",
                 "use_stamp_sequencer_strip"):
        if hasattr(r, flag):
            setattr(r, flag, False)
    r.use_stamp_note = True
    r.stamp_note_text = NOTICE

    if a.passes:
        vl = scene.view_layers[0]
        for prop in ("use_pass_z", "use_pass_mist", "use_pass_position", "use_pass_normal", "use_pass_uv",
                     "use_pass_object_index", "use_pass_material_index", "use_pass_diffuse_direct",
                     "use_pass_diffuse_indirect", "use_pass_diffuse_color", "use_pass_glossy_direct",
                     "use_pass_glossy_indirect", "use_pass_glossy_color", "use_pass_emit", "use_pass_environment",
                     "use_pass_ambient_occlusion"):
            setattr(vl, prop, True)
        # Motion vectors only without motion blur, as in Cycles.
        vl.use_pass_vector = a.no_motion_blur
        for o in scene.objects:
            if o.type == 'MESH':
                o.pass_index = 1 if o == skin else 3
        fur.pass_index = 2
        grey.pass_index = 1
        fur_mat.pass_index = 2
        mist = scene.world.mist_settings
        mist.start, mist.depth, mist.falloff = 50.0, 400.0, 'LINEAR'

    if a.lightgroups:
        vl = scene.view_layers[0]
        for name in ("key", "sky"):
            vl.lightgroups.add(name=name)
        sun.lightgroup = "key"
        world.lightgroup = "sky"

    if a.aovs:
        vl = scene.view_layers[0]
        for name, kind in (("strand_color", 'COLOR'), ("intercept", 'VALUE')):
            aov = vl.aovs.add()
            aov.name, aov.type = name, kind
        out_color = nt.nodes.new("ShaderNodeOutputAOV")
        out_color.aov_name = "strand_color"
        out_color.location = (0, -150)
        nt.links.new(strand.outputs["Color"], out_color.inputs["Color"])
        info = nt.nodes.new("ShaderNodeHairInfo")
        info.location = (-450, -350)
        out_value = nt.nodes.new("ShaderNodeOutputAOV")
        out_value.aov_name = "intercept"
        out_value.location = (0, -350)
        nt.links.new(info.outputs["Intercept"], out_value.inputs["Value"])

    if a.light_paths_file:
        bpy.ops.script.execute_preset(filepath=a.light_paths_file,
                                      menu_idname="CYCLES_PT_integrator_presets" if a.custom_blender else
                                      "RENDER_PT_bicycles_integrator_presets")

    if a.fast_gi:
        settings.use_fast_gi = True
        settings.fast_gi_method = 'REPLACE'
        settings.ao_bounces_render = 1
        scene.world.light_settings.ao_factor = 1.0
        scene.world.light_settings.distance = 30.0
        sun_data.use_temperature = True
        sun_data.temperature = 4500.0
        sun_data.color = (1.0, 1.0, 1.0)
        sun_data.exposure = 2.0
        sun_data.energy = 3.0 / 4.0

    if a.clay:
        clay = bpy.data.materials.new("clay")
        b = next(n for n in clay.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
        b.inputs["Base Color"].default_value = (0.55, 0.55, 0.55, 1.0)
        b.inputs["Roughness"].default_value = 0.7
        scene.view_layers[0].material_override = clay

    if a.shadow_catcher and a.render and a.render.lower().endswith(".exr"):
        (scene.view_layers[0].cycles if a.custom_blender else scene.view_layers[0].bicycles).use_pass_shadow_catcher = True

    if a.cryptomatte:
        vl = scene.view_layers[0]
        vl.use_pass_cryptomatte_object = True
        vl.use_pass_cryptomatte_material = True
        vl.use_pass_cryptomatte_asset = True
        vl.pass_cryptomatte_depth = 6

    if a.fur_no_shadow:
        fur.visible_shadow = False

    if a.instance:
        # The stoat as a character: its meshes and Fur object in a collection,
        # instanced once more beside it, to the right as the camera sees it.
        import mathutils
        char = bpy.data.collections.new("stoat_character")
        stoat = [o for o in scene.objects if o.type == 'MESH' and o.name not in ("ground",)] + [fur]
        for o in stoat:
            char.objects.link(o)
        cam = scene.camera
        right = (cam.matrix_world.to_3x3() @ mathutils.Vector((1.0, 0.0, 0.0))).normalized()
        dg = bpy.context.evaluated_depsgraph_get()
        skin_eval = skin.evaluated_get(dg)
        corners = [skin_eval.matrix_world @ mathutils.Vector(c) for c in skin_eval.bound_box]
        along = [c.dot(right) for c in corners]
        width = max(along) - min(along)
        copy = bpy.data.objects.new("stoat_instance", None)
        copy.instance_type = 'COLLECTION'
        copy.instance_collection = char
        copy.location = right * width * 0.9
        copy.visible_camera = not a.instance_unseen
        scene.collection.objects.link(copy)
        if a.tint:
            skin["tint"] = (1.0, 0.72, 0.5)
            copy["tint"] = (0.55, 0.75, 1.0)
            if a.fur_tint:
                # Where the stoat is not instanced, the Fur object's own tint
                # is found before its skin's; on the instance, the instancer's
                # is found first for both.
                fur["tint"] = (0.7, 1.0, 0.55)
        if cam.name == "fur_closeup":
            centre = sum(corners, mathutils.Vector()) / 8.0 + right * width * 0.45
            cam.rotation_quaternion = (centre - cam.matrix_world.translation).to_track_quat('-Z', 'Y')
            cam.data.lens *= 0.6

    # Select the fur so its panel is the one open in Object Properties.
    for o in scene.objects:
        o.select_set(False)
    fur.select_set(True)
    bpy.context.view_layer.objects.active = fur

    if a.viewport and not bpy.app.background:
        # The largest 3D viewport in Rendered shading, through the camera, the
        # camera's frame fitted to it.
        for win in bpy.context.window_manager.windows:
            areas = [ar for ar in win.screen.areas if ar.type == 'VIEW_3D']
            if not areas:
                continue
            area = max(areas, key=lambda ar: ar.width * ar.height)
            space = area.spaces.active
            space.shading.type = 'RENDERED'
            space.region_3d.view_perspective = 'CAMERA'
            region = next(rg for rg in area.regions if rg.type == 'WINDOW')
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.view3d.view_center_camera()
            break

    if a.render:
        r.filepath = os.path.abspath(a.render)
        if a.render.lower().endswith(".exr"):
            r.image_settings.media_type = 'MULTI_LAYER_IMAGE'  # OPEN_EXR_MULTILAYER
            r.image_settings.color_depth = '32'
            r.image_settings.exr_codec = 'ZIP'
        else:
            r.image_settings.file_format = 'PNG'
        try:
            bpy.ops.render.render(write_still=True)
        except RuntimeError:
            # Blender raises the render's error here; it is printed below,
            # from the engine, without a Python traceback.
            pass
        if a.custom_blender:
            ok = os.path.isfile(r.filepath)
            print("ALab render (custom Blender build): %s" % ("written " + r.filepath if ok else "no image written"))
            sys.exit(0 if ok else 2)
        from bicycles import engine
        last = engine.LAST
        print("ALab render: error %r, cancelled %s, fur %s, time %.1f s" % (
            last.get("error"), last.get("cancelled"), last.get("fur"), last.get("time", 0.0)))
        for line in last.get("log", []):
            print("  " + line)
        sys.exit(0 if not last.get("error") and not last.get("cancelled") else 2)


main()
