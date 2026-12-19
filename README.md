Bicycles
========

Bicycles is a fork of Cycles 5.2.0 for dense fur on CPU render farms: it never fails a frame for memory, and reads and deforms fur at render time so hosts never hold the dense curves. All fur work lives in Bicycles, so Gaffer and Blender render it the same. See [BICYCLES.md](BICYCLES.md) for what changed and how to try it, and [docs/BICYCLES_PLAN.md](docs/BICYCLES_PLAN.md) for the plan.

Test renders use Netflix Animation Studios' [ALab](https://dpel.aswf.io/alab/) production data under the [ASWF Asset License](https://dpel.aswf.io/alab/alab-license). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved. The data is not in this repository.

## Test renders

### The ALab stoat's fur through Gaffer 1.7.7.0

![The ALab stoat at frame 1030, its fur rendered by Bicycles through Gaffer 1.7.7.0](docs/gaffer_alab_stoat_1030.png)

Frame 1030 of the ALab stoat rendered by Bicycles from stock Gaffer 1.7.7.0 with the GafferBicycles extension (`./gaffer.sh --render`, 18/12/2026), now in Gaffer's default OSL shading system: this build of Bicycles has the OSL 1.14.8 and OpenVDB 12.1.1 of the Gaffer release. The skin, props and camera come from ALab's USD files through Gaffer; the fur, 3,936,441 strands, is an `ExternalProcedural` that Bicycles reads once at render time and deforms with the skin at every motion step, with deformation blur over a 0.5 frame shutter. The skin renders subdivided (Catmull-Clark through Gaffer's OpenSubdiv, max level 1) and the fur binds to its cage. ALab's whiskers, B-spline curves that ship with the stoat, render with transform and deformation blur; with OSL switched on they first crashed the render, which is fixed (an object attribute without a name, see BICYCLES.md). OSL and SVM (`SHADING_SYSTEM=SVM`) give the same image (`oiiotool --diff` passes); mean brightness 157.70 of 255, against 157.73 for the previous SVM render, with 0.16 % of pixels more than 10 of 255 apart (sampling noise). The fur's binding to the skin was made at frame 1024 by test code (closest point), not by the production binding schema. 1280x853, 32 samples, 86 s for the whole command in OSL and 77 s in SVM on a 2-core test box. Props render as their polygon cages in grey; the fur takes the stoat's body texture at each root. Rendered again on 18/12/2026 at 20:25 UTC, after the change to refused BVH builds and to subdivision skins tessellated again: the same pixels to the byte, `degradation` `none`, 58 s for the render. Rendered again on 19/12/2026 with GafferBicycles rebuilt against the Bicycles of 18/12/2026 (instances sharing a fur, and the fur's objects no longer taking the skin object's motion array away) and fur sharing between copies: the same mean brightness above the notice strip to two decimals (157.63 of 255), 2.1 % of pixels more than 10 of 255 apart, mean absolute difference 0.6 of 255, on the fur (sampling noise; which of the two changes moved it was not checked), memory peak 2925 MB, `none`, 59 s of rendering. The picture above is the render of 19/12/2026 at 02:15 UTC, after final renders started freeing the fur's own copy of its keys once the scene is updated (plan item 4, BICYCLES.md): the same image to the byte as the same build keeping that copy (`BICYCLES_KEEP_FUR_HOST_DATA=1`), and the Gaffer process held 3629 MiB of anonymous memory while it sampled against 4239 MiB keeping it (sampled every 0.5 s; peak 3865 against 4256 MiB). Bicycles' memory peak, during the BVH build, is the same 2923 MB. Against the previous picture: mean of the green channel above the notice 157.71 against 155.90 of 255, mean absolute difference 1.3 of 255 and at most 9, spread over the whole frame, the same look (the previous picture was converted from its EXR another way). Rendered again on 19/12/2026 at 05:45 UTC after large device buffers (image textures, the scene's tables) became movable to the scratch disk and GafferBicycles' pause stopped hanging during a step down of the degradation ladder (plan item 1, BICYCLES.md): every pixel above the notice strip the same as the picture above (0 differ), all 3,936,441 strands, memory peak 2923 MB, 53 s of rendering. On this run's test box the BVH build moved 306 MB to the scratch disk (`spill`) with the build before the change too, the same image to the byte (`oiiotool --diff` passes); why it moved buffers on this box and not on 18/12/2026 was not checked. A first render loads its textures after its BVHs, so this render has no texture to move; the change counts in later scene updates (interactive edits, renders made again). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### What the Gaffer render took, in its image

![The ALab stoat through Gaffer with Bicycles' metadata from its EXR header, without and with a memory cap](docs/gaffer_alab_stoat_1030_metadata.png)

`./gaffer.sh --render` on 18/12/2026, with Bicycles' metadata from the EXR header under the image, as `./gaffer.sh --render` now prints it. Left, no cap: `degradation` `none`, all 3,936,441 fur strands rendered, none dropped, memory peak 2918 MB, 46 s of rendering. Right, the same render under `BICYCLES_MEMORY_CAP_GB=4.5`: the BVH build did not fit, 917 MB moved to the scratch disk, `degradation` `spill`, and the image is the same to the byte. The pixels above match the render above to the byte. Under caps of 2.2, 2.7, 3.0 and 3.6 GB the render stops with a clean error (exit code 1 from `gaffer execute`): this script's skin has 2 deformation samples, so the fur already has 2 motion keys and the ladder has no rung left. Since 19/12/2026 strand LOD is a further rung when `BICYCLES_STRAND_LOD_KEEP` allows it (see below). 1280x853, 32 samples, motion blur, 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Strand LOD, the degradation ladder's last rung, through Gaffer

![The ALab stoat at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0 with every strand, and under memory caps with strand LOD keeping 1 in 2 and 1 in 4 strands, with crops of the body fur and tail tuft](docs/gaffer_alab_stoat_1030_strand_lod.png)

`./gaffer.sh --render` on 19/12/2026 on the 2-core test box, `BICYCLES_MEMORY_HEADROOM_GB=0.5`. Left, no cap: every one of the 3,936,441 strands, `degradation` `none`, memory peak 2923 MB, the same picture as the render at the top of this page (mean absolute difference 0.2 of 255, its notice strip aside). Middle and right, no scratch disk, with strand LOD allowed down to a quarter (`BICYCLES_STRAND_LOD_KEEP=0.25`): under a 2.8 GB cap the fur's BVH did not fit, and as this script's fur already has 2 motion keys and Gaffer's ribbons have no linear curves rung, Bicycles kept every second strand, twice as wide, and rendered (1,968,221 strands, `strand_lod`, memory peak 1501 MB); under 2.4 GB it stepped down twice, to 1 in 4 (984,111 strands, 4 times as wide, memory peak 933 MB). The image's metadata says so (`bicycles:fur:/fur:lod`, the strands left out), and Gaffer's messages show each step down as a warning: the BVH build's failure before a step down was shown as an error before this change, though the render went on. Without the variable the 2.4 GB render stops with a clean error, as before (exit code 1 from `gaffer execute`). The thinned fur covers the same area: mean of the green channel 157.88 of 255 with every strand, 157.94 at 1 in 2 and 158.03 at 1 in 4; 3.4 % and 4.1 % of pixels more than 10 of 255 from every strand, on the fur. In the crops the body fur keeps its look at 1 in 2 and turns coarser at 1 in 4; the tail tuft's long strands show the widening most. Motion blur over a 0.5 frame shutter, 1280x853, 32 samples, 44 to 51 s of rendering. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### What the memory cap governs, on the Gaffer render

![The ALab stoat at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0 under a 4.5 GB memory cap, above the memory of the Gaffer process over the render: anonymous memory under the cap, file-backed pages on top](docs/gaffer_alab_stoat_1030_memory.png)

The same render on 19/12/2026 under `BICYCLES_MEMORY_CAP_GB=4.5` with `BICYCLES_MEMORY_HEADROOM_GB=0.5` (the script `./gaffer.sh --render` writes, run by `gaffer execute`), with the Gaffer process's memory read every millisecond. The cap governs anonymous memory: the heap, Cycles' buffers and Embree's BVH (blue). It peaked at 4.04 GiB, 45 MiB into the headroom and under the 4.5 GB cap. File-backed pages come on top (orange): the code of Gaffer and its libraries, 291 MiB, and buffers on the scratch disk, which the kernel can write back and drop; with them the process peaked at 4.45 GiB. 123 MB went to the scratch disk (`spilled_peak`), `degradation` `spill`, and the image is the same as without the cap (`oiiotool --diff` passes). Without the cap the process peaked at 4.16 GiB of anonymous memory and 4.44 GiB with file-backed pages; Bicycles' own `memory_peak` in the image, 2.92 GB, counts Cycles' device memory only. Without the cap the image is the same to the byte as the render above, outside its notice strip. The test binaries now print both peaks, and the memory tests check the anonymous one: checked against the other, cases whose budget runs out stood a few MB over their cap. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 1280x853, 32 samples, 72 s of rendering on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The same render in the Gaffer UI

![Gaffer 1.7.7.0 showing the interactive Bicycles render of the ALab stoat's fur](docs/gaffer_alab_ui.png)

`./gaffer.sh --start` on 18/12/2026: Gaffer 1.7.7.0 with the interactive Bicycles render of frame 1030 (960x640, 16 samples, motion blur, the skin subdivided, OSL shading system) in the Viewer and the ALab fur script in the Graph Editor. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Bicycles' metadata and Cryptomatte in Gaffer's Catalogue

![Gaffer 1.7.7.0 with the interactive Bicycles render of the ALab stoat in the Catalogue, and Bicycles' metadata in the Image Inspector](docs/gaffer_alab_ui_catalogue_metadata.png)

`./gaffer.sh --start --cryptomatte` on 18/12/2026: the interactive render of frame 1030 (960x640, 16 samples, motion blur, all 3,936,441 strands) in the Catalogue, and the Catalogue image's metadata in Gaffer's Image Inspector. GafferBicycles now opens its display drivers with the first pixels, once the fur is built, so the image says what the render took: `bicycles:degradation` `none`, `bicycles:fur:/fur:strands` 3936441, none dropped or linear, the memory budget and the bytes on the scratch disk. Before, only file outputs said so. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Gaffer 1.7.7.0's Cryptomatte node picking the ALab stoat's fur from the Catalogue's image of the Bicycles render](docs/gaffer_alab_ui_catalogue_cryptomatte.png)

The same render, with the script's Cryptomatte node after the Catalogue selected: Gaffer's own Cryptomatte node reads the `cryptomatte_object` layer and its manifest from the Catalogue's image and shows each object in its own colour, the fur `/fur` picked (white). Before this change, as with Gaffer 1.7.7.0's own Cycles, the Catalogue got one empty `cryptomatte_object` layer without a manifest, so nothing could be picked there. The batch render (`./gaffer.sh --render --cryptomatte`, 1280x853, 32 samples, 78 s) gives a beauty image identical to the byte, above the notice strip, to the picture at the top of this page. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Light groups and shader AOVs through Gaffer 1.7.7.0

![The ALab stoat at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0: Combined, the key and sky light groups, the fur's strand colour and Hair Info Intercept as shader AOVs, and the two light groups added up](docs/gaffer_alab_stoat_1030_lightgroups_aovs.png)

`./gaffer.sh --render --lightgroups --aovs` on 18/12/2026: the key light in light group `key` and the sky in `sky` (CustomAttributes `cycles:lightgroup`), and two AOV Output shaders assigned to the fur location writing the groom's `strand_color` and Hair Info Intercept, each output its own EXR. Top: Combined, `lg key` (times 4) and `lg sky`. Bottom: the `strand_color` AOV (the stoat's body texture at each root, on the fur alone), the `intercept` AOV (0 at each strand's root, 1 at its tip; mean 0.48 on the fur, 0.004 off it) and the two light groups added up, which match Combined to 3e-7 per pixel. The fur has no light group of its own, so it takes its skin's, as from Blender. AOVs need the SVM shading system (as in Cycles 5.2), which `--aovs` sets; Combined in SVM has the same linear mean (0.35397) as an OSL render without these options made in the same run. All 3,936,441 strands, deformation blur over a 0.5 frame shutter, 1280x853, 32 samples, 85 s for the whole command on the 2-core test box. The render without these options, made in the same run, has mean brightness 157.82 of 255 against 157.70 for the picture above, 0.15 % of pixels more than 10 of 255 apart (sampling noise). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Gaffer 1.7.7.0 with the ALab fur script's light group and AOV nodes and the interactive Bicycles render](docs/gaffer_alab_ui_lightgroups_aovs.png)

`./gaffer.sh --start --lightgroups --aovs` on 18/12/2026: the interactive render (960x640, 16 samples, motion blur) in the Viewer, its light group and AOV passes as layers of the same Catalogue image, and the script's new nodes in the Graph Editor (the AOV Output shaders and their assignments on the left, the two light group CustomAttributes under the lights). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Shadow catcher through Gaffer 1.7.7.0

![The ALab stoat at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0 on a transparent film, the shadows of its skin and fur caught by a shadow catcher ground, shown over grey](docs/gaffer_alab_stoat_1030_shadow_catcher.png)

`./gaffer.sh --render --shadow-catcher` on 18/12/2026: the same shot with a ground at the stoat's lowest point that is a shadow catcher (CyclesAttributes `cycles:is_shadow_catcher`), on a transparent film. The image holds the stoat and, in its alpha, the shadows that the skin, the props and all 3,936,441 fur strands cast on the ground under the key light, shown here over flat grey (the EXR itself is RGBA, transparent around the stoat). Before this change shadow catchers through GafferBicycles caught no shadow at all: every object Gaffer sent kept all its visibility bits, the ones Cycles 5.2 keeps for the shadow catcher's own rays among them. A sphere on a catcher under a point light now gives the same alpha as Gaffer 1.7.7.0's own Cycles to the last digit (0.14517). The key light shines down and away from the camera, so most of the shadow lies behind the stoat; what shows is under the feet and to the right of the tail. Alpha mean 0.163; deformation blur over a 0.5 frame shutter, 1280x853, 32 samples, 104 s for the whole command on the 2-core test box. The render without `--shadow-catcher`, made in the same run, has mean brightness 157.82 of 255 against 157.70 for the picture at the top, 0.15 % of pixels more than 10 of 255 apart (sampling noise). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Duplicated furred characters through Gaffer 1.7.7.0, sharing one fur

![Two ALab stoats at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0 with every strand, the right one a Duplicate of the left one's meshes and fur, both furs sharing one fur](docs/gaffer_alab_stoat_1030_instance.png)

`./gaffer.sh --render --instance` on 19/12/2026, with `BICYCLES_MEMORY_HEADROOM_GB=0.5` on the 6 GB test box: the fur sits in the stoat's body hierarchy (`/root/body_M_hrc/fur`) and names its skin relative to its own location, `../GEO/body_M_geo`; a Duplicate node copies the stoat's meshes and its fur, and a Transform node moves the copies to the right in world space. The two fur locations have the same settings and their skins come from the same mesh, so GafferBicycles gives them one fur, placed on both skins: the groom is read and bound once and its keys and BVH are in memory once. The copy's fur (`/root/body_M_hrc1/fur`) follows the copy's own skin and motion blur, and its image metadata says `shares` `/root/body_M_hrc/fur`. Every strand of both stoats (3,936,441 each, 7,872,882 in all), deformation blur over a 0.5 frame shutter, 32 samples: memory peak 2932 MB against 2925 MB for one stoat, `degradation` `none`, 45 s of rendering, 62 s for the whole command. The skin is a subdivision mesh, which Gaffer dices per copy, so the two skins are Cycles meshes of their own: Bicycles checks that their cages are the same before placing one fur on both. Before, each copy read and bound its own fur, and two whole stoats stopped with a clean error (Embree alone at 3.18 GB); the previous picture here had every second strand. Mean brightness 158.98 of 255 above the notice strip, against 159.35 for that picture. Under a 2.2 GB cap the render stops with a clean error. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Two ALab stoats at frame 1030 rendered by Bicycles through Gaffer 1.7.7.0 on a transparent film over a shadow catcher ground, the right one a Duplicate hidden from camera rays so only its shadow shows, both sharing one fur, shown over grey](docs/gaffer_alab_stoat_1030_instance_unseen.png)

`./gaffer.sh --render --instance --instance-unseen --shadow-catcher` on 19/12/2026: the same two stoats over a shadow catcher ground on a transparent film (the EXR shown here over grey), a CyclesAttributes node hiding the copy's parts from camera rays, so only the copy's shadow shows, to the right. The copy's fur location inherits `cycles:visibility:camera` off from the copy as its skin does; a fur setting equal to its skin's is now left for the fur to take from its skin at each placement, so the two fur locations still share one fur (`bicycles:fur:/root/body_M_hrc1/fur:shares` `/root/body_M_hrc/fur`). Every strand of both (3,936,441 each), deformation blur over a 0.5 frame shutter, 32 samples, `BICYCLES_MEMORY_HEADROOM_GB=0.5` on the 6 GB test box: memory peak 2965 MB, `degradation` `none`, 64 s of rendering. Before this change the copy's fur got a fur of its own and the same command stopped with a clean error (Embree at 3.21 GB). `./gaffer.sh --render --instance` renders the same EXR as before the change (`oiiotool --diff` passes). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Gaffer 1.7.7.0 with the interactive Bicycles render of the two ALab stoats in the Viewer and the Image Inspector showing the copy's fur sharing the first stoat's](docs/gaffer_alab_ui_instance.png)

`./gaffer.sh --start --instance` on 19/12/2026: the same two stoats with every strand in Gaffer's UI, rendered interactively into the Catalogue, the Duplicate and CopyTransform nodes in the Graph Editor, and the Catalogue image's metadata in the Image Inspector: 3,936,441 strands on each fur location, `/root/body_M_hrc1/fur` sharing `/root/body_M_hrc/fur`, `degradation` `none`. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The ALab stoat's fur through Blender 5.2.0

![The ALab stoat at frame 1030, its fur rendered by Bicycles through stock Blender 5.2.0](docs/blender_alab_stoat_1030.png)

The same frame rendered by Bicycles from stock Blender 5.2.0 with the Bicycles addon (`./blender.sh --render`, 18/12/2026). The skin, props and camera come from ALab's USD files through Blender's own USD importer, animated; the fur, all 3,936,441 strands, is a Bicycles Fur object that Bicycles reads once at render time, binds to the skin as Blender gives it at frame 1024 (test-only closest-point binding, not the production binding schema) and deforms with the skin at every motion step, with deformation blur over a 0.5 frame shutter. Same camera, lighting and mid-grey meshes as the Gaffer render above: mean brightness 0.624 here, 0.619 there. 1280x853, 32 samples. Rendered again on 18/12/2026 after the progressive display and tiling change: mean 0.6243 (0.6240 before), 0.16 % of pixels differ by more than 10 of 255 (sampling noise); 92 s for the whole command on a 2-core test box with 6 GB, where the BVH build ran out of budget once, moved 306 MB to disk and fitted. Rendered again on 18/12/2026 with the fur shaded through a fur material, a node tree reading the groom's `strand_color` into a Principled BSDF, and the meshes and world through their node trees: the same pixels to the byte as before, 127 s for the whole command. Rendered again on 18/12/2026 with lights now using multiple importance sampling as in Cycles (it was off): mean 0.6237 as before to 4 digits, 353 pixels (0.03 %) differ, by at most 2 of 255; 119 s for the whole command, the BVH build moving 306 MB to disk once. Rendered again on 18/12/2026 with Blender's Cycles' Light Paths defaults (12 bounces in all, 4 diffuse, 4 glossy, 12 transmission, 0 volume, 8 transparent, Filter Glossy 1, Light Threshold 0.01; the module had a bare Cycles scene's 7 of each, no glossy filter and no threshold): mean 0.6239 against 0.6243, 0.06 % of pixels more than 10 of 255 apart, mean absolute difference 0.13 of 255; 135 s for the whole command, the BVH build moving 306 MB to disk once. Rendered again on 18/12/2026 at 22:50 UTC after a fix: the fur's objects used to take the skin object's motion array away, so a skin with object motion rendered without transform blur once its fur was made. Mean brightness the same to the last digit (152.39, 157.52, 167.36 of 255); 10.9 % of pixels differ, on the fur, by 0.7 of 255 on average (sampling noise); memory peak 4.73 GB, `degradation` `spill`, 127 s for the whole command. Rendered again on 19/12/2026 at 02:45 UTC, after final renders started freeing the fur's own copy of its keys once the scene is updated (plan item 4): the same pixels as the picture above (`oiiotool --diff` passes), and the same as this build keeping that copy (`BICYCLES_KEEP_FUR_HOST_DATA=1`); Blender held 4479 MiB of anonymous memory while it sampled against 5232 MiB keeping it, with the same peak (5362 against 5369 MiB, sampled every 0.5 s), the BVH build moving 306 MB to disk once as before, 89 s of rendering. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0 with Fast GI Approximation and a warm key light set by Temperature and Exposure](docs/blender_alab_stoat_1030_fast_gi.png)

`./blender.sh --render OUT.png --fast-gi` on 18/12/2026: the same shot with Render > Light Paths > Fast GI Approximation (Replace after 1 bounce, World > AO Distance 30, AO Factor 1), and the key sun set the way Blender's Cycles reads a light: Temperature 4500 K, Strength 0.75 at Exposure 2 (3 in all, as in the shot above). Indirect light after the first bounce is ambient occlusion tinted by the sky, so the fur's roots and the folds under the arms darken, and the warmer key takes blue out of the lit side: mean 0.6173 against 0.6239, 12 % of pixels more than 10 of 255 apart. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, 111 s for the whole command on the 2-core test box. The same settings against stock Cycles in the same Blender, on the tests' scene: Combined within 0.03 % of the mean, block correlation 1.0000. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with Render > Light Paths for Bicycles (Max Bounces, Clamping, Caustics, Fast GI Approximation) beside the finished render of the ALab stoat](docs/blender_alab_ui_light_paths.png)

`./blender.sh --fast-gi --strand-step 2 --samples 16`, then F12, on 18/12/2026: Render > Light Paths as Blender's Cycles shows it, with Fast GI Approximation on, beside the finished render (every second strand, 1,968,221, 16 samples). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with Light Properties for Bicycles: Temperature, Strength, Exposure, Normalize, and Settings with Max Bounces, Cast Shadow, Multiple Importance and Shadow Caustics](docs/blender_alab_ui_light.png)

The same scene with the key sun selected: Light Properties > Light (Temperature, Tint, Strength, Exposure, Normalize, Angle) and Settings (Max Bounces, Cast Shadow, Multiple Importance, Shadow Caustics), as Blender's Cycles shows them; before, Blender showed only the light's type for Bicycles. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0 in a grey clay material through View Layer > Override > Material Override, its fur included](docs/blender_alab_stoat_1030_clay.png)

`./blender.sh --render OUT.png --clay` on 18/12/2026: the same shot with View Layer > Override > Material Override set to a grey clay material (Principled BSDF, base colour 0.55, roughness 0.7). As in Blender's Cycles, every material slot of every object renders with it, and so does the Fur object: all 3,936,441 strands are in clay, which shows the fur's shape and density without its colours. Motion blur over a 0.5 frame shutter, 32 samples, 85 s of rendering on the 2-core test box (the BVH build moved 306 MB to the scratch disk), mean 0.6245. The plain render of the same shot, made again in this run, is the same to the pixel as the one above (`oiiotool --diff` passes). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the clay render of the ALab stoat, View Layer > Override with Material Override, World Override and Samples, and Material > Settings > Surface and Volume for Bicycles](docs/blender_alab_ui_override_settings.png)

`./blender.sh --clay`, then F12, on 18/12/2026, under Xvfb: the finished render, View Layer Properties > Override (Material Override set to the clay material, World Override, Samples) and the stoat body's Material Properties > Settings with Surface (Displacement, Emission Sampling, Transparent Shadows, Bump Map Correction) and Volume (Sampling, Interpolation; Step Rate shows once Render > Volumes > Biased is on), as Blender's Cycles shows them. In the UI, with Blender's own memory on top, the fur stepped down to 2 motion keys to fit the 6 GB box (the warning at the bottom of the window). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The degradation ladder on the ALab stoat

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0 with 9 motion steps, its fur stepped down to 2 motion keys to fit the memory budget](docs/blender_alab_stoat_1030_ladder.png)

`./blender.sh --render OUT.png --motion-steps 9`, rendered again on 18/12/2026 at 20:47 UTC, on the 2-core test box with 6 GB and `BICYCLES_MEMORY_HEADROOM_GB=0.5`: the same shot with 9 motion steps instead of 3. The fur's BVH did not fit: Bicycles moved 382 MB to the scratch disk in two steps, the build still ran out of budget, so the fur dropped to 2 motion keys (shutter open and close) while the skin and props kept their 9, and the frame rendered. Each refused build now says in the render log how much it grew the process and how much more room building it again needs, and is tried again only when moving buffers to disk or freed memory makes that room: 3 refused builds before the step down, 100 s for the whole command and 76 s in Bicycles (163 s for the whole command in the first render of this shot, earlier on 18/12/2026, on the same kind of box). Against that first render: mean 0.624 both, 0.001 % of pixels more than 0.1 apart (sampling noise). The image's metadata says so: `bicycles.ViewLayer.degradation` is `spill,motion_keys`. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, memory peak 3.07 GB. Against the 3 step render above (which still renders to the same bytes as before this change, `spill` only): mean 0.62433 against 0.62432, mean absolute difference 0.003, 0.4 % of pixels more than 0.1 apart, on the fur and in sampling noise. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0 with 17 motion steps and no scratch disk, its fur given 2 motion keys before they were made](docs/blender_alab_stoat_1030_ladder_early.png)

`BICYCLES_SCRATCH= ./blender.sh --render OUT.png --motion-steps 17` on 18/12/2026, same box and headroom, no scratch disk: the fur's keys at 17 motion steps would need 9.03 GB of RAM against a 5.78 GB budget, so Bicycles gave the fur 2 motion keys before making them (it needed 1.19 GB at 2) and the process never held the 17. The skin and props kept their 17 steps. `degradation` is `motion_keys`, nothing on disk, memory peak 3229 MB, all 3,936,441 strands, 32 samples, 107 s for the whole command. Mean 0.62433, the same as the 9 step render above; 0.12 % of pixels more than 25 of 255 apart from it, on the moving skin and in sampling noise. With a scratch disk the same 17 step render moves the keys' render copy to disk, so its keys fit, and steps down after the BVH build (`spill,motion_keys`, mean 0.62433). The 9 step render above, made again in this run, is the same to the byte as before this change. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 through the shot camera, rendered by Bicycles through Blender 5.2.0: left its fur as Catmull-Rom curves with 2 motion keys, right the same fur as linear curves after the degradation ladder's third rung](docs/blender_alab_stoat_1030_ladder_linear.png)

The degradation ladder's third rung, linear curves beyond a camera distance, on 18/12/2026: `BICYCLES_MEMORY_CAP_GB=3.6 ./blender.sh --render OUT.png --zoom 0` through the shot camera, on the 2-core test box with `BICYCLES_MEMORY_HEADROOM_GB=0.5`. The fur's BVH did not fit: Bicycles moved 382 MB to the scratch disk, dropped the fur to 2 motion keys, and as the BVH still did not fit, rendered all 8 of its chunks as linear curves, since from this camera linear curves sit within half a pixel of the Catmull-Rom curves everywhere on the stoat. The image says `spill,motion_keys,linear_curves`, `fur.stoat_fur.linear` 3,936,441, memory peak 2254 MB, 58 s for the whole render. Right, against the same shot under a 3.9 GB cap (left, `spill,motion_keys`, Catmull-Rom): mean 0.63671 against 0.63670, mean absolute difference 0.14 of 255, 0.024 % of pixels more than 25 of 255 apart, in sampling noise. Crops at twice the size, motion blur over a 0.5 frame shutter, 32 samples. With the closer camera of the shots above only 6 of the 8 chunks are far enough, and of the caps tried on this box (3.3 to 4.2 GB) none was low enough to need them and high enough for them to fit: up to 3.9 GB the render stops with a clean error after taking all three rungs, from 3.97 GB it renders with the first two. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030, its fur shaded with a Principled Hair BSDF by Bicycles through Blender 5.2.0](docs/blender_alab_stoat_1030_hair.png)

