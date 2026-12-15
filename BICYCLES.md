# Bicycles

Fork of Cycles 5.2.0 for dense fur on CPU render farms.

## Changes from Cycles 5.2.0

- Memory governor (`src/util/memory_governor.*`): budget from the cgroup limit, `MemAvailable` and an optional user cap.
- File-backed spill (`src/util/spill_alloc.*`): large host buffers that do not fit the budget are mapped from an unlinked file on a scratch disk.
- Embree builds are checked against the budget. When a build is refused, large buffers that sit idle in RAM during BVH builds (geometry attributes, fur data) are moved to the scratch disk at the same address and the build runs again. If nothing more can move, the render stops with an error and a memory report instead of an OOM kill.
- Large host allocations (`BICYCLES_SPILL_MIN_MB` and up) are their own memory mappings, so they can move to disk without their owners noticing.
- Spill refuses scratch directories on tmpfs or ramfs, since files there stay in RAM.
- Hair and point cloud keys are packed straight into the device table, with no temporary copy of every key at every motion step.
- `FurProcedural` (`src/scene/fur.*`): render-time binding of a rest groom to a skin mesh, deformed at every skin motion step into chunked Hair nodes.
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

Options: `--width`, `--height`, `--chunk` (strands per Hair node), `--no-skin 1` (fur without a skin object), `--cancel-after SECONDS` (cancel the render from another thread).
Exit codes: 0 rendered, 1 bad arguments or no CPU device, 2 stopped with an error, 3 cancelled.

`bicycles_spilltest [SCRATCH_DIR]` checks movable allocations and moving them to disk, including a missing scratch directory, spill disabled, a RAM scratch directory and a full disk. Exit code 0 when every check passes.

## Groom reader

`FurProcedural` reads files through a loader registered with `fur_register_groom_loader`. The USD loader is not written yet: it needs the USD schema of the binding.

## Known limits

- Only buffers from Cycles' own allocator move to disk on a failed BVH build. Device buffers (image textures, render buffers) and buffers shared from a host application stay in RAM.
- Moving a buffer assumes nothing writes it during the BVH builds. That holds inside one render session; two sessions in one process could break it, so keep one render session per process on the farm.
- Embree's own BVH memory cannot spill. When it does not fit even after every movable buffer has moved, the render stops with an error and a memory report.
- The degradation ladder (fewer motion keys, linear curves, strand LOD) is not implemented yet.
