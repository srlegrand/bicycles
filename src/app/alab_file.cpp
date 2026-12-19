/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "app/alab_file.h"

#include <algorithm>
#include <cfloat>
#include <cstdlib>
#include <cmath>
#include <cstring>

#include "util/boundbox.h"
#include "util/tbb.h"
#include "util/transform.h"

CCL_NAMESPACE_BEGIN

/* Reader for the file alab_export.py writes. Every read is checked against the
 * file size, so a truncated or corrupt file gives an error, never a crash. */
class Reader {
 public:
  explicit Reader(const string &path)
  {
    f_ = fopen(path.c_str(), "rb");
    if (f_ == nullptr) {
      error = "cannot open " + path;
      return;
    }
    fseek(f_, 0, SEEK_END);
    size_ = uint64_t(ftell(f_));
    fseek(f_, 0, SEEK_SET);
  }
  ~Reader()
  {
    if (f_) {
      fclose(f_);
    }
  }

  bool ok() const
  {
    return error.empty();
  }

  bool bytes(void *dst, const uint64_t n)
  {
    if (!ok()) {
      return false;
    }
    if (n > size_ - pos_) {
      error = string_printf("file ends early (need %llu bytes at offset %llu, file has %llu)",
                            (unsigned long long)n,
                            (unsigned long long)pos_,
                            (unsigned long long)size_);
      return false;
    }
    if (n > 0 && fread(dst, 1, n, f_) != n) {
      error = "read error";
      return false;
    }
    pos_ += n;
    return true;
  }

  template<typename T> bool value(T &v)
  {
    return bytes(&v, sizeof(T));
  }

  /* Reads `count` items, refusing counts the rest of the file cannot hold. */
  template<typename T> bool array(vector<T> &v, const uint64_t count)
  {
    if (!ok()) {
      return false;
    }
    if (count > (size_ - pos_) / sizeof(T)) {
      error = string_printf("count %llu is larger than the rest of the file",
                            (unsigned long long)count);
      return false;
    }
    if (skip_arrays) {
      v.clear();
      if (count > 0 && fseek(f_, long(count * sizeof(T)), SEEK_CUR) != 0) {
        error = "seek error";
        return false;
      }
      pos_ += count * sizeof(T);
      return true;
    }
    v.resize(count);
    return bytes(v.data(), count * sizeof(T));
  }

  /* Header only: array() moves past the data instead of reading it. */
  bool skip_arrays = false;

  uint64_t remaining() const
  {
    return size_ - pos_;
  }

  string error;

 private:
  FILE *f_ = nullptr;
  uint64_t size_ = 0;
  uint64_t pos_ = 0;
};

