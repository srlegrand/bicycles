# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Panels, preset menus and the Add Fur operator."""

import os

import bpy
from bl_operators.presets import AddPresetBase
from bl_ui.utils import PresetPanel
from bl_ui.properties_view_layer import ViewLayerAOVPanelHelper, ViewLayerLightgroupsPanelHelper

ENGINE = "BICYCLES"
# presets/bicycles/... next to this file: the presets the addon ships.
PRESETS_ROOT = os.path.dirname(os.path.abspath(__file__))


class BicyclesPanel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    COMPAT_ENGINES = {ENGINE}

    @classmethod
    def poll(cls, context):
        return context.engine in cls.COMPAT_ENGINES


def shipped_preset(path):
    """Whether a preset file is one of those the addon ships."""
    root = os.path.join(os.path.realpath(PRESETS_ROOT), "presets", "")
    return os.path.realpath(path).startswith(root)


class BicyclesPresetPanel(PresetPanel, bpy.types.Panel):
    """A preset menu in a panel's header, as Blender's Cycles has them. The
    presets the addon ships are in presets/bicycles/ next to this file;
    presets the user adds go to Blender's user presets folder
    (presets/bicycles/...)."""
    COMPAT_ENGINES = {ENGINE}
    preset_operator = "script.execute_preset"

    @staticmethod
    def post_cb(context, _filepath):
        # As Blender's Cycles: change a scene property Blender knows, so the
        # depsgraph updates (addon properties set by a preset do not tell it).
        render = context.scene.render
        render.filter_size = render.filter_size


class RENDER_PT_bicycles_sampling_presets(BicyclesPresetPanel):
    bl_label = "Sampling Presets"
    preset_subdir = "bicycles/sampling"
    preset_add_operator = "render.bicycles_sampling_preset_add"


class RENDER_PT_bicycles_viewport_sampling_presets(BicyclesPresetPanel):
    bl_label = "Viewport Sampling Presets"
    preset_subdir = "bicycles/viewport_sampling"
    preset_add_operator = "render.bicycles_viewport_sampling_preset_add"


class RENDER_PT_bicycles_integrator_presets(BicyclesPresetPanel):
    bl_label = "Integrator Presets"
    preset_subdir = "bicycles/integrator"
    preset_add_operator = "render.bicycles_integrator_preset_add"


class BicyclesAddPreset(AddPresetBase):
    """Adds a preset to Blender's user presets folder, or removes one the
    user added. The presets the addon ships are kept, as Blender keeps its
    bundled ones: the addon runs from a folder the user can write to, which
    Blender would not refuse."""
    preset_defines = ["bicycles = bpy.context.scene.bicycles"]

    def execute(self, context):
        if self.remove_active or self.remove_name:
            name = getattr(bpy.types, self.preset_menu).bl_label if self.remove_active else self.name
            path = bpy.utils.preset_find(name, self.preset_subdir) or \
                bpy.utils.preset_find(name, self.preset_subdir, display_name=True)
            if path and shipped_preset(path):
                self.report({'WARNING'}, "Unable to remove default presets")
                return {'CANCELLED'}
        return super().execute(context)


class RENDER_OT_bicycles_integrator_preset_add(BicyclesAddPreset, bpy.types.Operator):
    """Add an Integrator Preset"""
    bl_idname = "render.bicycles_integrator_preset_add"
    bl_label = "Add Integrator Preset"
    preset_menu = "RENDER_PT_bicycles_integrator_presets"
    preset_subdir = "bicycles/integrator"
    # As Blender's Cycles' integrator presets.
    preset_values = ["bicycles." + k for k in (
        "max_bounces", "diffuse_bounces", "glossy_bounces", "transmission_bounces", "volume_bounces",
        "transparent_max_bounces", "caustics_reflective", "caustics_refractive", "blur_glossy", "use_fast_gi",
        "ao_bounces", "ao_bounces_render")]


