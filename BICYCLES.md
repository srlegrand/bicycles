# Bicycles

Fork of Cycles 5.2.0 for dense fur on CPU render farms.

## Changes from Cycles 5.2.0

- Memory governor (`src/util/memory_governor.*`): budget from the cgroup limit, `MemAvailable` and an optional user cap.
- File-backed spill (`src/util/spill_alloc.*`): large host buffers that do not fit the budget are mapped from an unlinked file on a scratch disk.
- Embree builds are checked against the budget. When a build is refused, large buffers that sit idle in RAM during BVH builds (geometry attributes, fur data) are moved to the scratch disk at the same address and the build runs again. If nothing more can move, the render stops with an error and a memory report instead of an OOM kill.
- Large host allocations (`BICYCLES_SPILL_MIN_MB` and up) are their own memory mappings, so they can move to disk without their owners noticing.
- Spill refuses scratch directories on tmpfs or ramfs, since files there stay in RAM.
- Hair and point cloud keys are packed straight into the device table, with no temporary copy of every key at every motion step.
- `FurProcedural` (`src/scene/fur.*`): render-time binding of a rest groom to a skin mesh, deformed at every skin motion step into chunked Hair nodes. A missing skin mesh or a groom without strands logs a warning and renders without fur, as stock Cycles does with missing data; a groom that cannot be read or does not validate (fewer than 2 control points in a strand, mismatched arrays) stops the render with an error.
- `CYCLES_NAMESPACE` CMake option, so Bicycles can link into a process that also holds stock Cycles.
- GPU devices and Open Image Denoise are off by default.

## Memory settings

Environment variables, read once per process:

| Variable | Meaning | Default |
| --- | --- | --- |
| `BICYCLES_MEMORY_CAP_GB` | Hard RAM cap for the process | none |
| `BICYCLES_MEMORY_HEADROOM_GB` | RAM always left free | 2 |
| `BICYCLES_SCRATCH` | Spill directory, empty disables spill | `$TMPDIR` or `/var/tmp` |
| `BICYCLES_SPILL_MIN_MB` | Smallest allocation that may spill or move to disk | 64 |

An empty `BICYCLES_SCRATCH` also turns off moving buffers to disk on a failed BVH build.

## Local build and test

`./build.sh` builds in an Ubuntu 24.04 container (podman or docker) into `build/linux`. `./build.sh --deps` first installs podman. `./build.sh --test` also renders the fur tests into `build/linux/out`. The container builds OpenColorIO 2.5.0 from source, the version Blender 5.2.0 uses. These builds are tuned to the local CPU: local testing only.

`bicycles_furtest` renders a deforming furred sphere through `FurProcedural`:

```
build/linux/bin/bicycles_furtest --strands 200000 --cvs 8 --samples 16 --motion 1 --output fur.png
```

Options: `--width`, `--height`, `--chunk` (strands per Hair node), `--no-skin 1` (fur without a skin object), `--cancel-after SECONDS` (cancel the render from another thread). `--strands 0` is an empty groom.
Numbers must be whole and in range (`--strands 1e6`, `--strands -5` or a missing value exit with code 1). A groom bigger than the memory budget stops before it is built.
Exit codes: 0 rendered, 1 bad arguments or no CPU device, 2 stopped with an error, 3 cancelled.

`tools/bicycles/furtest_test.sh BIN_DIR OUT_DIR` runs `bicycles_furtest` the right way and the wrong way: bad arguments, empty groom, no skin, 0, 1 and 2 control points per strand, a groom too big for memory, a tiny memory cap, a missing scratch directory and a cancel. `./build.sh --test` runs it in the build container; results land in `build/linux/out/furtest`.

`bicycles_spilltest [SCRATCH_DIR]` checks movable allocations and moving them to disk, including a missing scratch directory, spill disabled, a RAM scratch directory and a full disk. Exit code 0 when every check passes.

## ALab test (test only)

`bicycles_alabtest` renders one frame of the Netflix Animation Studios ALab stoat (ASWF Asset License, research and benchmarking allowed; images must carry the notice "Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.") with its fur going through `FurProcedural`. The ALab data is not in the repo.

`tools/bicycles/alab_export.py` (needs `usd-core`, `numpy`, `scipy`, `opencv-python` and `oiiotool`) reads one frame from these ALab files and writes a `.balb` file for it:

- Fur: `alab-procedurals.v2.2.0.zip`, members `baked_procedurals/clip.usd`, `clip.manifest.usd`, `clip.topology.usd`, the `payload/stoat_body_main.NNNN.usd` holding the frame (10 frames each, 3.4 GB), and `stoat.usd` (short body, head and tail fur).
- Skin and props: `alab-techvars.v2.2.0.zip`, the stoat `geocache/animbase/stoat/render_high` cache, the `cameracache/animbase/camera01` camera, and `geo/modelling/stoat_body01/render_high` for the skin UVs.
- Fur colour: `alab-textures.v2.2.0.zip` (76 GB, only the 18 `stoat_body01_surfaceColor` tiles are needed, 155 MB).

