# Bicycles

Fork of Cycles 5.2.0 for dense fur on CPU render farms.

## Try it

From this repository, on Ubuntu 26.04 or Rocky Linux 9 (podman or docker for the build):

| Command | What it does |
| --- | --- |
| `./build.sh --blender --test` | Builds Bicycles and the Blender addon's module, downloads stock Blender 5.2.0 into `build/` if it is not found, runs the fur tests and the Blender addon tests, renders the ALab stoat's fur standalone and through Blender, and opens each image as it is written. |
| `./build.sh --gaffer --test` | Also downloads Gaffer 1.7.7.0, builds GafferBicycles and renders the ALab fur through Gaffer with motion blur. |
| `./blender.sh` | Opens stock Blender 5.2.0 with the Bicycles addon from `blender/` and the ALab stoat fur scene (frame 1030, fur bound at 1024, motion blur), ready to render (F12). `--render OUT.png` renders without the UI, `--render OUT.exr --passes` writes a multilayer EXR with the render passes and Bicycles' metadata, `--test` runs the Blender addon tests. |
| `./gaffer.sh` | Opens Gaffer 1.7.7.0 with GafferBicycles and the ALab fur script, ready to render (`--start` starts the interactive render, `--render` renders in batch, `--test` runs the GafferBicycles tests). |
| `tools/bicycles/alab_prepare.sh` | Downloads the ALab members the tests use (about 8 GB, into `~/Software/alab` or `ALAB_DIR`) and exports the fur. |

Each launcher prints what is missing (Blender, Gaffer, the built module or extension, the ALab data) and how to get it.

## Changes from Cycles 5.2.0

- Memory governor (`src/util/memory_governor.*`): budget from the cgroup limit, `MemAvailable` and an optional user cap.
- File-backed spill (`src/util/spill_alloc.*`): large host buffers that do not fit the budget are mapped from an unlinked file on a scratch disk.
- Embree builds are checked against the budget. When a build is refused, large buffers that sit idle in RAM during BVH builds (geometry attributes, fur data) are moved to the scratch disk at the same address and the build runs again. If nothing more can move, the render stops with an error and a memory report instead of an OOM kill.
- Large host allocations (`BICYCLES_SPILL_MIN_MB` and up) are their own memory mappings, so they can move to disk without their owners noticing.
- Spill refuses scratch directories on tmpfs or ramfs, since files there stay in RAM.
- Hair and point cloud keys are packed straight into the device table, with no temporary copy of every key at every motion step.
- `FurProcedural` (`src/scene/fur.*`): render-time binding of a rest groom to a skin mesh, deformed at every skin motion step into chunked Hair nodes. The skin may be a polygon mesh or a subdivision mesh: a subdivision skin binds to its cage, whose faces fan from their first corner into the same triangles Cortex's triangulation makes of the polygon mesh, so one groom binds the same way to both and the fur is made before Cycles subdivides the skin. Each strand keeps its offset from the cage in its root frame, so it follows the subdivided surface as the cage deforms. A skin whose topology changes in an interactive render has its groom read and bound again; a skin without faces, or a subdivision cage with a corner outside its vertices, renders without fur and warns. A missing skin mesh or a groom without strands logs a warning and renders without fur, as stock Cycles does with missing data; a groom that cannot be read or does not validate (fewer than 2 control points in a strand, mismatched arrays) stops the render with an error.
- `CYCLES_NAMESPACE` CMake option, so Bicycles can link into a process that also holds stock Cycles.
- The memory governor leaves the page cache out of the cgroup's other memory (recently read scene files, textures and this process's own spill files), since the kernel drops it under pressure. Before, reading a 3.4 GB USD file could shrink the budget by 3.4 GB.
- A subdivision mesh with a face corner outside its cage vertices renders without faces and warns, instead of crashing in OpenSubdiv or reading out of bounds.
- An object attribute without a name is ignored. Before, in the OSL shading system it was given attribute id 0, which ended the object's attribute map early: the kernel then read curve keys at an invalid offset and crashed (the ALab stoat's whiskers through Gaffer, 18/12/2026).
- Every Embree block is checked against the budget, small ones too. Before, blocks under 16 MB were never checked, so a BVH of many small blocks could grow past a cap.
- GPU devices and Open Image Denoise are off by default.
- Every Embree allocation is checked against the memory budget, small blocks too (only blocks of 16 MB and up were, so a build of many small blocks could run past `BICYCLES_MEMORY_CAP_GB`).
- `FurProcedural` has a `pass_id` (Object Index pass) of its own; -1, the default, takes the skin's.
- The memory governor keeps the most bytes held on the scratch disk at once (`spilled_peak`), for render metadata.
- Blender addon (`blender/`), see below.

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