The same shot with the fur material's node tree changed to a Principled Hair BSDF (Chiang model, direct colouring from the groom's `strand_color`, roughness 0.4, radial roughness 0.6): `./blender.sh --render OUT.png --fur-shader hair`, 18/12/2026. The pale strand colours give near-white, glinting fur; at 32 samples the glints are still noisy. All 3,936,441 strands, motion blur, mean 0.629 (0.624 with the Principled BSDF), 151 s for the whole command on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030, its fur colour graded with RGB Curves and a Float Curve by Bicycles through Blender 5.2.0](docs/blender_alab_stoat_1030_graded.png)

The same shot with the fur colour graded in the fur material by curve nodes: an RGB Curves S curve on the groom's `strand_color`, times a Float Curve on Hair Info Intercept that darkens each strand toward its root (`./blender.sh --render OUT.png --fur-grade`, rendered again on 18/12/2026). The earlier picture here was wrong: Bicycles' fur had no Intercept then, Hair Info gave 0 everywhere and the Float Curve darkened every strand evenly. Bicycles' fur now carries Intercept, Length and Random as Blender's Cycles gives them to its own curves, so the roots darken and the tips keep their colour. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, 121 s of rendering on the 2-core test box. Mean brightness 159.5 of 255 (155.9 for the earlier, evenly darkened picture, 159.2 without the grade); 7.3 % of pixels more than 10 of 255 away from the earlier picture, all on the fur. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The ALab stoat at frame 1030 through the shot camera, rendered by Bicycles in Blender 5.2.0](docs/blender_alab_stoat_1030_shot.png)

