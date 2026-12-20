# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Rendered viewport sessions in the Blender addon tests (test_addon.py runs
them), the right way and the wrong way. blender -b has no viewport to draw in,
so these drive what view_update and view_draw drive: the scene synced for a
view, the module's interactive session (viewport_start, viewport_view,
viewport_poll, viewport_stop) and the addon's ViewportState. The UI itself is
tried by viewport_ui.sh under Xvfb."""

import gc
import math
import os
import threading
import time

import bpy
import numpy as np

from bicycles import engine, shading, sync, viewport


def scene_view(scene, width, height):
    """A view equal to the scene camera's, as view_camera gives it for a
    viewport looking through the camera with the camera's frame filling it."""
    cam = scene.camera
    return {"width": width, "height": height,
            "camera": {"matrices": sync.matrix16(cam.matrix_world), "type": cam.data.type,
                       "viewplane": sync.camera_viewplane(cam.data, width, height),
                       "clip_start": float(cam.data.clip_start), "clip_end": float(cam.data.clip_end)}}


def moved(view, dx):
    v = {"width": view["width"], "height": view["height"], "camera": dict(view["camera"])}
    m = v["camera"]["matrices"].reshape(4, 4).copy()
    m[0, 3] += dx
    v["camera"]["matrices"] = m.reshape(16)
    return v


def describe(scene, view, placements=None):
    module, error = engine.load_module()
    assert module is not None, error
    files = shading.begin_images()
    try:
        desc, warnings = sync.scene_description(None, bpy.context.evaluated_depsgraph_get(), module, view,
                                                placements)
    finally:
        shading.end_images(keep=True)
    return module, desc, warnings, files


def wait(module, session, seq=0, timeout=120.0, log=False):
    """Polls until the session is done: (last poll, pixels as h x w x 4). With
    `log`, the last poll holds every line logged meanwhile in "all_log"."""
    t0 = time.monotonic()
    frame, last, lines = None, None, []
    while time.monotonic() - t0 < timeout:
        r = module.viewport_poll(session, seq)
        if r is not None:
            last = r
            lines.extend(r.get("log", []))
            if log:
                r["all_log"] = lines
            if "pixels" in r:
                seq = r["seq"]
                x, y, w, h = r["rect"]
                frame = np.frombuffer(r["pixels"], dtype=np.float32).reshape(h, w, 4)
            if r["done"]:
                # The last update can land just after "done".
                r2 = module.viewport_poll(session, seq)
                if r2 is not None and "pixels" in r2:
                    x, y, w, h = r2["rect"]
                    frame = np.frombuffer(r2["pixels"], dtype=np.float32).reshape(h, w, 4)
                    seq = r2["seq"]
                return last, frame, seq
        time.sleep(0.05)
    return last, frame, seq


def start(module, desc):
    """viewport_start in a thread of its own, as the addon calls it, while this
    thread keeps polling a Python counter (the GIL must be free meanwhile)."""
    box = {}

    def go():
        try:
            box["session"] = module.viewport_start(desc)
        except Exception as e:  # noqa: BLE001 - the test reports it
            box["error"] = e
    t = threading.Thread(target=go)
    ticks = 0
    t.start()
    while t.is_alive():
        ticks += 1
        time.sleep(0.001)
    t.join()
    return box.get("session"), box.get("error"), ticks


def final_pixels(scene, out, name):
    path = os.path.join(out, name + ".png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    img = bpy.data.images.load(path)
    px = np.empty(len(img.pixels), dtype=np.float32)
    img.pixels.foreach_get(px)
    w, h = img.size
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4), dict(engine.LAST)


def to_display(px):
    """Linear to 8-bit sRGB-ish values, to compare with a saved PNG."""
    c = np.clip(px[:, :, :3], 0.0, 1.0)
    srgb = np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)
    return srgb


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    ok, note, res = _run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning)
    import json
    print("DETAIL " + json.dumps(res, default=str))
    return ok, note, res


