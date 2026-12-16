/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* bicycles_alabtest: renders one frame of a character exported by
 * tools/bicycles/alab_export.py (the ALab stoat) with its fur going through
 * FurProcedural.
 *
 * The binding in the file is test-only: each strand root is bound to its closest
 * point on the skin at the bind frame, and that frame is also the rest pose.
 * It is not the production binding schema.
 *
 * Files exported with a bind frame other than the render frame also carry the
 * baked fur of the render frame. --compare 1 then measures how far the fur
 * FurProcedural made by deforming the bind frame's fur sits from that baked
 * fur, and --render-reference 1 renders the baked fur instead. */

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <utility>

#ifndef _WIN32
#  include <sys/resource.h>
#endif

#include "device/device.h"
#include "scene/background.h"
#include "scene/camera.h"
#include "scene/fur.h"
#include "scene/integrator.h"
#include "scene/light.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "session/buffers.h"
#include "session/session.h"

#include "util/log.h"
#include "util/memory_governor.h"
#include "util/path.h"
#include "util/string.h"
#include "util/time.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include "app/oiio_output_driver.h"

using namespace ccl;

struct Args {
  string input;
  string output = "alab.png";
  int samples = 16;
  int width = 960;
  int chunk = 500000;
  /* Keep every Nth strand, for quick looks. */
  int strand_step = 1;
  bool no_skin = false;
  bool no_fur = false;
  double cancel_after = 0.0;
  /* Above 0: keep the shot camera's position, aim it at the centre of the skin
   * and multiply its focal length by this, for a close look at the fur. */
  float aim_skin = 0.0f;
  /* Compare the deformed fur with the file's reference fur after the render. */
  bool compare = false;
  /* Above or at 0: exit with code 4 when a compared point is further than this. */
  float max_error = -1.0f;
  /* Render the file's reference fur (baked at the render frame) instead. */
  bool render_reference = false;
};

static void usage()
{
  fprintf(stderr,
          "bicycles_alabtest --input FILE.balb [--output out.png] [--samples N] [--width N]\n"
          "                  [--chunk N] [--strand-step N] [--no-skin 1] [--no-fur 1]\n"
          "                  [--cancel-after SECONDS] [--aim-skin ZOOM]\n"
          "                  [--compare 1] [--max-error DISTANCE] [--render-reference 1]\n");
}

static bool parse(const int argc, const char **argv, Args &a)
{
  if ((argc - 1) % 2 != 0) {
    usage();
    return false;
  }
  for (int i = 1; i + 1 < argc; i += 2) {
    const string k = argv[i];
    const char *v = argv[i + 1];
    if (k == "--input") {
      a.input = v;
    }
    else if (k == "--output") {
      a.output = v;
    }
    else if (k == "--samples") {
      a.samples = atoi(v);
    }
    else if (k == "--width") {
      a.width = atoi(v);
    }
    else if (k == "--chunk") {
      a.chunk = atoi(v);
    }
    else if (k == "--strand-step") {
      a.strand_step = atoi(v);
    }
    else if (k == "--no-skin") {
      a.no_skin = atoi(v) != 0;
    }
    else if (k == "--no-fur") {
      a.no_fur = atoi(v) != 0;
    }
    else if (k == "--cancel-after") {
      a.cancel_after = atof(v);
    }
    else if (k == "--aim-skin") {
      a.aim_skin = float(atof(v));
    }
    else if (k == "--compare") {
      a.compare = atoi(v) != 0;
    }
    else if (k == "--max-error") {
      a.max_error = float(atof(v));
      a.compare = true;
      if (!(a.max_error >= 0.0f && a.max_error < 1e30f)) {
        fprintf(stderr, "--max-error needs a distance of 0 or more\n");
        return false;
      }
    }
    else if (k == "--render-reference") {
      a.render_reference = atoi(v) != 0;
    }
    else {
      fprintf(stderr, "Unknown option %s\n", k.c_str());
      usage();
      return false;
    }
  }
  if (a.input.empty() || a.samples < 1 || a.width < 16 || a.width > 16384 || a.chunk < 1 ||
      a.strand_step < 1 || !(a.aim_skin >= 0.0f && a.aim_skin <= 1000.0f))
  {
    usage();
    return false;
  }
  return true;
}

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
    v.resize(count);
    return bytes(v.data(), count * sizeof(T));
  }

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

