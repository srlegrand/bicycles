/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "scene/fur.h"

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <sys/stat.h>
#include <numeric>
#ifdef __GLIBC__
#  include <malloc.h>
#endif

#include "bvh/bvh.h"

#include "scene/camera.h"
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

/* Groom files read (plan item 5, fur_num_groom_reads). */
static std::atomic<size_t> fur_groom_reads{0};

/* Plan item 0: the size from which a fur's chunk buffers are their own
 * mappings (file-backed or movable to disk), below the governor's spill size:
 * a chunk's buffer at one motion step is tens of MB, under the 64 MB a buffer
 * needs to move by default, and a herd holds many of them at once. */
static size_t fur_key_spill_min_size()
{
  return std::min(MemoryGovernor::instance().spill_min_size(), size_t(4) << 20);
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
  SOCKET_NODE_ARRAY(instance_objects, "Instance Objects", Object::get_node_type());
  SOCKET_STRING_ARRAY(instance_names, "Instance Names", array<ustring>());
  SOCKET_STRING_ARRAY(instance_lightgroups, "Instance Light Groups", array<ustring>());
  SOCKET_INT_ARRAY(instance_visibility, "Instance Visibility", array<int>());
  SOCKET_INT_ARRAY(instance_holdout, "Instance Holdout", array<int>());
  SOCKET_INT_ARRAY(instance_shadow_catcher, "Instance Shadow Catcher", array<int>());
  SOCKET_COLOR_ARRAY(instance_colors, "Instance Colors", array<packed_float3>());
  SOCKET_NODE(shader, "Shader", Shader::get_node_type());
  SOCKET_INT(strands_per_chunk, "Strands Per Chunk", 1000000);
  SOCKET_FLOAT(radius_scale, "Radius Scale", 1.0f);
  SOCKET_INT(pass_id, "Pass ID", -1);
  SOCKET_STRING(lightgroup, "Light Group", ustring());
  SOCKET_INT(visibility, "Visibility", -1);
  SOCKET_INT(holdout, "Holdout", -1);
  SOCKET_INT(shadow_catcher, "Shadow Catcher", -1);
  SOCKET_FLOAT(ao_distance, "AO Distance", -1.0f);
  SOCKET_INT(caustics_caster, "Caustics Caster", -1);
  SOCKET_INT(caustics_receiver, "Caustics Receiver", -1);
  SOCKET_COLOR(color, "Color", make_float3(-1.0f, -1.0f, -1.0f));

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
  binding_ = std::make_shared<FurBinding>();
  binding_->groom = std::move(groom);
  groom_from_file_ = false;
  binding_shared_ = false;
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
  fur_groom_reads++;
  groom_from_file_ = true;
  if (!loader(filepath.string(), prim_path.string(), binding_->groom, error)) {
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

/* Whether `geom` is the skin mesh, or a mesh of its own with the skin's cage:
 * the same faces, and the same vertices at every motion step. A host whose
 * copies of a skin are meshes of their own (Gaffer gives each copy of a
 * subdivision mesh its own, diced for that copy) can then place one fur on
 * all of them, the fur being made from the cage. */
static bool same_skin_cage(const Mesh *skin, const Geometry *geom)
{
  if (geom == skin) {
    return true;
  }
  if (geom == nullptr || !geom->is_mesh()) {
    return false;
  }
  const Mesh *other = static_cast<const Mesh *>(geom);
  if (other->get_use_motion_blur() != skin->get_use_motion_blur() ||
      other->get_motion_steps() != skin->get_motion_steps())
  {
    return false;
  }
  SkinSurface a, b;
  string error;
  if (!skin_surface(skin, a, error) || !skin_surface(other, b, error)) {
    return false;
  }
  if (a.P == nullptr || b.P == nullptr || a.num_verts != b.num_verts || a.P->size != b.P->size ||
      a.P->num_motion_steps() != b.P->num_motion_steps() ||
      a.P->data_sizeof() != b.P->data_sizeof() || *a.triangles != *b.triangles)
  {
    return false;
  }
  const size_t bytes = a.P->data_sizeof() * size_t(a.P->size);
  for (int step = 0; step < a.P->num_motion_steps(); step++) {
    const void *da = a.P->data(step);
    const void *db = b.P->data(step);
    if (da != db && (da == nullptr || db == nullptr || memcmp(da, db, bytes) != 0)) {
      return false;
    }
  }
  return true;
}

bool FurProcedural::bind(const SkinSurface &surface, Progress &progress)
{
  progress.set_status("Updating Fur", "Binding strands");

  const size_t num_verts = surface.num_verts;
  const array<int> &triangles = *surface.triangles;
  const size_t num_tris = triangles.size() / 3;

  string error;
  if (!binding_->groom.validate(num_verts, num_tris, error)) {
    progress.set_error("Fur: " + error);
    return false;
  }

  /* Rest skin: from the groom, or the skin's centre step. */
  const float3 *rest_verts = binding_->groom.skin_rest.empty() ? nullptr : binding_->groom.skin_rest.data();
  const packed_float3 *rest_packed = surface.P->data<packed_float3>();
  vector<float3> rest_normals;
  if (rest_verts) {
    vector<packed_float3> packed(binding_->groom.skin_rest.begin(), binding_->groom.skin_rest.end());
    compute_vertex_normals(packed.data(), num_verts, triangles, rest_normals);
  }
  else {
    compute_vertex_normals(rest_packed, num_verts, triangles, rest_normals);
  }

  const size_t num_strands = binding_->groom.num_strands();
  binding_->cv_offset.resize(num_strands + 1);
  binding_->cv_offset[0] = 0;
  for (size_t s = 0; s < num_strands; s++) {
    binding_->cv_offset[s + 1] = binding_->cv_offset[s] + size_t(binding_->groom.strand_num_cvs[s]);
  }

  /* Keep strands with a valid binding. */
  vector<int> valid;
  valid.reserve(num_strands);
  for (size_t s = 0; s < num_strands; s++) {
    const int tri = binding_->groom.root_triangle[s];
    const float2 bary = binding_->groom.root_bary[s];
    const bool ok = tri >= 0 && size_t(tri) < num_tris && bary.x >= -1e-4f && bary.y >= -1e-4f &&
                    bary.x + bary.y <= 1.0f + 1e-4f;
    if (ok) {
      valid.push_back(int(s));
    }
  }
  num_strands_dropped_ = num_strands - valid.size();
  if (num_strands_dropped_ > 0) {
    LOG_BICYCLES_WARNING << "Fur: dropped " << num_strands_dropped_
                         << " strands with a binding outside the skin.";
  }

  /* Control points in their root frame. */
  binding_->local.resize(binding_->groom.cvs.size());
  vector<float3> roots(num_strands);
  parallel_for(blocked_range<size_t>(0, valid.size(), 4096), [&](const blocked_range<size_t> &r) {
    for (size_t i = r.begin(); i < r.end(); i++) {
      const int s = valid[i];
      const RootFrame f = root_frame(rest_verts,
                                     rest_packed,
                                     rest_normals,
                                     triangles,
                                     binding_->groom.root_triangle[s],
                                     binding_->groom.root_bary[s]);
      roots[s] = f.P;
      for (size_t k = binding_->cv_offset[s]; k < binding_->cv_offset[s + 1]; k++) {
        const float3 d = binding_->groom.cvs[k] - f.P;
        binding_->local[k] = make_float3(dot(d, f.T), dot(d, f.B), dot(d, f.N));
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
  binding_->order = std::move(valid);
  std::stable_sort(
      binding_->order.begin(), binding_->order.end(), [&](const int a, const int b) { return codes[a] < codes[b]; });

  /* The rest control points are no longer needed. */
  vector<float3>().swap(binding_->groom.cvs);

  bound_num_verts_ = num_verts;
  bound_num_triangles_ = num_tris;
  binding_->num_verts = num_verts;
  binding_->num_triangles = num_tris;
  binding_->num_strands_dropped = num_strands_dropped_;
  bound_ = true;
  return true;
}

/* Plan item 5: furs that read the same groom file with the same rest skin
 * and skin triangles (copies of a character, each at its own frame) share one
 * groom read and one binding; each makes its own keys from it. Keyed by the
 * file (path, prim, device, inode, size, modification time) and the skin's
 * topology; held weakly, so the binding goes with the last fur using it. A
 * groom without a rest skin of its own binds to its skin's current pose and is
 * not shared. */
namespace {
std::mutex &fur_binding_mutex()
{
  static std::mutex m;
  return m;
}
std::map<string, std::weak_ptr<FurBinding>> &fur_binding_cache()
{
  static std::map<string, std::weak_ptr<FurBinding>> cache;
  return cache;
}
}  // namespace

size_t fur_num_groom_reads()
{
  return fur_groom_reads.load();
}

string FurProcedural::binding_key(const SkinSurface &surface) const
{
#ifdef _WIN32
  (void)surface;
  return string();
#else
  struct stat st;
  if (filepath.empty() || stat(filepath.c_str(), &st) != 0) {
    return string();
  }
  const array<int> &triangles = *surface.triangles;
  uint64_t h = 1469598103934665603ull;
  for (size_t i = 0; i < triangles.size(); i++) {
    h = (h ^ uint64_t(uint32_t(triangles[i]))) * 1099511628211ull;
  }
  return string_printf("%s\n%s\n%llu:%llu:%llu:%lld.%09ld\n%zu:%zu:%016llx",
                       filepath.c_str(),
                       prim_path.c_str(),
                       (unsigned long long)st.st_dev,
                       (unsigned long long)st.st_ino,
                       (unsigned long long)st.st_size,
                       (long long)st.st_mtim.tv_sec,
                       long(st.st_mtim.tv_nsec),
                       surface.num_verts,
                       triangles.size() / 3,
                       (unsigned long long)h);
#endif
}

bool FurProcedural::take_shared_binding(const SkinSurface &surface)
{
  const string key = binding_key(surface);
  if (key.empty()) {
    return false;
  }
  const std::lock_guard lock(fur_binding_mutex());
  auto it = fur_binding_cache().find(key);
  if (it == fur_binding_cache().end()) {
    return false;
  }
  std::shared_ptr<FurBinding> shared = it->second.lock();
  if (!shared) {
    fur_binding_cache().erase(it);
    return false;
  }
  binding_ = std::move(shared);
  groom_loaded_ = true;
  groom_from_file_ = true;
  bound_num_verts_ = binding_->num_verts;
  bound_num_triangles_ = binding_->num_triangles;
  num_strands_dropped_ = binding_->num_strands_dropped;
  bound_ = true;
  binding_shared_ = true;
  LOG_INFO << "Fur " << name << ": shares the groom " << filepath
                    << " read and bound once for every fur that reads it ("
                    << binding_->groom.num_strands() << " strands, use count "
                    << binding_.use_count() << ").";
  return true;
}

void FurProcedural::share_binding(const SkinSurface &surface)
{
  /* Only a groom read from its file: one a host gave (set_groom) may not be
   * what the file holds. */
  if (!groom_from_file_ || binding_->groom.skin_rest.empty()) {
    return;
  }
  const string key = binding_key(surface);
  if (key.empty()) {
    return;
  }
  const std::lock_guard lock(fur_binding_mutex());
  fur_binding_cache()[key] = binding_;
}

void FurProcedural::clear_chunks(Scene *scene)
{
  std::set<Object *> objects;
  std::set<Geometry *> geometry;
  for (Chunk &chunk : chunks_) {
    for (Object *object : chunk.objects) {
      objects.insert(object);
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
  placements_.clear();
  placement_names_.clear();
  placement_own_.clear();
  num_strands_rendered_ = 0;
  num_chunks_linear_ = 0;
  num_strands_linear_ = 0;
  num_strands_lod_ = 0;
}

void FurProcedural::select_strands(Chunk &chunk, const int lod_level) const
{
  const size_t stride = size_t(1) << lod_level;
  const size_t end = chunk.range_first + chunk.range_count;
  /* Positions in `binding_->order` that are multiples of the stride, so a level's
   * strands do not depend on the chunks and are among the previous level's. */
  const size_t first = (chunk.range_first + stride - 1) / stride * stride;
  chunk.stride = stride;
  chunk.first = first;
  chunk.count = first < end ? (end - first + stride - 1) / stride : 0;
  chunk.num_cvs = 0;
  for (size_t i = 0; i < chunk.count; i++) {
    chunk.num_cvs += size_t(binding_->groom.strand_num_cvs[binding_->order[first + i * stride]]);
  }
}

void FurProcedural::build_chunks(Scene *scene, const size_t num_placements)
{
  const size_t per_chunk = size_t(max(strands_per_chunk, 1000));
  const size_t num = binding_->order.size();
  const size_t num_chunks = (num + per_chunk - 1) / per_chunk;
  auto add_object = [&](Chunk &chunk) {
    Object *object = scene->create_node<Object>();
    object->set_owner(this);
    /* Every chunk carries the fur's own name, so Cryptomatte and anything
     * else keyed on object names sees one fur object, not one per chunk or
     * per instance. */
    object->name = name;
    object->set_geometry(chunk.hair);
    chunk.objects.push_back(object);
  };
  if (chunks_.size() != num_chunks) {
    clear_chunks(scene);
    chunks_.resize(num_chunks);
    for (size_t c = 0; c < num_chunks; c++) {
      Chunk &chunk = chunks_[c];
      chunk.range_first = c * per_chunk;
      chunk.range_count = std::min(per_chunk, num - chunk.range_first);
      select_strands(chunk, lod_level_);
      chunk.hair = scene->create_node<Hair>();
      chunk.hair->set_owner(this);
      chunk.hair->name = ustring(string_printf("%s_fur_%zu", name.c_str(), c));
      /* Each chunk's objects right after its Hair, so with one placement the
       * scene holds its nodes in the same order as before instances. */
      while (chunk.objects.size() < num_placements) {
        add_object(chunk);
      }
    }
  }
  /* One object per placement and chunk, every placement's sharing the chunk's
   * Hair: Cycles then builds the chunk's BVH once and instances it. */
  std::set<Object *> surplus;
  for (Chunk &chunk : chunks_) {
    while (chunk.objects.size() > num_placements) {
      surplus.insert(chunk.objects.back());
      chunk.objects.pop_back();
    }
    while (chunk.objects.size() < num_placements) {
      add_object(chunk);
    }
  }
  if (!surplus.empty()) {
    scene->delete_nodes(surplus, this);
  }
}

static bool same_param(const ParamValue &a, const ParamValue &b)
{
  return a.name() == b.name() && a.type() == b.type() && a.nvalues() == b.nvalues() &&
         a.interp() == b.interp() && a.datasize() == b.datasize() &&
         (a.datasize() == 0 || memcmp(a.data(), b.data(), a.datasize()) == 0);
}

bool FurProcedural::same_attributes(const vector<ParamValue> &a, const vector<ParamValue> &b)
{
  if (a.size() != b.size()) {
    return false;
  }
  for (size_t i = 0; i < a.size(); i++) {
    if (!same_param(a[i], b[i])) {
      return false;
    }
  }
  return true;
}

/* Parameters with a name, a later one replacing an earlier one of the same
 * name. */
static vector<ParamValue> named_attributes(const vector<ParamValue> &attributes)
{
  vector<ParamValue> named;
  named.reserve(attributes.size());
  for (const ParamValue &param : attributes) {
    if (param.name().empty()) {
      continue;
    }
    /* A later parameter of the same name replaces an earlier one. */
    auto it = std::find_if(named.begin(), named.end(), [&](const ParamValue &p) {
      return p.name() == param.name();
    });
    if (it != named.end()) {
      *it = param;
    }
    else {
      named.push_back(param);
    }
  }
  return named;
}

bool FurProcedural::set_attributes(const vector<ParamValue> &attributes)
{
  vector<ParamValue> named = named_attributes(attributes);
  if (same_attributes(named, attributes_)) {
    return false;
  }
  attributes_ = std::move(named);
  return true;
}

bool FurProcedural::set_instance_attributes(const vector<vector<ParamValue>> &attributes)
{
  vector<vector<ParamValue>> named;
  named.reserve(attributes.size());
  for (const vector<ParamValue> &list : attributes) {
    named.push_back(named_attributes(list));
  }
  bool same = named.size() == instance_attributes_.size();
  for (size_t i = 0; same && i < named.size(); i++) {
    same = same_attributes(named[i], instance_attributes_[i]);
  }
  if (same) {
    return false;
  }
  instance_attributes_ = std::move(named);
  return true;
}

const vector<ParamValue> &FurProcedural::own_attributes(const OwnSettings &own) const
{
  if (own.attributes >= 0 && size_t(own.attributes) < instance_attributes_.size()) {
    return instance_attributes_[own.attributes];
  }
  return attributes_;
}

vector<ParamValue> FurProcedural::placement_attributes(const Object *placement,
                                                       const OwnSettings &own) const
{
  const vector<ParamValue> &own_list = own_attributes(own);
  vector<ParamValue> result;
  if (placement) {
    for (const ParamValue &param : placement->attributes) {
      if (param.name().empty()) {
        continue;
      }
      const bool replaced = std::any_of(own_list.begin(),
                                        own_list.end(),
                                        [&](const ParamValue &p) { return p.name() == param.name(); });
      if (!replaced) {
        result.push_back(param);
      }
    }
  }
  result.insert(result.end(), own_list.begin(), own_list.end());
  return result;
}

FurProcedural::OwnSettings FurProcedural::own_settings(const int instance) const
{
  OwnSettings own;
  own.lightgroup = lightgroup;
  own.visibility = visibility;
  own.holdout = holdout;
  own.shadow_catcher = shadow_catcher;
  own.color = color;
  if (instance < 0) {
    return own;
  }
  const size_t i = size_t(instance);
  if (i < instance_lightgroups.size()) {
    own.lightgroup = instance_lightgroups[i];
  }
  if (i < instance_visibility.size()) {
    own.visibility = instance_visibility[i];
  }
  if (i < instance_holdout.size()) {
    own.holdout = instance_holdout[i];
  }
  if (i < instance_shadow_catcher.size()) {
    own.shadow_catcher = instance_shadow_catcher[i];
  }
  if (i < instance_colors.size()) {
    own.color = float3(instance_colors[i]);
  }
  if (i < instance_attributes_.size()) {
    own.attributes = instance;
  }
  return own;
}

uint FurProcedural::fur_visibility_at(const Object *placement, const OwnSettings &own) const
{
  if (own.visibility >= 0) {
    return uint(own.visibility) & PATH_RAY_VISIBILITY_ALL;
  }
  /* Only the ray visibility bits: a host that sets more on the skin (all bits
   * set, say) would make the fur seen by the shadow catcher's rays as well,
   * as if it were a shadow catcher. */
  return (placement ? placement->get_visibility() : uint(PATH_RAY_VISIBILITY_ALL)) &
         PATH_RAY_VISIBILITY_ALL;
}

vector<Object *> FurProcedural::find_placements(vector<ustring> *r_names,
                                                vector<OwnSettings> *r_own) const
{
  vector<Object *> placements;
  const Geometry *skin = skin_object ? skin_object->get_geometry() : nullptr;
  auto add = [&](Object *object, const ustring &object_name, const OwnSettings &own) {
    if (std::find(placements.begin(), placements.end(), object) == placements.end() &&
        fur_visibility_at(object, own) != PATH_RAY_VISIBILITY_NONE)
    {
      placements.push_back(object);
      if (r_names) {
        r_names->push_back(object_name.empty() ? name : object_name);
      }
      if (r_own) {
        r_own->push_back(own);
      }
    }
  };
  if (r_names) {
    r_names->clear();
  }
  if (r_own) {
    r_own->clear();
  }
  if (skin_object) {
    add(skin_object, name, own_settings(-1));
  }
  for (size_t i = 0; i < instance_objects.size(); i++) {
    Object *object = static_cast<Object *>(instance_objects[i]);
    if (object == nullptr) {
      continue;
    }
    if (object->get_geometry() != skin &&
        !(skin != nullptr && skin->is_mesh() &&
          same_skin_cage(static_cast<const Mesh *>(skin), object->get_geometry())))
    {
      LOG_BICYCLES_WARNING << "Fur " << name << ": instance object " << object->name
                           << " does not hold the skin object's mesh or a mesh with the same cage, no "
                              "fur there.";
      continue;
    }
    add(object, i < instance_names.size() ? instance_names[i] : ustring(), own_settings(int(i)));
  }
  return placements;
}

uint FurProcedural::fur_visibility() const
{
  return fur_visibility_at(skin_object, own_settings(-1));
}

size_t FurProcedural::follow_placements(Scene *scene)
{
  size_t moved = 0;
  for (Chunk &chunk : chunks_) {
    const size_t n = std::min(chunk.objects.size(), placements_.size());
    for (size_t k = 0; k < n; k++) {
      const Object *place = placements_[k];
      Object *object = chunk.objects[k];
      object->set_tfm(place->get_tfm());
      /* Socket array setters take over the array: hand over a copy. */
      array<Transform> motion = place->get_motion();
      object->set_motion(motion);
      if (object->tfm_is_modified() || object->motion_is_modified()) {
        object->tag_update(scene);
        moved++;
      }
    }
  }
  return moved;
}

bool FurProcedural::apply_placement_settings(Scene *scene, const size_t k, Object *object)
{
  const Object *place = placements_[k];
  const OwnSettings &own = placement_own_[k];
  object->set_visibility(fur_visibility_at(place, own));
  object->set_use_holdout(own.holdout >= 0 ? own.holdout != 0 : place->get_use_holdout());
  object->set_is_shadow_catcher(own.shadow_catcher >= 0 ? own.shadow_catcher != 0 :
                                                          place->get_is_shadow_catcher());
  if (object->is_shadow_catcher_is_modified()) {
    scene->tag_shadow_catcher_modified();
  }
  object->set_asset_name(place->get_asset_name());
  object->set_pass_id(pass_id >= 0 ? pass_id : place->get_pass_id());
  object->set_lightgroup(own.lightgroup.empty() ? place->get_lightgroup() : own.lightgroup);
  object->set_ao_distance(ao_distance >= 0.0f ? ao_distance : place->get_ao_distance());
  object->set_is_caustics_caster(caustics_caster >= 0 ? caustics_caster != 0 :
                                                        place->get_is_caustics_caster());
  object->set_is_caustics_receiver(caustics_receiver >= 0 ? caustics_receiver != 0 :
                                                            place->get_is_caustics_receiver());
  /* Object Info: the fur is part of the furred object, so Alpha and Random
   * are its skin's at this placement, Color too unless the fur has its own.
   * Before, every fur object had colour, alpha and random 0. */
  object->set_color(has_color(own.color) ? own.color : place->get_color());
  object->set_alpha(place->get_alpha());
  object->set_random_id(place->get_random_id());
  /* Texture Coordinate From Instancer: the placement's, as the fur is part of
   * the instanced furred object. */
  object->set_dupli_generated(place->get_dupli_generated());
  object->set_dupli_uv(place->get_dupli_uv());
  /* Object attributes: the skin's at this placement, then the fur's own. */
  vector<ParamValue> object_attributes = placement_attributes(place, own);
  bool attributes_changed = false;
  if (!same_attributes(object->attributes, object_attributes)) {
    object->attributes = std::move(object_attributes);
    object->tag_update(scene);
    attributes_changed = true;
  }
  return attributes_changed || object->is_modified();
}

size_t FurProcedural::follow_placement_settings(Scene *scene)
{
  size_t changed = 0;
  for (Chunk &chunk : chunks_) {
    const size_t n = std::min(chunk.objects.size(), placements_.size());
    for (size_t k = 0; k < n; k++) {
      Object *object = chunk.objects[k];
      if (apply_placement_settings(scene, k, object)) {
        object->tag_update(scene);
        changed++;
      }
    }
  }
  return changed;
}

bool FurProcedural::same_placements() const
{
  return find_placements(nullptr, nullptr) == placements_;
}

bool FurProcedural::follow_shader(Scene *scene)
{
  if (num_times_made_ == 0 || chunks_.empty() || num_strands_rendered_ == 0 ||
      host_data_released_ || keys_released_before_bvh_ || curve_key_table_dropped_ ||
      made_hair_shape_ != int(scene->params.hair_shape))
  {
    return false;
  }
  /* Hair Info is written only where the shader the fur was made with read it. */
  if (const AttributeRequestSet *requests = shader ? &shader->attributes : nullptr) {
    if ((requests->find(ATTR_STD_CURVE_INTERCEPT) && !need_intercept_) ||
        (requests->find(ATTR_STD_CURVE_LENGTH) && !need_length_) ||
        (requests->find(ATTR_STD_CURVE_RANDOM) && !need_random_))
    {
      return false;
    }
  }
  /* The shader the chunks had. Cycles packs a geometry's attributes for the
   * attributes its shaders ask for, and packs them again when a shader's
   * requests change, not when a geometry takes a shader the scene already
   * held whose requests differ (an edit back to an earlier shader in
   * GafferBicycles): Hair Info's Intercept was then read from attributes
   * packed for a shader that did not ask for it. */
  const Shader *old_shader = nullptr;
  for (const Chunk &chunk : chunks_) {
    if (chunk.hair && !chunk.hair->get_used_shaders().empty()) {
      old_shader = static_cast<const Shader *>(chunk.hair->get_used_shaders()[0]);
      break;
    }
  }
  if (shader && old_shader != shader &&
      (old_shader == nullptr || shader->attributes.modified(old_shader->attributes)))
  {
    shader->need_update_attribute = true;
    scene->geometry_manager->tag_update(scene, GeometryManager::SHADER_ATTRIBUTE_MODIFIED);
  }
  for (Chunk &chunk : chunks_) {
    Hair *hair = chunk.hair;
    if (hair == nullptr) {
      continue;
    }
    /* Socket array setters take over the array, so build one per chunk. */
    array<Node *> used_shaders;
    if (shader) {
      used_shaders.push_back_slow(shader);
    }
    hair->set_used_shaders(used_shaders);
    if (hair->used_shaders_is_modified()) {
      /* No rebuild: the curves keep their keys. Cycles packs a hair's curves
       * again only when their shader index or first key changed, not its
       * shaders: a shader the scene already held (an edit back to an earlier
       * shader in GafferBicycles) left the old one on the device. */
      hair->tag_curve_shader_modified();
      hair->tag_update(scene, false);
    }
  }
  return true;
}

static bool only_socket_modified(const Node *node, const ustring name)
{
  for (const SocketType &socket : node->type->inputs) {
    if (socket.name != name && node->socket_is_modified(socket)) {
      return false;
    }
  }
  return true;
}

void FurProcedural::generate(Scene *scene, Progress &progress)
{
  /* Plan item 6, slice 16: nothing the fur is made from changed, so its
   * chunks only take its shader (a procedural update Cycles tagged for a new
   * shader, the fur's or another object's). */
  static const ustring shader_socket("shader");
  if (make_when_tagged_ && !need_make_ && only_socket_modified(this, shader_socket) &&
      follow_shader(scene))
  {
    clear_modified();
    num_times_shader_followed_++;
    LOG_INFO << "Fur " << name << ": its chunks took its shader in place, the fur not made again.";
    return;
  }
  need_make_ = true;
  /* The fur's settings are taken from here on, so they no longer count as
   * modified, as Cycles' Alembic procedural clears its own: hosts that ask
   * whether to make the fur again (GafferBicycles) see only the edits made
   * after this. Before, a fur stayed modified once created, and GafferBicycles
   * made every fur again at every interactive edit, a camera move included. */
  clear_modified();
  /* Every path below makes the chunks again or clears them. */
  host_data_released_ = false;
  keys_released_before_bvh_ = false;
  keys_bytes_released_before_bvh_ = 0;
  if (skin_object == nullptr || skin_object->get_geometry() == nullptr ||
      !skin_object->get_geometry()->is_mesh())
  {
    /* As stock Cycles does with missing data: warn and render without fur. */
    LOG_BICYCLES_WARNING << "Fur " << name << ": no skin mesh to bind the groom to, rendering without fur.";
    clear_chunks(scene);
    return;
  }
  vector<ustring> placement_names;
  vector<OwnSettings> placement_own;
  const vector<Object *> placements = find_placements(&placement_names, &placement_own);
  if (placements.empty()) {
    /* As Blender's Cycles leaves out objects no ray sees: nothing to build. */
    LOG_INFO << "Fur " << name << " is visible to no ray, left out.";
    clear_chunks(scene);
    return;
  }
  const Mesh *skin = static_cast<const Mesh *>(skin_object->get_geometry());
  SkinSurface surface;
  string surface_error;
  if (!skin_surface(skin, surface, surface_error)) {
    LOG_BICYCLES_WARNING << "Fur " << name << ": " << surface_error << ", rendering without fur.";
    clear_chunks(scene);
    return;
  }
  if (surface.P == nullptr || surface.num_verts == 0 || surface.triangles->empty()) {
    LOG_BICYCLES_WARNING << "Fur " << name << ": the skin mesh has no faces, rendering without fur.";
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
      LOG_BICYCLES_WARNING << "Fur " << name
                           << ": the skin's topology changed and the groom was given without a file to "
                              "read it again, rendering without fur.";
      clear_chunks(scene);
      return;
    }
    groom_loaded_ = false;
    binding_ = std::make_shared<FurBinding>();
  }

  if (!bound_ && !groom_loaded_ && !take_shared_binding(surface)) {
    /* A binding of its own: never one another fur shares. */
    binding_shared_ = false;
    if (binding_.use_count() > 1) {
      binding_ = std::make_shared<FurBinding>();
    }
  }
  if (!load_groom(progress)) {
    clear_chunks(scene);
    return;
  }
  if (binding_->groom.num_strands() == 0) {
    LOG_BICYCLES_WARNING << "Fur " << name << ": the groom has no strands, rendering without fur.";
    clear_chunks(scene);
    return;
  }
  if (!bound_) {
    if (!bind(surface, progress)) {
      clear_chunks(scene);
      return;
    }
    share_binding(surface);
  }

  build_chunks(scene, placements.size());
  placements_ = placements;
  placement_names_ = placement_names;
  placement_own_ = placement_own;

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
  curve_key_table_dropped_ = false;
  /* The strands each chunk renders at the strand LOD level the ladder has
   * reached (all of them unless the rung was taken). */
  num_strands_lod_ = 0;
  for (Chunk &chunk : chunks_) {
    select_strands(chunk, lod_level_);
    num_strands_lod_ += chunk.range_count - chunk.count;
  }
  /* Strand LOD widens the strands it keeps by as much as it thins them, so
   * the fur covers about the same area of the image. */
  const float lod_width = float(size_t(1) << lod_level_);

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
  num_chunks_linear_ = 0;
  num_strands_linear_ = 0;
  /* Plan item 0: the chunks' buffers are their own mappings from a few MB up,
   * not only from the spill size: file-backed when they do not fit, else
   * movable, so the next fur (a herd's next copy) can move them to disk. */
  const SpillMinSizeScope chunk_buffers_movable(fur_key_spill_min_size());
  for (Chunk &chunk : chunks_) {
    Hair *hair = chunk.hair;
    chunk.measured = false;
    if (hair->host_keys_released) {
      /* Keys freed before the last BVH build: their attributes hold no data
       * at their old size, which resizing to the same size would keep. */
      hair->clear(true);
    }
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
        key += binding_->groom.strand_num_cvs[binding_->order[chunk.first + i * chunk.stride]];
      }
    }

    if (!binding_->groom.strand_color.empty()) {
      static const ustring color_name("strand_color");
      Attribute *attr_color = hair->attributes.find(color_name);
      if (attr_color == nullptr) {
        attr_color = hair->attributes.add(color_name, TypeColor, ATTR_ELEMENT_CURVE);
      }
      packed_float3 *color = attr_color->data_for_write<packed_float3>();
      for (size_t i = 0; i < chunk.count; i++) {
        color[i] = binding_->groom.strand_color[binding_->order[chunk.first + i * chunk.stride]];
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
          const int s = binding_->order[chunk.first + i * chunk.stride];
          const size_t first = binding_->cv_offset[s];
          const size_t n = binding_->cv_offset[s + 1] - first;
          float total = 0.0f;
          for (size_t k = 1; k < n; k++) {
            total += len(binding_->local[first + k] - binding_->local[first + k - 1]);
          }
          if (length) {
            length[i] = total;
          }
          if (intercept) {
            float *dst = intercept + first_key[i];
            float along = 0.0f;
            dst[0] = 0.0f;
            for (size_t k = 1; k < n; k++) {
              along += len(binding_->local[first + k] - binding_->local[first + k - 1]);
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
        random[i] = hash_uint2_to_float(uint(binding_->order[chunk.first + i * chunk.stride]), 0u);
      }
      a->modified = true;
    }
    else {
      hair->attributes.remove(ATTR_STD_CURVE_RANDOM);
    }

    float *radius = hair->get_radius_for_write();
    parallel_for(blocked_range<size_t>(0, chunk.count, 4096), [&](const blocked_range<size_t> &r) {
      for (size_t i = r.begin(); i < r.end(); i++) {
        const int s = binding_->order[chunk.first + i * chunk.stride];
        const size_t dst = size_t(first_key[i]);
        for (size_t k = binding_->cv_offset[s]; k < binding_->cv_offset[s + 1]; k++) {
          const float rad = binding_->groom.radius.empty() ? binding_->groom.default_radius : binding_->groom.radius[k];
          radius[dst + (k - binding_->cv_offset[s])] = rad * radius_scale * lod_width;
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
              const int s = binding_->order[chunk.first + i * chunk.stride];
              const RootFrame f = root_frame(nullptr,
                                             skin_verts,
                                             normals,
                                             triangles,
                                             binding_->groom.root_triangle[s],
                                             binding_->groom.root_bary[s]);
              const size_t dst = size_t(first_key[i]);
              for (size_t k = binding_->cv_offset[s]; k < binding_->cv_offset[s + 1]; k++) {
                const float3 l = binding_->local[k];
                keys[dst + (k - binding_->cv_offset[s])] = f.P + l.x * f.T + l.y * f.B + l.z * f.N;
              }
            }
          });
    }

    /* Degradation ladder: linear curves for the chunks far enough from the
     * camera, decided from the keys just made. */
    chunk.linear = linear_curves_ &&
                   (scene->params.hair_shape == CURVE_THICK ||
                    scene->params.hair_shape == CURVE_RIBBON) &&
                   chunk_far_enough_everywhere(chunk, scene->camera);
    const CurveShapeType shape = chunk.linear ? CURVE_THICK_LINEAR : scene->params.hair_shape;
    if (hair->curve_shape != shape) {
      /* The chunk's own BVH (one per instanced Hair) is built again in the new
       * shape: free it now, so the failed build's Embree memory is not held
       * beside the new one (the degradation ladder's linear curves rung). */
      hair->bvh.reset();
    }
    hair->curve_shape = shape;
    if (chunk.linear) {
      num_chunks_linear_++;
      num_strands_linear_ += chunk.count;
    }

    hair->tag_position_modified();
    hair->tag_radius_modified();
    hair->tag_curve_first_key_modified();
    hair->tag_curve_shader_modified();
    hair->tag_update(scene, true);

    /* Each placement's object takes that placement's transform and motion,
     * and its settings wherever the fur takes the skin's. */
    for (size_t k = 0; k < placements_.size(); k++) {
      const Object *place = placements_[k];
      Object *object = chunk.objects[k];
      object->name = placement_names_[k];
      object->set_tfm(place->get_tfm());
      /* Socket array setters take over the array: hand over a copy. */
      array<Transform> motion = place->get_motion();
      object->set_motion(motion);
      apply_placement_settings(scene, k, object);
    }

    num_strands_rendered_ += chunk.count;
  }

  if (linear_curves_) {
    LOG_BICYCLES_WARNING << "Bicycles: degradation ladder: fur " << name << " renders "
                         << num_chunks_linear_ << " of " << chunks_.size() << " chunks ("
                         << num_strands_linear_ << " of " << num_strands_rendered_
                         << " strands) as linear curves: those far enough from the camera that linear "
                            "curves stay within "
                         << fur_linear_curve_pixels() << " pixel(s) of the Catmull-Rom curves"
                         << (scene->params.hair_shape == CURVE_RIBBON ?
                        " (ribbons become round linear curves, shaded as ribbons are)." :
                        ".");
  }
  if (lod_level_ > 0) {
    LOG_BICYCLES_WARNING << "Bicycles: degradation ladder: fur " << name << " renders "
                         << num_strands_rendered_ << " of " << num_strands_rendered_ + num_strands_lod_
                         << " strands (strand LOD level " << lod_level_ << ": 1 in "
                         << (size_t(1) << lod_level_) << ", " << (size_t(1) << lod_level_)
                         << " times as wide).";
  }
  num_times_made_++;
  need_make_ = false;
  made_hair_shape_ = int(scene->params.hair_shape);
  LOG_INFO << "Fur " << name << ": " << num_strands_rendered_ << " strands in " << chunks_.size()
           << " chunks, placed " << placements_.size() << " time(s), " << num_attr_steps
           << " motion step(s)"
           << (reduce ? " (degradation ladder: shutter open and close only)." : ".");
}

size_t FurProcedural::ram_bytes_for_keys(const int attr_steps,
                                         const bool spill_usable,
                                         const int lod_level) const
{
  /* The chunks' own buffers are their own mappings from fur_key_spill_min_size()
   * up (generate holds a SpillMinSizeScope while it makes them); the scene's
   * curve key table from the governor's spill size. */
  const size_t spill_min = fur_key_spill_min_size();
  const size_t table_spill_min = MemoryGovernor::instance().spill_min_size();
  /* Bytes of one buffer that stay in RAM. Attribute buffers carry 4 bytes of
   * padding for Embree (see attribute_alloc_bytes in scene/attribute.cpp). */
  auto in_ram = [&](const size_t bytes) -> size_t {
    return (spill_usable && bytes >= spill_min) ? 0 : bytes;
  };
  const bool has_color = !binding_->groom.strand_color.empty();
  size_t total = 0;
  /* Keys and radii packed for the render (a float4 per key and step, in the
   * scene's one curve key table, see geometry_attributes.cpp), beyond what the
   * table holds for these chunks now. */
  size_t table_bytes = 0;
  for (const Chunk &built : chunks_) {
    /* The chunk's strands at `lod_level`. */
    Chunk chunk;
    chunk.range_first = built.range_first;
    chunk.range_count = built.range_count;
    select_strands(chunk, lod_level);
    const Hair *hair = built.hair;
    const bool same_size = hair->num_keys() == chunk.num_cvs &&
                           hair->num_curves() == chunk.count;
    /* Keys freed before the last BVH build are made again from nothing. */
    const bool keys_held = !hair->host_keys_released;
    const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
    /* Position steps already allocated at this size are reused. */
    const int table_steps = (same_size && attr_P != nullptr && !curve_key_table_dropped_) ?
                                attr_P->num_motion_steps() :
                                0;
    const int held_steps = keys_held ? table_steps : 0;
    const size_t step_bytes = in_ram(chunk.num_cvs * sizeof(packed_float3) + 4);
    total += size_t(std::max(attr_steps - held_steps, 0)) * step_bytes;
    /* Catmull-Rom curves and ribbons take 2 more keys per strand in the table
     * when Embree shares it (`Hair::pad_device_keys`). */
    const bool padded = embree_share_curve_keys_enabled() &&
                        hair->curve_shape != CURVE_THICK_LINEAR;
    const size_t table_keys = chunk.num_cvs + (padded ? 2 * chunk.count : 0);
    /* The table still holds keys freed from the chunk before the BVH build. */
    table_bytes += size_t(std::max(attr_steps - table_steps, 0)) * table_keys * sizeof(float4);
    if (!same_size || !keys_held) {
      total += in_ram(chunk.num_cvs * sizeof(float)); /* radius */
    }
    if (!same_size) {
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
  /* Strand LOD shrinks chunks: the scene's curve key table frees what it held
   * for them before it is packed again (device_vector::alloc), so that is room
   * for the new keys (see fit_keys_in_budget). */
  if (!curve_key_table_dropped_) {
    table_bytes = table_bytes > table_bytes_freed_ ? table_bytes - table_bytes_freed_ : 0;
  }
  return total + ((spill_usable && table_bytes >= table_spill_min) ? 0 : table_bytes);
}

bool FurProcedural::fit_keys_in_budget(const int skin_time_steps,
                                       const int skin_attr_steps,
                                       Progress &progress)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  const bool can_reduce = fur_ladder_motion_keys_allowed() && skin_time_steps > 2 &&
                          skin_attr_steps == skin_time_steps;

  /* After the ladder's strand LOD step, the chunks still hold their keys at
   * the previous level. Their buffers would be made again at the new size
   * while the old ones are held (Attribute::resize copies), and the estimate
   * below would count the new ones on top of the old: free them first. The
   * curve key table still holds what it packed from them until the scene is
   * packed again, which frees it before allocating: that is counted as room
   * for the new keys. */
  table_bytes_freed_ = 0;
  bool freed_chunks = false;
  for (Chunk &chunk : chunks_) {
    Chunk at_level;
    at_level.range_first = chunk.range_first;
    at_level.range_count = chunk.range_count;
    select_strands(at_level, lod_level_);
    Hair *hair = chunk.hair;
    if (hair == nullptr || hair->num_curves() == 0 ||
        (hair->num_curves() == at_level.count && hair->num_keys() == at_level.num_cvs))
    {
      continue;
    }
    const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
    table_bytes_freed_ += hair->num_device_keys() *
                          size_t(attr_P ? attr_P->num_motion_steps() : 1) * sizeof(float4);
    hair->clear(true);
    /* The chunk's own BVH (one per instanced Hair) is built again from the
     * new keys, as the scene's is: free it now too. */
    hair->bvh.reset();
    freed_chunks = true;
  }
  if (freed_chunks) {
    /* Give the freed keys back to the system (glibc's malloc_trim, jemalloc's
     * purge or the cleaning of TBB's caches, whichever allocator the process
     * runs on), then read the process's memory again, after the frees: the
     * governor's reading can be a few milliseconds old. */
    governor.release_free_heap();
    governor.snapshot(true);
  }

  const int steps = (motion_keys_reduced_ && can_reduce) ? 2 : skin_attr_steps;

  /* Buffers at or above the spill size go to the scratch disk when they do not
   * fit, if the scratch disk can take them all. */
  const string scratch = governor.scratch_dir();
  const size_t all_bytes = ram_bytes_for_keys(steps, false, lod_level_);
  const bool spill_usable = !scratch.empty() &&
                            spill_scratch_usable(scratch, all_bytes, nullptr);
  size_t need = ram_bytes_for_keys(steps, spill_usable, lod_level_);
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
    LOG_BICYCLES_WARNING << "Bicycles: fur " << name << " needs " << string_human_readable_size(need)
                         << " of RAM for its keys at " << steps << " motion step(s): moved "
                         << string_human_readable_size(moved) << " of other buffers to disk. "
                         << governor.describe();
  }
  if (governor.fits_in_ram(need)) {
    return true;
  }

  /* Next rung: 2 motion keys, chosen before the keys at every step are made, so
   * the fur never holds more than the budget for a moment. */
  const int final_steps = (steps > 2 && can_reduce) ? 2 : steps;
  if (steps > 2 && can_reduce) {
    const size_t need_2 = ram_bytes_for_keys(2, spill_usable, lod_level_);
    if (governor.fits_in_ram(need_2)) {
      motion_keys_reduced_ = true;
      LOG_BICYCLES_WARNING << "Bicycles: degradation ladder: fur uses 2 motion keys (shutter open and "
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

  /* Last rung, when allowed: fewer strands (strand LOD), at the fewest motion
   * keys. Linear curves cannot be chosen before the keys are made (they are
   * decided from the keys), so this comes before them here. */
  const int max_level = fur_strand_lod_max_level();
  for (int level = lod_level_ + 1; level <= max_level; level++) {
    const size_t need_lod = ram_bytes_for_keys(final_steps, spill_usable, level);
    if (governor.fits_in_ram(need_lod)) {
      if (final_steps < steps) {
        motion_keys_reduced_ = true;
      }
      LOG_BICYCLES_WARNING << "Bicycles: degradation ladder: fur " << name << " renders 1 in "
                           << (size_t(1) << level) << " strands (strand LOD level " << level
                           << ") at " << final_steps
                           << " motion key(s), chosen before its keys were made: they need "
                           << string_human_readable_size(need) << " of RAM"
                           << " at strand LOD level " << lod_level_ << " and "
                           << string_human_readable_size(need_lod) << " at level " << level << ". "
                           << governor.describe();
      lod_level_ = level;
      return true;
    }
    need = need_lod;
  }

  const string message = string_printf(
      "Fur %s: its strands need %s of RAM at %d motion key(s)%s, more than the memory budget "
      "leaves%s. %s",
      name.c_str(),
      string_human_readable_size(need).c_str(),
      final_steps,
      max_level > lod_level_ ?
          string_printf(" and strand LOD level %d (1 in %zu strands)",
                        max_level,
                        size_t(1) << max_level)
              .c_str() :
          "",
      (moved == 0 && !not_moved.empty()) ? (", and nothing could move to disk: " + not_moved).c_str() :
                                           "",
      (governor.describe() + " " + fur_ladder_kept_picture_note()).c_str());
  LOG_ERROR << message;
  progress.set_error(message);
  return false;
}

bool FurProcedural::can_reduce_motion_keys() const
{
  if (!fur_ladder_motion_keys_allowed() || motion_keys_reduced_ || skin_object == nullptr ||
      skin_object->get_geometry() == nullptr ||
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
  drop_chunk_bvhs();
  tag_modified();
  return true;
}

void FurProcedural::drop_chunk_bvhs()
{
  /* Every rung makes the fur's keys again, so each chunk's own BVH (one per
   * instanced Hair) is built again anyway. Until then it holds the failed
   * build's Embree memory, which the fur's estimate of the room its new keys
   * need would count, and which cannot move to disk: free it now. */
  for (Chunk &chunk : chunks_) {
    if (chunk.hair != nullptr) {
      chunk.hair->bvh.reset();
    }
  }
}

/* Plan item 0 (Simon, 22/12/2026): the picture never changes on its own. The
 * degradation ladder's rungs that change the image (2 motion keys, linear
 * curves) are off unless their setting is 1; strand LOD is off unless
 * BICYCLES_STRAND_LOD_KEEP allows it. Unset, empty or 0 is off; any other
 * value than 1 warns and stays off. */
static bool ladder_opt_in(const char *variable)
{
  const char *v = getenv(variable);
  if (v == nullptr || *v == '\0' || strcmp(v, "0") == 0) {
    return false;
  }
  if (strcmp(v, "1") == 0) {
    return true;
  }
  LOG_BICYCLES_WARNING << "Bicycles: " << variable << "=" << v
                       << " is neither 0 nor 1: the rung stays off and the picture is kept.";
  return false;
}

bool fur_ladder_motion_keys_allowed()
{
  static const bool allowed = ladder_opt_in("BICYCLES_LADDER_MOTION_KEYS");
  return allowed;
}

bool fur_ladder_linear_curves_allowed()
{
  static const bool allowed = ladder_opt_in("BICYCLES_LADDER_LINEAR_CURVES");
  return allowed;
}

float fur_linear_curve_pixels()
{
  if (!fur_ladder_linear_curves_allowed()) {
    return 0.0f;
  }
  static const float pixels = []() {
    const char *v = getenv("BICYCLES_LINEAR_CURVE_PIXELS");
    if (v == nullptr || *v == '\0') {
      return 0.5f;
    }
    char *end = nullptr;
    errno = 0;
    const float f = strtof(v, &end);
    if (end == v || *end != '\0' || errno != 0 || !std::isfinite(f) || f < 0.0f || f > 1000.0f) {
      LOG_BICYCLES_WARNING << "Bicycles: BICYCLES_LINEAR_CURVE_PIXELS=" << v
                           << " is not a number of pixels from 0 to 1000, using 0.5.";
      return 0.5f;
    }
    return f;
  }();
  return pixels;
}

namespace {
/* Size of a pixel in world units, at a depth for a perspective camera. */
struct CameraPixels {
  bool ortho = false;
  float3 P = zero_float3();
  float3 dir = zero_float3();
  /* Perspective: pixel size per unit of depth. Orthographic: pixel size. */
  float size = 0.0f;
  float nearclip = 0.0f;
};
}  // namespace

/* False for cameras the rung leaves alone: panoramic and custom cameras, and
 * cameras without a valid image size or field of view. */
static bool camera_pixels(const Camera *camera, CameraPixels &r)
{
  if (camera == nullptr) {
    return false;
  }
  const int width = camera->get_full_width();
  const int height = camera->get_full_height();
  const float view_w = camera->get_viewplane_right() - camera->get_viewplane_left();
  const float view_h = camera->get_viewplane_top() - camera->get_viewplane_bottom();
  if (width <= 0 || height <= 0 || !(view_w > 0.0f) || !(view_h > 0.0f)) {
    return false;
  }
  const float screen_per_pixel = std::min(view_w / float(width), view_h / float(height));
  const Transform &m = camera->get_matrix();
  r.P = transform_get_column(&m, 3);
  const float3 dir = transform_get_column(&m, 2);
  const float dir_len = len(dir);
  if (!(dir_len > 0.0f) || !isfinite_safe(r.P)) {
    return false;
  }
  r.dir = dir / dir_len;
  r.nearclip = std::max(camera->get_nearclip(), 1e-6f);
  if (camera->get_camera_type() == CAMERA_PERSPECTIVE) {
    const float fov = camera->get_fov();
    if (!(fov > 0.0f && fov < M_PI_F)) {
      return false;
    }
    r.ortho = false;
    r.size = tanf(0.5f * fov) * screen_per_pixel;
  }
  else if (camera->get_camera_type() == CAMERA_ORTHOGRAPHIC) {
    const float scale = std::min(len(transform_get_column(&m, 0)),
                                 len(transform_get_column(&m, 1)));
    r.ortho = true;
    r.size = screen_per_pixel * scale;
  }
  else {
    return false;
  }
  return r.size > 0.0f && std::isfinite(r.size);
}

/* Catmull-Rom curve through p1 and p2 (p0 and p3 its neighbours) at t. */
static float4 catmull_rom(
    const float4 p0, const float4 p1, const float4 p2, const float4 p3, const float t)
{
  const float t2 = t * t, t3 = t2 * t;
  return 0.5f * (2.0f * p1 + (p2 - p0) * t + (2.0f * p0 - 5.0f * p1 + 4.0f * p2 - p3) * t2 +
                 (3.0f * p1 - p0 - 3.0f * p2 + p3) * t3);
}

bool FurProcedural::measure_chunk(const Chunk &chunk, BoundBox &r_bounds, float &r_deviation)
{
  const Hair *hair = chunk.hair;
  if (hair == nullptr || hair->num_curves() == 0 || hair->host_keys_released) {
    return false;
  }
  const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
  const float *radius = hair->get_radius();
  const array<int> &first_key = hair->get_curve_first_key();
  const size_t num_keys = hair->num_keys();
  if (attr_P == nullptr || radius == nullptr) {
    return false;
  }
  const int num_steps = std::max(attr_P->num_motion_steps(), 1);
  const size_t num_curves = hair->num_curves();

  /* Per block of curves: bounds (radius included) and the largest distance
   * between the Catmull-Rom curve and the line through its control points,
   * position plus radius, at t = 1/4, 1/2 and 3/4 of every segment. */
  const size_t block = 4096;
  const size_t num_blocks = (num_curves + block - 1) / block;
  vector<BoundBox> bounds(num_blocks, BoundBox::empty);
  vector<float> deviation(num_blocks, 0.0f);
  /* Isolated: this runs from BVH build tasks asking the degradation ladder for
   * a rung, under its lock, and must not pick up another build task meanwhile. */
  tbb::this_task_arena::isolate([&]() {
    parallel_for(size_t(0), num_blocks, [&](const size_t b) {
      BoundBox bb = BoundBox::empty;
      float dev = 0.0f;
      const size_t end = std::min(num_curves, (b + 1) * block);
      for (int step = 0; step < num_steps; step++) {
        const packed_float3 *keys = attr_P->data<packed_float3>(step);
        for (size_t c = b * block; c < end; c++) {
          const size_t k0 = size_t(first_key[c]);
          const size_t k1 = (c + 1 < num_curves) ? size_t(first_key[c + 1]) : num_keys;
          if (k1 <= k0 || k1 > num_keys) {
            continue;
          }
          auto key = [&](const size_t k) {
            const float3 p = keys[k];
            return make_float4(p.x, p.y, p.z, radius[k]);
          };
          for (size_t k = k0; k < k1; k++) {
            const float3 p = keys[k];
            const float r = fabsf(radius[k]);
            bb.grow(p, r);
          }
          for (size_t k = k0; k + 1 < k1; k++) {
            const float4 p0 = key(k > k0 ? k - 1 : k);
            const float4 p1 = key(k);
            const float4 p2 = key(k + 1);
            const float4 p3 = key(k + 2 < k1 ? k + 2 : k + 1);
            for (const float t : {0.25f, 0.5f, 0.75f}) {
              const float4 d = catmull_rom(p0, p1, p2, p3, t) - (p1 + (p2 - p1) * t);
              dev = std::max(dev, len(make_float3(d.x, d.y, d.z)) + fabsf(d.w));
            }
          }
        }
      }
      bounds[b] = bb;
      deviation[b] = dev;
    });
  });
  BoundBox bb = BoundBox::empty;
  float dev = 0.0f;
  for (size_t b = 0; b < num_blocks; b++) {
    bb.grow(bounds[b]);
    dev = std::max(dev, deviation[b]);
  }
  if (!bb.valid() || !std::isfinite(dev)) {
    return false;
  }
  r_bounds = bb;
  r_deviation = dev;
  return true;
}

bool FurProcedural::chunk_far_enough(const Chunk &chunk,
                                     const Transform &tfm,
                                     const Camera *camera) const
{
  const float tolerance = fur_linear_curve_pixels();
  CameraPixels pixels;
  if (!(tolerance > 0.0f) || !camera_pixels(camera, pixels)) {
    return false;
  }
  const Hair *hair = chunk.hair;
  if (hair == nullptr || hair->num_curves() == 0) {
    return false;
  }
  /* Keys freed before the BVH build (release_keys_before_bvh): what was
   * measured of them then. */
  BoundBox bb = BoundBox::empty;
  float dev = 0.0f;
  if (hair->host_keys_released) {
    if (!chunk.measured) {
      return false;
    }
    bb = chunk.measured_bounds;
    dev = chunk.measured_deviation;
  }
  else if (!measure_chunk(chunk, bb, dev)) {
    return false;
  }

  /* Into world space: the largest scale of the transform for the deviation. */
  const float scale = std::max({len(transform_get_column(&tfm, 0)),
                                len(transform_get_column(&tfm, 1)),
                                len(transform_get_column(&tfm, 2))});
  const float dev_world = dev * scale;
  float pixel = pixels.size;
  if (!pixels.ortho) {
    float depth = FLT_MAX;
    for (int i = 0; i < 8; i++) {
      const float3 corner = make_float3((i & 1) ? bb.max.x : bb.min.x,
                                        (i & 2) ? bb.max.y : bb.min.y,
                                        (i & 4) ? bb.max.z : bb.min.z);
      depth = std::min(depth, dot(transform_point(&tfm, corner) - pixels.P, pixels.dir));
    }
    /* A chunk reaching the near clip plane or behind the camera stays
     * Catmull-Rom. */
    if (!(depth > pixels.nearclip) || !std::isfinite(depth)) {
      return false;
    }
    pixel *= depth;
  }
  return dev_world <= tolerance * pixel;
}

bool FurProcedural::can_use_linear_curves(const Camera *camera) const
{
  if (linear_curves_ || chunks_.empty() || !(fur_linear_curve_pixels() > 0.0f)) {
    return false;
  }
  for (const Chunk &chunk : chunks_) {
    if (chunk.hair != nullptr &&
        (chunk.hair->curve_shape == CURVE_THICK || chunk.hair->curve_shape == CURVE_RIBBON) &&
        chunk_far_enough_everywhere(chunk, camera))
    {
      return true;
    }
  }
  return false;
}

bool FurProcedural::chunk_far_enough_everywhere(const Chunk &chunk, const Camera *camera) const
{
  /* A chunk shared by several placements is one Hair: it goes linear only when
   * it is far enough at every one of them. Measured at the placements' (the
   * skin objects') transforms, which the chunk's objects take only once the
   * fur is made: when the fur is made again after a skin moved, its objects
   * still have the transforms from before the move (before 20/12/2026 the
   * chunks were chosen there, not where the skins went). */
  const size_t n = std::min(chunk.objects.size(), placements_.size());
  if (n == 0) {
    return false;
  }
  for (size_t k = 0; k < n; k++) {
    if (!chunk_far_enough(chunk, placements_[k]->get_tfm(), camera)) {
      return false;
    }
  }
  return true;
}

bool FurProcedural::use_linear_curves(const Camera *camera)
{
  if (!can_use_linear_curves(camera)) {
    return false;
  }
  linear_curves_ = true;
  drop_chunk_bvhs();
  tag_modified();
  return true;
}

bool fur_can_use_linear_curves(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->can_use_linear_curves(scene->camera))
    {
      return true;
    }
  }
  return false;
}

bool fur_use_linear_curves(Scene *scene)
{
  bool used = false;
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      used |= static_cast<FurProcedural *>(procedural)->use_linear_curves(scene->camera);
    }
  }
  return used;
}

bool fur_linear_curves_used(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->linear_curves_used())
    {
      return true;
    }
  }
  return false;
}

std::string fur_ladder_kept_picture_note()
{
  return "The picture is kept: Bicycles does not drop motion keys, turn curves linear or drop "
         "strands to save memory unless BICYCLES_LADDER_MOTION_KEYS=1, "
         "BICYCLES_LADDER_LINEAR_CURVES=1 or BICYCLES_STRAND_LOD_KEEP allow it (each changes the "
         "image).";
}

int fur_strand_lod_max_level()
{
  static const int levels = []() {
    const char *v = getenv("BICYCLES_STRAND_LOD_KEEP");
    if (v == nullptr || *v == '\0') {
      return 0;
    }
    char *end = nullptr;
    errno = 0;
    const double keep = strtod(v, &end);
    if (end == v || *end != '\0' || errno != 0 || !std::isfinite(keep) || !(keep > 0.0) ||
        keep > 1.0)
    {
      LOG_BICYCLES_WARNING << "Bicycles: BICYCLES_STRAND_LOD_KEEP=" << v
                           << " is not a fraction of strands above 0 and at most 1, strand LOD stays off.";
      return 0;
    }
    /* Each level halves the strands: the most levels whose fraction kept is at
     * least `keep`, at most 8 (every 256th strand). */
    int level = 0;
    while (level < 8 && std::ldexp(1.0, -(level + 1)) >= keep * (1.0 - 1e-9)) {
      level++;
    }
    return level;
  }();
  return levels;
}

bool FurProcedural::can_use_strand_lod() const
{
  return !chunks_.empty() && lod_level_ < fur_strand_lod_max_level() &&
         num_strands_rendered_ > 1;
}

bool FurProcedural::use_strand_lod()
{
  if (!can_use_strand_lod()) {
    return false;
  }
  lod_level_++;
  drop_chunk_bvhs();
  tag_modified();
  return true;
}

bool fur_can_use_strand_lod(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->can_use_strand_lod())
    {
      return true;
    }
  }
  return false;
}

bool fur_use_strand_lod(Scene *scene)
{
  bool used = false;
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      used |= static_cast<FurProcedural *>(procedural)->use_strand_lod();
    }
  }
  return used;
}