class RENDER_OT_bicycles_sampling_preset_add(BicyclesAddPreset, bpy.types.Operator):
    """Add a Sampling Preset"""
    bl_idname = "render.bicycles_sampling_preset_add"
    bl_label = "Add Sampling Preset"
    preset_menu = "RENDER_PT_bicycles_sampling_presets"
    preset_subdir = "bicycles/sampling"
    # Blender's Cycles' sampling presets also hold Min Samples, Time Limit and
    # denoising, which Bicycles does not have.
    preset_values = ["bicycles." + k for k in ("use_adaptive_sampling", "samples", "adaptive_threshold")]


class RENDER_OT_bicycles_viewport_sampling_preset_add(BicyclesAddPreset, bpy.types.Operator):
    """Add a Viewport Sampling Preset"""
    bl_idname = "render.bicycles_viewport_sampling_preset_add"
    bl_label = "Add Viewport Sampling Preset"
    preset_menu = "RENDER_PT_bicycles_viewport_sampling_presets"
    preset_subdir = "bicycles/viewport_sampling"
    preset_values = ["bicycles." + k for k in ("use_preview_adaptive_sampling", "preview_samples",
                                               "preview_adaptive_threshold")]


def draw_noise_threshold(layout, s, use, threshold, samples):
    heading = layout.column(align=True, heading="Noise Threshold")
    row = heading.row(align=True)
    row.prop(s, use, text="")
    sub = row.row()
    sub.active = getattr(s, use)
    sub.prop(s, threshold, text="")
    layout.prop(s, samples, text="Max Samples" if getattr(s, use) else "Samples")


class RENDER_PT_bicycles_sampling(BicyclesPanel, bpy.types.Panel):
    """Sampling, as Blender's Cycles lays it out: Viewport, Render and
    Advanced, Viewport and Render with their presets in the header."""
    bl_label = "Sampling"
    bl_context = "render"

    def draw(self, context):
        pass


class RENDER_PT_bicycles_sampling_viewport(BicyclesPanel, bpy.types.Panel):
    bl_label = "Viewport"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_sampling"

    def draw_header_preset(self, context):
        RENDER_PT_bicycles_viewport_sampling_presets.draw_panel_header(self.layout)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        # The Rendered viewport's own, as Blender's Cycles has them.
        draw_noise_threshold(layout, context.scene.bicycles, "use_preview_adaptive_sampling",
                             "preview_adaptive_threshold", "preview_samples")


class RENDER_PT_bicycles_sampling_render(BicyclesPanel, bpy.types.Panel):
    bl_label = "Render"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_sampling"

    def draw_header_preset(self, context):
        RENDER_PT_bicycles_sampling_presets.draw_panel_header(self.layout)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        draw_noise_threshold(layout, context.scene.bicycles, "use_adaptive_sampling", "adaptive_threshold",
                             "samples")


class RENDER_PT_bicycles_sampling_advanced(BicyclesPanel, bpy.types.Panel):
    bl_label = "Advanced"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_sampling"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        layout.prop(s, "seed")
        # As Blender's Cycles: shown once a view layer overrides the samples.
        if any(vl.samples > 0 for vl in context.scene.view_layers):
            layout.row().prop(s, "use_layer_samples")


class RENDER_PT_bicycles_sampling_lights(BicyclesPanel, bpy.types.Panel):
    bl_label = "Lights"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_sampling"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        col = layout.column(align=True)
        col.prop(s, "use_light_tree")
        sub = col.row()
        sub.prop(s, "light_sampling_threshold", text="Light Threshold")
        sub.active = not s.use_light_tree


class RENDER_PT_bicycles_light_paths(BicyclesPanel, bpy.types.Panel):
    """Light Paths, as Blender's Cycles shows them."""
    bl_label = "Light Paths"
    bl_context = "render"
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header_preset(self, context):
        RENDER_PT_bicycles_integrator_presets.draw_panel_header(self.layout)

    def draw(self, context):
        pass


class RENDER_PT_bicycles_light_paths_max_bounces(BicyclesPanel, bpy.types.Panel):
    bl_label = "Max Bounces"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_light_paths"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        layout.column(align=True).prop(s, "max_bounces")
        col = layout.column(align=True)
        col.prop(s, "diffuse_bounces")
        col.prop(s, "glossy_bounces")
        col.prop(s, "transmission_bounces")
        col.prop(s, "volume_bounces")
        layout.column(align=True).prop(s, "transparent_max_bounces")


