# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Export one frame of the ALab stoat for bicycles_alabtest.

Test tool only. Reads the baked fur (ALab baked_procedurals), the animated
skin and props (ALab techvars geocache) and the shot camera at one frame and
writes them to a small binary file. Needs usd-core, numpy, scipy, opencv-python
and oiiotool.

The fur is converted from USD cubic B-spline to points a Catmull-Rom curve
can pass through: each B-spline segment is evaluated at t = 0 and 0.5, plus
the end of the last segment. Widths become radii the same way.

With --bind-frame, the fur and the binding come from that frame (the rest
pose) and the meshes and camera from --frame; the baked fur of --frame is
stored as the reference bicycles_alabtest --compare measures against.

With --motion-steps M (odd, 3 or more), the file (version 3) also holds the
camera and every mesh at M times over a shutter of --shutter frames centred on
--frame, for motion blur. Without it the file is version 2 as before.

Layout (little endian), version 2 (version 1 ends after the root barycentrics):
  char[4] "BALB", u32 version, u32 frame
  camera: f64[16] camera-to-world (USD row vectors), f32 focal, f32 h aperture,
          f32 v aperture, f32 near, f32 far
  u32 mesh count, per mesh: u32 name length, name bytes, u32 flags (1 = skin),
          f32[3] colour, u32 vertex count, f32[3 * n] world positions,
          u32 triangle count, i32[3 * t] indices
  u32 strand count, i32[strands] points per strand, u64 point count,
          f32[3 * points] world positions, f32[points] radii,
          f32[3 * strands] colour, i32[strands] skin triangle of the root,
          f32[2 * strands] root barycentrics (u, v) on that triangle
  u32 bind frame, u32 rest skin vertex count (0 or the skin's), f32[3 * n]
          skin positions at the bind frame,
  u64 reference point count (0 or the point count), f32[3 * n] baked fur at
          the render frame
  Version 3 adds: u32 motion step count M (0, or odd from 3 to 129), f32
          shutter in frames, then when M > 0: f64[16 * M] camera-to-world per
          step (shutter open to close), and per mesh, in the order above,
          f32[3 * vertices * M] world positions per step (the middle step is
          the render frame)
  The binding is test-only: each root bound to its closest point on the skin
  at the bind frame. It is not the production binding schema.

ALab is (c) Netflix Animation Studios, ASWF Asset License.
"""

import argparse
import math
import struct
import sys

import numpy as np
from pxr import Usd, UsdGeom

FUR_PRIM = "/root/stoat/body_M_hrc/GEO/%s/procedural/output/curves"
FUR_GROUPS = ["alfro_body_main", "alfro_body_short", "alfro_head_A", "alfro_head_B", "alfro_tail_main"]
SKIN_MESH = "/root/body_M_hrc/GEO/body_M_geo"
SKIN_UVS = "/GEO/body_M_geo"
CAMERA = "/root/renderCam_hrc/renderCam_buffer/renderCam_srt/renderCam"


def matrix_np(m):
    return np.array([[m[r][c] for c in range(4)] for r in range(4)], dtype=np.float64)


def to_world(points, m):
    p = np.asarray(points, dtype=np.float64)
    return (p @ m[:3, :3] + m[3, :3]).astype(np.float32)


def triangulate(counts, indices, orientation):
    """Fan triangulation. Returns vertex indices and face-vertex (corner)
    indices per triangle."""
    counts = np.asarray(counts, dtype=np.int64)
    indices = np.asarray(indices, dtype=np.int64)
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    corners = []
    for k in np.unique(counts):
        if k < 3:
            continue
        sel = starts[counts == k]
        for j in range(1, k - 1):
            corners.append(np.stack([sel, sel + j, sel + j + 1], axis=1))
    if not corners:
        return np.zeros((0, 3), dtype=np.int32), np.zeros((0, 3), dtype=np.int64)
    c = np.concatenate(corners)
    if orientation == "leftHanded":
        c = c[:, [0, 2, 1]]
    return indices[c].astype(np.int32), c


def cortex_triangle_order(counts):
    """Index in Cortex's MeshAlgo::triangulate (which Gaffer uses before
    rendering) of each triangle `triangulate` returns. Both fan the faces from
    their first corner; Cortex keeps each face's triangles together, in face
    order."""
    counts = np.asarray(counts, dtype=np.int64)
    per_face = np.maximum(counts - 2, 0)
    offset = np.concatenate([[0], np.cumsum(per_face)[:-1]])
    faces = np.arange(len(counts))
    out = []
    for k in np.unique(counts):
        if k < 3:
            continue
        sel = faces[counts == k]
        for j in range(1, k - 1):
            out.append(offset[sel] + (j - 1))
    return np.concatenate(out).astype(np.int32) if out else np.zeros(0, dtype=np.int32)


def closest_on_triangles(p, a, b, c):
    """Closest point on triangles (a, b, c) to points p, all (n, 3). Returns
    squared distance and barycentrics (u, v) with q = a + u (b - a) + v (c - a).
    Ericson, Real-Time Collision Detection 5.1.5, vectorised."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = va + vb + vc
        u = np.where(denom != 0, vb / denom, 0.0)
        v = np.where(denom != 0, vc / denom, 0.0)
        # Edge and vertex regions, later rules override earlier ones.
        t_ab = np.clip(d1 / (d1 - d3), 0, 1)
        m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
        u, v = np.where(m, t_ab, u), np.where(m, 0.0, v)
        t_ac = np.clip(d2 / (d2 - d6), 0, 1)
        m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
        u, v = np.where(m, 0.0, u), np.where(m, t_ac, v)
        t_bc = np.clip((d4 - d3) / ((d4 - d3) + (d5 - d6)), 0, 1)
        m = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
        u, v = np.where(m, 1.0 - t_bc, u), np.where(m, t_bc, v)
        m = (d1 <= 0) & (d2 <= 0)
        u, v = np.where(m, 0.0, u), np.where(m, 0.0, v)
        m = (d3 >= 0) & (d4 <= d3)
        u, v = np.where(m, 1.0, u), np.where(m, 0.0, v)
        m = (d6 >= 0) & (d5 <= d6)
        u, v = np.where(m, 0.0, u), np.where(m, 1.0, v)
    q = a + u[:, None] * ab + v[:, None] * ac
    return ((p - q) ** 2).sum(1), u, v


