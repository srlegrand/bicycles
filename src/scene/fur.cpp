/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "scene/fur.h"

#include <algorithm>
#include <numeric>

#include "scene/hair.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"

#include "util/boundbox.h"
#include "util/hash.h"
#include "util/log.h"
#include "util/memory_governor.h"
#include "util/progress.h"
#include "util/set.h"
#include "util/spill_alloc.h"
#include "util/tbb.h"
#include "util/transform.h"

CCL_NAMESPACE_BEGIN

/* Groom loader registry. */

static FurGroomLoader &fur_groom_loader()
{
  static FurGroomLoader loader = nullptr;
  return loader;
}

void fur_register_groom_loader(FurGroomLoader loader)
{
  fur_groom_loader() = loader;
}

bool FurGroom::validate(const size_t num_skin_verts,
                        const size_t num_skin_triangles,
                        string &r_error) const
{
  const size_t n = num_strands();
  if (root_triangle.size() != n || root_bary.size() != n) {
    r_error = string_printf("binding has %zu triangles and %zu barycentrics for %zu strands",
                            root_triangle.size(),
                            root_bary.size(),
                            n);
    return false;
  }
  size_t total = 0;
  for (const int c : strand_num_cvs) {
    if (c < 2) {
      r_error = "a strand has fewer than 2 control points";
      return false;
    }
    total += size_t(c);
  }
  if (cvs.size() != total) {
    r_error = string_printf("%zu control points given, strands need %zu", cvs.size(), total);
    return false;
  }
  if (!radius.empty() && radius.size() != total) {
    r_error = string_printf("%zu radii given for %zu control points", radius.size(), total);
    return false;
  }
  if (!strand_color.empty() && strand_color.size() != num_strands()) {
    r_error = string_printf(
        "%zu strand colours given for %zu strands", strand_color.size(), num_strands());
    return false;
  }
  if (!skin_rest.empty() && skin_rest.size() != num_skin_verts) {
    r_error = string_printf(
        "rest skin has %zu vertices, skin has %zu", skin_rest.size(), num_skin_verts);
    return false;
  }
  (void)num_skin_triangles;
  return true;
}

/* Node definition. */

NODE_DEFINE(FurProcedural)
{
  NodeType *type = NodeType::add(
      "fur_procedural", create, NodeType::NONE, Procedural::get_node_base_type());

  SOCKET_STRING(filepath, "Filepath", ustring());
  SOCKET_STRING(prim_path, "Prim Path", ustring());
  SOCKET_NODE(skin_object, "Skin Object", Object::get_node_type());
  SOCKET_NODE(shader, "Shader", Shader::get_node_type());
  SOCKET_INT(strands_per_chunk, "Strands Per Chunk", 1000000);
  SOCKET_FLOAT(radius_scale, "Radius Scale", 1.0f);
  SOCKET_INT(pass_id, "Pass ID", -1);
  SOCKET_STRING(lightgroup, "Light Group", ustring());

  return type;
}

FurProcedural::FurProcedural() : Procedural(get_node_type())
{
  skin_object = nullptr;
  shader = nullptr;
  strands_per_chunk = 1000000;
  radius_scale = 1.0f;
  pass_id = -1;
}

FurProcedural::~FurProcedural() = default;

void FurProcedural::set_groom(FurGroom &&groom)
{
  groom_ = std::move(groom);
  groom_loaded_ = true;
  bound_ = false;
  tag_modified();
}

bool FurProcedural::load_groom(Progress &progress)
{
  if (groom_loaded_) {
    return true;
  }
  FurGroomLoader loader = fur_groom_loader();
  if (filepath.empty()) {
    progress.set_error("Fur: no groom given");
    return false;
  }
  if (loader == nullptr) {
    progress.set_error("Fur: this build has no groom reader for " + string(filepath.c_str()));
    return false;
  }
  progress.set_status("Updating Fur", "Reading " + string(filepath.c_str()));
  string error;
  if (!loader(filepath.string(), prim_path.string(), groom_, error)) {
    progress.set_error("Fur: " + error);
    return false;
  }
  groom_loaded_ = true;
  bound_ = false;
  return true;
}

/* Frame at a strand root: origin, tangent, bitangent, normal. The normal is
 * interpolated from vertex normals so neighbouring triangles agree. */
struct RootFrame {
  float3 P, T, B, N;
};