class RENDER_PT_bicycles_light_paths_clamping(BicyclesPanel, bpy.types.Panel):
    bl_label = "Clamping"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_light_paths"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        col = layout.column(align=True)
        col.prop(s, "sample_clamp_direct", text="Direct Light")
        col.prop(s, "clamp_indirect", text="Indirect Light")


class RENDER_PT_bicycles_light_paths_caustics(BicyclesPanel, bpy.types.Panel):
    bl_label = "Caustics"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_light_paths"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        layout.column().prop(s, "blur_glossy")
        col = layout.column(heading="Caustics", align=True)
        col.prop(s, "caustics_reflective", text="Reflective")
        col.prop(s, "caustics_refractive", text="Refractive")


class RENDER_PT_bicycles_light_paths_fast_gi(BicyclesPanel, bpy.types.Panel):
    bl_label = "Fast GI Approximation"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_light_paths"
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.prop(context.scene.bicycles, "use_fast_gi", text="")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        layout.active = s.use_fast_gi
        col = layout.column(align=True)
        col.prop(s, "fast_gi_method", text="Method")
        world = context.scene.world
        if world:
            col = layout.column(align=True)
            col.prop(world.light_settings, "ao_factor", text="AO Factor")
            col.prop(world.light_settings, "distance", text="AO Distance")
        # As Blender's Cycles: the bounces only matter when AO replaces
        # indirect light.
        if s.fast_gi_method == 'REPLACE':
            col = layout.column(align=True)
            col.prop(s, "ao_bounces", text="Viewport Bounces")
            col.prop(s, "ao_bounces_render", text="Render Bounces")


class RENDER_PT_bicycles_volumes(BicyclesPanel, bpy.types.Panel):
    """Render > Volumes, as Blender's Cycles shows it."""
    bl_label = "Volumes"
    bl_context = "render"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        s = context.scene.bicycles
        col = layout.column(align=True)
        col.prop(s, "volume_biased", text="Biased")
        if s.volume_biased:
            col.prop(s, "volume_step_rate", text="Step Rate Render")
            col.prop(s, "volume_preview_step_rate", text="Viewport")
            layout.prop(s, "volume_max_steps", text="Max Steps")


class RENDER_PT_bicycles_performance(BicyclesPanel, bpy.types.Panel):
    """Performance, as Blender's Cycles lays it out: Threads, then Memory and
    Viewport."""
    bl_label = "Performance"
    bl_context = "render"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.prop(context.scene.bicycles, "threads")


class RENDER_PT_bicycles_performance_viewport(BicyclesPanel, bpy.types.Panel):
    bl_label = "Viewport"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_performance"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        # The Rendered viewport's lowest resolution: its passes after a view
        # move start lower and end at this pixel size, as Blender's Cycles.
        layout.prop(context.scene.render, "preview_pixel_size", text="Pixel Size")


class RENDER_PT_bicycles_memory(BicyclesPanel, bpy.types.Panel):
    bl_label = "Memory"
    bl_context = "render"
    bl_parent_id = "RENDER_PT_bicycles_performance"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        s = context.scene.bicycles
        layout.prop(s, "use_auto_tile")
        sub = layout.column()
        sub.active = s.use_auto_tile
        sub.prop(s, "tile_size")


class RENDER_PT_bicycles_motion_blur(BicyclesPanel, bpy.types.Panel):
    bl_label = "Motion Blur"
    bl_context = "render"

    def draw_header(self, context):
        self.layout.prop(context.scene.render, "use_motion_blur", text="")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.active = context.scene.render.use_motion_blur
        layout.prop(context.scene.render, "motion_blur_shutter")
        layout.prop(context.scene.bicycles, "motion_steps")


class RENDER_PT_bicycles_film(BicyclesPanel, bpy.types.Panel):
    bl_label = "Film"
    bl_context = "render"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        rd = context.scene.render
        s = context.scene.bicycles
        layout.prop(rd, "film_transparent", text="Transparent")
        col = layout.column()
        col.active = rd.film_transparent
        col.prop(s, "film_transparent_glass", text="Transparent Glass")
        sub = col.column()
        sub.active = rd.film_transparent and s.film_transparent_glass
        sub.prop(s, "film_transparent_roughness", text="Roughness Threshold")