struct ExportMesh {
  string name;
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
};

static bool read_file(const string &path, ExportFile &e, string &r_error)
{
  Reader r(path);
  char magic[4];
  uint32_t version = 0;
  if (r.bytes(magic, 4) && memcmp(magic, "BALB", 4) != 0) {
    r_error = path + " is not an alab_export.py file";
    return false;
  }
  r.value(version);
  if (r.ok() && version != 1 && version != 2) {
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
  r.array(e.strand_points, num_strands);
  r.value(num_points);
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
      if (skin == nullptr || uint64_t(num_rest) * 3 != skin->P.size()) {
        r_error = string_printf("%s: rest skin has %u vertices, the skin mesh has %llu",
                                path.c_str(),
                                num_rest,
                                (unsigned long long)(skin ? skin->P.size() / 3 : 0));
        return false;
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

static Shader *make_diffuse(Scene *scene, const string &name, const float3 colour)
{
  Shader *shader = scene->create_node<Shader>();
  shader->name = ustring(name);
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  PrincipledBsdfNode *n = graph->create_node<PrincipledBsdfNode>();
  n->set_base_color(colour);
  n->set_roughness(0.6f);
  graph->connect(n->output("BSDF"), graph->output()->input("Surface"));
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);
  return shader;
}

/* Fur shader. ALab's fur material is a UsdPreviewSurface with the body
 * texture as diffuse colour and roughness 1, so the test does the same with a
 * Principled BSDF on the strands, coloured by the per-strand "strand_color"
 * attribute. */
static Shader *make_fur_shader(Scene *scene)
{
  Shader *shader = scene->create_node<Shader>();
  shader->name = ustring("fur");
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  AttributeNode *attr = graph->create_node<AttributeNode>();
  attr->set_attribute(ustring("strand_color"));
  PrincipledBsdfNode *bsdf = graph->create_node<PrincipledBsdfNode>();
  bsdf->set_roughness(1.0f);
  graph->connect(attr->output("Color"), bsdf->input("Base Color"));
  graph->connect(bsdf->output("BSDF"), graph->output()->input("Surface"));
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);
  return shader;
}

/* Median, 90th and 99th percentile and maximum of `d`, which it reorders. */
static void print_distances(const char *what, vector<float> &d)
{
  if (d.empty()) {
    printf("%s: no points\n", what);
    return;
  }
  auto pct = [&](const double q) {
    const size_t k = std::min(d.size() - 1, size_t(q * double(d.size() - 1) + 0.5));
    std::nth_element(d.begin(), d.begin() + ptrdiff_t(k), d.end());
    return d[k];
  };
  const float p50 = pct(0.5), p90 = pct(0.9), p99 = pct(0.99);
  const float dmax = *std::max_element(d.begin(), d.end());
  printf("%s: median %.4f, p90 %.4f, p99 %.4f, max %.4f (%zu points)\n",
         what,
         double(p50),
         double(p90),
         double(p99),
         double(dmax),
         d.size());
}

/* Distance from point `p` of `a` to `b`. Not finite (a NaN in either) counts
 * as infinitely far, which also keeps the sorts above well defined. */
static float point_distance(const vector<float> &a, const size_t p, const float3 b)
{
  const float d = len(make_float3(a[p * 3 + 0], a[p * 3 + 1], a[p * 3 + 2]) - b);
  return std::isfinite(d) ? d : INFINITY;
}

int main(const int argc, const char **argv)
{
  log_init(nullptr);
  path_init();
  Args args;
  if (!parse(argc, argv, args)) {
    return 1;
  }

  ExportFile e;
  string error;
  const double t_load = time_dt();
  if (!read_file(args.input, e, error)) {
    fprintf(stderr, "Error: %s\n", error.c_str());
    return 2;
  }
  printf("Read %s: frame %u bound at %u, %zu meshes, %zu strands, %zu points in %.1f s\n",
         args.input.c_str(),
         e.frame,
         e.bind_frame,
         e.meshes.size(),
         e.strand_points.size(),
         e.radius.size(),
         time_dt() - t_load);
  if ((args.compare || args.render_reference) && e.reference.empty()) {
    fprintf(stderr,
            "Error: --compare and --render-reference need reference fur in the file "
            "(alab_export.py --bind-frame with a frame other than --frame)\n");
    return 2;
  }
  if (args.compare && args.no_fur) {
    fprintf(stderr, "Error: --compare needs fur\n");
    return 2;
  }
  /* Without a skin the fur renders bald, so there is nothing to compare. */
  if (args.compare && args.no_skin) {
    fprintf(stderr, "Error: --compare needs the skin\n");
    return 2;
  }

  SessionParams session_params;
  session_params.background = true;
  session_params.samples = args.samples;
  vector<DeviceInfo> devices = Device::available_devices(DEVICE_MASK_CPU);
  if (devices.empty()) {
    fprintf(stderr, "No CPU device.\n");
    return 1;
  }
  session_params.device = devices.front();

  SceneParams scene_params;
  scene_params.hair_shape = CURVE_THICK;

  const int width = args.width;
  const int height = max(16, int(lroundf(float(width) * e.v_aperture / e.h_aperture)));

  unique_ptr<Session> session = make_unique<Session>(session_params, scene_params);
  session->set_output_driver(make_unique<OIIOOutputDriver>(
      args.output, "combined", [](const string &s) { printf("%s\n", s.c_str()); }));
  Scene *scene = session->scene.get();

  /* USD camera: row vectors, looks down -Z. Cycles: column vectors, looks
   * down +Z, hence the flip of the third column. */
  {
    const double *m = e.cam_m;
    Transform tfm;
    tfm.x = make_float4(float(m[0]), float(m[4]), -float(m[8]), float(m[12]));
    tfm.y = make_float4(float(m[1]), float(m[5]), -float(m[9]), float(m[13]));
    tfm.z = make_float4(float(m[2]), float(m[6]), -float(m[10]), float(m[14]));
    Camera *camera = scene->camera;
    float focal = e.focal;
    if (args.aim_skin > 0.0f) {
      BoundBox bounds = BoundBox::empty;
      for (const ExportMesh &m : e.meshes) {
        if (m.flags & 1) {
          for (size_t i = 0; i + 2 < m.P.size(); i += 3) {
            bounds.grow(make_float3(m.P[i], m.P[i + 1], m.P[i + 2]));
          }
        }
      }
      if (!bounds.valid()) {
        fprintf(stderr, "Error: --aim-skin needs a skin mesh in the file\n");
        return 2;
      }
      const float3 pos = make_float3(tfm.x.w, tfm.y.w, tfm.z.w);
      const float3 up = make_float3(tfm.x.y, tfm.y.y, tfm.z.y);
      const float3 f = normalize(bounds.center() - pos);
      const float3 right = normalize(cross(f, up));
      const float3 up2 = cross(right, f);
      tfm.x = make_float4(right.x, up2.x, f.x, pos.x);
      tfm.y = make_float4(right.y, up2.y, f.y, pos.y);
      tfm.z = make_float4(right.z, up2.z, f.z, pos.z);
      focal *= args.aim_skin;
    }
    camera->set_matrix(tfm);
    camera->set_full_width(width);
    camera->set_full_height(height);
    /* The auto viewplane spans [-1, 1] along the shorter side. */
    const float short_aperture = min(e.h_aperture, e.v_aperture);
    camera->set_fov(2.0f * atanf(0.5f * short_aperture / focal));
    camera->set_nearclip(max(e.near_clip, 1e-3f));
    camera->set_farclip(e.far_clip);
    camera->compute_auto_viewplane();
  }
  scene->integrator->set_motion_blur(false);
  /* Indirect clamping keeps fireflies down at test sample counts. */
  scene->integrator->set_sample_clamp_indirect(10.0f);

  /* World: soft sky plus a key light, so the fur reads. */
  {
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    BackgroundNode *bg = graph->create_node<BackgroundNode>();
    bg->set_color(make_float3(0.55f, 0.6f, 0.7f));
    bg->set_strength(0.6f);
    graph->connect(bg->output("Background"), graph->output()->input("Surface"));
    scene->default_background->set_graph(std::move(graph));
    scene->default_background->tag_update(scene);
  }
  {
    Shader *emit = scene->create_node<Shader>();
    emit->name = ustring("key");
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    EmissionNode *n = graph->create_node<EmissionNode>();
    n->set_color(make_float3(1.0f, 0.95f, 0.88f));
    n->set_strength(3.0f);
    graph->connect(n->output("Emission"), graph->output()->input("Surface"));
    emit->set_graph(std::move(graph));
    emit->tag_update(scene);

    SunLight *light = scene->create_node<SunLight>();
    light->set_angle(0.15f);
    light->set_strength(make_float3(1.0f, 1.0f, 1.0f));
    array<Node *> shaders;
    shaders.push_back_slow(emit);
    light->set_used_shaders(shaders);
    Object *light_object = scene->create_node<Object>();
    light_object->name = ustring("key");
    light_object->set_geometry(light);
    /* A distant light shines along the -Z column of its transform. Travel
     * direction here: down and away from the camera's side of the set. */
    const float3 travel = normalize(make_float3(0.4f, -0.8f, -0.45f));
    const float3 z = -travel;
    const float3 x = normalize(cross(make_float3(0.0f, 1.0f, 0.0f), z));
    const float3 y = cross(z, x);
    Transform tfm;
    tfm.x = make_float4(x.x, y.x, z.x, 0.0f);
    tfm.y = make_float4(x.y, y.y, z.y, 0.0f);
    tfm.z = make_float4(x.z, y.z, z.z, 0.0f);
    light_object->set_tfm(tfm);
  }

  /* Meshes. */
  Object *skin_object = nullptr;
  const Mesh *skin_mesh = nullptr;
  for (const ExportMesh &m : e.meshes) {
    Mesh *mesh = scene->create_node<Mesh>();
    mesh->name = ustring(m.name);
    array<Node *> shaders;
    shaders.push_back_slow(make_diffuse(scene, m.name, m.flags & 1 ? make_float3(0.35f, 0.3f, 0.27f) : m.colour));
    mesh->set_used_shaders(shaders);
    const size_t nverts = m.P.size() / 3, ntris = m.tris.size() / 3;
    mesh->resize_mesh(int(nverts), int(ntris));
    packed_float3 *P = mesh->get_position_for_write();
    for (size_t i = 0; i < nverts; i++) {
      P[i] = make_float3(m.P[i * 3 + 0], m.P[i * 3 + 1], m.P[i * 3 + 2]);
    }
    std::copy(m.tris.begin(), m.tris.end(), mesh->get_triangles().data());
    std::fill(mesh->get_smooth().begin(), mesh->get_smooth().end(), true);
    std::fill(mesh->get_shader().begin(), mesh->get_shader().end(), 0);
    mesh->tag_triangles_modified();
    mesh->tag_smooth_modified();
    mesh->tag_shader_modified();
    mesh->tag_position_modified();
    Object *object = scene->create_node<Object>();
    object->name = mesh->name;
    object->set_geometry(mesh);
    object->set_tfm(transform_identity());
    if (m.flags & 1) {
      skin_object = object;
      skin_mesh = mesh;
    }
  }
  if (args.compare && skin_object == nullptr) {
    fprintf(stderr, "Error: --compare needs a skin mesh in the file\n");
    session.reset();
    return 2;
  }

  /* Fur, through FurProcedural with the test-only binding. */
  FurProcedural *fur = nullptr;
  if (!args.no_fur) {
    FurGroom groom;
    const size_t num_strands = e.strand_points.size();
    const size_t keep = (num_strands + size_t(args.strand_step) - 1) / size_t(args.strand_step);
    groom.strand_num_cvs.reserve(keep);
    groom.root_triangle.reserve(keep);
    groom.root_bary.reserve(keep);
    groom.strand_color.reserve(keep);
    groom.cvs.reserve(e.radius.size() / size_t(args.strand_step) + 64);
    groom.radius.reserve(e.radius.size() / size_t(args.strand_step) + 64);
    /* The reference fur is baked at the render frame, so it renders through the
     * same path with the render frame's skin as rest pose: no deformation. */
    const vector<float> &src = args.render_reference ? e.reference : e.points;
    size_t point = 0;
    for (size_t s = 0; s < num_strands; s++) {
      const int n = e.strand_points[s];
      if (s % size_t(args.strand_step) == 0) {
        groom.strand_num_cvs.push_back(n);
        for (int k = 0; k < n; k++) {
          const size_t p = point + size_t(k);
          groom.cvs.push_back(make_float3(src[p * 3 + 0], src[p * 3 + 1], src[p * 3 + 2]));
          groom.radius.push_back(e.radius[p]);
        }
        groom.root_triangle.push_back(e.root_tri[s]);
        groom.root_bary.push_back(make_float2(e.root_bary[s * 2 + 0], e.root_bary[s * 2 + 1]));
        groom.strand_color.push_back(
            make_float3(e.colour[s * 3 + 0], e.colour[s * 3 + 1], e.colour[s * 3 + 2]));
      }
      point += size_t(n);
    }
    /* Rest pose: the bind frame's skin when the file has it, else the skin as
     * exported. */
    if (!e.skin_rest.empty() && !args.render_reference) {
      for (size_t i = 0; i + 2 < e.skin_rest.size(); i += 3) {
        groom.skin_rest.push_back(
            make_float3(e.skin_rest[i + 0], e.skin_rest[i + 1], e.skin_rest[i + 2]));
      }
    }
    else if (skin_mesh) {
      const packed_float3 *P = skin_mesh->get_position();
      groom.skin_rest.assign(P, P + skin_mesh->num_verts());
    }
    /* How far the baked fur moved between the two frames, as a scale for the
     * comparison after the render. */
    if (args.compare && !args.render_reference) {
      vector<float> moved;
      moved.reserve(groom.cvs.size());
      size_t p0 = 0;
      for (size_t s = 0; s < num_strands; s++) {
        const size_t n = size_t(e.strand_points[s]);
        if (s % size_t(args.strand_step) == 0) {
          for (size_t k = 0; k < n; k++) {
            const size_t p = p0 + k;
            moved.push_back(point_distance(
                e.reference, p, make_float3(e.points[p * 3 + 0], e.points[p * 3 + 1], e.points[p * 3 + 2])));
          }
        }
        p0 += n;
      }
      print_distances("Baked fur moved between the frames", moved);
    }
    /* The export is in memory twice from here on: free the file's copy. The
     * reference stays for the comparison. */
    vector<float>().swap(e.points);
    vector<float>().swap(e.radius);
    vector<float>().swap(e.skin_rest);
    if (!args.compare) {
      vector<float>().swap(e.reference);
    }

    fur = scene->create_node<FurProcedural>();
    fur->name = ustring("stoat_fur");
    if (!args.no_skin) {
      fur->set_skin_object(skin_object);
    }
    fur->set_shader(make_fur_shader(scene));
    fur->set_strands_per_chunk(args.chunk);
    fur->set_groom(std::move(groom));
  }

  Pass *pass = scene->create_node<Pass>();
  pass->set_name(ustring("combined"));
  pass->set_type(PASS_COMBINED);

  BufferParams buffer_params;
  buffer_params.width = width;
  buffer_params.height = height;
  buffer_params.full_width = width;
  buffer_params.full_height = height;

  printf("%dx%d, %d samples, chunk %d, strand step %d\n",
         width,
         height,
         args.samples,
         args.chunk,
         args.strand_step);
  printf("%s\n", MemoryGovernor::instance().describe().c_str());

  const double t0 = time_dt();
  session->reset(session_params, buffer_params);
  session->start();
  if (args.cancel_after > 0.0) {
    std::thread canceller([&]() {
      while (time_dt() - t0 < args.cancel_after) {
        if (session->progress.get_cancel() || !session->progress.get_error_message().empty()) {
          return;
        }
        time_sleep(0.01);
      }
      session->progress.set_cancel("Cancelled by --cancel-after");
    });
    session->wait();
    canceller.join();
  }
  else {
    session->wait();
  }
  const double t1 = time_dt();
  const bool cancelled = session->progress.get_cancel();

  string status, substatus;
  session->progress.get_status(status, substatus);
  const string render_error = session->progress.get_error_message();
  printf("Status: %s %s\n", status.c_str(), substatus.c_str());
  if (!render_error.empty()) {
    printf("Error: %s\n", render_error.c_str());
  }
  if (fur) {
    printf("Fur: %zu strands rendered, %zu dropped\n",
           fur->num_strands_rendered(),
           fur->num_strands_dropped());
  }
  printf("Time %.2f s\n", t1 - t0);
  printf("%s\n", MemoryGovernor::instance().describe().c_str());
#ifndef _WIN32
  struct rusage usage;
  getrusage(RUSAGE_SELF, &usage);
  printf("Peak RSS %.1f MiB\n", double(usage.ru_maxrss) / 1024.0);
#endif

  /* Deformed fur against the reference, point for point. */
  bool over_tolerance = false;
  if (args.compare && fur && render_error.empty() && !cancelled) {
    vector<float3> deformed;
    vector<uint8_t> rendered;
    if (!fur->read_back_points(0, deformed, rendered)) {
      fprintf(stderr, "Error: could not read the fur back from the scene\n");
      session.reset();
      return 2;
    }
    vector<float> all, roots, tips;
    all.reserve(deformed.size());
    size_t file_point = 0, groom_point = 0, groom_strand = 0;
    for (size_t s = 0; s < e.strand_points.size(); s++) {
      const size_t n = size_t(e.strand_points[s]);
      if (s % size_t(args.strand_step) == 0) {
        if (rendered[groom_strand]) {
          for (size_t k = 0; k < n; k++) {
            const float d = point_distance(e.reference, file_point + k, deformed[groom_point + k]);
            all.push_back(d);
            if (k == 0) {
              roots.push_back(d);
            }
            if (k + 1 == n) {
              tips.push_back(d);
            }
          }
        }
        groom_point += n;
        groom_strand++;
      }
      file_point += n;
    }
    const float worst = all.empty() ? 0.0f : *std::max_element(all.begin(), all.end());
    print_distances("Fur against reference, all points", all);
    print_distances("Fur against reference, roots", roots);
    print_distances("Fur against reference, tips", tips);
    if (args.max_error >= 0.0f && worst > args.max_error) {
      printf("Comparison failed: max %.6g is over --max-error %.6g\n",
             double(worst),
             double(args.max_error));
      over_tolerance = true;
    }
  }

  session.reset();
  if (!render_error.empty()) {
    return 2;
  }
  if (cancelled) {
    printf("Cancelled\n");
    return 3;
  }
  if (over_tolerance) {
    return 4;
  }
  return 0;
}
