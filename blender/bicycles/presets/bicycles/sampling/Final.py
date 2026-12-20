# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

import bpy
bicycles = bpy.context.scene.bicycles

bicycles.use_adaptive_sampling = True
bicycles.adaptive_threshold = 0.01
bicycles.samples = 4096