bool read_file(const string &path, ExportFile &e, string &r_error, const bool header_only)
{
  Reader r(path);
  char magic[4];
  uint32_t version = 0;
  if (r.bytes(magic, 4) && memcmp(magic, "BALB", 4) != 0) {
    r_error = path + " is not an alab_export.py file";
    return false;
  }
  r.value(version);
  if (r.ok() && version != 1 && version != 2 && version != 3) {
    r_error = string_printf("unsupported file version %u", version);
    return false;
  }
  r.value(e.frame);
  r.bytes(e.cam_m, sizeof(e.cam_m));
  r.value(e.focal);
  r.value(e.h_aperture);
  r.value(e.v_aperture);
  r.value(e.near_clip);
  r.value(e.far_clip);
  uint32_t num_meshes = 0;
  r.value(num_meshes);
  if (r.ok() && num_meshes > 100000) {
    r_error = string_printf("implausible mesh count %u", num_meshes);
    return false;
  }
  e.meshes.resize(r.ok() ? num_meshes : 0);
  for (ExportMesh &m : e.meshes) {
    uint32_t name_len = 0;
    r.value(name_len);
    if (!r.ok() || name_len > 4096) {
      if (r.ok()) {
        r.error = "implausible mesh name length";
      }
      break;
    }
    m.name.resize(name_len);
    r.bytes(m.name.data(), name_len);
    r.value(m.flags);
    float c[3];
    r.bytes(c, sizeof(c));
    m.colour = make_float3(c[0], c[1], c[2]);
    uint32_t nverts = 0, ntris = 0;
    r.value(nverts);
    m.num_verts = nverts;
    r.skip_arrays = header_only;
    r.array(m.P, uint64_t(nverts) * 3);
    r.value(ntris);
    r.array(m.tris, uint64_t(ntris) * 3);
    if (!r.ok()) {
      break;
    }
    for (const int i : m.tris) {
      if (i < 0 || uint32_t(i) >= nverts) {
        r_error = "mesh " + m.name + " has a triangle index outside its vertices";
        return false;
      }
    }
  }
  uint32_t num_strands = 0;
  uint64_t num_points = 0;
  r.value(num_strands);
  r.skip_arrays = false;
  r.array(e.strand_points, num_strands);
  r.skip_arrays = header_only;
  r.value(num_points);
  e.num_points = num_points;
  r.array(e.points, num_points * 3);
  r.array(e.radius, num_points);
  r.array(e.colour, uint64_t(num_strands) * 3);
  r.array(e.root_tri, num_strands);
  r.array(e.root_bary, uint64_t(num_strands) * 2);
  e.bind_frame = e.frame;
  if (version >= 2) {
    uint32_t num_rest = 0;
    uint64_t num_reference = 0;
    r.value(e.bind_frame);
    r.value(num_rest);
    r.array(e.skin_rest, uint64_t(num_rest) * 3);
    r.value(num_reference);
    r.array(e.reference, num_reference * 3);
    if (r.ok() && num_reference != 0 && num_reference != num_points) {
      r_error = string_printf("%s: %llu reference points for %llu points",
                              path.c_str(),
                              (unsigned long long)num_reference,
                              (unsigned long long)num_points);
      return false;
    }
    if (r.ok() && num_rest != 0) {
      const ExportMesh *skin = nullptr;
      for (const ExportMesh &m : e.meshes) {
        if (m.flags & 1) {
          skin = &m;
        }
      }
      if (skin == nullptr || uint64_t(num_rest) * 3 != uint64_t(skin->num_verts) * 3) {
        r_error = string_printf("%s: rest skin has %u vertices, the skin mesh has %llu",
                                path.c_str(),
                                num_rest,
                                (unsigned long long)(skin ? skin->num_verts : 0));
        return false;
      }
    }
  }
  if (version >= 3 && r.ok()) {
    r.value(e.motion_steps);
    r.value(e.shutter);
    if (r.ok() && e.motion_steps != 0 &&
        (e.motion_steps < 3 || e.motion_steps > 129 || e.motion_steps % 2 == 0))
    {
      r_error = string_printf(
          "%s: %u motion steps (0, or odd from 3 to 129)", path.c_str(), e.motion_steps);
      return false;
    }
    if (r.ok() && e.motion_steps != 0 && !(e.shutter > 0.0f && e.shutter <= 10.0f)) {
      r_error = string_printf("%s: shutter of %g frames (more than 0, at most 10)",
                              path.c_str(),
                              double(e.shutter));
      return false;
    }
    if (r.ok() && e.motion_steps != 0) {
      r.array(e.cam_motion, uint64_t(e.motion_steps) * 16);
      e.motion_P.resize(e.meshes.size());
      for (size_t i = 0; i < e.meshes.size() && r.ok(); i++) {
        r.array(e.motion_P[i], uint64_t(e.meshes[i].num_verts) * 3 * e.motion_steps);
      }
    }
  }
  if (!r.ok()) {
    r_error = path + ": " + r.error;
    return false;
  }
  if (r.remaining() != 0) {
    r_error = string_printf("%s: %llu unexpected bytes at the end",
                            path.c_str(),
                            (unsigned long long)r.remaining());
    return false;
  }
  uint64_t total = 0;
  for (const int n : e.strand_points) {
    if (n < 0) {
      r_error = "negative point count in a strand";
      return false;
    }
    total += uint64_t(n);
  }
  if (total != num_points) {
    r_error = string_printf("strands use %llu points, file has %llu",
                            (unsigned long long)total,
                            (unsigned long long)num_points);
    return false;
  }
  return true;
}

