/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* Test helper: turns a triangle skin into a subdivision mesh with the same
 * vertices, for the fur tests' `--subdiv` option. Consecutive triangles
 * (a, b, c), (a, c, d) become the quad (a, b, c, d), the rest stay triangles.
 * The quads fan back into the same two triangles in the same order, so a
 * groom bound to the triangle skin binds the same way to the subdivision one
 * (FurGroom's triangle numbering). Motion steps of the position move along. */

#pragma once

#include "scene/attribute.h"
#include "scene/camera.h"
#include "scene/mesh.h"
#include "scene/scene.h"

#include "util/vector.h"

CCL_NAMESPACE_BEGIN

inline void make_subdivision_skin(Mesh *mesh, const Mesh::SubdivisionType type)
{
  const size_t num_verts = mesh->num_verts();
  const array<int> tris = mesh->get_triangles();
  const size_t num_tris = tris.size() / 3;
  const Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
  const int num_steps = attr_P->num_motion_steps();
  vector<vector<packed_float3>> steps(num_steps);
  for (int s = 0; s < num_steps; s++) {
    const packed_float3 *P = attr_P->data<packed_float3>(s);
    steps[s].assign(P, P + num_verts);
  }

  vector<int> corners, counts;
  corners.reserve(tris.size() + num_tris);
  for (size_t t = 0; t < num_tris; t++) {
    const int *a = tris.data() + t * 3;
    if (t + 1 < num_tris && tris[(t + 1) * 3 + 0] == a[0] && tris[(t + 1) * 3 + 1] == a[2]) {
      corners.insert(corners.end(), {a[0], a[1], a[2], tris[(t + 1) * 3 + 2]});
      counts.push_back(4);
      t++;
    }
    else {
      corners.insert(corners.end(), {a[0], a[1], a[2]});
      counts.push_back(3);
    }
  }

  const bool use_motion = mesh->get_use_motion_blur();
  const uint motion_steps = mesh->get_motion_steps();
  mesh->clear(true);
  mesh->set_use_motion_blur(use_motion);
  mesh->set_motion_steps(motion_steps);
  mesh->set_subdivision_type(type);
  mesh->resize_mesh(int(num_verts), 0);
  mesh->resize_subd_faces(int(counts.size()), int(corners.size()));
  std::copy(corners.begin(), corners.end(), mesh->get_subd_face_corners().data());
  int corner = 0, ptex = 0;
  for (size_t f = 0; f < counts.size(); f++) {
    mesh->get_subd_start_corner()[f] = corner;
    mesh->get_subd_num_corners()[f] = counts[f];
    mesh->get_subd_ptex_offset()[f] = ptex;
    mesh->get_subd_shader()[f] = 0;
    mesh->get_subd_smooth()[f] = true;
    corner += counts[f];
    ptex += counts[f] == 4 ? 1 : counts[f];
  }
  mesh->tag_subd_face_corners_modified();
  mesh->tag_subd_start_corner_modified();
  mesh->tag_subd_num_corners_modified();
  mesh->tag_subd_ptex_offset_modified();
  mesh->tag_subd_shader_modified();
  mesh->tag_subd_smooth_modified();

  Attribute *subd_P = mesh->subd_attributes.add(ATTR_STD_POSITION);
  subd_P->resize(num_verts);
  if (num_steps > 1) {
    subd_P->add_motion(mesh);
  }
  for (int s = 0; s < num_steps; s++) {
    std::copy(steps[s].begin(), steps[s].end(), subd_P->data_for_write<packed_float3>(s));
  }
  std::copy(steps[0].begin(), steps[0].end(), mesh->get_position_for_write());
  mesh->tag_position_modified();
  mesh->set_subd_dicing_rate(1.0f);
  mesh->set_subd_max_level(6);
}

/* Subdivision in pixel space dices against the scene's dicing camera, which a
 * host keeps in step with the render camera (left at its defaults it sits at the
 * origin, inside the test skins, and dices them far too finely). Call after the
 * render camera is set. */
inline void match_dicing_camera(Scene *scene)
{
  for (const SocketType &socket : scene->camera->type->inputs) {
    scene->dicing_camera->set_value(socket, *scene->camera, socket);
  }
  scene->dicing_camera->compute_auto_viewplane();
}

CCL_NAMESPACE_END
