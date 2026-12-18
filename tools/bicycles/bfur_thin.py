#!/usr/bin/env python3
"""Writes a test .bfur groom holding every Nth strand of another:

    bfur_thin.py IN.bfur OUT.bfur STEP

For trying several ALab stoats on a machine without room for all their fur
(./gaffer.sh --instance with STRAND_STEP). Test-only, like the .bfur format
(alab_export.py --groom-output). Needs numpy. Exits 1 with a message on a
bad argument or a file that is not a whole .bfur groom.
"""

import os
import struct
import sys


def fail(message):
    sys.stderr.write("bfur_thin.py: %s\n" % message)
    sys.exit(1)


def main():
    if len(sys.argv) != 4:
        fail("usage: bfur_thin.py IN.bfur OUT.bfur STEP")
    src, dst, step = sys.argv[1], sys.argv[2], sys.argv[3]
    if not step.isdigit() or not 1 <= int(step) <= 1000:
        fail("STEP must be a whole number from 1 to 1000, not %r" % step)
    step = int(step)
    try:
        import numpy as np
    except ImportError:
        fail("numpy is missing: python3 -m pip install --user numpy")
    try:
        data = np.memmap(src, dtype=np.uint8, mode="r")
    except (OSError, ValueError) as e:
        fail("cannot read %s: %s" % (src, e))

    at = 0

    def take(dtype, count):
        nonlocal at
        size = np.dtype(dtype).itemsize * count
        if at + size > len(data):
            fail("%s is truncated or not a .bfur groom" % src)
        a = np.frombuffer(data, dtype=dtype, count=count, offset=at)
        at += size
        return a

    if len(data) < 12 or bytes(data[:4]) != b"BFUR":
        fail("%s is not a .bfur groom" % src)
    at = 4
    version, n = (int(v) for v in take("<u4", 2))
    if version != 1:
        fail("%s has version %d, this tool reads version 1" % (src, version))
    counts = take("<i4", n)
    if (counts < 0).any():
        fail("%s is corrupt (negative point count)" % src)
    num_points = int(take("<u8", 1)[0])
    if int(counts.sum(dtype=np.int64)) != num_points:
        fail("%s is corrupt (its strands do not add up to its points)" % src)
    points = take("<f4", 3 * num_points).reshape(-1, 3)
    radius = take("<f4", num_points)
    colour = take("<f4", 3 * n).reshape(-1, 3)
    tris = take("<i4", n)
    bary = take("<f4", 2 * n).reshape(-1, 2)
    num_rest = int(take("<u4", 1)[0])
    rest = take("<f4", 3 * num_rest)

    keep = np.arange(0, n, step)
    kept_counts = counts[keep]
    strand_kept = np.zeros(n, dtype=bool)
    strand_kept[keep] = True
    point_index = np.flatnonzero(np.repeat(strand_kept, counts))

    tmp = dst + ".part"
    with open(tmp, "wb") as f:
        f.write(b"BFUR" + struct.pack("<II", 1, len(keep)))
        f.write(kept_counts.astype("<i4").tobytes())
        f.write(struct.pack("<Q", len(point_index)))
        f.write(points[point_index].astype("<f4").tobytes())
        f.write(radius[point_index].astype("<f4").tobytes())
        f.write(colour[keep].astype("<f4").tobytes())
        f.write(tris[keep].astype("<i4").tobytes())
        f.write(bary[keep].astype("<f4").tobytes())
        f.write(struct.pack("<I", num_rest))
        f.write(rest.astype("<f4").tobytes())
    os.replace(tmp, dst)
    print("%s: %d of %d strands, %d points" % (dst, len(keep), n, len(point_index)))


main()
