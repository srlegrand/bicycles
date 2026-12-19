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

import atexit
import hashlib
import os
import shutil
import tempfile
import threading

import bpy
import numpy as np

RAMP_TABLE_SIZE = 256

# Attribute node types other than Geometry, as Blender's Cycles prefixes their
# attribute names. View Layer attributes are looked up while the graph is read
# and their links replaced by values (layer_attribute_value), as Blender's
# Cycles folds them.
ATTRIBUTE_PREFIXES = {'OBJECT': "\x01object:", 'INSTANCER': "\x01instancer:"}
FLT_MAX = 3.4028234663852886e38

# File name extensions of Blender's image file formats, for packed images
# whose file name has none.
FORMAT_EXTENSIONS = {"PNG": ".png", "JPEG": ".jpg", "OPEN_EXR": ".exr", "OPEN_EXR_MULTILAYER": ".exr",
                     "HDR": ".hdr", "TIFF": ".tif", "TARGA": ".tga", "TARGA_RAW": ".tga", "BMP": ".bmp",
                     "WEBP": ".webp", "JPEG2000": ".jp2", "CINEON": ".cin", "DPX": ".dpx", "IRIS": ".rgb"}


class ImageFiles:
    """Image files for images Blender holds in memory: packed images (their
    packed file, as it was packed) and generated images (their pixels). Bicycles
    reads images from files, so these are written into a folder of their own,
    once per render, and the folder is deleted when the render ends, also after
    a cancel or an error."""

    def __init__(self, parent=None):
        self.parent = parent
        self.dir = None
        self.written = {}  # key -> (path, tiles) or None when it could not be written

    def folder(self):
        if self.dir is None:
            parent = self.parent or bpy.app.tempdir or None
            self.dir = tempfile.mkdtemp(prefix="bicycles_images_", dir=parent)
        return self.dir

    def cleanup(self):
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir = None
        self.written = {}


# The files of the render or viewport sync running now in this thread
# (begin_images): a final render syncs in Blender's render thread while a
# Rendered viewport syncs in the UI thread. Graphs read outside a render
# (tests, check_graph) use a folder deleted when Blender quits.
_local = threading.local()
_fallback_files = ImageFiles()
atexit.register(_fallback_files.cleanup)


def begin_images(parent=None):
    _local.files = ImageFiles(parent)
    return _local.files


def end_images(keep=False):
    """Ends this thread's files; deletes them unless `keep` (a viewport keeps
    them while its session renders, then calls cleanup itself)."""
    files = getattr(_local, "files", None)
    if files is not None and not keep:
        files.cleanup()
    _local.files = None


def begin_layer(scene, view_layer):
    """The scene and view layer View Layer attributes are looked up in while
    graphs are read in this thread."""
    _local.layer = (scene, view_layer)


def property_rgba(id_data, name):
    """An ID's custom property or RNA property `name` as RGBA, as Blender's
    find_property_rgba: a custom property of that name first, else the RNA
    path; a number or boolean as (v, v, v, 1), 1 to 4 numbers filling
    (0, 0, 0, 1). None when there is none or it is of another kind (text, a
    pointer, a boolean array, more than 4 numbers)."""
    if id_data is None or not name:
        return None
    try:
        keys = id_data.keys()
    except (TypeError, AttributeError, RuntimeError):
        keys = ()
    try:
        if name in keys:
            v = id_data[name]
        else:
            v = id_data.path_resolve(name)
    except (ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return None
    if isinstance(v, bool):
        f = 1.0 if v else 0.0
        return (f, f, f, 1.0)
    if isinstance(v, (int, float)):
        f = float(v)
        return (f, f, f, 1.0)
    if isinstance(v, (str, bytes)):
        return None
    try:
        items = list(v)
    except TypeError:
        return None
    if not 0 < len(items) <= 4 or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in items):
        return None
    r = [0.0, 0.0, 0.0, 1.0]
    r[:len(items)] = [float(x) for x in items]
    return tuple(r)


