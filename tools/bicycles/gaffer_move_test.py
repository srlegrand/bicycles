# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

# The ALab stoat moved in an interactive Bicycles render in Gaffer, as
# ./gaffer.sh --move lets one do in the UI: renders the script interactively,
# moves the stoat (MoveStoat) and times how long the moved stoat takes to
# show, the fur moved in place (its keys and BVHs kept), against the same move
# with the fur made again (an edit to the skin's attributes alongside the
# move, as every move did before). Writes the pictures after each move and
# prints how many times the fur was made (the renderer's bicycles:queryFurs).
#   gaffer env python tools/bicycles/gaffer_move_test.py SCRIPT OUT_DIR MOVE_FRACTION
# SCRIPT is written by tools/bicycles/gaffer_alab.py with --move 0. Exit code 0
# when the fur moved in place and showed where the batch render of the moved
# stoat shows it, 1 otherwise. When the degradation ladder gave the fur linear
# curves (a memory cap too small for it as Catmull-Rom, BICYCLES_MEMORY_CAP_GB),
# every move makes the fur again instead, so which of its chunks are far enough
# from the camera for linear curves is chosen again where the stoat went : then
# each move is expected to make it once, and the moved stoat to show the same
# picture as the move with the skin's attributes edited too.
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
    return IECoreImage.ImageDisplayDriver.storedImage("bicyclesMove")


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
    if len(sys.argv) != 4:
        sys.stderr.write("usage: gaffer env python gaffer_move_test.py SCRIPT OUT_DIR MOVE_FRACTION\n")
        return 1
    script_path, out_dir, fraction = sys.argv[1], sys.argv[2], float(sys.argv[3])
    os.makedirs(out_dir, exist_ok=True)
    s = Gaffer.ScriptNode()
    s["fileName"].setValue(script_path)
    s.load()
    if "MoveStoat" not in s:
        sys.stderr.write("%s has no MoveStoat node: write it with gaffer_alab.py --move 0\n" % script_path)
        return 1
    step = s["MoveStoat"]["transform"]["translate"].getValue()
    # The skin's width to the right, from the script's own Transform node
    # (gaffer_alab.py --move 0 leaves it at 0) : measured here again.
    with Gaffer.Context(s.context()):
        skin = s["Merge"]["out"].object(SKIN)
        skin_world = s["Merge"]["out"].fullTransform(SKIN)
        camera = s["Options"]["out"].globals()["option:render:camera"].value
        cam_world = s["Options"]["out"].fullTransform(camera)
    right = imath.V3f()
    cam_world.multDirMatrix(imath.V3f(1, 0, 0), right)
    right.normalize()
    along = [(p * skin_world).dot(right) for p in skin["P"].data]
    offset = right * (fraction * (max(along) - min(along)))

    # The skin's attributes, edited alongside a move to make the fur again.
    s["RemakeFilter"] = GafferScene.PathFilter()
    s["RemakeFilter"]["paths"].setValue(IECore.StringVectorData([SKIN]))
    s["Remake"] = GafferScene.CustomAttributes()
    # Before the script's own outputs (the Catalogue's and the files'): the
    # display here is the only output.
    s["Remake"]["in"].setInput(s["InteractiveOutputs"]["in"].getInput())
    s["Remake"]["filter"].setInput(s["RemakeFilter"]["out"])
    s["Remake"]["attributes"].addChild(Gaffer.NameValuePlug("user:remake", 0, True, "remake",
                                                            flags=Gaffer.Plug.Flags.Default | Gaffer.Plug.Flags.Dynamic))
    s["Display"] = GafferScene.Outputs()
    s["Display"]["in"].setInput(s["Remake"]["out"])
    s["Display"].addOutput("display", IECoreScene.Output(
        "bicyclesMove", "ieDisplay", "rgba", {"driverType": "ImageDisplayDriver", "handle": "bicyclesMove"}))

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

    controller.update()
    start = time.time()
    renderer.render()
    first, done, rest = wait(None, start, still=10.0)
    i = image()
    width = i.displayWindow.size().x + 1
    height = i.displayWindow.size().y + 1
    h = header()

    def made():
        furs = renderer.command("bicycles:queryFurs", {})
        return furs["/fur"]["made"].value if "/fur" in furs else None

    made0 = made()
    print("start: first picture %.1f s, finished %.1f s, made %s, strands %s, degradation %s, linear %s" % (
        first, done, made0, h.get("bicycles:fur:/fur:strands"), h.get("bicycles:degradation"),
        h.get("bicycles:fur:/fur:linear")))
    linear = "linear_curves" in (h.get("bicycles:degradation") or "")
    if linear:
        print("the degradation ladder gave the fur linear curves: each move makes it again")
    # Times made after the first move, the move back and the move with the
    # skin's attributes edited (the linear curves rung made the fur a second
    # time before the first picture).
    expected = (made0 + 1, made0 + 2, made0 + 3) if linear else (1, 1, 2)
    write(rest, width, height, os.path.join(out_dir, "start.exr"))

    # Moved : the fur moved in place.
    start = edit(lambda: s["MoveStoat"]["transform"]["translate"].setValue(step + offset))
    first, done, moved = wait(rest, start)
    made1 = made()
    print("moved%s: first picture %.2f s, finished %.1f s, made %s, linear %s" % (
        ", fur made again" if linear else " in place", first, done, made1, header().get("bicycles:fur:/fur:linear")))
    write(moved, width, height, os.path.join(out_dir, "moved.exr"))

    # Back, then moved again with the skin's attributes edited too : the fur
    # made again, as every move did before.
    start = edit(lambda: s["MoveStoat"]["transform"]["translate"].setValue(step))
    first_back, done_back, back = wait(moved, start)
    made_back = made()
    print("back: first picture %.2f s, finished %.1f s, made %s" % (first_back, done_back, made_back))
    start = edit(lambda: (s["MoveStoat"]["transform"]["translate"].setValue(step + offset),
                          s["Remake"]["attributes"]["remake"]["value"].setValue(1)))
    first_remade, done_remade, remade = wait(back, start)
    made2 = made()
    print("moved with the skin's attributes edited: first picture %.2f s, finished %.1f s, made %s, linear %s" % (
        first_remade, done_remade, made2, header().get("bicycles:fur:/fur:linear")))
    write(remade, width, height, os.path.join(out_dir, "moved_made_again.exr"))

    renderer.pause()
    del controller, renderer

    d_back = difference(back, rest)
    d_moved = difference(moved, remade)
    print("mean brightness: start %.5f, moved %.5f, moved with the skin's attributes edited %.5f" % (
        brightness(rest), brightness(moved), brightness(remade)))
    print("mean absolute difference: back against start %.5f, moved against moved with the attributes edited %.5f" % (
        d_back, d_moved))
    ok = (linear or made0 == 1) and (made1, made_back, made2) == expected and d_moved < 0.01 and d_back < 0.01
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
