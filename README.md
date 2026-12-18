Bicycles
========

Bicycles is a fork of Cycles 5.2.0 for dense fur on CPU render farms: it never fails a frame for memory, and reads and deforms fur at render time so hosts never hold the dense curves. All fur work lives in Bicycles, so Gaffer and Blender render it the same. See [BICYCLES.md](BICYCLES.md) for what changed and how to try it, and [docs/BICYCLES_PLAN.md](docs/BICYCLES_PLAN.md) for the plan.

Test renders use Netflix Animation Studios' [ALab](https://dpel.aswf.io/alab/) production data under the [ASWF Asset License](https://dpel.aswf.io/alab/alab-license). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved. The data is not in this repository.

## Test renders

### The ALab stoat's fur through Gaffer 1.7.7.0

![The ALab stoat at frame 1030, its fur rendered by Bicycles through Gaffer 1.7.7.0](docs/gaffer_alab_stoat_1030.png)

Frame 1030 of the ALab stoat rendered by Bicycles from stock Gaffer 1.7.7.0 with the GafferBicycles extension (`./gaffer.sh --render`, 18/12/2026). The skin, props and camera come from ALab's USD files through Gaffer; the fur, 3,936,441 strands, is an `ExternalProcedural` that Bicycles reads once at render time and deforms with the skin at every motion step, with deformation blur over a 0.5 frame shutter. The skin renders subdivided (Catmull-Clark through Gaffer's OpenSubdiv, max level 1) and the fur binds to its cage, before Cycles subdivides it: the fur is the same as with the skin as polygons (`SKIN_POLYGONS=1`): mean brightness 157.65 of 255 subdivided, 157.64 as polygons, and only skin pixels differ. The fur's binding to the skin was made at frame 1024 by test code (closest point), not by the production binding schema. 1280x853, 32 samples, 140 s for the whole command on a 2-core test box. Props render as their polygon cages in grey; the fur takes the stoat's body texture at each root. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The same render in the Gaffer UI

![Gaffer 1.7.7.0 showing the interactive Bicycles render of the ALab stoat's fur](docs/gaffer_alab_ui.png)

`./gaffer.sh --start` on 18/12/2026: Gaffer 1.7.7.0 with the interactive Bicycles render of frame 1030 (960x640, 16 samples, motion blur, the skin subdivided) in the Viewer and the ALab fur script, with its SkinType node, in the Graph Editor. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The ALab stoat's fur through Blender 5.2.0

![The ALab stoat at frame 1030, its fur rendered by Bicycles through stock Blender 5.2.0](docs/blender_alab_stoat_1030.png)

The same frame rendered by Bicycles from stock Blender 5.2.0 with the Bicycles addon (`./blender.sh --render`, 18/12/2026). The skin, props and camera come from ALab's USD files through Blender's own USD importer, animated; the fur, all 3,936,441 strands, is a Bicycles Fur object that Bicycles reads once at render time, binds to the skin as Blender gives it at frame 1024 (test-only closest-point binding, not the production binding schema) and deforms with the skin at every motion step, with deformation blur over a 0.5 frame shutter. Same camera, lighting and mid-grey meshes as the Gaffer render above: mean brightness 0.624 here, 0.619 there. 1280x853, 32 samples. Rendered again on 18/12/2026 after the subdivision skin change: 109 s for the whole command on a 2-core test box with 6 GB, where the BVH build ran out of budget twice, moved 382 MB to disk and fitted. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 through the shot camera, rendered by Bicycles in Blender 5.2.0](docs/blender_alab_stoat_1030_shot.png)

Through the shot camera itself (`./blender.sh --render OUT.png --zoom 0`), same settings, 57 s. Only the stoat's geocache is loaded, not the lab set. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The Blender UI

![Stock Blender 5.2.0 with the Bicycles render of the ALab stoat and the Bicycles Fur panel](docs/blender_alab_ui.png)

`./blender.sh` on 18/12/2026, then F12: stock Blender 5.2.0 with the render in the image editor and the Fur object's Bicycles Fur panel (groom, skin, colour, strand step). This UI render keeps every second strand (Strand Step 2) at 16 samples: with the UI and all 3.9 million strands, the 6 GB test box ran out of memory budget and Bicycles stopped the render with an error message, Blender still running. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

Upstream Cycles
---------------

Cycles is a path tracing renderer focused on interactivity and ease of use, while supporting many production features.

https://www.cycles-renderer.org

## Building

Cycles can be built as a standalone application or a Hydra render delegate. See [BUILDING.md](BUILDING.md) for instructions.

## Examples

The repository contains example xml scenes which could be used for testing.

Example usage:

    ./cycles scene_monkey.xml

You can also use optional parameters (see `./cycles --help`), like:

    ./cycles --samples 100 --output ./image.png scene_monkey.xml

For the OSL scene you need to enable the OSL shading system:

    ./cycles --shadingsys osl scene_osl_stripes.xml

## Contact

For help building or running Cycles, see the channels listed here:

https://www.cycles-renderer.org/development/