def layer_attribute_value(name, out, sink):
    """What a View Layer attribute's output gives the input `sink`, as Blender's
    Cycles folds it: the attribute looked up in the view layer, the scene,
    then the world ((0, 0, 0, 0) when none has it); its Fac a float output
    of the average of the colour, Alpha the alpha; a float input reads the
    float, a colour or vector input the colour (the Fac's float three times).
    None for any other input."""
    scene, view_layer = getattr(_local, "layer", (None, None))
    if scene is None:
        scene = bpy.context.scene
        view_layer = bpy.context.view_layer
    value = None
    if view_layer is not None:
        value = property_rgba(view_layer, name)
    if value is None and scene is not None:
        value = property_rgba(scene, name)
    if value is None and scene is not None and scene.world is not None:
        value = property_rgba(scene.world, name)
    if value is None:
        value = (0.0, 0.0, 0.0, 0.0)
    avg = (value[0] + value[1] + value[2]) / 3.0
    if out.type == 'VALUE':
        f = value[3] if out.name == "Alpha" else avg
        f3 = (f, f, f)
    else:
        f, f3 = avg, tuple(value[:3])
    if sink.type == 'VALUE':
        return f
    if sink.type == 'RGBA':
        return f3 + (1.0,)
    if sink.type == 'VECTOR':
        return f3
    return None


def _current_files():
    files = getattr(_local, "files", None)
    return files if files is not None else _fallback_files


def _write_bytes(path, data):
    part = path + ".part"
    with open(part, "wb") as f:
        f.write(data)
    os.replace(part, path)


def _packed_file(image, files):
    """(path, tiles) of a packed image written out as it was packed: one file,
    or one per UDIM tile with <UDIM> in the path."""
    ext = os.path.splitext(image.filepath_raw or image.filepath)[1].lower() or \
        FORMAT_EXTENSIONS.get(image.file_format, "")
    if image.source == 'TILED':
        parts = [(pf.tile_number, pf.packed_file.data) for pf in image.packed_files if pf.packed_file is not None]
        h = hashlib.sha1()
        for number, data in parts:
            h.update(b"%d:" % number)
            h.update(data)
        folder = os.path.join(files.folder(), h.hexdigest()[:20])
        os.makedirs(folder, exist_ok=True)
        for number, data in parts:
            path = os.path.join(folder, "tile.%d%s" % (number, ext))
            if not os.path.isfile(path):
                _write_bytes(path, data)
        return os.path.join(folder, "tile.<UDIM>" + ext), [n for n, _ in parts]
    data = image.packed_file.data
    path = os.path.join(files.folder(), hashlib.sha1(data).hexdigest()[:20] + ext)
    if not os.path.isfile(path):
        _write_bytes(path, data)
    return path, None


def _available_bytes():
    """RAM free for new allocations (MemAvailable, less the cgroup's use when
    it has a limit), or None when it cannot be read."""
    avail = None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    try:
        with open("/sys/fs/cgroup/memory.max") as f:
            limit = f.read().strip()
        with open("/sys/fs/cgroup/memory.current") as f:
            used = int(f.read().strip())
        if limit != "max" and avail is not None:
            avail = min(avail, int(limit) - used)
    except (OSError, ValueError):
        pass
    return avail


