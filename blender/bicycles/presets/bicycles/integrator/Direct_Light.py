# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

import bpy
bicycles = bpy.context.scene.bicycles

bicycles.max_bounces = 8
bicycles.caustics_reflective = False
bicycles.caustics_refractive = False
bicycles.diffuse_bounces = 0
bicycles.glossy_bounces = 1
bicycles.transmission_bounces = 2
bicycles.volume_bounces = 0
bicycles.transparent_max_bounces = 8
bicycles.use_fast_gi = False
bicycles.ao_bounces = 1
bicycles.ao_bounces_render = 1
