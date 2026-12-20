# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

# Shader edits in an interactive Bicycles render of the ALab stoat in Gaffer,
# as one makes them in the UI after ./gaffer.sh: renders the script
# interactively, grades the fur's colour (a Mix Color node multiplying the
# groom's strand_color, put before the fur's Principled BSDF), then changes
# the skin's colour, and times how long each edit takes to show with the fur
# kept (its chunks take the new shader in place, its keys and BVHs kept,
# GafferBicycles plan item 6 slice 16) against the fur grade with the fur made
# again (an edit to the skin's attributes alongside it, as every shader edit
# did before). Writes the pictures after each edit and prints how many times
# the fur was made and took a shader in place (bicycles:queryFurs).
#   gaffer env python tools/bicycles/gaffer_shader_test.py SCRIPT OUT_DIR
# SCRIPT is written by tools/bicycles/gaffer_alab.py. Exit code 0 when the
# fur was made once for the shader edits, and the graded picture is the one
# the fur made again gives; 1 otherwise.
# ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

import os
import sys
import time

import imath

import IECore
import IECoreScene
import IECoreImage

import Gaffer
import GafferScene

Renderer = GafferScene.Private.IECoreScenePreview.Renderer

SKIN = "/root/body_M_hrc/GEO/body_M_geo"


def image():
    return IECoreImage.ImageDisplayDriver.storedImage("bicyclesShader")


def header():
    i = image()
    if i is None:
        return {}
    return {k: v.value for k, v in i.blindData().items() if k.startswith("bicycles:")}


def channels(i):
    return [list(i[c]) for c in ("R", "G", "B")]


def difference(a, b):
    n = len(a[0])
    return sum(abs(x - y) for ca, cb in zip(a, b) for x, y in zip(ca, cb)) / (3 * n)


def brightness(c):
    return sum(sum(x) for x in c) / (3 * len(c[0]))


# Waits for the display to differ from `before` (the edit shows), then for
# the render to finish (the picture unchanged for `still` seconds). Returns
# the seconds to the first changed picture and to the finished one.
def wait(before, start, timeout=1800, still=6.0):
    first = None
    last = None
    last_change = None
    while time.time() - start < timeout:
        time.sleep(0.25)
        i = image()
        if i is None:
            continue
        c = channels(i)
        if first is None:
            if before is None or difference(c, before) > 0.002:
                first = time.time() - start
                last, last_change = c, time.time()
            continue
        if difference(c, last) > 1e-7:
            last, last_change = c, time.time()
        elif time.time() - last_change > still:
            return first, last_change - start, last
    raise RuntimeError("the render did not finish within %d s" % timeout)


def write(c, width, height, path):
    i = IECoreImage.ImagePrimitive(imath.Box2i(imath.V2i(0), imath.V2i(width - 1, height - 1)),
                                   imath.Box2i(imath.V2i(0), imath.V2i(width - 1, height - 1)))
    for name, values in zip(("R", "G", "B"), c):
        i[name] = IECore.FloatVectorData(values)
    IECore.Writer.create(i, path).write()