static void compute_vertex_normals(const packed_float3 *verts,
                                   const size_t num_verts,
                                   const array<int> &triangles,
                                   vector<float3> &r_normals)
{
  r_normals.assign(num_verts, zero_float3());
  const size_t num_tris = triangles.size() / 3;
  for (size_t t = 0; t < num_tris; t++) {
    const int a = triangles[t * 3 + 0];
    const int b = triangles[t * 3 + 1];
    const int c = triangles[t * 3 + 2];
    const float3 pa = verts[a];
    /* Area weighted: the cross product is not normalized. */
    const float3 n = cross(float3(verts[b]) - pa, float3(verts[c]) - pa);
    r_normals[a] += n;
    r_normals[b] += n;
    r_normals[c] += n;
  }
  parallel_for(blocked_range<size_t>(0, num_verts, 16384), [&](const blocked_range<size_t> &r) {
    for (size_t i = r.begin(); i < r.end(); i++) {
      r_normals[i] = safe_normalize(r_normals[i]);
    }
  });
}

static RootFrame root_frame(const float3 *verts_or_null,
                            const packed_float3 *packed_verts,
                            const vector<float3> &normals,
                            const array<int> &triangles,
                            const int tri,
                            const float2 bary)
{
  const int a = triangles[tri * 3 + 0];
  const int b = triangles[tri * 3 + 1];
  const int c = triangles[tri * 3 + 2];
  const float3 pa = verts_or_null ? verts_or_null[a] : float3(packed_verts[a]);
  const float3 pb = verts_or_null ? verts_or_null[b] : float3(packed_verts[b]);
  const float3 pc = verts_or_null ? verts_or_null[c] : float3(packed_verts[c]);
  const float w = 1.0f - bary.x - bary.y;

  RootFrame f;
  f.P = w * pa + bary.x * pb + bary.y * pc;
  f.N = safe_normalize(w * normals[a] + bary.x * normals[b] + bary.y * normals[c]);
  if (len_squared(f.N) == 0.0f) {
    f.N = safe_normalize(cross(pb - pa, pc - pa));
  }
  /* Tangent from the first edge, made orthogonal to the normal. */
  const float3 e = pb - pa;
  f.T = safe_normalize(e - f.N * dot(f.N, e));
  if (len_squared(f.T) == 0.0f) {
    f.T = safe_normalize(cross(f.N, make_float3(0.0f, 0.0f, 1.0f)));
    if (len_squared(f.T) == 0.0f) {
      f.T = make_float3(1.0f, 0.0f, 0.0f);
    }
  }
  f.B = cross(f.N, f.T);
  return f;
}

/* 30-bit Morton code of a point in [0, 1]^3. */
static uint32_t morton_expand(uint32_t v)
{
  v = (v * 0x00010001u) & 0xFF0000FFu;
  v = (v * 0x00000101u) & 0x0F00F00Fu;
  v = (v * 0x00000011u) & 0xC30C30C3u;
  v = (v * 0x00000005u) & 0x49249249u;
  return v;
}

static uint32_t morton_code(const float3 p)
{
  const uint32_t x = uint32_t(clamp(p.x * 1024.0f, 0.0f, 1023.0f));
  const uint32_t y = uint32_t(clamp(p.y * 1024.0f, 0.0f, 1023.0f));
  const uint32_t z = uint32_t(clamp(p.z * 1024.0f, 0.0f, 1023.0f));
  return (morton_expand(x) << 2) | (morton_expand(y) << 1) | morton_expand(z);
}

/* The surface fur binds to. For a polygon mesh, its triangles and vertex
 * positions. For a subdivision mesh, its cage: the faces fanned from their
 * first corner in face order, which are the triangles Cortex's
 * MeshAlgo::triangulate makes of the same polygons, so a groom bound to the
 * polygon mesh binds the same way to it subdivided. The fur is made before
 * Cycles subdivides the mesh and carries each strand's offset from the cage in
 * its root frame, so it follows the subdivided surface as the cage deforms. */
struct SkinSurface {
  const array<int> *triangles = nullptr;
  const Attribute *P = nullptr;
  size_t num_verts = 0;
  /* Cage triangles of a subdivision mesh. */
  array<int> cage_triangles;
};

