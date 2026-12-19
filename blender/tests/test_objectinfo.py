# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Object Info (Color, Alpha, Random), Attribute nodes of type Object,
Instancer and View Layer, and Texture Coordinate's From Instancer, on meshes
and fur, in the Blender addon tests (test_addon.py runs them): against stock
Cycles in the same Blender, object by object; the fur taking its skin's at each
placement unless the Fur object has its own; instances sharing one fur, each
in its own colours; and the wrong way: attributes of kinds Blender reads as
nothing, malformed descriptions handed to the module, a cancel and a tiny
memory cap."""

import math
import os

import bpy
import numpy as np

from bicycles import engine, sync
import test_passes
import test_settings

# Grid of the object cases: orthographic camera looking down at z = 0.
ORTHO = 12.0
WIDTH, HEIGHT = 240, 160


def emission_material(name, colour, strength=None):
    """A material emitting what `colour(nodes, links)` returns (an output
    socket), with `strength(nodes, links)` as its strength when given."""
    def build(nodes, links, out):
        e = nodes.new("ShaderNodeEmission")
        links.new(colour(nodes, links), e.inputs["Color"])
        if strength is not None:
            links.new(strength(nodes, links), e.inputs["Strength"])
        links.new(e.outputs[0], out.inputs["Surface"])
    return test_settings.node_material(name, build)


def attribute(nodes, kind, name, output="Color"):
    a = nodes.new("ShaderNodeAttribute")
    a.attribute_type = kind
    a.attribute_name = name
    return a.outputs[output]


def add(nodes, links, a, b):
    m = nodes.new("ShaderNodeMix")
    m.data_type = 'RGBA'
    m.blend_type = 'ADD'
    m.inputs["Factor"].default_value = 1.0
    links.new(a, m.inputs[6])
    links.new(b, m.inputs[7])
    return m.outputs[2]


def tile(scene, name, location, material, size=1.6):
    bpy.ops.mesh.primitive_plane_add(size=size, location=location)
    ob = bpy.context.active_object
    ob.name = name
    ob.data.name = name + "_mesh"
    ob.data.materials.append(material)
    return ob


def grid_scene(setup):
    """An empty scene seen from above by an orthographic camera, black
    world, no lights: emission only, so every pixel is the shader's value."""
    scene = setup(samples=16, width=WIDTH, height=HEIGHT)
    for ob in list(scene.objects):
        if ob.type != 'CAMERA':
            bpy.data.objects.remove(ob)
    cam = scene.objects["Camera"]
    cam.location = (0.0, 0.0, 10.0)
    cam.rotation_euler = (0.0, 0.0, 0.0)
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = ORTHO
    scene.world.color = (0.0, 0.0, 0.0)
    scene.world.use_nodes = False
    scene.view_settings.view_transform = 'Standard'
    return scene


def pixel_of(x, y):
    """Pixel (row, column) from the top of the image at world (x, y)."""
    scale = WIDTH / ORTHO
    return int(round(HEIGHT / 2 - y * scale)), int(round(WIDTH / 2 + x * scale))


def block(img, x, y, r=3):
    """Mean colour around world (x, y) of an image read with its rows bottom to
    top, as Blender's and test_passes.read_exr's."""
    img = img[::-1]
    row, col = pixel_of(x, y)
    return img[row - r:row + r + 1, col - r:col + r + 1, :3].reshape(-1, 3).mean(0)


