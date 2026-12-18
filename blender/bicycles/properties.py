# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Settings: render settings on the scene, fur settings on Empty objects."""

import bpy
from bpy.props import BoolProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty, StringProperty


class BicyclesSceneSettings(bpy.types.PropertyGroup):
    samples: IntProperty(name="Samples", description="Samples per pixel", default=32, min=1, max=1 << 24,
                         soft_max=4096)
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


classes = [BicyclesSceneSettings, BicyclesFurSettings, BicyclesViewLayerSettings, BicyclesWorldVisibility]


def register():
    bpy.types.Scene.bicycles = PointerProperty(type=BicyclesSceneSettings)
    bpy.types.Object.bicycles_fur = PointerProperty(type=BicyclesFurSettings)
    bpy.types.ViewLayer.bicycles = PointerProperty(type=BicyclesViewLayerSettings)
    bpy.types.World.bicycles_visibility = PointerProperty(type=BicyclesWorldVisibility)


def unregister():
    del bpy.types.World.bicycles_visibility
    del bpy.types.ViewLayer.bicycles
    del bpy.types.Object.bicycles_fur
    del bpy.types.Scene.bicycles