static bool skin_surface(const Mesh *skin, SkinSurface &r, string &r_error)
{
  const size_t num_faces = skin->get_num_subd_faces();
  if (skin->get_subdivision_type() == Mesh::SUBDIVISION_NONE || num_faces == 0) {
    r.triangles = &skin->get_triangles();
    r.P = skin->attributes.find(ATTR_STD_POSITION);
    r.num_verts = skin->num_verts();
    return true;
  }

  r.P = skin->subd_attributes.find(ATTR_STD_POSITION);
  r.num_verts = r.P ? size_t(r.P->size) : 0;
  const array<int> &corners = skin->get_subd_face_corners();
  const array<int> &start = skin->get_subd_start_corner();
  const array<int> &count = skin->get_subd_num_corners();
  if (start.size() < num_faces || count.size() < num_faces) {
    r_error = "the subdivision skin's face arrays are shorter than its face count";
    return false;
  }
  size_t num_tris = 0;
  for (size_t f = 0; f < num_faces; f++) {
    const int n = count[f];
    if (start[f] < 0 || n < 0 || size_t(start[f]) + size_t(n) > corners.size()) {
      r_error = string_printf("subdivision skin face %zu points outside its corners", f);
      return false;
    }
    num_tris += n >= 3 ? size_t(n - 2) : 0;
  }
  r.cage_triangles.resize(num_tris * 3);
  int *t = r.cage_triangles.data();
  for (size_t f = 0; f < num_faces; f++) {
    const int *c = corners.data() + start[f];
    for (int j = 1; j + 1 < count[f]; j++) {
      *t++ = c[0];
      *t++ = c[j];
      *t++ = c[j + 1];
    }
  }
  for (const int v : r.cage_triangles) {
    if (v < 0 || size_t(v) >= r.num_verts) {
      r_error = string_printf(
          "subdivision skin corner %d is not one of its %zu vertices", v, r.num_verts);
      return false;
    }
  }
  r.triangles = &r.cage_triangles;
  return true;
}

bool FurProcedural::bind(const SkinSurface &surface, Progress &progress)
{
  progress.set_status("Updating Fur", "Binding strands");

  const size_t num_verts = surface.num_verts;
  const array<int> &triangles = *surface.triangles;
  const size_t num_tris = triangles.size() / 3;

  string error;
  if (!groom_.validate(num_verts, num_tris, error)) {
    progress.set_error("Fur: " + error);
    return false;
  }

  /* Rest skin: from the groom, or the skin's centre step. */
  const float3 *rest_verts = groom_.skin_rest.empty() ? nullptr : groom_.skin_rest.data();
  const packed_float3 *rest_packed = surface.P->data<packed_float3>();
  vector<float3> rest_normals;
  if (rest_verts) {
    vector<packed_float3> packed(groom_.skin_rest.begin(), groom_.skin_rest.end());
    compute_vertex_normals(packed.data(), num_verts, triangles, rest_normals);
  }
  else {
    compute_vertex_normals(rest_packed, num_verts, triangles, rest_normals);
  }

  const size_t num_strands = groom_.num_strands();
  cv_offset_.resize(num_strands + 1);
  cv_offset_[0] = 0;
  for (size_t s = 0; s < num_strands; s++) {
    cv_offset_[s + 1] = cv_offset_[s] + size_t(groom_.strand_num_cvs[s]);
  }

  /* Keep strands with a valid binding. */
  vector<int> valid;
  valid.reserve(num_strands);
  for (size_t s = 0; s < num_strands; s++) {
    const int tri = groom_.root_triangle[s];
    const float2 bary = groom_.root_bary[s];
    const bool ok = tri >= 0 && size_t(tri) < num_tris && bary.x >= -1e-4f && bary.y >= -1e-4f &&
                    bary.x + bary.y <= 1.0f + 1e-4f;
    if (ok) {
      valid.push_back(int(s));
    }
  }
  num_strands_dropped_ = num_strands - valid.size();
  if (num_strands_dropped_ > 0) {
    LOG_WARNING << "Fur: dropped " << num_strands_dropped_
                << " strands with a binding outside the skin.";
  }

  /* Control points in their root frame. */
  local_.resize(groom_.cvs.size());
  vector<float3> roots(num_strands);
  parallel_for(blocked_range<size_t>(0, valid.size(), 4096), [&](const blocked_range<size_t> &r) {
    for (size_t i = r.begin(); i < r.end(); i++) {
      const int s = valid[i];
      const RootFrame f = root_frame(rest_verts,
                                     rest_packed,
                                     rest_normals,
                                     triangles,
                                     groom_.root_triangle[s],
                                     groom_.root_bary[s]);
      roots[s] = f.P;
      for (size_t k = cv_offset_[s]; k < cv_offset_[s + 1]; k++) {
        const float3 d = groom_.cvs[k] - f.P;
        local_[k] = make_float3(dot(d, f.T), dot(d, f.B), dot(d, f.N));
      }
    }
  });

  /* Morton order of roots, so each chunk is spatially compact. */
  BoundBox bounds = BoundBox::empty;
  for (const int s : valid) {
    bounds.grow(roots[s]);
  }
  const float3 size = max(bounds.size(), make_float3(1e-6f));
  vector<uint32_t> codes(num_strands, 0);
  for (const int s : valid) {
    codes[s] = morton_code((roots[s] - bounds.min) / size);
  }
  order_ = std::move(valid);
  std::stable_sort(
      order_.begin(), order_.end(), [&](const int a, const int b) { return codes[a] < codes[b]; });

  /* The rest control points are no longer needed. */
  vector<float3>().swap(groom_.cvs);

  bound_num_verts_ = num_verts;
  bound_num_triangles_ = num_tris;
  bound_ = true;
  return true;
}

