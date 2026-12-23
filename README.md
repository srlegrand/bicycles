Bicycles
========

Bicycles is Cycles 5.2.0 changed for dense fur on CPU render farms. It uses less memory than stock Cycles and, when memory runs out, moves data to the scratch disk and keeps rendering, slower, with exactly the same picture.

![The ALab stoat at frame 1030 with motion blur and half its fur: left stock Cycles 5.2.0 without a memory limit, right Bicycles under a 1.5 GiB limit, the same picture](docs/headtohead_stoat_half_fur.png)

Left: stock Cycles 5.2.0, no memory limit, 3.3 GiB peak. Right: Bicycles under a 1.5 GiB limit. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

## Head-to-head

The ALab stoat at frame 1030 with motion blur, stock Cycles 5.2.0 against Bicycles at its defaults, each under a cgroup memory limit as a farm sets one (2-core, 7 GB box, 23/12/2026):

| Scene | Limit | Stock Cycles 5.2.0 | Bicycles |
| --- | --- | --- | --- |
| Whole stoat, 3.9 million strands | none (the box's 5.8 GiB) | killed: out of memory | renders, 4.6 GiB peak, 46 s |
| Whole stoat | 2 GiB | killed: out of memory | renders, same picture, 164 s |
| Half the fur, 2 million strands | none | renders, 3.3 GiB peak, 41 s | renders, 2.5 GiB peak, 26 s |
| Half the fur | 3 GiB | killed: out of memory | renders, same picture, 30 s |
| Half the fur | 1.5 GiB | killed: out of memory | renders, same picture, 58 s |

Three numbers:

- **2 GiB**: the whole furred stoat renders in 2 GiB. Stock Cycles is killed with 5.8 GiB.
- **24 % less memory** without a limit (2.5 against 3.3 GiB on half the fur), and faster.
- **0 pixels differ** between a render under a limit and the same render without one.

## Try it

| Command | What it does |
| --- | --- |
| `./build.sh --test` | Builds Bicycles and renders the ALab fur tests, opening each image as it is written. |
| `./blender.sh` | Opens Blender 5.2.0 with Bicycles and the ALab stoat, ready to render. |
| `./gaffer.sh` | Opens Gaffer 1.7.7.0 with GafferBicycles and the ALab stoat, ready to render. |
| `tools/bicycles/headtohead/run.sh` | Runs the head-to-head above on this machine and prints the table. |

## More

- [BICYCLES.md](BICYCLES.md): what changed from Cycles, the settings, the launchers.
- [docs/BICYCLES_PLAN.md](docs/BICYCLES_PLAN.md): the plan.
- [docs/TEST_LOG.md](docs/TEST_LOG.md): every test render.
- [BUILDING.md](BUILDING.md): building Cycles.

Test renders use Netflix Animation Studios' [ALab](https://dpel.aswf.io/alab/) production data under the [ASWF Asset License](https://dpel.aswf.io/alab/alab-license). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved. The data is not in this repository.
