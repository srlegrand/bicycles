# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Write a small synthetic file in the alab_export.py layout, for testing
bicycles_alabtest without ALab data, including broken inputs.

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    ap.add_argument("--strands", type=int, default=2000)
    ap.add_argument("--cvs", type=int, default=5)
    ap.add_argument("--no-skin-flag", action="store_true", help="mark no mesh as the skin")
    ap.add_argument("--bad-triangle", action="store_true", help="bind a strand to a triangle that does not exist")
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

    with open(a.output, "wb") as f:
        f.write(b"BALB")
        f.write(struct.pack("<II", 1, 1))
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


if __name__ == "__main__":
    main()