def _generated_file(image, files):
    """Path of a generated image's pixels written to a file: 8 bit PNG for a
    byte image (straight alpha, in its colour space), float EXR for a float
    image (scene linear, alpha premultiplied, as Blender keeps it)."""
    import OpenImageIO as oiio  # Blender's own
    w, h = image.size
    c = image.channels
    if w <= 0 or h <= 0 or c not in (1, 3, 4):
        raise ValueError("it has no pixels")
    # The pixels are copied once as floats (and once more as bytes): check
    # they fit before asking for them, rather than be killed for it.
    need = w * h * c * (4 if image.is_float else 5)
    avail = _available_bytes()
    if avail is not None and need > avail // 2:
        raise MemoryError("its %d x %d pixels need %d MB, more than half the %d MB of RAM free"
                          % (w, h, need >> 20, avail >> 20))
    px = np.empty(w * h * c, dtype=np.float32)
    image.pixels.foreach_get(px)
    px = np.ascontiguousarray(px.reshape(h, w, c)[::-1])  # Blender keeps the bottom row first
    if image.is_float:
        if c == 4 and image.alpha_mode == 'STRAIGHT':
            px[..., :3] *= px[..., 3:4]  # As Blender's Cycles shows them: premultiplied
        ext, fmt, data = ".exr", oiio.FLOAT, px
    else:
        ext, fmt, data = ".png", oiio.UINT8, np.clip(np.rint(px * 255.0), 0, 255).astype(np.uint8)
    path = os.path.join(files.folder(), hashlib.sha1(
        ("%s|%s|%d|%d" % (image.name, image.library.filepath if image.library else "", w, h)).encode()
    ).hexdigest()[:20] + ext)
    spec = oiio.ImageSpec(w, h, c, fmt)
    if ext == ".exr":
        spec.attribute("compression", "zip")
    else:
        spec.attribute("oiio:UnassociatedAlpha", 1)  # the bytes are straight alpha: write them as they are
    out = oiio.ImageOutput.create(path)
    if out is None:
        raise OSError(oiio.geterror() or "no image writer")
    try:
        if not out.open(path, spec) or not out.write_image(data):
            raise OSError(out.geterror() or "write failed")
    finally:
        out.close()
    return path


def _memory_image(image, p, warnings, owner):
    """Sets the file of a packed or generated image in p, or warns and leaves
    no file (it then renders as a missing image)."""
    files = _current_files()
    key = (image.name, image.library.filepath if image.library else "")
    if key not in files.written:
        what = "packed" if image.packed_file is not None or len(image.packed_files) else "generated"
        try:
            if what == "packed":
                files.written[key] = _packed_file(image, files)
            else:
                files.written[key] = (_generated_file(image, files), None)
        except (OSError, ValueError, MemoryError, ImportError) as e:
            files.written[key] = None
            warnings.append("%s: %s image %s could not be written for Bicycles (%s): it renders as a missing "
                            "image" % (owner, what, image.name, e))
    r = files.written[key]
    if r is None:
        p["filename"] = ""
        return
    path, tiles = r
    p["filename"] = path
    if tiles is not None:
        p["tiles"] = np.array(tiles, dtype=np.int32)
    if image.is_float and image.source == 'GENERATED':
        p["colorspace"] = "data" if image.colorspace_settings.is_data else "scene_linear"
        p["alpha_type"] = {"NONE": "ignore", "CHANNEL_PACKED": "channel_packed"}.get(image.alpha_mode,
                                                                                    "associated")


def _image_params(image, node, warnings, owner):
    """Filename, colour space, alpha and UDIM tiles of an image node, or a
    warning and no file (Cycles then renders the missing image colour)."""
    p = {}
    if image is None:
        return p
    p["colorspace"] = "data" if image.colorspace_settings.is_data else image.colorspace_settings.name
    p["alpha_type"] = {"STRAIGHT": "unassociated", "PREMUL": "associated", "CHANNEL_PACKED": "channel_packed",
                       "NONE": "ignore"}.get(image.alpha_mode, "auto")
    packed = image.packed_file is not None or (image.source == 'TILED' and len(image.packed_files) > 0)
    if (packed and image.source in {'FILE', 'TILED'}) or image.source == 'GENERATED':
        _memory_image(image, p, warnings, owner)
        return p
    if packed or image.source not in {'FILE', 'TILED'}:
        warnings.append("%s: image %s is %s, which Bicycles does not read yet: it renders as a missing "
                        "image" % (owner, image.name, ("a packed " if packed else "a ") + image.source.lower()))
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


# Blender curve node: (Cycles member holding the table, curves used for the range).
CURVES = {"ShaderNodeRGBCurve": ("curves", 4), "ShaderNodeVectorCurve": ("curves", 3),
          "ShaderNodeFloatCurve": ("curve", 1)}


