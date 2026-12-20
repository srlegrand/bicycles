# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Settings: render settings on the scene, fur settings on Empty objects."""

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)

# Volume settings' choices, as Blender's Cycles.
VOLUME_SAMPLING = (
    ('DISTANCE', "Distance", "Use distance sampling, best for dense volumes with lights far away"),
    ('EQUIANGULAR', "Equiangular", "Use equiangular sampling, best for volumes with low density with light inside "
                                   "or near the volume"),
    ('MULTIPLE_IMPORTANCE', "Multiple Importance", "Combine distance and equi-angular sampling for volumes where "
                                                   "neither method is ideal"))
VOLUME_INTERPOLATION = (
    ('LINEAR', "Linear", "Good smoothness and speed"),
    ('CUBIC', "Cubic", "Smoothed high quality interpolation, but slower"))


class BicyclesSceneSettings(bpy.types.PropertyGroup):
    samples: IntProperty(name="Samples", description="Samples per pixel", default=32, min=1, max=1 << 24,
                         soft_max=4096)
    # Sampling > Viewport, as Blender's Cycles: the Rendered viewport's own
    # samples and noise threshold.
    preview_samples: IntProperty(name="Viewport Samples", default=1024, min=1, max=1 << 24, soft_max=4096,
                                 description="Samples per pixel in the Rendered viewport")
    use_preview_adaptive_sampling: BoolProperty(
        name="Viewport Noise Threshold", default=True,
        description="Stop sampling a viewport pixel once its noise is below the threshold (as Cycles)")
    preview_adaptive_threshold: FloatProperty(
        name="Viewport Noise Threshold", default=0.1, min=0.0, max=1.0, precision=4,
        description="Noise level at which a viewport pixel stops sampling")
    motion_steps: IntProperty(
        name="Motion Steps", default=3, min=3, max=129,
        description="Times the scene is read across the shutter (odd; motion blur itself is "
                    "Blender's Output > Motion Blur switch and shutter)")
    threads: IntProperty(name="Threads", description="CPU threads, 0 for all", default=0, min=0, max=4096)
    seed: IntProperty(name="Seed", default=0, min=0)
    clamp_indirect: FloatProperty(name="Clamp Indirect", default=10.0, min=0.0,
                                  description="Largest indirect light sample, 0 for no clamping")
    use_adaptive_sampling: BoolProperty(
        name="Noise Threshold", default=True,
        description="Stop sampling a pixel once its noise is below the threshold (as Cycles)")
    adaptive_threshold: FloatProperty(name="Noise Threshold", default=0.01, min=0.0, max=1.0, precision=4,
                                      description="Noise level at which a pixel stops sampling")
    use_auto_tile: BoolProperty(
        name="Use Tiling", default=True,
        description="Render the image in tiles of the size below, one after the other, to save memory on "
                    "large images; finished tiles wait in a file in Blender's temporary directory (as Cycles)")
    tile_size: IntProperty(name="Tile Size", default=2048, min=8, max=65536, subtype='PIXEL',
                           description="Width and height of a tile")
    # Film > Transparent's settings, as Blender keeps them in Cycles' own scene
    # settings (Transparent itself is Blender's Render > Film switch).
    film_transparent_glass: BoolProperty(
        name="Transparent Glass", default=False,
        description="Render transmissive surfaces as transparent, for compositing glass over another "
                    "background (as Cycles)")
    film_transparent_roughness: FloatProperty(
        name="Roughness Threshold", default=0.1, min=0.0, max=1.0,
        description="For transparent transmission, keep surfaces with roughness above the threshold opaque")
    # Light Paths, with the names, limits and defaults of Blender's Cycles
    # (which differ from a bare Cycles scene's: 12 bounces, 4 diffuse, 4
    # glossy, 12 transmission, 0 volume, 8 transparent).
    max_bounces: IntProperty(name="Total", default=12, min=0, max=1024,
                             description="Total maximum number of bounces")
    diffuse_bounces: IntProperty(name="Diffuse", default=4, min=0, max=1024,
                                 description="Maximum number of diffuse reflection bounces, bounded by total maximum")
    glossy_bounces: IntProperty(name="Glossy", default=4, min=0, max=1024,
                                description="Maximum number of glossy reflection bounces, bounded by total maximum")
    transmission_bounces: IntProperty(
        name="Transmission", default=12, min=0, max=1024,
        description="Maximum number of transmission bounces, bounded by total maximum")
    volume_bounces: IntProperty(name="Volume", default=0, min=0, max=1024,
                                description="Maximum number of volumetric scattering events")
    transparent_max_bounces: IntProperty(
        name="Transparent", default=8, min=0, max=1024,
        description="Maximum number of transparent bounces. This is independent of maximum number of other bounces")
    min_light_bounces: IntProperty(
        name="Min Light Bounces", default=0, min=0, max=1024,
        description="Minimum number of light bounces. Setting this higher reduces noise in the first bounces, "
                    "but can also be less efficient for more complex geometry like curves and volumes")
    min_transparent_bounces: IntProperty(
        name="Min Transparent Bounces", default=0, min=0, max=1024,
        description="Minimum number of transparent bounces. Setting this higher reduces noise in the first "
                    "bounces, but can also be less efficient for more complex geometry like curves and volumes")
    sample_clamp_direct: FloatProperty(
        name="Clamp Direct", default=0.0, min=0.0, max=1e8,
        description="If non-zero, the maximum value for a direct sample, higher values will be scaled down to "
                    "avoid too much noise and slow convergence at the cost of accuracy")
    blur_glossy: FloatProperty(
        name="Filter Glossy", default=1.0, min=0.0, max=10.0,
        description="Adaptively blur glossy shaders after blurry bounces, to reduce noise at the cost of accuracy")
    caustics_reflective: BoolProperty(
        name="Reflective Caustics", default=True,
        description="Use reflective caustics, resulting in a brighter image (more noise but added realism)")
    caustics_refractive: BoolProperty(
        name="Refractive Caustics", default=True,
        description="Use refractive caustics, resulting in a brighter image (more noise but added realism)")
    use_fast_gi: BoolProperty(
        name="Fast GI Approximation", default=False,
        description="Approximate diffuse indirect light with background tinted ambient occlusion. This provides "
                    "fast alternative to full global illumination, for interactive viewport rendering or final "
                    "renders with reduced quality")
    fast_gi_method: EnumProperty(
        name="Fast GI Method", default='REPLACE',
        items=(('REPLACE', "Replace", "Replace global illumination with ambient occlusion after a specified "
                                      "number of bounces"),
               ('ADD', "Add", "Add ambient occlusion to diffuse surfaces")),
        description="Fast GI approximation method")
    # The Rendered viewport's own, as Blender's Cycles has it.
    ao_bounces: IntProperty(
        name="AO Bounces", default=1, min=0, max=1024,
        description="After this number of light bounces, use approximate global illumination. 0 disables this "
                    "feature")
    ao_bounces_render: IntProperty(
        name="AO Bounces Render", default=1, min=0, max=1024,
        description="After this number of light bounces, use approximate global illumination. 0 disables this "
                    "feature")
    use_light_tree: BoolProperty(
        name="Light Tree", default=True,
        description="Sample multiple lights more efficiently based on estimated contribution at every shading "
                    "point")
    light_sampling_threshold: FloatProperty(
        name="Light Threshold", default=0.01, min=0.0, max=1.0,
        description="Probabilistically terminate light samples when the light contribution is below this "
                    "threshold (more noise but faster rendering). Zero disables the test and never ignores lights")
    # Render > Volumes, as Blender's Cycles: Step Rate Render for final
    # renders, Viewport for the Rendered viewport.
    volume_biased: BoolProperty(
        name="Biased", default=False,
        description="Default volume rendering uses null scattering, which is unbiased and has less artifacts, "
                    "but could be noisier. Biased option uses ray marching, with controls for steps size and max "
                    "steps")
    volume_step_rate: FloatProperty(
        name="Step Rate", default=1.0, min=0.01, max=100.0, soft_min=0.1, soft_max=10.0, precision=2,
        description="Globally adjust detail for volume rendering, on top of automatically estimated step size. "
                    "Higher values reduce render time, lower values render with more detail")
    volume_preview_step_rate: FloatProperty(
        name="Step Rate", default=1.0, min=0.01, max=100.0, soft_min=0.1, soft_max=10.0, precision=2,
        description="Globally adjust detail for volume rendering, on top of automatically estimated step size. "
                    "Higher values reduce render time, lower values render with more detail")
    volume_max_steps: IntProperty(
        name="Max Steps", default=1024, min=2, max=65536,
        description="Maximum number of steps through the volume before giving up, to avoid extremely long render "
                    "times with big objects or small step sizes")
    use_layer_samples: EnumProperty(
        name="Layer Samples", default='USE',
        items=(('USE', "Use", "Per render layer number of samples override scene samples"),
               ('BOUNDED', "Bounded", "Bound per render layer number of samples by global samples"),
               ('IGNORE', "Ignore", "Ignore per render layer number of samples")),
        description="How to use per view layer sample settings")


