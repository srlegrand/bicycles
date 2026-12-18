# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Cryptomatte cases of the Blender addon tests (test_addon.py runs them):
Object, Material and Asset passes and their manifests against stock Cycles in
the same Blender, fur as one Cryptomatte object however many chunks it is made
of, Levels, tiles, a render region, a cancel, a tiny memory cap, and malformed
Cryptomatte settings handed to the module."""

import json
import os
import struct

import bpy
import numpy as np

from bicycles import engine, passes, sync
import test_passes

KINDS = (("use_pass_cryptomatte_object", "CryptoObject"),
         ("use_pass_cryptomatte_material", "CryptoMaterial"),
         ("use_pass_cryptomatte_asset", "CryptoAsset"))


def enable(scene, on=True, levels=6):
    vl = scene.view_layers[0]
    for prop, _ in KINDS:
        setattr(vl, prop, on)
    vl.pass_cryptomatte_depth = levels


def hash_to_float(h):
    """A Cryptomatte ID as it sits in the image (uint32_to_float32): the hash's
    bits as a float32, the exponent kept away from 0 and 255."""
    exponent = min(max((h >> 23) & 0xff, 1), 254)
    bits = (h & 0x80000000) | (exponent << 23) | (h & 0x7fffff)
    return np.frombuffer(struct.pack("<I", bits), dtype=np.float32)[0]


def layers_of(images, prefix):
    """The (h, w, 4) RGBA passes of one Cryptomatte type, in order."""
    out = []
    i = 0
    while "%s%02d" % (prefix, i) in images:
        out.append(images["%s%02d" % (prefix, i)])
        i += 1
    return out


def matte(layers, h):
    """Coverage of the ID with hash h at every pixel: the sum of the weights of
    every rank holding that ID."""
    f = hash_to_float(h)
    m = None
    for p in layers:
        for idc, wc in ((0, 1), (2, 3)):
            hit = (p[:, :, idc].view(np.uint32) == np.uint32(f.view(np.uint32))) * p[:, :, wc]
            m = hit if m is None else m + hit
    return m


def manifests(attrs, view_layer="ViewLayer"):
    """{"CryptoObject": {name: hash}, ...} from an EXR header."""
    out = {}
    for _, prefix in KINDS:
        name = "%s.%s" % (view_layer, prefix)
        key = "cryptomatte/%s/" % ("%08x" % passes.murmur3_32(name.encode()))[:7]
        if attrs.get(key + "name") != name:
            continue
        if attrs.get(key + "hash") != "MurmurHash3_32" or attrs.get(key + "conversion") != "uint32_to_float32":
            continue
        try:
            out[prefix] = json.loads(attrs.get(key + "manifest", ""))
        except ValueError:
            out[prefix] = None
    return out


def exr_render(scene, path, render):
    res, images, attrs = test_passes.exr_render(scene, path, render)
    return res, images, attrs


def crypto_scene(setup):
    """The passes test scene with a hierarchy: the sphere under an Empty "rig",
    the cube under the sphere, so Cryptomatte Asset groups them under "rig";
    the floor has no material, the cube keeps the factory "Material" in its
    first slot."""
    scene = test_passes.test_scene(setup)
    rig = bpy.data.objects.new("rig", None)
    scene.collection.objects.link(rig)
    sphere = [o for o in scene.objects if o.type == 'MESH' and o.name.startswith("Sphere")][0]
    cube = scene.objects["Cube"]
    sphere.parent = rig
    cube.parent = sphere
    cube.matrix_parent_inverse = sphere.matrix_world.inverted()
    return scene


def dense_sphere(scene):
    """A sphere skin with 4,514 vertices, for a groom of several chunks (one
    strand per vertex, at least 1,000 strands per chunk)."""
    bpy.ops.mesh.primitive_uv_sphere_add(segments=96, ring_count=48, radius=1.0, location=(0.3, 0.2, 0.1))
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


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "crypto_cycles":
        # Object, Material and Asset against stock Cycles in the same Blender:
        # the same passes, the same manifests for the scene's objects,
        # materials and assets, the same mattes; Combined unchanged.
        scene = crypto_scene(setup)
        _, plain, _ = exr_render(scene, os.path.join(out, case + "_plain.exr"), render)
        enable(scene)
        res, ours, attrs = exr_render(scene, exr, render)
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 64
        scene.cycles.use_denoising = False
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.adaptive_threshold = 0.01
        ref, theirs, their_attrs = exr_render(scene, os.path.join(out, case + "_cycles.exr"), render)
        if not ours or not theirs or not plain:
            return False, "missing image: %s" % (res.get("error") or ref.get("error")), res
        ok, notes = not res["error"], []
        mine, stock = manifests(attrs), manifests(their_attrs)
        expect = {"CryptoObject": [o.name for o in scene.objects if o.type == 'MESH'],
                  "CryptoMaterial": ["Material", "glossy", "default_surface"],
                  "CryptoAsset": ["rig", "Plane"]}
        worst = 1.0
        for prefix, names in expect.items():
            a, b = layers_of(ours, prefix), layers_of(theirs, prefix)
            if len(a) != 3 or len(a) != len(b):
                ok = False
                notes.append("%s: %d passes, stock Cycles %d" % (prefix, len(a), len(b)))
                continue
            m, s = mine.get(prefix) or {}, stock.get(prefix) or {}
            for n in names:
                if n not in m or m.get(n) != s.get(n):
                    ok = False
                    notes.append("%s %s: %s, stock Cycles %s" % (prefix, n, m.get(n), s.get(n)))
                    continue
                ma, mb = matte(a, int(m[n], 16)), matte(b, int(s[n], 16))
                cov_a, cov_b = float(ma.mean()), float(mb.mean())
                # Mattes agree pixel by pixel within the noise of 64 samples.
                agree = float((np.abs(ma - mb) < 0.25).mean())
                worst = min(worst, agree)
                if cov_b <= 0.001 or abs(cov_a - cov_b) > 0.02 * max(cov_b, 0.01) + 0.002 or agree < 0.97:
                    ok = False
                    notes.append("%s %s: coverage %.4f, stock Cycles %.4f, %.1f%% of pixels agree" %
                                 (prefix, n, cov_a, cov_b, 100 * agree))
        same = float(np.abs(ours["Combined"] - plain["Combined"]).mean())
        ok = ok and same < 0.002
        note = "3 types x 3 passes; manifests and mattes of %d names against stock Cycles%s (worst %.1f%% of " \
               "pixels agree); Combined with and without Cryptomatte differs by %.2g" % (
                   sum(len(v) for v in expect.values()), (": " + "; ".join(notes)) if notes else " match",
                   100 * worst, same)
        return ok, note, res

    if case == "crypto_levels":
        # Levels as Blender's Cycles: 1 gives one pass, 16 gives eight, the
        # same as stock Cycles makes.
        counts = []
        for levels in (1, 16):
            scene = setup(samples=4, width=64, height=48)
            enable(scene, levels=levels)
            r, ours, _ = exr_render(scene, os.path.join(out, "%s_%d.exr" % (case, levels)), render)
            scene.render.engine = 'CYCLES'
            scene.cycles.samples = 4
            scene.cycles.use_denoising = False
            _, theirs, _ = exr_render(scene, os.path.join(out, "%s_%d_cycles.exr" % (case, levels)), render)
            for _, prefix in KINDS:
                counts.append((levels, prefix, len(layers_of(ours or {}, prefix)),
                               len(layers_of(theirs or {}, prefix))))
            res = r
        ok = not res["error"] and all(a == b == (levels + 1) // 2 for levels, _, a, b in counts)
        return ok, ", ".join("Levels %d %s %d (stock %d)" % c for c in counts), res

    if case in ("crypto_fur", "crypto_fur_tiles", "crypto_fur_border"):
        # Fur in Cryptomatte: one object under the Fur object's name however
        # many chunks it is made of (3 here), its material under the
        # material's name, its asset the skin's; its matte covers the pixels
        # the Object Index pass gives the fur, with motion blur. Tiles and a
        # cropped render region give the same Cryptomatte passes as the whole
        # render.
        scene = setup(samples=16, width=200, height=150)
        skin, world, tris = dense_sphere(scene)
        n = write_groom(groom, world, tris, 3000)
        fur = add_fur(scene, groom, skin)
        fur.bicycles_fur.chunk = 1000
        mat = bpy.data.materials.new("fur coat")
        mat.use_nodes = True
        fur.bicycles_fur.material = mat
        skin.pass_index, fur.pass_index = 2, 9
        rig = bpy.data.objects.new("rig", None)
        scene.collection.objects.link(rig)
        skin.parent = rig
        scene.view_layers[0].use_pass_object_index = True
        enable(scene)
        scene.render.use_motion_blur = True
        skin.keyframe_insert("location", frame=1)
        skin.location.x += 0.2
        skin.keyframe_insert("location", frame=2)
        scene.frame_set(1)
        if case == "crypto_fur":
            res, ours, attrs = exr_render(scene, exr, render)
            if not ours:
                return False, "no image: %s" % res.get("error"), res
            m = manifests(attrs)
            objs, mats, assets = m.get("CryptoObject", {}), m.get("CryptoMaterial", {}), m.get("CryptoAsset", {})
            chunk_names = [k for k in objs if k.startswith("fur_fur_")]
            ids = ours["Object Index"][:, :, 0]
            fur_px = np.abs(ids - 9) < 0.5
            fm = matte(layers_of(ours, "CryptoObject"), int(objs.get("fur", "0"), 16))
            mm = matte(layers_of(ours, "CryptoMaterial"), int(mats.get("fur coat", "0"), 16))
            am = matte(layers_of(ours, "CryptoAsset"), int(assets.get("rig", "0"), 16))
            inside = float(fm[fur_px].mean()) if fur_px.any() else 0.0
            # Edge pixels mix: the index pass takes one sample, the matte all.
            outside = float(fm[np.abs(ids) < 0.5].mean()) if (np.abs(ids) < 0.5).any() else 1.0
            same_mat = float(np.abs(fm - mm).max())
            # The skin and the fur both belong to the asset "rig".
            sk = matte(layers_of(ours, "CryptoObject"), int(objs.get("skin", "0"), 16))
            asset_gap = float(np.abs(am - np.minimum(fm + sk, 1.0)).mean())
            ok = not res["error"] and res["fur"][0]["rendered"] == n and "fur" in objs and \
                not chunk_names and "fur coat" in mats and "rig" in assets and \
                fur_px.mean() > 0.005 and inside > 0.5 and outside < 0.02 and same_mat < 1e-6 and \
                asset_gap < 0.01
            note = "%d strands in chunks of 1000; manifest objects %s; fur matte %.2f on its index pixels, %.3f off the " \
                   "fur; material matte equals it (%.1g); asset rig covers skin and fur (gap %.4f)" % (
                       res["fur"][0]["rendered"] if res.get("fur") else 0, sorted(objs), inside, outside,
                       same_mat, asset_gap)
            return ok, note, res
        scene.bicycles.use_auto_tile = False
        _, whole, _ = exr_render(scene, os.path.join(out, case + "_whole.exr"), render)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        sl = (slice(None), slice(None))
        if case == "crypto_fur_tiles":
            scene.bicycles.use_auto_tile = True
            scene.bicycles.tile_size = 64
        else:
            r = scene.render
            r.use_border = r.use_crop_to_border = True
            r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y = 0.23, 0.71, 0.31, 0.88
            x0, x1 = (int(np.float32(v) * np.float32(200)) for v in (0.23, 0.71))
            y0, y1 = (int(np.float32(v) * np.float32(150)) for v in (0.31, 0.88))
            sl = (slice(y0, y1), slice(x0, x1))
        res, part, attrs = exr_render(scene, exr, render)
        if not whole or not part:
            return False, "missing image: %s" % res.get("error"), res
        names = [k for k in whole if k.startswith("Crypto")]
        worst, worst_name = 0.0, ""
        for name in names:
            a, b = whole[name][sl], part.get(name)
            if b is None or a.shape != b.shape:
                return False, "%s missing or of the wrong size" % name, res
            d = float(np.abs(a[:, :, 1::2] - b[:, :, 1::2]).mean())
            ids_same = float((a[:, :, 0::2].view(np.uint32) == b[:, :, 0::2].view(np.uint32)).mean())
            d = max(d, 1.0 - ids_same)
            if d > worst:
                worst, worst_name = d, name
        ok = not res["error"] and len(names) == 9 and worst < 0.01 and not os.listdir(tmp) and \
            "fur" in manifests(attrs).get("CryptoObject", {})
        return ok, "%d Cryptomatte passes, worst difference with the whole render %.5f (%s), %d files left" % (
            len(names), worst, worst_name or "none", len(os.listdir(tmp))), res

    if case == "crypto_cancel":
        # Cancelled with Cryptomatte on: keeps what was rendered, every pass.
        scene = setup(samples=100000, width=320, height=240)
        scene.bicycles.use_adaptive_sampling = False
        enable(scene)
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res, ours, attrs = exr_render(scene, exr, render)
        got = sorted(k for k in (ours or {}) if k.startswith("Crypto"))
        ok = res.get("cancelled") and not res["error"] and len(got) == 9 and res.get("time", 99) < 10 and \
            "Cube" in manifests(attrs or {}).get("CryptoObject", {})
        return ok, "cancelled after %.1f s, %d Cryptomatte passes kept" % (res.get("time", 0.0), len(got)), res

    if case == "crypto_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small, Cryptomatte at 16 levels on a
        # large image with fur: a clean error, never a crash.
        scene = setup(samples=4, width=1000, height=750)
        enable(scene, levels=16)
        skin, world, tris = skin_sphere(scene)
        write_groom(groom, world, tris, 500, cvs=8)
        add_fur(scene, groom, skin)
        res, ours, _ = exr_render(scene, exr, render)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    if case == "crypto_bad":
        # Malformed Cryptomatte settings handed to the module: ValueError,
        # never a crash; a good one renders.
        scene = setup(samples=1, width=16, height=16)

        class Fake:
            def frame_set(self, f, sub):
                scene.frame_set(f, subframe=sub)

        desc, _ = sync.scene_description(Fake(), bpy.context.evaluated_depsgraph_get(), module)
        bad = [["object"], {"types": "object"}, {"types": ["nope"]}, {"types": ["object", "object"]},
               {"types": ["object"], "layers": 0}, {"types": ["object"], "layers": 9},
               {"types": ["object"], "layers": "3"}, {"types": [1]}, {"types": [b"object"]},
               ("clash", {"types": ["object"], "layers": 1})]
        outcomes = []
        for b in bad:
            d = dict(desc)
            if isinstance(b, tuple):
                d["passes"] = [("CryptoObject00", "depth")]
                b = b[1]
            d["cryptomatte"] = b
            try:
                module.render(d)
                outcomes.append("rendered")
            except (ValueError, TypeError):
                outcomes.append("ValueError")
        d = dict(desc)
        d["cryptomatte"] = {"types": ["asset", "object"], "layers": 2}
        r = module.render(d)
        good = sorted(r["passes"]) == ["CryptoAsset00", "CryptoAsset01", "CryptoObject00", "CryptoObject01"] and \
            all(r["passes"][k][0] == 4 and len(r["passes"][k][1]) == 16 * 16 * 4 * 4 for k in r["passes"]) and \
            sorted(r["cryptomatte"]) == ["asset", "object"] and "Cube" in json.loads(r["cryptomatte"]["object"])
        d["cryptomatte"] = {"types": []}
        empty = module.render(d)
        good = good and not empty["passes"] and not empty["cryptomatte"]
        ok = outcomes == ["ValueError"] * len(bad) and good
        return ok, ", ".join(outcomes) + ("; good settings render" if good else "; good settings fail"), res

    return False, "unknown case", res
