# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Light Paths and Sampling presets in the Blender addon tests (test_addon.py
runs them): the presets the addon ships against Blender's Cycles' own, set
and rendered against stock Cycles in the same Blender, user presets added and
removed, and the wrong way (damaged presets, a missing file, removing a
shipped preset, a cancelled render, a memory cap far too small)."""

import os

import bpy

from bicycles import engine, ui
import test_lightpaths
import test_passes
import test_visibility

KINDS = (("integrator", "RENDER_PT_bicycles_integrator_presets", "CYCLES_PT_integrator_presets"),
         ("sampling", "RENDER_PT_bicycles_sampling_presets", "CYCLES_PT_sampling_presets"),
         ("viewport_sampling", "RENDER_PT_bicycles_viewport_sampling_presets", "CYCLES_PT_viewport_sampling_presets"))
# What Blender's Cycles' presets set that Bicycles has no setting for: Min
# Samples, Time Limit and denoising (no denoising, by design).
CYCLES_ONLY = {"adaptive_min_samples", "time_limit", "use_denoising", "denoiser", "denoising_input_passes",
               "denoising_prefilter", "preview_adaptive_min_samples", "use_preview_denoising", "preview_denoiser",
               "preview_denoising_input_passes", "preview_denoising_prefilter"}


def presets(subdir):
    """{name: path} of the .py presets in every folder Blender searches."""
    found = {}
    for d in bpy.utils.preset_paths(subdir):
        for f in sorted(os.listdir(d)):
            if f.endswith(".py"):
                found.setdefault(f[:-3], os.path.join(d, f))
    return found


def assigned(path, var):
    """{property: value} a preset file assigns to `var.<property>`."""
    values = {}
    with open(path) as f:
        for line in f:
            if line.startswith(var + ".") and "=" in line:
                k, v = line[len(var) + 1:].split("=", 1)
                values[k.strip()] = eval(v.strip())
    return values


def apply(path, menu):
    """Runs a preset as its menu does. Returns the operator's result."""
    return bpy.ops.script.execute_preset(filepath=path, menu_idname=menu)


