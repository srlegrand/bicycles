# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

import bpy
bicycles = bpy.context.scene.bicycles

bicycles.use_preview_adaptive_sampling = True
bicycles.preview_adaptive_threshold = 0.01
bicycles.preview_samples = 4096
