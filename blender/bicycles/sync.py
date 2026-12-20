# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Reads the Blender scene into the plain description the compiled module
renders: camera, world, lights and meshes at every motion step, and the Fur
objects with their skins."""

import math
import os

import bpy
import numpy as np

from . import passes, shading

MESH_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}
# Object types the addon renders as objects of their own: meshes and Curves
# objects (hair curves, rendered as Cycles hair).
RENDER_TYPES = MESH_TYPES | {'CURVES'}
# The key of the set of mesh objects a scene left out (no ray sees them) among
# a Rendered viewport's placements (scene_description, transform_description).
LEFT_OUT = ("left out",)


class SyncError(Exception):
    """A scene the render cannot start from, with a message for the user."""


class NeedRest(Exception):
    """A Rendered viewport needs the rest pose of these skins, (skin object
    name, bind frame) pairs, which only a frame change can give: the viewport
    reads them (viewport.read_rests) and syncs again."""

    def __init__(self, keys):
        super().__init__("rest poses needed: %s" % ", ".join("%s at frame %d" % k for k in keys))
        self.keys = keys


# Rest poses of skins for Rendered viewports, (skin object name, bind frame) ->
# positions in the skin's own space, read with the viewport's depsgraph. A
# viewport cannot change frames while it syncs, so viewport.read_rests reads
# them between redraws.
VIEWPORT_RESTS = {}


def matrix16(m):
    return np.asarray(m, dtype=np.float32).reshape(16)


def shutter_times(frame, shutter, steps):
    """Scene times of the motion steps, centred on the frame."""
    if steps == 1:
        return [float(frame)]
    return [frame + shutter * (i / (steps - 1) - 0.5) for i in range(steps)]


def set_time(engine, t):
    f = math.floor(t)
    engine.frame_set(int(f), float(t - f))


def instance_key(inst):
    if inst.is_instance:
        return (inst.object.original.name, tuple(inst.persistent_id), inst.random_id)
    return (inst.object.original.name, (), 0)


def instance_group(inst):
    """Which instance of its instancer an object instance belongs to: None for
    an object that is not an instance, else the instancer and the path of
    nested instances that made it. A Fur object and its skin instanced
    together (a character linked as a collection instance) share it."""
    if not inst.is_instance or inst.parent is None:
        return None
    return (inst.parent.original.name, tuple(inst.persistent_id)[1:])


def fur_instances(depsgraph, view_layer, requested=()):
    """Fur objects of the render (Empties with Bicycles fur on), each as the
    depsgraph gives it: a Fur object in the scene once, a Fur object in an
    instanced collection once per instance. Objects left out of the render
    (Disable in Renders, an excluded collection) are not there, as in
    Blender's Cycles. The view layer's Filter > Curves off leaves them all
    out, as Blender's Cycles leaves hair out."""
    furs = []
    if not view_layer.use_strand:
        return furs
    for inst in depsgraph.object_instances:
        ob = inst.object
        if ob.type != 'EMPTY':
            continue
        fur = getattr(ob.original, "bicycles_fur", None)
        if fur is None or not fur.enabled:
            continue
        group = instance_group(inst)
        parent = inst.parent if group is not None else ob
        furs.append({"object": ob.original, "group": group,
                     "instancer": inst.parent.original.name if group is not None else "",
                     "masks": masks(ob, parent, view_layer),
                     "info": fur_object_info(inst, requested)})
    return furs


