Bicycles
========

Bicycles is a fork of Cycles 5.2.0 for dense fur on CPU render farms: it never fails a frame for memory, and reads and deforms fur at render time so hosts never hold the dense curves. All fur work lives in Bicycles, so Gaffer and Blender render it the same (the Blender addon is plan item 7). See [BICYCLES.md](BICYCLES.md) for what changed and how to try it, and [docs/BICYCLES_PLAN.md](docs/BICYCLES_PLAN.md) for the plan.

Test renders use Netflix Animation Studios' [ALab](https://dpel.aswf.io/alab/) production data under the [ASWF Asset License](https://dpel.aswf.io/alab/alab-license). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved. The data is not in this repository.

## Test renders

### The ALab stoat's fur through Gaffer 1.7.7.0

![The ALab stoat at frame 1030, its fur rendered by Bicycles through Gaffer 1.7.7.0](docs/gaffer_alab_stoat_1030.png)

Frame 1030 of the ALab stoat rendered by Bicycles from stock Gaffer 1.7.7.0 with the GafferBicycles extension (`./gaffer.sh --render`, 18/12/2026). The skin, props and camera come from ALab's USD files through Gaffer; the fur, 3,936,441 strands, is an `ExternalProcedural` that Bicycles reads once at render time and deforms with the skin at every motion step, with deformation blur over a 0.5 frame shutter. The fur's binding to the skin was made at frame 1024 by test code (closest point), not by the production binding schema. 1280x853, 32 samples, 75 s and 4.4 GiB peak on a 2-core test box. Meshes render as their polygon cages in grey; the fur takes the stoat's body texture at each root. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The same render in the Gaffer UI

![Gaffer 1.7.7.0 showing the interactive Bicycles render of the ALab stoat's fur](docs/gaffer_alab_ui.png)

`./gaffer.sh --start` on 18/12/2026: Gaffer 1.7.7.0 with the interactive Bicycles render of frame 1030 (960x640, 16 samples, motion blur) in the Viewer and the ALab fur script in the Graph Editor. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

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
