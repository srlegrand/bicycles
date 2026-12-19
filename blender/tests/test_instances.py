# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Instanced Fur objects in the Blender addon tests (test_addon.py runs them):
a skin and its Fur object in a collection, rendered through collection
instances, the right way and the wrong way."""

import os

import bpy
import numpy as np

from bicycles import engine, sync


def char_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=200, samples=8, width=240, height=160):
    """The test sphere and its fur moved into a collection 'char' that the view
    layer excludes, so only its instances render."""
    scene = setup(samples=samples, width=width, height=height)
    skin, world, tris = skin_sphere(scene)
    n = write_groom(groom, world, tris, strands)
    fur = add_fur(scene, groom, skin)
    char = bpy.data.collections.new("char")
    scene.collection.children.link(char)
    for ob in (skin, fur):
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        char.objects.link(ob)
    bpy.context.view_layer.layer_collection.children["char"].exclude = True
    cam = scene.objects["Camera"]
    cam.location = (0.0, -11.0, 0.3)
    cam.rotation_euler = (1.5708, 0.0, 0.0)
    return scene, skin, fur, char, n


def instancer(scene, char, name, location, collection=None):
    e = bpy.data.objects.new(name, None)
    e.instance_type = 'COLLECTION'
    e.instance_collection = char
    e.location = location
    (collection or scene.collection).objects.link(e)
    return e


def pixels(path):
    img = bpy.data.images.load(path)
    px = np.empty(len(img.pixels), dtype=np.float32)
    img.pixels.foreach_get(px)
    w, h = img.size
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)[:, :, :3]


def fur_counts(res):
    return [f["rendered"] for f in res.get("fur", [])]


def placements(res):
    """Objects each fur of the module was placed on: instances sharing one
    fur count once each."""
    return [f.get("placements", 0) for f in res.get("fur", [])]


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    groom = os.path.join(out, case + ".balb")
    res = {}
    module, _ = engine.load_module()

    if case == "inst_equal":
        # One instance where the collection's objects are: the same image as
        # the objects rendered directly.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        instancer(scene, char, "one", (0.0, 0.0, 0.0))
        res = render(scene, img)
        bpy.context.view_layer.layer_collection.children["char"].exclude = False
        bpy.data.objects.remove(bpy.data.objects["one"])
        direct_path = os.path.join(out, case + "_direct.png")
        direct = render(scene, direct_path)
        diff = float(np.abs(pixels(img) - pixels(direct_path)).mean()) if res.get("image") and \
            direct.get("image") else 1.0
        res["diff"] = diff
        ok = not res["error"] and not direct["error"] and fur_counts(res) == [n] and \
            fur_counts(direct) == [n] and diff < 0.002
        return ok, "instanced fur %s, direct %s, mean abs difference %.5f" % (
            fur_counts(res), fur_counts(direct), diff), res

    if case == "inst_two":
        # Two instances side by side: fur on both, made once and placed on
        # both skins (one fur in the module, two placements), Cryptomatte and
        # the metadata name the Fur object once.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        instancer(scene, char, "left", (-2.0, 0.0, 0.0))
        instancer(scene, char, "right", (2.0, 0.0, 0.0))
        scene.view_layers[0].use_pass_cryptomatte_object = True
        res = render(scene, img)
        fur.bicycles_fur.enabled = False
        bald_path = os.path.join(out, case + "_bald.png")
        bald = render(scene, bald_path)
        meta = res.get("metadata", {})
        strands = [v for k, v in meta.items() if k.endswith(".fur.fur.strands")]
        halves = [0.0, 0.0]
        if res.get("image") and bald.get("image"):
            d = np.abs(pixels(img) - pixels(bald_path)).mean(axis=2)
            w = d.shape[1]
            halves = [float(d[:, :w // 2].mean()), float(d[:, w // 2:].mean())]
        res["halves"] = halves
        crypto = [v for k, v in meta.items() if k.startswith("cryptomatte/") and k.endswith("/manifest")]
        fur_in_manifest = sum(m.count('"fur"') for m in crypto)
        ok = not res["error"] and fur_counts(res) == [2 * n] and placements(res) == [2] and \
            strands == [str(2 * n)] and min(halves) > 0.0008 and fur_counts(bald) == [] and fur_in_manifest == 1
        return ok, "fur %s placed %s, metadata strands %s, fur changes each half by %.4f and %.4f, Cryptomatte " \
            "Object lists the fur %d time(s)" % (fur_counts(res), placements(res), strands, halves[0], halves[1],
                                                 fur_in_manifest), res

    if case == "inst_motion":
        # The instancer moves during the shutter: its skin and fur blur with
        # it, as the same objects moved directly do.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        e = instancer(scene, char, "moving", (-0.6, 0.0, 0.0))
        e.keyframe_insert("location", frame=1)
        e.location = (0.6, 0.0, 0.0)
        e.keyframe_insert("location", frame=3)
        scene.frame_set(2)
        scene.render.motion_blur_shutter = 1.0
        scene.render.use_motion_blur = False
        sharp_path = os.path.join(out, case + "_sharp.png")
        sharp = render(scene, sharp_path)
        scene.render.use_motion_blur = True
        res = render(scene, img)
        # The same motion on the objects themselves, rendered directly.
        bpy.data.objects.remove(e)
        bpy.context.view_layer.layer_collection.children["char"].exclude = False
        base = skin.location.copy()
        skin.location = (base.x - 0.6, base.y, base.z)
        skin.keyframe_insert("location", frame=1)
        skin.location = (base.x + 0.6, base.y, base.z)
        skin.keyframe_insert("location", frame=3)
        scene.frame_set(2)
        direct_path = os.path.join(out, case + "_direct.png")
        direct = render(scene, direct_path)
        diff = float(np.abs(pixels(img) - pixels(sharp_path)).mean()) if res.get("image") and \
            sharp.get("image") else 0.0
        same = float(np.abs(pixels(img) - pixels(direct_path)).mean()) if res.get("image") and \
            direct.get("image") else 1.0
        res["diff"], res["direct_diff"] = diff, same
        ok = not res["error"] and not sharp["error"] and not direct["error"] and fur_counts(res) == [n] and \
            diff > 0.0005 and same < 0.0005
        return ok, "fur %s, mean abs difference with and without blur %.4f, from the objects moved directly " \
            "%.5f" % (fur_counts(res), diff, same), res

    if case == "inst_nested":
        # A collection instance inside an instanced collection.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        outer = bpy.data.collections.new("outer")
        scene.collection.children.link(outer)
        instancer(scene, char, "inner", (-1.0, 0.0, 0.0), collection=outer)
        bpy.context.view_layer.layer_collection.children["outer"].exclude = True
        instancer(scene, outer, "outer_a", (-1.0, 0.0, 0.0))
        instancer(scene, outer, "outer_b", (3.0, 0.0, 0.0))
        res = render(scene, img)
        ok = not res["error"] and fur_counts(res) == [2 * n] and placements(res) == [2] and res.get("image")
        return ok, "fur %s placed %s" % (fur_counts(res), placements(res)), res

    if case == "inst_hidden":
        # An instancer left out of renders, and one whose instances no ray
        # sees: its fur is left out too. The unseen instance's fur shares the
        # seen one's (the Fur object and its skin set alike), and the shared
        # fur gets no objects at the placement no ray sees.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        instancer(scene, char, "shown", (-2.0, 0.0, 0.0))
        instancer(scene, char, "hidden", (2.0, 0.0, 0.0)).hide_render = True
        res = render(scene, img)
        unseen = instancer(scene, char, "unseen", (2.0, 0.0, 0.0))
        for prop in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                     "visible_shadow", "visible_volume_scatter"):
            setattr(unseen, prop, False)
        unseen_path = os.path.join(out, case + "_unseen.png")
        res2 = render(scene, unseen_path)
        diff = float(np.abs(pixels(img) - pixels(unseen_path)).mean()) if res.get("image") and \
            res2.get("image") else 1.0
        ok = not res["error"] and fur_counts(res) == [n] and not res2["error"] and \
            fur_counts(res2) == [n] and placements(res2) == [1] and diff < 0.002
        return ok, "fur %s; with an instancer no ray sees %s placed %s (image differs by %.4f)" % (
            fur_counts(res), fur_counts(res2), placements(res2), diff), res

    if case == "inst_skin_outside":
        # The Fur object is instanced, its skin is not: no skin to bind each
        # instance to. Renders without fur and warns, as a missing skin does.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        char.objects.unlink(skin)
        scene.collection.objects.link(skin)
        instancer(scene, char, "furonly", (2.0, 0.0, 0.0))
        res = render(scene, img)
        ok = not res["error"] and fur_counts(res) == [0] and has_warning(res, "not instanced with it") and \
            res.get("image")
        return ok, "fur %s, warns: %s" % (fur_counts(res), has_warning(res, "not instanced with it")), res

    if case == "inst_excluded":
        # A Fur object and its skin in a collection the view layer excludes,
        # with no instance: nothing renders, as in Blender's Cycles.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        res = render(scene, img)
        ok = not res["error"] and fur_counts(res) == [] and res.get("image") and \
            not has_warning(res, "no skin mesh")
        return ok, "fur %s" % fur_counts(res), res

    if case == "inst_many":
        # 48 instances: one skin mesh and one fur, made once from one read of
        # the groom and placed 48 times.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=400,
                                               samples=4)
        scene.objects["Camera"].location = (0.0, -60.0, 0.3)
        for i in range(48):
            instancer(scene, char, "grid%d" % i, ((i % 8 - 3.5) * 3.0, 0.0, (i // 8 - 2.5) * 3.0))
        res = render(scene, img)
        ok = not res["error"] and fur_counts(res) == [48 * n] and placements(res) == [48]
        return ok, "%d fur(s) of %s strands placed %s in %.1f s" % (
            len(fur_counts(res)), fur_counts(res), placements(res), res.get("time", 0.0)), res

    if case == "inst_cancel":
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000,
                                               width=320, height=240)
        scene.bicycles.use_adaptive_sampling = False
        for i in range(4):
            instancer(scene, char, "c%d" % i, ((i - 1.5) * 2.5, 0.0, 0.0))
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res = render(scene, img)
        ok = res.get("cancelled") and not res["error"] and res.get("time", 99) < 10
        return ok, "cancelled after %.1f s" % res.get("time", 0.0), res

    if case == "inst_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small for many furred instances on a
        # large image: a clean error, never a crash.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=500,
                                               samples=4, width=1000, height=750)
        for i in range(8):
            instancer(scene, char, "m%d" % i, ((i - 3.5) * 2.5, 0.0, 0.0))
        res = render(scene, img)
        ok = bool(res["error"])
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    if case == "inst_bad":
        # Instanced grooms that cannot be read: a missing file names the Fur
        # object and its instancer; a groom cut short, then one bound to
        # another mesh, stop with the module's clean error.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        instancer(scene, char, "bad", (0.0, 0.0, 0.0))
        fur.bicycles_fur.filepath = os.path.join(out, "no_such_groom.balb")
        missing = render(scene, img)
        _, world, tris = None, None, None
        mesh = skin.data
        mesh.calc_loop_triangles()
        local = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", local)
        local = local.reshape(-1, 3)
        m = np.array(skin.matrix_world)
        world = local @ m[:3, :3].T + m[:3, 3]
        tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", tris)
        short = os.path.join(out, case + "_short.balb")
        write_groom(short, world, tris, 50, truncate=100)
        fur.bicycles_fur.filepath = short
        truncated = render(scene, img)
        other = os.path.join(out, case + "_other.balb")
        keep = len(world) - 10
        tris = tris.reshape(-1, 3)
        write_groom(other, world[:keep], tris[(tris < keep).all(axis=1)], 20)
        fur.bicycles_fur.filepath = other
        wrong = render(scene, img)
        res = {"missing": missing["error"], "truncated": truncated["error"], "wrong": wrong["error"]}
        ok = "instanced by bad" in missing["error"] and "does not exist" in missing["error"] and \
            bool(truncated["error"]) and "not the same mesh" in wrong["error"]
        return ok, " | ".join(e.splitlines()[0] if e else "rendered" for e in res.values()), \
            dict(res, error="")

    if case == "inst_shared_skin_differs":
        # Two Fur objects read one groom file, one per skin; the second skin
        # had a vertex moved after the groom was written. The groom is bound
        # to each skin on its own: the second stops with the binding's error,
        # never takes the first skin's binding.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        bpy.context.view_layer.layer_collection.children["char"].exclude = False
        skin2 = skin.copy()
        skin2.data = skin.data.copy()
        skin2.name = "skin2"
        scene.collection.objects.link(skin2)
        fur2 = add_fur(scene, groom, skin2)
        fur2.name = "fur2"
        res = render(scene, img)
        both = fur_counts(res)
        skin2.data.vertices[5].co.x += 0.5
        moved = render(scene, img)
        ok = not res["error"] and both == [n, n] and "does not match" in moved["error"]
        return ok, "two skins: fur %s; one skin moved: %s" % (both, moved["error"].splitlines()[0]
                                                             if moved["error"] else "rendered"), \
            dict(res, error="")

    if case == "inst_shared_equal":
        # Three instances sharing one skin mesh and one fur, under motion
        # blur with the middle instancer moving, against the same three as
        # objects of their own (each skin its own mesh, each Fur object its
        # own fur): the same image, one fur placed 3 times against 3 furs.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=300)
        scene.render.use_motion_blur = True
        scene.render.motion_blur_shutter = 1.0
        spots = [(-2.6, 0.0, 0.0), (0.0, 0.0, 0.4), (2.6, 0.0, -0.3)]
        inst = [instancer(scene, char, "i%d" % k, p) for k, p in enumerate(spots)]
        inst[1].keyframe_insert("location", frame=1)
        inst[1].location = (0.0, 0.0, 0.9)
        inst[1].keyframe_insert("location", frame=3)
        scene.frame_set(2)
        res = render(scene, img)
        # Before instances could share: real copies, each its own mesh and fur.
        for e in inst:
            bpy.data.objects.remove(e)
        own = bpy.data.collections.new("own")
        scene.collection.children.link(own)
        for k, p in enumerate(spots):
            s2 = skin.copy()
            s2.data = skin.data.copy()
            s2.name = "own_skin%d" % k
            s2.location = (skin.location.x + p[0], skin.location.y + p[1], skin.location.z + p[2])
            f2 = fur.copy()
            f2.name = "own_fur%d" % k
            f2.bicycles_fur.skin = s2
            own.objects.link(s2)
            own.objects.link(f2)
            if k == 1:
                s2.keyframe_insert("location", frame=1)
                s2.location.z += 0.5
                s2.keyframe_insert("location", frame=3)
        scene.frame_set(2)
        direct_path = os.path.join(out, case + "_own.png")
        direct = render(scene, direct_path)
        diff = float(np.abs(pixels(img) - pixels(direct_path)).mean()) if res.get("image") and \
            direct.get("image") else 1.0
        res["diff"] = diff
        ok = not res["error"] and not direct["error"] and fur_counts(res) == [3 * n] and placements(res) == [3] \
            and fur_counts(direct) == [n, n, n] and placements(direct) == [1, 1, 1] and diff < 0.002
        return ok, "shared: fur %s placed %s; own copies: fur %s placed %s; mean abs difference %.5f" % (
            fur_counts(res), placements(res), fur_counts(direct), placements(direct), diff), res

    if case in ("inst_visibility_shared", "inst_visibility_memory_cap", "inst_visibility_own",
                "inst_visibility_own_memory_cap"):
        # Instancers whose Visibility differs (one plain, one hidden from the
        # camera, one a holdout, one no ray sees) share one fur. When the Fur
        # object and its skin have the same Visibility settings
        # (inst_visibility_shared), the fur takes its skin's at each placement.
        # When the Fur object has its own (hidden from glossy rays,
        # inst_visibility_own), they go with its instancer's to FurProcedural
        # for each placement ("instance_masks"); a fifth instancer hidden from
        # glossy rays makes fur and skin alike there, so that placement takes
        # its skin's. The same image as real copies whose skin and Fur object
        # carry those settings themselves, each its own fur. Under a 0.05 GB
        # memory cap (the _memory_cap cases): a clean error.
        capped = case.endswith("_memory_cap")
        own_settings = case.startswith("inst_visibility_own")
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=300)
        scene.render.film_transparent = True
        scene.render.use_motion_blur = True
        scene.render.motion_blur_shutter = 1.0
        spots = [(-2.6, 0.0, 0.0), (0.0, 0.0, 0.9), (2.6, 0.0, 0.0), (0.0, 0.0, -1.2)]
        if own_settings:
            fur.visible_glossy = False
            spots.append((-1.3, 0.0, 1.9))
        no_ray = ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
                  "visible_volume_scatter", "visible_shadow")

        def settings(k, ob):
            if k == 1:
                ob.visible_camera = False
            if k == 2:
                ob.is_holdout = True
            if k == 3:
                for attr in no_ray:
                    setattr(ob, attr, False)
            if k == 4:
                ob.visible_glossy = False

        inst = [instancer(scene, char, "i%d" % k, p) for k, p in enumerate(spots)]
        for k, e in enumerate(inst):
            settings(k, e)
        # The held one moves during the shutter, so each placement keeps its
        # own motion as well as its own settings.
        inst[2].keyframe_insert("location", frame=1)
        inst[2].location = (2.6, 0.0, 0.5)
        inst[2].keyframe_insert("location", frame=3)
        scene.frame_set(2)
        desc, _ = sync.scene_description(_Frames(scene), bpy.context.evaluated_depsgraph_get(), module)
        # Per placement, in the module's order: whether the fur takes its
        # skin's settings there.
        follows = []
        for d in desc["furs"]:
            follows.append(not any(k in d for k in ("visibility", "holdout", "shadow_catcher")))
            follows += [m is None for m in d.get("instance_masks", [])]
        expect_follows = [True] if not own_settings else sorted([False] * 3 + [True] * 2)
        follows_ok = sorted(follows) == expect_follows
        res = render(scene, img)
        if capped:
            ok = bool(res["error"]) and len(desc["furs"]) == 1 and follows_ok
            return ok, "error: %s; furs in the description %d, taking their skin's settings %s" % (
                res["error"][:120], len(desc["furs"]), follows), res
        # Before instancers could differ: real copies, each its own mesh and
        # fur, the settings on the copied objects themselves.
        for e in inst:
            bpy.data.objects.remove(e)
        own = bpy.data.collections.new("own")
        scene.collection.children.link(own)
        for k, p in enumerate(spots):
            s2 = skin.copy()
            s2.data = skin.data.copy()
            s2.name = "own_skin%d" % k
            s2.location = (skin.location.x + p[0], skin.location.y + p[1], skin.location.z + p[2])
            f2 = fur.copy()
            f2.name = "own_fur%d" % k
            f2.bicycles_fur.skin = s2
            own.objects.link(s2)
            own.objects.link(f2)
            for ob in (s2, f2):
                settings(k, ob)
            if k == 2:
                s2.keyframe_insert("location", frame=1)
                s2.location.z += 0.5
                s2.keyframe_insert("location", frame=3)
        scene.frame_set(2)
        direct_path = os.path.join(out, case + "_own.png")
        direct = render(scene, direct_path)
        diff, alpha = 1.0, None
        if res.get("image") and direct.get("image"):
            diff = float(np.abs(pixels(img) - pixels(direct_path)).mean())
            im = bpy.data.images.load(img)
            px = np.empty(len(im.pixels), dtype=np.float32)
            im.pixels.foreach_get(px)
            w, h = im.size
            bpy.data.images.remove(im)
            a = px.reshape(h, w, 4)[:, :, 3]
            alpha = (float(a[:, :w // 3].max()), float(a[:, 2 * w // 3:].max()))
        res["diff"] = diff
        # The fur placed on the placements some ray sees; the one no ray sees
        # gets no objects, as before.
        seen = len(spots) - 1
        ok = not res["error"] and not direct["error"] and len(desc["furs"]) == 1 and follows_ok \
            and fur_counts(res) == [seen * n] and placements(res) == [seen] \
            and sorted(fur_counts(direct)) == [0] + [n] * seen and diff < 0.002 \
            and alpha is not None and alpha[0] > 0.5 and alpha[1] < 0.01
        return ok, ("shared: furs %d taking their skin's settings %s, fur %s placed %s; own copies: fur %s placed %s; "
                    "mean abs difference %.5f, alpha max left %s, right %s") % (
            len(desc["furs"]), follows, fur_counts(res), placements(res), fur_counts(direct), placements(direct),
            diff, alpha and "%.3f" % alpha[0], alpha and "%.3f" % alpha[1]), res

    if case == "inst_bad_desc":
        # The wrong way: malformed "mesh_ref" and fur "instances" handed to the
        # module give ValueError, never a crash; the good description renders.
        scene, skin, fur, char, n = char_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=1,
                                               width=32, height=24)
        instancer(scene, char, "a", (-2.0, 0.0, 0.0))
        instancer(scene, char, "b", (2.0, 0.0, 0.0))
        # A mesh of its own, to hand the fur as an instance that does not
        # share its skin's mesh.
        bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0.0, 4.0, -2.0))
        desc, _ = sync.scene_description(_Frames(scene), bpy.context.evaluated_depsgraph_get(), module)
        good = module.render(desc)
        skin_index = desc["furs"][0]["skin"]
        ref_index = next(i for i, m in enumerate(desc["meshes"]) if "mesh_ref" in m)
        other = [i for i, m in enumerate(desc["meshes"]) if i not in (skin_index, ref_index)]

        def with_mesh(i, **kw):
            d = dict(desc)
            d["meshes"] = [dict(m) for m in desc["meshes"]]
            d["meshes"][i].update(kw)
            return d

        def with_fur(**kw):
            d = dict(desc)
            d["furs"] = [dict(f) for f in desc["furs"]]
            d["furs"][0].update(kw)
            return d

        bad = [with_mesh(ref_index, mesh_ref=ref_index), with_mesh(ref_index, mesh_ref=len(desc["meshes"])),
               with_mesh(ref_index, mesh_ref=-1), with_mesh(ref_index, mesh_ref="0"),
               with_mesh(0, mesh_ref=0),
               with_fur(instances=ref_index), with_fur(instances=["x"]), with_fur(instances=[-1]),
               with_fur(instances=[len(desc["meshes"])]), with_fur(instances=[2 ** 70]),
               with_fur(skin=-1, instances=[ref_index]),
               with_fur(instances=None, instance_masks=[None]), with_fur(instances=[ref_index], instance_masks={}),
               with_fur(instances=[ref_index], instance_masks=[]),
               with_fur(instances=[ref_index], instance_masks=[None, None]),
               with_fur(instances=[ref_index], instance_masks=["x"]),
               with_fur(instances=[ref_index], instance_masks=[{"visibility": [True] * 5}]),
               with_fur(instances=[ref_index], instance_masks=[{"visibility": "camera"}]),
               with_fur(instances=[ref_index], instance_masks=[{"holdout": _NoBool()}]),
               with_fur(instances=None, instance_infos=[None]), with_fur(instances=[ref_index], instance_infos={}),
               with_fur(instances=[ref_index], instance_infos=[]),
               with_fur(instances=[ref_index], instance_infos=[None, None]),
               with_fur(instances=[ref_index], instance_infos=["x"]),
               with_fur(instances=[ref_index], instance_infos=[{"object_color": "red"}]),
               with_fur(instances=[ref_index], instance_infos=[{"object_color": (1, 2)}]),
               with_fur(instances=[ref_index], instance_infos=[{"object_attributes": "tint"}]),
               with_fur(instances=[ref_index], instance_infos=[{"object_attributes": [("t", None)]}]),
               with_fur(instances=[ref_index], instance_infos=[{"object_attributes": [(1, (1, 1, 1, 1))]}])]
        bad.append(with_fur(instances=[other[0]]))
        outcomes = []
        for d in bad:
            try:
                module.render(d)
                outcomes.append("rendered")
            except (ValueError, TypeError, OverflowError):
                outcomes.append("ValueError")
        # Odd but valid: an instance taking its skin's colour and attributes
        # given as None, as an empty dict, or with an empty attribute list.
        odd = []
        for infos in ([None], [{}], [{"object_attributes": []}],
                      [{"object_color": (0.5, 0.5, 0.5), "object_attributes": [("\x01object:t", (1, 0, 0, 1))]}]):
            r = module.render(with_fur(instances=[ref_index], instance_infos=infos))
            odd.append("placed %s" % [f["placements"] for f in r["fur"]] if not r["error"] else r["error"][:80])
        ok = not good["error"] and [f["placements"] for f in good["fur"]] == [2] and \
            outcomes == ["ValueError"] * len(bad) and odd == ["placed [2]"] * 4
        return ok, "good: placed %s; malformed: %s; odd but valid: %s" % (
            [f["placements"] for f in good["fur"]], ", ".join(outcomes), ", ".join(odd)), dict(good, error="")

    return False, "unknown case", res


class _NoBool:
    """A value whose truth cannot be taken."""

    def __bool__(self):
        raise RuntimeError("no truth value")


class _Frames:
    """Stands in for the render engine where sync only sets frames."""

    def __init__(self, scene):
        self.scene = scene

    def frame_set(self, f, sub):
        self.scene.frame_set(f, subframe=sub)