def bind_roots(roots, verts, tris, k=16, batch=200000):
    """Test-only binding: each root to its closest point on the skin. Searches
    the k triangles with the nearest centroids."""
    from scipy.spatial import cKDTree
    centroids = verts[tris].mean(1)
    tree = cKDTree(centroids)
    tri_out = np.zeros(len(roots), dtype=np.int32)
    bary_out = np.zeros((len(roots), 2), dtype=np.float32)
    dist_out = np.zeros(len(roots), dtype=np.float32)
    k = min(k, len(tris))
    for s in range(0, len(roots), batch):
        p = roots[s:s + batch].astype(np.float64)
        _, cand = tree.query(p, k=k)
        cand = cand.reshape(len(p), k)
        best_d = np.full(len(p), np.inf)
        best_t = np.zeros(len(p), dtype=np.int64)
        best_u = np.zeros(len(p))
        best_v = np.zeros(len(p))
        for j in range(k):
            t = cand[:, j]
            tv = verts[tris[t]].astype(np.float64)
            d, u, v = closest_on_triangles(p, tv[:, 0], tv[:, 1], tv[:, 2])
            better = d < best_d
            best_d = np.where(better, d, best_d)
            best_t = np.where(better, t, best_t)
            best_u = np.where(better, u, best_u)
            best_v = np.where(better, v, best_v)
        tri_out[s:s + batch] = best_t
        bary_out[s:s + batch, 0] = best_u
        bary_out[s:s + batch, 1] = best_v
        dist_out[s:s + batch] = np.sqrt(best_d)
    return tri_out, bary_out, dist_out


def read_png16(path):
    """16-bit PNG as float RGB in [0, 1], rows top to bottom."""
    import cv2
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None or img.dtype != np.uint16 or img.ndim != 3:
        raise ValueError("%s is not a 16-bit colour PNG" % path)
    return img[:, :, 2::-1].astype(np.float32) / 65535.0


