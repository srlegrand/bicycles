# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Write a small synthetic file in the alab_export.py layout, for testing
bicycles_alabtest without ALab data, including broken inputs.

With --moved, writes version 2: the fur and binding at a bind frame, the
skin at a render frame where the whole sphere has turned and moved (a rigid
motion), and the fur moved the same way as the reference. FurProcedural must
then match the reference to float precision.

With --motion-steps, writes version 3: the camera and the skin at each motion
step, the skin turning about Y over the shutter (--motion-steps and --shutter
are written as given, so broken values can be tried).

Python standard library only.
"""

import argparse
import math
import random
import struct


def sphere(rings=16, segments=32):
    verts = [(0.0, 1.0, 0.0)]
    for r in range(1, rings):
        t = math.pi * r / rings
        for s in range(segments):
            p = 2 * math.pi * s / segments
            verts.append((math.sin(t) * math.cos(p), math.cos(t), math.sin(t) * math.sin(p)))
    verts.append((0.0, -1.0, 0.0))
    tris = []
    for s in range(segments):
        tris.append((0, 1 + (s + 1) % segments, 1 + s))
    for r in range(rings - 2):
        for s in range(segments):
            a = 1 + r * segments + s
            b = 1 + r * segments + (s + 1) % segments
            c = 1 + (r + 1) * segments + s
            d = 1 + (r + 1) * segments + (s + 1) % segments
            tris += [(a, b, d), (a, d, c)]
    last = len(verts) - 1
    base = 1 + (rings - 2) * segments
    for s in range(segments):
        tris.append((last, base + s, base + (s + 1) % segments))
    return verts, tris


def rigid(p):
    """The motion of the --moved render frame: 40 degrees about a tilted axis,
    then a shift."""
    ax = (0.3, 0.9, 0.3)
    n = math.sqrt(sum(x * x for x in ax))
    k = tuple(x / n for x in ax)
    a = math.radians(40.0)
    c, s = math.cos(a), math.sin(a)
    kxp = (k[1] * p[2] - k[2] * p[1], k[2] * p[0] - k[0] * p[2], k[0] * p[1] - k[1] * p[0])
    kdp = sum(k[j] * p[j] for j in range(3))
    r = tuple(p[j] * c + kxp[j] * s + k[j] * kdp * (1 - c) for j in range(3))
    return (r[0] + 0.25, r[1] - 0.1, r[2] + 0.05)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    ap.add_argument("--strands", type=int, default=2000)
    ap.add_argument("--cvs", type=int, default=5)
    ap.add_argument("--no-skin-flag", action="store_true", help="mark no mesh as the skin")
    ap.add_argument("--bad-triangle", action="store_true", help="bind a strand to a triangle that does not exist")
    ap.add_argument("--moved", action="store_true",
                    help="version 2: skin and reference fur rigidly moved from the bind frame")
    ap.add_argument("--reference-offset", type=float, default=0.0,
                    help="with --moved, shift the reference fur by this much along x")
    ap.add_argument("--rest-verts", type=int, default=-1,
                    help="with --moved, write this many rest skin vertices instead of the skin's")
    ap.add_argument("--motion-steps", type=int, default=None,
                    help="version 3: this many motion steps (written as given, even when invalid)")
    ap.add_argument("--shutter", type=float, default=0.5, help="version 3: shutter in frames")
    ap.add_argument("--turn", type=float, default=20.0,
                    help="version 3: degrees the skin turns about Y over the shutter")
    a = ap.parse_args()

    verts, tris = sphere()
    rng = random.Random(3)
    counts, pts, radii, cols, rtri, rbary = [], [], [], [], [], []
    for i in range(a.strands):
        t = rng.randrange(len(tris))
        u, v = rng.random(), rng.random()
        if u + v > 1:
            u, v = 1 - u, 1 - v
        A, B, C = (verts[k] for k in tris[t])
        root = tuple((1 - u - v) * A[j] + u * B[j] + v * C[j] for j in range(3))
        n = math.sqrt(sum(x * x for x in root)) or 1.0
        counts.append(a.cvs)
        for k in range(a.cvs):
            f = k / max(a.cvs - 1, 1)
            pts.append(tuple(root[j] + root[j] / n * 0.3 * f for j in range(3)))
            radii.append(0.01 * (1 - 0.8 * f))
        cols.append((0.6, 0.4, 0.25))
        rtri.append(len(tris) + 5 if (a.bad_triangle and i == 0) else t)
        rbary.append((u, v))

    rest_verts = verts
    if a.moved:
        verts = [rigid(p) for p in rest_verts]
        reference = [rigid(p) for p in pts]
        reference = [(p[0] + a.reference_offset, p[1], p[2]) for p in reference]
        if a.rest_verts >= 0:
            rest_verts = (rest_verts * (a.rest_verts // len(rest_verts) + 1))[:a.rest_verts]

    with open(a.output, "wb") as f:
        f.write(b"BALB")
        version = 3 if a.motion_steps is not None else (2 if a.moved else 1)
        f.write(struct.pack("<II", version, 2 if a.moved else 1))
        # Camera 4 units back on +Z looking down -Z (USD convention).
        f.write(struct.pack("<16d", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 4, 1))
        f.write(struct.pack("<5f", 35.0, 36.0, 24.0, 0.1, 1000.0))
        f.write(struct.pack("<I", 1))
        name = b"/skin"
        f.write(struct.pack("<I", len(name)))
        f.write(name)
        f.write(struct.pack("<I3f", 0 if a.no_skin_flag else 1, 0.5, 0.5, 0.5))
        f.write(struct.pack("<I", len(verts)))
        for p in verts:
            f.write(struct.pack("<3f", *p))
        f.write(struct.pack("<I", len(tris)))
        for t in tris:
            f.write(struct.pack("<3i", *t))
        f.write(struct.pack("<I", len(counts)))
        f.write(struct.pack("<%di" % len(counts), *counts))
        f.write(struct.pack("<Q", len(pts)))
        for p in pts:
            f.write(struct.pack("<3f", *p))
        f.write(struct.pack("<%df" % len(radii), *radii))
        for c in cols:
            f.write(struct.pack("<3f", *c))
        f.write(struct.pack("<%di" % len(rtri), *rtri))
        for b in rbary:
            f.write(struct.pack("<2f", *b))
        if a.moved:
            f.write(struct.pack("<II", 1, len(rest_verts)))
            for p in rest_verts:
                f.write(struct.pack("<3f", *p))
            f.write(struct.pack("<Q", len(reference)))
            for p in reference:
                f.write(struct.pack("<3f", *p))
        elif version >= 2:
            f.write(struct.pack("<IIQ", 1, 0, 0))
        if version >= 3:
            m = a.motion_steps
            f.write(struct.pack("<If", m, a.shutter))
            if m > 0:
                for k in range(m):
                    # The camera slides a little along X over the shutter.
                    x = 0.05 * (k / max(m - 1, 1) - 0.5)
                    f.write(struct.pack("<16d", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 4, 1))
                for k in range(m):
                    ang = math.radians(a.turn * (k / max(m - 1, 1) - 0.5))
                    c, sn = math.cos(ang), math.sin(ang)
                    for p in verts:
                        f.write(struct.pack("<3f", c * p[0] + sn * p[2], p[1], -sn * p[0] + c * p[2]))


if __name__ == "__main__":
    main()