bool fur_strand_lod_used(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->strand_lod_level() > 0)
    {
      return true;
    }
  }
  return false;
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
  if (!bound_ || chunks_.empty() || host_data_released_) {
    return false;
  }
  const size_t num_strands = binding_->groom.num_strands();
  r_points.assign(binding_->cv_offset[num_strands], zero_float3());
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
      const int s = binding_->order[chunk.first + i * chunk.stride];
      const size_t n = binding_->cv_offset[s + 1] - binding_->cv_offset[s];
      for (size_t k = 0; k < n; k++) {
        r_points[binding_->cv_offset[s] + k] = keys[size_t(first_key[i]) + k];
      }
      r_rendered[s] = 1;
    }
  }
  return true;
}

/* BICYCLES_KEEP_FUR_HOST_DATA=1 keeps the fur's host data in final renders,
 * in every host: a way back to the behaviour before plan item 4 without a new
 * build. */
static bool keep_fur_host_data_env()
{
  static const bool keep = []() {
    const char *v = getenv("BICYCLES_KEEP_FUR_HOST_DATA");
    return v != nullptr && v[0] != '\0' && strcmp(v, "0") != 0;
  }();
  return keep;
}

size_t FurProcedural::release_host_data()
{
  if (keep_host_data_ || host_data_released_ || chunks_.empty() || keep_fur_host_data_env()) {
    return 0;
  }
  size_t freed = 0;
  for (Chunk &chunk : chunks_) {
    Hair *hair = chunk.hair;
    if (hair == nullptr) {
      continue;
    }
    freed += hair->get_curve_first_key().size() * sizeof(int) +
             hair->get_curve_shader().size() * sizeof(int);
    for (const Attribute &attr : hair->attributes.attributes) {
      if (hair->host_keys_released &&
          (attr.std == ATTR_STD_POSITION || attr.std == ATTR_STD_RADIUS))
      {
        /* Freed before the BVH build, counted then. */
        continue;
      }
      freed += attr.data_sizeof() * size_t(attr.size) * size_t(attr.num_motion_steps());
    }
    /* Empties the arrays and the attributes, keeping the shaders, the curve
     * shape and the bounds. Clearing tags the node modified; nothing changed
     * for the render, whose device scene and BVH hold their own copies, so the
     * tags are cleared again: the next scene update must not pack or build
     * the empty chunk. */
    hair->clear(true);
    hair->clear_modified();
    hair->attributes.clear_modified();
  }
  host_data_released_ = true;
  host_bytes_released_ = freed + keys_bytes_released_before_bvh_;
  LOG_INFO << "Fur " << name << ": released " << freed / (1024 * 1024)
           << " MiB of host data, the render keeps the device scene's and the BVH's copies.";
  return freed;
}