Through the shot camera itself (`./blender.sh --render OUT.png --zoom 0`), same settings, 57 s. Only the stoat's geocache is loaded, not the lab set. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### The Blender UI

![Stock Blender 5.2.0 rendering the ALab stoat with Bicycles, the partial render shown at sample 9 of 64](docs/blender_alab_ui_progressive.png)

`./blender.sh` on 18/12/2026, then F12, 55 s into the render: the image editor shows the render as it goes (sample 9 of 64), as with Cycles. The Fur object's Bicycles Fur panel is on the right. This UI render keeps every second strand (Strand Step 2), 1,968,221 strands: with the UI and all 3.9 million strands, the 6 GB test box runs out of memory budget. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the finished Bicycles render of the ALab stoat](docs/blender_alab_ui.png)

The same render finished, 64 samples, 155 s on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the ALab stoat's fur material in the Shader Editor and the finished Bicycles render](docs/blender_alab_ui_fur_material.png)

`./blender.sh --fur-shader hair --strand-step 2`, then F12, on 18/12/2026: the fur material's node tree in the Shader Editor (Attribute `strand_color` into a Principled Hair BSDF), the finished render beside it (32 samples, every second strand, 1,968,221 strands, 2 min 26 s in the UI on the 2-core test box) and the Fur object's Material in the Bicycles Fur panel. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the ALab stoat's graded fur material, RGB Curves and Float Curve, in the Shader Editor beside the finished Bicycles render](docs/blender_alab_ui_curves.png)

