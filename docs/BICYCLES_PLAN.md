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
Status: open.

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
Status: frame 1024 renders (see Done). Open: compare against the baked fur at other frames, which needs the skin deformed from the bound frame.

### 6. GafferBicycles
Port GafferCycles to the 5.2 API, build it twice (Cycles and Bicycles), `ExternalProcedural` for fur.
Status: open. Library versions depend on the production Gaffer version (question 3).

### 7. Blender addon
Render engine `BICYCLES` for stock Blender 5.2.0, own scene sync, Fur object.
Status: open.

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
3. Which Gaffer version runs in production? It sets the library versions for GafferBicycles.
4. Scheduled runs have read access to srlegrand/bicycles but no push access, so work comes back as patches. Add the repo with push access to the scheduled task, or keep applying patches?
5. The repo was public on 15/12/2026, against the plan's "all repos private". Make it private again once the scheduled task can read it?
6. Missing skin and empty groom now stop the render with an error (exit code 2) instead of rendering without fur. Keep that, or render bald with a warning?

## Done

- Phase 1 (memory governor, disk spill, Embree budget, FurProcedural, build.sh) on main: [00acf9acf](https://github.com/srlegrand/bicycles/commit/00acf9acf0066a666db6c76a0565b2794eeb8b71), [6f485dc65](https://github.com/srlegrand/bicycles/commit/6f485dc65b2486611caa39145e89866ffb00aac7), [f376df488](https://github.com/srlegrand/bicycles/commit/f376df4885a433e1cdb72b1b781f902c028a6568).
- 15/12/2026, item 1 slice 1: large allocations are movable; a BVH build refused by the governor moves idle buffers to disk at the same address and builds again. 1M strands x 16 CVs with motion now renders on a 6 GB box where phase 1 stopped. Missing skin and empty groom now stop with an error. Commits: [b04aea488](https://github.com/srlegrand/bicycles/commit/b04aea488e7221f438055698d692825b175ae9cd), [50cefb810](https://github.com/srlegrand/bicycles/commit/50cefb81058142b51cfea0ba3302a2f28d107313), [fa6d36fdd](https://github.com/srlegrand/bicycles/commit/fa6d36fdda94cd8d92dad98eb2937b3b89386c80), [c215faffc](https://github.com/srlegrand/bicycles/commit/c215faffc897bb9a997bac48249a57b47f807fa7), [740237376](https://github.com/srlegrand/bicycles/commit/74023737601435495840ed6b934d8a2d6cc1258a).
- 16/12/2026, item 5a slice 1: `bicycles_alabtest` renders one frame of the ALab stoat (3,936,441 strands, 20M points) through FurProcedural with a test-only closest-point binding; `FurGroom::strand_color` adds a per-strand colour attribute. Commits listed in the design doc once they are on GitHub.
