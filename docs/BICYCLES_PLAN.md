# Bicycles plan

Written from the design doc "Bicycles: dense fur fork of Cycles" on 15/12/2026.
Work goes top down. To take an item, set its status to "in progress DD/MM/YYYY HH:MM UTC" and push that first.
An item marked in progress less than 3 hours ago belongs to another run: take the next one.
Arnold parity items start only when every fur and hair item is done, or every open one is blocked on srlegrand.

## Fur and hair

### 1. Spill-and-retry of the Embree build
Move buffers already in RAM to the scratch disk when an Embree build runs out of budget, then build again.
Status: slice 1 done 15/12/2026 (see Done).
Open: Embree's own BVH memory cannot spill, so a BVH larger than the whole budget still stops with an error. Device buffers (image textures) are not moved. That part needs the degradation ladder (item 2).

### 2. Degradation ladder
Rungs in order: chunked fur builds, spill, 2 motion keys, linear curves beyond a camera distance, strand LOD (off unless allowed).
Each rung used is written to the render log and EXR metadata.
Status: slice 3 (2 motion keys chosen from an estimate before the fur's keys are made) in progress 18/12/2026 10:24 UTC. Slice 2 done 18/12/2026 (see Done): Bicycles metadata in GafferBicycles file outputs. Slice 1 done 18/12/2026 (see Done): the 2 motion keys rung after spill, in the render log and image metadata (standalone tests and Blender).
Open:
- Linear curves beyond a camera distance, and strand LOD (off unless allowed).
- The motion keys rung is taken after a BVH build fails, so the fur's keys at every step are made first and can pass the cap for a moment (each step's buffer is under `BICYCLES_SPILL_MIN_MB`). Choosing 2 keys from an estimate before the keys are made would close it.
- GafferBicycles writes `degradation` into file outputs (slice 2, see Done), not into images sent to Gaffer's Catalogue: Gaffer's display drivers take their header when the render starts, so this would need a change in Gaffer or a second message to the Catalogue.
- The Blender test `ladder_motion_keys` is flaky on the 2-core, 6 GB test box: on 18/12/2026 it passed 3 of 5 runs and otherwise stopped with "Embree BVH build failed" under its 0.73 GB cap (spill off), on the slice 1 commit alone as with later work. Its cap sits too close to what the build needs.

### 3. Embree buffer sharing and 64-bit offsets
Lay out `curve_keys` with Embree's phantom CVs and share it with `rtcSetSharedGeometryBuffer`; widen key offsets past 2.1 billion keys.
Status: open.

### 4. Release host Hair attributes
Free `Hair` host attributes after upload and BVH build in final renders.
Status: open.

### 5. USD groom and binding reader
Read rest strands and the binding from the groom USD at render time.
Status: blocked on srlegrand (binding schema and primvars, skin rest pose source).

### 5a. ALab test (test only)
Render the ALab stoat's baked USD fur through FurProcedural, bound at one frame by closest point in test code, and compare with the baked fur at other frames.
Status: slice 2 done 16/12/2026 (see Done): bound at 1024, rendered and compared at 1030. Open: other frames and longer gaps (needs other payload files, 3.4 GB each); the tail tuft's secondary motion is item 8.

### 5b. Missing skin and empty groom render bald with a warning
srlegrand's answer to question 6: render without fur and log a warning, like stock Cycles, instead of stopping with an error.
Status: done 16/12/2026 (see Done).

### 6. GafferBicycles
Port GafferCycles to the 5.2 API, build it twice (Cycles and Bicycles), `ExternalProcedural` for fur.
Built against Gaffer 1.7.7.0 (production, question 3), named in one place: `tools/bicycles/gaffer.env`.
Status: slice 3 done 18/12/2026 (see Done): OSL and OpenVDB in the Gaffer build. Slice 2 done 18/12/2026 (see Done): fur on a subdivision skin, OpenSubdiv in the Gaffer build. Slice 1 done 18/12/2026 (see Done): renderer `Bicycles` as an extension for stock Gaffer 1.7.7.0, fur through `ExternalProcedural` `bicycles:fur`, `./build.sh --gaffer`, `./gaffer.sh`, tests.
Open:
- A VDB file cut short can make Gaffer 1.7.7.0's OpenVDB grow without bound while Cortex reads it, before Bicycles sees it (as in stock Gaffer). A check on the file size before reading would need a change in Cortex or a reader of our own.
- After an error that stops the render (a groom that no longer fits an edited skin, say), an interactive render stays stopped until it is started again, as with any Cycles error in Gaffer.
- Building inside the Gaffer branch itself (GafferCycles twice, `setUpBicycles()` in `_gaffer.py`) and a Bicycles project in the dependencies repo. Not needed while the extension works with the stock release.
- Farm build on Rocky 9 (item 9); the local build uses `-march=native` and Ubuntu 24.04's C++ library.