# Object types whose Visibility settings Bicycles renders: what Blender's
# Cycles shows them for, and Fur objects.
GEOMETRY_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META', 'CURVES'}


def _is_fur(ob):
    fur = getattr(ob, "bicycles_fur", None)
    return ob.type == 'EMPTY' and fur is not None and fur.enabled


class OBJECT_PT_bicycles_visibility_mask(BicyclesPanel, bpy.types.Panel):
    """Shadow Catcher under Blender's own Mask > Holdout, as Blender's Cycles
    Visibility panel has them."""
    bl_label = "Shadow Catcher"
    bl_context = "object"
    bl_parent_id = "OBJECT_PT_visibility"
    bl_options = {'HIDE_HEADER'}

    @classmethod
    def poll(cls, context):
        ob = context.object
        return super().poll(context) and ob is not None and (ob.type in GEOMETRY_TYPES or _is_fur(ob))

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        ob = context.object
        # Blender's own Visibility panel ends with Mask > Holdout.
        layout.column(heading=" ").prop(ob, "is_shadow_catcher")


class OBJECT_PT_bicycles_visibility_rays(BicyclesPanel, bpy.types.Panel):
    bl_label = "Ray Visibility"
    bl_context = "object"
    bl_parent_id = "OBJECT_PT_visibility"

    @classmethod
    def poll(cls, context):
        ob = context.object
        return super().poll(context) and ob is not None and (
            ob.type in GEOMETRY_TYPES or ob.type == 'LIGHT' or _is_fur(ob))

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        ob = context.object
        col = layout.column()
        col.prop(ob, "visible_camera", text="Camera")
        col.prop(ob, "visible_diffuse", text="Diffuse")
        col.prop(ob, "visible_glossy", text="Glossy")
        col.prop(ob, "visible_transmission", text="Transmission")
        col.prop(ob, "visible_volume_scatter", text="Volume Scatter")
        if ob.type != 'LIGHT':
            col.prop(ob, "visible_shadow", text="Shadow")


class WORLD_PT_bicycles_settings(BicyclesPanel, bpy.types.Panel):
    """The world's Settings > Surface, as Blender's Cycles shows them."""
    bl_label = "Settings"
    bl_context = "world"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.world is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        w = context.world.bicycles
        col = layout.column()
        col.prop(w, "sampling_method", text="Sampling")
        sub = col.column()
        sub.active = w.sampling_method != 'NONE'
        row = sub.row(align=True)
        row.active = w.sampling_method == 'MANUAL'
        row.prop(w, "sample_map_resolution")
        sub.prop(w, "max_bounces")
        sub.prop(w, "is_caustics_light", text="Shadow Caustics")
        sub.prop(w, "use_shadows", text="Cast Shadow")


class WORLD_PT_bicycles_settings_volume(BicyclesPanel, bpy.types.Panel):
    """The world's Settings > Volume, as Blender's Cycles shows them."""
    bl_label = "Volume"
    bl_context = "world"
    bl_parent_id = "WORLD_PT_bicycles_settings"

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.world is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        w = context.world.bicycles
        col = layout.column()
        col.prop(w, "volume_sampling", text="Sampling")
        col.prop(w, "volume_interpolation", text="Interpolation")
        if context.scene.bicycles.volume_biased:
            col.prop(w, "volume_step_size")