void FurProcedural::clear_chunks(Scene *scene)
{
  std::set<Object *> objects;
  std::set<Geometry *> geometry;
  for (Chunk &chunk : chunks_) {
    if (chunk.object) {
      objects.insert(chunk.object);
    }
    if (chunk.hair) {
      geometry.insert(chunk.hair);
    }
  }
  if (!objects.empty()) {
    scene->delete_nodes(objects, this);
  }
  if (!geometry.empty()) {
    scene->delete_nodes(geometry, this);
  }
  chunks_.clear();
  num_strands_rendered_ = 0;
}

void FurProcedural::build_chunks(Scene *scene)
{
  const size_t per_chunk = size_t(max(strands_per_chunk, 1000));
  const size_t num = order_.size();
  const size_t num_chunks = (num + per_chunk - 1) / per_chunk;
  if (chunks_.size() == num_chunks) {
    return;
  }
  clear_chunks(scene);
  chunks_.resize(num_chunks);
  for (size_t c = 0; c < num_chunks; c++) {
    Chunk &chunk = chunks_[c];
    chunk.first = c * per_chunk;
    chunk.count = std::min(per_chunk, num - chunk.first);
    chunk.num_cvs = 0;
    for (size_t i = chunk.first; i < chunk.first + chunk.count; i++) {
      chunk.num_cvs += size_t(groom_.strand_num_cvs[order_[i]]);
    }
    chunk.hair = scene->create_node<Hair>();
    chunk.hair->set_owner(this);
    chunk.hair->name = ustring(string_printf("%s_fur_%zu", name.c_str(), c));
    chunk.object = scene->create_node<Object>();
    chunk.object->set_owner(this);
    /* Every chunk carries the fur's own name, so Cryptomatte and anything else
     * keyed on object names sees one fur object, not one per chunk. */
    chunk.object->name = name;
    chunk.object->set_geometry(chunk.hair);
  }
}

