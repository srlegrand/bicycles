# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Writes a Gaffer script that renders the ALab stoat's fur with Bicycles.

Test tool only. Run with Gaffer 1.7.7.0's Python and the GafferBicycles
extension on GAFFER_EXTENSION_PATHS:

  gaffer env python tools/bicycles/gaffer_alab.py --alab ALAB_DIR --groom GROOM.bfur \\
      --output SCRIPT.gfr --image IMAGE.exr [--frame 1030] [--width 1280] [--samples 32]

The skin, the props and the camera come from the ALab USD files through
Gaffer's SceneReader, so Gaffer sends the skin to Bicycles with deformation
blur. The fur is an ExternalProcedural "bicycles:fur" that names the groom
file and the skin's location: Bicycles reads the groom once at render time
and deforms it with the skin at every motion step (FurProcedural). The groom
file comes from alab_export.py --groom-output; its binding is test-only, not
the production binding schema.

The script holds a Render node (batch, writes IMAGE) and an InteractiveRender
node with a Catalogue, both with the renderer Bicycles. Lighting matches
bicycles_alabtest: a soft sky and a key light.

ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights
reserved. ASWF Asset License.
"""

import argparse
import math
import os
import sys

import imath

import IECore
import IECoreScene

import Gaffer
import GafferImage
import GafferScene
import GafferCycles

SKIN = "/root/body_M_hrc/GEO/body_M_geo"
# Where --instance puts the fur: in the stoat's body hierarchy, so a copy of it
# holds the fur and the skin together.
FUR_PARENT = "/root/body_M_hrc"
CAMERA = "/root/renderCam_hrc/renderCam_buffer/renderCam_srt/renderCam"
GEO = "techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/" \
      "mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda"
CAMERA_FILE = "techvar_assets/fragment/cameracache/animbase/camera01/base/cache/" \
              "mk020_0281_cameracache_animbase_camera01_base_cache.usd"
# --skin-texture: the skin's UVs (the geocache has none) from the modelling
# mesh, which has the same faces, and its surface colour textures, tiled and
# MIP-mapped OpenEXR UDIMs, which Cycles reads through its texture cache.
UV_MESH = "techvar_assets/fragment/geo/modelling/stoat_body01/render_high/mesh/" \
          "geo_modelling_stoat_body01_render_high_mesh.usd"
UV_MESH_SKIN = "/GEO/body_M_geo"
SKIN_TEXTURE = "texture_pack/fragment/look/surfacing/stoat_body01/render_high/texture/" \
               "look_surfacing_stoat_body01_render_high_texture/stoat_body01_surfaceColor.<UDIM>.exr"


def fail(message):
    sys.stderr.write("gaffer_alab.py: %s\n" % message)
    sys.exit(1)


# Node positions in the Graph Editor: the main chain down the middle, fur on
# the left, mesh shading on the right.
POSITIONS = {
    "Geo": (0, 60), "Camera": (16, 60), "Merge": (8, 52),
    "AllMeshes": (24, 48), "MeshType": (8, 48), "SkinFilter": (24, 44), "SkinType": (8, 44),
    "MeshShader": (26, 38), "MeshAssignment": (8, 38),
    "Fur": (-14, 46), "FurColour": (-44, 40), "FurShader": (-30, 40), "FurFilter": (-28, 34),
    "FurAssignment": (-14, 34), "Parent": (8, 28), "FurSwitch": (8, 22),
    "Sky": (-22, 16), "Key": (-8, 16), "Lights": (-14, 10), "Parent2": (8, 10),
    "AimCamera": (-14, -2), "Parent3": (8, 2), "AimFilter": (24, -4), "Aim": (8, -4),
    "Options": (8, -10), "CyclesOptions": (8, -16),
    "Outputs": (0, -24), "Render": (0, -32),
    "InteractiveOutputs": (18, -24), "InteractiveRender": (18, -32), "Catalogue": (36, -32), "Cryptomatte": (36, -40),
    # --aovs and --lightgroups
    "AovColour": (-44, 28), "HairInfo": (-58, 22), "AovIntercept": (-44, 22),
    "AovColourAssignment": (-14, 28), "AovInterceptAssignment": (-14, 22),
    "LightGroupFilter_key": (-30, 6.5), "LightGroup_key": (-14, 6.5),
    "LightGroupFilter_sky": (-30, 3), "LightGroup_sky": (-14, 3),
    # --shadow-catcher
    "Ground": (-28, 22), "GroundShader": (-28, 16), "GroundAttributes": (-28, 10), "GroundFilter": (-42, 16),
    "GroundParent": (8, 6),
    # --instance
    "StoatFilter": (24, 19), "Duplicate": (8, 19), "CopyFilter": (24, 14), "CopyTransform": (8, 14),
    "CopyVisibility": (24, 10),
    # --move
    "MoveFilter": (40, 14), "MoveStoat": (8, 12),
    # --skin-texture
    "UvMesh": (26, 35), "CopyUvs": (8, 35), "SkinColour": (42, 31), "SkinShader": (26, 31),
    "SkinAssignment": (8, 31.5),
}


def layout(s):
    # --herd: one column per copy to the right of the main chain.
    POSITIONS.update({"Herd": (8, 16), "CameraPrune": (40, 26)})
    for k in range(1, 9):
        for row, part in enumerate(("TimeWarp", "Prune", "Rename", "Move")):
            POSITIONS["Herd%s%d" % (part, k)] = (40 + 16 * k, 22 - 4 * row)
        POSITIONS["HerdFilter%d" % k] = (48 + 16 * k, 12)
    for name, (x, y) in POSITIONS.items():
        if name in s:
            s[name].addChild(Gaffer.V2fPlug("__uiPosition", defaultValue=imath.V2f(0),
                                            flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
            s[name]["__uiPosition"].setValue(imath.V2f(x, y))
    s["Notice"].addChild(Gaffer.Box2fPlug("__uiBound", defaultValue=imath.Box2f(imath.V2f(-10), imath.V2f(10)),
                                          flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
    s["Notice"]["__uiBound"].setValue(imath.Box2f(imath.V2f(-30, -8), imath.V2f(30, 8)))
    s["Notice"].addChild(Gaffer.V2fPlug("__uiPosition", defaultValue=imath.V2f(0),
                                        flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
    s["Notice"]["__uiPosition"].setValue(imath.V2f(-20, 72))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--alab", required=True, help="directory holding the extracted ALab members")
    ap.add_argument("--groom", required=True, help=".bfur groom from alab_export.py --groom-output")
    ap.add_argument("--output", required=True, help="Gaffer script to write")
    ap.add_argument("--image", required=True, help="image the Render node writes")
    ap.add_argument("--frame", type=int, default=1030)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--samples", type=int, default=32)
    ap.add_argument("--shutter", type=float, default=0.5, help="shutter length in frames, centred on the frame")
    ap.add_argument("--no-fur", action="store_true", help="leave the fur out (for comparisons)")
    ap.add_argument("--shading-system", choices=["OSL", "SVM"],
                    help="Cycles shading system; left unset, Gaffer's default (OSL) applies")
    ap.add_argument("--skin-texture", action="store_true",
                    help="shade the skin with its ALab surface colour textures (tiled, MIP-mapped OpenEXR "
                         "UDIMs, read through Cycles' texture cache) on the modelling mesh's UVs, instead of "
                         "mid grey")
    ap.add_argument("--skin-polygons", action="store_true",
                    help="render the skin as its polygon cage instead of subdivided")
    ap.add_argument("--lightgroups", action="store_true",
                    help="put the key light in light group key and the sky in sky, and write their light group "
                         "passes next to the image (IMAGE_key.exr, IMAGE_sky.exr); the fur, in no group of "
                         "its own, takes its skin's (none)")
    ap.add_argument("--aovs", action="store_true",
                    help="the fur writes the groom's strand_color into the colour AOV strand_color and Hair "
                         "Info Intercept into the value AOV intercept (IMAGE_strand_color.exr, "
                         "IMAGE_intercept.exr); sets the shading system to SVM, since Cycles 5.2 renders "
                         "AOVs in SVM only")
    ap.add_argument("--cryptomatte", action="store_true",
                    help="also write Cryptomatte Object, Material and Asset (IMAGE_cryptomatte_object.exr, ...), "
                         "and send them to the Catalogue, where a Cryptomatte node after it picks the fur (/fur)")
    ap.add_argument("--shadow-catcher", action="store_true",
                    help="a ground under the stoat as a shadow catcher, the film transparent: the image holds "
                         "the stoat and the shadows its fur and skin cast on the ground, in colour and alpha "
                         "(no Shadow Catcher pass, so Combined holds the catcher, as Cycles without that pass)")
    ap.add_argument("--instance", action="store_true",
                    help="a second stoat beside the first, to the right as the camera sees it: the stoat's "
                         "meshes and its fur duplicated by a Duplicate node, the fur under /root/body_M_hrc "
                         "with its skin relative to it (../GEO/body_M_geo), so the copy's fur binds to the "
                         "copy's skin; the aimed camera takes in both")
    ap.add_argument("--instance-unseen", action="store_true",
                    help="with --instance: the copy's parts hidden from camera rays by a CyclesAttributes "
                         "node, so only the copy's light and shadows show; the copy's fur inherits that as its "
                         "skin does and still shares the first stoat's fur")
    ap.add_argument("--instance-fur-unseen", action="store_true",
                    help="with --instance: the copy's fur location alone hidden from camera rays by a "
                         "CyclesAttributes node, unlike its skin, so the copy shows bald while its fur still "
                         "casts shadows; the copies still share one fur, each placement taking its own fur's "
                         "visibility")
    ap.add_argument("--tint", action="store_true",
                    help="with --instance: a custom attribute user:tint on each stoat's body (warm on the "
                         "first, cool on the copy), which the fur's shader multiplies strand_color by; the "
                         "copies still share one fur")
    ap.add_argument("--fur-tint", action="store_true",
                    help="with --instance: a custom attribute user:tint on each stoat's fur location alone "
                         "(warm on the first, cool on the copy), which the fur's shader multiplies "
                         "strand_color by; the fur's own, unlike its skin's, taken at each placement, so the "
                         "copies still share one fur")
    ap.add_argument("--herd", type=int, default=0, metavar="N",
                    help="plan item 5: N stoats side by side (1 to 8), copy k's whole stoat read through a "
                         "TimeWarp of k times --herd-step frames, so each deforms differently and has its own "
                         "fur keys at its own motion steps, all from the one groom file (Bicycles reads and "
                         "binds it once); the fur under /root/body_M_hrc with its skin relative to it, as "
                         "--instance")
    ap.add_argument("--herd-step", type=float, default=7.0,
                    help="with --herd: frames between copies (0: every copy at the same frame, so the copies "
                         "share one fur, the shared-fur case)")
    ap.add_argument("--move", type=float, default=None, metavar="FRACTION",
                    help="a Transform node MoveStoat on the first stoat's meshes, in world space, moving them "
                         "FRACTION times the skin's width to the right as the camera sees it (0 leaves them "
                         "where they are, the node there to move them in the UI); the fur follows its skin, "
                         "and in an interactive render a stoat that only moves keeps its fur and BVHs")
    ap.add_argument("--strands-per-chunk", type=int, default=0,
                    help="the fur's strandsPerChunk parameter (0 leaves it out: Bicycles' default, 1,000,000); "
                         "smaller chunks let more of the fur take the degradation ladder's linear curves rung "
                         "when part of it is close to the camera")
    ap.add_argument("--zoom", type=float, default=2.0,
                    help="render through a camera at the shot camera's position, aimed at the stoat, with "
                         "the shot's focal length times ZOOM; 0 renders through the shot camera")
    a = ap.parse_args()
    if a.strands_per_chunk < 0:
        fail("--strands-per-chunk must be 0 or more")
    if a.herd and not (1 <= a.herd <= 8):
        fail("--herd takes 1 to 8 stoats")
    if a.herd and a.instance:
        fail("--herd and --instance do not go together")
    if a.herd_step < 0:
        fail("--herd-step must be 0 or more")
    if a.herd:
        # The fur placed as with --instance: under the stoat's body, its skin
        # relative to it, so each copy's fur binds to the copy's skin.
        a.instance = True
        herd = a.herd
        a.herd = 0
    else:
        herd = 0
    if a.instance_unseen and not a.instance:
        fail("--instance-unseen needs --instance")
    if a.instance_fur_unseen and not a.instance:
        fail("--instance-fur-unseen needs --instance")
    if a.tint and not a.instance:
        fail("--tint needs --instance")
    if a.fur_tint and not a.instance:
        fail("--fur-tint needs --instance")

    geo = os.path.join(a.alab, GEO)
    cam = os.path.join(a.alab, CAMERA_FILE)
    for path, what in ((geo, "ALab stoat geocache"), (cam, "ALab camera cache"), (a.groom, "groom file")):
        if not os.path.exists(path):
            fail("%s not found: %s" % (what, path))
    uv_mesh = os.path.join(a.alab, UV_MESH)
    skin_texture = os.path.join(a.alab, SKIN_TEXTURE)
    if a.skin_texture:
        if not os.path.exists(uv_mesh):
            fail("ALab stoat modelling mesh (the skin's UVs) not found: %s; tools/bicycles/alab_prepare.sh "
                 "downloads it" % uv_mesh)
        texture_dir = os.path.dirname(skin_texture)
        if not os.path.isdir(texture_dir) or not any(f.startswith("stoat_body01_surfaceColor.") and
                                                     f.endswith(".exr") for f in os.listdir(texture_dir)):
            fail("ALab stoat surface colour textures not found in %s; tools/bicycles/alab_prepare.sh "
                 "downloads them" % texture_dir)
    if a.width < 16 or a.samples < 1:
        fail("--width must be 16 or more and --samples 1 or more")

    s = Gaffer.ScriptNode()
    s["frame"].setValue(a.frame)
    s["frameRange"]["start"].setValue(a.frame)
    s["frameRange"]["end"].setValue(a.frame)

    s["Geo"] = GafferScene.SceneReader()
    s["Geo"]["fileName"].setValue(geo)
    s["Camera"] = GafferScene.SceneReader()
    s["Camera"]["fileName"].setValue(cam)

    s["Merge"] = GafferScene.MergeScenes()
    s["Merge"]["in"][0].setInput(s["Geo"]["out"])
    s["Merge"]["in"][1].setInput(s["Camera"]["out"])

    # The props render as their polygon cages, as in bicycles_alabtest. The
    # skin renders subdivided (Catmull-Clark, Gaffer's default max level 1):
    # FurProcedural binds the fur to its cage, before Cycles subdivides it.
    s["AllMeshes"] = GafferScene.PathFilter()
    s["AllMeshes"]["paths"].setValue(IECore.StringVectorData(["/root/..."]))
    s["MeshType"] = GafferScene.MeshType()
    s["MeshType"]["in"].setInput(s["Merge"]["out"])
    s["MeshType"]["filter"].setInput(s["AllMeshes"]["out"])
    s["MeshType"]["meshType"].setValue("linear")
    s["SkinFilter"] = GafferScene.PathFilter()
    s["SkinFilter"]["paths"].setValue(IECore.StringVectorData([SKIN]))
    s["SkinType"] = GafferScene.MeshType()
    s["SkinType"]["in"].setInput(s["MeshType"]["out"])
    s["SkinType"]["filter"].setInput(s["SkinFilter"]["out"])
    s["SkinType"]["meshType"].setValue("linear" if a.skin_polygons else "catmullClark")

    # Meshes: mid grey, as bicycles_alabtest gives meshes without a display colour
    # (the stoat's geocache has none).
    s["MeshShader"] = GafferCycles.CyclesShader()
    s["MeshShader"].loadShader("principled_bsdf")
    s["MeshShader"]["parameters"]["base_color"].setValue(imath.Color3f(0.5))
    s["MeshShader"]["parameters"]["roughness"].setValue(0.6)
    s["MeshAssignment"] = GafferScene.ShaderAssignment()
    s["MeshAssignment"]["in"].setInput(s["SkinType"]["out"])
    s["MeshAssignment"]["filter"].setInput(s["AllMeshes"]["out"])
    s["MeshAssignment"]["shader"].setInput(s["MeshShader"]["out"]["BSDF"])
    meshes_out = s["MeshAssignment"]["out"]
    if a.skin_texture:
        # The modelling mesh's st (Gaffer's uv) copied onto the animated skin,
        # face for face, and the skin's colour from its UDIM textures.
        s["UvMesh"] = GafferScene.SceneReader()
        s["UvMesh"]["fileName"].setValue(uv_mesh)
        s["CopyUvs"] = GafferScene.CopyPrimitiveVariables()
        s["CopyUvs"]["in"].setInput(meshes_out)
        s["CopyUvs"]["source"].setInput(s["UvMesh"]["out"])
        s["CopyUvs"]["filter"].setInput(s["SkinFilter"]["out"])
        s["CopyUvs"]["sourceLocation"].setValue(UV_MESH_SKIN)
        s["CopyUvs"]["primitiveVariables"].setValue("uv")
        s["SkinColour"] = GafferCycles.CyclesShader()
        s["SkinColour"].loadShader("image_texture")
        s["SkinColour"]["parameters"]["filename"].setValue(skin_texture)
        s["SkinColour"]["parameters"]["colorspace"].setValue("scene_linear")
        s["SkinShader"] = GafferCycles.CyclesShader()
        s["SkinShader"].loadShader("principled_bsdf")
        s["SkinShader"]["parameters"]["roughness"].setValue(0.6)
        s["SkinShader"]["parameters"]["base_color"].setInput(s["SkinColour"]["out"]["color"])
        s["SkinAssignment"] = GafferScene.ShaderAssignment()
        s["SkinAssignment"]["in"].setInput(s["CopyUvs"]["out"])
        s["SkinAssignment"]["filter"].setInput(s["SkinFilter"]["out"])
        s["SkinAssignment"]["shader"].setInput(s["SkinShader"]["out"]["BSDF"])
        meshes_out = s["SkinAssignment"]["out"]

    # Fur: read and deformed by Bicycles at render time.
    s["Fur"] = GafferScene.ExternalProcedural()
    s["Fur"]["name"].setValue("fur")
    s["Fur"]["fileName"].setValue("bicycles:fur")
    s["Fur"]["bound"].setValue(imath.Box3f(imath.V3f(-1000), imath.V3f(1000)))
    p = s["Fur"]["parameters"]
    p.addChild(Gaffer.NameValuePlug("groom", os.path.abspath(a.groom), "groom",
                                    flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
    # With --instance the fur sits under /root/body_M_hrc and names its skin
    # relative to its own location, as a relative USD path, so every copy of
    # /root/body_M_hrc binds its fur to its own skin.
    p.addChild(Gaffer.NameValuePlug("skin", "../GEO/body_M_geo" if a.instance else SKIN, "skin",
                                    flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))

    if a.strands_per_chunk > 0:
        p.addChild(Gaffer.NameValuePlug("strandsPerChunk", IECore.IntData(a.strands_per_chunk), "strandsPerChunk",
                                        flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))

    s["FurColour"] = GafferCycles.CyclesShader()
    s["FurColour"].loadShader("attribute")
    s["FurColour"]["parameters"]["attribute"].setValue("strand_color")
    s["FurShader"] = GafferCycles.CyclesShader()
    s["FurShader"].loadShader("principled_bsdf")
    s["FurShader"]["parameters"]["roughness"].setValue(1.0)
    if a.tint or a.fur_tint:
        # The groom's colour times user:tint, an attribute the fur takes from
        # its skin (both inherit it from the stoat's body, --tint) or has of
        # its own (on the fur location, --fur-tint).
        s["FurTint"] = GafferCycles.CyclesShader()
        s["FurTint"].loadShader("attribute")
        s["FurTint"]["parameters"]["attribute"].setValue("user:tint")
        s["FurTinted"] = GafferCycles.CyclesShader()
        s["FurTinted"].loadShader("mix_color")
        s["FurTinted"]["parameters"]["blend_type"].setValue("multiply")
        s["FurTinted"]["parameters"]["fac"].setValue(1.0)
        s["FurTinted"]["parameters"]["a"].setInput(s["FurColour"]["out"]["color"])
        s["FurTinted"]["parameters"]["b"].setInput(s["FurTint"]["out"]["color"])
        s["FurShader"]["parameters"]["base_color"].setInput(s["FurTinted"]["out"]["result"])
    else:
        s["FurShader"]["parameters"]["base_color"].setInput(s["FurColour"]["out"]["color"])
    s["FurFilter"] = GafferScene.PathFilter()
    s["FurFilter"]["paths"].setValue(IECore.StringVectorData(["/fur"]))
    s["FurAssignment"] = GafferScene.ShaderAssignment()
    s["FurAssignment"]["in"].setInput(s["Fur"]["out"])
    s["FurAssignment"]["filter"].setInput(s["FurFilter"]["out"])
    s["FurAssignment"]["shader"].setInput(s["FurShader"]["out"]["BSDF"])
    if a.aovs:
        # AOV Output shaders assigned to the fur become its cycles:aov: attributes.
        s["AovColour"] = GafferCycles.CyclesShader()
        s["AovColour"].loadShader("aov_output")
        s["AovColour"]["parameters"]["name"].setValue("strand_color")
        s["AovColour"]["parameters"]["color"].setInput(s["FurColour"]["out"]["color"])
        s["HairInfo"] = GafferCycles.CyclesShader()
        s["HairInfo"].loadShader("hair_info")
        s["AovIntercept"] = GafferCycles.CyclesShader()
        s["AovIntercept"].loadShader("aov_output")
        s["AovIntercept"]["parameters"]["name"].setValue("intercept")
        s["AovIntercept"]["parameters"]["value"].setInput(s["HairInfo"]["out"]["intercept"])
        s["AovColourAssignment"] = GafferScene.ShaderAssignment()
        s["AovColourAssignment"]["in"].setInput(s["FurAssignment"]["out"])
        s["AovColourAssignment"]["filter"].setInput(s["FurFilter"]["out"])
        s["AovColourAssignment"]["shader"].setInput(s["AovColour"]["out"])
        s["AovInterceptAssignment"] = GafferScene.ShaderAssignment()
        s["AovInterceptAssignment"]["in"].setInput(s["AovColourAssignment"]["out"])
        s["AovInterceptAssignment"]["filter"].setInput(s["FurFilter"]["out"])
        s["AovInterceptAssignment"]["shader"].setInput(s["AovIntercept"]["out"])
        fur_out = s["AovInterceptAssignment"]["out"]
    else:
        fur_out = s["FurAssignment"]["out"]
    s["FurSwitch"] = Gaffer.Switch()
    s["FurSwitch"].setup(GafferScene.ScenePlug())
    s["FurSwitch"]["in"][0].setInput(meshes_out)

    s["Parent"] = GafferScene.Parent()
    s["Parent"]["in"].setInput(meshes_out)
    s["Parent"]["parent"].setValue(FUR_PARENT if a.instance else "/")
    s["Parent"]["children"][0].setInput(fur_out)
    s["FurSwitch"]["in"][1].setInput(s["Parent"]["out"])
    s["FurSwitch"]["index"].setValue(0 if a.no_fur else 1)
    stoat_out = s["FurSwitch"]["out"]
    fur_location = FUR_PARENT + "/fur" if a.instance else "/fur"

    if herd:
        # Plan item 5: copy k of the stoat (its meshes and its fur) read
        # through a TimeWarp of k * --herd-step frames, renamed and moved k
        # times 0.9 skin widths to the right as the camera sees it.
        with Gaffer.Context(s.context()):
            parts = ["/root/" + str(c) for c in s["Geo"]["out"].childNames("/root")]
            skin = s["Merge"]["out"].object(SKIN)
            skin_world = s["Merge"]["out"].fullTransform(SKIN)
            cam_world = s["Merge"]["out"].fullTransform(CAMERA)
        if "P" not in skin:
            fail("no skin mesh at %s" % SKIN)
        # Side by side as the aimed camera sees them: across its line of
        # sight from the shot camera's position to the skin.
        skin_bound = imath.Box3f()
        for point in skin["P"].data:
            skin_bound.extendBy(point * skin_world)
        forward = (skin_bound.center() - cam_world.translation()).normalized()
        right = forward.cross(imath.V3f(0, 1, 0)).normalized()
        along = [(point * skin_world).dot(right) for point in skin["P"].data]
        offset_world = right * (0.9 * (max(along) - min(along)))
        s["StoatFilter"] = GafferScene.PathFilter()
        s["StoatFilter"]["paths"].setValue(IECore.StringVectorData(parts))
        s["CameraPrune"] = GafferScene.PathFilter()
        s["CameraPrune"]["paths"].setValue(IECore.StringVectorData(["/root/" + CAMERA.split("/")[2]]))
        s["Herd"] = GafferScene.MergeScenes()
        s["Herd"]["in"][0].setInput(stoat_out)
        for k in range(1, herd):
            tw = s["HerdTimeWarp%d" % k] = Gaffer.TimeWarp()
            tw.setup(GafferScene.ScenePlug())
            tw["in"].setInput(stoat_out)
            tw["offset"].setValue(k * a.herd_step)
            prune = s["HerdPrune%d" % k] = GafferScene.Prune()
            prune["in"].setInput(tw["out"])
            prune["filter"].setInput(s["CameraPrune"]["out"])
            rename = s["HerdRename%d" % k] = GafferScene.Rename()
            rename["in"].setInput(prune["out"])
            rename["filter"].setInput(s["StoatFilter"]["out"])
            rename["addSuffix"].setValue("_herd%d" % k)
            copy_filter = s["HerdFilter%d" % k] = GafferScene.PathFilter()
            copy_filter["paths"].setValue(IECore.StringVectorData([p + "_herd%d" % k for p in parts]))
            move = s["HerdMove%d" % k] = GafferScene.Transform()
            move["in"].setInput(rename["out"])
            move["filter"].setInput(copy_filter["out"])
            move["space"].setValue(GafferScene.Transform.Space.World)
            # The stoat walks through the shot: the copy's skin is moved back to
            # where the first stoat's is, then k steps to the right.
            context = Gaffer.Context(s.context())
            context.setFrame(s.context().getFrame() + k * a.herd_step)
            with context:
                copy_skin = s["Merge"]["out"].object(SKIN)
                copy_world = s["Merge"]["out"].fullTransform(SKIN)
            def centre(mesh, world):
                b = imath.Box3f()
                for point in mesh["P"].data:
                    b.extendBy(point * world)
                return b.center()
            back = centre(skin, skin_world) - centre(copy_skin, copy_world)
            # Copies alternate right and left of the first stoat (1, -1, 2, -2,
            # ...), so the herd stays across the camera's line of sight.
            slot = ((k + 1) // 2) * (1 if k % 2 else -1)
            move["transform"]["translate"].setValue(back + offset_world * slot)
            s["Herd"]["in"][k].setInput(move["out"])
        stoat_out = s["Herd"]["out"]
        # The camera aimed at the first stoat, in the middle of the herd (one
        # more copy to the right than to the left when the herd is even).
        offset_world = offset_world * (1 if herd % 2 == 0 else 0)
    elif a.instance:
        # The stoat's meshes (every child of /root from the geocache) and its
        # fur, duplicated once to the right as the camera sees it, by 0.9
        # times the skin's width that way.
        with Gaffer.Context(s.context()):
            parts = ["/root/" + str(c) for c in s["Geo"]["out"].childNames("/root")]
            skin = s["Merge"]["out"].object(SKIN)
            skin_world = s["Merge"]["out"].fullTransform(SKIN)
            cam_world = s["Merge"]["out"].fullTransform(CAMERA)
        if "P" not in skin:
            fail("no skin mesh at %s" % SKIN)
        right = imath.V3f()
        cam_world.multDirMatrix(imath.V3f(1, 0, 0), right)
        right.normalize()
        along = [(point * skin_world).dot(right) for point in skin["P"].data]
        width = max(along) - min(along)
        offset_world = right * (0.9 * width)
        s["StoatFilter"] = GafferScene.PathFilter()
        s["StoatFilter"]["paths"].setValue(IECore.StringVectorData(parts))
        s["Duplicate"] = GafferScene.Duplicate()
        s["Duplicate"]["in"].setInput(stoat_out)
        s["Duplicate"]["filter"].setInput(s["StoatFilter"]["out"])
        s["Duplicate"]["copies"].setValue(1)
        # The copies (Duplicate names them body_M_hrc1 and so on) moved in
        # world space: Duplicate's own transform applies in each part's local
        # space, which differs from part to part.
        s["CopyFilter"] = GafferScene.PathFilter()
        s["CopyFilter"]["paths"].setValue(IECore.StringVectorData([p + "1" for p in parts]))
        s["CopyTransform"] = GafferScene.Transform()
        s["CopyTransform"]["in"].setInput(s["Duplicate"]["out"])
        s["CopyTransform"]["filter"].setInput(s["CopyFilter"]["out"])
        s["CopyTransform"]["space"].setValue(GafferScene.Transform.Space.World)
        s["CopyTransform"]["transform"]["translate"].setValue(offset_world)
        stoat_out = s["CopyTransform"]["out"]
        if a.instance_unseen:
            # Camera rays miss the copy, its skin and fur alike; it still
            # casts shadows and lights the scene.
            s["CopyVisibility"] = GafferCycles.CyclesAttributes()
            s["CopyVisibility"]["in"].setInput(stoat_out)
            s["CopyVisibility"]["filter"].setInput(s["CopyFilter"]["out"])
            s["CopyVisibility"]["attributes"]["cycles:visibility:camera"]["enabled"].setValue(True)
            s["CopyVisibility"]["attributes"]["cycles:visibility:camera"]["value"].setValue(False)
            stoat_out = s["CopyVisibility"]["out"]
        if a.instance_fur_unseen:
            # Camera rays miss the copy's fur alone: a setting of the fur's
            # own, unlike its skin's, taken at the copy's placement only.
            s["CopyFurFilter"] = GafferScene.PathFilter()
            s["CopyFurFilter"]["paths"].setValue(IECore.StringVectorData([FUR_PARENT + "1/fur"]))
            s["CopyFurVisibility"] = GafferCycles.CyclesAttributes()
            s["CopyFurVisibility"]["in"].setInput(stoat_out)
            s["CopyFurVisibility"]["filter"].setInput(s["CopyFurFilter"]["out"])
            s["CopyFurVisibility"]["attributes"]["cycles:visibility:camera"]["enabled"].setValue(True)
            s["CopyFurVisibility"]["attributes"]["cycles:visibility:camera"]["value"].setValue(False)
            stoat_out = s["CopyFurVisibility"]["out"]
        if a.tint:
            # user:tint on each stoat's body, inherited by its skin and fur:
            # warm on the first, cool on the copy.
            for name, path, tint in (("TintFirst", FUR_PARENT, imath.Color3f(1.0, 0.8, 0.55)),
                                     ("TintCopy", FUR_PARENT + "1", imath.Color3f(0.6, 0.75, 1.0))):
                s[name + "Filter"] = GafferScene.PathFilter()
                s[name + "Filter"]["paths"].setValue(IECore.StringVectorData([path]))
                s[name] = GafferScene.CustomAttributes()
                s[name]["in"].setInput(stoat_out)
                s[name]["filter"].setInput(s[name + "Filter"]["out"])
                s[name]["attributes"].addChild(Gaffer.NameValuePlug(
                    "user:tint", tint, True, "tint", flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
                stoat_out = s[name]["out"]
        if a.fur_tint:
            # user:tint on each stoat's fur location alone: the fur's own,
            # taken at its placement, the skins untouched. Golden on the
            # first, silver blue on the copy.
            for name, path, tint in (("FurTintFirst", FUR_PARENT + "/fur", imath.Color3f(1.0, 0.72, 0.35)),
                                     ("FurTintCopy", FUR_PARENT + "1/fur", imath.Color3f(0.55, 0.7, 1.0))):
                s[name + "Filter"] = GafferScene.PathFilter()
                s[name + "Filter"]["paths"].setValue(IECore.StringVectorData([path]))
                s[name] = GafferScene.CustomAttributes()
                s[name]["in"].setInput(stoat_out)
                s[name]["filter"].setInput(s[name + "Filter"]["out"])
                s[name]["attributes"].addChild(Gaffer.NameValuePlug(
                    "user:tint", tint, True, "tint", flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
                stoat_out = s[name]["out"]

    unmoved_out = stoat_out
    if a.move is not None:
        # The first stoat's meshes (not a copy's) moved in world space: the
        # fur location's own transform is not used, the fur follows its skin.
        with Gaffer.Context(s.context()):
            parts = ["/root/" + str(c) for c in s["Geo"]["out"].childNames("/root")]
            skin = s["Merge"]["out"].object(SKIN)
            skin_world = s["Merge"]["out"].fullTransform(SKIN)
            cam_world = s["Merge"]["out"].fullTransform(CAMERA)
        if "P" not in skin:
            fail("no skin mesh at %s" % SKIN)
        right = imath.V3f()
        cam_world.multDirMatrix(imath.V3f(1, 0, 0), right)
        right.normalize()
        along = [(point * skin_world).dot(right) for point in skin["P"].data]
        s["MoveFilter"] = GafferScene.PathFilter()
        s["MoveFilter"]["paths"].setValue(IECore.StringVectorData(parts))
        s["MoveStoat"] = GafferScene.Transform()
        s["MoveStoat"]["in"].setInput(stoat_out)
        s["MoveStoat"]["filter"].setInput(s["MoveFilter"]["out"])
        s["MoveStoat"]["space"].setValue(GafferScene.Transform.Space.World)
        s["MoveStoat"]["transform"]["translate"].setValue(right * (a.move * (max(along) - min(along))))
        stoat_out = s["MoveStoat"]["out"]

    # Lights, as in bicycles_alabtest: a soft sky and a key light.
    s["Sky"] = GafferCycles.CyclesLight()
    s["Sky"].loadShader("background_light")
    s["Sky"]["name"].setValue("sky")
    s["Sky"]["parameters"]["color"].setValue(imath.Color3f(0.55, 0.6, 0.7))
    s["Sky"]["parameters"]["intensity"].setValue(0.6)
    s["Key"] = GafferCycles.CyclesLight()
    s["Key"].loadShader("distant_light")
    s["Key"]["name"].setValue("key")
    s["Key"]["parameters"]["color"].setValue(imath.Color3f(1.0, 0.95, 0.88))
    s["Key"]["parameters"]["intensity"].setValue(3.0)
    s["Key"]["parameters"]["angle"].setValue(math.degrees(0.15))
    # A distant light shines along its -Z axis: down and away from the camera's side.
    travel = imath.V3f(0.4, -0.8, -0.45).normalized()
    z = -travel
    x = imath.V3f(0, 1, 0).cross(z).normalized()
    y = z.cross(x)
    m = imath.M44f(x[0], x[1], x[2], 0, y[0], y[1], y[2], 0, z[0], z[1], z[2], 0, 0, 0, 0, 1)
    e = imath.Eulerf()
    e.extract(m)
    s["Key"]["transform"]["rotate"].setValue(imath.V3f(*[math.degrees(v) for v in (e[0], e[1], e[2])]))

    s["Lights"] = GafferScene.Group()
    s["Lights"]["name"].setValue("lights")
    s["Lights"]["in"][0].setInput(s["Sky"]["out"])
    s["Lights"]["in"][1].setInput(s["Key"]["out"])
    lights_out = s["Lights"]["out"]
    if a.lightgroups:
        for light in ("key", "sky"):
            s["LightGroupFilter_" + light] = GafferScene.PathFilter()
            s["LightGroupFilter_" + light]["paths"].setValue(IECore.StringVectorData(["/lights/" + light]))
            s["LightGroup_" + light] = GafferScene.CustomAttributes()
            s["LightGroup_" + light]["in"].setInput(lights_out)
            s["LightGroup_" + light]["filter"].setInput(s["LightGroupFilter_" + light]["out"])
            s["LightGroup_" + light]["attributes"].addChild(
                Gaffer.NameValuePlug("cycles:lightgroup", light, True, "lightgroup",
                                     flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
            lights_out = s["LightGroup_" + light]["out"]
    s["Parent2"] = GafferScene.Parent()
    s["Parent2"]["in"].setInput(stoat_out)
    s["Parent2"]["parent"].setValue("/")
    s["Parent2"]["children"][0].setInput(lights_out)

    # Resolution from the camera's aperture.
    with Gaffer.Context(s.context()) as c:
        camera = s["Merge"]["out"].object(CAMERA)
        camera_world = s["Merge"]["out"].fullTransform(CAMERA)
    if not isinstance(camera, IECoreScene.Camera):
        fail("no camera at %s in %s" % (CAMERA, cam))
    aperture = camera.getAperture()
    height = max(16, int(round(a.width * aperture[1] / aperture[0])))

    scene_out = s["Parent2"]["out"]
    if a.shadow_catcher:
        # A ground at the stoat's lowest point (ALab is Y up), wide enough for
        # its shadow, catching the shadows on a transparent film, as
        # blender.sh --shadow-catcher.
        # From the skin's points at the frame: the bound Gaffer reads from
        # USD can hold the whole shot.
        with Gaffer.Context(s.context()):
            skin = s["Merge"]["out"].object(SKIN)
            world = s["Merge"]["out"].fullTransform(SKIN)
        if "P" not in skin:
            fail("no skin mesh at %s" % SKIN)
        bound = imath.Box3f()
        for point in skin["P"].data:
            bound.extendBy(point * world)
        lo, hi = bound.min(), bound.max()
        half = 3.0 * max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
        s["Ground"] = GafferScene.Plane()
        s["Ground"]["name"].setValue("ground")
        s["Ground"]["dimensions"].setValue(imath.V2f(2.0 * half))
        s["Ground"]["transform"]["rotate"].setValue(imath.V3f(-90, 0, 0))
        s["Ground"]["transform"]["translate"].setValue(
            imath.V3f(0.5 * (lo[0] + hi[0]), lo[1], 0.5 * (lo[2] + hi[2])))
        s["GroundFilter"] = GafferScene.PathFilter()
        s["GroundFilter"]["paths"].setValue(IECore.StringVectorData(["/ground"]))
        # The meshes' grey: a shadow catcher holds how much light the
        # shadows take from its own shading, so it needs a surface that is lit.
        s["GroundShader"] = GafferScene.ShaderAssignment()
        s["GroundShader"]["in"].setInput(s["Ground"]["out"])
        s["GroundShader"]["filter"].setInput(s["GroundFilter"]["out"])
        s["GroundShader"]["shader"].setInput(s["MeshShader"]["out"]["BSDF"])
        s["GroundAttributes"] = GafferCycles.CyclesAttributes()
        s["GroundAttributes"]["in"].setInput(s["GroundShader"]["out"])
        s["GroundAttributes"]["filter"].setInput(s["GroundFilter"]["out"])
        s["GroundAttributes"]["attributes"]["cycles:is_shadow_catcher"]["enabled"].setValue(True)
        s["GroundAttributes"]["attributes"]["cycles:is_shadow_catcher"]["value"].setValue(True)
        s["GroundParent"] = GafferScene.Parent()
        s["GroundParent"]["in"].setInput(scene_out)
        s["GroundParent"]["parent"].setValue("/")
        s["GroundParent"]["children"][0].setInput(s["GroundAttributes"]["out"])
        scene_out = s["GroundParent"]["out"]

    # A closer view, as bicycles_alabtest --aim-skin: the shot camera's
    # position, aimed at the skin, with a longer lens.
    render_camera = CAMERA
    if a.zoom > 0:
        s["AimCamera"] = GafferScene.Camera()
        s["AimCamera"]["name"].setValue("aimCamera")
        s["AimCamera"]["perspectiveMode"].setValue(GafferScene.Camera.PerspectiveMode.ApertureFocalLength)
        s["AimCamera"]["aperture"].setValue(aperture)
        # With --instance, a wider lens and aimed between the two stoats.
        s["AimCamera"]["focalLength"].setValue(camera.getFocalLength() * a.zoom *
                                               ((0.6 * 1.9 / (0.55 * (herd - 1) + 1.0)) if herd else (0.6 if a.instance else 1.0)))
        s["AimCamera"]["clippingPlanes"].setValue(camera.getClippingPlanes())
        s["AimCamera"]["transform"]["translate"].setValue(imath.V3f(camera_world.translation()))
        s["Parent3"] = GafferScene.Parent()
        s["Parent3"]["in"].setInput(scene_out)
        s["Parent3"]["parent"].setValue("/")
        s["Parent3"]["children"][0].setInput(s["AimCamera"]["out"])
        s["AimFilter"] = GafferScene.PathFilter()
        s["AimFilter"]["paths"].setValue(IECore.StringVectorData(["/aimCamera"]))
        s["Aim"] = GafferScene.AimConstraint()
        s["Aim"]["in"].setInput(s["Parent3"]["out"])
        s["Aim"]["filter"].setInput(s["AimFilter"]["out"])
        s["Aim"]["target"].setValue(SKIN)
        s["Aim"]["targetMode"].setValue(GafferScene.Constraint.TargetMode.BoundCenter)
        if a.instance:
            s["Aim"]["targetOffset"].setValue(offset_world * 0.5)
        if a.move is not None:
            # Aimed where the stoat was: the camera stays as MoveStoat moves it.
            s["Aim"]["targetScene"].setInput(unmoved_out)
        s["Aim"]["aim"].setValue(imath.V3f(0, 0, -1))
        s["Aim"]["up"].setValue(imath.V3f(0, 1, 0))
        scene_out = s["Aim"]["out"]
        render_camera = "/aimCamera"

    s["Options"] = GafferScene.StandardOptions()
    s["Options"]["in"].setInput(scene_out)
    o = s["Options"]["options"]
    for name, value in (
        ("render:camera", render_camera),
        ("render:resolution", imath.V2i(a.width, height)),
        ("render:transformBlur", True),
        ("render:deformationBlur", True),
        ("render:shutter", imath.V2f(-0.5 * a.shutter, 0.5 * a.shutter)),
        ("render:defaultRenderer", "Bicycles"),
    ):
        o[name]["enabled"].setValue(True)
        o[name]["value"].setValue(value)

    s["CyclesOptions"] = GafferCycles.CyclesOptions()
    s["CyclesOptions"]["in"].setInput(s["Options"]["out"])
    co = s["CyclesOptions"]["options"]
    co["cycles:session:samples"]["enabled"].setValue(True)
    co["cycles:session:samples"]["value"].setValue(a.samples)
    # Indirect clamping keeps fireflies down at test sample counts, as in bicycles_alabtest.
    co["cycles:integrator:sample_clamp_indirect"]["enabled"].setValue(True)
    co["cycles:integrator:sample_clamp_indirect"]["value"].setValue(10.0)
    # The sky shows behind the stoat.
    co["cycles:background:transparent"]["enabled"].setValue(True)
    co["cycles:background:transparent"]["value"].setValue(a.shadow_catcher)
    shading_system = a.shading_system
    if a.aovs and shading_system != "SVM":
        if shading_system:
            print("--aovs: shading system SVM instead of %s (Cycles 5.2 renders AOVs in SVM only)" % shading_system)
        shading_system = "SVM"
    if shading_system:
        co["cycles:shadingsystem"]["enabled"].setValue(True)
        co["cycles:shadingsystem"]["value"].setValue(shading_system)

    s["Outputs"] = GafferScene.Outputs()
    s["Outputs"]["in"].setInput(s["CyclesOptions"]["out"])
    s["Outputs"].addOutput("beauty", IECoreScene.Output(os.path.abspath(a.image), "exr", "rgba", {}))
    stem = os.path.splitext(os.path.abspath(a.image))[0]
    extra = []
    if a.lightgroups:
        extra += [("lg_key", "lg key", "key"), ("lg_sky", "lg sky", "sky")]
    if a.aovs:
        extra += [("aov_strand_color", "color strand_color", "strand_color"), ("aov_intercept", "float intercept", "intercept")]
    if a.cryptomatte:
        extra += [("crypto_" + kind, "cryptomatte " + kind, "cryptomatte_" + kind) for kind in ("object", "material", "asset")]
    for name, data, suffix in extra:
        s["Outputs"].addOutput(name, IECoreScene.Output("%s_%s.exr" % (stem, suffix), "exr", data, {}))

    s["Render"] = GafferScene.Render()
    s["Render"]["in"].setInput(s["Outputs"]["out"])
    s["Render"]["renderer"].setValue("Bicycles")

    # Interactive: the same scene with the catalogue output on.
    s["InteractiveOutputs"] = GafferScene.Outputs()
    s["InteractiveOutputs"]["in"].setInput(s["CyclesOptions"]["out"])
    s["InteractiveOutputs"].addOutput("interactive", IECoreScene.Output(
        "beauty", "ieDisplay", "rgba", {
            "driverType": "ClientDisplayDriver",
            "displayHost": "localhost",
            "displayPort": "${image:catalogue:port}",
            "remoteDisplayType": "GafferScene::GafferDisplayDriver",
        }))
    # Light group and AOV passes go to the Catalogue too, one image each.
    for name, data, suffix in extra:
        s["InteractiveOutputs"].addOutput("interactive_" + suffix, IECoreScene.Output(
            suffix, "ieDisplay", data, {
                "driverType": "ClientDisplayDriver",
                "displayHost": "localhost",
                "displayPort": "${image:catalogue:port}",
                "remoteDisplayType": "GafferScene::GafferDisplayDriver",
            }))
    s["InteractiveRender"] = GafferScene.InteractiveRender()
    s["InteractiveRender"]["in"].setInput(s["InteractiveOutputs"]["out"])
    s["InteractiveRender"]["renderer"].setValue("Bicycles")
    s["Catalogue"] = GafferImage.Catalogue()
    if a.cryptomatte:
        # Gaffer's Cryptomatte node on the Catalogue's image, the fur picked
        # from the manifest Bicycles sends with it.
        s["Cryptomatte"] = GafferScene.Cryptomatte()
        s["Cryptomatte"]["in"].setInput(s["Catalogue"]["out"])
        s["Cryptomatte"]["layer"].setValue("cryptomatte_object")
        s["Cryptomatte"]["matteNames"].setValue(IECore.StringVectorData([fur_location]))

    s["Notice"] = Gaffer.Backdrop()
    s["Notice"]["title"].setValue("ALab fur through Bicycles")
    s["Notice"]["description"].setValue(
        "Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.\n"
        "Fur: ExternalProcedural bicycles:fur, read and deformed by Bicycles at render time.\n"
        "The groom's binding is test-only, not the production binding schema.")

    layout(s)
    s["fileName"].setValue(os.path.abspath(a.output))
    s.save()
    print("wrote %s (%dx%d, %d samples, frame %d)" % (a.output, a.width, height, a.samples, a.frame))


if __name__ == "__main__":
    main()