/* Closest point on triangle (a, b, c) to p (Ericson, Real-Time Collision
 * Detection 5.1.5). Returns the squared distance; `r_uv` gets the weights of b
 * and c. */
static float closest_on_triangle(
    const float3 p, const float3 a, const float3 b, const float3 c, float2 &r_uv)
{
  const float3 ab = b - a, ac = c - a, ap = p - a;
  const float d1 = dot(ab, ap), d2 = dot(ac, ap);
  float v = 0.0f, w = 0.0f;
  if (d1 <= 0.0f && d2 <= 0.0f) {
    v = 0.0f, w = 0.0f;
  }
  else {
    const float3 bp = p - b;
    const float d3 = dot(ab, bp), d4 = dot(ac, bp);
    const float3 cp = p - c;
    const float d5 = dot(ab, cp), d6 = dot(ac, cp);
    const float vc = d1 * d4 - d3 * d2;
    const float vb = d5 * d2 - d1 * d6;
    const float va = d3 * d6 - d5 * d4;
    if (d3 >= 0.0f && d4 <= d3) {
      v = 1.0f, w = 0.0f;
    }
    else if (vc <= 0.0f && d1 >= 0.0f && d3 <= 0.0f) {
      v = d1 / (d1 - d3), w = 0.0f;
    }
    else if (d6 >= 0.0f && d5 <= d6) {
      v = 0.0f, w = 1.0f;
    }
    else if (vb <= 0.0f && d2 >= 0.0f && d6 <= 0.0f) {
      v = 0.0f, w = d2 / (d2 - d6);
    }
    else if (va <= 0.0f && (d4 - d3) >= 0.0f && (d5 - d6) >= 0.0f) {
      w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
      v = 1.0f - w;
    }
    else {
      const float denom = va + vb + vc;
      if (!(denom > 0.0f) || !std::isfinite(denom)) {
        /* Degenerate triangle: its first corner. */
        v = 0.0f, w = 0.0f;
      }
      else {
        v = vb / denom;
        w = vc / denom;
      }
    }
  }
  r_uv = make_float2(v, w);
  const float3 q = a + v * ab + w * ac;
  return len_squared(p - q);
}

/* Uniform grid of triangles, for closest-point queries. */
class TriangleGrid {
 public:
  TriangleGrid(const vector<float3> &verts, const vector<int> &tris) : verts_(verts), tris_(tris)
  {
    const size_t num_tris = tris.size() / 3;
    for (const float3 &v : verts) {
      bounds_.grow(v);
    }
    const float3 size = max(bounds_.size(), make_float3(1e-6f));
    /* About two triangles per cell. */
    const double cells = max(1.0, double(num_tris) / 2.0);
    const double cell = std::cbrt(double(size.x) * double(size.y) * double(size.z) / cells);
    for (int k = 0; k < 3; k++) {
      const float s = (&size.x)[k];
      res_[k] = std::clamp(int(std::ceil(double(s) / max(cell, 1e-12))), 1, 256);
      cell_[k] = s / float(res_[k]);
    }
    cell_min_ = min(cell_.x, min(cell_.y, cell_.z));
    const size_t num_cells = size_t(res_[0]) * size_t(res_[1]) * size_t(res_[2]);
    offsets_.assign(num_cells + 1, 0);
    auto each_cell = [&](const size_t t, auto &&fn) {
      BoundBox b = BoundBox::empty;
      for (int k = 0; k < 3; k++) {
        b.grow(verts_[size_t(tris_[t * 3 + size_t(k)])]);
      }
      const int3 lo = cell_of(b.min), hi = cell_of(b.max);
      for (int z = lo.z; z <= hi.z; z++) {
        for (int y = lo.y; y <= hi.y; y++) {
          for (int x = lo.x; x <= hi.x; x++) {
            fn(index(x, y, z));
          }
        }
      }
    };
    for (size_t t = 0; t < num_tris; t++) {
      each_cell(t, [&](const size_t c) { offsets_[c + 1]++; });
    }
    for (size_t c = 0; c < num_cells; c++) {
      offsets_[c + 1] += offsets_[c];
    }
    items_.resize(offsets_[num_cells]);
    vector<size_t> fill(offsets_.begin(), offsets_.end() - 1);
    for (size_t t = 0; t < num_tris; t++) {
      each_cell(t, [&](const size_t c) { items_[fill[c]++] = int(t); });
    }
  }