void FurProcedural::generate(Scene *scene, Progress &progress)
{
  if (skin_object == nullptr || skin_object->get_geometry() == nullptr ||
      !skin_object->get_geometry()->is_mesh())
  {
    /* As stock Cycles does with missing data: warn and render without fur. */
    LOG_WARNING << "Fur " << name << ": no skin mesh to bind the groom to, rendering without fur.";
    clear_chunks(scene);
    return;
  }
  const Mesh *skin = static_cast<const Mesh *>(skin_object->get_geometry());
  SkinSurface surface;
  string surface_error;
  if (!skin_surface(skin, surface, surface_error)) {
    LOG_WARNING << "Fur " << name << ": " << surface_error << ", rendering without fur.";
    clear_chunks(scene);
    return;
  }
  if (surface.P == nullptr || surface.num_verts == 0 || surface.triangles->empty()) {
    LOG_WARNING << "Fur " << name << ": the skin mesh has no faces, rendering without fur.";
    clear_chunks(scene);
    return;
  }
  if (bound_ && (surface.num_verts != bound_num_verts_ ||
                 surface.triangles->size() / 3 != bound_num_triangles_))
  {
    /* The skin's topology changed since the groom was bound (an interactive
     * edit): the binding no longer fits it. A polygon skin and the same skin
     * subdivided share their triangles, so switching between them keeps it. */
    bound_ = false;
    if (filepath.empty()) {
      LOG_WARNING << "Fur " << name
                  << ": the skin's topology changed and the groom was given without a file to "
                     "read it again, rendering without fur.";
      clear_chunks(scene);
      return;
    }
    groom_loaded_ = false;
    groom_ = FurGroom();
  }

  if (!load_groom(progress)) {
    clear_chunks(scene);
    return;
  }
  if (groom_.num_strands() == 0) {
    LOG_WARNING << "Fur " << name << ": the groom has no strands, rendering without fur.";
    clear_chunks(scene);
    return;
  }
  if (!bound_ && !bind(surface, progress)) {
    clear_chunks(scene);
    return;
  }

  build_chunks(scene);

  const array<int> &triangles = *surface.triangles;
  const size_t num_verts = surface.num_verts;
  const Attribute *skin_P = surface.P;
  const bool use_motion = skin->get_use_motion_blur() && skin_P->has_motion();
  const int skin_time_steps = use_motion ? int(skin->get_motion_steps()) : 1;

  /* Hair Info, as Blender's Cycles writes it for its own curves: only what the
   * fur's shader reads. Before, none was written and Hair Info gave 0. */
  const AttributeRequestSet *requests = shader ? &shader->attributes : nullptr;
  need_intercept_ = requests && requests->find(ATTR_STD_CURVE_INTERCEPT);
  need_length_ = requests && requests->find(ATTR_STD_CURVE_LENGTH);
  need_random_ = requests && requests->find(ATTR_STD_CURVE_RANDOM);

  if (!fit_keys_in_budget(skin_time_steps, use_motion ? skin_P->num_motion_steps() : 1, progress))
  {
    clear_chunks(scene);
    return;
  }

  progress.set_status("Updating Fur", "Deforming strands");
  /* Degradation ladder: 2 keys, the skin's first and last time steps (shutter
   * open and close). Attribute step 0 of a 2 step Hair is its first time step. */
  const bool reduce = use_motion && motion_keys_reduced_ && skin_time_steps > 2 &&
                      skin_P->num_motion_steps() == skin_time_steps;
  const int motion_steps = reduce ? 2 : skin_time_steps;
  const int num_attr_steps = reduce ? 2 : (use_motion ? skin_P->num_motion_steps() : 1);
  /* The skin's attribute step for each of the fur's attribute steps. */
  vector<int> skin_step(num_attr_steps);
  for (int step = 0; step < num_attr_steps; step++) {
    skin_step[step] = reduce ? skin_P->time_step_to_attr_step(
                                   step == 0 ? 0 : skin_time_steps - 1, skin_time_steps) :
                               step;
  }

  /* Vertex normals per motion step of the skin. */
  vector<vector<float3>> step_normals(num_attr_steps);
  for (int step = 0; step < num_attr_steps; step++) {
    compute_vertex_normals(
        skin_P->data<packed_float3>(skin_step[step]), num_verts, triangles, step_normals[step]);
  }

  num_strands_rendered_ = 0;
  for (Chunk &chunk : chunks_) {
    Hair *hair = chunk.hair;
    /* Socket array setters take over the array, so build one per chunk. */
    array<Node *> used_shaders;
    if (shader) {
      used_shaders.push_back_slow(shader);
    }
    hair->set_used_shaders(used_shaders);
    hair->set_use_motion_blur(use_motion);
    hair->set_motion_steps(motion_steps);
    hair->curve_shape = scene->params.hair_shape;
    hair->resize_curves(int(chunk.count), int(chunk.num_cvs));

    Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
    if (use_motion) {
      attr_P->add_motion(hair);
    }
    else {
      attr_P->remove_motion();
    }

    /* First key of each curve in this chunk. */
    int *first_key = hair->get_curve_first_key().data();
    int *curve_shader = hair->get_curve_shader().data();
    {
      int key = 0;
      for (size_t i = 0; i < chunk.count; i++) {
        first_key[i] = key;
        curve_shader[i] = 0;
        key += groom_.strand_num_cvs[order_[chunk.first + i]];
      }
    }

    if (!groom_.strand_color.empty()) {
      static const ustring color_name("strand_color");
      Attribute *attr_color = hair->attributes.find(color_name);
      if (attr_color == nullptr) {
        attr_color = hair->attributes.add(color_name, TypeColor, ATTR_ELEMENT_CURVE);
      }
      packed_float3 *color = attr_color->data_for_write<packed_float3>();
      for (size_t i = 0; i < chunk.count; i++) {
        color[i] = groom_.strand_color[order_[chunk.first + i]];
      }
      attr_color->modified = true;
    }

    /* Intercept: 0 at the root to 1 at the tip, by length along the rest
     * strand (the deformation moves each strand rigidly in its root frame, so
     * lengths keep). Length: the strand's length. Random: a number in [0, 1)
     * per strand, hashed from its index in the groom so it stays the same
     * whatever the chunks. */
    if (need_intercept_ || need_length_) {
      float *intercept = nullptr;
      float *length = nullptr;
      if (need_intercept_) {
        Attribute *a = hair->attributes.find(ATTR_STD_CURVE_INTERCEPT);
        a = a ? a : hair->attributes.add(ATTR_STD_CURVE_INTERCEPT);
        intercept = a->data_for_write<float>();
        a->modified = true;
      }
      if (need_length_) {
        Attribute *a = hair->attributes.find(ATTR_STD_CURVE_LENGTH);
        a = a ? a : hair->attributes.add(ATTR_STD_CURVE_LENGTH);
        length = a->data_for_write<float>();
        a->modified = true;
      }
      parallel_for(blocked_range<size_t>(0, chunk.count, 4096), [&](const blocked_range<size_t> &r) {
        for (size_t i = r.begin(); i < r.end(); i++) {
          const int s = order_[chunk.first + i];
          const size_t first = cv_offset_[s];
          const size_t n = cv_offset_[s + 1] - first;
          float total = 0.0f;
          for (size_t k = 1; k < n; k++) {
            total += len(local_[first + k] - local_[first + k - 1]);
          }
          if (length) {
            length[i] = total;
          }
          if (intercept) {
            float *dst = intercept + first_key[i];
            float along = 0.0f;
            dst[0] = 0.0f;
            for (size_t k = 1; k < n; k++) {
              along += len(local_[first + k] - local_[first + k - 1]);
              dst[k] = total > 0.0f ? along / total : 0.0f;
            }
          }
        }
      });
    }
    if (!need_intercept_) {
      hair->attributes.remove(ATTR_STD_CURVE_INTERCEPT);
    }
    if (!need_length_) {
      hair->attributes.remove(ATTR_STD_CURVE_LENGTH);
    }
    if (need_random_) {
      Attribute *a = hair->attributes.find(ATTR_STD_CURVE_RANDOM);
      a = a ? a : hair->attributes.add(ATTR_STD_CURVE_RANDOM);
      float *random = a->data_for_write<float>();
      for (size_t i = 0; i < chunk.count; i++) {
        random[i] = hash_uint2_to_float(uint(order_[chunk.first + i]), 0u);
      }
      a->modified = true;
    }
    else {
      hair->attributes.remove(ATTR_STD_CURVE_RANDOM);
    }

    float *radius = hair->get_radius_for_write();
    parallel_for(blocked_range<size_t>(0, chunk.count, 4096), [&](const blocked_range<size_t> &r) {
      for (size_t i = r.begin(); i < r.end(); i++) {
        const int s = order_[chunk.first + i];
        const size_t dst = size_t(first_key[i]);
        for (size_t k = cv_offset_[s]; k < cv_offset_[s + 1]; k++) {
          const float rad = groom_.radius.empty() ? groom_.default_radius : groom_.radius[k];
          radius[dst + (k - cv_offset_[s])] = rad * radius_scale;
        }
      }
    });

    for (int step = 0; step < num_attr_steps; step++) {
      const packed_float3 *skin_verts = skin_P->data<packed_float3>(skin_step[step]);
      const vector<float3> &normals = step_normals[step];
      packed_float3 *keys = attr_P->data_for_write<packed_float3>(step);
      parallel_for(
          blocked_range<size_t>(0, chunk.count, 4096), [&](const blocked_range<size_t> &r) {
            for (size_t i = r.begin(); i < r.end(); i++) {
              const int s = order_[chunk.first + i];
              const RootFrame f = root_frame(nullptr,
                                             skin_verts,
                                             normals,
                                             triangles,
                                             groom_.root_triangle[s],
                                             groom_.root_bary[s]);
              const size_t dst = size_t(first_key[i]);
              for (size_t k = cv_offset_[s]; k < cv_offset_[s + 1]; k++) {
                const float3 l = local_[k];
                keys[dst + (k - cv_offset_[s])] = f.P + l.x * f.T + l.y * f.B + l.z * f.N;
              }
            }
          });
    }

    hair->tag_position_modified();
    hair->tag_radius_modified();
    hair->tag_curve_first_key_modified();
    hair->tag_curve_shader_modified();
    hair->tag_update(scene, true);

    Object *object = chunk.object;
    object->set_tfm(skin_object->get_tfm());
    object->set_motion(skin_object->get_motion());
    object->set_visibility(skin_object->get_visibility());
    object->set_use_holdout(skin_object->get_use_holdout());
    object->set_asset_name(skin_object->get_asset_name());
    object->set_pass_id(pass_id >= 0 ? pass_id : skin_object->get_pass_id());
    object->set_lightgroup(lightgroup.empty() ? skin_object->get_lightgroup() : lightgroup);

    num_strands_rendered_ += chunk.count;
  }

  LOG_INFO << "Fur " << name << ": " << num_strands_rendered_ << " strands in " << chunks_.size()
           << " chunks, " << num_attr_steps << " motion step(s)"
           << (reduce ? " (degradation ladder: shutter open and close only)." : ".");
}

