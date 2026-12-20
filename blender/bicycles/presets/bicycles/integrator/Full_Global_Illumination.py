# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

import bpy
bicycles = bpy.context.scene.bicycles

bicycles.max_bounces = 32
bicycles.caustics_reflective = True
bicycles.caustics_refractive = True
bicycles.diffuse_bounces = 32
bicycles.glossy_bounces = 32
bicycles.transmission_bounces = 32
bicycles.volume_bounces = 32
bicycles.transparent_max_bounces = 32
bicycles.use_fast_gi = False
bicycles.ao_bounces = 1
bicycles.ao_bounces_render = 1