  /* Closest triangle to p, -1 when there are none. */
  int closest(const float3 p, float2 &r_uv, float &r_dist) const
  {
    int best = -1;
    float best_d2 = FLT_MAX;
    float2 best_uv = zero_float2();
    const int3 c = cell_of(p);
    const int max_ring = max(res_[0], max(res_[1], res_[2]));
    for (int ring = 0; ring <= max_ring; ring++) {
      for (int z = c.z - ring; z <= c.z + ring; z++) {
        for (int y = c.y - ring; y <= c.y + ring; y++) {
          for (int x = c.x - ring; x <= c.x + ring; x++) {
            /* Only the shell of this ring. */
            if (max(std::abs(x - c.x), max(std::abs(y - c.y), std::abs(z - c.z))) != ring) {
              continue;
            }
            if (x < 0 || y < 0 || z < 0 || x >= res_[0] || y >= res_[1] || z >= res_[2]) {
              continue;
            }
            const size_t cell = index(x, y, z);
            for (size_t i = offsets_[cell]; i < offsets_[cell + 1]; i++) {
              const size_t t = size_t(items_[i]);
              float2 uv;
              const float d2 = closest_on_triangle(p,
                                                   verts_[size_t(tris_[t * 3 + 0])],
                                                   verts_[size_t(tris_[t * 3 + 1])],
                                                   verts_[size_t(tris_[t * 3 + 2])],
                                                   uv);
              if (d2 < best_d2) {
                best_d2 = d2;
                best = int(t);
                best_uv = uv;
              }
            }
          }
        }
      }
      /* Cells beyond this ring are at least ring * cell size away. */
      if (best >= 0 && std::sqrt(best_d2) <= float(ring) * cell_min_) {
        break;
      }
    }
    r_uv = best_uv;
    r_dist = std::sqrt(best_d2);
    return best;
  }

 private:
  int3 cell_of(const float3 p) const
  {
    int r[3];
    for (int k = 0; k < 3; k++) {
      const float f = ((&p.x)[k] - (&bounds_.min.x)[k]) / (&cell_.x)[k];
      r[k] = std::clamp(std::isfinite(f) ? int(std::floor(f)) : 0, 0, res_[k] - 1);
    }
    return make_int3(r[0], r[1], r[2]);
  }
  size_t index(const int x, const int y, const int z) const
  {
    return (size_t(z) * size_t(res_[1]) + size_t(y)) * size_t(res_[0]) + size_t(x);
  }

  const vector<float3> &verts_;
  const vector<int> &tris_;
  BoundBox bounds_ = BoundBox::empty;
  int res_[3] = {1, 1, 1};
  float3 cell_ = one_float3();
  float cell_min_ = 1.0f;
  vector<size_t> offsets_;
  vector<int> items_;
};

/* Solves the 3x3 system a x = b in place (Gaussian elimination with partial
 * pivoting). Returns false for a singular matrix. */