`./blender.sh --fur-grade --strand-step 2 --samples 16`, then F12, on 18/12/2026: the fur material in the Shader Editor (Attribute `strand_color` through RGB Curves, Curves Info Intercept through a Float Curve, multiplied into the Principled BSDF) beside the finished render, every second strand (1,968,221), 16 samples, 68 s in the UI on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Render passes through Blender 5.2.0

![Nine render passes of the ALab stoat at frame 1030 from one multilayer EXR rendered by Bicycles through Blender 5.2.0](docs/blender_alab_stoat_1030_passes.png)

`./blender.sh --render OUT.exr --passes` on 18/12/2026: the same shot as above written as one multilayer EXR holding Combined and 16 render passes, nine of them shown here: Combined, Depth, Normal, Object Index (skin, fur and props each their own index), Diffuse Color (the fur takes the stoat's body texture at each root), Diffuse Direct, Diffuse Indirect and Glossy Direct (both times 4), Ambient Occlusion. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, 101 s of rendering on the 2-core test box. With the passes on, the Combined image is the same to the byte as the render above without them (mean 0.6243). Bicycles' metadata is in the EXR header: samples, times, memory peak 4907 MB against a budget of 5926 MB, 1503 MB at most on the scratch disk, `degradation: spill`, and 3,936,441 fur strands rendered, none dropped. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the View Layer passes of Bicycles and the finished render of the ALab stoat](docs/blender_alab_ui_passes.png)