`./build.sh` builds in an Ubuntu 24.04 container (podman or docker) into `build/linux`. `./build.sh --deps` first installs podman; `./build.sh --blender` downloads stock Blender 5.2.0 into `build/` when it is not found. `./build.sh --test` also renders the fur tests into `build/linux/out`, runs the Blender addon tests when Blender 5.2.0 is found, and, when `ALAB_DIR` (default `~/Software/alab`) holds the ALab exports, renders the ALab stoat with `bicycles_alabtest` into `build/linux/out/alab`, through Blender into the same folder and, after `--gaffer`, through Gaffer into `build/gaffer-out`, opening each image with `xdg-open` as soon as it is written. The container builds OpenColorIO 2.5.0, Imath 3.2.2, OpenEXR 3.4.10 and OpenImageIO 3.1.13.1 from source (`tools/bicycles/build_blender_libs.sh`), the versions and library names stock Blender 5.2.0 ships, and takes the headers of Python 3.13.13, the Python Blender 5.2.0 runs. These builds are tuned to the local CPU: local testing only. The first build after this change rebuilds the container image (`bicycles-dev:ubuntu24.04-blender5.2.0-libs`), which takes a while.

`bicycles_furtest` renders a deforming furred sphere through `FurProcedural`:

```
build/linux/bin/bicycles_furtest --strands 200000 --cvs 8 --samples 16 --motion 1 --output fur.png
```

Options: `--width`, `--height`, `--chunk` (strands per Hair node), `--no-skin 1` (fur without a skin object), `--subdiv 1` (the skin as a Catmull-Clark subdivision mesh, linear in builds without OpenSubdiv such as `build/linux`; `--subdiv 2` breaks one cage corner, for the never-crash test), `--cancel-after SECONDS` (cancel the render from another thread). `--strands 0` is an empty groom.
Numbers must be whole and in range (`--strands 1e6`, `--strands -5` or a missing value exit with code 1). A groom bigger than the memory budget stops before it is built.
Exit codes: 0 rendered, 1 bad arguments or no CPU device, 2 stopped with an error, 3 cancelled.

`tools/bicycles/furtest_test.sh BIN_DIR OUT_DIR` runs `bicycles_furtest` the right way and the wrong way: bad arguments, empty groom, no skin, a subdivision skin (also cancelled, under a tiny cap, and with a broken cage), 0, 1 and 2 control points per strand, a groom too big for memory, a tiny memory cap, a missing scratch directory and a cancel. `./build.sh --test` runs it in the build container; results land in `build/linux/out/furtest`.

`bicycles_spilltest [SCRATCH_DIR]` checks movable allocations and moving them to disk, including a missing scratch directory, spill disabled, a RAM scratch directory and a full disk. Exit code 0 when every check passes.

## ALab test (test only)

`bicycles_alabtest` renders one frame of the Netflix Animation Studios ALab stoat (ASWF Asset License, research and benchmarking allowed; images must carry the notice "Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.") with its fur going through `FurProcedural`. The ALab data is not in the repo.

`tools/bicycles/alab_export.py` (needs `usd-core`, `numpy`, `scipy`, `opencv-python` and `oiiotool`) reads one frame from these ALab files and writes a `.balb` file for it:

- Fur: `alab-procedurals.v2.2.0.zip`, members `baked_procedurals/clip.usd`, `clip.manifest.usd`, `clip.topology.usd`, the `payload/stoat_body_main.NNNN.usd` holding the frame (10 frames each, 3.4 GB), and `stoat.usd` (short body, head and tail fur).
- Skin and props: `alab-techvars.v2.2.0.zip`, the stoat `geocache/animbase/stoat/render_high` cache, the `cameracache/animbase/camera01` camera, and `geo/modelling/stoat_body01/render_high` for the skin UVs.
- Fur colour: `alab-textures.v2.2.0.zip` (76 GB, only the 18 `stoat_body01_surfaceColor` tiles are needed, 155 MB).

The zips serve byte ranges, so single members can be pulled without the whole download: `tools/bicycles/alab_zip.py list URL [TEXT]` and `get URL DIR MEMBER...` (standard library only) do that, and `tools/bicycles/alab_prepare.sh [ALAB_DIR]` fetches everything below and runs the export.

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

Options: `--samples`, `--width` (height from the camera aperture), `--chunk`, `--strand-step N` (every Nth strand), `--aim-skin ZOOM` (keep the shot camera's position, aim at the skin, focal length times ZOOM), `--no-skin 1`, `--no-fur 1`, `--subdiv 1` (the skin as a Catmull-Clark subdivision mesh, linear without OpenSubdiv), `--cancel-after SECONDS`, and for version 2 files:

- `--compare 1` (needs the skin): after the render, read the deformed fur back from the Hair chunks (`FurProcedural::read_back_points`) and print how far each point sits from the reference (median, p90, p99, max; all points, roots, tips), next to how far the baked fur moved between the two frames.
- `--max-error DISTANCE`: as `--compare 1`, and exit with code 4 when any point is further than DISTANCE.
- `--render-reference 1`: render the baked fur of the render frame through the same path instead (no deformation), for side-by-side images.

Exit codes as `bicycles_furtest`, plus 4 for a comparison over `--max-error`. Version 1 files still read.

```
python3 -I tools/bicycles/alab_export.py --frame 1030 --bind-frame 1024 ... --output stoat_1030_from_1024.balb
build/linux/bin/bicycles_alabtest --input stoat_1030_from_1024.balb --compare 1 --output bound.png
build/linux/bin/bicycles_alabtest --input stoat_1030_from_1024.balb --render-reference 1 --output baked.png
```

Frame 1030 bound at 1024, all 3,936,441 strands (16/12/2026, 2-core box): the baked fur moved 3.37 cm (median, max 26.2 cm) between the frames; FurProcedural's fur sits 0.0023 cm from the baked fur at the median, 0.45 cm at p99 and 8.6 cm at worst. The far points are in the tail tuft, which the baked fur moves with its own secondary motion and FurProcedural carries rigidly on the root frame. With the skin as a Catmull-Clark subdivision mesh (`--subdiv 1`, OpenSubdiv build, 18/12/2026) the numbers are the same to the last digit: the fur binds to the cage either way. Meshes render as their subdivision cages, with flat colours; the lab set is not loaded.

`./build.sh --test` also runs `tools/bicycles/alab_test.sh`, which runs `bicycles_alabtest` on synthetic files from `tools/bicycles/alab_synth.py` (Python standard library only), the right way and the wrong way: missing, empty, truncated and corrupt files, empty groom and no skin (both render without fur, with the warning checked in the log), 0 and 1 point strands, a binding outside the skin, cancel, a tiny memory cap and a missing scratch directory. Version 2 cases move the skin and the reference rigidly between the frames, so the deformed fur must match the reference within 1e-4; they also run with the skin as a subdivision mesh (same 1e-4 match), and cover a shifted reference (exit 4), a rest skin of the wrong size, a truncated version 2 file, `--compare` on a file without reference, without fur or without skin, a cancelled compare and a tiny cap. The files come from the host's python3 and the binary runs in the build container, since binaries built by `build.sh` need the container's libraries (run on the host they exit with code 127). Results land in `build/linux/out/alabtest`.

`FurGroom::strand_color`, when set, is written to every fur chunk as the curve attribute `strand_color` (`color` would be read as the standard volume colour attribute).

## GafferBicycles (Gaffer 1.7.7.0)

GafferBicycles is Gaffer 1.7.7.0's Cycles renderer (`src/GafferCycles/IECoreCyclesPreview`) ported to the Cycles 5.2 API and built against Bicycles, as a Gaffer extension for the stock Gaffer 1.7.7.0 release. It registers the renderer `Bicycles` next to Gaffer's own `Cycles` (Cycles 5.1 in that release) and reads the same `cycles:` options, attributes and shaders, so the stock Cycles nodes drive it. Its source is on branch `bicycles-1.7.7.0` of [srlegrand/gaffer-bicycles](https://github.com/srlegrand/gaffer-bicycles/tree/bicycles-1.7.7.0) (`src/GafferBicycles`, `python/GafferBicycles`, `python/GafferBicyclesTest`, `startup/GafferScene/bicyclesRenderer.py`). The Gaffer version and its checksum live in `tools/bicycles/gaffer.env`.

`./build.sh --gaffer` downloads the Gaffer release into `build/gaffer` (`tools/bicycles/gaffer_fetch.sh`, which also makes its CMake files usable where it is unpacked), builds Bicycles against Gaffer's own OpenImageIO 3.0.6, OpenColorIO 2.4.2, Embree 4.4, oneTBB 2021.13, OpenSubdiv 3.6.1, OSL 1.14.8 and OpenVDB 12.1.1 (with its NanoVDB) in namespace `bcl` with position independent code into `build/gaffer-bicycles`, and builds the extension from `../gaffer-bicycles` (or `GAFFER_BICYCLES_SOURCE`) into `build/gafferBicycles`. Every symbol in the extension is hidden, so Gaffer's own Cycles loads in the same process.

Differences from Gaffer's Cycles renderer:
- Curves with a B-spline, Bezier or other cubic basis are resampled to Catmull-Rom (every segment at t = 0 and 0.5, plus the end), since Cycles only renders Catmull-Rom and linear curves. Before, Gaffer rendered every basis as Catmull-Rom, with the wrong shape. Linear curves render as thick linear curves.
- Lights become a node of their own type (Cycles 5.2 has one node type per light), replaced when a light changes type.
- Output denoising is refused with a warning: the output image is never denoised.
- A custom attribute (`user:` or `render:`) of a type Cycles cannot hold, such as ALab's `render:displayOpacity` (a FloatVectorData), is left out with a warning, as Gaffer's code means to. With OpenImageIO 3 Gaffer's own check never fired, and the attribute reached Cycles without a name.
- Subdivision meshes are Catmull-Clark through Gaffer's OpenSubdiv 3.6.1.
- OSL shaders and VDB volumes work as in Gaffer's Cycles. Gaffer's oslc compiles Bicycles' own OSL shaders at build time into the extension's `shader` folder; Gaffer's OSL shaders (`osl:surface`, `osl:shader`, and the shader nodes under OSL) load from `OSL_SHADER_PATHS`. The shading system is OSL unless CyclesOptions sets SVM, Gaffer's default; before this build had OSL, Bicycles always rendered with SVM. VDB grids from `IECoreVDB` objects (Gaffer's VDB nodes, USD volumes through SceneReader) render through NanoVDB; a grid of a type Cycles cannot render (point data, say) is left out with a warning. No path guiding in this build.
- Bicycles' warnings and errors (missing skin, memory) go to Gaffer's messages.

Fur: an `ExternalProcedural` with the file name `bicycles:fur` makes a FurProcedural. Its parameters: `groom` (groom file), `skin` (scene location of the skin mesh), and optional `primPath`, `strandsPerChunk`, `radiusScale`. The fur takes the skin object's transform and motion, and the shader assigned to the procedural's location. Bicycles reads the groom once at render time and deforms it with the skin at every motion step: Gaffer never loads the fur, and motion blur does not load a second fur cache. A skin location that is not in the render, or not a mesh, renders without fur and warns; a groom that cannot be read stops the render with an error. The fur is made again when the skin changes in an interactive render. The skin may be a polygon or a subdivision mesh (MeshType `catmullClark`, or a USD mesh with its subdivision scheme): the fur binds to its cage, so the same groom renders the same on both. A skin whose topology no longer fits the groom stops the render with an error; as with any error that stops a Cycles render, an interactive render stays stopped until it is started again.

`.bfur` grooms come from `tools/bicycles/alab_export.py --groom-output` and are test-only, read only when `BICYCLES_TEST_GROOMS=1` (`gaffer.sh` sets it).

Tests, run with `./gaffer.sh --test` (`gaffer test GafferBicyclesTest`):
- `RendererTest`: Gaffer 1.7.7.0's own tests of its Cycles renderer, run against Bicycles, its subdivision tests through OpenSubdiv. All 70 pass, the OSL and VDB tests among them.
- `InteractiveBicyclesRenderTest`: Gaffer's interactive render tests for Cycles, run against Bicycles.
- `OSLAndVDBTest` (15 cases): an OSL shader on fur gives the same fur pixels as the same colour through a Cycles shader, also with motion blur, and a Cycles shader on fur gives the same pixels in the OSL and SVM shading systems; a VDB volume renders next to fur in both shading systems; and the wrong way: a custom attribute of a type Cycles cannot hold on meshes and on B-spline curves with deformation and transform blur (warning, renders in both shading systems), an OSL shader in the SVM shading system (left out with a warning, as stock Cycles), a missing OSL shader, empty, garbage and truncated `.oso` files (each left out with an error message, the render goes on), a VDB without grids, a VDB holding only an unsupported grid (warning, renders without it), empty and garbage VDB files (Cortex refuses them before the renderer sees them), an OSL render with fur and smoke cancelled while it starts, and a 0.02 GB memory cap with OSL, fur and smoke, with and without a scratch directory (clean error, exit code 2, never killed).
- `FurTest` (21 cases): fur the right way and the wrong way: deformation blur follows the skin; a subdivision skin gives the same fur pixels as the polygon skin, with and without deformation blur, and in an interactive render after Cycles has subdivided it, when the skin switches between polygons and subdivision, and when its topology changes (clean error); a subdivision skin without faces; missing, wrong and non-mesh skin; empty groom; missing groom parameter and file; truncated, corrupt, wrong version and oversized grooms; 0, 1 and 2 control points per strand; a binding outside the skin; a rest skin of the wrong size; interactive edits that remove and add fur and skin; cancelling a render; a tiny memory cap with and without a scratch directory (clean error, exit code 2, never killed).

`./gaffer.sh` writes the ALab script with `tools/bicycles/gaffer_alab.py`: the stoat's skin, props and camera from the ALab USD files through SceneReader, the fur as `bicycles:fur`, lighting as `bicycles_alabtest`, deformation and transform blur over a 0.5 frame shutter, a Render node (batch) and an InteractiveRender with a Catalogue. The skin renders subdivided (Catmull-Clark, Gaffer's default max level 1), the props as their polygon cages. `WIDTH`, `SAMPLES` and `FRAME` change the render; `SKIN_POLYGONS=1` renders the skin as its polygon cage; `SHADING_SYSTEM=SVM` (or `OSL`) sets the shading system, else Gaffer's default, OSL, applies.

## Blender addon

`blender/bicycles` is an addon for stock Blender 5.2.0 (Blender is never forked or changed). It adds the render engine Bicycles (`BICYCLES`) and Fur objects: an Empty with Object Properties > Bicycles Fur on, a groom file and a skin mesh (Add > Bicycles Fur adds one bound to the active mesh). All fur work happens in `FurProcedural`, the same as from Gaffer.

- The addon reads the scene at every motion step (Output > Motion Blur and its shutter, and Bicycles > Motion Steps, 3 by default): camera, world, sun, point, spot and area lights, and every mesh-like object with its material slots. Object motion and deformation blur both work.
- Materials and the world are their shader node trees, turned into Cycles shader graphs as Blender's own Cycles turns them (`blender/bicycles/shading.py`, `build_graph` in the module): every shader node of Blender 5.2.0 that Cycles renders except the curve nodes (RGB, Vector and Float Curves) and Script, with their settings; node groups (nested), reroutes and muted nodes; Surface, Volume and Displacement (bump by default, as the material's Displacement setting). Meshes hand over their UV maps (the active render one as the default UV), colour attributes and generated coordinates; Cycles computes UV tangents for normal maps itself. Image Texture and Environment Texture read image files, UDIM tiles included, in the image's colour space. A world with a node tree is importance sampled, as Cycles does by default. A material without nodes renders with its viewport colour, roughness and metallic. The Material and World panels show for Bicycles as for EEVEE, and the Shader Editor works as with Cycles.
- As stock Cycles: a missing or unreadable image file renders as a missing image (magenta) and warns. Differences from stock Cycles, each with a warning: packed and generated images render as missing images (Bicycles reads image files only); curve and Script nodes, Mix nodes on rotations, and Attribute nodes reading object, instancer or view layer attributes are left out, their links dropped so the inputs keep their values; a Texture Coordinate node's Object is not used. A node tree never stops a render.
- A Fur object can take a material (Bicycles Fur > Material): its node tree shades the fur, reading the groom's per-strand colour through an Attribute node named `strand_color`, and Hair Info, Principled Hair BSDF and the rest as on any curves. Without a material the fur takes Colour and Roughness, times the strand colour.
- The render shows in Blender's image editor while it runs, as with Cycles: Bicycles hands over a partial result at each Cycles display update (every second or two in the UI; every 30 s in `blender -b`, as Cycles). Esc stops the render and keeps what was rendered.
- Render Region (Output > Format, with or without Crop to Render Region) renders only that part of the image, rounded to pixels as Blender does; the pixels are the same as in a render of the whole image. A region without pixels is refused with a message.
- Tiles as in Cycles: Render > Memory > Use Tiling (on) and Tile Size (2048). An image of more pixels than one tile renders tile by tile, the finished tiles kept in an EXR file in Blender's temporary directory and read back at the end; the file is deleted afterwards, also after a cancel or an error. A temporary directory that cannot be written stops the render with an error. Before, an image over 2048 x 2048 pixels gave a Python error and a blank image, and left a tile file in Blender's working directory.
- Noise Threshold (adaptive sampling, on with 0.01 by default, as Cycles) is in the Bicycles panel.
- Render passes as Blender's Cycles gives them, chosen in View Layer > Passes: Depth, Mist (World > Mist Pass), Position, Normal, Vector, UV, Object Index and Material Index (each object's, Fur object's and material's Pass Index), Diffuse, Glossy and Transmission Direct, Indirect and Color, Volume Direct and Indirect, Emission, Environment and Ambient Occlusion (World > Light Settings distance). They go to the compositor's Render Layers node and, with Output > File Format OpenEXR MultiLayer, into one EXR. As in Cycles, Vector without motion blur reads the scene at the frames before and after; with motion blur on it stays empty and warns. Not rendered yet, with a warning naming them: Shadow, Cryptomatte, shader AOVs and light groups. Passes work with tiles, render regions and cancels like Combined, and leave Combined unchanged.
- Metadata in every saved image (EXR headers, PNG text), as Blender's Cycles writes `cycles.<view layer>.*`: `bicycles.version`, and per view layer `bicycles.<view layer>.samples`, `total_time`, `render_time`, `memory_peak`, `memory_budget`, `spilled_peak` (most data on the scratch disk at once), `degradation` (`none`, or `spill` when data went to the scratch disk; the other rungs of the ladder, plan item 2, are not written yet) and `fur.<Fur object>.strands` and `.dropped`.
- The compiled module `blender/bicycles/lib/_bicycles.cpython-313-x86_64-linux-gnu.so` is built by `build.sh` (CMake `-DWITH_BICYCLES_BLENDER_ADDON=ON -DBICYCLES_PYTHON_INCLUDE_DIRS=...`). It links Cycles statically, keeps those symbols private, and at run time uses the TBB, Embree, OpenColorIO, OpenImageIO, OpenEXR and Imath that Blender 5.2.0 ships. Built in the Ubuntu 24.04 container it needs the C++ library of GCC 13 or newer on the host: fine on Ubuntu 24.04 and 26.04, not on Rocky 9 (item 9 of the plan).
- To use it in your own Blender 5.2.0: Preferences > Add-ons > Install from Disk is not needed; point Preferences > File Paths > Script Directories at a folder holding a link `addons/bicycles` to `blender/bicycles`, or run `blender --python-expr "import sys; sys.path.insert(0, '$PWD/blender'); import bicycles; bicycles.register()"`.
- Grooms: test grooms written by `tools/bicycles/alab_export.py` (`.balb`) are bound to the skin at render time with the test-only closest-point binding: the file's skin at its bind frame must be the skin object's mesh at that frame (same vertices, same order, any transform); the addon reads the skin at the bind frame itself. A skin that does not match stops the render with an error. USD grooms wait for the binding schema (question 1).
- As stock Cycles: a Fur object without a skin, with its skin left out of the render, or with an empty groom renders without fur and logs a warning (shown in Blender's status bar and the console). An unreadable, truncated or invalid groom (a strand with fewer than 2 points) stops the render with an error; Blender keeps running.
- The memory settings above apply to the Blender process.

`./blender.sh` sets up the ALab stoat at frame 1030 with its fur bound at 1024 (the same test as `bicycles_alabtest` and `./gaffer.sh`): the stoat geocache (skin and props) and the shot camera through Blender's own USD importer (units kept in centimetres), meshes in mid grey, a soft sky and a key sun as `bicycles_alabtest`, the Fur object on `body_M_geo` with a fur material (the groom's `strand_color` into a Principled BSDF of roughness 1, as `bicycles_alabtest` and the Gaffer script shade it; `--fur-shader hair` uses a Principled Hair BSDF, Chiang model, direct colouring, instead) reading `$ALAB_DIR/stoat_1030_from_1024.balb` (from `tools/bicycles/alab_prepare.sh`; the addon reads the skin at frame 1024 itself and binds there), a camera at the shot camera's position aimed at the stoat with twice its focal length, motion blur with a 0.5 frame shutter, and the ALab notice burnt into every render through Blender's stamp note. Options: `--render OUT.png`, `--zoom Z` (0 renders through the shot camera), `--samples N`, `--width N`, `--percentage N`, `--strand-step N`, `--no-motion-blur`, `--border MIN_X MAX_X MIN_Y MAX_Y` (Render Region, fractions from the bottom left) with `--crop`, `--tile-size N`, `--fur-shader principled|hair`, `--passes` (Depth, Mist, Position, Normal, UV, Object and Material Index, Diffuse and Glossy Direct, Indirect and Color, Emission, Environment, Ambient Occlusion, and Vector with `--no-motion-blur`; the skin has object index 1, the fur 2, the props 3); a `--render` file ending in `.exr` is a multilayer EXR holding every pass; `./blender.sh --test` runs the addon tests. `ALAB_DIR` defaults to `~/Software/alab`; `BLENDER` can point at the Blender binary. The scene is built in `blender/alab_scene.py`.