def _poll_skin(self, obj):
    return obj.type == 'MESH'


class BicyclesFurSettings(bpy.types.PropertyGroup):
    enabled: BoolProperty(name="Fur", default=False,
                          description="This Empty is a Bicycles Fur object: a groom bound to a skin mesh at "
                                      "render time")
    filepath: StringProperty(
        name="Groom", subtype='FILE_PATH',
        description="Groom file. Test grooms from tools/bicycles/alab_export.py (.balb) are bound here with "
                    "the test-only closest-point binding; the USD groom reader waits for the binding schema")
    prim_path: StringProperty(name="Prim Path", description="Groom prim in a USD groom file")
    skin: PointerProperty(name="Skin", type=bpy.types.Object, poll=_poll_skin,
                          description="Mesh the groom is bound to. Without one the fur is left out with a "
                                      "warning")
    strand_step: IntProperty(name="Strand Step", default=1, min=1, max=1 << 20,
                             description="Keep every Nth strand, for quick looks")
    radius_scale: FloatProperty(name="Radius Scale", default=1.0, min=0.0)
    chunk: IntProperty(name="Strands per Chunk", default=500000, min=1000,
                       description="Strands per Bicycles hair node; each chunk has its own BVH")
    color: FloatVectorProperty(name="Colour", subtype='COLOR', size=3, default=(1.0, 1.0, 1.0), min=0.0,
                               description="Fur colour, times the groom's strand colours when it has them")
    roughness: FloatProperty(name="Roughness", default=1.0, min=0.0, max=1.0)
    material: PointerProperty(name="Material", type=bpy.types.Material,
                              description="Material of the fur, from its node tree (Principled Hair BSDF, "
                                          "Attribute strand_color, Hair Info and so on). Without one the fur "
                                          "takes Colour and Roughness")