size_t FurProcedural::release_keys_before_bvh()
{
  if (!final_render_ || keep_host_data_ || host_data_released_ || chunks_.empty() ||
      keep_fur_host_data_env() || !embree_share_curve_keys_enabled())
  {
    return 0;
  }
  const bool can_go_linear = !linear_curves_ && fur_linear_curve_pixels() > 0.0f;
  size_t freed = 0;
  size_t num_released = 0;
  for (Chunk &chunk : chunks_) {
    Hair *hair = chunk.hair;
    /* Only keys the BVH build reads from the curve key table: the table was
     * filled before the build (`device_keys`), and the hair's layout is the
     * one Embree shares (see BVHEmbree::set_curve_vertex_buffer). */
    if (hair == nullptr || hair->host_keys_released || hair->num_curves() == 0 ||
        hair->device_keys == nullptr || !hair->is_traceable() ||
        !(hair->curve_shape == CURVE_THICK_LINEAR || hair->pad_device_keys))
    {
      continue;
    }
    Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
    Attribute *attr_R = hair->attributes.find(ATTR_STD_RADIUS);
    if (attr_P == nullptr || attr_R == nullptr) {
      continue;
    }
    /* The bounds hold from here on (Hair::compute_bounds keeps them), and the
     * linear curves rung, which the BVH build may ask for, reads what is
     * measured here. */
    hair->compute_bounds();
    if (can_go_linear && hair->curve_shape != CURVE_THICK_LINEAR) {
      chunk.measured = measure_chunk(
          chunk, chunk.measured_bounds, chunk.measured_deviation);
    }
    freed += attr_P->data_sizeof() * size_t(attr_P->size) * size_t(attr_P->num_motion_steps());
    freed += attr_R->data_sizeof() * size_t(attr_R->size) * size_t(attr_R->num_motion_steps());
    attr_P->release_buffers();
    attr_R->release_buffers();
    /* The table holds them: filling it again after the BVH build must not
     * read them. */
    attr_P->modified = false;
    attr_R->modified = false;
    hair->host_keys_released = true;
    num_released++;
  }
  if (num_released == 0) {
    return 0;
  }
  keys_released_before_bvh_ = true;
  keys_bytes_released_before_bvh_ += freed;
  LOG_INFO << "Fur " << name << ": freed " << string_human_readable_size(freed)
           << " of keys in " << num_released
           << " chunks before the BVH build, which reads them from the curve key table.";
  return freed;
}