`./blender.sh --passes --strand-step 2`, then F12, on 18/12/2026: View Layer > Passes for Bicycles (Data and Light, as for Cycles) beside the finished render, whose passes the image editor's pass menu shows. Vector is greyed out with motion blur on, as in Cycles. Every second strand (1,968,221), 32 samples, 91 s of rendering in the UI on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Cryptomatte through Blender 5.2.0

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0, beside the Cryptomatte matte of its fur](docs/blender_alab_stoat_1030_cryptomatte.png)

`./blender.sh --render OUT.exr --cryptomatte` on 18/12/2026: the same shot with Cryptomatte Object, Material and Asset (Levels 6, three RGBA passes each) in one multilayer EXR, the manifests in its header as Blender's Cycles writes them. Left, the Combined pass with the fur picked by name (`stoat_fur`) lit; right, its matte, made from the EXR by `tools/bicycles/cryptomatte_preview.py --matte stoat_fur`. All 3,936,441 strands are one Cryptomatte object, whatever the number of chunks Bicycles builds them in, and the matte follows the motion blurred strands at their edges. The Object manifest lists 247 names (each ALab mesh, the fur, the lights); the fur covers 5.3 % of the image. The Combined pass is within one 8-bit level of the render above without Cryptomatte (rounding when written). Motion blur over a 0.5 frame shutter, 32 samples, 92 s of rendering on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![The Cryptomatte Object pass of the ALab stoat, each object in a colour of its own](docs/blender_alab_stoat_1030_cryptomatte_objects.png)

