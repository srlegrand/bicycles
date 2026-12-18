# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Render passes of a view layer, as Blender's Cycles lists them, and the
metadata Bicycles writes into the render result (and so into EXR files)."""

# View layer switch, its owner ("layer" for Blender's own view layer
# settings, "bicycles" for the addon's), Blender's pass name, channels, channel
# type, and the Cycles pass type the module renders.
PASSES = (
    ("use_pass_z", "layer", "Depth", "Z", 'VALUE', "depth"),
    ("use_pass_mist", "layer", "Mist", "Z", 'VALUE', "mist"),
    ("use_pass_position", "layer", "Position", "XYZ", 'VECTOR', "position"),
    ("use_pass_normal", "layer", "Normal", "XYZ", 'VECTOR', "normal"),
    ("use_pass_vector", "layer", "Vector", "XYZW", 'VECTOR', "motion"),
    ("use_pass_uv", "layer", "UV", "UVA", 'VECTOR', "uv"),
    ("use_pass_object_index", "layer", "Object Index", "X", 'VALUE', "object_id"),
    ("use_pass_material_index", "layer", "Material Index", "X", 'VALUE', "material_id"),
    ("use_pass_diffuse_direct", "layer", "Diffuse Direct", "RGB", 'COLOR', "diffuse_direct"),
    ("use_pass_diffuse_indirect", "layer", "Diffuse Indirect", "RGB", 'COLOR', "diffuse_indirect"),
    ("use_pass_diffuse_color", "layer", "Diffuse Color", "RGB", 'COLOR', "diffuse_color"),
    ("use_pass_glossy_direct", "layer", "Glossy Direct", "RGB", 'COLOR', "glossy_direct"),
    ("use_pass_glossy_indirect", "layer", "Glossy Indirect", "RGB", 'COLOR', "glossy_indirect"),
    ("use_pass_glossy_color", "layer", "Glossy Color", "RGB", 'COLOR', "glossy_color"),
    ("use_pass_transmission_direct", "layer", "Transmission Direct", "RGB", 'COLOR', "transmission_direct"),
    ("use_pass_transmission_indirect", "layer", "Transmission Indirect", "RGB", 'COLOR',
     "transmission_indirect"),
    ("use_pass_transmission_color", "layer", "Transmission Color", "RGB", 'COLOR', "transmission_color"),
    ("use_pass_volume_direct", "bicycles", "Volume Direct", "RGB", 'COLOR', "volume_direct"),
    ("use_pass_volume_indirect", "bicycles", "Volume Indirect", "RGB", 'COLOR', "volume_indirect"),
    ("use_pass_emit", "layer", "Emission", "RGB", 'COLOR', "emission"),
    ("use_pass_environment", "layer", "Environment", "RGB", 'COLOR', "background"),
    ("use_pass_ambient_occlusion", "layer", "Ambient Occlusion", "RGB", 'COLOR', "ao"),
)

# Blender's falloff of the mist pass, as Blender's Cycles turns it into a power.
MIST_FALLOFF = {'QUADRATIC': 2.0, 'LINEAR': 1.0, 'INVERSE_QUADRATIC': 0.5}


def enabled(view_layer):
    """The passes besides Combined that the view layer asks for."""
    own = getattr(view_layer, "bicycles", None)
    for prop, owner, name, chans, kind, cycles_type in PASSES:
        settings = view_layer if owner == "layer" else own
        if settings is not None and getattr(settings, prop, False):
            yield name, chans, kind, cycles_type


def register_passes(engine, scene, view_layer):
    engine.register_pass(scene, view_layer, "Combined", 4, "RGBA", 'COLOR')
    for name, chans, kind, _ in enabled(view_layer):
        engine.register_pass(scene, view_layer, name, len(chans), chans, kind)


def unsupported(view_layer):
    """Passes the view layer asks for that Bicycles does not render yet."""
    names = []
    if getattr(view_layer, "use_pass_shadow", False):
        names.append("Shadow")
    for prop, name in (("use_pass_cryptomatte_object", "Cryptomatte Object"),
                       ("use_pass_cryptomatte_material", "Cryptomatte Material"),
                       ("use_pass_cryptomatte_asset", "Cryptomatte Asset")):
        if getattr(view_layer, prop, False):
            names.append(name)
    if len(getattr(view_layer, "aovs", ())):
        names.append("Shader AOVs")
    if len(getattr(view_layer, "lightgroups", ())):
        names.append("Light Groups")
    return names


def human_time(seconds):
    """As Cycles writes times into image metadata: MM:SS.cc or HH:MM:SS.cc."""
    seconds = max(seconds, 0.0)
    hours = int(seconds // 3600)
    minutes = int((seconds - hours * 3600) // 60)
    rest = seconds - hours * 3600 - minutes * 60
    if hours:
        return "%02d:%02d:%05.2f" % (hours, minutes, rest)
    return "%02d:%05.2f" % (minutes, rest)


def megabytes(n):
    return "%.2fM" % (n / (1024.0 * 1024.0))


def metadata(view_layer_name, res, module_version, fur_names=()):
    """Fields for the render result's metadata, as Blender's Cycles writes
    "cycles.<view layer>.samples" and the like. Blender writes them into EXR
    headers (and PNG text chunks) with the image."""
    prefix = "bicycles.%s." % view_layer_name
    fields = {
        "bicycles.version": module_version,
        prefix + "samples": str(res.get("samples", 0)),
        prefix + "total_time": human_time(res.get("time", 0.0)),
        prefix + "render_time": human_time(res.get("render_time", 0.0)),
        prefix + "memory_peak": megabytes(res.get("memory_peak", 0)),
        prefix + "memory_budget": megabytes(res.get("memory_budget", 0)),
        prefix + "spilled_peak": megabytes(res.get("spilled_peak", 0)),
    }
    # The rungs of the degradation ladder the render took to fit its memory
    # budget (plan item 2): "none", or "spill" (buffers on the scratch disk,
    # same image) and "motion_keys" (fur with 2 motion keys), comma separated.
    degradation = res.get("degradation")
    if not degradation:
        degradation = "spill" if res.get("spilled_peak", 0) > 0 else "none"
    fields[prefix + "degradation"] = degradation
    for i, f in enumerate(res.get("fur", [])):
        name = fur_names[i] if i < len(fur_names) else "fur%d" % i
        fields[prefix + "fur.%s.strands" % name] = str(f.get("rendered", 0))
        fields[prefix + "fur.%s.dropped" % name] = str(f.get("dropped", 0))
    return fields