bool fur_keys_released_before_bvh(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->keys_released_before_bvh())
    {
      return true;
    }
  }
  return false;
}

void fur_note_curve_key_table_dropped(Scene *scene)
{
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      static_cast<FurProcedural *>(procedural)->note_curve_key_table_dropped();
    }
  }
}

void fur_set_final_render(Scene *scene, const bool final_render)
{
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      static_cast<FurProcedural *>(procedural)->set_final_render(final_render);
    }
  }
}

size_t fur_release_keys_before_bvh(Scene *scene)
{
  size_t freed = 0;
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      freed += static_cast<FurProcedural *>(procedural)->release_keys_before_bvh();
    }
  }
  if (freed > 0) {
    /* Keys under the spill size sit in the allocator's heap: give that back
     * to the system, so the BVH build has the room. */
    MemoryGovernor::instance().release_free_heap();
  }
  return freed;
}

size_t fur_release_host_data(Scene *scene)
{
  size_t freed = 0;
  for (Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type()) {
      freed += static_cast<FurProcedural *>(procedural)->release_host_data();
    }
  }
  if (freed > 0) {
    /* Allocators keep freed blocks for later allocations (glibc in its heap,
     * mapped blocks too once its mapping threshold has grown past their size;
     * jemalloc in its arenas; TBB's scalable allocator, Blender's, in caches
     * that hold large blocks too): give them back, so the memory budget and
     * the farm see the release. */
    const size_t released = MemoryGovernor::instance().release_free_heap();
    LOG_INFO << "Bicycles: released fur host data, " << string_human_readable_size(released)
             << " given back to the system by "
             << memory_heap_allocator_name(memory_heap_allocator()) << ".";
  }
  return freed;
}