def _curves(node, p):
    """Tables of an RGB, Vector or Float Curves node, as Blender's Cycles makes
    them: RAMP_TABLE_SIZE samples over the x range of the curves' end points;
    RGB curves are each channel's curve of the combined curve."""
    member, n = CURVES[node.bl_idname]
    m = node.mapping
    m.initialize()  # evaluate() needs the curve tables
    curves = [m.curves[i] for i in range(n)]
    lo, hi = FLT_MAX, -FLT_MAX
    for c in curves:
        pts = c.points
        lo = min(lo, pts[0].location[0])
        hi = max(hi, pts[len(pts) - 1].location[0])
    rng = np.float32(hi) - np.float32(lo)
    ts = [float(np.float32(lo) + np.float32(i) / np.float32(RAMP_TABLE_SIZE - 1) * rng)
          for i in range(RAMP_TABLE_SIZE)]
    if n == 1:
        table = np.array([m.evaluate(curves[0], t) for t in ts], dtype=np.float32)
    elif n == 4:
        r, g, b, c = curves
        table = np.array([(m.evaluate(r, m.evaluate(c, t)), m.evaluate(g, m.evaluate(c, t)),
                           m.evaluate(b, m.evaluate(c, t))) for t in ts], dtype=np.float32).reshape(-1)
    else:
        table = np.array([(m.evaluate(curves[0], t), m.evaluate(curves[1], t), m.evaluate(curves[2], t))
                          for t in ts], dtype=np.float32).reshape(-1)
    p[member] = table
    p["min_x"] = float(lo)
    p["max_x"] = float(hi)
    p["extrapolate"] = m.extend == 'EXTRAPOLATED'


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
    "ShaderNodeFloatCurve": ("float_curve", {}),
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
    "ShaderNodeRGBCurve": ("rgb_curves", {}),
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
    "ShaderNodeVectorCurve": ("vector_curves", {}),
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
    # Writes its Color or Value into the view layer's shader AOV of the same
    # name (graph_from_tree adds every one in the tree, linked or not).
    "ShaderNodeOutputAOV": ("aov_output", {"name": "aov_name"}),
}

# Nodes that only matter to other renderers or to outputs Bicycles does not
# write: left out without a warning.
IGNORED = {"NodeFrame", "ShaderNodeOutputLineStyle", "ShaderNodeUVAlongStroke", "ShaderNodeOutputLight"}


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
    if idname == "ShaderNodeAttribute" and node.attribute_type in ATTRIBUTE_PREFIXES:
        # Object and Instancer attributes, as Blender's Cycles names them: the
        # sync gives each object their values (sync.object_attributes).
        params["attribute"] = ATTRIBUTE_PREFIXES[node.attribute_type] + node.attribute_name
    elif idname in {"ShaderNodeRGB", "ShaderNodeValue"}:
        v = node.outputs[0].default_value
        params["value"] = tuple(v[:3]) if idname == "ShaderNodeRGB" else float(v)
    elif idname == "ShaderNodeNormal":
        params["direction"] = tuple(node.outputs[0].default_value)
    elif idname == "ShaderNodeValToRGB":
        _ramp(node, params)
    elif idname in CURVES:
        _curves(node, params)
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
        ("value", value) for a group socket left unlinked or a View Layer
        attribute, or None."""
        sink = sock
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
            if node.bl_idname == "ShaderNodeAttribute" and node.attribute_type == 'VIEW_LAYER':
                v = layer_attribute_value(node.attribute_name, out, sink)
                return ("value", v) if v is not None else None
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
    _aov_outputs(f, tree, ())
    return {"name": owner, "nodes": f.nodes, "links": f.links, "outputs": outputs}


def _aov_outputs(f, tree, ctx):
    """Adds every AOV Output node of a tree and of the node groups in it, as
    Blender's Cycles does: they write their AOV whether or not anything links
    them to the output. Muted ones are left out."""
    for node in tree.nodes:
        if node.mute:
            continue
        if node.bl_idname == "ShaderNodeOutputAOV":
            f.node_index(ctx, node)
        elif node.bl_idname == "ShaderNodeGroup" and node.node_tree is not None:
            if len(ctx) >= 32:
                f.warnings.append("%s: node groups nested more than 32 deep: left out" % f.owner)
                continue
            _aov_outputs(f, node.node_tree, ctx + (node,))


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