class BicyclesViewLayerSettings(bpy.types.PropertyGroup):
    """Passes Blender keeps in Cycles' own view layer settings."""
    use_pass_volume_direct: BoolProperty(name="Volume Direct", default=False,
                                         description="Direct light scattered in volumes")
    use_pass_volume_indirect: BoolProperty(name="Volume Indirect", default=False,
                                           description="Indirect light scattered in volumes")
    use_pass_shadow_catcher: BoolProperty(
        name="Shadow Catcher", default=False,
        description="Pass containing shadows and light which is to be multiplied into backdrop (as Cycles: "
                    "Combined then leaves the shadow catchers out)")


class BicyclesWorldVisibility(bpy.types.PropertyGroup):
    """The world's Ray Visibility, as Blender keeps it in Cycles' own world
    settings."""
    camera: BoolProperty(name="Camera", default=True)
    diffuse: BoolProperty(name="Diffuse", default=True)
    glossy: BoolProperty(name="Glossy", default=True)
    transmission: BoolProperty(name="Transmission", default=True)
    scatter: BoolProperty(name="Volume Scatter", default=True)


class BicyclesWorldSettings(bpy.types.PropertyGroup):
    """The world's settings Blender keeps in Cycles' own world settings, with
    their names and defaults."""
    sampling_method: EnumProperty(
        name="Sampling Method", default='AUTOMATIC',
        items=(('NONE', "None", "Don't sample the background, faster but might cause noise for non-solid "
                                "backgrounds"),
               ('AUTOMATIC', "Auto", "Automatically try to determine the best setting"),
               ('MANUAL', "Manual", "Manually set the resolution of the sampling map, higher values are slower "
                                    "and require more memory but reduce noise")),
        description="How to sample the background light")
    sample_map_resolution: IntProperty(
        name="Map Resolution", default=1024, min=4, max=8192,
        description="Importance map size is resolution x resolution/2; higher values potentially produce less "
                    "noise, at the cost of memory and speed")
    max_bounces: IntProperty(name="Max Bounces", default=1024, min=0, max=1024,
                             description="Maximum number of bounces the background light will contribute to the "
                                         "render")
    is_caustics_light: BoolProperty(
        name="Shadow Caustics", default=False,
        description="Generate approximate caustics in shadows of refractive surfaces. Lights, caster and "
                    "receiver objects must have shadow caustics options set to enable this")
    use_shadows: BoolProperty(name="Shadows", default=True, description="Enable shadow casting from the world")
    volume_sampling: EnumProperty(
        name="Volume Sampling", default='EQUIANGULAR',
        items=VOLUME_SAMPLING, description="Sampling method to use for volumes")
    volume_interpolation: EnumProperty(
        name="Volume Interpolation", default='LINEAR',
        items=VOLUME_INTERPOLATION, description="Interpolation method to use for volumes")
    volume_step_size: FloatProperty(
        name="Step Size", default=1.0, min=0.0000001, max=100000.0, soft_min=0.1, soft_max=100.0, precision=4,
        description="Distance between volume shader samples when rendering the volume (lower values give more "
                    "accurate and detailed results, but also increased render time)")


