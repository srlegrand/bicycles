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
    ("use_pass_shadow_catcher", "bicycles", "Shadow Catcher", "RGB", 'COLOR', "shadow_catcher"),
)

# Blender's falloff of the mist pass, as Blender's Cycles turns it into a power.
MIST_FALLOFF = {'QUADRATIC': 2.0, 'LINEAR': 1.0, 'INVERSE_QUADRATIC': 0.5}


# Cryptomatte, as Blender's Cycles: view layer switch, the Cycles type the
# module renders, and the prefix of its passes ("CryptoObject00" and on) and of
# the layer named in the image metadata.
CRYPTOMATTE = (
    ("use_pass_cryptomatte_object", "object", "CryptoObject"),
    ("use_pass_cryptomatte_material", "material", "CryptoMaterial"),
    ("use_pass_cryptomatte_asset", "asset", "CryptoAsset"),
)


def cryptomatte_layers(view_layer):
    """RGBA passes per Cryptomatte type: Blender's Levels (ID and weight pairs)
    as Blender's Cycles turns them into passes, two pairs per pass, 8 at most."""
    levels = int(getattr(view_layer, "pass_cryptomatte_depth", 6))
    return (min(16, max(levels, 0)) + 1) // 2


def cryptomatte(view_layer):
    """The Cryptomatte types the view layer asks for, as (type, prefix)."""
    for prop, kind, prefix in CRYPTOMATTE:
        if getattr(view_layer, prop, False):
            yield kind, prefix


def cryptomatte_passes(view_layer):
    """Blender pass names of the Cryptomatte passes, with their type."""
    layers = cryptomatte_layers(view_layer)
    for kind, prefix in cryptomatte(view_layer):
        for i in range(layers):
            yield "%s%02d" % (prefix, i), kind


def murmur3_32(data, seed=0):
    """MurmurHash3 x86 32-bit, as Cycles' util_murmur_hash3."""
    data = bytes(data)
    c1, c2 = 0xcc9e2d51, 0x1b873593
    h = seed & 0xffffffff
    n = len(data) // 4
    for i in range(n):
        k = int.from_bytes(data[4 * i:4 * i + 4], "little")
        k = (k * c1) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        k = (k * c2) & 0xffffffff
        h ^= k
        h = ((h << 13) | (h >> 19)) & 0xffffffff
        h = (h * 5 + 0xe6546b64) & 0xffffffff
    tail = data[4 * n:]
    k = 0
    if len(tail) >= 3:
        k ^= tail[2] << 16
    if len(tail) >= 2:
        k ^= tail[1] << 8
    if len(tail) >= 1:
        k ^= tail[0]
        k = (k * c1) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        k = (k * c2) & 0xffffffff
        h ^= k
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85ebca6b) & 0xffffffff
    h ^= h >> 13
    h = (h * 0xc2b2ae35) & 0xffffffff
    h ^= h >> 16
    return h


def cryptomatte_metadata(view_layer_name, view_layer, manifests):
    """The Cryptomatte layers' metadata, as Blender's Cycles writes it:
    cryptomatte/<7 hex digits of the layer name's hash>/name, hash, conversion
    and manifest."""
    fields = {}
    for kind, prefix in cryptomatte(view_layer):
        name = "%s.%s" % (view_layer_name, prefix)
        key = "cryptomatte/%s/" % ("%08x" % murmur3_32(name.encode("utf-8")))[:7]
        fields[key + "name"] = name
        fields[key + "hash"] = "MurmurHash3_32"
        fields[key + "conversion"] = "uint32_to_float32"
        fields[key + "manifest"] = manifests.get(kind, "{}")
    return fields


def enabled(view_layer):
    """The passes besides Combined, Cryptomatte and light groups that the view
    layer asks for, shader AOVs last, as Blender's Cycles lists them."""
    own = getattr(view_layer, "bicycles", None)
    for prop, owner, name, chans, kind, cycles_type in PASSES:
        settings = view_layer if owner == "layer" else own
        if settings is not None and getattr(settings, prop, False):
            yield name, chans, kind, cycles_type
    for aov in aovs(view_layer):
        yield aov


def aovs(view_layer):
    """Shader AOVs, as Blender's Cycles: one pass per valid AOV of the view
    layer, under its name, RGBA for a colour AOV and X for a value. An AOV
    whose name clashes with another pass is not valid (Blender says so in the
    Shader AOV panel) and is left out, as in Cycles."""
    for aov in getattr(view_layer, "aovs", ()):
        if not aov.is_valid:
            continue
        if aov.type == 'VALUE':
            yield aov.name, "X", 'VALUE', "aov_value"
        else:
            yield aov.name, "RGBA", 'COLOR', "aov_color"


def lightgroups(view_layer):
    """Names of the view layer's light groups."""
    return [lg.name for lg in getattr(view_layer, "lightgroups", ()) if lg.name]


def register_passes(engine, scene, view_layer):
    engine.register_pass(scene, view_layer, "Combined", 4, "RGBA", 'COLOR')
    for name, chans, kind, _ in enabled(view_layer):
        engine.register_pass(scene, view_layer, name, len(chans), chans, kind)
    for name, _ in cryptomatte_passes(view_layer):
        engine.register_pass(scene, view_layer, name, 4, "RGBA", 'COLOR')
    # Light groups, as Blender's Cycles: "Combined_<light group>", RGB.
    for group in lightgroups(view_layer):
        engine.register_pass(scene, view_layer, "Combined_%s" % group, 3, "RGB", 'COLOR')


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
    # same image), "motion_keys" (fur with 2 motion keys), "linear_curves"
    # (fur far from the camera as linear curves) and "strand_lod" (fewer,
    # wider strands), comma separated.
    degradation = res.get("degradation")
    if not degradation:
        degradation = "spill" if res.get("spilled_peak", 0) > 0 else "none"
    fields[prefix + "degradation"] = degradation
    # A Fur object instanced several times counts the strands of all its
    # instances under its name.
    totals = {}
    for i, f in enumerate(res.get("fur", [])):
        name = fur_names[i] if i < len(fur_names) else "fur%d" % i
        t = totals.setdefault(name, [0, 0, 0, 0])
        t[0] += int(f.get("rendered", 0))
        t[1] += int(f.get("dropped", 0))
        t[2] += int(f.get("linear", 0))
        t[3] += int(f.get("lod", 0))
    for name, (rendered, dropped, linear, lod) in totals.items():
        fields[prefix + "fur.%s.strands" % name] = str(rendered)
        fields[prefix + "fur.%s.dropped" % name] = str(dropped)
        fields[prefix + "fur.%s.linear" % name] = str(linear)
        # Strands the degradation ladder's strand LOD left out.
        fields[prefix + "fur.%s.lod" % name] = str(lod)
    return fields