def _run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    groom = os.path.join(out, case + ".balb")
    res = {}

    def fur_scene(samples=16, width=160, height=120, strands=400):
        scene = setup(samples=samples, width=width, height=height)
        # Compared with the saved PNG's values: no view transform.
        scene.view_settings.view_transform = 'Standard'
        scene.bicycles.preview_samples = samples
        scene.bicycles.use_preview_adaptive_sampling = scene.bicycles.use_adaptive_sampling
        scene.bicycles.preview_adaptive_threshold = scene.bicycles.adaptive_threshold
        skin, world, tris = skin_sphere(scene)
        n = write_groom(groom, world, tris, strands)
        add_fur(scene, groom, skin)
        return scene, skin, n

    if case == "viewport_same_as_final":
        # Through the scene camera, the viewport session gives the final
        # render's picture: same samples, same seed, same fur.
        scene, skin, n = fur_scene()
        final, last = final_pixels(scene, out, "viewport_final")
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        session, error, ticks = start(module, desc)
        r, frame, _ = wait(module, session)
        module.viewport_stop(session)
        files.cleanup()
        res = {"error": str(error or ""), "status": r and r.get("status"), "ticks": ticks,
               "final_mean": float(final[:, :, :3].mean())}
        if frame is not None:
            mine = to_display(frame)
            diff = np.abs(mine - final[:, :, :3])
            res.update({"viewport_mean": float(mine.mean()), "mean_abs_diff": float(diff.mean()),
                        "fur_pixels": int((np.abs(final[:, :, :3] - final[0, 0, :3]).sum(2) > 0.05).sum())})
        # The same scene, so the same picture but for the 8-bit rounding of
        # the saved PNG.
        ok = error is None and frame is not None and frame.shape == (120, 160, 4) and \
            res["mean_abs_diff"] < 0.004 and res["fur_pixels"] > 500 and not last.get("error")
        return ok, "", res

    if case == "viewport_move":
        # Moving the view keeps the session: the picture moves, and moving
        # back gives the first picture again.
        scene, skin, n = fur_scene()
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        session, error, _ = start(module, desc)
        r1, f1, seq = wait(module, session)
        moves = []
        for v, size in ((moved(view, 0.8), (160, 120)), (scene_view(scene, 200, 100), (200, 100)), (view, None)):
            t0 = time.monotonic()
            while not module.viewport_view(session, v["camera"], v["width"], v["height"]):
                time.sleep(0.01)
                assert time.monotonic() - t0 < 30, "viewport_view stayed busy"
            r, f, seq = wait(module, session, seq)
            moves.append((r, f))
        module.viewport_stop(session)
        files.cleanup()
        (r2, f2), (r3, f3), (r4, f4) = moves
        res = {"first": r1 and r1["status"], "moved_diff": float(np.abs(f2 - f1).mean()) if f2 is not None else None,
               "resized": list(f3.shape) if f3 is not None else None,
               "back_diff": float(np.abs(f4 - f1).mean()) if f4 is not None else None}
        ok = error is None and f1 is not None and res["moved_diff"] is not None and res["moved_diff"] > 0.003 and \
            res["resized"] == [100, 200, 4] and res["back_diff"] is not None and res["back_diff"] < 1e-4
        return ok, "", res

    if case == "viewport_state":
        # The addon's ViewportState as view_update and view_draw drive it:
        # built in its own thread, shown, moved, rebuilt, stopped; its image
        # files deleted with the session.
        scene, skin, n = fur_scene()
        img_ = bpy.data.images.new("generated", 8, 8)
        mat = bpy.data.materials.new("textured")
        mat.use_nodes = True
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        tex.image = img_
        mat.node_tree.links.new(tex.outputs["Color"], mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"])
        skin.data.materials.append(mat)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        folder = files.dir
        state = viewport.ViewportState(module)
        state.start(desc, view, files)
        t0 = time.monotonic()
        while not (state.frame is not None and state.done) and time.monotonic() - t0 < 120:
            state.show(view)
            time.sleep(0.05)
        first = state.frame
        state.show(moved(view, 0.5))
        moved_ok = state.view == viewport.view_key(moved(view, 0.5)) or state.view == viewport.view_key(view)
        # A scene change: built again, the first session's files deleted.
        module2, desc2, _, files2 = describe(scene, view)
        state.start(desc2, view, files2)
        for t in state.threads:
            t.join()
        first_files_gone = folder is None or not os.path.exists(folder)
        t0 = time.monotonic()
        while not (state.done and state.frame_new) and time.monotonic() - t0 < 120:
            state.show(view)
            time.sleep(0.05)
        folder2 = files2.dir
        state.stop()
        res = {"first": first is not None, "status": state.status, "error": state.error,
               "first_files_gone": first_files_gone, "files_gone": folder2 is None or not os.path.exists(folder2),
               "states": len(viewport._STATES), "moved_ok": moved_ok}
        ok = first is not None and not state.error and first_files_gone and res["files_gone"] and \
            res["states"] == 0 and state.session is None and moved_ok
        return ok, "", res

    if case == "viewport_stop_early":
        # Stopped at once and after 5 ms to 1 s, while building its BVHs or
        # sampling, 20 times; stopped twice; dropped without a stop. No crash,
        # no hang.
        scene, skin, n = fur_scene(strands=482)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=256, ring_count=128, radius=1.0)
        dense = bpy.context.active_object
        dense.data.calc_loop_triangles()
        world = np.empty(len(dense.data.vertices) * 3, dtype=np.float32)
        dense.data.vertices.foreach_get("co", world)
        tris = np.empty(len(dense.data.loop_triangles) * 3, dtype=np.int32)
        dense.data.loop_triangles.foreach_get("vertices", tris)
        write_groom(groom, world, tris, len(dense.data.vertices), cvs=32)
        scene.objects["fur"].bicycles_fur.skin = dense
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        # Built in a thread of its own, as the addon builds it: this thread
        # keeps running Python while the groom (32,768 strands) is read and
        # bound, the GIL released.
        s, error, ticks = start(module, desc)
        module.viewport_stop(s)
        t0 = time.monotonic()
        statuses = []
        for i in range(20):
            s = module.viewport_start(desc)
            time.sleep((0.0, 0.005, 0.02, 0.05, 0.1, 0.3, 1.0)[i % 7])
            r = module.viewport_poll(s, 0)
            statuses.append(r and r.get("status"))
            module.viewport_stop(s)
            module.viewport_stop(s)
        for i in range(5):
            s = module.viewport_start(desc)
            del s
            gc.collect()
        after = module.viewport_start(desc)
        stopped_poll = None
        module.viewport_stop(after)
        stopped_poll = module.viewport_poll(after, 0)
        try:
            module.viewport_view(after, view["camera"], 10, 10)
            view_error = ""
        except RuntimeError as e:
            view_error = str(e)
        files.cleanup()
        res = {"seconds": round(time.monotonic() - t0, 1), "stopped_poll": stopped_poll, "view_error": view_error,
               "statuses": statuses, "ticks_while_building": ticks}
        ok = error is None and ticks > 5 and stopped_poll is not None and "stopped" in stopped_poll.get("error", "") and "stopped" in view_error
        return ok, "", res

    if case == "viewport_bad_input":
        # Wrong calls give Python errors, never a crash.
        scene, skin, n = fur_scene(strands=50)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        errors = {}

        def expect(name, exc, fn):
            try:
                fn()
                errors[name] = "no error"
            except exc as e:
                errors[name] = "ok: %s" % e
            except Exception as e:  # noqa: BLE001 - reported
                errors[name] = "wrong error %s: %s" % (type(e).__name__, e)
        bad = dict(desc)
        bad["tile_size"] = 64
        expect("tiles", ValueError, lambda: module.viewport_start(bad))
        expect("not a dict", TypeError, lambda: module.viewport_start([]))
        bad = dict(desc)
        bad["camera"] = dict(desc["camera"], viewplane=np.array([1, 0, 1, 0], dtype=np.float32))
        expect("viewplane", ValueError, lambda: module.viewport_start(bad))
        s = module.viewport_start(desc)
        expect("size 0", ValueError, lambda: module.viewport_view(s, view["camera"], 0, 10))
        expect("huge", ValueError, lambda: module.viewport_view(s, view["camera"], 10, 1 << 20))
        badcam = dict(view["camera"], matrices=np.zeros(3, dtype=np.float32))
        expect("matrices", ValueError, lambda: module.viewport_view(s, badcam, 10, 10))
        expect("poll capsule", TypeError, lambda: module.viewport_poll(object(), 0))
        expect("stop capsule", TypeError, lambda: module.viewport_stop("x"))
        expect("view capsule", TypeError, lambda: module.viewport_view(1, view["camera"], 10, 10))
        # Still renders after the bad calls.
        r, frame, _ = wait(module, s)
        module.viewport_stop(s)
        files.cleanup()
        res = {"errors": errors, "rendered": frame is not None}
        ok = all(v.startswith("ok") for v in errors.values()) and frame is not None
        return ok, "", res

    if case == "viewport_bald":
        # As a final render: an empty groom and a missing skin render without
        # fur, with a warning; a missing groom file is a clean sync error.
        scene, skin, n = fur_scene(strands=0)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        s = module.viewport_start(desc)
        r1, f1, _ = wait(module, s, log=True)
        log1 = r1.pop("all_log", [])
        module.viewport_stop(s)
        files.cleanup()
        fur = scene.objects["fur"]
        fur.bicycles_fur.skin = None
        module, desc, warnings2, files = describe(scene, view)
        s = module.viewport_start(desc)
        r2, f2, _ = wait(module, s, log=True)
        log2 = r2.pop("all_log", [])
        module.viewport_stop(s)
        files.cleanup()
        fur.bicycles_fur.skin = skin
        fur.bicycles_fur.filepath = os.path.join(out, "no_such_groom.balb")
        try:
            describe(scene, view)
            missing = ""
        except sync.SyncError as e:
            missing = str(e)
        res = {"empty": r1 and (r1.get("error") or r1.get("status")), "no_skin": r2 and r2.get("status"),
               "empty_log": log1, "no_skin_log": log2, "missing": missing}
        ok = f1 is not None and not r1.get("error") and f2 is not None and not r2.get("error") and \
            "does not exist" in missing and any("without fur" in x for x in log1) and \
            any("without fur" in x for x in log2)
        return ok, "", res

    if case == "viewport_resolution_divider":
        # Performance > Viewport > Pixel Size and Cycles' resolution divider:
        # a session's first passes, and those after a view move, render at a
        # lower resolution and come with the size they cover; the finished
        # picture is every pixel, the same picture as a session that renders
        # every pixel from the first pass. A pixel size of 2 renders every
        # pass at half the resolution. The wrong way: pixel sizes out of
        # range, views resized between small and large while it renders, a
        # stop during the first passes.
        W, H = 1024, 512
        scene, skin, n = fur_scene(samples=4, width=W, height=H)
        view = scene_view(scene, W, H)
        module, desc, warnings, files = describe(scene, view)

        def updates(session, seq=0, timeout=120.0):
            """Every update until done: [(rect w, rect h, size w, size h)], the
            last poll and the last pixels."""
            seen, last, frame = [], None, None
            low_means = []
            updates.low_frames = []
            t0 = time.monotonic()
            while time.monotonic() - t0 < timeout:
                r = module.viewport_poll(session, seq)
                if r is not None:
                    last = r
                    if "pixels" in r:
                        seq = r["seq"]
                        x, y, w, h = r["rect"]
                        size = tuple(r.get("size", (w, h)))
                        seen.append((w, h) + size)
                        frame = np.frombuffer(r["pixels"], dtype=np.float32).reshape(h, w, 4)
                        if w < size[0]:
                            # Read at its own stride: the low resolution
                            # picture, not rows of the full one.
                            low_means.append(float(frame[:, :, :3].mean()))
                            updates.low_frames.append(frame.copy())
                    if r["done"]:
                        r2 = module.viewport_poll(session, seq)
                        if r2 is not None and "pixels" in r2:
                            x, y, w, h = r2["rect"]
                            seen.append((w, h) + tuple(r2.get("size", (w, h))))
                            frame = np.frombuffer(r2["pixels"], dtype=np.float32).reshape(h, w, 4)
                            seq = r2["seq"]
                        updates.low_means = low_means
                        return seen, last, frame, seq
                time.sleep(0.002)
            updates.low_means = low_means
            return seen, last, frame, seq

        res["pixel_size"] = desc.get("pixel_size")
        s = module.viewport_start(desc)
        seen1, r1, f1, seq = updates(s)
        low_means1 = list(updates.low_means)
        low_frames1 = list(updates.low_frames)
        # A view move: low resolution again, then every pixel.
        v2 = moved(view, 0.3)
        t0 = time.monotonic()
        while not module.viewport_view(s, v2["camera"], W, H):
            time.sleep(0.01)
            assert time.monotonic() - t0 < 30, "viewport_view stayed busy"
        seen2, r2, f2, seq = updates(s, seq)
        module.viewport_stop(s)
        # Every pixel from the first pass, for the same picture.
        flat = dict(desc, resolution_divider=False)
        s = module.viewport_start(flat)
        seen_flat, rf, ff, _ = updates(s)
        module.viewport_stop(s)
        # Pixel size 2: every pass at half the resolution, drawn over W x H.
        half = dict(desc, pixel_size=2)
        s = module.viewport_start(half)
        seen_half, rh, fh, _ = updates(s)
        module.viewport_stop(s)
        # Wrong pixel sizes: clean Python errors.
        errors = {}
        for bad in (0, 9, -1, "2", 2.5):
            try:
                x = module.viewport_start(dict(desc, pixel_size=bad))
                module.viewport_stop(x)
                errors[repr(bad)] = "no error"
            except (ValueError, TypeError) as e:
                errors[repr(bad)] = "ok: %s" % e
        # Resized between tiny and large while it renders, then stopped in
        # its first passes, 10 times: no crash, every update's pixels fill
        # its rect, its size at least the rect.
        s = module.viewport_start(desc)
        sizes, bad_updates = [(1, 1), (W, H), (129, 7), (2048, 1024), (3, 900), (W, H)], []
        for w, h in sizes:
            v = scene_view(scene, w, h)
            t0 = time.monotonic()
            while not module.viewport_view(s, v["camera"], w, h):
                time.sleep(0.005)
                assert time.monotonic() - t0 < 30, "viewport_view stayed busy"
            for _ in range(20):
                r = module.viewport_poll(s, 0)
                if r is not None and "pixels" in r:
                    x, y, rw, rh_ = r["rect"]
                    sw, sh = r.get("size", (rw, rh_))
                    if len(r["pixels"]) != rw * rh_ * 16 or sw < rw or sh < rh_ or sw > 2048 or sh > 1024:
                        bad_updates.append((rw, rh_, sw, sh, len(r["pixels"])))
                time.sleep(0.01)
        seen_end, r_end, f_end, _ = updates(s)
        module.viewport_stop(s)
        stops = []
        for i in range(10):
            x = module.viewport_start(desc)
            time.sleep((0.0, 0.01, 0.05, 0.1, 0.3)[i % 5])
            r = module.viewport_poll(x, 0)
            stops.append(r and r.get("status"))
            module.viewport_stop(x)
        files.cleanup()
        low1 = [u for u in seen1 if u[0] < u[2]]
        low2 = [u for u in seen2 if u[0] < u[2]]
        res.update({
            "first_updates": seen1[:6], "after_move": seen2[:6], "flat_updates": seen_flat[:4],
            "half_updates": seen_half[:4], "errors": errors, "bad_updates": bad_updates,
            "resized_end": seen_end[-1:] if seen_end else None, "stops": stops,
            "status": r1 and r1.get("status"), "error": r1 and r1.get("error"),
            "same_as_flat": float(np.abs(f1 - ff).mean()) if f1 is not None and ff is not None and
            f1.shape == ff.shape else None,
            "half_shape": list(fh.shape) if fh is not None else None,
            "half_mean": float(fh[:, :, :3].mean()) if fh is not None else None,
            "full_mean": float(f1[:, :, :3].mean()) if f1 is not None else None,
            "low_means": low_means1})
        # The first low resolution picture against the finished one shrunk to
        # its size: the same picture, but for its noise (one sample).
        corr = []
        if f1 is not None:
            for lf in low_frames1:
                lh, lw = lf.shape[:2]
                ys, xs = (np.arange(lh) * H) // lh, (np.arange(lw) * W) // lw
                ref = f1[ys][:, xs, :3].mean(2).ravel()
                corr.append(float(np.corrcoef(lf[:, :, :3].mean(2).ravel(), ref)[0, 1]))
        res["low_correlation"] = corr
        ok = (res["pixel_size"] == 1 and bool(low1) and bool(low_means1) and
              all(abs(m - res["full_mean"]) < 0.15 * res["full_mean"] for m in low_means1) and
              bool(corr) and min(corr) > 0.8 and seen1[0][0] < W and seen1[0][2:] == (W, H) and
              seen1[-1] == (W, H, W, H) and bool(low2) and seen2[-1] == (W, H, W, H) and
              all(u[2:] == (W, H) for u in seen1 + seen2) and
              all(u[0] == u[2] for u in seen_flat) and seen_flat[-1] == (W, H, W, H) and
              res["same_as_flat"] is not None and res["same_as_flat"] < 1e-5 and
              seen_half and all(u[0] <= W // 2 and u[2:] == (W, H) for u in seen_half) and
              seen_half[-1] == (W // 2, H // 2, W, H) and
              abs(res["half_mean"] - res["full_mean"]) < 0.02 * max(res["full_mean"], 1e-3) and
              all(v.startswith("ok") for v in errors.values()) and not bad_updates and
              bool(seen_end) and seen_end[-1] == (W, H, W, H) and not r1.get("error"))
        return ok, "", res

    if case == "viewport_tiny_cap":
        # A memory cap far too small: a clean error in the session's status,
        # never a crash or an OOM kill.
        scene, skin, n = fur_scene()
        # Dense enough that the fur's BVH cannot fit 8 MB.
        bpy.ops.mesh.primitive_uv_sphere_add(segments=256, ring_count=128, radius=1.0)
        dense = bpy.context.active_object
        dense.data.calc_loop_triangles()
        world = np.empty(len(dense.data.vertices) * 3, dtype=np.float32)
        dense.data.vertices.foreach_get("co", world)
        tris = np.empty(len(dense.data.loop_triangles) * 3, dtype=np.int32)
        dense.data.loop_triangles.foreach_get("vertices", tris)
        write_groom(groom, world, tris, len(dense.data.vertices), cvs=32)
        scene.objects["fur"].bicycles_fur.skin = dense
        view = scene_view(scene, 160, 120)
        # 4 MB above the anonymous memory Blender holds now (what the
        # budget counts), read when the module loads.
        with open("/proc/self/status") as f:
            rss = next(int(line.split()[1]) * 1024 for line in f if line.startswith("RssAnon:"))
        os.environ["BICYCLES_MEMORY_CAP_GB"] = "%.4f" % ((rss + (4 << 20)) / float(1 << 30))
        os.environ["BICYCLES_MEMORY_HEADROOM_GB"] = "0.001"
        os.environ["BICYCLES_SCRATCH"] = ""
        try:
            module, desc, warnings, files = describe(scene, view)
            s, error, _ = start(module, desc)
            r = None
            if s is not None:
                r, frame, _ = wait(module, s)
                module.viewport_stop(s)
            files.cleanup()
        except sync.SyncError as e:
            error, r = e, None
        res = {"start_error": str(error or ""), "session_error": r and r.get("error"),
               "status": r and r.get("status"), "memory": engine.load_module()[0].memory(),
               "cap": os.environ["BICYCLES_MEMORY_CAP_GB"]}
        ok = bool(res["start_error"] or res["session_error"])
        return ok, "", res

    if case == "viewport_rest":
        # A groom bound at frame 1 on a skin that deforms: the viewport at
        # frame 3 needs the skin's rest pose, reads it between redraws
        # (read_rests: frame 1 and back) and renders the fur where the final
        # render puts it.
        scene, skin, n = fur_scene()
        skin.shape_key_add(name="basis")
        key = skin.shape_key_add(name="puff")
        for v in key.data:
            v.co = v.co * 1.25
        key.value = 0.0
        key.keyframe_insert("value", frame=1)
        key.value = 1.0
        key.keyframe_insert("value", frame=3)
        scene.frame_set(3)
        final, last = final_pixels(scene, out, "viewport_rest_final")
        view = scene_view(scene, 160, 120)
        sync.VIEWPORT_RESTS.clear()
        try:
            describe(scene, view)
            need = None
        except sync.NeedRest as e:
            need = e.keys
        state = viewport.ViewportState(engine.load_module()[0])
        state.reading_rests = True
        viewport._read_rests(state, scene.name, need or [])
        frame_after = scene.frame_current
        module, desc, warnings, files = describe(scene, view)
        s = module.viewport_start(desc)
        r, frame, _ = wait(module, s)
        module.viewport_stop(s)
        files.cleanup()
        state.stop()
        diff = float(np.abs(to_display(frame) - final[:, :, :3]).mean()) if frame is not None else None
        # The skin edited at frame 3 (a vertex moved): its rest pose is read
        # again. A frame change is animation: the rest pose stays.
        dropped, synced = [], [3]

        def handler(sc, dg):
            # As view_update: against the frame of the last sync, each update
            # synced again at its frame.
            dropped.extend(viewport.forget_edited_rests(dg, synced[0]))
            synced[0] = dg.scene.frame_current
        bpy.app.handlers.depsgraph_update_post.append(handler)
        scene.frame_set(2)
        scene.frame_set(3)
        kept_on_frame_change = ("skin", 1) in sync.VIEWPORT_RESTS
        skin.data.vertices[0].co.x += 0.1
        skin.data.update()
        bpy.context.view_layer.update()
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        res = {"need": need, "frame_after": frame_after, "rests": len(sync.VIEWPORT_RESTS), "mean_abs_diff": diff,
               "final_error": last.get("error"), "kept_on_frame_change": kept_on_frame_change,
               "dropped_on_edit": dropped}
        ok = need == [("skin", 1)] and frame_after == 3 and not state.reading_rests and diff is not None and \
            diff < 0.004 and not last.get("error") and kept_on_frame_change and dropped == [("skin", 1)] and \
            ("skin", 1) not in sync.VIEWPORT_RESTS
        return ok, "", res

    if case == "viewport_rest_topology":
        # The skin at the bind frame is another mesh (fewer vertices): a clean
        # error saying so, not a read loop.
        scene, skin, n = fur_scene()
        mod = skin.modifiers.new("decimate", 'DECIMATE')
        mod.ratio = 0.5
        mod.keyframe_insert("ratio", frame=1)
        mod.ratio = 1.0
        mod.keyframe_insert("ratio", frame=3)
        scene.frame_set(3)
        view = scene_view(scene, 160, 120)
        sync.VIEWPORT_RESTS.clear()
        state = viewport.ViewportState(engine.load_module()[0])
        rounds, final_error = 0, ""
        for rounds in range(1, 4):
            try:
                describe(scene, view)
                break
            except sync.NeedRest as e:
                again = [k for k in e.keys if k in state.rests_read]
                if again:
                    final_error = "skin changes its mesh"
                    break
                viewport._read_rests(state, scene.name, e.keys)
        state.stop()
        res = {"rounds": rounds, "error": final_error}
        ok = final_error != "" and rounds == 2
        return ok, "", res

    if case == "viewport_updates":
        # What syncs the scene again: edits and settings, not selection or
        # camera moves.
        scene, skin, n = fur_scene()
        seen = []

        def handler(sc, dg):
            seen.append(viewport.needs_sync(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)
        dg = bpy.context.evaluated_depsgraph_get()
        results = {}

        def step(name, fn):
            seen.clear()
            fn()
            bpy.context.view_layer.update()
            results[name] = any(seen)
        sig0 = viewport.settings_signature(dg)
        step("camera move", lambda: setattr(scene.camera, "location", (1.0, -9.0, 2.0)))
        step("camera lens", lambda: setattr(scene.camera.data, "lens", 35.0))
        step("select", lambda: skin.select_set(True))
        step("skin move", lambda: setattr(skin, "location", (0.0, 0.0, 0.5)))
        step("light", lambda: setattr(bpy.data.lights[0], "energy", 5.0))
        mat = bpy.data.materials.new("m")
        step("material", lambda: skin.data.materials.append(mat))
        sig1 = viewport.settings_signature(bpy.context.evaluated_depsgraph_get())
        scene.objects["fur"].bicycles_fur.radius_scale = 2.0
        sig2 = viewport.settings_signature(bpy.context.evaluated_depsgraph_get())
        shade2 = viewport.shading_signature(bpy.context.evaluated_depsgraph_get())
        # The viewport's samples change in place (shading_signature), the
        # threads build the session again.
        scene.bicycles.preview_samples = 3
        sig3 = viewport.settings_signature(bpy.context.evaluated_depsgraph_get())
        shade3 = viewport.shading_signature(bpy.context.evaluated_depsgraph_get())
        scene.bicycles.threads = 1
        sig4 = viewport.settings_signature(bpy.context.evaluated_depsgraph_get())
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        res = dict(results)
        res.update({"sig_same_after_edits": sig0 == sig1, "fur_setting": sig1 != sig2,
                    "samples_in_place": sig2 == sig3 and shade2 != shade3, "threads": sig3 != sig4})
        ok = not results["camera move"] and not results["camera lens"] and not results["select"] and \
            results["skin move"] and results["light"] and results["material"] and \
            res["sig_same_after_edits"] and res["fur_setting"] and res["samples_in_place"] and res["threads"]
        return ok, "", res

    def furred_scene_with_materials(strands=400):
        """fur_scene with a skin material, a fur material and a world with
        nodes, all Principled BSDF or Background colours to edit."""
        scene, skin, n = fur_scene(strands=strands)
        skin_mat = bpy.data.materials.new("skin_mat")
        skin_mat.use_nodes = True
        skin_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.6, 0.6, 0.6, 1.0)
        skin.data.materials.append(skin_mat)
        fur_mat = bpy.data.materials.new("fur_mat")
        fur_mat.use_nodes = True
        fur_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.8, 0.7, 0.5, 1.0)
        scene.objects["fur"].bicycles_fur.material = fur_mat
        if scene.world is None:
            scene.world = bpy.data.worlds.new("world")
        scene.world.use_nodes = True
        scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.05, 0.05, 0.08, 1.0)
        bpy.context.view_layer.update()
        return scene, skin, n, skin_mat, fur_mat

    def state_frame(state, view, timeout=120.0):
        """Shows the view until the state's session is done: its last pixels."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            state.show(view)
            if state.frame is not None and state.done and not state.building:
                w, h, px = state.frame[:3]
                return np.frombuffer(px, dtype=np.float32).reshape(h, w, 4).copy()
            time.sleep(0.05)
        return None

    def shading_update(state):
        files = shading.begin_images()
        try:
            desc, warnings = sync.shading_description(bpy.context.evaluated_depsgraph_get())
        finally:
            shading.end_images(keep=True)
        t0 = time.monotonic()
        while True:
            r = state.update(desc, files)
            if r != "busy" or time.monotonic() - t0 > 30:
                return r
            # A busy update deleted its files: the description's images are
            # written again.
            files = shading.begin_images()
            try:
                desc, warnings = sync.shading_description(bpy.context.evaluated_depsgraph_get())
            finally:
                shading.end_images(keep=True)
            time.sleep(0.02)

    def fresh_frame(scene, view):
        """The picture a new session gives for the scene as it is now."""
        module, desc, warnings, files = describe(scene, view)
        st = viewport.ViewportState(module)
        st.start(desc, view, files)
        f = state_frame(st, view)
        st.stop()
        return f

    if case == "viewport_inplace":
        # Materials (the skin's and the fur's), the world and a light edited
        # while the viewport renders change the session's scene in place: no
        # new build, and the picture a new session gives for the edited
        # scene. A fur material that starts reading Hair Info's Intercept has
        # the fur made again for it, its groom still bound.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        state = viewport.ViewportState(module)
        state.start(desc, view, files)
        before = state_frame(state, view)
        steps = {}

        def edit(name, fn):
            fn()
            bpy.context.view_layer.update()
            t0 = time.monotonic()
            r = shading_update(state)
            f = state_frame(state, view)
            ref = fresh_frame(scene, view)
            steps[name] = {"result": r, "seconds": round(time.monotonic() - t0, 2),
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None,
                           "mean": float(f[:, :, :3].mean()) if f is not None else None}
            prev[0] = f
            return f
        prev = [before]
        f1 = edit("skin and fur colours", lambda: (
            skin_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].__setattr__(
                "default_value", (0.8, 0.1, 0.1, 1.0)),
            fur_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].__setattr__(
                "default_value", (0.1, 0.8, 0.2, 1.0))))
        light = next(o for o in scene.objects if o.type == 'LIGHT')
        f2 = edit("light", lambda: (setattr(light.data, "energy", light.data.energy * 3.0),
                                    setattr(light, "location", (light.location[0] + 2.0, light.location[1],
                                                                light.location[2]))))
        f3 = edit("world", lambda: scene.world.node_tree.nodes["Background"].inputs["Color"].__setattr__(
            "default_value", (0.3, 0.25, 0.1, 1.0)))
        nt = fur_mat.node_tree
        hair = nt.nodes.new("ShaderNodeHairInfo")
        f4 = edit("hair info", lambda: nt.links.new(hair.outputs["Intercept"],
                                                     nt.nodes["Principled BSDF"].inputs["Base Color"]))
        builds, updates = state.builds, state.updates
        state.stop()
        res = {"steps": steps, "builds": builds, "updates": updates,
               "changed": float(np.abs(f1 - before).mean()) if f1 is not None and before is not None else None}
        # Each edit shows (the picture changes) and gives a new session's
        # picture for the edited scene.
        ok = before is not None and builds == 1 and updates == 4 and \
            all(v["result"] == "applied" and v["diff_to_fresh"] is not None and v["diff_to_fresh"] < 1e-3 and
                v["change"] is not None and v["change"] > 1e-3 for v in steps.values())
        return ok, "", res

    def move_update(state):
        """Moves the state's objects in place as the addon does after a
        transform update, trying again while busy."""
        t0 = time.monotonic()
        while True:
            objects, placements = sync.transform_description(bpy.context.evaluated_depsgraph_get())
            r = state.move(objects, placements)
            if r != "busy" or time.monotonic() - t0 > 30:
                return r
            time.sleep(0.02)

    def placed_state(scene, view):
        """A ViewportState built for the scene as the addon builds it, with
        the placements its moves compare against."""
        placements = {}
        module, desc, warnings, files = describe(scene, view, placements)
        st = viewport.ViewportState(module)
        st.placements = placements
        st.start(desc, view, files)
        return module, st

    def kind_and_update(state, fn):
        """Runs `fn`, then updates the state as the addon does for the
        update_kind Blender's updates give, and for a change of
        shading_signature (the world's and lights' own settings, which
        Blender changes without an update): the shading in place, then the
        move. Returns (kind, shading result, move result)."""
        seen = []
        sig = viewport.shading_signature(bpy.context.evaluated_depsgraph_get())

        def handler(sc, dg):
            seen.append(viewport.update_kind(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)
        try:
            fn()
            bpy.context.view_layer.update()
        finally:
            bpy.app.handlers.depsgraph_update_post.remove(handler)
        got = [k for k in seen if k is not None]
        if viewport.shading_signature(bpy.context.evaluated_depsgraph_get()) != sig:
            got.append("shading")
        if "scene" in got:
            return "scene", None, None
        kind = " ".join(k for k in ("shading", "transform", "object") if any(k in g for g in got)) or None
        shade = shading_update(state) if kind and "shading" in kind else None
        move = move_update(state) if kind and ("transform" in kind or "object" in kind) else None
        return kind, shade, move

    if case == "viewport_curves":
        # A Curves object (hair curves, as ALab's whiskers) in the Rendered
        # viewport beside a furred skin: it renders, and moved, given other
        # settings or another material colour it changes in place (no new
        # build, the fur kept), each the picture a new session gives; its
        # points edited build the scene again, as a mesh's geometry does.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        curves_mat = bpy.data.materials.new("whisker_mat")
        curves_mat.use_nodes = True
        curves_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.9, 0.9, 0.85, 1.0)
        data = bpy.data.hair_curves.new("whiskers")
        data.add_curves([6, 6, 6])
        pts = np.concatenate([np.stack([np.linspace(0.6, 2.4, 6), np.full(6, -0.6), np.full(6, z) +
                                        0.15 * np.sin(np.linspace(0, 3, 6))], 1) for z in (0.4, 0.1, -0.2)])
        data.position_data.foreach_set("vector", pts.astype(np.float32).reshape(-1))
        if "radius" not in data.attributes:
            data.attributes.new("radius", 'FLOAT', 'POINT')
        data.attributes["radius"].data.foreach_set("value", np.full(18, 0.03, dtype=np.float32))
        data.set_types(type='NURBS')
        data.materials.append(curves_mat)
        whiskers = bpy.data.objects.new("whiskers", data)
        scene.collection.objects.link(whiskers)
        bpy.context.view_layer.update()
        view = scene_view(scene, 160, 120)
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        whiskers.hide_viewport = True
        bpy.context.view_layer.update()
        without = fresh_frame(scene, view)
        whiskers.hide_viewport = False
        bpy.context.view_layer.update()
        shows = float(np.abs(before - without).mean()) if before is not None and without is not None else None
        steps = {}
        prev = [before]

        def edit(name, fn, want_kind, want_shade=None, want_move=None):
            t0 = time.monotonic()
            kind, shade, move_result = kind_and_update(state, fn)
            if kind == "scene" and want_kind == "scene":
                return kind, None, None, None
            f = state_frame(state, view)
            ref = fresh_frame(scene, view)
            steps[name] = {"kind": kind, "shading": shade, "move": move_result, "want": (want_kind, want_shade,
                                                                                         want_move),
                           "seconds": round(time.monotonic() - t0, 2),
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None
                           else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None}
            prev[0] = f
            return kind, shade, move_result, f
        edit("curves moved", lambda: setattr(whiskers, "location", (-0.4, 0.0, 0.5)), "transform", None, "applied")
        edit("curves colour", lambda: curves_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].__setattr__(
            "default_value", (0.9, 0.2, 0.1, 1.0)), "shading", "applied", None)
        edit("curves unseen by the camera", lambda: setattr(whiskers, "visible_camera", False), "object", None,
             "applied")
        edit("curves seen by the camera", lambda: setattr(whiskers, "visible_camera", True), "object", None,
             "applied")
        builds = state.builds
        kind, *_ = edit("curves points edited", lambda: (
            data.position_data.foreach_set("vector", (pts * 0.8).astype(np.float32).reshape(-1)),
            data.update_tag()), "scene")
        state.stop()
        res = {"steps": steps, "builds": builds, "shows": shows, "points_kind": kind}
        bad = {k: v for k, v in steps.items()
               if v["kind"] != v["want"][0] or v["shading"] != v["want"][1] or v["move"] != v["want"][2] or
               v["diff_to_fresh"] is None or v["diff_to_fresh"] >= 1e-3 or v["change"] is None or v["change"] <= 1e-4}
        res["bad"] = bad
        ok = before is not None and shows is not None and shows > 1e-3 and builds == 1 and not bad and \
            kind == "scene"
        return ok, "the curves show (mean abs difference %.4f); %d edits in place; points edited: %s" % (
            shows or 0, len(steps) - len(bad), kind), res

    if case == "viewport_lights":
        # Lights added, hidden, shown, renamed, of another type and removed
        # while the viewport renders, and the world's importance sampling
        # turned off and on: changed in place (no new build, the fur and the
        # BVHs kept), each giving the picture a new session gives for the
        # edited scene. A light added in a furred scene used to build the
        # whole scene again.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        # A world that varies, so it is importance sampled (Cycles leaves a
        # world of one colour unsampled): its Sampling Method shows.
        wt = scene.world.node_tree
        grad = wt.nodes.new("ShaderNodeTexGradient")
        ramp = wt.nodes.new("ShaderNodeMix")
        ramp.data_type = 'RGBA'
        ramp.inputs["A"].default_value = (0.02, 0.02, 0.03, 1.0)
        ramp.inputs["B"].default_value = (1.5, 1.3, 1.0, 1.0)
        wt.links.new(grad.outputs["Fac"], ramp.inputs["Factor"])
        wt.links.new(ramp.outputs["Result"], wt.nodes["Background"].inputs["Color"])
        bpy.context.view_layer.update()
        view = scene_view(scene, 160, 120)
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        steps = {}
        prev = [before]

        def edit(name, fn, changes=True, move="unchanged"):
            t0 = time.monotonic()
            kind, shade, move_result = kind_and_update(state, fn)
            f = state_frame(state, view)
            seconds = round(time.monotonic() - t0, 2)
            ref = fresh_frame(scene, view)
            steps[name] = {"kind": kind, "shading": shade, "move": move_result, "move_want": move, "seconds": seconds,
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None
                           else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None, "changes": changes}
            prev[0] = f

        def add_light():
            bpy.ops.object.light_add(type='POINT', location=(-2.0, -2.5, 1.5))
            ob = bpy.context.active_object
            ob.name = "rim"
            ob.data.energy = 400.0
            ob.data.color = (1.0, 0.4, 0.2)
        edit("light added", add_light)
        rim = scene.objects["rim"]
        # Disable in Renders: the viewport still shows the light, as Blender's
        # Cycles' viewport does; only a final render leaves it out.
        edit("light disabled in renders", lambda: setattr(rim, "hide_render", True), changes=False)
        edit("light enabled in renders", lambda: setattr(rim, "hide_render", False), changes=False)
        edit("light hidden in viewport", lambda: setattr(rim, "hide_viewport", True))
        edit("light shown in viewport", lambda: setattr(rim, "hide_viewport", False))
        edit("light renamed", lambda: setattr(rim, "name", "rim_renamed"), changes=False, move=None)
        def to_spot():
            rim.data.type = 'SPOT'
            # Aimed at the furred skin.
            rim.rotation_mode = 'QUATERNION'
            rim.rotation_quaternion = (-rim.location).to_track_quat('-Z', 'Y')
            rim.data.spot_size = math.radians(50.0)
        edit("light retyped", to_spot, move=None)
        # Every ray visibility off: left out of the scene, as Blender's Cycles
        # leaves it out.
        edit("light unseen", lambda: [setattr(rim, a, False) for a in (
            "visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
            "visible_volume_scatter", "visible_shadow")], move=None)
        edit("light seen", lambda: [setattr(rim, a, True) for a in (
            "visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission",
            "visible_volume_scatter", "visible_shadow")], move=None)
        # A setting of the addon's own, which Blender changes without a
        # depsgraph update (shading_signature): the picture checked against a
        # new session's, not for a change (this scene shows none).
        edit("light max bounces", lambda: setattr(rim.data.bicycles, "max_bounces", 0), changes=False, move=None)
        edit("light removed", lambda: bpy.data.objects.remove(rim))
        rim = None
        edit("world sampling none", lambda: setattr(scene.world.bicycles, "sampling_method", 'NONE'), move=None)
        edit("world sampling auto", lambda: setattr(scene.world.bicycles, "sampling_method", 'AUTOMATIC'),
             move=None)
        # Two lights at once, one of them a copy sharing the other's light.
        def add_two():
            add_light()
            a = bpy.context.active_object
            b = a.copy()
            b.location = (2.0, -2.5, 1.5)
            scene.collection.objects.link(b)
        edit("two lights added", add_two)
        # The wrong way: lights added, hidden and removed 20 times in a row
        # while the session renders, without waiting for it. Each applies (or
        # is busy and applies at the next try), never a crash, and the last
        # picture is a new session's.
        rapid = []
        for i in range(20):
            fn = (add_light, lambda: setattr(bpy.context.active_object, "hide_viewport", True),
                  lambda: bpy.data.objects.remove(bpy.context.active_object))[i % 3]
            kind, shade, move_result = kind_and_update(state, fn)
            rapid.append(shade)
            time.sleep((0.0, 0.01, 0.05)[i % 3])
        last = state_frame(state, view)
        rapid_diff = float(np.abs(last - fresh_frame(scene, view)).mean()) if last is not None else None
        builds = state.builds
        state.stop()
        res = {"steps": steps, "builds": builds, "updates": state.updates, "rapid": rapid,
               "rapid_diff_to_fresh": rapid_diff}
        bad = {}
        for k, v in steps.items():
            good = v["shading"] == "applied" and v["move"] == v["move_want"] and \
                v["kind"] is not None and "scene" not in v["kind"] and \
                v["diff_to_fresh"] is not None and v["diff_to_fresh"] < 1e-3 and \
                (not v["changes"] or v["change"] > 1e-5)
            if not good:
                bad[k] = v
        res["bad"] = bad
        ok = before is not None and builds == 1 and not bad and all(r == "applied" for r in rapid) and \
            rapid_diff is not None and rapid_diff < 1e-3
        return ok, "", res

    if case == "viewport_move_objects":
        # Objects moved while the viewport renders move in place: no new
        # build, the fur follows its skin (its keys and BVHs kept), and the
        # picture is the one a new session gives for the moved scene. A Fur
        # object moved (it renders on its skin, wherever it is) changes
        # nothing.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        bpy.ops.mesh.primitive_cube_add(size=0.6, location=(-1.6, 0.0, -0.6))
        cube = bpy.context.active_object
        # Parented to an Empty, the skin moves with it.
        parent = bpy.data.objects.new("rig", None)
        scene.collection.objects.link(parent)
        skin.parent = parent
        bpy.context.view_layer.update()
        view = scene_view(scene, 160, 120)
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        steps = {}
        prev = [before]

        def edit(name, fn, want="applied"):
            fn()
            bpy.context.view_layer.update()
            t0 = time.monotonic()
            r = move_update(state)
            f = state_frame(state, view)
            seconds = round(time.monotonic() - t0, 2)
            ref = fresh_frame(scene, view)
            steps[name] = {"result": r, "want": want, "seconds": seconds,
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None}
            prev[0] = f
            return f
        edit("skin location", lambda: setattr(skin, "location", (skin.location[0] + 0.7, skin.location[1],
                                                                  skin.location[2] + 0.3)))
        edit("skin rotation and scale", lambda: (
            setattr(skin, "rotation_euler", (0.3, 0.5, 1.1)),
            setattr(skin, "scale", (1.2, 0.8, 1.0))))
        edit("cube", lambda: setattr(cube, "location", (1.8, 0.5, 0.4)))
        edit("fur object", lambda: setattr(scene.objects["fur"], "location", (5.0, 5.0, 5.0)), want="unchanged")
        edit("parent", lambda: setattr(parent, "location", (-0.4, 0.0, -0.2)))
        builds, moves = state.builds, state.moves
        state.stop()
        res = {"steps": steps, "builds": builds, "moves": moves}
        ok = before is not None and builds == 1 and moves == 4 and all(
            v["result"] == v["want"] and v["diff_to_fresh"] is not None and v["diff_to_fresh"] < 1e-3 and
            (v["want"] == "unchanged" or v["change"] > 1e-3) for v in steps.values())
        return ok, "", res

    if case == "viewport_move_instances":
        # A furred character placed twice by collection instances, sharing one
        # fur: moving one instancer moves that copy and its fur in place.
        import test_instances
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        scene.view_settings.view_transform = 'Standard'
        scene.bicycles.preview_samples = 8
        test_instances.instancer(scene, char, "a", (-1.6, 0.0, 0.0))
        b = test_instances.instancer(scene, char, "b", (1.6, 0.0, 0.0))
        bpy.context.view_layer.update()
        view = scene_view(scene, 240, 160)
        module, desc, warnings, files = describe(scene, view)
        files.cleanup()
        shared = [len(d.get("instances", [])) for d in desc["furs"]]
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        seen = []

        def handler(sc, dg):
            seen.append(viewport.update_kind(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)
        b.location = (1.2, 0.0, 0.8)
        b.rotation_euler = (0.0, 0.0, 0.7)
        bpy.context.view_layer.update()
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        kind = " ".join(k for k in seen if k) or None
        r = move_update(state)
        after = state_frame(state, view)
        ref = fresh_frame(scene, view)
        builds, moves = state.builds, state.moves
        state.stop()
        h, w = before.shape[:2]
        left = float(np.abs(after[:, : w // 2] - before[:, : w // 2]).mean())
        right = float(np.abs(after[:, w // 2:] - before[:, w // 2:]).mean())
        res = {"shared": shared, "kind": kind, "result": r, "builds": builds, "moves": moves,
               "diff_to_fresh": float(np.abs(after - ref).mean()), "left_change": left, "right_change": right}
        ok = shared == [1] and kind == "transform" and r == "applied" and builds == 1 and moves == 1 and \
            res["diff_to_fresh"] < 1e-3 and right > 1e-3 and left < right
        return ok, "", res

    def info_materials(scene, skin, fur_mat):
        """The skin's and the fur's materials reading Object Info Color (the
        fur takes its skin's), a cube whose material reads Object Index."""
        skin_mat = skin.data.materials[0]
        nt = skin_mat.node_tree
        info = nt.nodes.new("ShaderNodeObjectInfo")
        nt.links.new(info.outputs["Color"], nt.nodes["Principled BSDF"].inputs["Base Color"])
        nt = fur_mat.node_tree
        info = nt.nodes.new("ShaderNodeObjectInfo")
        nt.links.new(info.outputs["Color"], nt.nodes["Principled BSDF"].inputs["Base Color"])
        bpy.ops.mesh.primitive_cube_add(size=0.6, location=(-1.6, 0.0, -0.6))
        cube = bpy.context.active_object
        cube.name = "cube"
        cube_mat = bpy.data.materials.new("cube_mat")
        cube_mat.use_nodes = True
        nt = cube_mat.node_tree
        info = nt.nodes.new("ShaderNodeObjectInfo")
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = 'MULTIPLY'
        mul.inputs[1].default_value = 0.1
        nt.links.new(info.outputs["Object Index"], mul.inputs[0])
        nt.links.new(mul.outputs[0], nt.nodes["Principled BSDF"].inputs["Base Color"])
        cube.data.materials.append(cube_mat)
        skin.color = (0.8, 0.8, 0.8, 1.0)
        bpy.context.view_layer.update()
        return cube

    if case == "viewport_object_settings":
        # An object's own settings changed while the viewport renders change
        # in place: no new build, the fur taking its skin's Object Info
        # colour, and the picture a new session gives for the edited scene.
        # Settings a fur takes from its skin when its own equal them (its
        # Visibility, holdout) build the scene again, as the fur is then
        # made differently.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        cube = info_materials(scene, skin, fur_mat)
        view = scene_view(scene, 160, 120)
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        steps = {}
        prev = [before]
        kinds_seen = []

        def handler(sc, dg):
            kinds_seen.append(viewport.update_kind(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)

        # The state the viewport renders with: a new one after a rebuild, as
        # the addon builds the scene again.
        state_holder = [state]

        def run(name, fn, want="applied", changes=True, kind_want=None):
            kinds_seen.clear()
            fn()
            bpy.context.view_layer.update()
            kind = " ".join(k for k in kinds_seen if k) or None
            t0 = time.monotonic()
            r = move_update(state_holder[0])
            reason = state_holder[0].rebuild_reason if r == "rebuild" else ""
            if r == "rebuild":
                state_holder[0].stop()
                _, new_state = placed_state(scene, view)
                state_holder[0] = new_state
            f = state_frame(state_holder[0], view)
            seconds = round(time.monotonic() - t0, 2)
            ref = fresh_frame(scene, view)
            steps[name] = {"kind": kind, "result": r, "want": want, "reason": reason, "seconds": seconds,
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None
                           else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None, "changes": changes, "kind_want": kind_want}
            prev[0] = f
        run("skin colour", lambda: setattr(skin, "color", (0.9, 0.2, 0.1, 1.0)))
        run("cube pass index", lambda: setattr(cube, "pass_index", 6))
        run("cube colour", lambda: setattr(cube, "color", (0.1, 0.9, 0.2, 1.0)), changes=False)
        run("cube camera visibility", lambda: setattr(cube, "visible_camera", False))
        # Only its faint shadow and reflections go: the picture is checked
        # against a new session's, not for a change.
        run("cube unseen", lambda: [setattr(cube, a, False) for a in (
            "visible_diffuse", "visible_glossy", "visible_transmission", "visible_shadow",
            "visible_volume_scatter")], changes=False)
        run("cube seen again", lambda: [setattr(cube, a, True) for a in (
            "visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission", "visible_shadow",
            "visible_volume_scatter")])
        # Blender updates the collections with a holdout change: the lights
        # are matched again and the move compares the objects ("shading
        # object"); changed in place, it gives a new session's picture.
        run("cube holdout", lambda: setattr(cube, "is_holdout", True), kind_want="shading object")
        run("skin colour and move", lambda: (setattr(skin, "color", (0.2, 0.3, 0.9, 1.0)),
                                             setattr(skin, "location", (0.3, 0.0, 0.2))))
        run("skin pass index", lambda: setattr(skin, "pass_index", 3), changes=False)
        run("skin holdout", lambda: setattr(skin, "is_holdout", True), want="rebuild", kind_want="shading object")
        run("skin holdout off", lambda: setattr(skin, "is_holdout", False), want="rebuild",
            kind_want="shading object")
        run("nothing", lambda: None, want="unchanged", changes=False)
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        builds = sum(1 for v in steps.values() if v["result"] == "rebuild") + 1
        state_holder[0].stop()
        res = {"steps": steps, "builds": builds}
        bad = {}
        for k, v in steps.items():
            good = v["result"] == v["want"] and v["diff_to_fresh"] is not None and v["diff_to_fresh"] < 1e-3 \
                and (not v["changes"] or v["change"] > 1e-5) \
                and (v["want"] == "unchanged" or v["kind"] == v["kind_want"] or
                     (v["kind_want"] is None and v["kind"] is not None and "scene" not in v["kind"]))
            if not good:
                bad[k] = v
        res["bad"] = bad
        ok = before is not None and not bad and "fur" in steps["skin holdout"]["reason"]
        return ok, "", res

    if case == "viewport_object_settings_instances":
        # A furred character placed twice by collection instances, sharing one
        # fur: an instancer's Object Info colour (its instances take it)
        # changed in place tints that copy, its fur too.
        import test_instances
        scene, skin, fur, char, n = test_instances.char_scene(setup, write_groom, skin_sphere, add_fur, groom)
        scene.view_settings.view_transform = 'Standard'
        scene.bicycles.preview_samples = 8
        skin_mat = bpy.data.materials.new("skin_info")
        skin_mat.use_nodes = True
        nt = skin_mat.node_tree
        nt.links.new(nt.nodes.new("ShaderNodeObjectInfo").outputs["Color"],
                     nt.nodes["Principled BSDF"].inputs["Base Color"])
        skin.data.materials.clear()
        skin.data.materials.append(skin_mat)
        fur_mat = bpy.data.materials.new("fur_info")
        fur_mat.use_nodes = True
        nt = fur_mat.node_tree
        nt.links.new(nt.nodes.new("ShaderNodeObjectInfo").outputs["Color"],
                     nt.nodes["Principled BSDF"].inputs["Base Color"])
        fur.bicycles_fur.material = fur_mat
        test_instances.instancer(scene, char, "a", (-1.6, 0.0, 0.0))
        b = test_instances.instancer(scene, char, "b", (1.6, 0.0, 0.0))
        bpy.context.view_layer.update()
        view = scene_view(scene, 240, 160)
        module, desc, warnings, files = describe(scene, view)
        files.cleanup()
        shared = [len(d.get("instances", [])) for d in desc["furs"]]
        module, state = placed_state(scene, view)
        before = state_frame(state, view)
        seen = []

        def handler(sc, dg):
            seen.append(viewport.update_kind(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)
        b.color = (1.0, 0.1, 0.1, 1.0)
        bpy.context.view_layer.update()
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        kind = " ".join(k for k in seen if k) or None
        r = move_update(state)
        after = state_frame(state, view)
        ref = fresh_frame(scene, view)
        builds, moves = state.builds, state.moves
        state.stop()
        h, w = before.shape[:2]
        left = float(np.abs(after[:, : w // 2] - before[:, : w // 2]).mean())
        right = float(np.abs(after[:, w // 2:] - before[:, w // 2:]).mean())
        res = {"shared": shared, "kind": kind, "result": r, "builds": builds, "moves": moves,
               "diff_to_fresh": float(np.abs(after - ref).mean()), "left_change": left, "right_change": right}
        ok = shared == [1] and kind == "object" and r == "applied" and builds == 1 and moves == 1 and \
            res["diff_to_fresh"] < 1e-3 and right > 1e-3 and left < right / 10
        return ok, "", res

    if case == "viewport_move_wrong":
        # The wrong way: a move that also changed a setting, an object of the
        # session deleted, bad descriptions, a stopped session, a session not
        # built yet, a fur rendering bald, 30 moves in a row while it renders.
        # Each is a rebuild, a Python error, "unchanged" or applied, never a
        # crash, and the session keeps rendering.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials(strands=100)
        view = scene_view(scene, 160, 120)
        module, state = placed_state(scene, view)
        state_frame(state, view)
        checks = {}

        def expect(name, exc, fn):
            try:
                checks[name] = "no error: %s" % (fn(),)
            except exc as e:
                checks[name] = "ok: %s" % e
            except Exception as e:  # noqa: BLE001 - reported
                checks[name] = "wrong error %s: %s" % (type(e).__name__, e)
        good, _ = sync.transform_description(bpy.context.evaluated_depsgraph_get())
        session = state.session
        nan = np.full(16, np.nan, dtype=np.float32)
        expect("not a list", TypeError, lambda: module.viewport_transforms(session, {"a": 1}))
        expect("not dicts", ValueError, lambda: module.viewport_transforms(session, [3]))
        expect("no name", ValueError, lambda: module.viewport_transforms(session, [{"matrices": good[0]["matrices"]}]))
        expect("short matrix", ValueError, lambda: module.viewport_transforms(
            session, [dict(good[0], matrices=np.zeros(3, dtype=np.float32))]))
        expect("not finite", ValueError, lambda: module.viewport_transforms(
            session, [dict(g, matrices=nan) for g in good]))
        expect("capsule", TypeError, lambda: module.viewport_transforms(object(), good))
        checks["nothing moved"] = module.viewport_transforms(session, good)
        checks["object missing"] = module.viewport_transforms(session, good[1:])
        checks["extra object"] = module.viewport_transforms(session, good + [dict(good[0], name="not_there")])
        # Still renders after the bad calls (none moved anything), and a good
        # move applies.
        skin.location = (0.3, 0.0, 0.0)
        bpy.context.view_layer.update()
        checks["good after bad"] = move_update(state)
        after_bad = state_frame(state, view)
        checks["good after bad diff"] = float(np.abs(after_bad - fresh_frame(scene, view)).mean())
        # 30 moves in a row while it renders.
        rapid = []
        for i in range(30):
            skin.location = (0.3 + 0.02 * i, 0.01 * i, 0.0)
            bpy.context.view_layer.update()
            rapid.append(move_update(state))
            time.sleep((0.0, 0.01, 0.05)[i % 3])
        last = state_frame(state, view)
        rapid_diff = float(np.abs(last - fresh_frame(scene, view)).mean()) if last is not None else None
        # A move and a setting changed together: both in place.
        skin.location = (0.0, 0.0, 0.0)
        skin.pass_index = 7
        bpy.context.view_layer.update()
        checks["moved and pass index"] = move_update(state)
        f = state_frame(state, view)
        checks["moved and pass index diff"] = float(np.abs(f - fresh_frame(scene, view)).mean()) \
            if f is not None else None
        # Bad settings: a ValueError, nothing changed, the session renders on.
        good, _ = sync.transform_description(bpy.context.evaluated_depsgraph_get())
        skin_name = next(g["name"] for g in good if g["name"] == skin.name)
        idx = next(i for i, g in enumerate(good) if g["name"] == skin_name)

        def bad(**kw):
            objs = [dict(g) for g in good]
            objs[idx].update(kw)
            return module.viewport_transforms(session, objs)
        expect("negative pass index", ValueError, lambda: bad(pass_index=-1))
        expect("short visibility", ValueError, lambda: bad(visibility=[True, False]))
        expect("bad colour", ValueError, lambda: bad(object_color="red"))
        expect("bad attributes", ValueError, lambda: bad(object_attributes=[("a", None)]))
        expect("bad offset", ValueError, lambda: bad(shadow_terminator_geometry_offset=float("nan")))
        checks["unchanged after bad settings"] = module.viewport_transforms(session, good)
        # 30 colour changes in a row while it renders.
        rapid_colour = []
        for i in range(30):
            skin.color = (0.5 + 0.015 * i, 0.4, 0.3, 1.0)
            bpy.context.view_layer.update()
            rapid_colour.append(move_update(state))
            time.sleep((0.0, 0.01, 0.05)[i % 3])
        last = state_frame(state, view)
        checks["rapid colour diff"] = float(np.abs(last - fresh_frame(scene, view)).mean()) \
            if last is not None else None
        checks["rapid colour"] = "%d applied, %d unchanged, %d other" % (
            rapid_colour.count("applied"), rapid_colour.count("unchanged"),
            len(rapid_colour) - rapid_colour.count("applied") - rapid_colour.count("unchanged"))
        # A material slot changed with a move: the scene is built again.
        other = bpy.data.materials.new("other_mat")
        skin.location = (0.1, 0.0, 0.0)
        skin.material_slots[0].link = 'OBJECT'
        skin.material_slots[0].material = other
        bpy.context.view_layer.update()
        checks["moved and material"] = move_update(state)
        checks["moved and material reason"] = state.rebuild_reason
        skin.material_slots[0].link = 'DATA'
        # A Fur object's setting changed with a move: built again.
        _, st5 = placed_state(scene, view)
        state_frame(st5, view)
        scene.objects["fur"].bicycles_fur.radius_scale *= 2.0
        skin.location = (0.0, 0.1, 0.0)
        bpy.context.view_layer.update()
        checks["moved and fur setting"] = move_update(st5)
        checks["moved and fur setting reason"] = st5.rebuild_reason
        # The skin hidden from every ray (its fur, following it, would then
        # not be made): built again.
        _, st6 = placed_state(scene, view)
        state_frame(st6, view)
        for a in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission", "visible_shadow",
                  "visible_volume_scatter"):
            setattr(skin, a, False)
        bpy.context.view_layer.update()
        checks["skin hidden"] = move_update(st6)
        checks["skin hidden reason"] = st6.rebuild_reason
        st5.stop()
        st6.stop()
        for a in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission", "visible_shadow",
                  "visible_volume_scatter"):
            setattr(skin, a, True)
        skin.pass_index = 0
        builds = state.builds
        state.stop()
        checks["after stop"] = move_update(state)
        try:
            module.viewport_transforms(session, good)
            checks["stopped session"] = "no error"
        except RuntimeError as e:
            checks["stopped session"] = "ok: %s" % e
        st2 = viewport.ViewportState(module)
        st2.building = True
        checks["while building"] = st2.move(good, {})
        st2.building = False
        checks["no session"] = st2.move(good, {})
        st2.stop()
        # A cube deleted after the session was built with it.
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(1.5, 0.0, 0.0))
        cube = bpy.context.active_object
        bpy.context.view_layer.update()
        _, st4 = placed_state(scene, view)
        state_frame(st4, view)
        bpy.data.objects.remove(cube)
        bpy.context.view_layer.update()
        checks["object deleted"] = move_update(st4)
        checks["object deleted reason"] = st4.rebuild_reason
        st4.stop()
        # A cube no ray sees, left out of the scene, then seen: built again.
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(1.5, 0.0, 0.0))
        cube = bpy.context.active_object
        for a in ("visible_camera", "visible_diffuse", "visible_glossy", "visible_transmission", "visible_shadow",
                  "visible_volume_scatter"):
            setattr(cube, a, False)
        bpy.context.view_layer.update()
        _, st7 = placed_state(scene, view)
        state_frame(st7, view)
        cube.visible_camera = True
        bpy.context.view_layer.update()
        checks["left out shown"] = move_update(st7)
        checks["left out shown reason"] = st7.rebuild_reason
        st7.stop()
        bpy.data.objects.remove(cube)
        bpy.context.view_layer.update()
        # A fur rendering bald (no skin): the skin still moves in place.
        scene.objects["fur"].bicycles_fur.skin = None
        _, st3 = placed_state(scene, view)
        state_frame(st3, view)
        skin.location = (0.0, 0.4, 0.2)
        bpy.context.view_layer.update()
        checks["bald"] = move_update(st3)
        bald = state_frame(st3, view)
        checks["bald diff"] = float(np.abs(bald - fresh_frame(scene, view)).mean()) if bald is not None else None
        st3.stop()
        res = {"checks": checks, "rapid": rapid, "rapid_diff_to_fresh": rapid_diff, "builds": builds}
        errors_ok = all(checks[k].startswith("ok") for k in (
            "not a list", "not dicts", "no name", "short matrix", "not finite", "capsule", "stopped session"))
        ok = errors_ok and checks["nothing moved"] == "unchanged" and \
            checks["object missing"].startswith("rebuild") and checks["extra object"] == "unchanged" and \
            checks["good after bad"] == "applied" and checks["good after bad diff"] < 1e-3 and \
            all(r in ("applied", "unchanged") for r in rapid) and rapid.count("applied") >= 25 and \
            rapid_diff is not None and rapid_diff < 1e-3 and \
            checks["moved and pass index"] == "applied" and checks["moved and pass index diff"] is not None and \
            checks["moved and pass index diff"] < 1e-3 and \
            all(checks[k].startswith("ok") for k in (
                "negative pass index", "short visibility", "bad colour", "bad attributes", "bad offset")) and \
            checks["unchanged after bad settings"] == "unchanged" and \
            rapid_colour.count("applied") >= 25 and all(r in ("applied", "unchanged") for r in rapid_colour) and \
            checks["rapid colour diff"] is not None and checks["rapid colour diff"] < 1e-3 and \
            checks["moved and material"] == "rebuild" and "other materials" in checks["moved and material reason"] and \
            checks["moved and fur setting"] == "rebuild" and "fur" in checks["moved and fur setting reason"] and \
            checks["skin hidden"] == "rebuild" and "fur" in checks["skin hidden reason"] and \
            checks["left out shown"] == "rebuild" and "left out" in checks["left out shown reason"] and \
            checks["object deleted"] == "rebuild" and "gone" in checks["object deleted reason"] and \
            checks["after stop"] == "rebuild" and checks["while building"] == "busy" and \
            checks["no session"] == "rebuild" and checks["bald"] == "applied" and \
            checks["bald diff"] is not None and checks["bald diff"] < 1e-3 and builds == 1
        return ok, "", res

    if case == "viewport_inplace_wrong":
        # The wrong way: lights renamed, retyped and added straight through
        # the module, two lights of one name, an unknown light type, the
        # world's importance sampling turned off, bad descriptions, a stopped
        # session, a session not built yet, a fur rendering bald, 20 updates
        # in a row. Each is a rebuild, a Python error or applied, never a
        # crash; a bad description changes nothing, and the session keeps
        # rendering.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials(strands=100)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        state = viewport.ViewportState(module)
        state.start(desc, view, files)
        state_frame(state, view)
        checks = {}

        def expect(name, exc, fn):
            try:
                checks[name] = "no error: %s" % (fn(),)
            except exc as e:
                checks[name] = "ok: %s" % e
            except Exception as e:  # noqa: BLE001 - reported
                checks[name] = "wrong error %s: %s" % (type(e).__name__, e)
        good, _ = sync.shading_description(bpy.context.evaluated_depsgraph_get())
        session = state.session
        expect("lights not a list", ValueError, lambda: module.viewport_update(session, dict(good, lights=3)))
        expect("materials not a list", ValueError, lambda: module.viewport_update(session, dict(good, materials=5)))
        expect("bad graph", ValueError, lambda: module.viewport_update(
            session, dict(good, materials=[{"name": "skin_mat", "graph": 7}])))
        expect("bad light matrices", ValueError, lambda: module.viewport_update(
            session, dict(good, lights=[dict(good["lights"][0], matrices=np.zeros(3, dtype=np.float32))])))
        expect("bad world sampling", ValueError, lambda: module.viewport_update(
            session, dict(good, world=dict(good["world"], sampling_method="SOMETIMES"))))
        expect("not a dict", TypeError, lambda: module.viewport_update(session, []))
        expect("capsule", TypeError, lambda: module.viewport_update(object(), good))
        # An unknown light type after a good second light: nothing changes,
        # the second light is not made.
        expect("unknown light type", ValueError, lambda: module.viewport_update(
            session, dict(good, lights=[good["lights"][0], dict(good["lights"][0], name="laser", type="LASER")])))
        checks["unknown material"] = module.viewport_update(
            session, dict(good, materials=[{"name": "no_such_material", "color": (1, 0, 0)}]))
        def until_not_busy(d):
            # An applied update starts the session updating its scene, which
            # makes the next call busy for a moment.
            t0 = time.monotonic()
            while True:
                r = module.viewport_update(session, d)
                if r != "busy" or time.monotonic() - t0 > 30:
                    return r
                time.sleep(0.02)
        checks["light renamed"] = until_not_busy(dict(good, lights=[dict(good["lights"][0], name="other")]))
        checks["light retyped"] = until_not_busy(dict(good, lights=[dict(good["lights"][0], type="SUN")]))
        checks["two lights one name"] = until_not_busy(
            dict(good, lights=[good["lights"][0], dict(good["lights"][0], type="SPOT")]))
        checks["no lights key"] = until_not_busy({k: v for k, v in good.items() if k != "lights"})
        # Still renders after the bad calls, and a good update applies.
        checks["good after bad"] = shading_update(state)
        after_bad = state_frame(state, view)
        # 20 updates in a row while it renders, colours changing.
        bsdf = fur_mat.node_tree.nodes["Principled BSDF"]
        rapid = []
        for i in range(20):
            bsdf.inputs["Base Color"].default_value = (i / 20.0, 0.5, 1.0 - i / 20.0, 1.0)
            bpy.context.view_layer.update()
            rapid.append(shading_update(state))
            time.sleep((0.0, 0.01, 0.05)[i % 3])
        last = state_frame(state, view)
        rapid_diff = float(np.abs(last - fresh_frame(scene, view)).mean()) if last is not None else None
        # A second light, then removed, and the world's importance sampling
        # off: changed in place, the picture a new session's.
        bpy.ops.object.light_add(type='POINT', location=(2.0, -2.0, 3.0))
        bpy.context.view_layer.update()
        checks["light added"] = shading_update(state)
        bpy.data.objects.remove(bpy.context.active_object)
        scene.world.bicycles.sampling_method = 'NONE'
        bpy.context.view_layer.update()
        checks["world sampling none"] = shading_update(state)
        sampling_none = state_frame(state, view)
        sampling_none_diff = float(np.abs(sampling_none - fresh_frame(scene, view)).mean()) \
            if sampling_none is not None else None
        builds = state.builds
        state.stop()
        # A stopped session, and a state whose scene is still being built.
        checks["after stop"] = shading_update(state)
        st2 = viewport.ViewportState(module)
        st2.building = True
        checks["while building"] = st2.update(good, shading.ImageFiles())
        st2.building = False
        checks["no session"] = st2.update(good, shading.ImageFiles())
        st2.stop()
        try:
            module.viewport_update(session, good)
            checks["stopped session"] = "no error"
        except RuntimeError as e:
            checks["stopped session"] = "ok: %s" % e
        # A fur rendering bald (no skin): its material still changes in place.
        scene.objects["fur"].bicycles_fur.skin = None
        module, desc, warnings, files = describe(scene, view)
        st3 = viewport.ViewportState(module)
        st3.start(desc, view, files)
        state_frame(st3, view)
        bsdf.inputs["Base Color"].default_value = (1.0, 0.0, 1.0, 1.0)
        bpy.context.view_layer.update()
        checks["bald"] = shading_update(st3)
        bald = state_frame(st3, view)
        # A light added to it in place, and the session stopped at once, while
        # it updates its scene for the light.
        bpy.ops.object.light_add(type='POINT', location=(-2.0, -2.0, 2.0))
        bpy.context.view_layer.update()
        checks["bald light"] = shading_update(st3)
        st3.stop()
        res = {"checks": checks, "rapid": rapid, "rapid_diff_to_fresh": rapid_diff, "builds": builds,
               "sampling_none_diff_to_fresh": sampling_none_diff}
        errors_ok = all(checks[k].startswith("ok") for k in (
            "lights not a list", "materials not a list", "bad graph", "bad light matrices", "bad world sampling",
            "not a dict", "capsule", "stopped session", "unknown light type"))
        ok = errors_ok and checks["unknown material"] == "applied" and \
            checks["light renamed"] == "applied" and checks["light retyped"] == "applied" and \
            checks["two lights one name"] == "applied" and \
            checks["no lights key"].startswith("rebuild") and checks["good after bad"] == "applied" and \
            after_bad is not None and all(r == "applied" for r in rapid) and rapid_diff is not None and \
            rapid_diff < 1e-3 and checks["light added"] == "applied" and \
            checks["world sampling none"] == "applied" and sampling_none_diff is not None and \
            sampling_none_diff < 1e-3 and checks["after stop"] == "rebuild" and \
            checks["while building"] == "busy" and checks["no session"] == "rebuild" and \
            checks["bald"] == "applied" and bald is not None and checks["bald light"] == "applied" and builds == 1
        return ok, "", res

    if case == "viewport_update_kind":
        # Which edits change the scene in place and which build it again.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        seen = []

        def handler(sc, dg):
            seen.append(viewport.update_kind(dg))
        bpy.app.handlers.depsgraph_update_post.append(handler)
        kinds = {}

        def step(name, fn):
            seen.clear()
            fn()
            bpy.context.view_layer.update()
            got = [k for k in seen if k is not None]
            if "scene" in got:
                kinds[name] = "scene"
            else:
                kinds[name] = " ".join(k for k in ("shading", "transform", "object")
                                       if any(k in g for g in got)) or None
        light = next(o for o in scene.objects if o.type == 'LIGHT')
        bsdf = skin_mat.node_tree.nodes["Principled BSDF"]
        step("select", lambda: skin.select_set(True))
        step("camera move", lambda: setattr(scene.camera, "location", (1.0, -9.0, 2.0)))
        step("skin material colour", lambda: setattr(bsdf.inputs["Base Color"], "default_value", (1, 0, 0, 1)))
        step("skin material viewport colour", lambda: setattr(skin_mat, "diffuse_color", (0, 1, 0, 1)))
        step("fur material colour", lambda: setattr(
            fur_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"], "default_value", (0, 0, 1, 1)))
        step("fur material link", lambda: fur_mat.node_tree.links.new(
            fur_mat.node_tree.nodes.new("ShaderNodeHairInfo").outputs["Intercept"],
            fur_mat.node_tree.nodes["Principled BSDF"].inputs["Roughness"]))
        step("light energy", lambda: setattr(light.data, "energy", 123.0))
        step("light move", lambda: setattr(light, "location", (3.0, 1.0, 4.0)))
        step("world colour", lambda: setattr(scene.world.node_tree.nodes["Background"].inputs["Color"],
                                             "default_value", (0.2, 0.2, 0.2, 1)))
        step("world ao distance", lambda: setattr(scene.world.light_settings, "distance", 3.0))
        step("skin move", lambda: setattr(skin, "location", (0.0, 0.0, 0.5)))
        step("fur object move", lambda: setattr(scene.objects["fur"], "location", (0.0, 1.0, 0.0)))
        step("skin move and colour edit", lambda: (
            setattr(skin, "location", (0.0, 0.0, 0.7)),
            setattr(bsdf.inputs["Base Color"], "default_value", (0, 1, 0, 1))))
        step("skin colour", lambda: setattr(skin, "color", (1, 0, 0, 1)))
        step("fur object colour", lambda: setattr(scene.objects["fur"], "color", (0, 0, 1, 1)))
        step("fur strand step", lambda: setattr(scene.objects["fur"].bicycles_fur, "strand_step", 2))
        step("skin pass index", lambda: setattr(skin, "pass_index", 4))
        step("skin camera visibility", lambda: setattr(skin, "visible_camera", False))
        step("skin vertex", lambda: skin.data.vertices[0].co.__setitem__(0, 2.0))
        other = bpy.data.materials.new("other")
        step("material slot added", lambda: skin.data.materials.append(other))
        step("hide light", lambda: setattr(light, "hide_render", True))
        step("show light", lambda: setattr(light, "hide_render", False))
        step("light hidden in viewport", lambda: setattr(light, "hide_viewport", True))
        step("light shown in viewport", lambda: setattr(light, "hide_viewport", False))
        step("light added", lambda: bpy.ops.object.light_add(type='SPOT', location=(2.0, 2.0, 2.0)))
        spot = bpy.context.active_object
        step("light renamed", lambda: setattr(spot, "name", "spot_renamed"))
        step("light retyped", lambda: setattr(spot.data, "type", 'AREA'))
        step("light removed", lambda: bpy.data.objects.remove(spot))
        step("skin holdout", lambda: setattr(skin, "is_holdout", True))
        step("mesh added", lambda: bpy.ops.mesh.primitive_cube_add(location=(3.0, 0.0, 0.0)))
        # A Curves object (hair curves, as ALab's whiskers): a light hidden
        # with it in the scene still changes in place, its own colour and its
        # material change in place, its points edited build the scene again.
        whisker = bpy.data.hair_curves.new("whisker")
        whisker.add_curves([4])
        whisker_mat = bpy.data.materials.new("whisker_mat")
        whisker_mat.use_nodes = True
        whisker.materials.append(whisker_mat)
        curves = bpy.data.objects.new("whisker", whisker)
        scene.collection.objects.link(curves)
        bpy.context.view_layer.update()
        step("light hidden beside Curves", lambda: setattr(light, "hide_viewport", True))
        step("Curves object colour", lambda: setattr(curves, "color", (1, 0, 0, 1)))
        step("Curves material colour", lambda: whisker_mat.node_tree.nodes["Principled BSDF"].inputs[
            "Base Color"].__setattr__("default_value", (0.2, 0.3, 0.9, 1.0)))
        step("Curves points edited", lambda: (whisker.position_data.foreach_set(
            "vector", np.arange(12, dtype=np.float32)), whisker.update_tag()))
        bpy.app.handlers.depsgraph_update_post.remove(handler)
        res = kinds
        want = {"select": None, "camera move": None, "skin material colour": "shading",
                "skin material viewport colour": "shading", "fur material colour": "shading",
                "fur material link": "shading", "light energy": "shading", "light move": "shading",
                "world colour": "shading", "world ao distance": "shading", "skin move": "transform",
                "fur object move": "transform", "skin move and colour edit": "shading transform",
                "skin colour": "object", "skin pass index": "object", "skin camera visibility": "object",
                # A Fur object's own settings: the move compares them with
                # the session's (and builds the scene again); its fur
                # settings reach the viewport through settings_signature, not
                # the depsgraph.
                "fur object colour": "object", "fur strand step": None,
                "skin vertex": "scene", "material slot added": "scene",
                # Blender updates the collections, and every object, when an
                # object is added, removed, hidden or shown or a holdout
                # changes: the lights change in place, the move compares the
                # rest.
                "hide light": "shading object", "show light": "shading object",
                "light hidden in viewport": "shading object", "light shown in viewport": "shading object",
                "light added": "shading object", "light renamed": "shading", "light retyped": "shading",
                "light removed": "shading object", "skin holdout": "shading object", "mesh added": "scene",
                "light hidden beside Curves": "shading object", "Curves object colour": "object",
                "Curves material colour": "shading", "Curves points edited": "scene"}
        res["wrong"] = {k: kinds.get(k) for k, v in want.items() if kinds.get(k) != v}
        ok = not res["wrong"]
        return ok, "", res

    if case == "viewport_camera":
        # view_camera's viewplane against Blender's own camera frame: for a
        # camera view filling the region (zoom and offset as Blender sets
        # them when the frame fits), the viewplane of a final render.
        scene, skin, n = fur_scene()
        cam = scene.camera.data
        checks = {}
        for name, setup_cam in (("persp", lambda: None),
                                ("shift", lambda: (setattr(cam, "shift_x", 0.2), setattr(cam, "shift_y", -0.1))),
                                ("ortho", lambda: (setattr(cam, "type", 'ORTHO'), setattr(cam, "ortho_scale", 5.0))),
                                ("vertical", lambda: setattr(cam, "sensor_fit", 'VERTICAL'))):
            setup_cam()
            for w, h in ((160, 120), (90, 160)):
                # Zoom 1 and no offset: the camera's own viewplane.
                ref = sync.camera_viewplane(cam, w, h)
                half = (0.5 * cam.ortho_scale if cam.type == 'ORTHO' else
                        0.5 * (cam.sensor_height if cam.sensor_fit == 'VERTICAL' else cam.sensor_width) / cam.lens)
                fit = cam.sensor_fit
                horizontal = (w > h) if fit == 'AUTO' else (fit == 'HORIZONTAL')
                mine = viewport._viewplane(half, horizontal, w, h, 1.0, (cam.shift_x, cam.shift_y), (0.0, 0.0))
                checks["%s %dx%d" % (name, w, h)] = float(np.abs(mine - ref).max())
        # The free view: 36 mm sensor, zoom 2, as a 72 mm sensor.
        free = viewport._viewplane(0.5 * 36.0 / 50.0, True, 200, 100, 2.0, (0, 0), (0, 0))
        checks["free view"] = float(abs(free[1] - 72.0 / 50.0 / 2.0))
        res = checks
        ok = all(v < 1e-6 for v in checks.values())
        return ok, "", res

    if case == "viewport_own_settings":
        # The viewport's own Fast GI bounces (Light Paths > Fast GI
        # Approximation > Viewport Bounces) and volume step rate (Render >
        # Volumes > Viewport), as Blender's Cycles: the viewport renders with
        # them, the same picture as a final render given them as its Render
        # Bounces and Step Rate Render, and not the final render's own.
        import test_settings
        scene, skin, n = fur_scene(samples=16)
        test_settings.fog_box(scene)
        s = scene.bicycles
        s.volume_biased = True
        s.use_fast_gi, s.fast_gi_method = True, 'REPLACE'
        s.max_bounces = s.diffuse_bounces = 4
        viewport_values = {"ao_bounces": 0, "volume_preview_step_rate": 40.0}
        render_values = {"ao_bounces_render": 1, "volume_step_rate": 1.0}
        for k, v in list(viewport_values.items()) + list(render_values.items()):
            setattr(s, k, v)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        session, error, _ = start(module, desc)
        r, frame, _ = wait(module, session)
        module.viewport_stop(session)
        files.cleanup()
        final_own, _ = final_pixels(scene, out, case + "_final_own")
        s.ao_bounces_render, s.volume_step_rate = viewport_values["ao_bounces"], \
            viewport_values["volume_preview_step_rate"]
        final_as_viewport, last = final_pixels(scene, out, case + "_final_as_viewport")
        res = {"error": str(error or ""), "desc": {"ao_bounces": desc.get("ao_bounces"),
                                                    "volume_step_rate": desc.get("volume_step_rate")}}
        if frame is not None:
            mine = to_display(frame)
            res["same_diff"] = float(np.abs(mine - final_as_viewport[:, :, :3]).mean())
            res["own_diff"] = float(np.abs(mine - final_own[:, :, :3]).mean())
        ok = error is None and frame is not None and res["desc"] == {"ao_bounces": 0, "volume_step_rate": 40.0} \
            and res["same_diff"] < 0.004 and res["own_diff"] > max(0.005, 3 * res["same_diff"]) \
            and not last.get("error")
        return ok, "", res

    if case == "viewport_final_only":
        # Settings only final renders read (Render samples and noise
        # threshold, tiles, Step Rate Render, Fast GI Render Bounces, motion
        # steps, Layer Samples) leave the Rendered viewport's session as it
        # is, as a Render sampling preset does. The viewport's own samples,
        # Light Paths and their presets, Fast GI, the volumes' settings and
        # Film Transparent change it in place (shading_signature); the
        # threads sync it again (settings_signature).
        from bicycles import ui
        scene, skin, n = fur_scene()
        s = scene.bicycles
        depsgraph = bpy.context.evaluated_depsgraph_get()
        known = all(k in s.bl_rna.properties for k in viewport.FINAL_ONLY | viewport.IN_PLACE)
        # Every scene setting is final only, changed in place or the threads
        # (and the property group's own name).
        every = {p.identifier for p in s.bl_rna.properties if p.identifier not in ("rna_type", "name")}
        left = sorted(every - viewport.FINAL_ONLY - viewport.IN_PLACE)
        sorted_out = left == ["threads"] and not viewport.FINAL_ONLY & viewport.IN_PLACE

        def signatures():
            return viewport.settings_signature(depsgraph), viewport.shading_signature(depsgraph)
        base = signatures()
        same, notes = [], []
        for k, v in (("samples", 999), ("use_adaptive_sampling", False), ("adaptive_threshold", 0.3),
                     ("use_auto_tile", False), ("tile_size", 64), ("volume_step_rate", 7.0),
                     ("ao_bounces_render", 9), ("motion_steps", 9), ("use_layer_samples", 'IGNORE')):
            old = getattr(s, k)
            setattr(s, k, v)
            same.append((k, signatures() == base))
            setattr(s, k, old)
        changes = []
        for k, v in (("preview_samples", 3), ("volume_preview_step_rate", 7.0), ("ao_bounces", 9),
                     ("max_bounces", 2), ("use_fast_gi", True), ("seed", 5), ("volume_biased", True),
                     ("film_transparent_glass", True)):
            old = getattr(s, k)
            setattr(s, k, v)
            now = signatures()
            changes.append((k, now[0] == base[0] and now[1] != base[1]))
            setattr(s, k, old)
        scene.render.film_transparent = True
        now = signatures()
        changes.append(("film_transparent", now[0] == base[0] and now[1] != base[1]))
        scene.render.film_transparent = False
        s.threads = 1
        rebuilt = signatures()[0] != base[0]
        s.threads = 0
        presets = {}
        for kind, name in (("sampling", "Final"), ("viewport_sampling", "Final"), ("integrator", "Direct_Light")):
            path = os.path.join(ui.PRESETS_ROOT, "presets", "bicycles", kind, name + ".py")
            menu = {"sampling": "RENDER_PT_bicycles_sampling_presets",
                    "viewport_sampling": "RENDER_PT_bicycles_viewport_sampling_presets",
                    "integrator": "RENDER_PT_bicycles_integrator_presets"}[kind]
            before = signatures()
            bpy.ops.script.execute_preset(filepath=path, menu_idname=menu)
            after = signatures()
            presets[kind] = "sync" if after[0] != before[0] else "in place" if after[1] != before[1] else "kept"
        res = {"known": known, "sorted_out": sorted_out, "left": left, "kept": dict(same), "in_place": dict(changes),
               "threads_sync": rebuilt, "presets": presets}
        ok = known and sorted_out and all(v for _, v in same) and all(v for _, v in changes) and rebuilt and \
            presets == {"sampling": "kept", "viewport_sampling": "in place", "integrator": "in place"}
        return ok, "", res

    if case == "viewport_integrator_inplace":
        # Light Paths (a preset and single bounces), clamping, Fast GI, the
        # viewport's samples and noise threshold, the seed, Render > Volumes
        # (Biased, its viewport step rate) and Film Transparent changed while
        # the viewport renders change the session's scene in place, as
        # Blender's Cycles syncs its integrator at every update: no new
        # build, the fur and its BVH kept, and the picture a new session
        # gives for the edited scene. The addon's own decision is checked
        # too: each edit changes shading_signature, not settings_signature.
        import test_settings
        from bicycles import ui
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials()
        test_settings.fog_box(scene)
        s = scene.bicycles
        s.preview_samples = 16
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        state = viewport.ViewportState(module)
        state.start(desc, view, files)
        before = state_frame(state, view)
        made_first = state.fur_made
        steps = {}
        prev = [before]

        def edit(name, fn):
            dg = bpy.context.evaluated_depsgraph_get()
            sig, shade = viewport.settings_signature(dg), viewport.shading_signature(dg)
            fn()
            bpy.context.view_layer.update()
            dg = bpy.context.evaluated_depsgraph_get()
            decided = "sync" if viewport.settings_signature(dg) != sig else \
                "in place" if viewport.shading_signature(dg) != shade else "nothing"
            t0 = time.monotonic()
            r = shading_update(state)
            f = state_frame(state, view)
            seconds = round(time.monotonic() - t0, 2)
            ref = fresh_frame(scene, view)
            steps[name] = {"decided": decided, "result": r, "seconds": seconds, "fur_made": state.fur_made,
                           "diff_to_fresh": float(np.abs(f - ref).mean()) if f is not None and ref is not None else None,
                           "change": float(np.abs(f - prev[0]).mean()) if f is not None and prev[0] is not None
                           else None}
            prev[0] = f
            return f

        def preset(kind, name, menu):
            bpy.ops.script.execute_preset(filepath=os.path.join(ui.PRESETS_ROOT, "presets", "bicycles", kind,
                                                                name + ".py"), menu_idname=menu)
        edit("light paths preset Direct Light",
             lambda: preset("integrator", "Direct_Light", "RENDER_PT_bicycles_integrator_presets"))
        edit("bounces and clamping", lambda: (setattr(s, "max_bounces", 8), setattr(s, "diffuse_bounces", 3),
                                              setattr(s, "volume_bounces", 2),
                                              setattr(s, "sample_clamp_direct", 0.5)))
        edit("fast gi", lambda: (setattr(s, "use_fast_gi", True), setattr(s, "fast_gi_method", 'ADD'),
                                 setattr(s, "ao_bounces", 1)))
        edit("viewport samples and seed", lambda: (setattr(s, "preview_samples", 4), setattr(s, "seed", 7)))
        edit("volumes biased", lambda: (setattr(s, "volume_biased", True),
                                        setattr(s, "volume_preview_step_rate", 4.0)))
        edit("film transparent", lambda: setattr(scene.render, "film_transparent", True))
        edit("viewport sampling preset Preview",
             lambda: preset("viewport_sampling", "Preview", "RENDER_PT_bicycles_viewport_sampling_presets"))
        builds, updates = state.builds, state.updates
        error = state.error
        state.stop()
        res = {"steps": steps, "builds": builds, "updates": updates, "error": error, "fur_made_first": made_first}
        # Each edit is decided in place, shows (the picture changes) and
        # gives a new session's picture for the edited scene; the fur is made
        # once, when the session is built.
        ok = before is not None and builds == 1 and updates == len(steps) and not error and made_first == 1 and \
            all(v["decided"] == "in place" and v["result"] == "applied" and v["fur_made"] == 1 and
                v["diff_to_fresh"] is not None and
                v["diff_to_fresh"] < 1e-3 and v["change"] is not None and v["change"] > 1e-3
                for v in steps.values())
        return ok, "", res

    if case == "viewport_integrator_wrong":
        # The wrong way: integrator settings out of range, not numbers, not a
        # dict, samples 0, an unknown Fast GI method, straight through the
        # module, and through the addon's update. Each is a Python error or a
        # rebuild, never a crash; a bad integrator description changes
        # nothing (a good update then gives a new session's picture), and an
        # update to a stopped session raises.
        scene, skin, n, skin_mat, fur_mat = furred_scene_with_materials(strands=100)
        view = scene_view(scene, 160, 120)
        module, desc, warnings, files = describe(scene, view)
        state = viewport.ViewportState(module)
        state.start(desc, view, files)
        before = state_frame(state, view)
        good, _ = sync.shading_description(bpy.context.evaluated_depsgraph_get())
        session = state.session
        checks = {}
        for k, v in (("max_bounces", -1), ("max_bounces", 5000), ("max_bounces", "x"), ("samples", 0),
                     ("samples", 1 << 30), ("volume_step_rate", float("nan")), ("volume_step_rate", 0.0),
                     ("light_sampling_threshold", 2.0), ("blur_glossy", float("inf")), ("seed", -3),
                     ("volume_max_steps", 1), ("fast_gi", "SOMETIMES"), ("ao_bounces", -1)):
            name = "%s=%r" % (k, v)
            try:
                checks[name] = "no error: %s" % module.viewport_update(
                    session, dict(good, integrator=dict(good["integrator"], **{k: v})))
            except ValueError as e:
                checks[name] = "ok: %s" % e
            except Exception as e:  # noqa: BLE001 - reported
                checks[name] = "wrong error %s: %s" % (type(e).__name__, e)
        for name, bad in (("integrator not a dict", "x"), ("integrator a list", [1, 2])):
            try:
                checks[name] = "no error: %s" % module.viewport_update(session, dict(good, integrator=bad))
            except ValueError as e:
                checks[name] = "ok: %s" % e
            except Exception as e:  # noqa: BLE001 - reported
                checks[name] = "wrong error %s: %s" % (type(e).__name__, e)
        # Without one, only Fast GI and the world change, as before.
        no_integrator = dict(good)
        del no_integrator["integrator"]
        checks["no integrator"] = module.viewport_update(session, no_integrator)
        # Apart from the Fast GI method (checked after the integrator's
        # values are set) a bad integrator changed nothing: the picture is
        # the one a good update gives, a new session's.
        checks["good"] = module.viewport_update(session, good)
        after = state_frame(state, view)
        ref = fresh_frame(scene, view)
        # Through the addon: a bad value Blender cannot hold is clamped by
        # its property; one handed over in a description is a rebuild.
        files2 = shading.begin_images()
        shading.end_images(keep=True)
        bad = dict(good, integrator=dict(good["integrator"], max_bounces=-5))
        checks["addon update"] = state.update(bad, files2)
        state.stop()
        try:
            checks["stopped"] = "no error: %s" % module.viewport_update(session, good)
        except RuntimeError as e:
            checks["stopped"] = "ok: %s" % e
        res = {"checks": checks, "diff_to_fresh": float(np.abs(after - ref).mean())
               if after is not None and ref is not None else None}
        ok = before is not None and all(v.startswith("ok: ") for k, v in checks.items()
                                         if k not in ("no integrator", "good", "addon update")) and \
            checks["no integrator"] == "applied" and checks["good"] == "applied" and \
            checks["addon update"] == "rebuild" and res["diff_to_fresh"] is not None and res["diff_to_fresh"] < 1e-3
        return ok, "", res

    if case == "viewport_own_settings_bad":
        # The wrong way: the viewport's step rate and Fast GI bounces out of
        # range, not numbers or not finite, handed to the module: ValueError,
        # never a crash; a good description still starts a session.
        scene, skin, n = fur_scene(samples=2, strands=40)
        scene.bicycles.use_fast_gi = True
        view = scene_view(scene, 32, 24)
        module, desc, warnings, files = describe(scene, view)
        errors = []
        for k, v in (("volume_step_rate", 0.0), ("volume_step_rate", 1e9), ("volume_step_rate", float("nan")),
                     ("volume_step_rate", "x"), ("ao_bounces", -1), ("ao_bounces", 5000), ("ao_bounces", "x")):
            d = dict(desc)
            d[k] = v
            session, error, _ = start(module, d)
            if session is not None:
                module.viewport_stop(session)
            errors.append((k, repr(v), type(error).__name__ if error else None))
        session, error, _ = start(module, desc)
        r, frame, _ = wait(module, session) if session is not None else (None, None, 0)
        if session is not None:
            module.viewport_stop(session)
        files.cleanup()
        res = {"errors": errors, "good": error is None and frame is not None}
        ok = all(e == "ValueError" for _, _, e in errors) and res["good"]
        return ok, "", res

    return False, "unknown case", res