class DATA_PT_bicycles_light(BicyclesPanel, bpy.types.Panel):
    """A light's colour, power and size, as Blender's Cycles shows them
    (Blender's own Light panel shows only the type for other engines)."""
    bl_label = "Light"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.light is not None

    def draw(self, context):
        layout = self.layout
        light = context.light
        layout.row().prop(light, "type", expand=True)
        layout.use_property_split = True
        col = layout.column()
        heading = col.column(align=True, heading="Temperature")
        row = heading.column(align=True).row(align=True)
        row.use_property_decorate = False
        row.prop(light, "use_temperature", text="")
        sub = row.row()
        sub.active = light.use_temperature
        sub.prop(light, "temperature", text="")
        row.prop_decorator(light, "temperature")
        col.prop(light, "color", text="Tint" if light.use_temperature else "Color")
        layout.separator()
        col = layout.column()
        col.prop(light, "energy")
        col.prop(light, "exposure")
        col.prop(light, "normalize")
        layout.separator()
        col = layout.column()
        if light.type in {'POINT', 'SPOT'}:
            col.prop(light, "shadow_soft_size", text="Radius")
            col.prop(light, "use_soft_falloff")
        elif light.type == 'SUN':
            col.prop(light, "angle")
        elif light.type == 'AREA':
            col.prop(light, "shape", text="Shape")
            sub = col.column(align=True)
            if light.shape in {'SQUARE', 'DISK'}:
                sub.prop(light, "size")
            else:
                sub.prop(light, "size", text="Size X")
                sub.prop(light, "size_y", text="Y")
            col.prop(light, "spread", text="Spread")


class DATA_PT_bicycles_light_settings(BicyclesPanel, bpy.types.Panel):
    """A light's Settings, as Blender's Cycles shows them."""
    bl_label = "Settings"
    bl_context = "data"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.light is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        light = context.light
        own = light.bicycles
        portal = light.type == 'AREA' and own.is_portal
        col = layout.column()
        if not portal:
            col.prop(own, "max_bounces")
        sub = col.column(align=True)
        sub.active = not portal
        sub.prop(light, "use_shadow", text="Cast Shadow")
        sub.prop(own, "use_multiple_importance_sampling", text="Multiple Importance")
        sub.prop(own, "is_caustics_light", text="Shadow Caustics")
        if light.type == 'AREA':
            col.prop(own, "is_portal", text="Portal")


class OBJECT_PT_bicycles_shading_gi(BicyclesPanel, bpy.types.Panel):
    bl_label = "Fast GI Approximation"
    bl_context = "object"
    bl_parent_id = "OBJECT_PT_shading"

    @classmethod
    def poll(cls, context):
        ob = context.object
        return super().poll(context) and ob is not None and ob.type in GEOMETRY_TYPES

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        col = layout.column()
        col.active = context.scene.bicycles.use_fast_gi
        col.prop(context.object.bicycles, "ao_distance")


class OBJECT_PT_bicycles_shading_caustics(BicyclesPanel, bpy.types.Panel):
    bl_label = "Caustics"
    bl_context = "object"
    bl_parent_id = "OBJECT_PT_shading"

    @classmethod
    def poll(cls, context):
        ob = context.object
        return super().poll(context) and ob is not None and ob.type in GEOMETRY_TYPES

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column()
        col.prop(context.object.bicycles, "is_caustics_caster")
        col.prop(context.object.bicycles, "is_caustics_receiver")


class VIEWLAYER_PT_bicycles_filter(BicyclesPanel, bpy.types.Panel):
    """The view layer's Filter, as Blender's Cycles shows it. Curves are the
    Fur objects and Curves objects; Bicycles renders no Volume or Grease
    Pencil objects."""
    bl_label = "Filter"
    bl_context = "view_layer"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        vl = context.view_layer
        col = layout.column(heading="Include")
        col.prop(vl, "use_sky", text="Environment")
        col.prop(vl, "use_solid", text="Surfaces")
        col.prop(vl, "use_strand", text="Curves")
        col = layout.column(heading="Use")
        sub = col.row()
        sub.prop(vl, "use_motion_blur", text="Motion Blur")
        sub.active = context.scene.render.use_motion_blur


class WORLD_PT_bicycles_ray_visibility(BicyclesPanel, bpy.types.Panel):
    bl_label = "Ray Visibility"
    bl_context = "world"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.world is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        v = context.world.bicycles_visibility
        col = layout.column()
        for prop in ("camera", "diffuse", "glossy", "transmission", "scatter"):
            col.prop(v, prop)


class OBJECT_PT_bicycles_fur(BicyclesPanel, bpy.types.Panel):
    bl_label = "Bicycles Fur"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.object is not None and context.object.type == 'EMPTY'

    def draw_header(self, context):
        self.layout.prop(context.object.bicycles_fur, "enabled", text="")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        fur = context.object.bicycles_fur
        layout.active = fur.enabled
        layout.prop(fur, "filepath")
        layout.prop(fur, "prim_path")
        layout.prop(fur, "skin")
        layout.template_ID(fur, "material", new="material.new")
        col = layout.column()
        col.active = fur.material is None
        col.prop(fur, "color")
        col.prop(fur, "roughness")
        layout.prop(fur, "radius_scale")
        layout.prop(fur, "strand_step")
        layout.prop(fur, "chunk")