The zips serve byte ranges, so single members can be pulled without the whole download.

The exporter converts the USD cubic B-splines to points a Catmull-Rom curve passes through (each segment at t = 0 and 0.5, plus the end), and binds each strand root to its closest point on the skin at that frame. That binding is test-only, not the production binding schema. Each strand's colour is the skin texture at its bound root.

With `--bind-frame B`, the fur, the skin and the binding come from frame B (the rest pose) and the meshes and camera from `--frame`. The file (version 2) then also holds the skin at frame B and the baked fur at `--frame` as the reference. Both frames must sit in the downloaded payload file (`stoat_body_main.1024.usd` holds 1024 to 1033).

```
python3 -I tools/bicycles/alab_export.py --frame 1024 \
  --fur baked_procedurals/clip.usd baked_procedurals/stoat.usd \
  --geo .../mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda \
  --camera .../mk020_0281_cameracache_animbase_camera01_base_cache.usd \
  --uvs .../geo_modelling_stoat_body01_render_high_mesh.usd \
  --texture ".../stoat_body01_surfaceColor.<UDIM>.exr" --output stoat_1024.balb
build/linux/bin/bicycles_alabtest --input stoat_1024.balb --output stoat_1024.png --samples 32 --width 1920
```

Options: `--samples`, `--width` (height from the camera aperture), `--chunk`, `--strand-step N` (every Nth strand), `--aim-skin ZOOM` (keep the shot camera's position, aim at the skin, focal length times ZOOM), `--no-skin 1`, `--no-fur 1`, `--cancel-after SECONDS`, and for version 2 files:

- `--compare 1` (needs the skin): after the render, read the deformed fur back from the Hair chunks (`FurProcedural::read_back_points`) and print how far each point sits from the reference (median, p90, p99, max; all points, roots, tips), next to how far the baked fur moved between the two frames.
- `--max-error DISTANCE`: as `--compare 1`, and exit with code 4 when any point is further than DISTANCE.
- `--render-reference 1`: render the baked fur of the render frame through the same path instead (no deformation), for side-by-side images.

Exit codes as `bicycles_furtest`, plus 4 for a comparison over `--max-error`. Version 1 files still read.

```
python3 -I tools/bicycles/alab_export.py --frame 1030 --bind-frame 1024 ... --output stoat_1030_from_1024.balb
build/linux/bin/bicycles_alabtest --input stoat_1030_from_1024.balb --compare 1 --output bound.png
build/linux/bin/bicycles_alabtest --input stoat_1030_from_1024.balb --render-reference 1 --output baked.png
```

Frame 1030 bound at 1024, all 3,936,441 strands (16/12/2026, 2-core box): the baked fur moved 3.37 cm (median, max 26.2 cm) between the frames; FurProcedural's fur sits 0.0023 cm from the baked fur at the median, 0.45 cm at p99 and 8.6 cm at worst. The far points are in the tail tuft, which the baked fur moves with its own secondary motion and FurProcedural carries rigidly on the root frame. Meshes render as their subdivision cages, with flat colours; the lab set is not loaded.

`./build.sh --test` also runs `tools/bicycles/alab_test.sh`, which runs `bicycles_alabtest` on synthetic files from `tools/bicycles/alab_synth.py` (Python standard library only), the right way and the wrong way: missing, empty, truncated and corrupt files, empty groom and no skin (both render without fur, with the warning checked in the log), 0 and 1 point strands, a binding outside the skin, cancel, a tiny memory cap and a missing scratch directory. Version 2 cases move the skin and the reference rigidly between the frames, so the deformed fur must match the reference within 1e-4; they also cover a shifted reference (exit 4), a rest skin of the wrong size, a truncated version 2 file, `--compare` on a file without reference, without fur or without skin, a cancelled compare and a tiny cap. The files come from the host's python3 and the binary runs in the build container, since binaries built by `build.sh` need the container's libraries (run on the host they exit with code 127). Results land in `build/linux/out/alabtest`.

`FurGroom::strand_color`, when set, is written to every fur chunk as the curve attribute `strand_color` (`color` would be read as the standard volume colour attribute).

## Groom reader

`FurProcedural` reads files through a loader registered with `fur_register_groom_loader`. The USD loader is not written yet: it needs the USD schema of the binding.

## Known limits

- Only buffers from Cycles' own allocator move to disk on a failed BVH build. Device buffers (image textures, render buffers) and buffers shared from a host application stay in RAM.
- Moving a buffer assumes nothing writes it during the BVH builds. That holds inside one render session; two sessions in one process could break it, so keep one render session per process on the farm.
- Embree's own BVH memory cannot spill. When it does not fit even after every movable buffer has moved, the render stops with an error and a memory report.
- The degradation ladder (fewer motion keys, linear curves, strand LOD) is not implemented yet.