The Cryptomatte Object pass of the same EXR, each name in a colour of its own mixed by coverage (`cryptomatte_preview.py` without `--matte`): the fur, the skin under it, the clothes, the goggles, the eyes and each prop apart. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with View Layer > Passes > Cryptomatte for Bicycles beside the finished render of the ALab stoat](docs/blender_alab_ui_cryptomatte.png)

`./blender.sh --cryptomatte --strand-step 2 --samples 16`, then F12, on 18/12/2026: View Layer > Passes now has Cryptomatte (Object, Material, Asset, Levels) for Bicycles, as for Cycles. Every second strand (1,968,221), 16 samples, motion blur, 79 s of rendering in the UI on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Light groups and shader AOVs through Blender 5.2.0

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0: Combined, the key and sky light groups, and the fur's strand colour and Hair Info Intercept as shader AOVs](docs/blender_alab_stoat_1030_lightgroups_aovs.png)

`./blender.sh --render OUT.exr --lightgroups --aovs` on 18/12/2026: the same shot with the key sun in light group `key` and the sky in `sky`, and the fur material writing the groom's `strand_color` and Hair Info Intercept into two shader AOVs, all in one multilayer EXR. Top: Combined, `Combined_key` (times 4) and `Combined_sky`. Bottom: the `strand_color` AOV (the stoat's body texture at each root, on the fur alone), the `intercept` AOV (0 at each strand's root, 1 at its tip) and the two light groups added up, within 0.2 % of Combined. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, 118 s of rendering on the 2-core test box. The render without light groups and AOVs, made in the same run, is the same to the byte as the first Blender render above. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with View Layer > Passes > Shader AOV and Light Groups for Bicycles beside the finished render of the ALab stoat](docs/blender_alab_ui_lightgroups_aovs.png)

`./blender.sh --lightgroups --aovs --strand-step 2 --samples 16`, then F12, on 18/12/2026: View Layer > Passes now has Shader AOV and Light Groups for Bicycles, as for Cycles (and Object and World Properties a Light Group panel each). Every second strand (1,968,221), 16 samples, motion blur, 118 s of rendering in the UI on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Shadow catcher, holdout and ray visibility through Blender 5.2.0

![The ALab stoat at frame 1030 rendered by Bicycles through Blender 5.2.0 on a transparent film, the shadows of its skin and fur caught by a shadow catcher ground, shown over grey](docs/blender_alab_stoat_1030_shadow_catcher.png)

`./blender.sh --render OUT.png --shadow-catcher` on 18/12/2026: the same shot with a ground under the stoat that is a shadow catcher, on a transparent film (Render > Film > Transparent). The image holds the stoat and, in its alpha, only the shadows that the skin, the props and all 3,936,441 fur strands cast on the ground, shown here over flat grey (the PNG itself is RGBA, transparent around the stoat). With an `.exr` the Shadow Catcher pass comes too (mean 0.988; 2 % of pixels, the shadows, under 0.8, down to 0.41 at the 1st percentile), and Combined then leaves the ground out (alpha mean 0.157). 1280x853, 32 samples, motion blur, 110 s for the whole command on a 2-core test box, the BVH build moving 382 MB to disk. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the Bicycles render of the ALab stoat over its shadow on a transparent film, and Object Properties > Visibility of the Fur object](docs/blender_alab_ui_shadow_catcher.png)