Gaffer and Blender bind the test groom differently, both test-only: Gaffer reads the `.bfur` file, bound to the skin's triangles in the order Cortex triangulates them; Blender reads the `.balb` file and binds each root to its closest point on the triangles Blender gives (`groom_for_skin` in `src/app/alab_file.cpp`), so it does not depend on how Blender triangulates. The production binding (question 1) replaces both.

`blender/tests/run_tests.sh BLENDER OUT_DIR` runs the addon in stock Blender 5.2.0 with `-b`, one Blender process per case: the default scene against stock Cycles in the same Blender (mean brightness within 10 %), motion blur, fur on a sphere bound to its skin, fur on a skin deforming through a shape key with motion blur (bound at frame 1, rendered at frame 2), display updates while rendering (as in the UI: several partial results, the last one matching the final image), a render in 64 pixel tiles (identical to the whole render, no file left), a Render Region with and without crop (same pixels as the whole render, same image size as stock Cycles), and the wrong way: no skin, skin left out of the render, empty groom, strands with 0 and 1 points, missing, truncated and corrupt groom files, a skin of another mesh, a skin with a moved vertex, no camera, a cancelled render, a tiled render cancelled (stops within seconds, keeps the finished tiles, no file left), tiles with a temporary directory missing (clean error), a Render Region without pixels, a 0.05 GB memory cap and a missing scratch directory. Pass cases: all 22 passes against stock Cycles in the same Blender, from a multilayer EXR each (a moving cube, glossy and diffuse materials, mist; geometric passes within 2 % of the mean and block correlation 0.99, light passes within 8 % and 0.95, indexes on 97 % of pixels; Combined the same with and without passes; the metadata in the EXR header); fur with its own object index, its strand colour in Diffuse Color, its strand count in the metadata, and an empty Vector pass with motion blur (warned); Vector without motion blur on fur whose skin moves; every pass in 64 pixel tiles and in a cropped render region against the whole render; a cancel keeping every pass; passes Bicycles does not render (render and warn); malformed pass lists handed to the module (ValueError); every pass under a 0.05 GB memory cap (clean error). Shading cases: every supported shader node with every value of each of its settings and each of its outputs linked (509 graphs) built by the module without a warning (`check_graph`); against stock Cycles in the same Blender (mean brightness within 6 %, 8 x 8 block means correlated at 0.97 or more): an image texture on UVs with a Mix, Math, Noise and Color Ramp tree, UDIM tiles, a tangent space normal map, a world environment texture lighting the scene, a colour attribute through an Attribute node, nested node groups with a reroute, a muted node and unlinked group inputs; a fur material whose `strand_color` Attribute node gives the same pixels as the flat colour path, and a Principled Hair BSDF on fur; and the wrong way: a missing, a truncated and a packed image (render and warn), unsupported nodes, a material without output, an invalid link and an empty group (render and warn), malformed graphs handed to the module (ValueError or warnings, never a crash), and an image texture under a 0.05 GB memory cap (clean error). `./build.sh --test` runs it when Blender 5.2.0 is found; results in `build/linux/out/blendertest`.

## Groom reader

`FurProcedural` reads files through a loader registered with `fur_register_groom_loader`. The USD loader is not written yet: it needs the USD schema of the binding.

## Known limits

- Only buffers from Cycles' own allocator move to disk on a failed BVH build. Device buffers (image textures, render buffers) and buffers shared from a host application stay in RAM.
- Moving a buffer assumes nothing writes it during the BVH builds. That holds inside one render session; two sessions in one process could break it, so keep one render session per process on the farm.
- Embree's own BVH memory cannot spill. When it does not fit even after every movable buffer has moved, the render stops with an error and a memory report.
- The degradation ladder (fewer motion keys, linear curves, strand LOD) is not implemented yet.
- A VDB file cut short can make Gaffer 1.7.7.0's OpenVDB 12.1.1 read past its end and allocate without bound while Cortex loads it (on 18/12/2026, Gaffer's smoke.vdb cut to a third grew the test process past 4 GB until the kernel killed it), before Bicycles sees the volume. Stock Gaffer reads VDB files the same way.
- GafferBicycles links Bicycles built for the local CPU (`-march=native`) and Ubuntu 24.04's C++ library: for local testing, not for the farm (plan item 9).