def main():
    if len(sys.argv) != 3:
        sys.stderr.write("usage: gaffer env python gaffer_shader_test.py SCRIPT OUT_DIR\n")
        return 1
    script_path, out_dir = sys.argv[1], sys.argv[2]
    os.makedirs(out_dir, exist_ok=True)
    s = Gaffer.ScriptNode()
    s["fileName"].setValue(script_path)
    s.load()
    for node in ("FurShader", "FurColour", "MeshShader", "InteractiveOutputs"):
        if node not in s:
            sys.stderr.write("%s has no %s node: write it with gaffer_alab.py\n" % (script_path, node))
            return 1
    import GafferCycles

    # The fur's grade: the groom's colour times a warm colour, put between
    # the fur's colour and its BSDF when the edit is made.
    s["FurGrade"] = GafferCycles.CyclesShader()
    s["FurGrade"].loadShader("mix_color")
    s["FurGrade"]["parameters"]["blend_type"].setValue("multiply")
    s["FurGrade"]["parameters"]["fac"].setValue(1.0)
    s["FurGrade"]["parameters"]["a"].setInput(s["FurColour"]["out"]["color"])
    s["FurGrade"]["parameters"]["b"].setValue(imath.Color3f(1.0, 0.62, 0.3))
    grey = s["MeshShader"]["parameters"]["base_color"].getValue()

    # The skin's attributes, edited alongside the grade to make the fur again.
    s["RemakeFilter"] = GafferScene.PathFilter()
    s["RemakeFilter"]["paths"].setValue(IECore.StringVectorData([SKIN]))
    s["Remake"] = GafferScene.CustomAttributes()
    s["Remake"]["in"].setInput(s["InteractiveOutputs"]["in"].getInput())
    s["Remake"]["filter"].setInput(s["RemakeFilter"]["out"])
    s["Remake"]["attributes"].addChild(Gaffer.NameValuePlug("user:remake", 0, True, "remake",
                                                            flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
    s["Display"] = GafferScene.Outputs()
    s["Display"]["in"].setInput(s["Remake"]["out"])
    s["Display"].addOutput("display", IECoreScene.Output(
        "bicyclesShader", "ieDisplay", "rgba", {"driverType": "ImageDisplayDriver", "handle": "bicyclesShader"}))

    renderer = Renderer.create("Bicycles", Renderer.RenderType.Interactive)
    controller = GafferScene.RenderController(s["Display"]["out"], s.context(), renderer)
    controller.setMinimumExpansionDepth(1000)

    def edit(f):
        renderer.pause()
        f()
        controller.update()
        start = time.time()
        renderer.render()
        return start

    def query():
        furs = renderer.command("bicycles:queryFurs", {})
        if "/fur" not in furs:
            return None, None
        return furs["/fur"]["made"].value, furs["/fur"]["shaderFollowed"].value

    def grade(on):
        if on:
            s["FurShader"]["parameters"]["base_color"].setInput(s["FurGrade"]["out"]["result"])
        else:
            s["FurShader"]["parameters"]["base_color"].setInput(s["FurColour"]["out"]["color"])

    controller.update()
    start = time.time()
    renderer.render()
    first, done, rest = wait(None, start, still=10.0)
    i = image()
    width = i.displayWindow.size().x + 1
    height = i.displayWindow.size().y + 1
    h = header()
    made0 = query()
    print("start: first picture %.1f s, finished %.1f s, made %s, strands %s, degradation %s" % (
        first, done, made0, h.get("bicycles:fur:/fur:strands"), h.get("bicycles:degradation")))
    write(rest, width, height, os.path.join(out_dir, "start.exr"))

    # The fur graded: its chunks take the new shader in place.
    start = edit(lambda: grade(True))
    first, done, graded = wait(rest, start)
    made1 = query()
    print("fur graded in place: first picture %.2f s, finished %.1f s, made %s" % (first, done, made1))
    write(graded, width, height, os.path.join(out_dir, "fur_graded.exr"))

    # The skin's colour: the fur is left alone.
    start = edit(lambda: s["MeshShader"]["parameters"]["base_color"].setValue(imath.Color3f(0.2, 0.3, 0.45)))
    first, done, skin = wait(graded, start)
    made2 = query()
    print("skin colour changed: first picture %.2f s, finished %.1f s, made %s" % (first, done, made2))
    write(skin, width, height, os.path.join(out_dir, "skin_colour.exr"))

    # Both undone: the picture it started with.
    start = edit(lambda: (grade(False), s["MeshShader"]["parameters"]["base_color"].setValue(grey)))
    first_back, done_back, back = wait(skin, start)
    made3 = query()
    print("both undone: first picture %.2f s, finished %.1f s, made %s" % (first_back, done_back, made3))

    # The grade again with the skin's attributes edited too: the fur made
    # again, as every shader edit did before.
    start = edit(lambda: (grade(True), s["Remake"]["attributes"]["remake"]["value"].setValue(1)))
    first_remade, done_remade, remade = wait(back, start)
    made4 = query()
    print("fur graded, made again: first picture %.2f s, finished %.1f s, made %s" % (first_remade, done_remade, made4))
    write(remade, width, height, os.path.join(out_dir, "fur_graded_made_again.exr"))

    renderer.pause()
    del controller, renderer

    d_back = difference(back, rest)
    d_graded = difference(graded, remade)
    d_edit = difference(graded, rest)
    print("mean brightness: start %.5f, fur graded in place %.5f, skin colour %.5f, fur graded and made again %.5f" % (
        brightness(rest), brightness(graded), brightness(skin), brightness(remade)))
    print("mean absolute difference: graded against start %.5f, back against start %.5f, "
          "graded in place against made again %.5f" % (d_edit, d_back, d_graded))
    ok = (made0[0] == 1 and made1[0] == 1 and made2[0] == 1 and made3[0] == 1 and made4[0] == 2
          and made1[1] >= 1 and d_edit > 0.002 and d_graded < 0.01 and d_back < 0.01)
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