`./blender.sh --shadow-catcher --strand-step 2 --samples 16`, then F12, on 18/12/2026: the render over Blender's transparency checkerboard, the ground's shadow catcher leaving only the shadows. Object Properties > Visibility for the Fur object: Blender's own Holdout, then Shadow Catcher and Ray Visibility (Camera, Diffuse, Glossy, Transmission, Volume Scatter, Shadow) for Bicycles, as Blender's Cycles shows them; meshes and lights get them too, and Render > Film and World Properties > Ray Visibility are there for Bicycles. Every second strand (1,968,221), 16 samples, motion blur, 51 s of rendering. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### Collection instances through Blender 5.2.0

![Two ALab stoats at frame 1030 rendered by Bicycles through Blender 5.2.0, the right one a collection instance of the left one's meshes and Fur object, its fur instanced with it](docs/blender_alab_stoat_1030_instance.png)

`./blender.sh --render OUT.png --instance` on 18/12/2026 at 22:55 UTC: the stoat's meshes and its Fur object put in a collection, and a second stoat beside the first as a collection instance of it, the way a furred character is linked into a shot. Now every strand of both: the two stoats share one skin mesh per object and one fur, made once and placed twice (Bicycles' `FurProcedural` `instance_objects`), so the second stoat costs almost no memory. 7,872,882 strands in all, motion blur over a 0.5 frame shutter, 32 samples, 80 s in Bicycles and 109 s for the whole command on the 2-core test box with 6 GB and `BICYCLES_MEMORY_HEADROOM_GB=0.5`; memory peak 4.73 GB, the same as the single stoat (4.73 GB), `degradation` `spill` (1.30 GB on the scratch disk at most), no rung beyond it. Before this change, the same render stopped with a clean error after the degradation ladder's three rungs, and the picture here had every second strand. Mean 160.8 of 255. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Two ALab stoats at frame 1030 rendered by Bicycles through Blender 5.2.0 on a transparent film over a shadow catcher ground, the right one a collection instance hidden from camera rays so only its shadow shows, both sharing one fur, shown over grey](docs/blender_alab_stoat_1030_instance_unseen.png)