def object_grid(scene):
    """The object cases, each a tile at its place: name -> (x, y)."""
    places = {}

    def put(name, x, y, material, setup_ob=None):
        ob = tile(scene, name, (x, y, 0.0), material)
        if setup_ob:
            setup_ob(ob)
        places[name] = (x, y)
        return ob

    info_colour = emission_material("info_colour", lambda n, l: n.new("ShaderNodeObjectInfo").outputs["Color"])

    def random_alpha(n, l):
        oi = n.new("ShaderNodeObjectInfo")
        c = n.new("ShaderNodeCombineColor")
        l.new(oi.outputs["Random"], c.inputs[0])
        l.new(oi.outputs["Alpha"], c.inputs[1])
        c.inputs[2].default_value = 0.2
        return c.outputs[0]
    info_random = emission_material("info_random", random_alpha)
    obj_tint = emission_material("obj_tint", lambda n, l: attribute(n, 'OBJECT', "tint"),
                                 lambda n, l: attribute(n, 'OBJECT', "tint", "Alpha"))
    rna = emission_material("rna", lambda n, l: attribute(n, 'OBJECT', "scale"),
                            lambda n, l: attribute(n, 'OBJECT', "level", "Fac"))
    rna_data = emission_material("rna_data", lambda n, l: add(n, l, attribute(n, 'OBJECT', "location"),
                                                              attribute(n, 'OBJECT', "size_like")))
    layer = emission_material("layer", lambda n, l: add(n, l, attribute(n, 'VIEW_LAYER', "ltint"),
                                                        attribute(n, 'VIEW_LAYER', "wtint", "Fac")),
                              lambda n, l: attribute(n, 'VIEW_LAYER', "ltint", "Alpha"))
    layer_vl = emission_material("layer_vl", lambda n, l: add(n, l, attribute(n, 'VIEW_LAYER', "vtint", "Vector"),
                                                              attribute(n, 'VIEW_LAYER', "missing")),
                                 lambda n, l: attribute(n, 'VIEW_LAYER', "vtint", "Alpha"))

    def nothing(n, l):
        c = attribute(n, 'OBJECT', "nothing")
        for name in ("name", "matrix_world", "text", "flags", "five", "data", "", "[\"x", "tint.x.y"):
            c = add(n, l, c, attribute(n, 'OBJECT', name))
        return add(n, l, c, n.new("ShaderNodeObjectInfo").outputs["Color"])
    nothing_mat = emission_material("nothing", nothing)

    def colour_ob(ob):
        ob.color = (0.9, 0.3, 0.1, 0.4)
    put("colour", -4.5, 2.5, info_colour, colour_ob)
    put("colour_default", -2.5, 2.5, info_colour)
    put("random_a", -0.5, 2.5, info_random, colour_ob)
    put("random_b", 1.5, 2.5, info_random)

    def tint_ob(ob):
        ob["tint"] = (0.1, 0.8, 0.3, 0.7)
    put("tint_object", 3.5, 2.5, obj_tint, tint_ob)

    def tint_data(ob):
        ob.data["tint"] = [0.6, 0.2]  # 2 numbers: blue 0, alpha 1
    put("tint_data", -4.5, 0.5, obj_tint, tint_data)

    def tint_int(ob):
        ob["tint"] = 2  # an integer: (2, 2, 2, 1)
        ob.scale = (0.3, 0.5, 0.7)
    put("tint_int", -2.5, 0.5, obj_tint, tint_int)

    def rna_ob(ob):
        ob.scale = (0.9, 0.5, 0.2)
        ob["level"] = True
    put("rna", -0.5, 0.5, rna, rna_ob)

    def rna_data_ob(ob):
        ob.data["size_like"] = [1, 0, 2]  # integers
    put("rna_data", 1.5, 0.5, rna_data, rna_data_ob)

    def nothing_ob(ob):
        ob["text"] = "red"
        ob["flags"] = [True, False, True]
        ob["five"] = [0.1, 0.2, 0.3, 0.4, 0.5]
        ob.color = (0.2, 0.2, 0.6, 1.0)
    put("nothing", 3.5, 0.5, nothing_mat, nothing_ob)
    put("layer", -4.5, -1.5, layer)
    put("layer_vl", -2.5, -1.5, layer_vl)
    scene["ltint"] = (0.2, 0.4, 0.9, 0.5)
    scene.world["wtint"] = 0.3
    scene.view_layers[0]["vtint"] = (0.7, 0.1, 0.5)
    scene["vtint"] = (0.0, 1.0, 0.0)  # the view layer's comes first
    return places