def sample_udim(texture_pattern, uv, tmpdir):
    """Nearest-texel lookup in a UDIM set. Missing tiles give mid grey."""
    import os
    import subprocess
    out = np.full((len(uv), 3), 0.18, dtype=np.float32)
    tile_u = np.floor(uv[:, 0]).astype(np.int64)
    tile_v = np.floor(uv[:, 1]).astype(np.int64)
    tiles = 1001 + tile_u + 10 * tile_v
    for tile in np.unique(tiles):
        src = texture_pattern.replace("<UDIM>", str(tile))
        if not os.path.exists(src):
            continue
        # Albedo stays in [0, 1], so 16-bit linear loses nothing that matters here.
        # PNG, not PPM: oiiotool 2.4 writes 16-bit PPM pixels at the wrong stride.
        dst = os.path.join(tmpdir, "tile_%d.png" % tile)
        subprocess.run(["oiiotool", src, "--ch", "0,1,2", "--clamp:min=0:max=1", "-d", "uint16", "-o", dst],
                       check=True)
        img = read_png16(dst)
        os.unlink(dst)
        h, w = img.shape[:2]
        sel = tiles == tile
        fu = uv[sel, 0] - tile_u[sel]
        fv = uv[sel, 1] - tile_v[sel]
        x = np.clip((fu * w).astype(np.int64), 0, w - 1)
        y = np.clip(((1.0 - fv) * h).astype(np.int64), 0, h - 1)
        out[sel] = img[y, x, :3]
    return out


def bspline_to_catmull_rom(counts, values):
    """Evaluates every uniform cubic B-spline segment at t = 0 and 0.5 and the
    last one also at t = 1. Strands of n points become 2 (n - 3) + 1 points."""
    counts = np.asarray(counts, dtype=np.int64)
    values = np.asarray(values)
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    out_counts = 2 * (counts - 3) + 1
    out_starts = np.concatenate([[0], np.cumsum(out_counts)[:-1]])
    out = np.zeros((int(out_counts.sum()),) + values.shape[1:], dtype=np.float32)
    # Basis weights for P[i], P[i+1], P[i+2], P[i+3].
    w0 = np.array([1, 4, 1, 0], dtype=np.float64) / 6.0
    w5 = np.array([1, 23, 23, 1], dtype=np.float64) / 48.0
    w1 = np.array([0, 1, 4, 1], dtype=np.float64) / 6.0
    for n in np.unique(counts):
        sel = counts == n
        s = starts[sel]
        o = out_starts[sel]
        for seg in range(n - 3):
            P = [values[s + seg + i] for i in range(4)]
            out[o + 2 * seg] = sum(w0[i] * P[i] for i in range(4))
            out[o + 2 * seg + 1] = sum(w5[i] * P[i] for i in range(4))
            if seg == n - 4:
                out[o + 2 * seg + 2] = sum(w1[i] * P[i] for i in range(4))
    return out_counts.astype(np.int32), out


def check_sampled(attr, t, what):
    """Stop when `t` lies outside the frames `attr` is baked at. USD holds the
    first or last sample outside them, which would give a pose of another frame
    without a word."""
    ts = attr.GetTimeSamples()
    if ts and not (ts[0] <= t <= ts[-1]):
        sys.exit("%s: time %g is outside the frames it is baked at (%g to %g)" % (what, t, ts[0], ts[-1]))


def check_clip(prim, t, what):
    """Stop when the value clip (ALab's payload files) that holds time `t` for
    `prim` is missing. USD only warns then and gives values from elsewhere."""
    p = prim
    while p and not p.IsPseudoRoot():
        api = Usd.ClipsAPI(p)
        for clip_set in (api.GetClips() or {}).keys():
            active = api.GetClipActive(clip_set)
            if not active:
                continue
            index = None
            for stage_time, clip_index in sorted((float(a[0]), int(a[1])) for a in active):
                if index is None or stage_time <= t:
                    index = clip_index
            assets = api.GetClipAssetPaths(clip_set)
            resolved = api.ComputeClipAssetPaths(clip_set)
            if index is None or index >= len(assets):
                continue
            if not resolved or index >= len(resolved) or not resolved[index].resolvedPath:
                sys.exit("%s: the file holding time %g (%s, a value clip of %s) is missing: "
                         "fetch it with tools/bicycles/alab_zip.py or alab_prepare.sh" % (
                             what, t, assets[index].path, p.GetPath()))
        p = p.GetParent()


