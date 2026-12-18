# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Reads Blender shader node trees (materials, worlds, the fur material) into
plain graphs the compiled module turns into Cycles shader graphs.

A graph is a dict:
    {"name": str, "nodes": [{"type": cycles node type, "name": str,
                             "params": {cycles member: value},
                             "inputs": [(identifier, name, value)]}],
     "links": [(from node, output identifier, to node, input identifier)],
     "outputs": [(from node, output identifier, "Surface" | "Volume" | "Displacement")],
     "displacement_method": "BUMP" | "TRUE" | "BOTH"}
Node groups are flattened, reroutes followed, muted nodes passed through as
Blender passes them. The compiled module matches socket identifiers to Cycles
socket names as Blender's own Cycles does. A node Bicycles cannot render is
left out with a warning and its inputs fall back to their values, as if the
link were not there."""

import os

import bpy
import numpy as np

RAMP_TABLE_SIZE = 256


def _image_params(image, node, warnings, owner):
    """Filename, colour space, alpha and UDIM tiles of an image node, or a
    warning and no file (Cycles then renders the missing image colour)."""
    p = {}
    if image is None:
        return p
    p["colorspace"] = "data" if image.colorspace_settings.is_data else image.colorspace_settings.name
    p["alpha_type"] = {"STRAIGHT": "unassociated", "PREMUL": "associated", "CHANNEL_PACKED": "channel_packed",
                       "NONE": "ignore"}.get(image.alpha_mode, "auto")
    if image.packed_file is not None or image.source not in {'FILE', 'TILED'}:
        warnings.append("%s: image %s is %s, Bicycles reads images from files only: it renders as a missing "
                        "image" % (owner, image.name, "packed" if image.packed_file is not None
                                   else image.source.lower()))
        p["filename"] = ""
        return p
    path = bpy.path.abspath(image.filepath_raw or image.filepath, library=image.library)
    path = os.path.normpath(path) if path else ""
    if image.source == 'TILED':
        tiles = [t.number for t in image.tiles]
        # Blender keeps a UDIM image's path with one tile's number in it.
        base = os.path.basename(path)
        if "<UDIM>" not in base:
            for t in tiles:
                if str(t) in base:
                    base = base.replace(str(t), "<UDIM>", 1)
                    break
        path = os.path.join(os.path.dirname(path), base)
        p["tiles"] = np.array(tiles, dtype=np.int32)
        missing = [t for t in tiles if not os.path.isfile(path.replace("<UDIM>", str(t)))]
        if missing:
            warnings.append("%s: image %s has no file for tiles %s: they render as a missing image"
                            % (owner, image.name, ", ".join(str(t) for t in missing)))
    elif not os.path.isfile(path):
        warnings.append("%s: image file %s not found: it renders as a missing image" % (owner, path or "(none)"))
    p["filename"] = path
    return p


def _tex_mapping(node, p):
    m = getattr(node, "texture_mapping", None)
    if m is None:
        return
    if tuple(m.translation) != (0, 0, 0):
        p["tex_mapping.translation"] = tuple(m.translation)
    if tuple(m.rotation) != (0, 0, 0):
        p["tex_mapping.rotation"] = tuple(m.rotation)
    if tuple(m.scale) != (1, 1, 1):
        p["tex_mapping.scale"] = tuple(m.scale)
    if m.use_min or m.use_max:
        p["tex_mapping.use_minmax"] = True
        p["tex_mapping.min"] = tuple(m.min) if m.use_min else (-3.0e38,) * 3
        p["tex_mapping.max"] = tuple(m.max) if m.use_max else (3.0e38,) * 3
    if m.vector_type != 'POINT':
        p["tex_mapping.type"] = m.vector_type
    if m.mapping != 'FLAT':
        p["tex_mapping.projection"] = m.mapping
    for axis, default in (("x", 'X'), ("y", 'Y'), ("z", 'Z')):
        v = getattr(m, "mapping_" + axis)
        if v != default:
            p["tex_mapping.%s_mapping" % axis] = v


def _ramp(node, p):
    ramp = node.color_ramp
    colors = np.empty((RAMP_TABLE_SIZE, 3), dtype=np.float32)
    alpha = np.empty(RAMP_TABLE_SIZE, dtype=np.float32)
    for i in range(RAMP_TABLE_SIZE):
        c = ramp.evaluate(i / (RAMP_TABLE_SIZE - 1))
        colors[i] = c[:3]
        alpha[i] = c[3]
    p["ramp"] = colors.reshape(-1)
    p["ramp_alpha"] = alpha
    p["interpolate"] = ramp.interpolation != 'CONSTANT'


# Blender node type: (Cycles node type, {Cycles member: Blender property}).
NODES = {
    "ShaderNodeAddShader": ("add_closure", {}),
    "ShaderNodeAmbientOcclusion": ("ambient_occlusion", {"samples": "samples", "inside": "inside",
                                                         "only_local": "only_local"}),
    "ShaderNodeAttribute": ("attribute", {"attribute": "attribute_name"}),
    "ShaderNodeBackground": ("background_shader", {}),
    "ShaderNodeBevel": ("bevel", {"samples": "samples"}),
    "ShaderNodeBlackbody": ("blackbody", {}),
    "ShaderNodeBrightContrast": ("brightness_contrast", {}),
    "ShaderNodeBsdfAnisotropic": ("glossy_bsdf", {"distribution": "distribution"}),
    "ShaderNodeBsdfDiffuse": ("diffuse_bsdf", {}),
    "ShaderNodeBsdfGlass": ("glass_bsdf", {"distribution": "distribution"}),
    "ShaderNodeBsdfHair": ("hair_bsdf", {"component": "component"}),
    "ShaderNodeBsdfHairPrincipled": ("principled_hair_bsdf", {"model": "model",
                                                              "parametrization": "parametrization"}),
    "ShaderNodeBsdfMetallic": ("metallic_bsdf", {"distribution": "distribution", "fresnel_type": "fresnel_type"}),
    "ShaderNodeBsdfPrincipled": ("principled_bsdf", {"distribution": "distribution",
                                                     "subsurface_method": "subsurface_method"}),
    "ShaderNodeBsdfRayPortal": ("ray_portal_bsdf", {}),
    "ShaderNodeBsdfRefraction": ("refraction_bsdf", {"distribution": "distribution"}),
    "ShaderNodeBsdfSheen": ("sheen_bsdf", {"distribution": "distribution"}),
    "ShaderNodeBsdfToon": ("toon_bsdf", {"component": "component"}),
    "ShaderNodeBsdfTranslucent": ("translucent_bsdf", {}),
    "ShaderNodeBsdfTransparent": ("transparent_bsdf", {}),
    "ShaderNodeBump": ("bump", {"invert": "invert"}),
    "ShaderNodeCameraData": ("camera_info", {}),
    "ShaderNodeClamp": ("clamp", {"clamp_type": "clamp_type"}),
    "ShaderNodeCombineColor": ("combine_color", {"color_type": "mode"}),
    "ShaderNodeCombineXYZ": ("combine_xyz", {}),
    "ShaderNodeDisplacement": ("displacement", {"space": "space"}),
    "ShaderNodeEmission": ("emission", {}),
    "ShaderNodeFresnel": ("fresnel", {}),
    "ShaderNodeGamma": ("gamma", {}),
    "ShaderNodeHairInfo": ("hair_info", {}),
    "ShaderNodeHoldout": ("holdout", {}),
    "ShaderNodeHueSaturation": ("hsv", {}),
    "ShaderNodeInvert": ("invert", {}),
    "ShaderNodeLayerWeight": ("layer_weight", {}),
    "ShaderNodeLightFalloff": ("light_falloff", {}),
    "ShaderNodeLightPath": ("light_path", {}),
    "ShaderNodeMapping": ("mapping", {"mapping_type": "vector_type"}),
    "ShaderNodeMath": ("math", {"math_type": "operation", "use_clamp": "use_clamp"}),
    "ShaderNodeMixRGB": ("mix", {"mix_type": "blend_type", "use_clamp": "use_clamp"}),
    "ShaderNodeMixShader": ("mix_closure", {}),
    "ShaderNodeNewGeometry": ("geometry", {}),
    "ShaderNodeNormal": ("normal", {}),
    "ShaderNodeNormalMap": ("normal_map", {"space": "space", "attribute": "uv_map", "convention": "convention",
                                           "base": "base"}),
    "ShaderNodeObjectInfo": ("object_info", {}),
    "ShaderNodeParticleInfo": ("particle_info", {}),
    "ShaderNodePointInfo": ("point_info", {}),
    "ShaderNodeRGB": ("color", {}),
    "ShaderNodeRGBToBW": ("rgb_to_bw", {}),
    "ShaderNodeSeparateColor": ("separate_color", {"color_type": "mode"}),
    "ShaderNodeSeparateXYZ": ("separate_xyz", {}),
    "ShaderNodeSubsurfaceScattering": ("subsurface_scattering", {"method": "falloff"}),
    "ShaderNodeTangent": ("tangent", {"direction_type": "direction_type", "axis": "axis", "attribute": "uv_map"}),
    "ShaderNodeTexBrick": ("brick_texture", {"offset": "offset", "offset_frequency": "offset_frequency",
                                             "squash": "squash", "squash_frequency": "squash_frequency"}),
    "ShaderNodeTexChecker": ("checker_texture", {}),
    "ShaderNodeTexCoord": ("texture_coordinate", {"from_dupli": "from_instancer"}),
    "ShaderNodeTexEnvironment": ("environment_texture", {"projection": "projection",
                                                         "interpolation": "interpolation"}),
    "ShaderNodeTexGabor": ("gabor_texture", {"type": "gabor_type"}),
    "ShaderNodeTexGradient": ("gradient_texture", {"gradient_type": "gradient_type"}),
    "ShaderNodeTexImage": ("image_texture", {"projection": "projection", "interpolation": "interpolation",
                                             "extension": "extension", "projection_blend": "projection_blend"}),
    "ShaderNodeTexMagic": ("magic_texture", {"depth": "turbulence_depth"}),
    "ShaderNodeTexNoise": ("noise_texture", {"dimensions": "noise_dimensions", "type": "noise_type",
                                             "use_normalize": "normalize"}),
    "ShaderNodeTexSky": ("sky_texture", {"sky_type": "sky_type", "sun_disc": "sun_disc", "sun_size": "sun_size",
                                         "sun_intensity": "sun_intensity", "sun_elevation": "sun_elevation",
                                         "sun_rotation": "sun_rotation", "altitude": "altitude",
                                         "air_density": "air_density", "aerosol_density": "aerosol_density",
                                         "ozone_density": "ozone_density", "sun_direction": "sun_direction",
                                         "turbidity": "turbidity", "ground_albedo": "ground_albedo"}),
    "ShaderNodeTexVoronoi": ("voronoi_texture", {"dimensions": "voronoi_dimensions", "metric": "distance",
                                                 "feature": "feature", "use_normalize": "normalize"}),
    "ShaderNodeTexWave": ("wave_texture", {"wave_type": "wave_type", "bands_direction": "bands_direction",
                                           "rings_direction": "rings_direction", "profile": "wave_profile"}),
    "ShaderNodeTexWhiteNoise": ("white_noise_texture", {"dimensions": "noise_dimensions"}),
    "ShaderNodeUVMap": ("uvmap", {"attribute": "uv_map", "from_dupli": "from_instancer"}),
    "ShaderNodeValToRGB": ("rgb_ramp", {}),
    "ShaderNodeValue": ("value", {}),
    "ShaderNodeVectorDisplacement": ("vector_displacement", {"space": "space"}),
    "ShaderNodeVectorMath": ("vector_math", {"math_type": "operation"}),
    "ShaderNodeVectorRotate": ("vector_rotate", {"rotate_type": "rotation_type", "invert": "invert"}),
    "ShaderNodeVectorTransform": ("vector_transform", {"transform_type": "vector_type",
                                                       "convert_from": "convert_from", "convert_to": "convert_to"}),
    "ShaderNodeVertexColor": ("vertex_color", {"layer_name": "layer_name"}),
    "ShaderNodeVolumeAbsorption": ("absorption_volume", {}),
    "ShaderNodeVolumeCoefficients": ("volume_coefficients", {"phase": "phase"}),
    "ShaderNodeVolumeInfo": ("volume_info", {}),
    "ShaderNodeVolumePrincipled": ("principled_volume", {}),
    "ShaderNodeVolumeScatter": ("scatter_volume", {"phase": "phase"}),
    "ShaderNodeWavelength": ("wavelength", {}),
    "ShaderNodeWireframe": ("wireframe", {"use_pixel_size": "use_pixel_size"}),
}

# Nodes that only matter to other renderers or to outputs Bicycles does not
# write: left out without a warning.
IGNORED = {"NodeFrame", "ShaderNodeOutputLineStyle", "ShaderNodeUVAlongStroke", "ShaderNodeOutputLight",
           "ShaderNodeOutputAOV"}


def _cycles_type(node, warnings, owner):
    """Cycles node type and parameters of a Blender node, or None."""
    idname = node.bl_idname
    if idname == "ShaderNodeMix":
        dt = node.data_type
        if dt == 'FLOAT':
            return "mix_float", {"use_clamp": node.clamp_factor}
        if dt == 'VECTOR':
            t = "mix_vector_non_uniform" if node.factor_mode == 'NON_UNIFORM' else "mix_vector"
            return t, {"use_clamp": node.clamp_factor}
        if dt == 'RGBA':
            return "mix_color", {"blend_type": node.blend_type, "use_clamp": node.clamp_factor,
                                 "use_clamp_result": node.clamp_result}
        warnings.append("%s: Mix node %s mixes %s, which Bicycles does not render: left out"
                        % (owner, node.name, dt.lower()))
        return None
    if idname == "ShaderNodeMapRange":
        if node.data_type == 'FLOAT_VECTOR':
            return "vector_map_range", {"range_type": node.interpolation_type, "use_clamp": node.clamp}
        return "map_range", {"range_type": node.interpolation_type, "clamp": node.clamp}
    entry = NODES.get(idname)
    if entry is None:
        warnings.append("%s: node %s (%s) is not supported by Bicycles yet: left out"
                        % (owner, node.name, idname))
        return None
    ctype, props = entry
    params = {member: getattr(node, prop) for member, prop in props.items()}
    if idname == "ShaderNodeAttribute" and node.attribute_type != 'GEOMETRY':
        warnings.append("%s: Attribute node %s reads a %s attribute; Bicycles reads geometry attributes only"
                        % (owner, node.name, node.attribute_type.lower().replace("_", " ")))
    elif idname in {"ShaderNodeRGB", "ShaderNodeValue"}:
        v = node.outputs[0].default_value
        params["value"] = tuple(v[:3]) if idname == "ShaderNodeRGB" else float(v)
    elif idname == "ShaderNodeNormal":
        params["direction"] = tuple(node.outputs[0].default_value)
    elif idname == "ShaderNodeValToRGB":
        _ramp(node, params)
    elif idname in {"ShaderNodeTexImage", "ShaderNodeTexEnvironment"}:
        params.update(_image_params(node.image, node, warnings, owner))
    elif idname == "ShaderNodeTexCoord" and node.object is not None:
        warnings.append("%s: Texture Coordinate node %s takes its object coordinates from %s; Bicycles uses "
                        "the shaded object's own" % (owner, node.name, node.object.name))
    _tex_mapping(node, params)
    return ctype, params


def _socket_value(sock):
    if not hasattr(sock, "default_value"):
        return None
    v = sock.default_value
    if isinstance(v, (bool, int, float, str)):
        return v
    try:
        return tuple(float(x) for x in v)
    except TypeError:
        return None


class _Flattener:
    """Walks a node tree and its groups into one list of nodes and links. A
    context is the tuple of group nodes entered, outermost first."""

    def __init__(self, owner, warnings):
        self.owner = owner
        self.warnings = warnings
        self.nodes = []
        self.index = {}  # (group node names, node name) -> graph node index, None when left out
        self.links = []

    def node_index(self, ctx, node):
        """Graph index of a Blender node in a context, adding it and what feeds
        it on first use."""
        key = (tuple(g.name for g in ctx), node.name)
        if key in self.index:
            return self.index[key]
        self.index[key] = None
        r = _cycles_type(node, self.warnings, self.owner)
        if r is None:
            return None
        ctype, params = r
        g = {"type": ctype, "name": node.name, "params": params, "inputs": []}
        idx = len(self.nodes)
        self.nodes.append(g)
        self.index[key] = idx
        for sock in node.inputs:
            if not sock.enabled:
                continue
            src = self.source(ctx, sock)
            if src is not None and src[0] == "link":
                self.links.append((src[1], src[2], idx, sock.identifier))
                continue
            value = src[1] if src is not None else _socket_value(sock)
            if value is not None and sock.type not in {'SHADER', 'CUSTOM'}:
                g["inputs"].append((sock.identifier, sock.name, value))
        return idx

    def source(self, ctx, sock):
        """What feeds an input socket: ("link", node index, output identifier),
        ("value", value) for a group socket left unlinked, or None."""
        for _ in range(1024):
            links = [l for l in sock.links if l.is_valid and not l.is_muted] if sock.is_linked else []
            if not links:
                return None
            node, out = links[0].from_node, links[0].from_socket
            if node.bl_idname == "NodeReroute":
                sock = node.inputs[0]
                continue
            if node.mute:
                passed = [l for l in node.internal_links if l.to_socket == out]
                if not passed:
                    return None
                sock = passed[0].from_socket
                continue
            if node.bl_idname == "NodeGroupInput":
                if not ctx:
                    return None
                group_node, ctx = ctx[-1], ctx[:-1]
                i = list(node.outputs).index(out)
                if i >= len(group_node.inputs):
                    return None
                sock = group_node.inputs[i]
                if not sock.is_linked:
                    v = _socket_value(sock)
                    return ("value", v) if v is not None else None
                continue
            if node.bl_idname == "ShaderNodeGroup":
                tree = node.node_tree
                if tree is None:
                    return None
                if len(ctx) >= 32:
                    self.warnings.append("%s: node groups nested more than 32 deep: left out" % self.owner)
                    return None
                outputs = [n for n in tree.nodes if n.bl_idname == "NodeGroupOutput"]
                active = [n for n in outputs if n.is_active_output] or outputs
                if not active:
                    return None
                i = [s.identifier for s in node.outputs].index(out.identifier)
                if i >= len(active[0].inputs):
                    return None
                sock = active[0].inputs[i]
                ctx = ctx + (node,)
                if not sock.is_linked:
                    v = _socket_value(sock)
                    return ("value", v) if v is not None else None
                continue
            idx = self.node_index(ctx, node)
            return ("link", idx, out.identifier) if idx is not None else None
        self.warnings.append("%s: links too long to follow: left out" % self.owner)
        return None


def graph_from_tree(tree, owner, kind, warnings):
    """The graph of a material ('MATERIAL') or world ('WORLD') node tree. A
    tree without an active Cycles output renders black, as in Cycles."""
    output = tree.get_output_node('CYCLES')
    if output is None:
        warnings.append("%s has no active output node: it renders black" % owner)
        return {"name": owner, "nodes": [], "links": [], "outputs": []}
    f = _Flattener(owner, warnings)
    outputs = []
    names = ("Surface", "Volume", "Displacement") if kind == 'MATERIAL' else ("Surface", "Volume")
    for name in names:
        sock = output.inputs.get(name)
        if sock is None:
            continue
        src = f.source((), sock)
        if src is not None and src[0] == "link":
            outputs.append((src[1], src[2], name))
    return {"name": owner, "nodes": f.nodes, "links": f.links, "outputs": outputs}


def material_graph(mat, warnings):
    """Graph of a material, or None for a material without nodes (the flat
    description is used then)."""
    tree = getattr(mat, "node_tree", None)
    if mat is None or tree is None:
        return None
    g = graph_from_tree(tree, "Material %s" % mat.name, 'MATERIAL', warnings)
    g["displacement_method"] = getattr(mat, "displacement_method", "BUMP")
    return g


def world_graph(world, warnings):
    tree = getattr(world, "node_tree", None)
    if world is None or tree is None:
        return None
    return graph_from_tree(tree, "World %s" % world.name, 'WORLD', warnings)


def graph_uses(graph, types):
    return any(n["type"] in types for n in graph["nodes"]) if graph else False