def run(case, out, img, setup, render, skin_sphere, write_groom, add_fur, has_warning):
    groom = os.path.join(out, case + ".balb")
    exr = os.path.join(out, case + ".exr")
    res = {}

    if case == "presets_cycles":
        # Every preset the addon ships has a Blender's Cycles twin of the same
        # name, and sets what that one sets on Cycles' settings (but for
        # Cycles' Min Samples, Time Limit and denoising); each set through the
        # preset menu's operator gives Bicycles' settings Cycles' values.
        # The new settings' defaults are Cycles'.
        scene = setup()
        ok, notes = True, []
        for kind, ours_menu, theirs_menu in KINDS:
            ours, theirs = presets("bicycles/" + kind), presets("cycles/" + kind)
            same_names = sorted(ours) == sorted(theirs) and len(ours) > 0
            ok = ok and same_names
            notes.append("%s: %d presets, names as Cycles' %s" % (kind, len(ours), same_names))
            for name, path in ours.items():
                if name not in theirs:
                    continue
                a, b = assigned(path, "bicycles"), assigned(theirs[name], "cycles")
                left_out = set(b) - set(a)
                if set(a) - set(b) or left_out - CYCLES_ONLY or any(a[k] != b[k] for k in a):
                    ok = False
                    notes.append("%s %s differs from Cycles': %s / %s" % (kind, name, a, b))
                setup()
                r1, r2 = apply(path, ours_menu), apply(theirs[name], theirs_menu)
                s, c = bpy.context.scene.bicycles, bpy.context.scene.cycles
                wrong = [k for k in a if getattr(s, k) != getattr(c, k)]
                if r1 != {'FINISHED'} or r2 != {'FINISHED'} or wrong:
                    ok = False
                    notes.append("%s %s set %s, differs in %s" % (kind, name, r1, wrong))
        s, c = bpy.context.scene.bicycles, bpy.context.scene.cycles
        for k in ("ao_bounces", "volume_preview_step_rate"):
            p, q = s.bl_rna.properties[k], c.bl_rna.properties[k]
            same = (p.default, p.hard_min, p.hard_max) == (q.default, q.hard_min, q.hard_max)
            ok = ok and same
            notes.append("%s as Cycles' %s" % (k, same))
        return ok, "; ".join(notes), res

    if case == "presets_render":
        # Light Paths presets rendered: Direct Light, Fast Global
        # Illumination and Full Global Illumination through Bicycles' presets,
        # against stock Cycles with Cycles' own presets; the presets change
        # the picture.
        scene = test_passes.test_scene(setup)
        test_lightpaths.glass_slab(scene)
        test_lightpaths.enable_light_passes(scene)
        ours, theirs = presets("bicycles/integrator"), presets("cycles/integrator")
        names = ("Combined", "Diffuse Indirect", "Glossy Indirect", "Transmission Indirect")
        ok, notes, renders = True, [], {}
        for name in ("Direct_Light", "Fast_Global_Illumination", "Full_Global_Illumination"):
            apply(ours[name], "RENDER_PT_bicycles_integrator_presets")
            path = os.path.join(out, "%s_%s.exr" % (case, name.lower()))
            res, mine, _ = test_passes.exr_render(scene, path, render)
            test_lightpaths.to_cycles(scene, 64)
            apply(theirs[name], "CYCLES_PT_integrator_presets")
            scene.cycles.use_denoising = False
            ref, cyc, _ = test_passes.exr_render(scene, path.replace(".exr", "_cycles.exr"), render)
            test_lightpaths.back_to_bicycles(scene)
            if not mine or not cyc:
                ok = False
                notes.append("%s: missing image %s" % (name, res.get("error") or ref.get("error")))
                continue
            good, n = test_visibility.compare(mine, cyc, list(names))
            ok = ok and good and not res["error"]
            notes.append("%s: %s" % (name, ", ".join(n)))
            renders[name] = mine
        if len(renders) == 3:
            moved, d = test_lightpaths.changed(renders["Full_Global_Illumination"], renders["Direct_Light"],
                                               "Combined", 0.03)
            ok = ok and moved
            notes.append("Full against Direct Light changes Combined by %.0f%%" % (100 * d))
        return ok, "; ".join(notes), res

    if case == "presets_user":
        # A user preset added through the add operators (BLENDER_USER_SCRIPTS
        # points at the test's folder), listed after the shipped ones, applied
        # back after the settings changed, then removed; a shipped preset is
        # not removed, and a name taken by a shipped preset is refused.
        scene = setup()
        s = scene.bicycles
        ok, notes = True, []
        user_root = bpy.utils.user_resource('SCRIPTS')
        in_out = os.path.realpath(user_root).startswith(os.path.realpath(out))
        ok = ok and in_out
        notes.append("user scripts in the test folder: %s" % in_out)
        adds = (("integrator", bpy.ops.render.bicycles_integrator_preset_add,
                 {"max_bounces": 5, "diffuse_bounces": 2, "use_fast_gi": True, "ao_bounces": 3,
                  "ao_bounces_render": 4, "blur_glossy": 0.5}),
                ("sampling", bpy.ops.render.bicycles_sampling_preset_add,
                 {"samples": 77, "use_adaptive_sampling": False, "adaptive_threshold": 0.05}),
                ("viewport_sampling", bpy.ops.render.bicycles_viewport_sampling_preset_add,
                 {"preview_samples": 33, "use_preview_adaptive_sampling": False, "preview_adaptive_threshold": 0.2}))
        for kind, add, values in adds:
            menu = dict((k, m) for k, m, _ in KINDS)[kind]
            for k, v in values.items():
                setattr(s, k, v)
            r = add(name="My Look")
            path = presets("bicycles/" + kind).get("My_Look")
            written = path is not None and os.path.realpath(path).startswith(os.path.realpath(user_root))
            for k, v in values.items():
                setattr(s, k, s.bl_rna.properties[k].default)
            r2 = apply(path, menu) if path else None
            back = all(abs(getattr(s, k) - v) < 1e-6 if isinstance(v, float) else getattr(s, k) == v
                       for k, v in values.items())
            # The menu shows the preset applied last; removing it deletes the file.
            getattr(bpy.types, menu).bl_label = "My_Look"
            r3 = add(remove_active=True)
            gone = path is not None and not os.path.exists(path)
            # A shipped preset: kept.
            shipped = sorted(presets("bicycles/" + kind).items())[0]
            apply(shipped[1], menu)
            r4 = add(remove_active=True)
            kept = os.path.exists(shipped[1])
            # A name a shipped preset has: refused, nothing written.
            r5 = add(name=shipped[0])
            no_copy = not any(os.path.realpath(p).startswith(os.path.realpath(user_root)) and
                              os.path.basename(p) == shipped[0] + ".py"
                              for d in bpy.utils.preset_paths("bicycles/" + kind)
                              for p in [os.path.join(d, f) for f in os.listdir(d)])
            good = r == {'FINISHED'} and written and r2 == {'FINISHED'} and back and r3 == {'FINISHED'} and gone \
                and r4 == {'CANCELLED'} and kept and r5 == {'CANCELLED'} and no_copy
            ok = ok and good
            notes.append("%s: added %s, applied back %s, removed %s, shipped kept %s, shipped name refused %s"
                         % (kind, written, back, gone, kept, no_copy))
        res = render(scene, img)
        ok = ok and not res.get("error") and res.get("image") is not None
        return ok, "; ".join(notes), res

    if case == "presets_bad":
        # The wrong way: a preset that does not parse, one that sets a setting
        # Bicycles does not have (Python keeps it on the settings object,
        # nothing reads it, the preset's other settings are set), one with a
        # value of the wrong type, one with values out of range, one that
        # raises, a missing file and a file of another type. Blender reports
        # the error, nothing crashes, settings a broken preset did not reach
        # keep their values, values out of range are clamped as Blender clamps
        # any setting, and the scene still renders.
        scene = setup()
        s = scene.bicycles
        menu = "RENDER_PT_bicycles_integrator_presets"
        bad = {
            "syntax": "import bpy\nbicycles = bpy.context.scene.bicycles\nbicycles.max_bounces = (\n",
            "unknown": "import bpy\nbicycles = bpy.context.scene.bicycles\nbicycles.max_bounces = 3\n"
                       "bicycles.no_such_setting = 1\nbicycles.diffuse_bounces = 9\n",
            "wrong_type": "import bpy\nbicycles = bpy.context.scene.bicycles\nbicycles.glossy_bounces = 'many'\n",
            "out_of_range": "import bpy\nbicycles = bpy.context.scene.bicycles\nbicycles.max_bounces = -5\n"
                            "bicycles.transmission_bounces = 999999\n",
            "raises": "import bpy\nraise MemoryError('preset')\n",
        }
        ok, notes = True, []
        for name, text in bad.items():
            path = os.path.join(out, "%s_%s.py" % (case, name))
            with open(path, "w") as f:
                f.write(text)
            s.max_bounces, s.diffuse_bounces, s.glossy_bounces, s.transmission_bounces = 12, 4, 4, 12
            try:
                r = apply(path, menu)
                err = ""
            except RuntimeError as e:
                r, err = {'CANCELLED'}, str(e).splitlines()[0]
            state = (s.max_bounces, s.diffuse_bounces, s.glossy_bounces, s.transmission_bounces)
            expected = {"syntax": (12, 4, 4, 12), "unknown": (3, 9, 4, 12), "wrong_type": (12, 4, 4, 12),
                        "out_of_range": (0, 4, 4, 1024), "raises": (12, 4, 4, 12)}[name]
            good = state == expected
            ok = ok and good
            notes.append("%s: %s %s, settings %s" % (name, sorted(r), err[:60], state))
        for name, path in (("missing", os.path.join(out, "no_such_preset.py")),
                           ("not_python", os.path.join(out, case + ".txt"))):
            if name == "not_python":
                with open(path, "w") as f:
                    f.write("bicycles.max_bounces = 1\n")
            try:
                r, err = apply(path, menu), ""
            except RuntimeError as e:
                r, err = {'CANCELLED'}, str(e).splitlines()[0]
            good = s.max_bounces == 12
            ok = ok and good
            notes.append("%s: %s %s" % (name, sorted(r), err[:60]))
        res = render(scene, img)
        ok = ok and not res.get("error") and res.get("image") is not None
        return ok, "; ".join(notes), res

    if case == "presets_cancel":
        # Full Global Illumination set through its preset on fur, the render
        # cancelled: what was rendered is kept.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=100000,
                                              width=320, height=240)
        apply(presets("bicycles/integrator")["Full_Global_Illumination"], "RENDER_PT_bicycles_integrator_presets")
        scene.bicycles.use_adaptive_sampling = False
        engine.TEST_CANCEL_AFTER = 1.5
        engine.TEST_HEADLESS = False
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = res.get("cancelled") and not res["error"] and ours and "Combined" in ours and res.get("time", 99) < 10
        return ok, "cancelled after %.1f s, image kept: %s" % (res.get("time", 0.0), bool(ours)), res

    if case == "presets_memory_cap":
        # BICYCLES_MEMORY_CAP_GB far too small after the Final sampling preset
        # and Full Global Illumination on fur at a large size: a clean error,
        # never a crash.
        scene, *_ = test_visibility.fur_scene(setup, write_groom, skin_sphere, add_fur, groom, samples=4,
                                              width=1000, height=750, strands=500)
        apply(presets("bicycles/integrator")["Full_Global_Illumination"], "RENDER_PT_bicycles_integrator_presets")
        apply(presets("bicycles/sampling")["Final"], "RENDER_PT_bicycles_sampling_presets")
        res, ours, _ = test_passes.exr_render(scene, exr, render)
        ok = bool(res["error"]) and not ours
        return ok, res["error"].splitlines()[0] if res["error"] else "rendered", res

    if case == "presets_shipped":
        # The shipped presets are found where the addon is, whatever folder it
        # runs from, and only while it is registered.
        setup()
        ok, notes = True, []
        found = all(ui.shipped_preset(p) for p in presets("bicycles/integrator").values())
        ok = ok and found and len(presets("bicycles/integrator")) == 5
        notes.append("shipped presets found next to the addon: %s" % found)
        import bicycles
        bicycles.unregister()
        gone = len(presets("bicycles/integrator")) == 0
        bicycles.register()
        back = len(presets("bicycles/integrator")) == 5
        ok = ok and gone and back
        notes.append("left out while unregistered %s, back when registered again %s" % (gone, back))
        return ok, "; ".join(notes), res

    return False, "unknown case", res