size_t FurProcedural::ram_bytes_for_keys(const int attr_steps, const bool spill_usable) const
{
  const size_t spill_min = MemoryGovernor::instance().spill_min_size();
  /* Bytes of one buffer that stay in RAM. Attribute buffers carry 4 bytes of
   * padding for Embree (see attribute_alloc_bytes in scene/attribute.cpp). */
  auto in_ram = [&](const size_t bytes) -> size_t {
    return (spill_usable && bytes >= spill_min) ? 0 : bytes;
  };
  const bool has_color = !groom_.strand_color.empty();
  size_t total = 0;
  /* Keys and radii packed for the render (a float4 per key and step, in the
   * scene's one curve key table, see geometry_attributes.cpp), beyond what the
   * table holds for these chunks now. */
  size_t table_bytes = 0;
  for (const Chunk &chunk : chunks_) {
    const Hair *hair = chunk.hair;
    const bool same_size = hair->num_keys() == chunk.num_cvs &&
                           hair->num_curves() == chunk.count;
    const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
    /* Position steps already allocated at this size are reused. */
    const int held_steps = (same_size && attr_P != nullptr) ? attr_P->num_motion_steps() : 0;
    const size_t step_bytes = in_ram(chunk.num_cvs * sizeof(packed_float3) + 4);
    total += size_t(std::max(attr_steps - held_steps, 0)) * step_bytes;
    table_bytes += size_t(std::max(attr_steps - held_steps, 0)) * chunk.num_cvs * sizeof(float4);
    if (!same_size) {
      total += in_ram(chunk.num_cvs * sizeof(float));       /* radius */
      total += 2 * in_ram(chunk.count * sizeof(int));       /* first key, shader */
      if (has_color) {
        total += in_ram(chunk.count * sizeof(packed_float3) + 4);
      }
    }
    /* Hair Info attributes the shader reads, when not held at this size. */
    const bool held = same_size;
    if (need_intercept_ && !(held && hair->attributes.find(ATTR_STD_CURVE_INTERCEPT))) {
      total += in_ram(chunk.num_cvs * sizeof(float) + 4);
    }
    if (need_length_ && !(held && hair->attributes.find(ATTR_STD_CURVE_LENGTH))) {
      total += in_ram(chunk.count * sizeof(float) + 4);
    }
    if (need_random_ && !(held && hair->attributes.find(ATTR_STD_CURVE_RANDOM))) {
      total += in_ram(chunk.count * sizeof(float) + 4);
    }
  }
  return total + in_ram(table_bytes);
}