`./blender.sh --render OUT.png --instance --instance-unseen --shadow-catcher` on 19/12/2026: the same two stoats over a shadow catcher ground, the second stoat's instancer hidden from camera rays (Object > Visibility > Ray Visibility > Camera off), so only its shadow shows, to the right (the PNG is RGBA, shown here over grey). The Fur object and the skin have the same Visibility settings, so the fur takes its skin's at each placement and the two stoats still share one fur, placed twice, the hidden one's fur casting its shadow with its skin. 7,872,882 strands in all, motion blur over a 0.5 frame shutter, 32 samples, 103 s in Bicycles and 131 s for the whole command on the 2-core test box with 6 GB and `BICYCLES_MEMORY_HEADROOM_GB=0.5`; memory peak 4761 MB, `degradation` `spill`. Before this change, instancers whose Visibility differed got a fur each: the same command stopped with a clean error after the degradation ladder's three rungs (Embree at 2.74 GB, both furs gone linear). The plain `--instance` and single stoat renders above are the same to the pixel as before (`oiiotool --diff` passes). Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

![Stock Blender 5.2.0 with the Bicycles render of the two ALab stoats, the instancer stoat_instance selected in Object Properties](docs/blender_alab_ui_instance.png)

`./blender.sh --instance`, then F12, on 18/12/2026 at 23:07 UTC: the same two stoats, every strand, in stock Blender 5.2.0's UI under Xvfb, with the instancer `stoat_instance` selected. With Blender's UI holding more of the 6 GB, the BVH build did not fit after moving 382 MB to disk, so the shared fur stepped down to 2 motion keys (the degradation ladder's second rung) and the frame rendered in 150 s. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

### A render region in tiles through Blender 5.2.0

![The ALab stoat's leg and tail fur at frame 1030, a Render Region rendered in tiles by Bicycles through Blender 5.2.0](docs/blender_alab_stoat_1030_border.png)

`./blender.sh --render OUT.png --width 2560 --border 0.36 0.81 0.08 0.50 --crop --tile-size 512` on 18/12/2026: the same shot at 2560 pixels wide, only the Render Region around the stoat's legs and tail rendered (1152x717, cropped), in 512 pixel tiles kept on disk and read back at the end. All 3,936,441 strands, motion blur over a 0.5 frame shutter, 32 samples, 112 s of rendering on the 2-core test box. Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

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
