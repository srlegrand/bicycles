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

MESH_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}


class SyncError(Exception):
    """A scene the render cannot start from, with a message for the user."""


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


def mesh_positions(mesh):
    n = len(mesh.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    return co


def mesh_data(obj_eval):
    """Positions, triangles, triangle materials and smooth flags of an evaluated
    object, or None when it has no surface."""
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
        return verts, tris, mat, smooth
    finally:
        obj_eval.to_mesh_clear()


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


def material_description(mat):
    if mat is None:
        return {"name": "default", "color": (0.8, 0.8, 0.8), "roughness": 0.5, "metallic": 0.0}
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
    return {"name": mat.name, "color": color, "roughness": roughness, "metallic": metallic}


def world_description(scene):
    world = scene.world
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


def light_description(obj, matrices):
    light = obj.data
    d = {"name": obj.name, "type": light.type, "matrices": matrices, "color": tuple(light.color[:3]),
         "energy": float(light.energy)}
    if light.type == 'SUN':
        d["angle"] = float(light.angle)
    elif light.type in {'POINT', 'SPOT'}:
        d["radius"] = float(light.shadow_soft_size)
        if light.type == 'SPOT':
            d["spot_size"] = float(light.spot_size)
            d["spot_blend"] = float(light.spot_blend)
    elif light.type == 'AREA':
        square = light.shape in {'SQUARE', 'DISK'}
        d["size_x"] = float(light.size)
        d["size_y"] = float(light.size if square else light.size_y)
        d["ellipse"] = light.shape in {'DISK', 'ELLIPSE'}
        d["spread"] = float(getattr(light, "spread", math.pi))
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


def scene_description(engine, depsgraph, module):
    """The dict module.render() takes. Raises SyncError for a scene that cannot
    render."""
    scene = depsgraph.scene
    settings = scene.bicycles
    r = scene.render
    width = max(1, int(r.resolution_x * r.resolution_percentage / 100))
    height = max(1, int(r.resolution_y * r.resolution_percentage / 100))
    if scene.camera is None:
        raise SyncError("the scene has no camera")

    frame = scene.frame_current
    motion_blur = bool(r.use_motion_blur)
    steps = settings.motion_steps | 1 if motion_blur else 1
    shutter = float(r.motion_blur_shutter)
    times = shutter_times(frame, shutter, steps)
    centre = steps // 2

    # Everything at every motion step.
    per_step = []
    cam_matrices = []
    for i, t in enumerate(times):
        set_time(engine, t)
        cam_matrices.append(matrix16(scene.camera.evaluated_get(depsgraph).matrix_world))
        # Instances are only valid while iterating: read what is needed now.
        matrices, positions = {}, {}
        for inst in depsgraph.object_instances:
            ob = inst.object
            if ob.type not in MESH_TYPES and ob.type != 'LIGHT':
                continue
            key = instance_key(inst)
            matrices[key] = matrix16(inst.matrix_world)
            if ob.type in MESH_TYPES and i != centre:
                p = evaluated_positions(ob)
                if p is not None:
                    positions[key] = p
        per_step.append((matrices, positions))

    # The full meshes come from the centre step.
    set_time(engine, times[centre])
    camera_obj = scene.camera.evaluated_get(depsgraph)
    desc = {
        "width": width, "height": height, "border": render_border(r, width, height),
        "tile_size": settings.tile_size if settings.use_auto_tile else 0, "temp_dir": bpy.app.tempdir,
        "headless": bool(bpy.app.background),
        "samples": settings.samples, "threads": settings.threads,
        "use_adaptive_sampling": settings.use_adaptive_sampling, "adaptive_threshold": settings.adaptive_threshold,
        "seed": settings.seed, "clamp_indirect": settings.clamp_indirect,
        "motion_blur": motion_blur and steps > 1, "motion_steps": steps, "shutter": shutter,
        "camera": {
            "matrices": np.concatenate(cam_matrices),
            "type": camera_obj.data.type,
            "viewplane": camera_viewplane(camera_obj.data, width, height),
            "clip_start": float(camera_obj.data.clip_start),
            "clip_end": float(camera_obj.data.clip_end),
        },
        "world": world_description(scene),
        "lights": [],
        "meshes": [],
        "furs": [],
    }

    mesh_index = {}
    warnings = []
    for inst in depsgraph.object_instances:
        ob = inst.object
        key = instance_key(inst)
        matrices = [per_step[i][0][key] for i in range(steps) if key in per_step[i][0]]
        if len(matrices) != steps:
            matrices = [matrix16(inst.matrix_world)]
        matrices = np.concatenate(matrices)
        if ob.type == 'LIGHT':
            desc["lights"].append(light_description(ob, matrices))
            continue
        if ob.type not in MESH_TYPES:
            continue
        data = mesh_data(ob)
        if data is None:
            continue
        verts, tris, mat, smooth = data
        materials = [material_description(slot.material) for slot in ob.material_slots] or \
            [material_description(None)]
        entry = {"name": ob.original.name if not inst.is_instance else "%s_%d" % (ob.original.name, inst.random_id),
                 "verts": verts, "tris": tris, "tri_material": mat, "tri_smooth": smooth,
                 "matrices": matrices, "materials": materials}
        if steps > 1:
            motion = []
            for i in range(steps):
                p = verts if i == centre else per_step[i][1].get(key)
                if p is None or len(p) != len(verts):
                    motion = None
                    if p is not None:
                        warnings.append("%s changes its vertex count during the shutter: no deformation blur"
                                        % ob.name)
                    break
                motion.append(p)
            if motion and any(not np.array_equal(m, verts) for m in motion):
                entry["motion_verts"] = motion
        if not inst.is_instance:
            mesh_index[ob.original.name] = len(desc["meshes"])
        desc["meshes"].append(entry)

    # Fur objects: Empties with Bicycles fur on.
    for ob in scene.objects:
        fur = getattr(ob, "bicycles_fur", None)
        if fur is None or not fur.enabled or ob.type != 'EMPTY':
            continue
        if ob.hide_render:
            continue
        path = bpy.path.abspath(fur.filepath) if fur.filepath else ""
        d = {"name": ob.name, "filepath": path, "strand_step": fur.strand_step, "radius_scale": fur.radius_scale,
             "chunk": fur.chunk, "color": tuple(fur.color), "roughness": fur.roughness,
             "skin": mesh_index.get(fur.skin.name, -1) if fur.skin else -1}
        if not path:
            raise SyncError("Fur object %s has no groom file" % ob.name)
        if not os.path.isfile(path):
            raise SyncError("Fur object %s: groom file %s does not exist" % (ob.name, path))
        if d["skin"] >= 0 and path.lower().endswith(".balb"):
            try:
                info = module.groom_info(path)
            except ValueError as e:
                raise SyncError("Fur object %s: %s" % (ob.name, e))
            if info["bind_frame"] != frame:
                # Rest pose: the skin at the groom's bind frame, in its own space.
                set_time(engine, float(info["bind_frame"]))
                rest = evaluated_positions(fur.skin.evaluated_get(depsgraph))
                set_time(engine, times[centre])
                if rest is None:
                    raise SyncError("Fur object %s: the skin has no mesh at frame %d" % (ob.name, info["bind_frame"]))
                d["skin_rest"] = rest
        desc["furs"].append(d)

    engine.frame_set(frame, 0.0)
    return desc, warnings