bool FurProcedural::fit_keys_in_budget(const int skin_time_steps,
                                       const int skin_attr_steps,
                                       Progress &progress)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  const bool can_reduce = skin_time_steps > 2 && skin_attr_steps == skin_time_steps;
  const int steps = (motion_keys_reduced_ && can_reduce) ? 2 : skin_attr_steps;

  /* Buffers at or above the spill size go to the scratch disk when they do not
   * fit, if the scratch disk can take them all. */
  const string scratch = governor.scratch_dir();
  const size_t all_bytes = ram_bytes_for_keys(steps, false);
  const bool spill_usable = !scratch.empty() &&
                            spill_scratch_usable(scratch, all_bytes, nullptr);
  size_t need = ram_bytes_for_keys(steps, spill_usable);
  if (need == 0 || governor.fits_in_ram(need)) {
    return true;
  }

  /* First rung: move idle buffers (the skin's and other geometry's) to disk.
   * Nothing writes them while procedurals generate. */
  size_t moved = 0;
  string not_moved;
  {
    const SpillMigrationWindow window;
    moved = spill_migrate(governor.ram_shortfall(need), &not_moved);
  }
  if (moved > 0) {
    LOG_WARNING << "Bicycles: fur " << name << " needs " << string_human_readable_size(need)
                << " of RAM for its keys at " << steps << " motion step(s): moved "
                << string_human_readable_size(moved) << " of other buffers to disk. "
                << governor.describe();
  }
  if (governor.fits_in_ram(need)) {
    return true;
  }

  /* Next rung: 2 motion keys, chosen before the keys at every step are made, so
   * the fur never holds more than the budget for a moment. */
  if (steps > 2 && can_reduce) {
    const size_t need_2 = ram_bytes_for_keys(2, spill_usable);
    if (governor.fits_in_ram(need_2)) {
      motion_keys_reduced_ = true;
      LOG_WARNING << "Bicycles: degradation ladder: fur uses 2 motion keys (shutter open and "
                     "close) instead of "
                  << steps << " for " << name << ", chosen before its keys were made: they need "
                  << string_human_readable_size(need) << " of RAM at " << steps << " keys and "
                  << string_human_readable_size(need_2)
                  << " at 2, and the memory budget does not leave room for "
                  << string_human_readable_size(need) << ". " << governor.describe();
      return true;
    }
    need = need_2;
  }

  const string message = string_printf(
      "Fur %s: its strands need %s of RAM at %d motion key(s), more than the memory budget "
      "leaves%s. %s",
      name.c_str(),
      string_human_readable_size(need).c_str(),
      (steps > 2 && can_reduce) ? 2 : steps,
      (moved == 0 && !not_moved.empty()) ? (", and nothing could move to disk: " + not_moved).c_str() :
                                           "",
      governor.describe().c_str());
  LOG_ERROR << message;
  progress.set_error(message);
  return false;
}