class OBJECT_PT_bicycles_fur_shading(BicyclesPanel, bpy.types.Panel):
    """A Fur object's AO Distance and shadow caustics, as Object > Shading
    shows them for a Curves object (Blender shows no Shading panel for an
    Empty)."""
    bl_label = "Shading"
    bl_context = "object"
    bl_parent_id = "OBJECT_PT_bicycles_fur"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.object is not None and _is_fur(context.object)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        own = context.object.bicycles
        col = layout.column()
        col.active = context.scene.bicycles.use_fast_gi
        col.prop(own, "ao_distance")
        col = layout.column()
        col.prop(own, "is_caustics_caster")
        col.prop(own, "is_caustics_receiver")


class VIEWLAYER_PT_bicycles_passes_data(BicyclesPanel, bpy.types.Panel):
    bl_label = "Data"
    bl_context = "view_layer"
    bl_parent_id = "VIEWLAYER_PT_layer_passes"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        vl = context.view_layer
        col = layout.column(heading="Include", align=True)
        col.prop(vl, "use_pass_combined")
        col.prop(vl, "use_pass_z")
        col.prop(vl, "use_pass_mist")
        col.prop(vl, "use_pass_position")
        col.prop(vl, "use_pass_normal")
        sub = col.column()
        sub.active = not context.scene.render.use_motion_blur
        sub.prop(vl, "use_pass_vector")
        col.prop(vl, "use_pass_uv")
        col = layout.column(heading="Indexes", align=True)
        col.prop(vl, "use_pass_object_index")
        col.prop(vl, "use_pass_material_index")


class VIEWLAYER_PT_bicycles_passes_light(BicyclesPanel, bpy.types.Panel):
    bl_label = "Light"
    bl_context = "view_layer"
    bl_parent_id = "VIEWLAYER_PT_layer_passes"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        vl = context.view_layer
        own = vl.bicycles
        for heading, prefix in (("Diffuse", "diffuse"), ("Glossy", "glossy"), ("Transmission", "transmission")):
            col = layout.column(heading=heading, align=True)
            col.prop(vl, "use_pass_%s_direct" % prefix, text="Direct")
            col.prop(vl, "use_pass_%s_indirect" % prefix, text="Indirect")
            col.prop(vl, "use_pass_%s_color" % prefix, text="Color")
        col = layout.column(heading="Volume", align=True)
        col.prop(own, "use_pass_volume_direct", text="Direct")
        col.prop(own, "use_pass_volume_indirect", text="Indirect")
        col = layout.column(heading="Other", align=True)
        col.prop(vl, "use_pass_emit", text="Emission")
        col.prop(vl, "use_pass_environment")
        col.prop(vl, "use_pass_ambient_occlusion", text="Ambient Occlusion")
        col.prop(own, "use_pass_shadow_catcher")


class VIEWLAYER_PT_bicycles_passes_crypto(BicyclesPanel, bpy.types.Panel):
    bl_label = "Cryptomatte"
    bl_context = "view_layer"
    bl_parent_id = "VIEWLAYER_PT_layer_passes"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        vl = context.view_layer
        col = layout.column(heading="Include", align=True)
        col.prop(vl, "use_pass_cryptomatte_object", text="Object")
        col.prop(vl, "use_pass_cryptomatte_material", text="Material")
        col.prop(vl, "use_pass_cryptomatte_asset", text="Asset")
        layout.prop(vl, "pass_cryptomatte_depth", text="Levels")


class VIEWLAYER_PT_bicycles_passes_aov(BicyclesPanel, ViewLayerAOVPanelHelper, bpy.types.Panel):
    bl_label = "Shader AOV"
    bl_context = "view_layer"
    bl_parent_id = "VIEWLAYER_PT_layer_passes"


