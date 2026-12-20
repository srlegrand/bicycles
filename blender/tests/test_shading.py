# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Shading cases of the Blender addon tests (test_addon.py runs them): node
trees of materials, worlds and fur, against stock Cycles in the same Blender,
the right way and the wrong way."""

import os

import bpy
import numpy as np

from bicycles import engine, shading


def image_pixels(path):
    img = bpy.data.images.load(path)
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)


def compare(a_path, b_path, blocks=8):
    """Mean of each image, mean absolute difference, and the correlation of
    their block means (blocks x blocks), which noise barely moves."""
    a, b = image_pixels(a_path)[..., :3], image_pixels(b_path)[..., :3]
    h, w = a.shape[:2]
    bh, bw = h // blocks, w // blocks
    ba = a[:bh * blocks, :bw * blocks].reshape(blocks, bh, blocks, bw, 3).mean((1, 3)).reshape(-1)
    bb = b[:bh * blocks, :bw * blocks].reshape(blocks, bh, blocks, bw, 3).mean((1, 3)).reshape(-1)
    corr = float(np.corrcoef(ba, bb)[0, 1]) if ba.std() > 1e-6 and bb.std() > 1e-6 else 1.0
    return {"mean": float(a.mean()), "ref_mean": float(b.mean()), "diff": float(np.abs(a - b).mean()),
            "block_diff": float(np.abs(ba - bb).max()), "corr": corr}


def against_cycles(scene, render, out, case, samples):
    """Renders with Bicycles, then stock Cycles, and compares."""
    img = os.path.join(out, case + ".png")
    res = render(scene, img)
    bicycles_engine = scene.render.engine
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    ref_path = os.path.join(out, case + "_cycles.png")
    ref = render(scene, ref_path)
    scene.render.engine = bicycles_engine
    if res["error"] or ref["error"] or not res.get("image") or not ref.get("image"):
        return res, None
    return res, compare(img, ref_path)


def close_to_cycles(c, mean_tol=0.06, corr_min=0.97):
    return c is not None and abs(c["mean"] - c["ref_mean"]) <= mean_tol * max(c["ref_mean"], 1e-3) and \
        c["corr"] >= corr_min


def note_of(c):
    if c is None:
        return "no comparison"
    return "mean %.4f, stock Cycles %.4f, block correlation %.4f, largest block difference %.4f" % (
        c["mean"], c["ref_mean"], c["corr"], c["block_diff"])


def write_image(path, w, h, fn, float_buffer=False):
    """Writes an image file whose pixel (x, y) is fn(x, y) -> RGBA."""
    img = bpy.data.images.new(os.path.basename(path), w, h, alpha=True, float_buffer=float_buffer)
    px = np.array([fn(x, y) for y in range(h) for x in range(w)], dtype=np.float32).reshape(-1)
    img.pixels.foreach_set(px)
    img.filepath_raw = path
    img.file_format = 'OPEN_EXR' if path.endswith(".exr") else 'PNG'
    img.save()
    bpy.data.images.remove(img)


def checker(c1, c2, n=8):
    def fn(x, y):
        return (c1 if ((x // n) + (y // n)) % 2 == 0 else c2) + (1.0,)
    return fn


def cube_material(scene, name="test", obj=None):
    cube = obj or scene.objects["Cube"]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    cube.data.materials.clear()
    cube.data.materials.append(mat)
    nt = mat.node_tree
    return mat, nt, nt.nodes["Principled BSDF"], nt.nodes["Material Output"]


def image_node(nt, path, colorspace="sRGB"):
    n = nt.nodes.new("ShaderNodeTexImage")
    n.image = bpy.data.images.load(path)
    n.image.colorspace_settings.name = colorspace
    return n


def every_node_graph(module):
    """Every supported Blender node, each enum value of its settings in turn,
    each output linked once: the warnings Cycles gives on the graphs."""
    mat = bpy.data.materials.new("all")
    mat.use_nodes = True
    nt = mat.node_tree
    warnings, graphs = [], 0
    idnames = sorted(shading.NODES) + ["ShaderNodeMix", "ShaderNodeMapRange"]
    base = {p.identifier for p in bpy.types.ShaderNode.bl_rna.properties}
    for idname in idnames:
        variants = [{}]
        probe = nt.nodes.new(idname)
        for p in probe.bl_rna.properties:
            if p.identifier in base:
                continue
            if p.type == 'ENUM' and not p.is_readonly and p.identifier not in {"attribute_type", "target"}:
                variants += [{p.identifier: item.identifier} for item in p.enum_items]
        outputs = [s.identifier for s in probe.outputs if s.enabled]
        nt.nodes.remove(probe)
        for variant in variants:
            for out_id in outputs or [None]:
                for n in list(nt.nodes):
                    nt.nodes.remove(n)
                output = nt.nodes.new("ShaderNodeOutputMaterial")
                node = nt.nodes.new(idname)
                try:
                    for k, v in variant.items():
                        setattr(node, k, v)
                except (TypeError, ValueError):
                    continue
                sock = next((s for s in node.outputs if s.identifier == out_id and s.enabled), None)
                if out_id is not None and sock is None:
                    continue  # this output is off for this variant
                if sock is not None:
                    if sock.type == 'SHADER':
                        nt.links.new(sock, output.inputs["Surface"])
                    else:
                        em = nt.nodes.new("ShaderNodeEmission")
                        nt.links.new(sock, em.inputs["Color"])
                        nt.links.new(em.outputs[0], output.inputs["Surface"])
                w = []
                g = shading.material_graph(mat, w)
                w += module.check_graph(g)
                graphs += 1
                warnings += ["%s %s %s: %s" % (idname, variant, out_id, x) for x in w]
    return graphs, warnings


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    """(ok, note, result) of one shading case."""
    groom = os.path.join(out, case + ".balb")
    module = engine.load_module()[0]
    res = {"error": "", "log": []}
    samples = 32

    if case == "shading_all_nodes":
        setup()
        graphs, warnings = every_node_graph(module)
        for w in warnings[:40]:
            print("WARNING", w)
        return not warnings and graphs > 300, "%d graphs, %d warnings%s" % (
            graphs, len(warnings), (": " + warnings[0]) if warnings else ""), res

    if case == "shading_textures":
        # Image texture on UVs, noise through a colour ramp into roughness,
        # a Mix node and Math: against stock Cycles.
        scene = setup(samples=samples)
        tex = os.path.join(out, case + "_checker.png")
        write_image(tex, 64, 64, checker((0.9, 0.2, 0.1), (0.1, 0.3, 0.9)))
        mat, nt, bsdf, _ = cube_material(scene)
        img_node = image_node(nt, tex)
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = 'RGBA'
        mix.blend_type = 'MULTIPLY'
        mix.inputs["Factor"].default_value = 0.5
        mix.inputs[7].default_value = (1.0, 0.9, 0.6, 1.0)  # B colour
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 3.0
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = (0.2, 0.2, 0.2, 1)
        ramp.color_ramp.elements[1].color = (0.7, 0.7, 0.7, 1)
        math = nt.nodes.new("ShaderNodeMath")
        math.operation = 'MULTIPLY'
        math.inputs[1].default_value = 0.8
        nt.links.new(img_node.outputs["Color"], mix.inputs[6])
        nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], math.inputs[0])
        nt.links.new(math.outputs[0], bsdf.inputs["Roughness"])
        res, c = against_cycles(scene, render, out, case, samples)
        flat = render_without(scene, render, out, case, lambda: nt.links.remove(mix.outputs[2].links[0]))
        ok = not res["error"] and close_to_cycles(c) and flat is not None and \
            abs(flat - c["mean"]) > 0.01 and not any("Warning" in l for l in res["log"])
        return ok, note_of(c) + ("; without the texture %.4f" % flat if flat is not None else ""), res

    if case == "shading_material_slots":
        # A mesh of two material slots, half its faces in each (and a face
        # whose material index is past the slots, which Blender's Cycles
        # gives the last): against stock Cycles. Before 20/12/2026 every face took the
        # first slot's material.
        scene = setup(samples=samples)
        red, _, red_bsdf, _ = cube_material(scene, "red")
        red_bsdf.inputs["Base Color"].default_value = (0.8, 0.1, 0.1, 1.0)
        blue = bpy.data.materials.new("blue")
        blue.use_nodes = True
        blue.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.1, 0.2, 0.9, 1.0)
        cube = scene.objects["Cube"]
        cube.data.materials.append(blue)
        for i, poly in enumerate(cube.data.polygons):
            poly.material_index = (0, 1, 1, 0, 7, 1)[i % 6]
        res, c = against_cycles(scene, render, out, case, samples)
        one = render_without(scene, render, out, case, lambda: [setattr(p, "material_index", 0)
                                                                for p in cube.data.polygons])
        # The faces of the second slot show: the picture with every face in
        # the first slot differs (red and blue are about as bright, so the
        # means barely move).
        apart = compare(os.path.join(out, case + "_without.png"), os.path.join(out, case + ".png")) \
            if one is not None else None
        ok = not res["error"] and close_to_cycles(c, mean_tol=0.03, corr_min=0.99) and apart is not None and \
            apart["diff"] > 0.01
        return ok, note_of(c) + ("; every face in the first slot: mean abs difference %.4f" % apart["diff"]
                                 if apart is not None else ""), res

    if case == "shading_udim":
        scene = setup(samples=samples)
        base = os.path.join(out, case + "_tex")
        write_image(base + ".1001.png", 32, 32, checker((0.9, 0.9, 0.1), (0.1, 0.1, 0.1), 4))
        write_image(base + ".1002.png", 32, 32, checker((0.1, 0.8, 0.9), (0.9, 0.1, 0.6), 4))
        mat, nt, bsdf, _ = cube_material(scene)
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = bpy.data.images.load(base + ".1001.png")
        n.image.source = 'TILED'
        if 1002 not in [t.number for t in n.image.tiles]:
            n.image.tiles.new(tile_number=1002)
        # UVs over two tiles: u from 0 to 2.
        uv = scene.objects["Cube"].data.uv_layers.active.data
        for d in uv:
            d.uv = (d.uv[0] * 2.0, d.uv[1])
        nt.links.new(n.outputs["Color"], bsdf.inputs["Base Color"])
        res, c = against_cycles(scene, render, out, case, samples)
        ok = not res["error"] and close_to_cycles(c) and not any("Warning" in l for l in res["log"])
        return ok, note_of(c) + ", tiles %s" % [t.number for t in n.image.tiles], res

    if case == "shading_normal_map":
        scene = setup(samples=samples)
        tex = os.path.join(out, case + "_normal.png")
        write_image(tex, 64, 64, lambda x, y: (0.5 + 0.35 * np.sin(x * 0.6), 0.5 + 0.35 * np.cos(y * 0.6), 0.85, 1))
        mat, nt, bsdf, _ = cube_material(scene)
        img_node = image_node(nt, tex, "Non-Color")
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.inputs["Strength"].default_value = 1.0
        nt.links.new(img_node.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
        bsdf.inputs["Roughness"].default_value = 0.3
        res, c = against_cycles(scene, render, out, case, samples)
        flat = render_without(scene, render, out, case, lambda: nt.links.remove(nm.outputs[0].links[0]))
        ok = not res["error"] and close_to_cycles(c) and flat is not None and \
            not any("Warning" in l for l in res["log"])
        return ok, note_of(c) + ("; without the normal map %.4f" % flat if flat is not None else ""), res

    if case == "shading_world":
        # An environment texture lights the scene (importance sampled).
        scene = setup(samples=samples)
        env = os.path.join(out, case + "_env.exr")
        write_image(env, 64, 32, lambda x, y: ((2.0, 1.6, 1.0, 1) if 4 < x < 12 and y > 22 else
                                               (0.05, 0.08, 0.2 + 0.01 * y, 1)), float_buffer=True)
        world = scene.world
        world.use_nodes = True
        wt = world.node_tree
        bg = wt.nodes["Background"]
        en = wt.nodes.new("ShaderNodeTexEnvironment")
        en.image = bpy.data.images.load(env)
        wt.links.new(en.outputs["Color"], bg.inputs["Color"])
        bg.inputs["Strength"].default_value = 2.0
        scene.objects["Light"].hide_render = True
        res, c = against_cycles(scene, render, out, case, samples)
        ok = not res["error"] and close_to_cycles(c) and not any("Warning" in l for l in res["log"])
        return ok, note_of(c), res

    if case == "shading_color_attribute":
        scene = setup(samples=samples)
        mesh = scene.objects["Cube"].data
        ca = mesh.color_attributes.new("paint", 'FLOAT_COLOR', 'POINT')
        for i, d in enumerate(ca.data):
            d.color = ((i & 1) * 0.9, (i >> 1 & 1) * 0.9, (i >> 2 & 1) * 0.9, 1.0)
        mat, nt, bsdf, _ = cube_material(scene)
        attr = nt.nodes.new("ShaderNodeAttribute")
        attr.attribute_name = "paint"
        nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
        res, c = against_cycles(scene, render, out, case, samples)
        ok = not res["error"] and close_to_cycles(c) and not any("Warning" in l for l in res["log"])
        return ok, note_of(c), res

    if case == "shading_groups":
        # A group inside a group, a reroute, a muted node, group inputs left
        # unlinked outside: flattened as Blender's Cycles flattens them.
        scene = setup(samples=samples)
        inner = bpy.data.node_groups.new("inner", "ShaderNodeTree")
        inner.interface.new_socket("Tint", in_out='INPUT', socket_type='NodeSocketColor')
        inner.interface.new_socket("Out", in_out='OUTPUT', socket_type='NodeSocketColor')
        gi, go = inner.nodes.new("NodeGroupInput"), inner.nodes.new("NodeGroupOutput")
        inv = inner.nodes.new("ShaderNodeInvert")
        inner.links.new(gi.outputs[0], inv.inputs["Color"])
        inner.links.new(inv.outputs[0], go.inputs[0])
        outer = bpy.data.node_groups.new("outer", "ShaderNodeTree")
        outer.interface.new_socket("Base", in_out='INPUT', socket_type='NodeSocketColor')
        outer.interface.new_socket("Out", in_out='OUTPUT', socket_type='NodeSocketColor')
        ogi, ogo = outer.nodes.new("NodeGroupInput"), outer.nodes.new("NodeGroupOutput")
        gnode = outer.nodes.new("ShaderNodeGroup")
        gnode.node_tree = inner
        reroute = outer.nodes.new("NodeReroute")
        muted = outer.nodes.new("ShaderNodeGamma")
        muted.mute = True
        outer.links.new(ogi.outputs[0], reroute.inputs[0])
        outer.links.new(reroute.outputs[0], muted.inputs["Color"])
        outer.links.new(muted.outputs[0], gnode.inputs[0])
        outer.links.new(gnode.outputs[0], ogo.inputs[0])
        mat, nt, bsdf, _ = cube_material(scene)
        top = nt.nodes.new("ShaderNodeGroup")
        top.node_tree = outer
        top.inputs[0].default_value = (0.2, 0.7, 0.4, 1.0)
        nt.links.new(top.outputs[0], bsdf.inputs["Base Color"])
        res, c = against_cycles(scene, render, out, case, samples)
        ok = not res["error"] and close_to_cycles(c) and not any("Warning" in l for l in res["log"])
        return ok, note_of(c), res

    if case == "shading_fur_material":
        # The fur's material from a node tree: strand_color through an
        # Attribute node gives the same fur as the flat colour path; a
        # Principled Hair BSDF renders.
        scene = setup(samples=16)
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, 400)
        fur = add_fur(scene, groom, skin)
        flat = render(scene, os.path.join(out, case + "_flat.png"))
        mat = bpy.data.materials.new("fur")
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = nt.nodes["Principled BSDF"]
        attr = nt.nodes.new("ShaderNodeAttribute")
        attr.attribute_name = "strand_color"
        nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 1.0
        fur.bicycles_fur.material = mat
        res = render(scene, img)
        c = compare(img, os.path.join(out, case + "_flat.png")) if res.get("image") and flat.get("image") else None
        hair = nt.nodes.new("ShaderNodeBsdfHairPrincipled")
        hair.parametrization = 'COLOR'
        nt.links.new(attr.outputs["Color"], hair.inputs["Color"])
        nt.links.new(hair.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
        hres = render(scene, os.path.join(out, case + "_hair.png"))
        hc = compare(os.path.join(out, case + "_hair.png"), img) if hres.get("image") else None
        ok = not res["error"] and not hres["error"] and c is not None and c["diff"] < 0.01 and \
            hc is not None and hc["diff"] > 0.002 and res.get("fur", [{}])[0].get("rendered") == n
        return ok, "node tree against flat: mean abs difference %s; Principled Hair BSDF against it %s" % (
            "%.5f" % c["diff"] if c else "-", "%.4f" % hc["diff"] if hc else "-"), res

    if case == "shading_curves":
        # RGB, Vector and Float Curves against stock Cycles: colours above 1
        # through an extrapolated RGB curve whose combined curve starts below
        # 0, a Vector curve bending the texture coordinates (extended), and a
        # Float curve shaping roughness.
        scene = setup(samples=samples)
        mat, nt, bsdf, _ = cube_material(scene)
        coord = nt.nodes.new("ShaderNodeTexCoord")
        vc = nt.nodes.new("ShaderNodeVectorCurve")
        vc.mapping.extend = 'HORIZONTAL'
        vc.mapping.curves[0].points[0].location = (-0.5, -0.8)
        vc.mapping.curves[0].points.new(0.3, 0.6)
        vc.mapping.curves[1].points.new(-0.2, 0.4)
        vc.mapping.curves[2].points[1].location = (0.8, 0.2)
        vc.inputs["Fac"].default_value = 0.9
        checker_tex = nt.nodes.new("ShaderNodeTexChecker")
        checker_tex.inputs["Color1"].default_value = (1.6, 0.4, 0.1, 1)
        checker_tex.inputs["Color2"].default_value = (0.05, 0.3, 0.9, 1)
        checker_tex.inputs["Scale"].default_value = 3.0
        rc = nt.nodes.new("ShaderNodeRGBCurve")
        rc.mapping.extend = 'EXTRAPOLATED'
        rc.mapping.curves[3].points[0].location = (-0.1, 0.1)
        rc.mapping.curves[3].points.new(0.5, 0.8)
        rc.mapping.curves[0].points.new(0.4, 0.15)
        rc.mapping.curves[2].points[1].location = (0.7, 1.0)
        fc = nt.nodes.new("ShaderNodeFloatCurve")
        fc.mapping.curves[0].points[0].location = (0.0, 0.9)
        fc.mapping.curves[0].points[1].location = (1.0, 0.05)
        fc.mapping.curves[0].points.new(0.5, 0.7)
        grad = nt.nodes.new("ShaderNodeTexGradient")
        nt.links.new(coord.outputs["Generated"], vc.inputs["Vector"])
        nt.links.new(vc.outputs["Vector"], checker_tex.inputs["Vector"])
        nt.links.new(checker_tex.outputs["Color"], rc.inputs["Color"])
        nt.links.new(rc.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(coord.outputs["Generated"], grad.inputs["Vector"])
        nt.links.new(grad.outputs["Fac"], fc.inputs["Value"])
        nt.links.new(fc.outputs["Value"], bsdf.inputs["Roughness"])
        bsdf.inputs["Metallic"].default_value = 0.5
        res, c = against_cycles(scene, render, out, case, samples)
        flat = render_without(scene, render, out, case, lambda: (nt.links.remove(rc.outputs[0].links[0]),
                                                                  nt.links.remove(fc.outputs[0].links[0])))
        d = compare(img, os.path.join(out, case + "_without.png"))["diff"] if flat is not None else 0.0
        ok = not res["error"] and close_to_cycles(c, 0.03, 0.99) and d > 0.01 and \
            not any("Warning" in l for l in res["log"])
        return ok, note_of(c) + "; without the RGB and Float curves the pixels change by %.4f" % d, res

    if case in ("shading_image_packed", "shading_image_generated"):
        # Images Blender holds in memory, against stock Cycles: packed PNG,
        # EXR and UDIM tiles whose files are gone from disk; generated byte
        # and float images (a UV grid, a colour grid, a half transparent blank
        # image through its alpha). Their files are written for the render
        # into the temporary directory and deleted after it.
        scene = setup(samples=samples)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        mat, nt, bsdf, _ = cube_material(scene)
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = 'RGBA'
        mix.blend_type = 'ADD'
        mix.inputs["Factor"].default_value = 0.5
        if case == "shading_image_packed":
            png = os.path.join(out, case + "_a.png")
            exr = os.path.join(out, case + "_b.exr")
            base = os.path.join(out, case + "_udim")
            write_image(png, 32, 32, checker((0.9, 0.3, 0.1), (0.1, 0.2, 0.8), 4))
            write_image(exr, 32, 32, lambda x, y: (0.02 * x, 0.6, 0.03 * y, 1), float_buffer=True)
            write_image(base + ".1001.png", 16, 16, checker((0.9, 0.9, 0.1), (0.1, 0.1, 0.1), 2))
            write_image(base + ".1002.png", 16, 16, checker((0.1, 0.8, 0.9), (0.9, 0.1, 0.6), 2))
            a = image_node(nt, png)
            b = image_node(nt, exr, "Linear Rec.709")
            u = nt.nodes.new("ShaderNodeTexImage")
            u.image = bpy.data.images.load(base + ".1001.png")
            u.image.source = 'TILED'
            if 1002 not in [t.number for t in u.image.tiles]:
                u.image.tiles.new(tile_number=1002)
            uv = scene.objects["Cube"].data.uv_layers.active.data
            for d in uv:
                d.uv = (d.uv[0] * 2.0, d.uv[1])
            for n in (a, b, u):
                n.image.pack()
            for f in (png, exr, base + ".1001.png", base + ".1002.png"):
                os.remove(f)
            mix2 = nt.nodes.new("ShaderNodeMix")
            mix2.data_type = 'RGBA'
            mix2.inputs["Factor"].default_value = 0.5
            nt.links.new(a.outputs["Color"], mix.inputs[6])
            nt.links.new(b.outputs["Color"], mix.inputs[7])
            nt.links.new(mix.outputs[2], mix2.inputs[6])
            nt.links.new(u.outputs["Color"], mix2.inputs[7])
            nt.links.new(mix2.outputs[2], bsdf.inputs["Base Color"])
            last = mix2
        else:
            grid = bpy.data.images.new("uv grid", 64, 64)
            grid.generated_type = 'UV_GRID'
            colors = bpy.data.images.new("colour grid", 48, 48, float_buffer=True)
            colors.generated_type = 'COLOR_GRID'
            blank = bpy.data.images.new("blank", 8, 8, alpha=True, float_buffer=True)
            blank.generated_color = (0.8, 0.3, 0.1, 0.5)
            # A byte image with straight alpha, through a second Mix.
            dots = bpy.data.images.new("dots", 16, 16, alpha=True)
            dots.generated_color = (0.1, 0.7, 0.3, 0.4)
            a, b, c_node = (nt.nodes.new("ShaderNodeTexImage") for _ in range(3))
            a.image, b.image, c_node.image = grid, colors, blank
            nt.links.new(a.outputs["Color"], mix.inputs[6])
            nt.links.new(b.outputs["Color"], mix.inputs[7])
            nt.links.new(c_node.outputs["Alpha"], mix.inputs["Factor"])
            mix2 = nt.nodes.new("ShaderNodeMix")
            mix2.data_type = 'RGBA'
            mix2.inputs["Factor"].default_value = 0.3
            nt.links.new(mix.outputs[2], mix2.inputs[6])
            nt.links.new(c_node.outputs["Color"], mix2.inputs[7])
            d_node = nt.nodes.new("ShaderNodeTexImage")
            d_node.image = dots
            mix3 = nt.nodes.new("ShaderNodeMix")
            mix3.data_type = 'RGBA'
            mix3.blend_type = 'ADD'
            nt.links.new(d_node.outputs["Alpha"], mix3.inputs["Factor"])
            nt.links.new(mix2.outputs[2], mix3.inputs[6])
            nt.links.new(d_node.outputs["Color"], mix3.inputs[7])
            nt.links.new(mix3.outputs[2], bsdf.inputs["Base Color"])
            last = mix3
        res, c = against_cycles(scene, render, out, case, samples)
        left = os.listdir(tmp)
        flat = render_without(scene, render, out, case, lambda: nt.links.remove(last.outputs[2].links[0]))
        d = compare(img, os.path.join(out, case + "_without.png"))["diff"] if flat is not None else 0.0
        ok = not res["error"] and close_to_cycles(c, 0.03, 0.99) and d > 0.01 and \
            not any("Warning" in l for l in res["log"]) and not left
        return ok, note_of(c) + "; without the images the pixels change by %.4f" % d + \
            "; %d files left in the temporary directory" % len(left), res

    # The wrong way.
    if case in ("shading_image_packed_corrupt", "shading_image_temp_missing", "shading_image_temp_cancel"):
        # A packed image whose data is not an image, a temporary directory that
        # does not exist (render, warn, missing image), and a cancelled render
        # that leaves no image file behind.
        scene = setup(samples=8)
        mat, nt, bsdf, _ = cube_material(scene)
        tex = os.path.join(out, case + "_tex.png")
        write_image(tex, 16, 16, checker((0.9, 0.9, 0.9), (0.1, 0.1, 0.1), 2))
        if case == "shading_image_packed_corrupt":
            with open(tex, "r+b") as f:
                f.truncate(40)
        n = image_node(nt, tex)
        n.image.pack()
        os.remove(tex)
        gen = nt.nodes.new("ShaderNodeTexImage")
        gen.image = bpy.data.images.new("generated", 32, 32, float_buffer=True)
        gen.image.generated_type = 'COLOR_GRID'
        nt.links.new(n.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(gen.outputs["Color"], bsdf.inputs["Emission Color"])
        bsdf.inputs["Emission Strength"].default_value = 0.3
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        if case == "shading_image_temp_missing":
            engine.TEST_TEMP_DIR = os.path.join(out, "no", "such", "dir")
        if case == "shading_image_temp_cancel":
            scene.bicycles.samples = 100000
            scene.bicycles.use_adaptive_sampling = False
            engine.TEST_CANCEL_AFTER = 2.0
            engine.TEST_HEADLESS = False
        res = render(scene, img)
        left = os.listdir(tmp)
        if case == "shading_image_temp_cancel":
            ok = res.get("cancelled") and not res["error"] and not left and res.get("time", 99) < 10
            return ok, "cancelled after %.1f s, %d files left" % (res.get("time", 0.0), len(left)), res
        if case == "shading_image_temp_missing":
            warned = has_warning(res, "could not be written")
        else:
            warned = any("Failed to load" in l or "missing image" in l for l in res["log"])
        ok = not res["error"] and res.get("image") is not None and warned and not left
        return ok, "rendered (mean %.4f), warned: %s, %d files left" % (res.get("mean") or 0, warned, len(left)), \
            res

    if case == "shading_generated_no_ram":
        # A generated image whose pixels would not fit in the RAM left (as
        # reported by the system, made small here): left out with a warning
        # before its pixels are copied, and the render goes on.
        scene = setup(samples=8)
        mat, nt, bsdf, _ = cube_material(scene)
        gen = nt.nodes.new("ShaderNodeTexImage")
        gen.image = bpy.data.images.new("big", 512, 512, float_buffer=True)
        gen.image.generated_type = 'COLOR_GRID'
        nt.links.new(gen.outputs["Color"], bsdf.inputs["Base Color"])
        shading._available_bytes = lambda: 1 << 20
        res = render(scene, img)
        warned = has_warning(res, "more than half the")
        ok = not res["error"] and res.get("image") is not None and warned
        return ok, "rendered (mean %.4f), warned: %s" % (res.get("mean") or 0, warned), res

    if case == "shading_generated_memory_cap":
        # A large generated float image under a far too small memory cap: a
        # clean error, and its file deleted.
        scene = setup(samples=8)
        tmp = os.path.join(out, case + "_tmp")
        os.makedirs(tmp, exist_ok=True)
        engine.TEST_TEMP_DIR = tmp
        mat, nt, bsdf, _ = cube_material(scene)
        gen = nt.nodes.new("ShaderNodeTexImage")
        gen.image = bpy.data.images.new("big", 2048, 2048, float_buffer=True)
        gen.image.generated_type = 'COLOR_GRID'
        nt.links.new(gen.outputs["Color"], bsdf.inputs["Base Color"])
        res = render(scene, img)
        left = os.listdir(tmp)
        ok = bool(res["error"]) and not res.get("image") and not left
        return ok, (res["error"].splitlines()[0] if res["error"] else "rendered") + \
            ", %d files left" % len(left), res

    if case in ("shading_image_missing", "shading_image_corrupt"):
        scene = setup(samples=8)
        mat, nt, bsdf, _ = cube_material(scene)
        tex = os.path.join(out, case + "_tex.png")
        write_image(tex, 16, 16, checker((0.9, 0.9, 0.9), (0.1, 0.1, 0.1), 2))
        n = image_node(nt, tex)
        if case == "shading_image_corrupt":
            with open(tex, "r+b") as f:
                f.truncate(40)
            n.image.reload()
        else:
            os.remove(tex)
        nt.links.new(n.outputs["Color"], bsdf.inputs["Base Color"])
        res = render(scene, img)
        warned = has_warning(res, "missing image") or has_warning(res, "not found") or \
            any("Failed to load" in l for l in res["log"])
        ok = not res["error"] and res.get("image") is not None and warned
        return ok, "rendered (mean %.4f), warned: %s" % (res.get("mean") or 0, warned), res

    if case == "shading_unsupported":
        # A node Bicycles does not render, a material without an output, an
        # invalid link, an empty group: left out with warnings, never an error.
        scene = setup(samples=8)
        mat, nt, bsdf, output = cube_material(scene)
        ies = nt.nodes.new("ShaderNodeTexIES")
        tex = nt.nodes.new("ShaderNodeTexChecker")
        nt.links.new(tex.outputs["Fac"], ies.inputs["Strength"])
        nt.links.new(ies.outputs["Fac"], bsdf.inputs["Base Color"])
        # A shader into a colour input: Blender marks the link invalid.
        em = nt.nodes.new("ShaderNodeEmission")
        nt.links.new(em.outputs[0], bsdf.inputs["Emission Color"])
        empty = nt.nodes.new("ShaderNodeGroup")
        nt.links.new(empty.outputs[0] if len(empty.outputs) else tex.outputs["Fac"], bsdf.inputs["Roughness"])
        bpy.ops.mesh.primitive_plane_add(location=(0, 0, -1.2), size=6)
        plane = bpy.context.active_object
        bare = bpy.data.materials.new("no output")
        bare.use_nodes = True
        bare.node_tree.nodes.remove(bare.node_tree.nodes["Material Output"])
        plane.data.materials.append(bare)
        res = render(scene, img)
        ok = not res["error"] and res.get("image") is not None and has_warning(res, "not supported") and \
            has_warning(res, "no active output")
        return ok, "rendered (mean %.4f), %d warnings" % (res.get("mean") or 0, len(res["log"])), res

    if case == "shading_bad_graph":
        # The module refuses a malformed graph with a ValueError, never a crash.
        setup()
        bad = [{"nodes": "x"}, {"nodes": [{"type": "math", "params": {"math_type": 3}}]},
               {"nodes": [{"type": "math", "inputs": [("Value", "Value", "text")]}]},
               {"nodes": [{"type": "nope"}], "links": [(0, "x", 5, "y")]},
               {"nodes": [{"type": "rgb_ramp", "params": {"ramp": np.zeros(5, dtype=np.float32)}}]},
               {"nodes": [{"type": "output"}]},
               {"nodes": [{"type": "emission"}], "outputs": [(0, "Emission", "Nowhere")]},
               {"nodes": [{"type": "image_texture", "params": {"tiles": np.array([1001, -5], dtype=np.int32),
                                                               "filename": ""}}]}]
        outcomes = []
        for g in bad:
            try:
                outcomes.append("warnings %d" % len(module.check_graph(g)))
            except ValueError as e:
                outcomes.append("ValueError")
        expected = ["ValueError", "warnings 1", "warnings 1", "ValueError", "warnings 1", "warnings 1",
                    "ValueError", "warnings 0"]
        return outcomes == expected, ", ".join(outcomes), res

    if case == "shading_memory_cap":
        # Run with BICYCLES_MEMORY_CAP_GB far too small: a clean error.
        scene = setup(samples=8)
        tex = os.path.join(out, case + "_tex.png")
        write_image(tex, 256, 256, checker((0.9, 0.2, 0.1), (0.1, 0.3, 0.9)))
        skin, world, tris = skin_sphere(scene)
        mat, nt, bsdf, _ = cube_material(scene, obj=skin)
        nt.links.new(image_node(nt, tex).outputs["Color"], bsdf.inputs["Base Color"])
        write_groom(groom, world, tris, 500, cvs=8)
        add_fur(scene, groom, skin)
        res = render(scene, img)
        ok = bool(res["error"]) and not res.get("image")
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res


def render_without(scene, render, out, case, change):
    """Mean of a render after `change`, to show the tested node matters."""
    change()
    r = render(scene, os.path.join(out, case + "_without.png"))
    return r.get("mean") if not r["error"] else None