def instanced_grid(scene, exclude=True):
    """Two collection instances of a tile reading an Instancer attribute, Object
    Info Random and Color and the generated coordinates from the instancer."""
    def inst(n, l):
        oi = n.new("ShaderNodeObjectInfo")
        tc = n.new("ShaderNodeTexCoord")
        tc.from_instancer = True
        c = n.new("ShaderNodeCombineColor")
        l.new(oi.outputs["Random"], c.inputs[0])
        sep = n.new("ShaderNodeSeparateXYZ")
        l.new(tc.outputs["Generated"], sep.inputs[0])
        l.new(sep.outputs[0], c.inputs[2])
        return add(n, l, add(n, l, c.outputs[0], attribute(n, 'INSTANCER', "itint")), oi.outputs["Color"])
    mat = emission_material("inst", inst)
    coll = bpy.data.collections.new("tiles")
    scene.collection.children.link(coll)
    ob = tile(scene, "inst_tile", (0.0, 0.0, 0.0), mat, size=1.4)
    for c in list(ob.users_collection):
        c.objects.unlink(ob)
    coll.objects.link(ob)
    ob["itint"] = (0.0, 0.5, 0.0)  # the instancer's comes first
    # An instance's Object Info Color is its instancer's, not the object's.
    ob.color = (0.0, 0.0, 0.4, 1.0)
    # Excluded, only the instances render; shown, the tile renders at the
    # origin as well (Python then gives an instance's objects their own colour,
    # not their instancer's, as it does with the collection excluded).
    bpy.context.view_layer.layer_collection.children["tiles"].exclude = exclude
    places = {} if exclude else {"inst_tile": (0.0, 0.0)}
    for name, x, tint, colour in (("inst_a", 0.5, (0.5, 0.0, 0.0), (0.3, 0.1, 0.0, 1.0)),
                                  ("inst_b", 2.5, None, (0.0, 0.2, 0.1, 1.0))):
        e = bpy.data.objects.new(name, None)
        e.instance_type = 'COLLECTION'
        e.instance_collection = coll
        e.location = (x, -1.5, 0.0)
        if tint is not None:
            e["itint"] = tint
        e.color = colour
        scene.collection.objects.link(e)
        places[name] = (x, -1.5)
    return places


def per_object(ours, theirs, places):
    """Mean colour at the centre of each tile in both renders."""
    rows = {}
    for name, (x, y) in places.items():
        rows[name] = (block(ours, x, y), block(theirs, x, y))
    return rows


def fur_tint_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=400):
    """Fur shaded by Object Info Color times an Object attribute `tint`, on a
    skin no camera ray sees (the Fur object's own Visibility keeps the fur
    seen): the image is the fur alone on black."""
    scene = setup(samples=8, width=200, height=150)
    skin, world, tris = skin_sphere(scene)
    n = write_groom(groom, world, tris, strands, length=0.8)
    fur = add_fur(scene, groom, skin)
    fur.bicycles_fur.radius_scale = 8.0

    def colour(nodes, links):
        oi = nodes.new("ShaderNodeObjectInfo")
        m = nodes.new("ShaderNodeMix")
        m.data_type = 'RGBA'
        m.blend_type = 'MULTIPLY'
        m.inputs["Factor"].default_value = 1.0
        links.new(oi.outputs["Color"], m.inputs[6])
        links.new(attribute(nodes, 'OBJECT', "tint"), m.inputs[7])
        return m.outputs[2]
    fur.bicycles_fur.material = emission_material("fur_tint", colour)
    skin.visible_camera = False
    for ob in list(scene.objects):
        if ob.type == 'LIGHT':
            bpy.data.objects.remove(ob)
    scene.world.color = (0.0, 0.0, 0.0)
    # Linear values in the PNG, so the fur's hue reads as rendered.
    scene.view_settings.view_transform = 'Raw'
    scene.render.dither_intensity = 0.0
    return scene, skin, fur, n


