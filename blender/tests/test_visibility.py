# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Film Transparent, ray visibility, holdout and Shadow Catcher cases of the
Blender addon tests (test_addon.py runs them): against stock Cycles in the same
Blender, on fur, in tiles and a cropped render region, cancelled, under a tiny
memory cap, and malformed settings handed to the module."""

import os

import bpy
import numpy as np

from bicycles import engine, sync
import test_aov
import test_passes

ORDER = {"Shadow Catcher": "RGB"}


def to_cycles(scene, samples=64):
    test_aov.to_cycles(scene, samples)
    scene.cycles.film_transparent_glass = scene.bicycles.film_transparent_glass
    scene.cycles.film_transparent_roughness = scene.bicycles.film_transparent_roughness
    vl = scene.view_layers[0]
    vl.cycles.use_pass_shadow_catcher = vl.bicycles.use_pass_shadow_catcher
    if scene.world is not None:
        v = scene.world.bicycles_visibility
        cv = scene.world.cycles_visibility
        cv.camera, cv.diffuse, cv.glossy = v.camera, v.diffuse, v.glossy
        cv.transmission, cv.scatter = v.transmission, v.scatter


def glass(name, roughness):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    g = nt.nodes.new("ShaderNodeBsdfGlass")
    g.inputs["Roughness"].default_value = roughness
    nt.links.new(g.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
    return m


def mask_scene(setup, samples=64, width=200, height=150):
    """test_passes' scene with the floor a shadow catcher, the sphere a
    holdout, the cube seen by no camera ray but casting its shadow, a glass
    slab, a second cube that casts no shadow and a point light the camera
    sees, the film transparent."""
    scene = test_passes.test_scene(setup)
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.bicycles.samples = samples
    scene.render.film_transparent = True
    objs = scene.objects
    floor = next(o for o in objs if o.type == 'MESH' and o.name.startswith("Plane"))
    floor.is_shadow_catcher = True
    sphere = next(o for o in objs if o.name.startswith("Sphere"))
    sphere.is_holdout = True
    objs["Cube"].visible_camera = False
    bpy.ops.mesh.primitive_cube_add(size=0.6, location=(0.1, -1.6, -0.7))
    ghost = bpy.context.active_object
    ghost.name = "no_shadow"
    ghost.visible_shadow = False
    ghost.visible_glossy = False
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-0.2, -1.2, 0.0), scale=(1.2, 0.1, 0.8))
    slab = bpy.context.active_object
    slab.name = "slab"
    slab.data.materials.append(glass("glass", 0.0))
    point = bpy.data.lights.new("lamp", 'POINT')
    point.energy = 300.0
    point.shadow_soft_size = 0.4
    lamp = bpy.data.objects.new("lamp", point)
    lamp.location = (1.6, -2.0, 1.2)
    lamp.visible_camera = True
    lamp.visible_glossy = False
    scene.collection.objects.link(lamp)
    return scene


def alpha_stats(a, b):
    """Mean alpha of each and the block correlation of the two alphas."""
    aa, ab = a[:, :, 3:4], b[:, :, 3:4]
    return float(aa.mean()), float(ab.mean()), test_passes.block_corr(aa, ab)


def compare(ours, theirs, names):
    ok, notes = True, []
    for name in names:
        a, b = ours.get(name), theirs.get(name)
        if a is None or b is None:
            ok = False
            notes.append("%s missing" % name)
            continue
        good, n = test_passes.compare_with_cycles(name, a[:, :, :3], b[:, :, :3])
        ok = ok and good
        notes.append("%s %s" % (name, n))
        if name == "Combined":
            ma, mb, corr = alpha_stats(a, b)
            good = abs(ma - mb) < 0.01 and corr > 0.99
            ok = ok and good
            notes.append("alpha %.4f / %.4f, block correlation %.4f" % (ma, mb, corr))
    return ok, notes


def fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=16, width=200, height=150, strands=400):
    """Long fur on a sphere over a shadow catcher floor, lit by a sun from
    above, the film transparent."""
    scene = setup(samples=samples, width=width, height=height)
    skin, world, tris = skin_sphere(scene)
    n = write_groom(groom, world, tris, strands, length=0.8)
    fur = add_fur(scene, groom, skin)
    fur.bicycles_fur.radius_scale = 6.0
    bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, -1.6))
    floor = bpy.context.active_object
    floor.name = "floor"
    floor.is_shadow_catcher = True
    light = scene.objects["Light"]
    light.data.type = 'SUN'
    light.data.energy = 4.0
    light.data.angle = 0.05
    light.rotation_euler = (0.2, 0.1, 0.0)
    scene.render.film_transparent = True
    scene.render.use_motion_blur = True
    return scene, skin, fur, floor, n


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case in ("vis_cycles", "vis_cycles_pass"):
        # Shadow catcher, holdout, ray visibility, a light the camera sees and
        # Transparent Glass, against stock Cycles in the same Blender: the
        # shadows caught in Combined (approximate) or, with the Shadow Catcher
        # pass, in that pass with Combined leaving the catcher out.
        scene = mask_scene(setup)
        scene.bicycles.film_transparent_glass = True
        with_pass = case == "vis_cycles_pass"
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = with_pass
        names = ["Combined"] + (["Shadow Catcher"] if with_pass else [])
        res, ours, _ = test_passes.exr_render(scene, exr, render, ORDER)
        to_cycles(scene)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render, ORDER)
        if not ours or not theirs:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = compare(ours, theirs, names)
        # The catcher's shadows are there: the floor under the cube is darker
        # (approximate) or the pass below 1 there, against the open floor.
        if with_pass:
            sc = ours["Shadow Catcher"][:, :, :3].mean(2)
            caught = float(sc.min())
            notes.append("Shadow Catcher pass from %.3f to %.3f" % (caught, float(sc.max())))
            ok = ok and caught < 0.6
        else:
            alpha = ours["Combined"][:, :, 3]
            notes.append("alpha from %.3f to %.3f" % (float(alpha.min()), float(alpha.max())))
            ok = ok and float(alpha.min()) < 0.05 and float(alpha.max()) > 0.95
        ok = ok and not res["error"]
        return ok, "; ".join(notes), res

    if case == "vis_film":
        # Film Transparent alone, Transparent Glass and its roughness
        # threshold, against stock Cycles; the world unseen by the camera.
        notes, ok = [], True
        variants = (("opaque", False, False, 0.1, True), ("transparent", True, False, 0.1, True),
                    ("glass", True, True, 0.1, True), ("rough_glass", True, True, 0.0, True),
                    ("world_hidden", False, False, 0.1, False))
        for name, transparent, use_glass, threshold, world_camera in variants:
            scene = test_passes.test_scene(setup)
            scene.bicycles.samples = 32
            # A glass slab in front of the sky, so Transparent Glass shows.
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(-1.0, 1.0, 2.2), rotation=(0.0, 0.0, 0.8),
                                            scale=(1.6, 0.1, 0.6))
            bpy.context.active_object.data.materials.append(glass("glass_" + name, 0.05))
            scene.render.film_transparent = transparent
            scene.bicycles.film_transparent_glass = use_glass
            scene.bicycles.film_transparent_roughness = threshold
            scene.world.bicycles_visibility.camera = world_camera
            path = os.path.join(out, "%s_%s.exr" % (case, name))
            r, ours, _ = test_passes.exr_render(scene, path, render)
            to_cycles(scene, 32)
            ref, theirs, _ = test_passes.exr_render(scene, path.replace(".exr", "_cycles.exr"), render)
            res = r
            if not ours or not theirs:
                return False, "%s: missing image: %s" % (name, r.get("error") or ref.get("error")), res
            good, n = compare(ours, theirs, ["Combined"])
            ok = ok and good and not r["error"]
            notes.append("%s: %s" % (name, ", ".join(n)))
        return ok, "; ".join(notes), res

    if case == "vis_collections":
        # A collection's Holdout and Indirect Only, and a collection instance
        # whose instancer is a shadow catcher and hidden from glossy rays,
        # against stock Cycles.
        scene = test_passes.test_scene(setup)
        scene.bicycles.samples = 64
        scene.render.film_transparent = True
        coll = bpy.data.collections.new("held")
        scene.collection.children.link(coll)
        bpy.ops.mesh.primitive_cone_add(location=(0.4, 1.4, -0.2))
        cone = bpy.context.active_object
        for c in list(cone.users_collection):
            c.objects.unlink(cone)
        coll.objects.link(cone)
        indirect = bpy.data.collections.new("indirect")
        scene.collection.children.link(indirect)
        bpy.ops.mesh.primitive_torus_add(location=(-1.8, -1.0, -0.6))
        torus = bpy.context.active_object
        for c in list(torus.users_collection):
            c.objects.unlink(torus)
        indirect.objects.link(torus)
        vl = scene.view_layers[0]
        vl.layer_collection.children["held"].holdout = True
        vl.layer_collection.children["indirect"].indirect_only = True
        src = bpy.data.collections.new("source")
        bpy.ops.mesh.primitive_ico_sphere_add(radius=0.4, location=(0.0, 0.0, 0.0))
        ico = bpy.context.active_object
        for c in list(ico.users_collection):
            c.objects.unlink(ico)
        src.objects.link(ico)
        inst = bpy.data.objects.new("instancer", None)
        inst.instance_type = 'COLLECTION'
        inst.instance_collection = src
        inst.location = (1.6, 1.2, -0.4)
        inst.is_shadow_catcher = True
        inst.visible_glossy = False
        scene.collection.objects.link(inst)
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        to_cycles(scene)
        ref, theirs, _ = test_passes.exr_render(scene, os.path.join(out, case + "_cycles.exr"), render)
        if not ours or not theirs:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = compare(ours, theirs, ["Combined"])
        return ok and not res["error"], "; ".join(notes), res

    if case == "vis_fur":
        # Fur over a shadow catcher floor: its shadow is caught (alpha under
        # it); the Fur object's own visibility, holdout and shadow catcher:
        # hidden from the camera it still casts its shadow; a holdout cuts it
        # out of the alpha; visible to no ray it is left out (no strands
        # rendered, the image as without fur); a skin no ray sees still holds
        # its fur; a Fur object that is itself a shadow catcher catches the
        # skin's shadow like the floor.
        scene, skin, fur, floor, n = fur_scene(setup, write_groom, skin_sphere, add_fur, groom)
        renders = {}

        def go(name):
            path = os.path.join(out, "%s_%s.exr" % (case, name))
            r, layers, _ = test_passes.exr_render(scene, path, render, ORDER)
            renders[name] = (r, layers)
            return r, layers

        res, base = go("base")
        fur.bicycles_fur.enabled = False
        r_bald, bald = go("bald")
        skin.hide_render = True
        r_none, nothing = go("nothing")
        skin.hide_render = False
        fur.bicycles_fur.enabled = True
        fur.visible_camera = False
        r_unseen, unseen = go("unseen")
        fur.visible_camera = True
        fur.is_holdout = True
        r_hold, hold = go("holdout")
        fur.is_holdout = False
        for prop in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_shadow", "visible_volume_scatter"):
            setattr(fur, prop, False)
        r_gone, gone = go("invisible")
        for prop in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_shadow", "visible_volume_scatter"):
            setattr(fur, prop, True)
        for prop in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_shadow", "visible_volume_scatter"):
            setattr(skin, prop, False)
        r_alone, alone = go("fur_alone")
        for prop in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_shadow", "visible_volume_scatter"):
            setattr(skin, prop, True)
        fur.is_shadow_catcher = True
        r_catch, catch = go("fur_catcher")
        # The fur the only shadow catcher: its objects are made after Cycles
        # first looks for shadow catchers in the scene.
        floor.is_shadow_catcher = False
        r_catch_alone, catch_alone = go("fur_catcher_alone")
        floor.is_shadow_catcher = True
        fur.is_shadow_catcher = False
        layers = [base, bald, nothing, unseen, hold, gone, alone, catch, catch_alone]
        if any(l is None for l in layers):
            missing = [k for k, (r, l) in renders.items() if l is None]
            return False, "missing images: %s (%s)" % (", ".join(missing), res.get("error")), res
        A = {k: l["Combined"][:, :, 3] for k, (r, l) in renders.items()}
        # Pixels of the fur's shadow on the floor: shadow alpha with fur over
        # the floor where neither skin nor fur stands (alpha 0 with neither).
        floor_only = A["nothing"] < 0.02
        shadow_fur = float(A["unseen"][floor_only].sum())
        shadow_bald = float(A["bald"][floor_only].sum())
        # Where the fur alone covers pixels: opaque with fur, see-through bald.
        fur_px = (A["base"] > 0.97) & (A["bald"] < 0.02)
        hold_on_fur = float(A["holdout"][fur_px].mean()) if fur_px.any() else 1.0
        unseen_on_fur = float(A["unseen"][fur_px].mean()) if fur_px.any() else 1.0
        alone_on_fur = float(A["fur_alone"][fur_px].mean()) if fur_px.any() else 0.0
        # The skin hidden from every ray: its pixels clear unless fur covers
        # them; the fur still renders every strand.
        skin_px = (A["bald"] > 0.95) & (A["base"] > 0.95)
        alone_on_skin = float(A["fur_alone"][skin_px].mean()) if skin_px.any() else 1.0
        gone_same = float(np.abs(gone["Combined"] - bald["Combined"]).max())
        catch_on_fur = float(A["fur_catcher"][fur_px].mean()) if fur_px.any() else 1.0
        catch_alone_on_fur = float(A["fur_catcher_alone"][fur_px].mean()) if fur_px.any() else 1.0
        strands = {k: (r.get("fur") or [{}])[0].get("rendered", 0) for k, (r, l) in renders.items()
                   if k not in ("bald", "nothing")}
        errors = [k for k, (r, l) in renders.items() if r.get("error")]
        ok = not errors and fur_px.mean() > 0.003 and \
            shadow_fur > 1.3 * shadow_bald + 1.0 and \
            unseen_on_fur < 0.3 and hold_on_fur < 0.05 and alone_on_fur > 0.95 and alone_on_skin < 0.9 and \
            gone_same < 1e-6 and strands["invisible"] == 0 and \
            all(v == n for k, v in strands.items() if k != "invisible") and \
            catch_on_fur < 0.1 and catch_alone_on_fur < 0.1
        note = ("fur alone covers %.1f%% of pixels; shadow alpha on the open floor %.1f with fur hidden from the camera, "
                "%.1f bald; on fur pixels alpha %.3f hidden from the camera, %.3f as holdout, %.3f with the skin "
                "unseen (skin pixels %.3f), %.3f as shadow catcher, %.3f as the only one; visible to no ray: %d strands, image differs "
                "from bald by %.2g; strands %s%s") % (
            100 * fur_px.mean(), shadow_fur, shadow_bald, unseen_on_fur, hold_on_fur, alone_on_fur, alone_on_skin,
            catch_on_fur, catch_alone_on_fur, strands["invisible"], gone_same, strands,
            ("; errors in " + ", ".join(errors)) if errors else "")
        return ok, note, res

    if case == "vis_fur_pass":
        # The fur's shadow in the Shadow Catcher pass, Combined then without
        # the floor; the same in 48 pixel tiles and a cropped render region.
        scene, skin, fur, floor, n = fur_scene(setup, write_groom, skin_sphere, add_fur, groom)
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = True
        scene.bicycles.use_auto_tile = False
        res, whole, _ = test_passes.exr_render(scene, exr, render, ORDER)
        fur.bicycles_fur.enabled = False
        r_bald, bald, _ = test_passes.exr_render(scene, os.path.join(out, case + "_bald.exr"), render, ORDER)
        # Without the pass the shadows go into Combined (approximate).
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = False
        r_approx, approx, _ = test_passes.exr_render(scene, os.path.join(out, case + "_approx.exr"), render, ORDER)
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = True
        fur.bicycles_fur.enabled = True
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        scene.bicycles.use_auto_tile = True
        scene.bicycles.tile_size = 48
        r_tiles, tiles, _ = test_passes.exr_render(scene, os.path.join(out, case + "_tiles.exr"), render, ORDER)
        scene.bicycles.use_auto_tile = False
        rr = scene.render
        rr.use_border = rr.use_crop_to_border = True
        rr.border_min_x, rr.border_max_x, rr.border_min_y, rr.border_max_y = 0.23, 0.71, 0.11, 0.88
        x0, x1 = (int(np.float32(v) * np.float32(200)) for v in (0.23, 0.71))
        y0, y1 = (int(np.float32(v) * np.float32(150)) for v in (0.11, 0.88))
        r_crop, crop, _ = test_passes.exr_render(scene, os.path.join(out, case + "_crop.exr"), render, ORDER)
        if not whole or not bald or not approx or not tiles or not crop:
            return False, "missing image: %s" % (res.get("error") or r_tiles.get("error") or r_crop.get("error")), res
        sc, sc_bald = whole["Shadow Catcher"].mean(2), bald["Shadow Catcher"].mean(2)
        # The skin's shadow on the floor: in Combined without the pass, not
        # with it.
        shadow = (approx["Combined"][:, :, 3] > 0.05) & (approx["Combined"][:, :, 3] < 0.9) & (sc_bald < 0.9)
        # (95th percentile: the skin's edge pixels hold some skin.)
        floor_alpha = float(np.percentile(bald["Combined"][:, :, 3][shadow], 95)) if shadow.any() else 1.0
        darker = float((sc < sc_bald - 0.05).mean())
        worst = 0.0
        for name in ("Combined", "Shadow Catcher"):
            for part, sl in ((tiles, (slice(None), slice(None))), (crop, (slice(y0, y1), slice(x0, x1)))):
                a, b = whole[name][sl], part[name]
                if a.shape != b.shape:
                    return False, "%s of the wrong size in a part render" % name, res
                worst = max(worst, float(np.abs(a - b).mean() / max(float(np.abs(a).mean()), 1e-3)))
        ok = not res["error"] and not r_tiles["error"] and not r_crop["error"] and darker > 0.005 and \
            shadow.sum() > 20 and floor_alpha < 0.02 and worst < 0.01 and not os.listdir(tmp)
        note = "the fur darkens the Shadow Catcher pass on %.1f%% of pixels; bald, Combined alpha over the " \
               "skin's shadow (%d pixels, caught in Combined without the pass) %.3f at the 95th percentile; tiles and crop " \
               "against the whole render: worst relative difference %.5f, %d files left" % (
                   100 * darker, int(shadow.sum()), floor_alpha, worst, len(os.listdir(tmp)))
        return ok, note, res

    if case == "vis_cancel":
        # Cancelled with a shadow catcher, its pass and fur: keeps what was
        # rendered.
        scene, *_ = fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000, width=320,
                              height=240)
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = True
        scene.bicycles.use_adaptive_sampling = False
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res, ours, _ = test_passes.exr_render(scene, exr, render, ORDER)
        got = sorted(ours) if ours else []
        ok = res.get("cancelled") and not res["error"] and got == ["Combined", "Shadow Catcher"] and \
            res.get("time", 99) < 10
        return ok, "cancelled after %.1f s, passes kept: %s" % (res.get("time", 0.0), ", ".join(got)), res

    if case == "vis_bad":
        # The wrong way: malformed visibility, holdout, shadow catcher and film
        # settings handed to the module give ValueError, never a crash; a good
        # description still renders.
        scene, skin, fur, floor, n = fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=1,
                                               width=16, height=16, strands=20)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        # An array of two values has no truth value: bool() of it raises.
        nobool = np.array([1, 2])
        bad = [("meshes", "visibility", [True] * 5), ("meshes", "visibility", "camera"),
               ("meshes", "visibility", 7), ("meshes", "visibility", [True, True, True, True, True, nobool]),
               ("meshes", "holdout", nobool), ("meshes", "shadow_catcher", nobool),
               ("lights", "visibility", [1, 2]), ("lights", "cast_shadow", nobool),
               ("furs", "visibility", [False] * 7), ("furs", "holdout", nobool),
               ("world", "visibility", None), ("world", "visibility", [True] * 3),
               (None, "film_transparent", nobool), (None, "film_transparent_glass", nobool),
               (None, "film_transparent_roughness", "x"), (None, "passes", [("Shadow Catcher", "shadow_catchers")])]
        outcomes = []
        for where, key, value in bad:
            d = dict(desc)
            if where is None:
                d[key] = value
            elif where == "world":
                d["world"] = dict(desc["world"])
                if value is None:
                    d["world"]["visibility"] = 3
                else:
                    d["world"][key] = value
            else:
                d[where] = [dict(x) for x in desc[where]]
                d[where][0][key] = value
            try:
                r = module.render(d)
                outcomes.append("rendered" if not r["error"] else "error")
            except ValueError:
                outcomes.append("ValueError")
        d = dict(desc)
        d["passes"] = [("Shadow Catcher", "shadow_catcher")]
        r = module.render(d)
        good = not r["error"] and sorted(r["passes"]) == ["Shadow Catcher"] and r["passes"]["Shadow Catcher"][0] == 3
        ok = outcomes == ["ValueError"] * len(bad) and good
        return ok, ", ".join(outcomes) + ("; a good description renders" if good else "; a good one fails"), res

    if case == "vis_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small with a shadow catcher, its pass,
        # a holdout and fur on a large image: a clean error, never a crash.
        scene, skin, fur, floor, n = fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=4,
                                               width=1000, height=750, strands=500)
        scene.view_layers[0].bicycles.use_pass_shadow_catcher = True
        skin.is_holdout = True
        res, ours, _ = test_passes.exr_render(scene, exr, render, ORDER)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res
