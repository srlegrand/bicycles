# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Panels and the Add Fur operator."""

import bpy
from bl_ui.properties_view_layer import ViewLayerAOVPanelHelper, ViewLayerLightgroupsPanelHelper

ENGINE = "BICYCLES"


class BicyclesPanel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    COMPAT_ENGINES = {ENGINE}

    @classmethod
    def poll(cls, context):
        return context.engine in cls.COMPAT_ENGINES


class RENDER_PT_bicycles_sampling(BicyclesPanel, bpy.types.Panel):
    bl_label = "Bicycles"
    bl_context = "render"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        s = context.scene.bicycles
        row = layout.row(heading="Noise Threshold")
        row.prop(s, "use_adaptive_sampling", text="")
        sub = row.row()
        sub.active = s.use_adaptive_sampling
        sub.prop(s, "adaptive_threshold", text="")
        layout.prop(s, "samples")
        layout.prop(s, "clamp_indirect")
        layout.prop(s, "seed")
        layout.prop(s, "threads")


class RENDER_PT_bicycles_memory(BicyclesPanel, bpy.types.Panel):
    bl_label = "Memory"
    bl_context = "render"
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
GEOMETRY_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}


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
        if 'BLENDER_RENDER' in engines or shading_panel or passes_panel:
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


classes = [RENDER_PT_bicycles_sampling, RENDER_PT_bicycles_memory, RENDER_PT_bicycles_motion_blur,
           RENDER_PT_bicycles_film, WORLD_PT_bicycles_ray_visibility,
           OBJECT_PT_bicycles_fur, OBJECT_PT_bicycles_lightgroup, WORLD_PT_bicycles_lightgroup,
           OBJECT_OT_bicycles_fur_add]

# Registered after Blender's own Passes panel has Bicycles among its engines.
child_classes = [VIEWLAYER_PT_bicycles_passes_data, VIEWLAYER_PT_bicycles_passes_light,
                 VIEWLAYER_PT_bicycles_passes_crypto, VIEWLAYER_PT_bicycles_passes_aov,
                 VIEWLAYER_PT_bicycles_passes_lightgroups, MATERIAL_PT_bicycles_settings,
                 OBJECT_PT_bicycles_visibility_mask, OBJECT_PT_bicycles_visibility_rays]