def mesh_positions(mesh):
    n = len(mesh.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    return co


def mesh_data(obj_eval):
    """Positions, triangles, triangle materials, smooth flags and the shading
    attributes (UV maps, generated coordinates, colour attributes) of an
    evaluated object, or None when it has no surface."""
    try:
        mesh = obj_eval.to_mesh()
    except RuntimeError:
        return None
    if mesh is None:
        return None
    try:
        mesh.calc_loop_triangles()
        nt = len(mesh.loop_triangles)
        if nt == 0 or len(mesh.vertices) == 0:
            return None
        verts = mesh_positions(mesh)
        tris = np.empty(nt * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", tris)
        mat = np.empty(nt, dtype=np.int32)
        mesh.loop_triangles.foreach_get("material_index", mat)
        smooth = np.empty(nt, dtype=np.int32)
        try:
            flags = np.empty(nt, dtype=bool)
            mesh.loop_triangles.foreach_get("use_smooth", flags)
            smooth[:] = flags
        except (AttributeError, TypeError, RuntimeError):
            smooth[:] = 1
        return verts, tris, mat, smooth, shading_attributes(mesh, tris)
    finally:
        obj_eval.to_mesh_clear()


def shading_attributes(mesh, tris):
    """What shader nodes read from a mesh, per triangle corner (UV maps,
    colour attributes) or per vertex (generated coordinates). Cycles computes
    UV tangents itself."""
    nt = len(tris) // 3
    loops = np.empty(nt * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("loops", loops)
    nl = len(mesh.loops)
    attrs = {"uv_maps": [], "colors": []}
    for layer in mesh.uv_layers:
        uv = np.empty(nl * 2, dtype=np.float32)
        layer.uv.foreach_get("vector", uv)
        attrs["uv_maps"].append({"name": layer.name, "active_render": bool(layer.active_render),
                                 "uv": np.ascontiguousarray(uv.reshape(-1, 2)[loops].reshape(-1))})
    # Generated coordinates, as Blender's Cycles: the undeformed position in
    # the texture space, 0 to 1 over it.
    orco = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("undeformed_co", orco)
    loc = np.array(mesh.texspace_location, dtype=np.float32)
    size = np.array(mesh.texspace_size, dtype=np.float32)
    size = np.where(size != 0.0, 0.5 / np.where(size != 0.0, size, 1.0), 0.0).astype(np.float32)
    attrs["generated"] = np.ascontiguousarray(((orco.reshape(-1, 3) - loc) * size + 0.5).reshape(-1),
                                              dtype=np.float32)
    active_color = mesh.color_attributes.active_color_name if hasattr(mesh.color_attributes,
                                                                     "active_color_name") else ""
    for ca in mesh.color_attributes:
        if ca.domain not in {'POINT', 'CORNER'}:
            continue
        n = len(ca.data)
        col = np.empty(n * 4, dtype=np.float32)
        ca.data.foreach_get("color", col)
        col = col.reshape(-1, 4)
        col = col[tris] if ca.domain == 'POINT' else col[loops]
        attrs["colors"].append({"name": ca.name, "active": ca.name == active_color,
                                "color": np.ascontiguousarray(col.reshape(-1), dtype=np.float32)})
    return attrs


def evaluated_positions(obj_eval):
    try:
        mesh = obj_eval.to_mesh()
    except RuntimeError:
        return None
    if mesh is None:
        return None
    try:
        return mesh_positions(mesh)
    finally:
        obj_eval.to_mesh_clear()


# Curves objects (Blender's hair curves: ALab's whiskers, imported from USD
# BasisCurves) render as Cycles hair. Their built-in attributes, which Hair
# Info, the keys and the curve shape already carry, are not passed on as
# generic attributes.
CURVES_BUILTIN = {"position", "radius", "curve_type", "cyclic", "nurbs_order", "nurbs_weight", "knots_mode",
                  "resolution", "handle_left", "handle_right", "handle_type_left", "handle_type_right", "tilt",
                  "normal_mode", "material_index", "custom_normal", "surface_uv_coordinate"}
# Blender's curve type of a poly curve (the `curve_type` attribute).
CURVE_TYPE_POLY = 1
# Radius of a point when the Curves have no `radius` attribute, as Blender's
# Cycles renders them (checked against Cycles in Blender 5.2.0, 20/12/2026).
CURVES_DEFAULT_RADIUS = 0.005
# Generic attribute types passed on, with the values each point or curve has.
CURVES_ATTRIBUTE_TYPES = {"FLOAT": ("value", 1), "FLOAT2": ("vector", 2), "FLOAT_VECTOR": ("vector", 3),
                          "FLOAT_COLOR": ("color", 4), "BYTE_COLOR": ("color", 4)}


def curves_keys(curves):
    """Positions (x, y, z per point) and radii of a Curves data block."""
    n = len(curves.points)
    co = np.empty(n * 3, dtype=np.float32)
    if n:
        curves.position_data.foreach_get("vector", co)
    radius = curves.attributes.get("radius")
    if radius is not None and radius.domain == 'POINT' and radius.data_type == 'FLOAT':
        r = np.empty(n, dtype=np.float32)
        if n:
            radius.data.foreach_get("value", r)
    else:
        r = np.full(n, CURVES_DEFAULT_RADIUS, dtype=np.float32)
    return co, r


def curves_data(obj_eval):
    """Points per curve, positions, radii, shape and generic attributes of an evaluated Curves object, as Blender's Cycles
    renders it: every curve through its control points as a Catmull-Rom curve
    (Bezier and NURBS curves too), or as linear segments when its first curve
    is a poly curve (seen in Cycles in Blender 5.2.0, 20/12/2026). None for
    Curves without points."""
    curves = obj_eval.data
    if curves is None or len(curves.curves) == 0 or len(curves.points) == 0:
        return None
    nc, n = len(curves.curves), len(curves.points)
    offsets = np.empty(nc + 1, dtype=np.int32)
    curves.curve_offset_data.foreach_get("value", offsets)
    counts = np.diff(offsets).astype(np.int32)
    co, radius = curves_keys(curves)
    linear = False
    ctype = curves.attributes.get("curve_type")
    if ctype is not None:
        types = np.empty(nc, dtype=np.int8)
        ctype.data.foreach_get("value", types)
        linear = int(types[0]) == CURVE_TYPE_POLY
    # Every curve renders with the object's first material, as in Blender's
    # Cycles 5.2.0, whatever the curves' `material_index` (checked
    # 20/12/2026).
    d = {"curve_counts": counts, "keys": co, "radius": radius, "linear": linear}
    attrs = []
    for a in curves.attributes:
        if a.name in CURVES_BUILTIN or a.name.startswith(".") or a.domain not in {'POINT', 'CURVE'}:
            continue
        kind = CURVES_ATTRIBUTE_TYPES.get(a.data_type)
        if kind is None:
            continue
        member, width = kind
        size = n if a.domain == 'POINT' else nc
        values = np.empty(size * width, dtype=np.float32)
        a.data.foreach_get(member, values)
        attrs.append({"name": a.name, "domain": a.domain, "type": a.data_type, "values": values})
    uv = curves.attributes.get("surface_uv_coordinate")
    if uv is not None and uv.domain == 'CURVE' and uv.data_type == 'FLOAT2':
        values = np.empty(nc * 2, dtype=np.float32)
        uv.data.foreach_get("vector", values)
        d["uv"] = values
    d["attributes"] = attrs
    return d


def material_settings(mat):
    """Material > Settings, as Blender's Cycles reads them: Emission
    Sampling, Transparent Shadows, Bump Map Correction and the volume's
    Sampling, Interpolation and Step Rate."""
    own = getattr(mat, "bicycles", None)
    d = {"use_transparent_shadow": bool(getattr(mat, "use_transparent_shadow", True))}
    if own is not None:
        d.update({"emission_sampling": own.emission_sampling,
                  "use_bump_map_correction": bool(own.use_bump_map_correction),
                  "volume_sampling": own.volume_sampling, "volume_interpolation": own.volume_interpolation,
                  "volume_step_rate": float(own.volume_step_rate)})
    return d


def material_description(mat):
    if mat is None:
        # As Blender's Cycles: a mesh without a material renders with the
        # default surface, under that name in Cryptomatte Material.
        return {"name": "default_surface", "color": (0.8, 0.8, 0.8), "roughness": 0.5, "metallic": 0.0}
    color = tuple(mat.diffuse_color[:3])
    roughness = float(mat.roughness)
    metallic = float(mat.metallic)
    tree = getattr(mat, "node_tree", None)
    if tree is not None:
        for node in tree.nodes:
            if node.type == 'BSDF_PRINCIPLED':
                base = node.inputs.get("Base Color")
                if base is not None and not base.is_linked:
                    color = tuple(base.default_value[:3])
                r = node.inputs.get("Roughness")
                if r is not None and not r.is_linked:
                    roughness = float(r.default_value)
                m = node.inputs.get("Metallic")
                if m is not None and not m.is_linked:
                    metallic = float(m.default_value)
                break
    d = {"name": mat.name, "color": color, "roughness": roughness, "metallic": metallic,
         "pass_index": int(mat.pass_index)}
    d.update(material_settings(mat))
    return d


def material_with_graph(mat, warnings, cache):
    """The flat description of a material plus its node graph, read once per
    material."""
    key = mat.name if mat is not None else None
    if key not in cache:
        d = material_description(mat)
        g = shading.material_graph(mat, warnings) if mat is not None else None
        if g is not None:
            d["graph"] = g
        cache[key] = d
    return cache[key]


def render_world(scene, view_layer):
    """The world the view layer renders with, as Blender's Cycles: View Layer
    > Override > World Override, or the scene's world."""
    override = getattr(view_layer, "world_override", None) if view_layer is not None else None
    return override if override is not None else scene.world


def world_description(world):
    if world is None:
        return {"color": (0.0, 0.0, 0.0), "strength": 0.0}
    color, strength = tuple(world.color[:3]), 1.0
    tree = getattr(world, "node_tree", None)
    if tree is not None:
        for node in tree.nodes:
            if node.type == 'BACKGROUND':
                c = node.inputs.get("Color")
                if c is not None and not c.is_linked:
                    color = tuple(c.default_value[:3])
                s = node.inputs.get("Strength")
                if s is not None and not s.is_linked:
                    strength = float(s.default_value)
                break
    return {"color": color, "strength": strength}


def world_with_graph(world, warnings):
    d = world_description(world)
    v = getattr(world, "bicycles_visibility", None) if world is not None else None
    if v is not None:
        # Ray Visibility; shadow rays never see the world.
        d["visibility"] = [bool(v.camera), bool(v.diffuse), bool(v.glossy), bool(v.transmission), True,
                           bool(v.scatter)]
    d["lightgroup"] = (getattr(world, "lightgroup", "") or "") if world is not None else ""
    own = getattr(world, "bicycles", None) if world is not None else None
    if own is not None:
        # The world's Settings, as Blender keeps them in Cycles' own world
        # settings: the world as a light, its sampling, bounces and shadows,
        # and its volume's Sampling, Interpolation and Step Size.
        d.update({"sampling_method": own.sampling_method, "map_resolution": int(own.sample_map_resolution),
                  "max_bounces": int(own.max_bounces), "is_caustics_light": bool(own.is_caustics_light),
                  "use_shadows": bool(own.use_shadows), "volume_sampling": own.volume_sampling,
                  "volume_interpolation": own.volume_interpolation,
                  "volume_step_rate": float(own.volume_step_size)})
    g = shading.world_graph(world, warnings) if world is not None else None
    if g is not None:
        d["graph"] = g
    return d


def layer_samples(settings, view_layer):
    """Samples per pixel, as Blender's Cycles: the view layer's Samples
    (View Layer > Override) when not 0, used as they are (Use), at most the
    scene's (Bounded), or not at all (Ignore, Sampling > Advanced)."""
    samples = int(settings.samples)
    own = int(getattr(view_layer, "samples", 0)) if view_layer is not None else 0
    mode = settings.use_layer_samples
    if own > 0 and mode != 'IGNORE' and (mode == 'USE' or own < samples):
        return own
    return samples


def camera_viewplane(cam, width, height):
    """Viewplane in the units the module expects: tangent of the half angle for
    a perspective camera, half the view size for an orthographic one."""
    if cam.type == 'ORTHO':
        half = 0.5 * cam.ortho_scale
    else:
        if cam.type != 'PERSP':
            raise SyncError("Bicycles renders perspective and orthographic cameras only")
        fit = cam.sensor_fit
        sensor = cam.sensor_height if fit == 'VERTICAL' else cam.sensor_width
        half = 0.5 * sensor / max(cam.lens, 1e-6)
    fit = cam.sensor_fit
    horizontal = (width >= height) if fit == 'AUTO' else (fit == 'HORIZONTAL')
    if horizontal:
        hx, hy = half, half * height / width
    else:
        hx, hy = half * width / height, half
    sx, sy = cam.shift_x * 2.0 * half, cam.shift_y * 2.0 * half
    return np.array([-hx + sx, hx + sx, -hy + sy, hy + sy], dtype=np.float32)


def asset_name(ob):
    """Cryptomatte Asset, as Blender's Cycles: the name of the object's topmost
    parent, or its own name without a parent."""
    ob = getattr(ob, "original", ob)
    seen = set()
    while ob.parent is not None and ob.parent.name not in seen:
        seen.add(ob.name)
        ob = ob.parent
    return ob.name


def lightgroup(inst):
    """Light group of an object instance, as Blender's Cycles: the object's,
    or its instancer's when the object has none."""
    group = getattr(inst.object.original, "lightgroup", "") or ""
    if not group and inst.is_instance and inst.parent is not None:
        group = getattr(inst.parent.original, "lightgroup", "") or ""
    return group


def ray_visibility(ob):
    """Ray Visibility of an object, in the order the module reads it: camera,
    diffuse, glossy, transmission, shadow, volume scatter."""
    return [bool(ob.visible_camera), bool(ob.visible_diffuse), bool(ob.visible_glossy),
            bool(ob.visible_transmission), bool(ob.visible_shadow), bool(ob.visible_volume_scatter)]


def masks(ob, parent, view_layer):
    """Ray visibility, holdout and shadow catcher of an object, as Blender's
    Cycles sets them: the object's visibility and its instancer's (`parent`,
    the object itself when it is not an instance) together; holdout from the
    instancer, its collection's Holdout too; a collection's Indirect Only hides
    it from the camera; a shadow catcher when either is one."""
    ob, parent = ob.original, parent.original
    vis = ray_visibility(ob)
    if parent is not ob:
        vis = [a and b for a, b in zip(vis, ray_visibility(parent))]
    holdout = bool(parent.is_holdout)
    indirect_only = False
    if view_layer is not None:
        try:
            holdout = holdout or bool(parent.holdout_get(view_layer=view_layer))
            indirect_only = bool(parent.indirect_only_get(view_layer=view_layer))
        except (RuntimeError, TypeError):
            pass
    if indirect_only and not holdout:
        vis[0] = False
    return {"visibility": vis, "holdout": holdout,
            "shadow_catcher": bool(ob.is_shadow_catcher or parent.is_shadow_catcher)}


def object_shading(ob, inst):
    """Shadow terminator offsets, AO distance (the instancer's when the
    object's is 0) and shadow caustics of an object, as Blender's Cycles reads
    them."""
    ob = ob.original
    own = getattr(ob, "bicycles", None)
    ao = float(own.ao_distance) if own is not None else 0.0
    parent = inst.parent.original if inst.is_instance and inst.parent is not None else None
    if ao == 0.0 and parent is not None and getattr(parent, "bicycles", None) is not None:
        ao = float(parent.bicycles.ao_distance)
    return {"shadow_terminator_shading_offset": float(ob.shadow_terminator_shading_offset),
            "shadow_terminator_geometry_offset": float(ob.shadow_terminator_geometry_offset),
            "ao_distance": ao,
            "is_caustics_caster": bool(own.is_caustics_caster) if own is not None else False,
            "is_caustics_receiver": bool(own.is_caustics_receiver) if own is not None else False}


def instance_masks(inst, view_layer):
    parent = inst.parent if inst.is_instance and inst.parent is not None else inst.object
    return masks(inst.object, parent, view_layer)


def requested_object_attributes():
    """Names of the Object and Instancer attributes Attribute nodes in the
    file's shader node trees read, prefixed as Blender's Cycles names them.
    Every object is given all of them (an object whose shaders read none
    renders the same with them)."""
    names = set()
    trees = [m.node_tree for m in bpy.data.materials if m.node_tree is not None]
    trees += [g for g in bpy.data.node_groups if g.bl_idname == "ShaderNodeTree"]
    for tree in trees:
        for node in tree.nodes:
            if node.bl_idname == "ShaderNodeAttribute" and node.attribute_type in shading.ATTRIBUTE_PREFIXES:
                names.add((node.attribute_type, node.attribute_name))
    return sorted(names)


def attribute_lookup(inst, ob, kind, name):
    """An Object or Instancer attribute of an object instance, as Blender's
    BKE_object_dupli_find_rgba_attribute: for an Instancer attribute of an
    instance, the instancing particle system's settings, then the instancer;
    then the object, then its data. None when none has it (Blender's Cycles
    then gives (0, 0, 0, 0)). Geometry Nodes instance attributes are not
    reachable from Python and are not looked at. `ob` is the object to look
    at (a Fur object for its own), or None to skip it."""
    chain = []
    if kind == 'INSTANCER' and inst.is_instance:
        psys = inst.particle_system
        if psys is not None:
            chain.append(psys.settings)
        if inst.parent is not None:
            chain.append(inst.parent)
    if ob is not None:
        chain += [ob, ob.data]
    for id_data in chain:
        v = shading.property_rgba(id_data, name)
        if v is not None:
            return v
    return None


def instance_color(inst):
    """Object Info Color and Alpha of an object instance, as Blender's Cycles
    gives them: an instance's are its instancer's (the depsgraph gives the
    objects of an instance their instancer's colour; Python's instance object
    still shows the object's own), else the object's."""
    ob = inst.parent if inst.is_instance and inst.parent is not None else inst.object
    return tuple(float(c) for c in ob.color)


def object_info(inst, requested):
    """Object Info Color, Alpha and Random, Texture Coordinate's From
    Instancer and the Object and Instancer attributes of an object instance,
    as Blender's Cycles sets them on its object. Random: an instance's own
    random number; the module hashes the object's name for an object that is
    not an instance, as Blender's Cycles does."""
    ob = inst.object
    d = {"object_color": instance_color(inst)}
    if inst.is_instance:
        d["random_id"] = int(inst.random_id) & 0xFFFFFFFF
        d["dupli_generated"] = tuple(float(c) for c in inst.orco)
        d["dupli_uv"] = tuple(float(c) for c in inst.uv)
    attrs = []
    for kind, name in requested:
        v = attribute_lookup(inst, ob, kind, name)
        attrs.append((shading.ATTRIBUTE_PREFIXES[kind] + name, v if v is not None else (0.0, 0.0, 0.0, 0.0)))
    d["object_attributes"] = attrs
    return d


def fur_object_info(inst, requested):
    """A Fur object's own Object Info Color and the Object and Instancer
    attributes found on it (or its instancer), for comparing with its skin's
    at each placement: what equals the skin's is taken from the skin."""
    ob = inst.object
    own = {}
    for kind, name in requested:
        v = attribute_lookup(inst, ob, kind, name)
        if v is not None:
            own[shading.ATTRIBUTE_PREFIXES[kind] + name] = v
    return {"color": instance_color(inst)[:3], "attributes": own}


def fur_own_settings(f, skin_entry):
    """What a Fur object instance (fur_instances) gives its fur besides its
    skin's: its own Visibility (with its instancer's), unless they are its
    skin's at this placement ("follows_skin"), and its own Object Info Color
    and Object and Instancer attributes where they differ from its skin's.
    `skin_entry` is the skin's mesh entry (placement() values), None when the
    fur has no skin in the scene. A skin's settings changed in a Rendered
    viewport can change it, and the fur is then made again."""
    d = {}
    # The Fur object's own Visibility settings, as a Curves object's (and its
    # instancer's). When they are its skin's at this placement (the Fur
    # object and its skin set alike, the instancer's applying to both), the
    # fur takes its skin's at each placement instead, so instances whose
    # instancers' Visibility differs can still share one fur.
    if skin_entry is not None and all(skin_entry.get(k) == v for k, v in f["masks"].items()):
        d["follows_skin"] = True
    else:
        d.update(f["masks"])
    # Object Info Color and Object and Instancer attributes: the Fur object's
    # own where they differ from its skin's at this placement, else the
    # skin's at each placement (Alpha and Random always), so instances of a
    # furred character vary their fur as their skin.
    info = f["info"]
    skin_entry = skin_entry or {}
    skin_color = tuple(skin_entry.get("object_color", (1.0, 1.0, 1.0, 1.0))[:3])
    # Blender's default object colour (white) counts as not set, so a Fur
    # object left at it takes its skin's. An instanced Fur object has its
    # instancer's colour, as every object of an instance has in Blender.
    if info["color"] != skin_color and info["color"] != (1.0, 1.0, 1.0):
        d["object_color"] = info["color"]
    skin_attrs = dict(skin_entry.get("object_attributes", []))
    own_attrs = [(k, v) for k, v in sorted(info["attributes"].items()) if skin_attrs.get(k) != v]
    if own_attrs:
        d["object_attributes"] = own_attrs
    return d


def fur_props(ob):
    """A Fur object's own settings (its Bicycles fur panel, pass index, light
    group, Object > Shading) in a form == compares: a Rendered viewport
    update that changed one with a move builds the scene again."""
    def values(group):
        if group is None:
            return ()
        out = []
        for prop in group.bl_rna.properties:
            if prop.identifier == "rna_type":
                continue
            v = getattr(group, prop.identifier, None)
            if isinstance(v, bpy.types.ID):
                v = ("ID", v.name)
            elif hasattr(v, "__len__") and not isinstance(v, str):
                try:
                    v = tuple(v)
                except TypeError:
                    v = repr(v)
            elif not isinstance(v, (bool, int, float, str, type(None))):
                v = repr(v)
            out.append((prop.identifier, v))
        return tuple(out)
    return (values(getattr(ob, "bicycles_fur", None)), values(getattr(ob, "bicycles", None)),
            int(ob.pass_index), ob.lightgroup or "")


def fur_key(f):
    """The key a Fur object instance's fur_own_settings() has among a
    session's placements."""
    return ("fur", f["object"].name, f["group"])


def slot_materials(ob, material_override):
    """The materials a mesh object renders with, by name: a Rendered viewport
    edit that changed them builds the scene again."""
    if material_override is not None:
        return (material_override.name,)
    return tuple(slot.material.name if slot.material is not None else "" for slot in ob.material_slots)


def placement_name(inst):
    """The name scene_description gives a mesh object instance (unique per
    instance, as Blender's Cycles keys its objects)."""
    ob = inst.object
    return ob.original.name if not inst.is_instance else "%s_%d" % (ob.original.name, inst.random_id)


def placement(inst, view_layer, requested):
    """What a mesh object instance gives its object, its transform and mesh
    aside: name, pass index, light group, Cryptomatte names, Object Info and
    object attributes, visibility, holdout, shadow catcher and shading
    settings. scene_description and transform_description both read it, so a
    viewport edit that moved objects can tell whether it changed anything
    else."""
    ob = inst.object
    d = {"name": placement_name(inst), "pass_index": int(ob.pass_index), "lightgroup": lightgroup(inst),
         # Cryptomatte Object and Asset names, as Blender's Cycles: instances
         # share their object's name.
         "object_name": ob.original.name, "asset_name": asset_name(ob)}
    d.update(object_info(inst, requested))
    object_masks = instance_masks(inst, view_layer)
    if not view_layer.use_solid:
        # The view layer's Filter > Surfaces off: no ray sees a surface, as
        # in Blender's Cycles. A Fur object's skin stays for its fur to bind
        # to.
        object_masks["visibility"] = [False] * 6
    d.update(object_masks)
    d.update(object_shading(ob, inst))
    return d


def frozen(v):
    """A placement's values in a form == compares."""
    if isinstance(v, dict):
        return tuple(sorted((k, frozen(x)) for k, x in v.items()))
    if isinstance(v, (list, tuple)):
        return tuple(frozen(x) for x in v)
    if isinstance(v, np.ndarray):
        return tuple(v.ravel().tolist())
    return v


def transform_description(depsgraph):
    """What a Rendered viewport moves and changes in place
    (module.viewport_transforms): every mesh object instance's name, matrix
    and placement(), and the placements to compare with those the session was
    built with (scene_description's `placements`): each mesh object's
    placement() and material slots, the mesh objects left out, and each Fur
    object's fur_own_settings(). Reads no mesh and no groom."""
    view_layer = depsgraph.view_layer
    requested = requested_object_attributes()
    shading.begin_layer(depsgraph.scene, view_layer)
    material_override = getattr(view_layer, "material_override", None)
    furs = fur_instances(depsgraph, view_layer, requested)
    skins = {(f["object"].bicycles_fur.skin.name, f["group"]) for f in furs
             if f["object"].bicycles_fur.skin is not None}
    objects, placements, entries, left_out = [], {}, {}, set()
    for inst in depsgraph.object_instances:
        ob = inst.object
        if ob.type not in MESH_TYPES and not (ob.type == 'CURVES' and view_layer.use_strand):
            continue
        d = placement(inst, view_layer, requested)
        group = instance_group(inst)
        placements[d["name"]] = frozen(dict(d, slots=slot_materials(ob, material_override)))
        # Every object, the ones left out too: one the session was built
        # with may be hidden now, and stays there unseen.
        objects.append(dict(d, matrices=matrix16(inst.matrix_world)))
        if not any(d["visibility"]) and (ob.original.name, group) not in skins:
            left_out.add(d["name"])
            continue
        entries[(ob.original.name, group)] = d
    placements[LEFT_OUT] = frozenset(left_out)
    for f in furs:
        skin = f["object"].bicycles_fur.skin
        entry = entries.get((skin.name, f["group"])) if skin is not None else None
        placements[fur_key(f)] = frozen((fur_own_settings(f, entry), fur_props(f["object"])))
    return objects, placements


def light_colour(light):
    """Colour times power of a light, as Blender's Cycles: Temperature's
    colour when it is on, the power times 2 to the Exposure."""
    color = np.asarray(light.color[:3], dtype=np.float64)
    if getattr(light, "use_temperature", False):
        color = color * np.asarray(light.temperature_color[:3], dtype=np.float64)
    return tuple(float(c) for c in color), float(light.energy) * 2.0 ** float(getattr(light, "exposure", 0.0))


def light_description(obj, matrices, group=""):
    light = obj.data
    own = getattr(light, "bicycles", None)
    color, energy = light_colour(light)
    d = {"name": obj.name, "type": light.type, "matrices": matrices, "color": color,
         "energy": energy, "asset_name": asset_name(obj), "lightgroup": group,
         "cast_shadow": bool(light.use_shadow), "normalize": bool(getattr(light, "normalize", True)),
         # Blender's Cycles' own light settings. Multiple importance sampling
         # (on by default): the light is also found by rays that hit it, so
         # the camera and glossy surfaces see it.
         "use_mis": bool(own.use_multiple_importance_sampling) if own is not None else True,
         "max_bounces": int(own.max_bounces) if own is not None else 1024,
         "is_caustics_light": bool(own.is_caustics_light) if own is not None else False}
    if light.type == 'SUN':
        d["angle"] = float(light.angle)
    elif light.type in {'POINT', 'SPOT'}:
        d["radius"] = float(light.shadow_soft_size)
        if light.type == 'SPOT':
            d["spot_size"] = float(light.spot_size)
            d["spot_blend"] = float(light.spot_blend)
        # A sphere, as Blender's Cycles, unless Soft Falloff is on.
        d["is_sphere"] = not bool(getattr(light, "use_soft_falloff", True))
    elif light.type == 'AREA':
        square = light.shape in {'SQUARE', 'DISK'}
        d["size_x"] = float(light.size)
        d["size_y"] = float(light.size if square else light.size_y)
        d["ellipse"] = light.shape in {'DISK', 'ELLIPSE'}
        d["spread"] = float(getattr(light, "spread", math.pi))
        d["is_portal"] = bool(own.is_portal) if own is not None else False
    return d


def render_border(r, width, height):
    """The render border as x, y, width, height in pixels from the bottom left,
    rounded as Blender rounds it, or None to render the whole image. Raises
    SyncError for a border without pixels."""
    if not r.use_border:
        return None
    b = (r.border_min_x, r.border_max_x, r.border_min_y, r.border_max_y)
    if b == (0.0, 1.0, 0.0, 1.0):
        return None  # Blender turns a border over the whole image off.
    # Blender multiplies in single precision and truncates to whole pixels
    # (pipeline.cc): 0.71 * 200 is 142 there, 141.99999999999997 in double.
    x0, x1 = (int(np.float32(v) * np.float32(width)) for v in b[:2])
    y0, y1 = (int(np.float32(v) * np.float32(height)) for v in b[2:])
    if x1 <= x0 or y1 <= y0:
        raise SyncError("the render border holds no pixels")
    return np.array([x0, y0, x1 - x0, y1 - y0], dtype=np.int32)


_PIXEL_SIZES = {'1': 1, '2': 2, '4': 4, '8': 8}


def preview_pixel_size(engine, scene):
    """Performance > Viewport > Pixel Size as Blender's Cycles takes it: the
    render engine's get_preview_pixel_size (Automatic follows the interface's
    pixel size), or, without an engine (tests), the setting itself."""
    if engine is not None and hasattr(engine, "get_preview_pixel_size"):
        try:
            return max(1, min(8, int(engine.get_preview_pixel_size(scene))))
        except (TypeError, ValueError, RuntimeError):
            pass
    size = _PIXEL_SIZES.get(scene.render.preview_pixel_size)
    if size is None:
        # Automatic, as Blender: 2 on a high DPI display, else 1.
        size = 2 if bpy.context.preferences.system.pixel_size > 1.5 else 1
    return size


def fur_material_description(fur, material_override, warnings):
    """A Fur object's material: its pass index, name, node graph and Settings
    (View Layer > Override > Material Override first), or nothing for the
    Fur object's own colour and roughness."""
    d = {}
    fur_material = material_override or fur.material
    if fur_material is not None:
        d["material_pass_index"] = int(fur_material.pass_index)
        d["material_name"] = fur_material.name
        g = shading.material_graph(fur_material, warnings)
        if g is not None:
            d["graph"] = g
            d["material_settings"] = material_settings(fur_material)
    return d


def world_integrator(scene, world, viewport=False):
    """The settings the world gives the integrator and the film: Fast GI
    Approximation (it needs a world, as in Blender's Cycles) with its Render
    Bounces, or its Viewport Bounces in the Rendered viewport, the Ambient
    Occlusion distance and factor, and the Mist Pass."""
    settings = scene.bicycles
    d = {"fast_gi": settings.fast_gi_method if settings.use_fast_gi and world is not None else "",
         "ao_bounces": settings.ao_bounces if viewport else settings.ao_bounces_render}
    if world is not None:
        mist = world.mist_settings
        d["mist"] = {"start": float(mist.start), "depth": float(mist.depth),
                     "falloff": passes.MIST_FALLOFF.get(mist.falloff, 2.0)}
        # Reach of the Ambient Occlusion pass, as Blender's Cycles reads it.
        d["ao_distance"] = float(world.light_settings.distance)
        d["ao_factor"] = float(world.light_settings.ao_factor)
    return d


def integrator_settings(scene, view_layer, viewport=False):
    """The integrator's and the film's settings, as Blender's Cycles reads
    them: samples, adaptive sampling, seed, clamping, Light Paths, Render >
    Volumes and Film > Transparent. With `viewport`, the Rendered viewport's
    own samples, noise threshold and volume step rate (Sampling > Viewport,
    Render > Volumes > Viewport). A Rendered viewport changes them in place
    (shading_description's "integrator")."""
    settings = scene.bicycles
    d = {
        "seed": settings.seed, "clamp_indirect": settings.clamp_indirect,
        # Light Paths, as Blender's Cycles reads them.
        "max_bounces": settings.max_bounces, "diffuse_bounces": settings.diffuse_bounces,
        "glossy_bounces": settings.glossy_bounces, "transmission_bounces": settings.transmission_bounces,
        "volume_bounces": settings.volume_bounces, "transparent_max_bounces": settings.transparent_max_bounces,
        "min_light_bounces": settings.min_light_bounces,
        "min_transparent_bounces": settings.min_transparent_bounces,
        "clamp_direct": settings.sample_clamp_direct, "blur_glossy": settings.blur_glossy,
        "caustics_reflective": settings.caustics_reflective, "caustics_refractive": settings.caustics_refractive,
        "use_light_tree": settings.use_light_tree, "light_sampling_threshold": settings.light_sampling_threshold,
        # Render > Volumes: Biased is ray marching, with its step rate and
        # most steps.
        "volume_ray_marching": bool(settings.volume_biased), "volume_max_steps": int(settings.volume_max_steps),
        "film_transparent": bool(scene.render.film_transparent),
        "film_transparent_glass": bool(settings.film_transparent_glass),
        "film_transparent_roughness": float(settings.film_transparent_roughness),
    }
    if viewport:
        d.update({"samples": int(settings.preview_samples),
                  "use_adaptive_sampling": bool(settings.use_preview_adaptive_sampling),
                  "adaptive_threshold": float(settings.preview_adaptive_threshold),
                  "volume_step_rate": float(settings.volume_preview_step_rate)})
    else:
        d.update({"samples": layer_samples(settings, view_layer),
                  "use_adaptive_sampling": settings.use_adaptive_sampling,
                  "adaptive_threshold": settings.adaptive_threshold,
                  "volume_step_rate": float(settings.volume_step_rate)})
    return d


def shading_description(depsgraph):
    """What a Rendered viewport changes in place (module.viewport_update): the
    world, the lights in the order scene_description gives them, every
    material of the meshes it renders, every Fur object's material, and the
    integrator, the film and the viewport's samples (integrator_settings).
    Reads no mesh and no groom."""
    scene, view_layer = depsgraph.scene, depsgraph.view_layer
    warnings = []
    world = render_world(scene, view_layer)
    shading.begin_layer(scene, view_layer)
    desc = {"world": world_with_graph(world, warnings), "lights": [], "materials": [], "furs": []}
    desc.update(world_integrator(scene, world, viewport=True))
    # Light Paths, Viewport Sampling, Render > Volumes and Film > Transparent,
    # with Fast GI and the world's settings: changed in place too.
    desc["integrator"] = dict(integrator_settings(scene, view_layer, viewport=True),
                              **world_integrator(scene, world, viewport=True))
    material_override = getattr(view_layer, "material_override", None)
    cache = {}
    for inst in depsgraph.object_instances:
        ob = inst.object
        if ob.type == 'LIGHT':
            light = light_description(ob, matrix16(inst.matrix_world), lightgroup(inst))
            light.update(instance_masks(inst, view_layer))
            if any(light["visibility"]):
                desc["lights"].append(light)
        elif ob.type in RENDER_TYPES:
            for mat in [material_override or slot.material for slot in ob.material_slots] or [material_override]:
                material_with_graph(mat, warnings, cache)
    desc["materials"] = list(cache.values())
    names = set()
    for f in fur_instances(depsgraph, view_layer):
        ob = f["object"]
        if ob.name in names:
            continue
        names.add(ob.name)
        fur = ob.bicycles_fur
        d = {"name": ob.name, "color": tuple(fur.color), "roughness": fur.roughness}
        d.update(fur_material_description(fur, material_override, warnings))
        desc["furs"].append(d)
    return desc, warnings


def curves_entry(desc, inst, key, matrices, steps, centre, per_step, view_layer, requested, material_override,
                 warnings, materials_cache, shared_curves, placements):
    """Adds a Curves object instance to desc["curves"]: its points per curve,
    keys and radii (at every motion step when they move), materials and
    generic attributes, and its placement() as a mesh object's. Instances of
    one Curves object place one Hair again ("curves_ref")."""
    ob = inst.object
    settings = placement(inst, view_layer, requested)
    if placements is not None:
        placements[settings["name"]] = frozen(dict(settings, slots=slot_materials(ob, material_override)))
    if not any(settings["visibility"]):
        # As Blender's Cycles: an object no ray sees is left out.
        if placements is not None:
            placements[LEFT_OUT] = placements[LEFT_OUT] | {settings["name"]}
        return

    def step_motion(keys, radius):
        """The keys and radii at every motion step when they move, else
        None."""
        if steps <= 1:
            return None
        motion_keys, motion_radius = [], []
        for i in range(steps):
            k = (keys, radius) if i == centre else per_step[i][1].get(key)
            if k is None or len(k[0]) != len(keys):
                if k is not None:
                    warnings.append("%s changes its point count during the shutter: no deformation blur"
                                    % ob.name)
                return None
            motion_keys.append(k[0])
            motion_radius.append(k[1])
        if any(not np.array_equal(m, keys) for m in motion_keys) or \
                any(not np.array_equal(m, radius) for m in motion_radius):
            return motion_keys, motion_radius
        return None

    share = (ob.original.as_pointer(), ob.data.as_pointer() if ob.data is not None else 0)
    entry = None
    if share in shared_curves:
        base = desc["curves"][shared_curves[share]]
        motion = step_motion(base["keys"], base["radius"])
        base_motion = base.get("motion_keys")
        if (motion is None and base_motion is None) or (
                motion is not None and base_motion is not None
                and all(np.array_equal(a, b) for a, b in zip(motion[0], base_motion))
                and all(np.array_equal(a, b) for a, b in zip(motion[1], base["motion_radius"]))):
            entry = {"curves_ref": shared_curves[share]}
    if entry is None:
        data = curves_data(ob)
        if data is None:
            return
        entry = data
        entry["materials"] = [material_with_graph(material_override or slot.material, warnings, materials_cache)
                              for slot in ob.material_slots] \
            or [material_with_graph(material_override, warnings, materials_cache)]
        motion = step_motion(data["keys"], data["radius"])
        if motion:
            entry["motion_keys"], entry["motion_radius"] = motion
        shared_curves.setdefault(share, len(desc["curves"]))
    entry.update(settings)
    entry["matrices"] = matrices
    desc["curves"].append(entry)


def scene_description(engine, depsgraph, module, view=None, placements=None):
    """The dict module.render() takes. Raises SyncError for a scene that cannot
    render. With `view` (a Rendered viewport: its camera, width and height, see
    viewport.view_camera), the scene as the viewport's depsgraph has it at the
    current frame, without motion blur, passes or tiles, as Blender's Cycles
    renders its viewport; raises NeedRest when a fur needs a skin's rest pose
    not read yet. `placements`, a dict, is given each mesh object's
    placement() and material slots by name, the names of the mesh objects
    left out (LEFT_OUT) and each Fur object's fur_own_settings()
    (fur_key()), frozen, as transform_description gives them."""
    scene = depsgraph.scene
    settings = scene.bicycles
    world = render_world(scene, depsgraph.view_layer)
    r = scene.render
    if view is not None:
        width, height = view["width"], view["height"]
    else:
        width = max(1, int(r.resolution_x * r.resolution_percentage / 100))
        height = max(1, int(r.resolution_y * r.resolution_percentage / 100))
        if scene.camera is None:
            raise SyncError("the scene has no camera")

    def at(t):
        # A viewport syncs the frame its depsgraph shows: it cannot change it.
        if view is None:
            set_time(engine, t)

    frame = scene.frame_current
    view_layer = depsgraph.view_layer
    # Motion blur, as Blender's Cycles: Output > Motion Blur and the view
    # layer's Filter > Motion Blur.
    motion_blur = bool(r.use_motion_blur) and bool(view_layer.use_motion_blur) and view is None
    steps = settings.motion_steps | 1 if motion_blur else 1
    shutter = float(r.motion_blur_shutter)
    times = shutter_times(frame, shutter, steps)
    if not motion_blur and view_layer.use_pass_vector and view is None:
        # The Vector pass, as Blender's Cycles: the scene at the frames before
        # and after gives the motion.
        steps, times = 3, [frame - 1.0, float(frame), frame + 1.0]
    centre = steps // 2

    # Everything at every motion step.
    per_step = []
    cam_matrices = []
    for i, t in enumerate(times):
        at(t)
        if view is None:
            cam_matrices.append(matrix16(scene.camera.evaluated_get(depsgraph).matrix_world))
        # Instances are only valid while iterating: read what is needed now.
        matrices, positions = {}, {}
        for inst in depsgraph.object_instances:
            ob = inst.object
            if ob.type not in RENDER_TYPES and ob.type != 'LIGHT':
                continue
            key = instance_key(inst)
            matrices[key] = matrix16(inst.matrix_world)
            if ob.type in MESH_TYPES and i != centre:
                p = evaluated_positions(ob)
                if p is not None:
                    positions[key] = p
            elif ob.type == 'CURVES' and i != centre and ob.data is not None:
                positions[key] = curves_keys(ob.data)
        per_step.append((matrices, positions))

    # The full meshes come from the centre step.
    at(times[centre])
    if view is not None:
        camera = view["camera"]
    else:
        camera_obj = scene.camera.evaluated_get(depsgraph)
        camera = {
            "matrices": np.concatenate(cam_matrices),
            "type": camera_obj.data.type,
            "viewplane": camera_viewplane(camera_obj.data, width, height),
            "clip_start": float(camera_obj.data.clip_start),
            "clip_end": float(camera_obj.data.clip_end),
        }
    desc = {
        "width": width, "height": height, "border": render_border(r, width, height),
        "tile_size": settings.tile_size if settings.use_auto_tile else 0, "temp_dir": bpy.app.tempdir,
        "headless": bool(bpy.app.background),
        "threads": settings.threads,
        # The view layer's Filter > Environment.
        "use_sky": bool(view_layer.use_sky),
        "motion_blur": motion_blur and steps > 1, "motion_steps": steps, "shutter": shutter,
        "camera": camera,
        "world": None,
        "lights": [],
        "meshes": [],
        "furs": [],
        "passes": [(name, cycles_type) for name, _, _, cycles_type in passes.enabled(depsgraph.view_layer)],
        # Light groups, each a Combined pass "Combined_<name>", as Blender's
        # Cycles.
        "lightgroups": passes.lightgroups(depsgraph.view_layer),
        # Cryptomatte, as Blender's Cycles: the types asked for and the number
        # of RGBA passes each.
        "cryptomatte": {"types": [kind for kind, _ in passes.cryptomatte(depsgraph.view_layer)],
                        "layers": passes.cryptomatte_layers(depsgraph.view_layer)},
    }
    if view is not None:
        # The viewport's own samples and noise threshold (Sampling >
        # Viewport), the whole region, no tiles, no passes: Combined only, as
        # Blender's Cycles draws its viewport.
        # Its first passes after each view move at a lower resolution, as
        # Blender's Cycles, down to Performance > Viewport > Pixel Size.
        # Render > Volumes > Viewport, the viewport's own step rate.
        desc.update({"border": None, "tile_size": 0, "headless": False,
                     "pixel_size": preview_pixel_size(engine, scene), "resolution_divider": True,
                     "passes": [], "lightgroups": [], "cryptomatte": {"types": [], "layers": 0}})
    desc.update(integrator_settings(scene, view_layer, viewport=view is not None))
    desc.update(world_integrator(scene, world, viewport=view is not None))

    # Meshes by object name and instance group (instance_group()).
    mesh_index = {}
    warnings = []
    # Object and Instancer attributes the shaders read, and the scene and view
    # layer View Layer attributes are read from.
    requested = requested_object_attributes()
    shading.begin_layer(scene, view_layer)
    furs = fur_instances(depsgraph, view_layer, requested)
    # Skins of Fur objects stay in the scene when no ray sees them, so their
    # fur can still bind to them; an instanced Fur object's skin is the skin
    # instanced with it.
    skins = {(f["object"].bicycles_fur.skin.name, f["group"]) for f in furs
             if f["object"].bicycles_fur.skin is not None}
    materials_cache = {}
    # Meshes made once and placed again by instances: (original object,
    # evaluated mesh) -> index in desc["meshes"].
    shared_meshes = {}
    # The same for Curves objects: (original object, evaluated curves) ->
    # index in desc["curves"].
    shared_curves = {}
    desc["curves"] = []
    desc["world"] = world_with_graph(world, warnings)
    # View Layer > Override > Material Override: every material slot of every
    # mesh and Fur object renders with it, as in Blender's Cycles.
    material_override = getattr(view_layer, "material_override", None)
    if placements is not None:
        placements[LEFT_OUT] = frozenset()
    for inst in depsgraph.object_instances:
        ob = inst.object
        key = instance_key(inst)
        matrices = [per_step[i][0][key] for i in range(steps) if key in per_step[i][0]]
        if len(matrices) != steps:
            matrices = [matrix16(inst.matrix_world)]
        matrices = np.concatenate(matrices)
        if ob.type == 'LIGHT':
            light = light_description(ob, matrices, lightgroup(inst))
            light.update(instance_masks(inst, view_layer))
            if any(light["visibility"]):
                desc["lights"].append(light)
            continue
        if ob.type == 'CURVES':
            # Hair curves, as Blender's Cycles renders them; the view layer's
            # Filter > Curves off leaves them out.
            if view_layer.use_strand:
                curves_entry(desc, inst, key, matrices, steps, centre, per_step, view_layer, requested,
                             material_override, warnings, materials_cache, shared_curves, placements)
            continue
        if ob.type not in MESH_TYPES:
            continue
        settings = placement(inst, view_layer, requested)
        object_masks = {k: settings[k] for k in ("visibility", "holdout", "shadow_catcher")}
        group = instance_group(inst)
        if placements is not None:
            placements[settings["name"]] = frozen(dict(settings, slots=slot_materials(ob, material_override)))
        if not any(object_masks["visibility"]) and (ob.original.name, group) not in skins:
            # As Blender's Cycles: an object no ray sees is left out.
            if placements is not None:
                placements[LEFT_OUT] = placements[LEFT_OUT] | {settings["name"]}
            continue
        def step_motion(verts):
            """The positions at every motion step when they move, else None."""
            if steps <= 1:
                return None
            motion = []
            for i in range(steps):
                p = verts if i == centre else per_step[i][1].get(key)
                if p is None or len(p) != len(verts):
                    if p is not None:
                        warnings.append("%s changes its vertex count during the shutter: no deformation blur"
                                        % ob.name)
                    return None
                motion.append(p)
            if any(not np.array_equal(m, verts) for m in motion):
                return motion
            return None

        # Instances of one object (a character as collection instances) hold
        # the same evaluated mesh: the module makes it once and places it with
        # each instance's object, so Cycles builds it once, and a fur bound to
        # it is made once for all of them.
        share = (ob.original.as_pointer(), ob.data.as_pointer() if ob.data is not None else 0)
        entry = None
        if share in shared_meshes:
            base = desc["meshes"][shared_meshes[share]]
            motion = step_motion(base["verts"])
            base_motion = base.get("motion_verts")
            if (motion is None and base_motion is None) or (
                    motion is not None and base_motion is not None
                    and all(np.array_equal(a, b) for a, b in zip(motion, base_motion))):
                entry = {"mesh_ref": shared_meshes[share]}
        if entry is None:
            materials = [material_with_graph(material_override or slot.material, warnings, materials_cache)
                         for slot in ob.material_slots] \
                or [material_with_graph(material_override, warnings, materials_cache)]
            data = mesh_data(ob)
            if data is None:
                continue
            verts, tris, mat, smooth, attrs = data
            entry = {"verts": verts, "tris": tris, "tri_material": mat, "tri_smooth": smooth,
                     "materials": materials, "attributes": attrs}
            motion = step_motion(verts)
            if motion:
                entry["motion_verts"] = motion
            shared_meshes.setdefault(share, len(desc["meshes"]))
        entry.update(settings)
        entry["matrices"] = matrices
        mesh_index[(ob.original.name, group)] = len(desc["meshes"])
        desc["meshes"].append(entry)

    # Fur objects: Empties with Bicycles fur on, instanced ones too. Each
    # groom file is looked at once, and each skin's rest pose taken once, however
    # many instances share them.
    infos, rests = {}, {}
    missing_rests = []
    for f in furs:
        ob, fur, group = f["object"], f["object"].bicycles_fur, f["group"]
        path = bpy.path.abspath(fur.filepath, library=ob.library) if fur.filepath else ""
        name = ob.name
        where = name if group is None else "%s (instanced by %s)" % (name, f["instancer"])
        skin = -1
        if fur.skin is not None:
            skin = mesh_index.get((fur.skin.name, group), -1)
            if skin < 0 and group is not None:
                warnings.append("Fur object %s: its skin %s is not instanced with it: renders without fur"
                                % (where, fur.skin.name))
        # Named after the Fur object, instances too: Cryptomatte Object lists
        # an instanced fur once, as Blender's Cycles lists instanced objects.
        d = {"name": name, "filepath": path, "strand_step": fur.strand_step, "radius_scale": fur.radius_scale,
             "chunk": fur.chunk, "color": tuple(fur.color), "roughness": fur.roughness,
             "skin": skin, "pass_index": int(ob.pass_index),
             # The Fur object's light group; empty takes the skin's.
             "lightgroup": ob.lightgroup or ""}
        d.update(fur_own_settings(f, desc["meshes"][skin] if skin >= 0 else None))
        if placements is not None:
            placements[fur_key(f)] = frozen((fur_own_settings(f, desc["meshes"][skin] if skin >= 0 else None),
                                             fur_props(ob)))
        own = getattr(ob, "bicycles", None)
        if own is not None:
            d.update({"ao_distance": float(own.ao_distance), "is_caustics_caster": bool(own.is_caustics_caster),
                      "is_caustics_receiver": bool(own.is_caustics_receiver)})
        d.update(fur_material_description(fur, material_override, warnings))
        if not path:
            raise SyncError("Fur object %s has no groom file" % where)
        if not os.path.isfile(path):
            raise SyncError("Fur object %s: groom file %s does not exist" % (where, path))
        if d["skin"] >= 0 and path.lower().endswith(".balb"):
            if path not in infos:
                try:
                    infos[path] = module.groom_info(path)
                except ValueError as e:
                    raise SyncError("Fur object %s: %s" % (where, e))
            bind_frame = infos[path]["bind_frame"]
            if bind_frame != frame:
                # Rest pose: the skin at the groom's bind frame, in its own
                # space. Instances of a skin share it, and the array itself,
                # so the module binds the groom once for all of them.
                key = (fur.skin.name, bind_frame)
                if view is not None:
                    # Read between redraws by viewport.read_rests; one that no
                    # longer fits the skin's mesh (the skin was edited) is read
                    # again.
                    rest = VIEWPORT_RESTS.get(key)
                    skin_mesh = desc["meshes"][d["skin"]]
                    skin_mesh = desc["meshes"][skin_mesh.get("mesh_ref", d["skin"])]
                    if rest is None or (rest is not False and len(rest) != len(skin_mesh["verts"])):
                        if key not in missing_rests:
                            missing_rests.append(key)
                        desc["furs"].append(d)
                        continue
                    rests[key] = rest if rest is not False else None
                elif key not in rests:
                    set_time(engine, float(bind_frame))
                    rests[key] = evaluated_positions(fur.skin.evaluated_get(depsgraph))
                    set_time(engine, times[centre])
                if rests[key] is None:
                    raise SyncError("Fur object %s: the skin has no mesh at frame %d" % (where, bind_frame))
                d["skin_rest"] = rests[key]
            d["groom_key"] = (path, fur.skin.name, int(fur.strand_step))
        desc["furs"].append(d)
    # Instances of one Fur object whose skins place one shared mesh are one fur
    # placed on each skin: FurProcedural makes its keys and BVH once. Where the
    # fur takes its skin's Visibility, Object Info Color or object attributes,
    # that placement's skin gives them; where the Fur object has its own (with
    # its instancer's), they go to FurProcedural for that placement
    # ("instance_masks", "instance_infos"), so instances share one fur
    # whatever their instancers give.
    placed, kept = {}, []
    for d, f in zip(desc["furs"], furs):
        follows = d.pop("follows_skin", False)
        if d["skin"] >= 0:
            mesh = d["skin"]
            mesh = desc["meshes"][mesh].get("mesh_ref", mesh)
            k = (d["name"], d.get("groom_key"), d["filepath"], mesh)
            if k in placed:
                leader = placed[k]
                leader.setdefault("instances", []).append(d["skin"])
                leader.setdefault("instance_masks", []).append(None if follows else dict(f["masks"]))
                own = {key: d[key] for key in ("object_color", "object_attributes") if key in d}
                leader.setdefault("instance_infos", []).append(own or None)
                continue
            placed[k] = d
        kept.append(d)
    # A fur taking its skin's settings at every placement needs no masks per
    # placement (an instance past the end of FurProcedural's arrays takes the
    # fur's own, here its skin's). The same for colour and object attributes.
    for d in kept:
        if "instance_masks" in d and all(m is None for m in d["instance_masks"]) \
                and not any(key in d for key in ("visibility", "holdout", "shadow_catcher")):
            del d["instance_masks"]
        if "instance_infos" in d and all(m is None for m in d["instance_infos"]) \
                and not any(key in d for key in ("object_color", "object_attributes")):
            del d["instance_infos"]
    desc["furs"] = kept
    if missing_rests:
        raise NeedRest(missing_rests)
    # Furs that bind one groom file to one skin share the bound groom: the
    # module reads and binds it once.
    keys = {}
    for d in desc["furs"]:
        if "groom_key" in d:
            keys.setdefault(d["groom_key"], []).append(d)
    for i, group in enumerate(keys.values()):
        for d in group:
            d["groom_key"], d["groom_shares"] = i, len(group)

    if view is None:
        engine.frame_set(frame, 0.0)
    return desc, warnings