def open_fur(path):
    fur = Usd.Stage.Open(path)
    # stoat.usd leaves the alfro variant unselected; the shot selects "render".
    fur.SetEditTarget(fur.GetSessionLayer())
    body = fur.GetPrimAtPath("/root/stoat/body_M_hrc")
    if body and body.GetVariantSets().HasVariantSet("alfro"):
        vs = body.GetVariantSet("alfro")
        if not vs.GetVariantSelection():
            vs.SetVariantSelection("render")
    return fur


def check_fur_frames(paths, frames):
    """Before any slow work: every fur group is baked at each of `frames` and
    the files holding them are there."""
    found = False
    for path in paths:
        fur = open_fur(path)
        for group in FUR_GROUPS:
            fur_prim = fur.GetPrimAtPath(FUR_PRIM % group)
            if not fur_prim:
                continue
            found = True
            for t in frames:
                check_sampled(UsdGeom.BasisCurves(fur_prim).GetPointsAttr(), t, "fur %s" % group)
                check_clip(fur_prim, t, "fur %s" % group)
    if not found:
        sys.exit("no fur found in %s" % " ".join(paths))


def read_fur(paths, frame, skin_m, strand_step):
    """Baked fur at `frame` as Catmull-Rom points in world space: per-strand
    point counts, points and widths."""
    # The baked fur is stored in the space of the skin mesh (body_M_geo), which
    # carries its own transform in the geocache: roots sit within 0.15 cm of a skin
    # vertex in that space and 120 cm away in world space.
    all_counts, all_pts, all_w = [], [], []
    for path in paths:
        fur = open_fur(path)
        for group in FUR_GROUPS:
            fur_prim = fur.GetPrimAtPath(FUR_PRIM % group)
            if not fur_prim:
                continue
            curves = UsdGeom.BasisCurves(fur_prim)
            kind = (curves.GetTypeAttr().Get(), curves.GetBasisAttr().Get(), curves.GetWrapAttr().Get())
            if kind != ("cubic", "bspline", "nonperiodic"):
                sys.exit("%s: unexpected curve type %s" % (group, kind))
            check_sampled(curves.GetPointsAttr(), frame, "fur %s" % group)
            check_clip(fur_prim, frame, "fur %s" % group)
            counts =np.asarray(curves.GetCurveVertexCountsAttr().Get(frame), dtype=np.int64)
            pts = np.asarray(curves.GetPointsAttr().Get(frame), dtype=np.float32)
            widths = np.asarray(curves.GetWidthsAttr().Get(frame), dtype=np.float32)
            if len(widths) != len(pts) or counts.sum() != len(pts) or counts.min() < 4:
                sys.exit("%s: fur sizes do not match" % group)
            if strand_step > 1:
                keep = np.zeros(len(counts), dtype=bool)
                keep[::strand_step] = True
                per_point = np.repeat(keep, counts)
                pts, widths, counts = pts[per_point], widths[per_point], counts[keep]
            print("fur %s at frame %g: %d strands" % (group, frame, len(counts)))
            c, p = bspline_to_catmull_rom(counts, pts)
            _, w = bspline_to_catmull_rom(counts, widths)
            all_counts.append(c)
            all_pts.append(p)
            all_w.append(w)
            del pts, widths, counts
    if not all_counts:
        sys.exit("no fur found at frame %g" % frame)
    return np.concatenate(all_counts), to_world(np.concatenate(all_pts), skin_m), np.concatenate(all_w)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fur", required=True, nargs="+",
                    help="baked_procedurals/clip.usd (body fur) and stoat.usd (short, head, tail fur)")
    ap.add_argument("--geo", required=True, help="stoat render_high geocache cache.usda")
    ap.add_argument("--camera", required=True, help="camera cache usd")
    ap.add_argument("--frame", type=float, required=True)
    ap.add_argument("--bind-frame", type=float,
                    help="frame of the rest pose and binding (default --frame); the baked fur of "
                         "--frame is then stored as the reference")
    ap.add_argument("--output", required=True)
    ap.add_argument("--strand-step", type=int, default=1, help="keep every Nth strand (test speed)")
    ap.add_argument("--uvs", help="stoat_body01 render_high modelling mesh, which holds the skin's st")
    ap.add_argument("--texture", help="fur colour UDIM set, e.g. .../stoat_body01_surfaceColor.<UDIM>.exr")
    ap.add_argument("--motion-steps", type=int, default=0,
                    help="motion blur: the camera and meshes at this many times (odd, 3 to 129) over "
                         "--shutter frames centred on --frame (version 3 file); 0, the default, none")
    ap.add_argument("--shutter", type=float, default=0.5,
                    help="shutter in frames for --motion-steps (default 0.5, Blender's and Gaffer's)")
    ap.add_argument("--groom-output",
                    help="also write the groom alone (.bfur) for hosts that bring their own skin, such as "
                         "Gaffer: in the skin's object space, bound to the triangles in the order Gaffer "
                         "renders them")
    ap.add_argument("--no-fur", action="store_true",
                    help="write the camera and the meshes (with their motion steps) without fur: a copy of "
                         "the character at another frame for bicycles_alabtest --herd-input, whose fur is "
                         "made from the main file's groom (plan item 5)")
    a = ap.parse_args()
    if a.no_fur and a.groom_output:
        ap.error("--no-fur writes no groom: leave out --groom-output")
    frame = a.frame
    if a.motion_steps != 0 and (a.motion_steps < 3 or a.motion_steps > 129 or a.motion_steps % 2 == 0):
        ap.error("--motion-steps must be 0, or odd from 3 to 129")
    if a.motion_steps and not (0.0 < a.shutter <= 10.0):
        ap.error("--shutter must be more than 0 and at most 10 frames")
    times = [frame + a.shutter * (k / (a.motion_steps - 1) - 0.5) for k in range(a.motion_steps)]
    for name, value in (("--frame", frame), ("--bind-frame", a.bind_frame)):
        if value is not None and not (math.isfinite(value) and value >= 0 and value == int(value)):
            ap.error("%s must be a whole frame number, 0 or more" % name)
    if not a.no_fur:
        check_fur_frames(a.fur, sorted({frame, frame if a.bind_frame is None else a.bind_frame}))

    cam_stage = Usd.Stage.Open(a.camera)
    cam_prim = cam_stage.GetPrimAtPath(CAMERA)
    cam = UsdGeom.Camera(cam_prim).GetCamera(frame)
    cam_m = matrix_np(UsdGeom.Xformable(cam_prim).ComputeLocalToWorldTransform(frame))

    geo = Usd.Stage.Open(a.geo)
    xfc = UsdGeom.XformCache(frame)
    meshes = []
    skin_m = None
    for prim in geo.Traverse():
        if not prim.IsA(UsdGeom.Mesh):
            continue
        img = UsdGeom.Imageable(prim)
        if img.ComputeVisibility(frame) == UsdGeom.Tokens.invisible:
            continue
        if img.ComputePurpose() not in (UsdGeom.Tokens.default_, UsdGeom.Tokens.render):
            continue
        name = str(prim.GetPath())
        if name.endswith("_sim_geo"):
            continue
        mesh = UsdGeom.Mesh(prim)
        pts = mesh.GetPointsAttr().Get(frame)
        if pts is None or len(pts) == 0:
            continue
        m = matrix_np(xfc.GetLocalToWorldTransform(prim))
        tris, corners = triangulate(mesh.GetFaceVertexCountsAttr().Get(frame),
                                    mesh.GetFaceVertexIndicesAttr().Get(frame),
                                    mesh.GetOrientationAttr().Get())
        colour = np.array([0.5, 0.5, 0.5], dtype=np.float32)
        dc = mesh.GetDisplayColorAttr().Get(frame)
        if dc is not None and len(dc) > 0:
            colour = np.asarray(dc, dtype=np.float32).reshape(-1, 3).mean(0)
        flags = 1 if name == SKIN_MESH else 0
        if flags:
            skin_m = m
            skin_tris = tris
            skin_corners = corners
            skin_counts = mesh.GetFaceVertexCountsAttr().Get(frame)
            skin_orientation = mesh.GetOrientationAttr().Get()
        meshes.append((name, flags, colour, to_world(pts, m), tris))
    if skin_m is None:
        sys.exit("skin mesh %s not found" % SKIN_MESH)
    # The skin and the camera at every time read: the frame, the bind frame and
    # the motion steps (a shutter can reach past the last baked frame).
    skin_points = UsdGeom.Mesh(geo.GetPrimAtPath(SKIN_MESH)).GetPointsAttr()
    for t in sorted({frame, frame if a.bind_frame is None else a.bind_frame, *times}):
        check_sampled(skin_points, t, "skin %s" % SKIN_MESH)
        if cam_stage.HasAuthoredTimeCodeRange() and not (
                cam_stage.GetStartTimeCode() <= t <= cam_stage.GetEndTimeCode()):
            sys.exit("camera: time %g is outside the frames it is baked at (%g to %g)" % (
                t, cam_stage.GetStartTimeCode(), cam_stage.GetEndTimeCode()))

    # Motion blur: the camera and every mesh at each motion step's time.
    cam_motion, mesh_motion = [], []
    for t in times:
        cam_motion.append(matrix_np(UsdGeom.Xformable(cam_prim).ComputeLocalToWorldTransform(t)))
    if times:
        xfcs = [UsdGeom.XformCache(t) for t in times]
        for name, _, _, P, _ in meshes:
            prim = geo.GetPrimAtPath(name)
            steps = []
            for t, xc in zip(times, xfcs):
                pts_t = UsdGeom.Mesh(prim).GetPointsAttr().Get(t)
                if pts_t is None or len(pts_t) != len(P):
                    sys.exit("%s has %d vertices at frame %g and %s at time %g" % (
                        name, len(P), frame, "none" if pts_t is None else len(pts_t), t))
                steps.append(to_world(pts_t, matrix_np(xc.GetLocalToWorldTransform(prim))))
            mesh_motion.append(steps)
        skin_i = next(i for i, (_, fl, _, _, _) in enumerate(meshes) if fl)
        mid = mesh_motion[skin_i][len(times) // 2]
        moved = [float(np.linalg.norm(st - mid, axis=1).max()) for st in mesh_motion[skin_i]]
        print("motion blur: %d steps from frame %g to %g, the skin moves up to %.4f over the shutter" % (
            len(times), times[0], times[-1], max(moved)))

    bind_frame = frame if a.bind_frame is None else a.bind_frame
    bind_m = skin_m
    if a.no_fur:
        write_scene(a.output, frame, bind_frame, cam_m, cam, meshes, times, a.shutter, cam_motion, mesh_motion,
                    np.zeros(0, np.int32), np.zeros((0, 3), np.float32), np.zeros(0, np.float32),
                    np.zeros((0, 3), np.float32), np.zeros(0, np.int32), np.zeros((0, 2), np.float32), None, None)
        print("meshes %d, no fur -> %s" % (len(meshes), a.output))
        return
    if bind_frame == frame:
        out_counts, world_pts, cr_w = read_fur(a.fur, frame, skin_m, a.strand_step)
        reference = None
        skin_rest = None
    else:
        # Rest pose at the bind frame: the skin there, and the fur there in the
        # skin's transform of that frame.
        skin_prim = geo.GetPrimAtPath(SKIN_MESH)
        bind_m = matrix_np(UsdGeom.XformCache(bind_frame).GetLocalToWorldTransform(skin_prim))
        skin_rest = to_world(UsdGeom.Mesh(skin_prim).GetPointsAttr().Get(bind_frame), bind_m)
        skin_now = next(P for (_, fl, _, P, _) in meshes if fl)
        if skin_rest.shape != skin_now.shape:
            sys.exit("the skin has %d vertices at frame %g and %d at frame %g" % (
                len(skin_rest), bind_frame, len(skin_now), frame))
        out_counts, world_pts, cr_w = read_fur(a.fur, bind_frame, bind_m, a.strand_step)
        ref_counts, reference, _ = read_fur(a.fur, frame, skin_m, a.strand_step)
        if not np.array_equal(ref_counts, out_counts):
            sys.exit("the fur changes topology between frames %g and %g" % (bind_frame, frame))
        moved = np.linalg.norm(reference - world_pts, axis=1)
        print("baked fur moved between frames %g and %g: median %.4f, max %.4f" % (
            bind_frame, frame, np.median(moved), moved.max()))
        del moved
    radii = 0.5 * np.maximum(cr_w, 0.0)

    # Test-only binding at the bind frame: the fur and skin of that frame are
    # the rest pose.
    skin_P = skin_rest if skin_rest is not None else next(P for (_, fl, _, P, _) in meshes if fl)
    out_starts = np.concatenate([[0], np.cumsum(out_counts)[:-1]])
    roots = world_pts[out_starts]
    root_tri, root_bary, root_dist = bind_roots(roots, skin_P.astype(np.float64), skin_tris)
    print("binding: root to skin distance median %.4f, p99 %.4f, max %.4f" % (
        np.median(root_dist), np.percentile(root_dist, 99), root_dist.max()))

    # Strand colour: the skin's texture at the bound root, as the shot's
    # material does through the strands' own UVs.
    root_colour = np.zeros((len(out_counts), 3), dtype=np.float32) + 0.18
    skin_st = None
    if a.uvs:
        uv_stage = Usd.Stage.Open(a.uvs)
        uv_prim = uv_stage.GetPrimAtPath(SKIN_UVS)
        if uv_prim:
            uv_counts = UsdGeom.Mesh(uv_prim).GetFaceVertexCountsAttr().Get()
            uv_tris, _ = triangulate(uv_counts, UsdGeom.Mesh(uv_prim).GetFaceVertexIndicesAttr().Get(),
                                     UsdGeom.Mesh(uv_prim).GetOrientationAttr().Get())
            if not np.array_equal(uv_tris, skin_tris):
                sys.exit("the UV mesh does not match the skin topology")
            skin_st = UsdGeom.PrimvarsAPI(uv_prim).GetPrimvar("st")
    if a.texture and skin_st and skin_st.HasValue():
        import tempfile
        st = np.asarray(skin_st.Get(frame), dtype=np.float64)
        interp = skin_st.GetInterpolation()
        if skin_st.IsIndexed():
            st = st[np.asarray(skin_st.GetIndices(frame))]
        corner_ids = skin_corners if interp == UsdGeom.Tokens.faceVarying else skin_tris
        tri_st = st[corner_ids[root_tri]]
        u, v = root_bary[:, 0:1], root_bary[:, 1:2]
        uv = (1 - u - v) * tri_st[:, 0] + u * tri_st[:, 1] + v * tri_st[:, 2]
        with tempfile.TemporaryDirectory() as tmp:
            root_colour = sample_udim(a.texture, uv, tmp)
        print("strand colour mean", root_colour.mean(0))

    write_scene(a.output, frame, bind_frame, cam_m, cam, meshes, times, a.shutter, cam_motion, mesh_motion,
                out_counts, world_pts, radii, root_colour, root_tri, root_bary, skin_rest, reference)
    print("meshes %d, strands %d, points %d -> %s" % (len(meshes), len(out_counts), len(world_pts), a.output))

    if a.groom_output:
        if skin_orientation == "leftHanded":
            sys.exit("--groom-output: left-handed skins are not handled")
        # Back from world space to the skin's object space at the bind frame.
        inv = np.linalg.inv(bind_m)
        local_pts = to_world(world_pts, inv)
        local_rest = to_world(skin_P, inv)
        cortex_tri = cortex_triangle_order(skin_counts)[root_tri]
        write_bfur(a.groom_output, out_counts, local_pts, radii, root_colour, cortex_tri, root_bary, local_rest)
        print("groom: strands %d, points %d -> %s" % (len(out_counts), len(local_pts), a.groom_output))


def write_scene(path, frame, bind_frame, cam_m, cam, meshes, times, shutter, cam_motion, mesh_motion,
                out_counts, world_pts, radii, root_colour, root_tri, root_bary, skin_rest, reference):
    """Writes the .balb file (version 3 with motion steps, else 2)."""
    with open(path, "wb") as f:
        f.write(b"BALB")
        f.write(struct.pack("<II", 3 if times else 2, int(frame)))
        f.write(struct.pack("<16d", *cam_m.flatten()))
        f.write(struct.pack("<5f", cam.focalLength, cam.horizontalAperture, cam.verticalAperture,
                            cam.clippingRange.min, cam.clippingRange.max))
        f.write(struct.pack("<I", len(meshes)))
        for name, flags, colour, P, tris in meshes:
            nb = name.encode()
            f.write(struct.pack("<I", len(nb)))
            f.write(nb)
            f.write(struct.pack("<I3f", flags, *colour))
            f.write(struct.pack("<I", len(P)))
            f.write(np.ascontiguousarray(P, dtype="<f4").tobytes())
            f.write(struct.pack("<I", len(tris)))
            f.write(np.ascontiguousarray(tris, dtype="<i4").tobytes())
        f.write(struct.pack("<I", len(out_counts)))
        f.write(np.ascontiguousarray(out_counts, dtype="<i4").tobytes())
        f.write(struct.pack("<Q", len(world_pts)))
        f.write(np.ascontiguousarray(world_pts, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(radii, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(root_colour, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(root_tri, dtype="<i4").tobytes())
        f.write(np.ascontiguousarray(root_bary, dtype="<f4").tobytes())
        f.write(struct.pack("<I", int(bind_frame)))
        if skin_rest is None:
            f.write(struct.pack("<I", 0))
        else:
            f.write(struct.pack("<I", len(skin_rest)))
            f.write(np.ascontiguousarray(skin_rest, dtype="<f4").tobytes())
        if reference is None:
            f.write(struct.pack("<Q", 0))
        else:
            f.write(struct.pack("<Q", len(reference)))
            f.write(np.ascontiguousarray(reference, dtype="<f4").tobytes())
        if times:
            f.write(struct.pack("<If", len(times), shutter))
            for cm in cam_motion:
                f.write(struct.pack("<16d", *cm.flatten()))
            for steps in mesh_motion:
                for st in steps:
                    f.write(np.ascontiguousarray(st, dtype="<f4").tobytes())


def write_bfur(path, counts, pts, radii, colour, tri, bary, skin_rest):
    """Groom file for FurProcedural, test only. Layout (little endian):
    char[4] "BFUR", u32 version 1, u32 strand count, i32[strands] points per
    strand, u64 point count, f32[3 * points] rest points, f32[points] radii,
    f32[3 * strands] colour, i32[strands] skin triangle of the root,
    f32[2 * strands] root barycentrics, u32 rest skin vertex count,
    f32[3 * n] rest skin positions. Everything in the skin's object space."""
    with open(path, "wb") as f:
        f.write(b"BFUR")
        f.write(struct.pack("<II", 1, len(counts)))
        f.write(np.ascontiguousarray(counts, dtype="<i4").tobytes())
        f.write(struct.pack("<Q", len(pts)))
        f.write(np.ascontiguousarray(pts, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(radii, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(colour, dtype="<f4").tobytes())
        f.write(np.ascontiguousarray(tri, dtype="<i4").tobytes())
        f.write(np.ascontiguousarray(bary, dtype="<f4").tobytes())
        f.write(struct.pack("<I", len(skin_rest)))
        f.write(np.ascontiguousarray(skin_rest, dtype="<f4").tobytes())


if __name__ == "__main__":
    main()
