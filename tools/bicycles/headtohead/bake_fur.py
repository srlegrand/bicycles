# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Write the ALab stoat's baked fur at whole cache frames, for the stock
Cycles side of the head-to-head (plan item 1). Test tool only.

Stock Cycles has no fur of its own: a host gives it the fur baked per frame,
and for motion blur it reads the cache at each motion step, between the two
cache frames around it (as Blender's Cycles does through a USD or Alembic
cache). This writes those cache frames, read exactly as alab_export.py reads
the fur (same strands in the same order, Catmull-Rom points in world space),
so stock Cycles renders the same strands Bicycles makes from its groom.

Layout (little endian):
  char[4] "BFRB", u32 version 1, u32 strand count, i32[strands] points per
  strand, u64 point count, u32 frame count F, f32[F] frames, then per frame
  f32[3 * points] world positions and f32[points] radii.

ALab is (c) Netflix Animation Studios, ASWF Asset License.
"""

import argparse
import math
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np  # noqa: E402
from pxr import Usd, UsdGeom  # noqa: E402

import alab_export as ae  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fur", required=True, nargs="+", help="ALab baked_procedurals clip.usd and stoat.usd")
    ap.add_argument("--geo", required=True, help="stoat render_high geocache cache.usda")
    ap.add_argument("--frame", type=float, required=True, help="render frame")
    ap.add_argument("--shutter", type=float, default=0.5, help="shutter in frames, centred on --frame")
    ap.add_argument("--offset", type=float, default=0.0,
                    help="read the cache this many frames later (a time-offset copy of the herd)")
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    if not (math.isfinite(a.frame) and a.frame == int(a.frame) and a.frame >= 0):
        ap.error("--frame must be a whole frame number")
    if not (0.0 < a.shutter <= 2.0):
        ap.error("--shutter must be more than 0 and at most 2 frames")
    t0 = a.frame + a.offset - 0.5 * a.shutter
    t1 = a.frame + a.offset + 0.5 * a.shutter
    frames = list(range(int(math.floor(t0)), int(math.ceil(t1)) + 1))
    ae.check_fur_frames(a.fur, frames)

    geo = Usd.Stage.Open(a.geo)
    skin_prim = geo.GetPrimAtPath(ae.SKIN_MESH)
    if not skin_prim:
        sys.exit("skin mesh %s not found" % ae.SKIN_MESH)
    counts = None
    tmp = a.output + ".part"
    with open(tmp, "wb") as f:
        for i, fr in enumerate(frames):
            # The fur is baked in the skin's space: its world transform of that frame.
            skin_m = ae.matrix_np(UsdGeom.XformCache(fr).GetLocalToWorldTransform(skin_prim))
            c, pts, w = ae.read_fur(a.fur, fr, skin_m, 1)
            if counts is None:
                counts = c
                f.write(b"BFRB")
                f.write(struct.pack("<II", 1, len(counts)))
                f.write(np.ascontiguousarray(counts, dtype="<i4").tobytes())
                f.write(struct.pack("<QI", len(pts), len(frames)))
                f.write(struct.pack("<%df" % len(frames), *[float(x) for x in frames]))
            elif not np.array_equal(c, counts):
                sys.exit("the fur changes topology between frames %g and %g" % (frames[0], fr))
            f.write(np.ascontiguousarray(pts, dtype="<f4").tobytes())
            f.write(np.ascontiguousarray(0.5 * np.maximum(w, 0.0), dtype="<f4").tobytes())
            print("cache frame %g: %d strands, %d points" % (fr, len(counts), len(pts)))
            del pts, w
    os.replace(tmp, a.output)
    print("-> %s" % a.output)


if __name__ == "__main__":
    main()
