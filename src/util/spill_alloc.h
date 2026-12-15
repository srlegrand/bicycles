/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* File-backed allocations for large host buffers that do not fit the RAM budget.
 *
 * Each allocation is a shared mapping of an unlinked file in the governor's
 * scratch directory. Under memory pressure the kernel writes its pages back to
 * that file instead of killing the process. The file disappears when the
 * mapping is released or the process exits. */

#pragma once

#include <cstddef>

#include "util/defines.h"

CCL_NAMESPACE_BEGIN

/* Returns nullptr when spilling is disabled, the scratch directory is missing,
 * or the scratch disk does not have `size` plus a safety margin free. */
void *spill_alloc(size_t size);

/* True when `ptr` was returned by spill_alloc and is still live. */
bool spill_owns(const void *ptr);

/* Release a spill allocation. Does nothing for pointers it does not own. */
void spill_free(void *ptr);

CCL_NAMESPACE_END