### 7. Blender addon
Render engine `BICYCLES` for stock Blender 5.2.0, own scene sync, Fur object.
The addon lives in `blender/` in this repo. Its compiled module is built by `build.sh` against Blender 5.2.0's Python 3.13 and library versions, so stock Blender 5.2.0 loads it. Blender itself is never forked or changed.
Status: slice 6 (Cryptomatte Object, Material and Asset passes) in progress 18/12/2026 09:30 UTC. Slice 5 done 18/12/2026 (see Done): RGB, Vector and Float Curves nodes, packed and generated images. Slice 4 done 18/12/2026 (see Done): render passes, multilayer EXR, metadata. Slice 3 done 18/12/2026 (see Done): material, world and fur node trees, UV maps, colour attributes, image textures. Slice 2 done 18/12/2026 (see Done): the render shown while it runs, render regions, tiles as Cycles. Slice 1 done 18/12/2026 (see Done): render engine `BICYCLES`, scene sync at every motion step, Fur objects, `./blender.sh`, `./build.sh --blender`, Blender `-b` tests.
Open:
- Passes not rendered yet (left out with a warning): Shadow, Cryptomatte, shader AOVs, light groups, Shadow Catcher (with the object's shadow catcher and holdout settings).
- Shading left for later: movie, image sequence and viewer images, Script nodes, light node trees, object attributes in Attribute nodes. Each renders as a missing image or is left out, with a warning.
- In `blender -b`, as in Cycles, display updates come every 30 s and a cancel waits for the current batch of samples; in the UI both take a second or two.
- Instanced Fur objects and fur on instanced or subdivided skins (the skin is bound as Blender gives its triangles; a Subdivision Surface modifier changes them).
- USD grooms (question 1); until then the Fur object reads test `.balb` grooms with the test-only binding.
- A module that loads on Rocky 9 (item 9): the one `build.sh` makes needs GCC 13's C++ library.
- Gaffer reads `.bfur` grooms bound in Cortex's triangle order, Blender binds `.balb` grooms at render time: one shared test path for both hosts would make the two renders strictly comparable.

### 8. Wind and secondary motion (optional)
Damped springs per guide segment from pre-roll, curl noise wind at every shutter time.
Status: open.

### 9. Rocky 9 farm build
Rocky Linux 9 container with gcc-toolset-14, against Blender 5.2.0's and Gaffer's library sets.
Status: open.

## After fur: Arnold parity

### 10. Minimum pixel width for curves
Status: open.

### 11. Strand LOD by screen coverage
Status: open.

### 12. Dual-scattering hair BSDF
Status: open.

### 13. Compressed curve storage
Status: open.

### 14. Deferred geometry procedurals
Status: open.

### 15. Spill-and-retry for Embree
Covered by item 1.
Status: see item 1.

### 16. Checkpoint and resume
Status: open.

### 17. Render reports
Per-object memory and time in the log.
Status: open.

### 18. Light path expressions for arbitrary AOVs
Status: open.

### 19. Deep EXR output
Status: open.

### 20. Volume shader AOVs
Status: open.

### 21. Nested dielectrics with priorities
Status: open.

### 22. Post-render shader imager
Status: open.

### 23. USD Gaussian splats
Status: open.

## Questions for srlegrand

1. Which USD schema or primvars hold the binding? A sample groom file would settle it.
2. Where does the skin rest pose come from: a rest primvar on the skin prim, a rest time sample, or the groom file?
   Answered in part by srlegrand in chat (recorded 16/12/2026): from the assets by default; when the USD file lacks it, Bicycles warns. Which attribute in the assets holds it is still open, with question 1.
3. Which Gaffer version runs in production? It sets the library versions for GafferBicycles.
   Answered by srlegrand in chat (recorded 16/12/2026): Gaffer 1.7.7.0.
4. Scheduled runs have read access to srlegrand/bicycles but no push access, so work comes back as patches. Add the repo with push access to the scheduled task, or keep applying patches?
   Answered by srlegrand (recorded 17/12/2026): the scheduled task now has push access to all three repos.
5. The repo was public on 15/12/2026 and still read without credentials on 16/12/2026, against the plan's "all repos private". Make it private again once the scheduled task can read it?
   Answered by srlegrand (recorded 17/12/2026): bicycles is public on purpose.
6. Missing skin and empty groom now stop the render with an error (exit code 2) instead of rendering without fur. Keep that, or render bald with a warning?
   Answered by srlegrand in chat (recorded 16/12/2026): render without fur and log a warning, like stock Cycles. Done in item 5b.
7. main lacks the 16/12/2026 session's degradation ladder patches (2a2db93d8, c0aa66c2d, 06642d2a8, 1e1001896). Without the fix in them, Embree blocks under 16 MB are never checked against the budget, so `alab_test.sh` case `tiny_cap` renders past a 0.05 GB cap (exit 0, expected 2) on main. Apply them to main, or should a run redo that fix?
   Answered (18/12/2026): runs redid the work instead of applying the patches. Every Embree block is checked against the budget, and the ladder's motion keys rung (item 2 slice 1) is on main.

## Done

- Phase 1 (memory governor, disk spill, Embree budget, FurProcedural, build.sh) on main: [00acf9acf](https://github.com/srlegrand/bicycles/commit/00acf9acf0066a666db6c76a0565b2794eeb8b71), [6f485dc65](https://github.com/srlegrand/bicycles/commit/6f485dc65b2486611caa39145e89866ffb00aac7), [f376df488](https://github.com/srlegrand/bicycles/commit/f376df4885a433e1cdb72b1b781f902c028a6568).
- 15/12/2026, item 1 slice 1: large allocations are movable; a BVH build refused by the governor moves idle buffers to disk at the same address and builds again. 1M strands x 16 CVs with motion now renders on a 6 GB box where phase 1 stopped. Missing skin and empty groom now stop with an error. Commits: [b04aea488](https://github.com/srlegrand/bicycles/commit/b04aea488e7221f438055698d692825b175ae9cd), [50cefb810](https://github.com/srlegrand/bicycles/commit/50cefb81058142b51cfea0ba3302a2f28d107313), [fa6d36fdd](https://github.com/srlegrand/bicycles/commit/fa6d36fdda94cd8d92dad98eb2937b3b89386c80), [c215faffc](https://github.com/srlegrand/bicycles/commit/c215faffc897bb9a997bac48249a57b47f807fa7), [740237376](https://github.com/srlegrand/bicycles/commit/74023737601435495840ed6b934d8a2d6cc1258a).
- 16/12/2026, item 5a slice 1: `bicycles_alabtest` renders one frame of the ALab stoat (3,936,441 strands, 20M points) through FurProcedural with a test-only closest-point binding; `FurGroom::strand_color` adds a per-strand colour attribute. Commits listed in the design doc once they are on GitHub.
- 16/12/2026, item 5a slice 2: `alab_export.py --bind-frame`, `bicycles_alabtest --compare`, `--max-error`, `--render-reference`, `FurProcedural::read_back_points`, version 2 files. Frame 1030 bound at 1024: median 0.0023 cm, p99 0.45 cm, max 8.6 cm from the baked fur, which moved 3.37 cm (median). Commits listed in the design doc once they are on GitHub.
- 16/12/2026, item 5b: a missing skin mesh or an empty groom logs a warning and renders without fur (exit 0) instead of stopping. `bicycles_furtest` checks its arguments (negative or non-numeric values used to reach `std::vector::assign` with a huge size) and refuses a groom over the memory budget before building it; `tools/bicycles/furtest_test.sh` runs it the right way and the wrong way from `./build.sh --test`. `bicycles_alabtest --compare` refuses to run without the skin. Commits listed in the design doc once they are on GitHub.
- 18/12/2026, item 6 slice 1 (GafferBicycles for Gaffer 1.7.7.0): Gaffer 1.7.7.0's Cycles renderer ported to the Cycles 5.2 API and built against Bicycles as an extension for the stock Gaffer release, registered as the renderer `Bicycles` next to Gaffer's own Cycles and driven by the stock Cycles nodes. Fur through `ExternalProcedural` `bicycles:fur`: the ALab stoat (3,936,441 strands) renders through Gaffer with deformation blur, the fur read once at render time. Gaffer's own RendererTest (66 pass, 4 OSL and OpenVDB tests skipped) and interactive render tests pass against Bicycles, and FurTest (17 cases) tries fur the right way and the wrong way. The governor no longer counts the page cache as other memory, and every Embree block is checked against the budget. Commits: gaffer-bicycles branch `bicycles-1.7.7.0` [6fc1a5d51](https://github.com/srlegrand/gaffer-bicycles/commit/6fc1a5d51a1405464ab9e090bbac5e70baf1f137), [2ff0d9da9](https://github.com/srlegrand/gaffer-bicycles/commit/2ff0d9da9763d6dd9278469db532affad9b1cd27), [412d364cc](https://github.com/srlegrand/gaffer-bicycles/commit/412d364ccfc6ecf5711350496ef9fea3889ae5f4), [669c97d6c](https://github.com/srlegrand/gaffer-bicycles/commit/669c97d6c68c0ca6ea7568d67899bc56edda8b35); bicycles main [b24b624](https://github.com/srlegrand/bicycles/commit/b24b624ba8443204aac3b364e95d2ddef0105852), [48fe93e](https://github.com/srlegrand/bicycles/commit/48fe93e7313b93f1447b5b125eed20eb5476355b), [67a6801](https://github.com/srlegrand/bicycles/commit/67a68019b2985434cd8f891604ac29f6ba9a8143), [332640e](https://github.com/srlegrand/bicycles/commit/332640e8ba9a5df31b5d38f13aba9f148e814765), [3c829b2](https://github.com/srlegrand/bicycles/commit/3c829b21a0e6b02a2802b3dde469a66f2cf92fbe), [a349ccc](https://github.com/srlegrand/bicycles/commit/a349ccc379db1e1803c6475904a18e5549efae26), [fc39447](https://github.com/srlegrand/bicycles/commit/fc3944795ecaf6bcd46ac7013cb99416ba9f037e).
- 18/12/2026, item 7 slice 1 (Blender addon for stock Blender 5.2.0): render engine Bicycles in `blender/bicycles` with a compiled module (`_bicycles`, Python 3.13) built against Blender 5.2.0's library versions (OpenImageIO 3.1.13.1, OpenEXR 3.4.10, Imath 3.2.2, OpenColorIO 2.5.0) so it uses Blender's own copies; the scene (camera, world, lights, meshes, materials) read at every motion step with object and deformation blur; Fur objects bound to a skin mesh at render time. The default scene renders within 0.1 % of stock Cycles' mean brightness in the same Blender; the ALab stoat at frame 1030 (3,936,441 strands, bound at 1024, motion blur) renders through Blender as through Gaffer (mean 0.624 against 0.619). 18 Blender `-b` cases pass, the right way and the wrong way. Commits: [c1af485](https://github.com/srlegrand/bicycles/commit/c1af4859696207136e0a69333d59188bc7dd1d38), [777775a](https://github.com/srlegrand/bicycles/commit/777775a27bb9f0b9f15a35fbef01bc7ec480cc32), [499a5fe](https://github.com/srlegrand/bicycles/commit/499a5fe0c2eb1527b421741343f2154679cf9a85), [916df74](https://github.com/srlegrand/bicycles/commit/916df74d2ae3062603855dbcd020d4e89e01c03c), [0c31bbe](https://github.com/srlegrand/bicycles/commit/0c31bbe950f79580b0a4c8ced337be5981ae8ef7), [e70cfcc](https://github.com/srlegrand/bicycles/commit/e70cfcc071a23500c6bc59bde46b7e76a3bb9a59), [ae93f8b](https://github.com/srlegrand/bicycles/commit/ae93f8bc88cd663194c8647c083636062c15361e).
- 18/12/2026, item 6 slice 2 (fur on a subdivision skin): FurProcedural binds a subdivision skin to its cage, fanned into the same triangles Cortex makes of the polygon mesh, so one groom binds the same way to both and the fur is made before Cycles subdivides the skin; a skin whose topology changes in an interactive render has its groom read and bound again (before, its old triangle indices were used). A subdivision cage with a corner outside its vertices renders without faces and warns instead of aborting in OpenSubdiv. GafferBicycles builds with Gaffer 1.7.7.0's OpenSubdiv 3.6.1, and the ALab script renders the stoat's skin subdivided: the ALab compare at frame 1030 gives the same numbers to the last digit with the skin as polygons or Catmull-Clark (median 0.0023, p99 0.4454, max 8.5595 cm), and the Gaffer render matches the polygon one except on skin pixels. `bicycles_furtest` and `bicycles_alabtest --subdiv`, new cases in `furtest_test.sh` and `alab_test.sh`, FurTest 21 cases, all 143 GafferBicycles tests and the 18 Blender cases pass. Commits: bicycles main [0ecd84f](https://github.com/srlegrand/bicycles/commit/0ecd84f38d7f97e6ed2aceadb2372a8a09763932), [72f3f45](https://github.com/srlegrand/bicycles/commit/72f3f456b2886c683a37901500c8d70a842ad3ba), [5052f0a](https://github.com/srlegrand/bicycles/commit/5052f0a67d96ddf5c439be5a6772486a8887e6e9), [49da4ee](https://github.com/srlegrand/bicycles/commit/49da4ee5a24ff42c9c6d6157dfed29dd23da5346), [3524a7b](https://github.com/srlegrand/bicycles/commit/3524a7bc33be10566635257caba5bf0a8f6bde9f); gaffer-bicycles branch `bicycles-1.7.7.0` [7c8a964](https://github.com/srlegrand/gaffer-bicycles/commit/7c8a9646ad8f0f63afc21d03b1d8de802679e24e), [c6f97e9](https://github.com/srlegrand/gaffer-bicycles/commit/c6f97e920bf78086cdaec47db7ce94583bcbc8eb).
- 18/12/2026, item 7 slice 2 (Blender addon: the render shown while it runs, render regions, tiles): the image editor shows each partial result Cycles hands over while rendering, and Esc keeps what was rendered. Render Region, with and without Crop to Render Region, renders only that part, rounded as Blender rounds it (single precision), with the same pixels as a whole render and the same image size as stock Cycles. Use Tiling and Tile Size (on, 2048) work as in Cycles: tiles go to an EXR in Blender's temporary directory and are read back at the end, the file deleted after a finish, a cancel or an error. Before, an image over 2048 x 2048 pixels gave a Python error and a blank image and left a tile file in Blender's working directory (checked with the previous module at 2100 x 2100). Noise Threshold is settable. 25 Blender `-b` cases pass (7 new: display updates, tiles, tiles cancelled, tiles with no temporary directory, render region with and without crop, render region without pixels); `furtest_test.sh`, `alab_test.sh` and the spill test pass. The ALab stoat through Blender renders as before (mean 0.6243 against 0.6240) and as a 2560 wide render region in 512 pixel tiles. Commits: [5100576](https://github.com/srlegrand/bicycles/commit/510057637b416393fd23ccd78444e3b23f0c0899), [9f7c22c](https://github.com/srlegrand/bicycles/commit/9f7c22ca3fadcba49df3100eb0f126eb078ad88e), [755fb8d](https://github.com/srlegrand/bicycles/commit/755fb8d54e85aa6067ea3f815a00d2e5096bf827), [9e38bc0](https://github.com/srlegrand/bicycles/commit/9e38bc0243cfffa393df0a16672a3455d55fe5ab).
- 18/12/2026, item 7 slice 3 (Blender addon: shader node trees): materials, the world and a new Fur object Material are read from their Blender node trees into Cycles shader graphs as Blender's own Cycles reads them: every Blender 5.2.0 shader node Cycles renders except the curve and Script nodes, with their settings, node groups, reroutes and muted nodes, Surface, Volume and bump Displacement. Meshes hand over UV maps, colour attributes and generated coordinates; Cycles computes UV tangents. Image and Environment Textures read image files, UDIM tiles included; a world with a node tree is importance sampled. The Material and World panels and the Shader Editor work for Bicycles. A missing or unreadable image renders as a missing image and warns, as Cycles; packed and generated images, unsupported nodes and invalid links warn and never stop a render; a malformed graph handed to the module raises ValueError. Checked: all 509 node, setting and output combinations build without a warning; against stock Cycles in the same Blender, textured, UDIM, normal mapped, colour attribute, node group and environment lit renders match (mean within 0.2 %, block correlation 0.9998 to 1.0000); the fur material path gives the same pixels as the flat path. 39 Blender `-b` cases pass (14 new), `furtest_test.sh` (38), `alab_test.sh` (44) and the spill test pass. The ALab stoat through Blender, its fur now shaded by a fur material node tree, renders to the same bytes as before; `--fur-shader hair` renders it with a Principled Hair BSDF. Commits: [875f082](https://github.com/srlegrand/bicycles/commit/875f0822084acc467fbfa35b3487f8ebdeb3f52f), [b7f1e42](https://github.com/srlegrand/bicycles/commit/b7f1e42435b8f3c810ebca7347aae72e36a6f04f), [28cb243](https://github.com/srlegrand/bicycles/commit/28cb243a698852a35d87b309dc79652fcd6b568c), [5551a89](https://github.com/srlegrand/bicycles/commit/5551a8975e7e4467793ce600e0bfac734f4fe397), [e2e2c8f](https://github.com/srlegrand/bicycles/commit/e2e2c8fe38515fb48fb039e7cba3eea7a8e4287e).
- 18/12/2026, item 7 slice 4 (Blender addon: render passes, multilayer EXR, metadata): the View Layer passes Blender's Cycles renders, with Cycles' names and channels: Depth, Mist, Position, Normal, Vector, UV, Object and Material Index (the objects', Fur objects' and materials' Pass Index), Diffuse, Glossy and Transmission Direct, Indirect and Color, Volume Direct and Indirect, Emission, Environment, Ambient Occlusion. They reach the compositor and OpenEXR MultiLayer files; Vector without motion blur reads the frames before and after as Cycles does, and stays empty with a warning under motion blur. Saved images carry `bicycles.*` metadata as Cycles writes `cycles.*`: samples, times, memory peak and budget, peak bytes on the scratch disk, `degradation` (`none` or `spill`), fur strands rendered and dropped. Passes Bicycles does not render yet are left out with a warning. Checked: all 22 passes match stock Cycles in the same Blender (Vector included, on a moving cube); Combined is the same with and without passes; every pass matches the whole render in tiles and in a cropped region; 48 Blender `-b` cases (9 new), `furtest_test.sh` (38), `alab_test.sh` (44) and the spill test pass. The ALab stoat with 16 passes renders a Combined image identical to the byte to the earlier render, into a 17-part EXR with its metadata. Commits: [d130884](https://github.com/srlegrand/bicycles/commit/d130884579b04e4e8df7858cbeb9be209645c7c5), [7e2281a](https://github.com/srlegrand/bicycles/commit/7e2281a5be524fb68428a21290890f2a13aff603), [bcea091](https://github.com/srlegrand/bicycles/commit/bcea09184296034b8a388f9df7389a70de223519), [90a28b7](https://github.com/srlegrand/bicycles/commit/90a28b78fab21008588f7719a7f3c7d1f4cb68aa), [3ffa88f](https://github.com/srlegrand/bicycles/commit/3ffa88f9263489bdd657a54a4d2788d14784291d).
- 18/12/2026, item 6 slice 3 (OSL and OpenVDB in GafferBicycles): Bicycles in the Gaffer build has the OSL 1.14.8 and OpenVDB 12.1.1 (with NanoVDB) of the Gaffer 1.7.7.0 release; Gaffer's oslc compiles Bicycles' OSL shaders into the extension's `shader` folder. OSL shaders (Gaffer's and Bicycles' own) and VDB volumes render as in Gaffer's Cycles, and the shading system is now OSL by default, as Gaffer's. With OSL on, the ALab whiskers (B-spline curves with motion blur) crashed the render: ALab's `render:displayOpacity` (a FloatVectorData) reached Cycles as an attribute without a name, which in OSL ended the object's attribute map early. GafferBicycles now leaves such attributes out with a warning, and Bicycles ignores unnamed object attributes. Gaffer's 4 OSL and VDB renderer tests now run (RendererTest 70 of 70), and `OSLAndVDBTest` (15 cases) tries OSL and VDB with fur the right way and the wrong way; all 158 GafferBicycles tests pass (6 skipped by Gaffer's own tests), as do `furtest_test.sh`, `alab_test.sh` and the spill test. The ALab render through Gaffer is the same in OSL and SVM (`oiiotool --diff` passes), mean 157.70 against 157.73 before. Commits: gaffer-bicycles branch `bicycles-1.7.7.0` [e0fbaad](https://github.com/srlegrand/gaffer-bicycles/commit/e0fbaad3d61d8b8af779ffa0679a35d0c44ac8d0), [db56b2d](https://github.com/srlegrand/gaffer-bicycles/commit/db56b2daece1dbfe7f51180ca0851b53862dfcb1), [93ec897](https://github.com/srlegrand/gaffer-bicycles/commit/93ec8972f9572eb82934ca9de447e575a00bc5ec); bicycles main [d250e42](https://github.com/srlegrand/bicycles/commit/d250e421c9bdf57c2ea5a9c3d186e7211f64c97c), [d1e750c](https://github.com/srlegrand/bicycles/commit/d1e750cc3488d0d7815973f12e5c5950a2db5d44), [0933d31](https://github.com/srlegrand/bicycles/commit/0933d31d1c47468409e2b41bf2bf8f74b50e9367), [8b735c8](https://github.com/srlegrand/bicycles/commit/8b735c8595080a91cae6e14426f73b4d0fef7ff8).
- 18/12/2026, item 2 slice 1 (degradation ladder, 2 motion keys): when a BVH build still does not fit the memory budget after moving every movable buffer to disk, the fur drops to 2 motion keys (the skin's first and last motion steps, shutter open and close) and the scene updates again; the skin and other objects keep their steps. The step down is a warning in the render log, and `Scene::degradation()` (`none`, `spill`, `motion_keys`, comma separated) goes into image metadata from `bicycles_furtest`, `bicycles_alabtest` and Blender. A scene without fur, or with 2 keys already, stops with the error as before. Found and fixed on the way: a BVH whose build failed was refitted on the next update (segfault in `rtcGetGeometry`); freed heap counted in RSS (`malloc_trim` before spilling); a host cancel arriving with the ladder's error must never be undone. Checked: `furtest_test.sh` 64 checks (new ladder cases: no scratch, with spill, subdivision skin, cap too small even for 2 keys, no motion blur, cancelled before, during and after the step down, bad `--motion-steps`), `alab_test.sh` 44, the spill test with ladder checks, 49 Blender `-b` cases (new `ladder_motion_keys`), all 159 GafferBicycles tests (new `testDegradationLadderMotionKeys`). The ALab stoat through Blender at 3 motion steps renders to the same bytes as before; at 9 steps on the 6 GB test box it now steps down (`spill,motion_keys`) and renders, mean 0.62433 against 0.62432 at 3 steps. Commits: bicycles main [1ce225b](https://github.com/srlegrand/bicycles/commit/1ce225bc83c3a3b3519e267d2bede6fac837a363), [d206477](https://github.com/srlegrand/bicycles/commit/d206477fc91e97458a096967fee3b5693c925d69), [d98c09b](https://github.com/srlegrand/bicycles/commit/d98c09b325c51e1005ae80d642e4d889bde33e70), [1e0b795](https://github.com/srlegrand/bicycles/commit/1e0b7951621ae8edaeb465a3b4ddc8d69836be4f); gaffer-bicycles branch `bicycles-1.7.7.0` [1ad2b87](https://github.com/srlegrand/gaffer-bicycles/commit/1ad2b87).
- 18/12/2026, item 7 slice 5 (Blender addon: curve nodes, packed and generated images): RGB, Vector and Float Curves nodes render, their curves sampled into 256-entry tables over the curves' x range, extrapolated or extended, as Blender's Cycles samples them. Packed images (UDIM tiles too) and generated images (byte and float) render: for each render the addon writes them into a folder of their own in Blender's temporary directory (a packed image as the file that was packed, a generated image as an 8 bit PNG or a float EXR with alpha as Blender's Cycles shows it) and deletes the folder when the render ends, after a cancel or an error too. An image that cannot be written renders as a missing image and warns; a generated image needing more than half the RAM left is not copied and warns. `./blender.sh --fur-grade` grades the ALab fur colour with an RGB Curves node and a Float Curve on Hair Info Intercept. Checked: curves, packed PNG, EXR and UDIM images with their files gone, and generated byte and float images with alpha against stock Cycles in the same Blender (means within 0.05 %, block correlation 1.0000); every alpha mode of generated images against stock Cycles; 512 node graphs build without a warning; 55 of 56 Blender `-b` cases pass (8 new), the one failing being the flaky `ladder_motion_keys` (item 2). The ALab stoat through Blender renders to the same bytes as before; graded, mean 155.9 against 159.2. Commits: [9febda1](https://github.com/srlegrand/bicycles/commit/9febda1696189457c86f0d7b16630953e672cc8b), [19b9b9a](https://github.com/srlegrand/bicycles/commit/19b9b9a35b4c0a049f63ae23007d073671d9c1cb), [f181e15](https://github.com/srlegrand/bicycles/commit/f181e15b3e226fab1c5b6e4153c671d1b8b262ff), [515165a](https://github.com/srlegrand/bicycles/commit/515165af2316984025a857c85c9b190ec09f7c8e).
- 18/12/2026, item 2 slice 2 (degradation ladder in GafferBicycles images): Gaffer's file outputs (EXR, and PNG as text) carry Bicycles' metadata, as the Blender addon's images do: `bicycles:version`, `samples`, `total_time`, `render_time`, `memory_peak`, `memory_budget`, `spilled_peak`, `degradation` (`none`, `spill`, `motion_keys`, comma separated), and `bicycles:fur:<location>:strands` and `:dropped` per fur location; an image Cycles writes after an error also holds `bicycles:error`. The fur statistics come from the furs GafferBicycles holds, under its own lock, never from the scene's procedural list while Gaffer may edit it. `./gaffer.sh --render` prints them. Checked: FurTest 27 cases (5 new: EXR and PNG metadata, fur without strands, no fur object, two furs, and the wrong way: corrupt and missing groom, an unwritable image path, an interactive render to a file with fur removed and added, a render destroyed while it starts; the ladder test now also checks `motion_keys`, `none` and `spill,motion_keys` in EXR files, 3 of 3 runs the same by hand); all 164 GafferBicycles tests pass (6 skipped by Gaffer's own tests). The ALab stoat through Gaffer renders to the same bytes as before (mean 157.72 above the notice strip), its EXR saying `none` and 3,936,441 strands; under `BICYCLES_MEMORY_CAP_GB=4.5` it says `spill` (917 MB on disk) with the same bytes; under 2.2 to 3.6 GB it stops with a clean error. Bicycles itself is unchanged, so its standalone and Blender tests were not run again. Commits: gaffer-bicycles branch `bicycles-1.7.7.0` [e405c66](https://github.com/srlegrand/gaffer-bicycles/commit/e405c66a9d5cb167c905778d7b71d220c6f922f2), [5151a81](https://github.com/srlegrand/gaffer-bicycles/commit/5151a8105addd9f908e7770c94fa40e7f61b2fb0); bicycles main [3d0b533](https://github.com/srlegrand/bicycles/commit/3d0b5330d8d64f6ad64684bb725d39c032a899ae), [8a812db](https://github.com/srlegrand/bicycles/commit/8a812db06d7b495d95545dbd1d97fa231ac7bb58).
