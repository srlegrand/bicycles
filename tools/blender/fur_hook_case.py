# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Run after blender/alab_scene.py --custom-blender (without --render) in the custom
Blender build: changes the ALab scene for one case of test_custom_blender.sh,
renders it to $FURTEST_OUT and exits 0 when an image was written, 2 when not.

FURTEST_CASE: full (as set up), no_skin (the Fur object names no skin),
cube_skin (its skin is a cube the groom does not fit), no_groom (no groom
file), missing_groom (a groom file that is not there), empty_groom (a .balb
file of no bytes), disabled (Fur off), no_material (the Fur object's own
colour instead of its material)."""

import os
import sys

import bpy

case = os.environ.get("FURTEST_CASE", "full")
out = os.environ["FURTEST_OUT"]
scene = bpy.context.scene
fur = next(o for o in scene.objects if o.type == 'EMPTY' and o.bicycles_fur.enabled)
s = fur.bicycles_fur
if case == "no_skin":
    s.skin = None
elif case == "cube_skin":
    bpy.ops.mesh.primitive_cube_add(size=0.1, location=s.skin.matrix_world.translation)
    s.skin = bpy.context.active_object
elif case == "no_groom":
    s.filepath = ""
elif case == "missing_groom":
    s.filepath = os.path.join(os.path.dirname(out), "not_there.balb")
elif case == "empty_groom":
    path = os.path.join(os.path.dirname(out), "empty.balb")
    open(path, "wb").close()
    s.filepath = path
elif case == "disabled":
    s.enabled = False
elif case == "no_material":
    s.material = None
    s.color = (0.9, 0.6, 0.3)
elif case != "full":
    print("Unknown FURTEST_CASE " + case, file=sys.stderr)
    sys.exit(1)

scene.render.filepath = out
scene.render.image_settings.file_format = 'PNG'
try:
    bpy.ops.render.render(write_still=True)
except RuntimeError as e:
    print("Render error: %s" % e)
ok = os.path.isfile(out)
print("FURTEST %s: %s" % (case, "written " + out if ok else "no image"))
sys.exit(0 if ok else 2)
