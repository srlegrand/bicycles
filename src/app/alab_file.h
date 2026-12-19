/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* Test only: the file tools/bicycles/alab_export.py writes (one frame of an
 * ALab character with its baked fur and a closest-point binding), and a
 * closest-point binding of that fur to a skin given by a host. Shared by
 * bicycles_alabtest and the Blender addon. Not the production groom format or
 * binding schema. */

#pragma once

#include <cstdint>
#include <cstdio>

#include "scene/fur.h"

#include "util/string.h"
#include "util/types.h"
#include "util/vector.h"

CCL_NAMESPACE_BEGIN

struct ExportMesh {
  string name;
  uint32_t num_verts = 0;
  uint32_t flags = 0;
  float3 colour = zero_float3();
  vector<float> P;
  vector<int> tris;
};

struct ExportFile {
  uint32_t frame = 0;
  double cam_m[16];
  float focal = 35.0f, h_aperture = 36.0f, v_aperture = 24.0f, near_clip = 0.1f,
        far_clip = 1e5f;
  vector<ExportMesh> meshes;
  vector<int> strand_points;
  uint64_t num_points = 0;
  vector<float> points;
  vector<float> radius;
  vector<float> colour;
  vector<int> root_tri;
  vector<float> root_bary;
  /* Version 2. */
  uint32_t bind_frame = 0;
  /* Skin vertices at the bind frame. Empty: the skin mesh is the rest pose. */
  vector<float> skin_rest;
  /* Baked fur at the render frame, point for point. Empty when the bind frame
   * is the render frame. */
  vector<float> reference;
  /* Version 3: motion blur. Motion steps from shutter open to close (0, or odd
   * from 3 to 129), the shutter in frames, the camera-to-world matrix (USD row
   * vectors) at each step, and each mesh's positions at each step in
   * `motion_P`, step after step (the middle step is the mesh's own `P`). */
  uint32_t motion_steps = 0;
  float shutter = 0.0f;
  vector<double> cam_motion;
  vector<vector<float>> motion_P;
};

/* Reads a file written by alab_export.py. Every read is checked against the
 * file size: a missing, truncated or corrupt file returns false with an error,
 * never a crash. With `header_only`, the large arrays are checked against the
 * file size and skipped (left empty); counts, frames and strand sizes are read. */
bool read_file(const string &path, ExportFile &e, string &r_error, bool header_only = false);

/* Test only. Turns the fur of `e` into a groom bound to a skin given by the
 * host: `skin_rest` (the skin's vertices at the file's bind frame, in the skin
 * object's space) and `skin_tris` (the host's triangulation of it). The skin
 * must be the file's skin mesh with the same vertices in the same order; the
 * file's world space is mapped onto the skin's space by the affine transform
 * that best fits the two, and a skin that does not fit is refused. Each strand
 * root is then bound to its closest point on the host's triangles. Keeps every
 * `strand_step`th strand. Frees the file's fur as it goes. */
bool groom_for_skin(ExportFile &e,
                    const vector<float3> &skin_rest,
                    const vector<int> &skin_tris,
                    int strand_step,
                    FurGroom &r_groom,
                    string &r_error);

CCL_NAMESPACE_END