class VIEWLAYER_PT_bicycles_passes_lightgroups(BicyclesPanel, ViewLayerLightgroupsPanelHelper, bpy.types.Panel):
    bl_label = "Light Groups"
    bl_context = "view_layer"
    bl_parent_id = "VIEWLAYER_PT_layer_passes"


def _lightgroup_row(layout, owner, view_layer):
    """Light group field and its add button, as Blender's Cycles draws them."""
    layout.use_property_split = True
    row = layout.row(align=True)
    row.use_property_decorate = False
    sub = row.column(align=True)
    sub.prop_search(owner, "lightgroup", view_layer, "lightgroups", text="Light Group",
                    results_are_suggestions=True)
    sub = row.column(align=True)
    sub.enabled = bool(owner.lightgroup) and not any(lg.name == owner.lightgroup for lg in view_layer.lightgroups)
    sub.operator("scene.view_layer_add_lightgroup", icon='ADD', text="").name = owner.lightgroup


class OBJECT_PT_bicycles_lightgroup(BicyclesPanel, bpy.types.Panel):
    bl_label = "Light Group"
    bl_context = "object"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.object is not None

    def draw(self, context):
        _lightgroup_row(self.layout, context.object, context.view_layer)


class WORLD_PT_bicycles_lightgroup(BicyclesPanel, bpy.types.Panel):
    bl_label = "Light Group"
    bl_context = "world"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.world is not None

    def draw(self, context):
        _lightgroup_row(self.layout, context.world, context.view_layer)


class MATERIAL_PT_bicycles_settings(BicyclesPanel, bpy.types.Panel):
    bl_label = "Settings"
    bl_context = "material"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.material is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.prop(context.material, "pass_index")


class MATERIAL_PT_bicycles_settings_surface(BicyclesPanel, bpy.types.Panel):
    """A material's Settings > Surface, as Blender's Cycles shows them."""
    bl_label = "Surface"
    bl_context = "material"
    bl_parent_id = "MATERIAL_PT_bicycles_settings"

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.material is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        mat = context.material
        col = layout.column()
        col.prop(mat, "displacement_method", text="Displacement")
        col.prop(mat.bicycles, "emission_sampling")
        col.prop(mat, "use_transparent_shadow")
        col.prop(mat.bicycles, "use_bump_map_correction")


class MATERIAL_PT_bicycles_settings_volume(BicyclesPanel, bpy.types.Panel):
    """A material's Settings > Volume, as Blender's Cycles shows them."""
    bl_label = "Volume"
    bl_context = "material"
    bl_parent_id = "MATERIAL_PT_bicycles_settings"

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.material is not None

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        own = context.material.bicycles
        col = layout.column()
        col.prop(own, "volume_sampling", text="Sampling")
        col.prop(own, "volume_interpolation", text="Interpolation")
        if context.scene.bicycles.volume_biased:
            col.prop(own, "volume_step_rate")


class OBJECT_OT_bicycles_fur_add(bpy.types.Operator):
    """Add a Bicycles Fur object, bound to the active mesh"""
    bl_idname = "object.bicycles_fur_add"
    bl_label = "Bicycles Fur"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')

    def execute(self, context):
        skin = context.active_object if context.active_object and context.active_object.type == 'MESH' else None
        fur = bpy.data.objects.new("Fur", None)
        fur.empty_display_type = 'SPHERE'
        context.collection.objects.link(fur)
        fur.bicycles_fur.enabled = True
        fur.bicycles_fur.filepath = self.filepath
        fur.bicycles_fur.skin = skin
        if skin is not None:
            fur.location = skin.matrix_world.translation
        return {'FINISHED'}


def menu_add(self, context):
    if context.engine == ENGINE:
        self.layout.operator(OBJECT_OT_bicycles_fur_add.bl_idname, icon='STRANDS')


# Engine-independent Blender panels (camera, light, output, ...) shown for
# Bicycles too.
_shared_panels = []