static bool solve3(double a[3][3], double b[3][3])
{
  for (int col = 0; col < 3; col++) {
    int piv = col;
    for (int r = col + 1; r < 3; r++) {
      if (std::fabs(a[r][col]) > std::fabs(a[piv][col])) {
        piv = r;
      }
    }
    if (!(std::fabs(a[piv][col]) > 1e-300)) {
      return false;
    }
    std::swap(a[col], a[piv]);
    std::swap(b[col], b[piv]);
    for (int r = 0; r < 3; r++) {
      if (r == col) {
        continue;
      }
      const double f = a[r][col] / a[col][col];
      for (int k = 0; k < 3; k++) {
        a[r][k] -= f * a[col][k];
        b[r][k] -= f * b[col][k];
      }
    }
  }
  for (int r = 0; r < 3; r++) {
    for (int k = 0; k < 3; k++) {
      b[r][k] /= a[r][r];
    }
  }
  return true;
}

bool groom_for_skin(ExportFile &e,
                    const vector<float3> &skin_rest,
                    const vector<int> &skin_tris,
                    const int strand_step,
                    FurGroom &r_groom,
                    string &r_error)
{
  r_groom = FurGroom();
  const ExportMesh *file_skin = nullptr;
  for (const ExportMesh &m : e.meshes) {
    if (m.flags & 1) {
      file_skin = &m;
    }
  }
  if (file_skin == nullptr) {
    r_error = "the groom file has no skin mesh";
    return false;
  }
  /* The file's skin at the bind frame, in its world space. */
  const vector<float> &world = e.skin_rest.empty() ? file_skin->P : e.skin_rest;
  const size_t n = world.size() / 3;
  if (n != skin_rest.size()) {
    r_error = string_printf(
        "the groom file's skin has %zu vertices, the skin object %zu: not the same mesh",
        n,
        skin_rest.size());
    return false;
  }
  if (n < 4 || skin_tris.empty()) {
    r_error = "the skin is too small to bind to";
    return false;
  }

  /* Affine map from the skin object's space (L) to the file's world space (W),
   * least squares on centred points: W - mW = A (L - mL). */
  double mL[3] = {0, 0, 0}, mW[3] = {0, 0, 0};
  for (size_t i = 0; i < n; i++) {
    for (int k = 0; k < 3; k++) {
      mL[k] += double((&skin_rest[i].x)[k]);
      mW[k] += double(world[i * 3 + size_t(k)]);
    }
  }
  for (int k = 0; k < 3; k++) {
    mL[k] /= double(n);
    mW[k] /= double(n);
  }
  double LL[3][3] = {}, LW[3][3] = {};
  for (size_t i = 0; i < n; i++) {
    double l[3], w[3];
    for (int k = 0; k < 3; k++) {
      l[k] = double((&skin_rest[i].x)[k]) - mL[k];
      w[k] = double(world[i * 3 + size_t(k)]) - mW[k];
    }
    for (int r = 0; r < 3; r++) {
      for (int c = 0; c < 3; c++) {
        LL[r][c] += l[r] * l[c];
        LW[r][c] += l[r] * w[c];
      }
    }
  }
  /* LL At = LW, so LW becomes At (the transpose of A). */
  if (!solve3(LL, LW)) {
    r_error = "the skin is flat or degenerate, it cannot be matched to the groom file";
    return false;
  }
  double A[3][3];
  for (int r = 0; r < 3; r++) {
    for (int c = 0; c < 3; c++) {
      A[r][c] = LW[c][r];
    }
  }
  /* The skin must sit exactly where the file's skin is: same mesh, same order. */
  double max_res = 0.0;
  BoundBox wb = BoundBox::empty;
  for (size_t i = 0; i < n; i++) {
    double d2 = 0.0;
    for (int r = 0; r < 3; r++) {
      double v = mW[r];
      for (int c = 0; c < 3; c++) {
        v += A[r][c] * (double((&skin_rest[i].x)[c]) - mL[c]);
      }
      const double dv = v - double(world[i * 3 + size_t(r)]);
      d2 += dv * dv;
    }
    max_res = std::max(max_res, std::sqrt(d2));
    wb.grow(make_float3(world[i * 3 + 0], world[i * 3 + 1], world[i * 3 + 2]));
  }
  const double diag = double(len(wb.size()));
  if (!(max_res <= 1e-3 * diag)) {
    r_error = string_printf(
        "the skin object does not match the groom file's skin at its bind frame (off by %g, "
        "skin size %g): check the skin object and the bind frame",
        max_res,
        diag);
    return false;
  }
  /* World to skin space: the inverse of A. */
  double Ainv[3][3] = {{1, 0, 0}, {0, 1, 0}, {0, 0, 1}};
  double Acopy[3][3];
  memcpy(Acopy, A, sizeof(A));
  if (!solve3(Acopy, Ainv)) {
    r_error = "the skin's transform cannot be inverted";
    return false;
  }
  const double det = A[0][0] * (A[1][1] * A[2][2] - A[1][2] * A[2][1]) -
                     A[0][1] * (A[1][0] * A[2][2] - A[1][2] * A[2][0]) +
                     A[0][2] * (A[1][0] * A[2][1] - A[1][1] * A[2][0]);
  const float radius_to_local = float(1.0 / std::cbrt(std::fabs(det)));
  auto to_local = [&](const float *w) {
    double d[3] = {double(w[0]) - mW[0], double(w[1]) - mW[1], double(w[2]) - mW[2]};
    float r[3];
    for (int k = 0; k < 3; k++) {
      r[k] = float(mL[k] + Ainv[k][0] * d[0] + Ainv[k][1] * d[1] + Ainv[k][2] * d[2]);
    }
    return make_float3(r[0], r[1], r[2]);
  };

  /* Strands, in the skin's space. */
  const size_t num_strands = e.strand_points.size();
  const size_t step = size_t(max(strand_step, 1));
  const size_t keep = (num_strands + step - 1) / step;
  r_groom.strand_num_cvs.reserve(keep);
  r_groom.strand_color.reserve(e.colour.size() == num_strands * 3 ? keep : 0);
  vector<size_t> first_point;
  first_point.reserve(keep);
  size_t point = 0, kept_points = 0;
  for (size_t s = 0; s < num_strands; s++) {
    if (s % step == 0) {
      kept_points += size_t(max(e.strand_points[s], 0));
    }
  }
  r_groom.cvs.reserve(kept_points);
  r_groom.radius.reserve(kept_points);
  for (size_t s = 0; s < num_strands; s++) {
    const int np = e.strand_points[s];
    if (s % step == 0) {
      r_groom.strand_num_cvs.push_back(np);
      first_point.push_back(r_groom.cvs.size());
      for (int k = 0; k < np; k++) {
        const size_t p = point + size_t(k);
        r_groom.cvs.push_back(to_local(&e.points[p * 3]));
        r_groom.radius.push_back(e.radius[p] * radius_to_local);
      }
      if (e.colour.size() == num_strands * 3) {
        r_groom.strand_color.push_back(
            make_float3(e.colour[s * 3 + 0], e.colour[s * 3 + 1], e.colour[s * 3 + 2]));
      }
    }
    point += size_t(max(np, 0));
  }
  vector<float>().swap(e.points);
  vector<float>().swap(e.radius);
  vector<float>().swap(e.reference);

  /* Test-only binding: each root to its closest point on the host's skin. */
  const TriangleGrid grid(skin_rest, skin_tris);
  const size_t ns = r_groom.strand_num_cvs.size();
  r_groom.root_triangle.assign(ns, -1);
  r_groom.root_bary.assign(ns, zero_float2());
  vector<float> dist(ns, 0.0f);
  parallel_for(blocked_range<size_t>(0, ns, 1024), [&](const blocked_range<size_t> &r) {
    for (size_t s = r.begin(); s < r.end(); s++) {
      if (r_groom.strand_num_cvs[s] < 1) {
        continue; /* Refused by FurGroom::validate. */
      }
      float2 uv;
      float d;
      r_groom.root_triangle[s] = grid.closest(r_groom.cvs[first_point[s]], uv, d);
      r_groom.root_bary[s] = uv;
      dist[s] = d;
    }
  });
  r_groom.skin_rest = skin_rest;
  return true;
}

CCL_NAMESPACE_END