bool FurProcedural::can_reduce_motion_keys() const
{
  if (motion_keys_reduced_ || skin_object == nullptr || skin_object->get_geometry() == nullptr ||
      !skin_object->get_geometry()->is_mesh())
  {
    return false;
  }
  const Geometry *skin = skin_object->get_geometry();
  return skin->get_use_motion_blur() && skin->get_motion_steps() > 2 && !chunks_.empty();
}

bool FurProcedural::reduce_motion_keys()
{
  if (!can_reduce_motion_keys()) {
    return false;
  }
  motion_keys_reduced_ = true;
  tag_modified();
  return true;
}

bool fur_can_reduce_motion_keys(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->can_reduce_motion_keys())
    {
      return true;
    }
  }
  return false;
}

bool fur_reduce_motion_keys(Scene *scene)
{
  bool reduced = false;
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      reduced |= static_cast<FurProcedural *>(procedural)->reduce_motion_keys();
    }
  }
  return reduced;
}

bool fur_motion_keys_reduced(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->motion_keys_reduced())
    {
      return true;
    }
  }
  return false;
}

bool FurProcedural::read_back_points(const int step,
                                     vector<float3> &r_points,
                                     vector<uint8_t> &r_rendered) const
{
  r_points.clear();
  r_rendered.clear();
  if (!bound_ || chunks_.empty()) {
    return false;
  }
  const size_t num_strands = groom_.num_strands();
  r_points.assign(cv_offset_[num_strands], zero_float3());
  r_rendered.assign(num_strands, 0);
  for (const Chunk &chunk : chunks_) {
    const Hair *hair = chunk.hair;
    if (hair == nullptr || hair->num_curves() != chunk.count || hair->num_keys() != chunk.num_cvs)
    {
      return false;
    }
    const Attribute *attr = hair->attributes.find(ATTR_STD_POSITION);
    if (attr == nullptr || step < 0 || step >= attr->num_motion_steps()) {
      return false;
    }
    const packed_float3 *keys = attr->data<packed_float3>(step);
    const int *first_key = hair->get_curve_first_key().data();
    for (size_t i = 0; i < chunk.count; i++) {
      const int s = order_[chunk.first + i];
      const size_t n = cv_offset_[s + 1] - cv_offset_[s];
      for (size_t k = 0; k < n; k++) {
        r_points[cv_offset_[s] + k] = keys[size_t(first_key[i]) + k];
      }
      r_rendered[s] = 1;
    }
  }
  return true;
}

/* Scene node creation. */

template<> FurProcedural *Scene::create_node<FurProcedural>()
{
  unique_ptr<FurProcedural> node = make_unique<FurProcedural>();
  FurProcedural *node_ptr = node.get();
  node->set_owner(this);
  procedurals.push_back(std::move(node));
  procedural_manager->tag_update();
  return node_ptr;
}

CCL_NAMESPACE_END