def register():
    bpy.utils.register_preset_path(PRESETS_ROOT)
    for name in dir(bpy.types):
        panel = getattr(bpy.types, name)
        engines = getattr(panel, "COMPAT_ENGINES", None)
        if not isinstance(engines, set) or ENGINE in engines:
            continue
        # Material and world panels (slots, surface, volume) as EEVEE shows
        # them: Bicycles renders their node trees.
        shading_panel = 'BLENDER_EEVEE' in engines and name.startswith(
            ("EEVEE_MATERIAL_PT_", "EEVEE_WORLD_PT_", "MATERIAL_PT_", "WORLD_PT_")) and "settings" not in name
        # The Passes panel itself; its Data and Light parts are the addon's.
        passes_panel = name == "VIEWLAYER_PT_layer_passes"
        # Blender's own Light panel shows only the type for other engines;
        # the addon's Light panel shows it with the rest, as Cycles'. The
        # node editor's light panel shares its engine set.
        if engines is getattr(getattr(bpy.types, "DATA_PT_light", None), "COMPAT_ENGINES", None):
            continue
        # Object > Shading > Shadow Terminator (Geometry and Shading Offset),
        # as for Cycles.
        terminator_panel = name == "OBJECT_PT_shadow_terminator"
        # View Layer > Override (Material Override, World Override, Samples),
        # as for Cycles.
        override_panel = name == "VIEWLAYER_PT_override"
        if 'BLENDER_RENDER' in engines or shading_panel or passes_panel or terminator_panel or override_panel:
            engines.add(ENGINE)
            _shared_panels.append(panel)
    bpy.types.VIEW3D_MT_add.append(menu_add)
    for c in child_classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(child_classes):
        bpy.utils.unregister_class(c)
    bpy.types.VIEW3D_MT_add.remove(menu_add)
    for panel in _shared_panels:
        panel.COMPAT_ENGINES.discard(ENGINE)
    _shared_panels.clear()
    bpy.utils.unregister_preset_path(PRESETS_ROOT)


classes = [RENDER_PT_bicycles_sampling_presets, RENDER_PT_bicycles_viewport_sampling_presets,
           RENDER_PT_bicycles_integrator_presets, RENDER_OT_bicycles_integrator_preset_add,
           RENDER_OT_bicycles_sampling_preset_add, RENDER_OT_bicycles_viewport_sampling_preset_add,
           RENDER_PT_bicycles_sampling, RENDER_PT_bicycles_sampling_viewport, RENDER_PT_bicycles_sampling_render,
           RENDER_PT_bicycles_sampling_advanced, RENDER_PT_bicycles_sampling_lights, RENDER_PT_bicycles_light_paths,
           RENDER_PT_bicycles_light_paths_max_bounces, RENDER_PT_bicycles_light_paths_clamping,
           RENDER_PT_bicycles_light_paths_caustics, RENDER_PT_bicycles_light_paths_fast_gi,
           RENDER_PT_bicycles_volumes, RENDER_PT_bicycles_performance, RENDER_PT_bicycles_memory,
           RENDER_PT_bicycles_performance_viewport, RENDER_PT_bicycles_motion_blur,
           RENDER_PT_bicycles_film, WORLD_PT_bicycles_settings, WORLD_PT_bicycles_settings_volume,
           WORLD_PT_bicycles_ray_visibility,
           DATA_PT_bicycles_light, DATA_PT_bicycles_light_settings, VIEWLAYER_PT_bicycles_filter,
           OBJECT_PT_bicycles_fur, OBJECT_PT_bicycles_fur_shading, OBJECT_PT_bicycles_lightgroup,
           WORLD_PT_bicycles_lightgroup,
           OBJECT_OT_bicycles_fur_add]

# Registered after Blender's own Passes panel has Bicycles among its engines.
child_classes = [VIEWLAYER_PT_bicycles_passes_data, VIEWLAYER_PT_bicycles_passes_light,
                 VIEWLAYER_PT_bicycles_passes_crypto, VIEWLAYER_PT_bicycles_passes_aov,
                 VIEWLAYER_PT_bicycles_passes_lightgroups, MATERIAL_PT_bicycles_settings,
                 MATERIAL_PT_bicycles_settings_surface, MATERIAL_PT_bicycles_settings_volume,
                 OBJECT_PT_bicycles_visibility_mask, OBJECT_PT_bicycles_visibility_rays,
                 OBJECT_PT_bicycles_shading_gi, OBJECT_PT_bicycles_shading_caustics]