bool fur_chunk_keeps_bvh(const Scene *scene, const Geometry *geom)
{
  if (!geom->is_hair() || !geom->is_modified() || !geom->bvh || geom->need_update_rebuild ||
      geom->need_update_bvh_for_offset || !geom->is_instanced())
  {
    return false;
  }
  bool owned = false;
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const NodeOwner *>(procedural) == geom->get_owner())
    {
      owned = true;
      break;
    }
  }
  if (!owned) {
    return false;
  }
  static const ustring used_shaders_socket("used_shaders");
  static const ustring curve_shader_socket("curve_shader");
  for (const SocketType &socket : geom->type->inputs) {
    if (geom->socket_is_modified(socket) && socket.name != used_shaders_socket &&
        socket.name != curve_shader_socket)
    {
      return false;
    }
  }
  for (const Attribute &attr : geom->attributes.attributes) {
    if (attr.modified && (attr.std == ATTR_STD_POSITION || attr.std == ATTR_STD_RADIUS)) {
      return false;
    }
  }
  return true;
}

bool fur_host_data_released(const Scene *scene)
{
  for (const Procedural *procedural : scene->procedurals) {
    if (procedural->type == FurProcedural::get_node_type() &&
        static_cast<const FurProcedural *>(procedural)->host_data_released())
    {
      return true;
    }
  }
  return false;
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