class BicyclesMaterialSettings(bpy.types.PropertyGroup):
    """A material's settings Blender keeps in Cycles' own material settings,
    with their names and defaults (Displacement and Transparent Shadows are
    Blender's own material settings)."""
    emission_sampling: EnumProperty(
        name="Emission Sampling", default='AUTO',
        items=(('NONE', "None", "Do not use this surface as a light for sampling", 0),
               ('AUTO', "Auto", "Automatically determine if the surface should be treated as a light for sampling, "
                                "based on estimated emission intensity", 1),
               ('FRONT', "Front", "Treat only front side of the surface as a light, usually for closed meshes "
                                  "whose interior is not visible", 2),
               ('BACK', "Back", "Treat only back side of the surface as a light for sampling", 3),
               ('FRONT_BACK', "Front and Back", "Treat surface as a light for sampling, emitting from both the "
                                                "front and back side", 4)),
        description="Sampling strategy for emissive surfaces")
    use_bump_map_correction: BoolProperty(
        name="Bump Map Correction", default=True,
        description="Apply corrections to solve shadow terminator artifacts caused by bump mapping")
    volume_sampling: EnumProperty(
        name="Volume Sampling", default='MULTIPLE_IMPORTANCE',
        items=VOLUME_SAMPLING, description="Sampling method to use for volumes")
    volume_interpolation: EnumProperty(
        name="Volume Interpolation", default='LINEAR',
        items=VOLUME_INTERPOLATION, description="Interpolation method to use for smoke/fire volumes")
    volume_step_rate: FloatProperty(
        name="Step Rate", default=1.0, min=0.001, max=1000.0, soft_min=0.1, soft_max=10.0, precision=4,
        description="Scale the distance between volume shader samples when rendering the volume (lower values "
                    "give more accurate and detailed results, but also increased render time)")


class BicyclesLightSettings(bpy.types.PropertyGroup):
    """A light's settings Blender keeps in Cycles' own light settings, with
    their names and defaults."""
    max_bounces: IntProperty(name="Max Bounces", default=1024, min=0, max=1024,
                             description="Maximum number of bounces the light will contribute to the render")
    use_multiple_importance_sampling: BoolProperty(
        name="Multiple Importance", default=True,
        description="Use multiple importance sampling for the light, reduces noise for area lights and sharp "
                    "glossy materials")
    is_portal: BoolProperty(
        name="Portal", default=False,
        description="Use this area light to guide sampling of the background, note that this will make the "
                    "light invisible")
    is_caustics_light: BoolProperty(
        name="Shadow Caustics", default=False,
        description="Generate approximate caustics in shadows of refractive surfaces. Lights, caster and "
                    "receiver objects must have shadow caustics options set to enable this")


class BicyclesObjectSettings(bpy.types.PropertyGroup):
    """An object's settings Blender keeps in Cycles' own object settings, with
    their names and defaults (the shadow terminator offsets are Blender's
    own object settings)."""
    ao_distance: FloatProperty(
        name="AO Distance", default=0.0, min=0.0, subtype='DISTANCE',
        description="AO distance used for approximate global illumination (0 means use world setting)")
    is_caustics_caster: BoolProperty(
        name="Cast Shadow Caustics", default=False,
        description="With refractive materials, generate approximate caustics in shadows of this object. Up to "
                    "10 bounces inside this object are taken into account. Lights, caster and receiver objects "
                    "must have shadow caustics options set to enable this")
    is_caustics_receiver: BoolProperty(
        name="Receive Shadow Caustics", default=False,
        description="Receive approximate caustics from refractive materials in shadows on this object. Lights, "
                    "caster and receiver objects must have shadow caustics options set to enable this")


classes = [BicyclesSceneSettings, BicyclesFurSettings, BicyclesViewLayerSettings, BicyclesWorldVisibility,
           BicyclesWorldSettings, BicyclesMaterialSettings, BicyclesLightSettings, BicyclesObjectSettings]


def register():
    bpy.types.Scene.bicycles = PointerProperty(type=BicyclesSceneSettings)
    bpy.types.Object.bicycles_fur = PointerProperty(type=BicyclesFurSettings)
    bpy.types.ViewLayer.bicycles = PointerProperty(type=BicyclesViewLayerSettings)
    bpy.types.World.bicycles_visibility = PointerProperty(type=BicyclesWorldVisibility)
    bpy.types.World.bicycles = PointerProperty(type=BicyclesWorldSettings)
    bpy.types.Material.bicycles = PointerProperty(type=BicyclesMaterialSettings)
    bpy.types.Light.bicycles = PointerProperty(type=BicyclesLightSettings)
    bpy.types.Object.bicycles = PointerProperty(type=BicyclesObjectSettings)


def unregister():
    del bpy.types.Object.bicycles
    del bpy.types.Light.bicycles
    del bpy.types.Material.bicycles
    del bpy.types.World.bicycles
    del bpy.types.World.bicycles_visibility
    del bpy.types.ViewLayer.bicycles
    del bpy.types.Object.bicycles_fur
    del bpy.types.Scene.bicycles