def fur_colour(img):
    """Mean colour of the pixels the fur covers (not black), and how many."""
    px = img[:, :, :3].reshape(-1, 3)
    lit = px.max(1) > 0.1
    if not lit.any():
        return np.zeros(3), 0
    return px[lit].mean(0), int(lit.sum())


def unit(c):
    c = np.asarray(c, dtype=np.float64)
    return c / max(float(c.sum()), 1e-9)


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    module, _ = engine.load_module()
    groom = os.path.join(out, case + ".balb")
    res = {}

    if case == "info_cycles_instances_shown":
        # Two collection instances of a tile whose collection is shown as
        # well: the tile in its own colour, each instance in its instancer's,
        # Object Info Random, Instancer attributes and From Instancer
        # coordinates against stock Cycles in the same Blender.
        scene = grid_scene(setup)
        places = instanced_grid(scene, exclude=False)
        ok, notes, res, ours, _, _ = test_settings.both(scene, out, case, render, samples=16)
        theirs_path = os.path.join(out, case + "_cycles.exr")
        theirs = test_passes.read_exr(theirs_path)[0] if os.path.isfile(theirs_path) else None
        if not ours or not theirs:
            return False, "; ".join(notes), res
        rows = per_object(ours["Combined"], theirs["Combined"], places)
        worst = max(float(np.abs(a - b).max()) for a, b in rows.values())
        res["tiles"] = {k: np.round(a, 4).tolist() for k, (a, _) in rows.items()}
        ok = not res["error"] and worst <= 0.01 and len(rows) == 3
        return ok, "%d tiles, worst difference %.4f from stock Cycles: %s" % (
            len(rows), worst, ", ".join("%s %s against %s" % (k, np.round(a, 3).tolist(), np.round(b, 3).tolist())
                                       for k, (a, b) in rows.items())), res

    if case == "info_cycles":
        # Object Info Color, Alpha and Random, Object attributes (custom
        # properties of the object and of its data, RNA paths, integers,
        # booleans, 2 numbers), View Layer attributes (from the scene, the
        # world and the view layer), Instancer attributes and From Instancer
        # coordinates, and attributes Blender reads as nothing (none, text,
        # a matrix, a boolean array, 5 numbers, a pointer, no name, a broken
        # path): each tile against stock Cycles in the same Blender.
        scene = grid_scene(setup)
        places = object_grid(scene)
        places.update(instanced_grid(scene))
        ok, notes, res, ours, _, _ = test_settings.both(scene, out, case, render, samples=16)
        theirs_path = os.path.join(out, case + "_cycles.exr")
        theirs = test_passes.read_exr(theirs_path)[0] if os.path.isfile(theirs_path) else None
        if not ours or not theirs:
            return False, "; ".join(notes), res
        rows = per_object(ours["Combined"], theirs["Combined"], places)
        worst = max(float(np.abs(a - b).max()) for a, b in rows.values())
        bad = ["%s %s against %s" % (k, np.round(a, 3).tolist(), np.round(b, 3).tolist())
               for k, (a, b) in rows.items() if float(np.abs(a - b).max()) > 0.01]
        # The tiles must not all be alike: each case gives its own colour.
        distinct = len({tuple(np.round(a, 2)) for a, _ in rows.values()})
        res["tiles"] = {k: np.round(a, 4).tolist() for k, (a, _) in rows.items()}
        ok = not res["error"] and not bad and distinct >= len(rows) - 2 and \
            not has_warning(res, "Attribute node")
        return ok, "%d tiles, worst difference %.4f from stock Cycles, %d distinct colours%s" % (
            len(rows), worst, distinct, ("; differ: " + ", ".join(bad)) if bad else ""), res

    if case == "info_fur":
        # Fur takes its skin's Object Info Color and Object attribute while the
        # Fur object has none of its own; with its own colour or `tint` it
        # takes those instead.
        scene, skin, fur, n = fur_tint_scene(setup, write_groom, skin_sphere, add_fur, groom)
        renders = {}
        skin.color = (1.0, 0.2, 0.2, 1.0)
        skin["tint"] = (1.0, 1.0, 0.25)
        renders["skin"] = render(scene, os.path.join(out, case + "_skin.png"))
        fur.color = (0.2, 0.2, 1.0, 1.0)
        renders["own_colour"] = render(scene, os.path.join(out, case + "_own_colour.png"))
        fur["tint"] = (0.25, 1.0, 1.0)
        renders["own_tint"] = render(scene, os.path.join(out, case + "_own_tint.png"))
        fur.color = (1.0, 0.2, 0.2, 1.0)  # the same as the skin's: taken from the skin
        del fur["tint"]
        renders["same"] = render(scene, img)
        expect = {"skin": (1.0, 0.2, 0.05), "own_colour": (0.2, 0.2, 0.25), "own_tint": (0.05, 0.2, 1.0),
                  "same": (1.0, 0.2, 0.05)}
        notes, ok = [], True
        for k, r in renders.items():
            if r.get("error") or not r.get("image"):
                ok = False
                notes.append("%s: %s" % (k, r.get("error") or "no image"))
                continue
            from test_instances import pixels
            c, count = fur_colour(pixels(r["image"]) if os.path.isfile(r["image"]) else np.zeros((1, 1, 3)))
            good = count > 200 and float(np.abs(unit(c) - unit(expect[k])).max()) < 0.03
            ok = ok and good
            notes.append("%s %s over %d px (expected the hue of %s)" % (k, np.round(unit(c), 3).tolist(), count,
                                                                         list(expect[k])))
        res = renders["same"]
        return ok, "; ".join(notes), res

    if case == "info_fur_instances":
        # Two collection instances of a furred skin, their instancers tinted
        # through an Instancer attribute `itint`: one fur placed twice, each
        # copy's fur in its instancer's tint, Object Info Random differing.
        import test_instances
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom,
                                                              strands=400)
        fur.bicycles_fur.radius_scale = 8.0

        def colour(nodes, links):
            return attribute(nodes, 'INSTANCER', "itint")
        fur.bicycles_fur.material = emission_material("fur_itint", colour)
        skin.visible_camera = False
        scene.world.color = (0.0, 0.0, 0.0)
        scene.view_settings.view_transform = 'Raw'
        scene.render.dither_intensity = 0.0
        a = test_instances.instancer(scene, char, "left", (-2.0, 0.0, 0.0))
        b = test_instances.instancer(scene, char, "right", (2.0, 0.0, 0.0))
        a["itint"] = (1.0, 0.3, 0.1)
        b["itint"] = (0.1, 0.4, 1.0)
        res = render(scene, img)
        if res.get("error") or not res.get("image"):
            return False, res.get("error") or "no image", res
        px = test_instances.pixels(img)
        w = px.shape[1]
        left, cl = fur_colour(px[:, :w // 2])
        right, cr = fur_colour(px[:, w // 2:])
        placed = test_instances.placements(res)
        ok = placed == [2] and cl > 200 and cr > 200 and \
            float(np.abs(unit(left) - unit(a["itint"])).max()) < 0.03 and \
            float(np.abs(unit(right) - unit(b["itint"])).max()) < 0.03
        return ok, "one fur placed %s; left %s over %d px, right %s over %d px" % (
            placed, np.round(unit(left), 3).tolist(), cl, np.round(unit(right), 3).tolist(), cr), res

    if case == "info_fur_own_split":
        # Two instances whose Fur object has an Object attribute of its own,
        # the same on both, and whose instancers' colours differ: still one
        # fur, its own attribute kept, its colour each instancer's.
        import test_instances
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom,
                                                              strands=200)
        fur.bicycles_fur.material = emission_material(
            "fur_mix", lambda n_, l: add(n_, l, attribute(n_, 'OBJECT', "tint"),
                                         n_.new("ShaderNodeObjectInfo").outputs["Color"]))
        fur["tint"] = (0.2, 0.1, 0.0)
        # An instance's objects take their instancer's colour in Blender, the
        # Fur object's too: its own colour shows only where it is not
        # instanced, so here fur and skin take the instancers' alike.
        fur.color = (0.0, 0.0, 0.5, 1.0)
        left = test_instances.instancer(scene, char, "left", (-2.0, 0.0, 0.0))
        left.color = (0.3, 0.9, 0.3, 1.0)
        test_instances.instancer(scene, char, "right", (2.0, 0.0, 0.0))
        res = render(scene, img)
        desc, _ = sync.scene_description(test_instances._Frames(scene), bpy.context.evaluated_depsgraph_get(),
                                         module)
        own = desc["furs"][0].get("object_attributes"), desc["furs"][0].get("object_color")
        ok = not res.get("error") and test_instances.placements(res) == [2] and len(desc["furs"]) == 1 and \
            own[0] == [("\x01object:tint", (0.2, 0.1, 0.0, 1.0))] and own[1] is None
        return ok, "placed %s, %d fur(s) in the description, own attributes %s, own colour %s" % (
            test_instances.placements(res), len(desc["furs"]), own[0], own[1]), res

    if case.startswith("info_fur_own_attr_per_placement"):
        # Three collection instances of a furred skin whose fur reads an
        # Instancer attribute `itint`: the left and right instancers carry
        # it, the middle one does not, so there the Fur object's own `itint`
        # (green) differs from its skin's (none). One fur placed three times,
        # the Fur object's own attribute given to FurProcedural for the middle
        # placement only ("instance_infos"); before, the middle copy kept a
        # fur of its own. _memory_cap: under 0.05 GB, a clean error.
        # _cancel: cancelled while it renders, clean.
        import test_instances
        capped = case.endswith("_memory_cap")
        cancel = case.endswith("_cancel")
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom,
                                                              strands=400, width=300, height=120)
        fur.bicycles_fur.radius_scale = 8.0
        fur.bicycles_fur.material = emission_material("fur_itint", lambda n_, l: attribute(n_, 'INSTANCER', "itint"))
        skin.visible_camera = False
        scene.world.color = (0.0, 0.0, 0.0)
        scene.view_settings.view_transform = 'Raw'
        scene.render.dither_intensity = 0.0
        fur["itint"] = (0.2, 1.0, 0.2)
        tints = [(1.0, 0.3, 0.1), None, (0.1, 0.4, 1.0)]
        for k, (x, t) in enumerate(zip((-2.8, 0.0, 2.8), tints)):
            e = test_instances.instancer(scene, char, "i%d" % k, (x, 0.0, 0.0))
            if t is not None:
                e["itint"] = t
        desc, _ = sync.scene_description(test_instances._Frames(scene), bpy.context.evaluated_depsgraph_get(),
                                         module)
        own = []
        for d in desc["furs"]:
            own.append("object_attributes" in d)
            own += [m is not None and "object_attributes" in m for m in d.get("instance_infos", [])]
        desc_ok = len(desc["furs"]) == 1 and sorted(own) == [False, False, True]
        if cancel:
            scene.render.resolution_x, scene.render.resolution_y = 900, 360
            scene.bicycles.samples = 100000
            scene.bicycles.use_adaptive_sampling = False
            engine.TEST_CANCEL_AFTER = 1.5
            engine.TEST_HEADLESS = False
        res = render(scene, img)
        if capped:
            ok = bool(res["error"]) and desc_ok
            return ok, "error: %s; furs in the description %d, own attributes per placement %s" % (
                res["error"][:120], len(desc["furs"]), own), res
        if cancel:
            ok = bool(res.get("cancelled")) and not res["error"] and res.get("time", 99) < 15 and desc_ok
            return ok, "cancelled after %.1f s, error %r" % (res.get("time", 0.0), res["error"]), res
        if res.get("error") or not res.get("image"):
            return False, res.get("error") or "no image", res
        px = test_instances.pixels(img)
        w = px.shape[1]
        expect = [tints[0], tuple(fur["itint"]), tints[2]]
        notes, good = [], True
        for k in range(3):
            # The middle of each third: the strands reaching past it stay out.
            c, count = fur_colour(px[:, k * w // 3 + w // 12:(k + 1) * w // 3 - w // 12])
            ok_k = count > 150 and float(np.abs(unit(c) - unit(expect[k])).max()) < 0.03
            good = good and ok_k
            notes.append("%s over %d px (expected the hue of %s)" % (np.round(unit(c), 3).tolist(), count,
                                                                     list(expect[k])))
        ok = desc_ok and good and test_instances.placements(res) == [3] and test_instances.fur_counts(res) == [3 * n]
        return ok, "furs in the description %d, own attributes per placement %s, placed %s; %s" % (
            len(desc["furs"]), own, test_instances.placements(res), "; ".join(notes)), res

    if case == "info_fur_own_colour_per_placement":
        # The furred character itself in the scene beside a collection
        # instance of it: the Fur object's own colour (blue) differs from its
        # skin's (white) where it is not instanced; on the instance both take
        # the instancer's (orange), as in Blender's Cycles. One fur placed
        # twice, the Fur object's own colour on the first placement only;
        # before, a fur each, and the instance's fur blue.
        import test_instances
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom,
                                                              strands=400, width=240, height=120)
        bpy.context.view_layer.layer_collection.children["char"].exclude = False
        fur.bicycles_fur.radius_scale = 8.0
        fur.bicycles_fur.material = emission_material(
            "fur_colour", lambda n_, l: n_.new("ShaderNodeObjectInfo").outputs["Color"])
        skin.visible_camera = False
        scene.world.color = (0.0, 0.0, 0.0)
        scene.view_settings.view_transform = 'Raw'
        scene.render.dither_intensity = 0.0
        for ob in (skin, fur):
            ob.location.x = -1.6
        fur.color = (0.2, 0.2, 1.0, 1.0)
        e = test_instances.instancer(scene, char, "right", (3.2, 0.0, 0.0))
        e.color = (1.0, 0.3, 0.1, 1.0)
        desc, _ = sync.scene_description(test_instances._Frames(scene), bpy.context.evaluated_depsgraph_get(),
                                         module)
        own = []
        for d in desc["furs"]:
            own.append(d.get("object_color"))
            own += [m.get("object_color") if m else None for m in d.get("instance_infos", [])]
        res = render(scene, img)
        if res.get("error") or not res.get("image"):
            return False, res.get("error") or "no image", res
        px = test_instances.pixels(img)
        w = px.shape[1]
        left, cl = fur_colour(px[:, :w // 2])
        right, cr = fur_colour(px[:, w // 2:])
        own_colours = [c for c in own if c is not None]
        ok = len(desc["furs"]) == 1 and len(own) == 2 and len(own_colours) == 1 and \
            np.allclose(own_colours[0], fur.color[:3]) and \
            test_instances.placements(res) == [2] and cl > 150 and cr > 150 and \
            float(np.abs(unit(left) - unit(fur.color[:3])).max()) < 0.03 and \
            float(np.abs(unit(right) - unit(e.color[:3])).max()) < 0.03
        return ok, "furs in the description %d, own colour per placement %s, placed %s; left %s over %d px, " \
            "right %s over %d px" % (len(desc["furs"]), own, test_instances.placements(res),
                                     np.round(unit(left), 3).tolist(), cl, np.round(unit(right), 3).tolist(), cr), res

    if case == "info_bad_desc":
        # The wrong way: malformed object colours, random numbers, instancer
        # coordinates and object attributes handed to the module give
        # ValueError, never a crash; the good description renders.
        scene, skin, fur, n = fur_tint_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=50)
        scene.render.resolution_x, scene.render.resolution_y = 32, 24
        skin["tint"] = (1.0, 0.5, 0.5)
        fur["tint"] = (0.5, 0.5, 1.0)
        import test_instances
        desc, _ = sync.scene_description(test_instances._Frames(scene), bpy.context.evaluated_depsgraph_get(),
                                         module)
        good = module.render(desc)
        nan = float("nan")
        cases = [("meshes", "object_color", "red"), ("meshes", "object_color", ()),
                 ("meshes", "object_color", (1, 2, 3, 4, 5)), ("meshes", "object_color", ("a", 1)),
                 ("meshes", "random_id", -1), ("meshes", "random_id", 2 ** 33), ("meshes", "random_id", "x"),
                 ("meshes", "dupli_generated", (1, 2)), ("meshes", "dupli_uv", "uv"),
                 ("meshes", "object_attributes", "tint"), ("meshes", "object_attributes", [("x",)]),
                 ("meshes", "object_attributes", [(1, (1, 1, 1, 1))]),
                 ("meshes", "object_attributes", [("\x01object:tint", "red")]),
                 ("meshes", "object_attributes", [("\x01object:tint", (1, 2, 3, 4, 5))]),
                 ("meshes", "object_attributes", [("\x01object:tint", ())]),
                 ("meshes", "object_attributes", [("\ud800", (1, 1, 1, 1))]),
                 ("furs", "object_color", (1, 2)), ("furs", "object_color", "blue"),
                 ("furs", "object_attributes", {"tint": 1}), ("furs", "object_attributes", [("t", None)])]
        outcomes = []
        for where, key, value in cases:
            d = dict(desc)
            d[where] = [dict(x) for x in desc[where]]
            d[where][0][key] = value
            try:
                module.render(d)
                outcomes.append("%s %s rendered" % (where, key))
            except (ValueError, TypeError, OverflowError):
                outcomes.append("ValueError")
        # Values that are odd but valid render: NaN colours, an empty name
        # (left out), a short colour.
        odd = []
        for where, key, value in [("meshes", "object_color", (nan, 0.5, 0.5, 1.0)),
                                  ("meshes", "object_attributes", [("", (1, 1, 1, 1))]),
                                  ("meshes", "object_attributes", [("\x01object:tint", (0.5,))]),
                                  ("furs", "object_attributes", [])]:
            d = dict(desc)
            d[where] = [dict(x) for x in desc[where]]
            d[where][0][key] = value
            r = module.render(d)
            odd.append("rendered" if not r["error"] else r["error"])
        wrong = [o for o in outcomes if o != "ValueError"]
        ok = not good["error"] and not wrong and odd == ["rendered"] * 4
        return ok, "%d of %d malformed gave ValueError%s; odd but valid: %s; good %s" % (
            len(cases) - len(wrong), len(cases), (" (" + ", ".join(wrong) + ")") if wrong else "",
            ", ".join(odd), "renders" if not good["error"] else good["error"]), dict(good, error="")

    if case == "info_cancel":
        # A render cancelled while its fur reads object attributes: clean.
        scene, skin, fur, n = fur_tint_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=400)
        scene.render.resolution_x, scene.render.resolution_y = 800, 600
        scene.bicycles.samples = 100000
        scene.bicycles.use_adaptive_sampling = False
        skin["tint"] = (1.0, 0.5, 0.5)
        fur["tint"] = (0.5, 0.5, 1.0)
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res = render(scene, img)
        ok = bool(res.get("cancelled")) and not res["error"] and res.get("time", 99) < 15
        return ok, "cancelled after %.1f s, error %r, image kept: %s" % (
            res.get("time", 0.0), res["error"], bool(res.get("image"))), res

    if case == "info_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small with object attributes on fur
        # and meshes: a clean error, never a crash.
        scene, skin, fur, n = fur_tint_scene(setup, write_groom, skin_sphere, add_fur, groom, strands=400)
        scene.render.resolution_x, scene.render.resolution_y = 1000, 750
        skin["tint"] = (1.0, 0.5, 0.5)
        fur["tint"] = (0.5, 0.5, 1.0)
        res = render(scene, img)
        ok = bool(res["error"])
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    return False, "unknown case", res
