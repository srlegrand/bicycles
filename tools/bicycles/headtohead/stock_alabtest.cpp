/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* stock_alabtest: the stock Cycles side of Bicycles' head-to-head (plan item 1).
 * Test tool only.
 *
 * Built inside an unmodified Cycles 5.2.0 tree (tools/bicycles/headtohead/
 * build_stock.sh adds this one file as an app), it renders the scene of a file
 * exported by tools/bicycles/alab_export.py (the ALab stoat: camera, meshes and
 * their motion steps, the strands' colours) the way bicycles_alabtest does,
 * with the same camera, lights and shaders, except for the fur: stock Cycles
 * has no FurProcedural, so the fur comes baked per frame
 * (tools/bicycles/headtohead/bake_fur.py) and, for motion blur, is read at each
 * motion step from the two cache frames around it, as a host such as Blender
 * reads a USD or Alembic fur cache. The fur is one Hair node holding its keys at
 * every motion step, as stock Cycles keeps it.
 *
 * Plan item 5, the herd: each --herd-input FILE (alab_export.py --no-fur, the
 * stoat at another frame) with its --herd-baked FILE (bake_fur.py at that
 * frame) adds a copy of the stoat with its own baked fur, as a host gives
 * stock Cycles one fur cache per copy. --copies N adds N - 1 instances of the
 * first at the same frame, sharing its meshes and its fur, as Cycles instances
 * geometry. Copies are placed as bicycles_alabtest places them.
 *
 * Exit codes as bicycles_alabtest: 0 rendered, 1 bad arguments, 2 error. */

#include <algorithm>
#include <atomic>
#include <cfloat>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <thread>

#include <sys/resource.h>

#include "device/device.h"
#include "scene/background.h"
#include "scene/camera.h"
#include "scene/hair.h"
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

#include "util/boundbox.h"
#include "util/log.h"
#include "util/path.h"
#include "util/string.h"
#include "util/time.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include "app/oiio_output_driver.h"

using namespace ccl;

/* Anonymous RAM of this process (RssAnon + RssShmem), as Bicycles' memory
 * governor counts it, so both sides print the same "Peak anonymous RSS". */
static size_t read_anon_rss()
{
  FILE *f = fopen("/proc/self/status", "r");
  if (f == nullptr) {
    return 0;
  }
  char line[256];
  size_t kb = 0;
  while (fgets(line, sizeof(line), f)) {
    unsigned long v = 0;
    if (sscanf(line, "RssAnon: %lu kB", &v) == 1 || sscanf(line, "RssShmem: %lu kB", &v) == 1) {
      kb += v;
    }
  }
  fclose(f);
  return kb * 1024;
}

struct PeakSampler {
  std::atomic<bool> stop{false};
  std::atomic<size_t> peak{0};
  std::thread thread;
  PeakSampler()
  {
    thread = std::thread([this]() {
      while (!stop) {
        const size_t r = read_anon_rss();
        if (r > peak) {
          peak = r;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
      }
    });
  }
  ~PeakSampler()
  {
    stop = true;
    thread.join();
  }
};

/* What this tool reads of alab_export.py's file. */
struct Mesh_ {
  string name;
  uint32_t flags = 0;
  float colour[3] = {0.5f, 0.5f, 0.5f};
  vector<float> P;
  vector<int> tris;
  vector<float> motion; /* positions at every motion step */
};

struct Scene_ {
  uint32_t frame = 0;
  double cam_m[16];
  float focal, h_aperture, v_aperture, near_clip, far_clip;
  vector<Mesh_> meshes;
  vector<float> colour; /* per strand */
  uint32_t motion_steps = 0;
  float shutter = 0.0f;
  vector<double> cam_motion;
};

class Reader {
 public:
  explicit Reader(const string &path) : f(path, std::ios::binary)
  {
    if (f) {
      f.seekg(0, std::ios::end);
      size = uint64_t(f.tellg());
      f.seekg(0);
    }
  }
  bool ok() const
  {
    return bool(f) && !failed;
  }
  template<typename T> bool read(T *dst, const uint64_t n)
  {
    const uint64_t bytes = n * sizeof(T);
    if (failed || uint64_t(f.tellg()) + bytes > size) {
      failed = true;
      return false;
    }
    f.read(reinterpret_cast<char *>(dst), std::streamsize(bytes));
    failed = !f;
    return !failed;
  }
  template<typename T> bool read(T &v)
  {
    return read(&v, 1);
  }
  bool skip(const uint64_t bytes)
  {
    if (failed || uint64_t(f.tellg()) + bytes > size) {
      failed = true;
      return false;
    }
    f.seekg(std::streamoff(bytes), std::ios::cur);
    return true;
  }
  std::ifstream f;
  uint64_t size = 0;
  bool failed = false;
};

static bool read_scene(const string &path, Scene_ &s, string &err)
{
  Reader r(path);
  char magic[4];
  uint32_t version = 0;
  if (!r.ok() || !r.read(magic, 4) || memcmp(magic, "BALB", 4) != 0 || !r.read(version) ||
      version < 2 || version > 3 || !r.read(s.frame))
  {
    err = path + " is not an alab_export.py file of version 2 or 3";
    return false;
  }
  uint32_t nmesh = 0;
  if (!r.read(s.cam_m, 16) || !r.read(s.focal) || !r.read(s.h_aperture) || !r.read(s.v_aperture) ||
      !r.read(s.near_clip) || !r.read(s.far_clip) || !r.read(nmesh) || nmesh > 100000)
  {
    err = path + " is cut short";
    return false;
  }
  s.meshes.resize(nmesh);
  for (Mesh_ &m : s.meshes) {
    uint32_t len = 0, nv = 0, nt = 0;
    if (!r.read(len) || len > 4096) {
      err = path + " is cut short";
      return false;
    }
    m.name.resize(len);
    if (!r.read(m.name.data(), len) || !r.read(m.flags) || !r.read(m.colour, 3) || !r.read(nv)) {
      err = path + " is cut short";
      return false;
    }
    m.P.resize(size_t(nv) * 3);
    if (!r.read(m.P.data(), m.P.size()) || !r.read(nt)) {
      err = path + " is cut short";
      return false;
    }
    m.tris.resize(size_t(nt) * 3);
    if (!r.read(m.tris.data(), m.tris.size())) {
      err = path + " is cut short";
      return false;
    }
  }
  /* The groom and its binding are Bicycles' input: only the strands' colours
   * are kept, so both sides colour the same strands alike. */
  uint32_t nstrands = 0;
  uint64_t npoints = 0;
  if (!r.read(nstrands) || !r.skip(uint64_t(nstrands) * 4) || !r.read(npoints) ||
      !r.skip(npoints * 16))
  {
    err = path + " is cut short";
    return false;
  }
  s.colour.resize(size_t(nstrands) * 3);
  uint32_t bind = 0, nrest = 0;
  uint64_t nref = 0;
  if (!r.read(s.colour.data(), s.colour.size()) || !r.skip(uint64_t(nstrands) * 12) ||
      !r.read(bind) || !r.read(nrest) || !r.skip(uint64_t(nrest) * 12) || !r.read(nref) ||
      !r.skip(nref * 12))
  {
    err = path + " is cut short";
    return false;
  }
  if (version == 3) {
    if (!r.read(s.motion_steps) || !r.read(s.shutter) || s.motion_steps > 129) {
      err = path + " is cut short";
      return false;
    }
    if (s.motion_steps > 0) {
      s.cam_motion.resize(size_t(s.motion_steps) * 16);
      if (!r.read(s.cam_motion.data(), s.cam_motion.size())) {
        err = path + " is cut short";
        return false;
      }
      for (Mesh_ &m : s.meshes) {
        m.motion.resize(m.P.size() * s.motion_steps);
        if (!r.read(m.motion.data(), m.motion.size())) {
          err = path + " is cut short";
          return false;
        }
      }
    }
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

/* The baked fur: one Hair with its keys at every motion step, each step read
 * from the two cache frames around its time, two cache frames in memory at
 * once at most. */
static bool make_baked_fur(Scene *scene,
                           const string &path,
                           const Scene_ &s,
                           const uint32_t frame,
                           const Transform &place,
                           const string &suffix,
                           const bool use_motion,
                           const int strand_step,
                           Shader *shader,
                           Hair *&r_hair,
                           string &err)
{
  Reader r(path);
  char magic[4];
  uint32_t version = 0, nstrands = 0, nframes = 0;
  uint64_t npoints = 0;
  if (!r.ok() || !r.read(magic, 4) || memcmp(magic, "BFRB", 4) != 0 || !r.read(version) ||
      version != 1 || !r.read(nstrands))
  {
    err = path + " is not a bake_fur.py file";
    return false;
  }
  vector<int> counts(nstrands);
  if (!r.read(counts.data(), nstrands) || !r.read(npoints) || !r.read(nframes) || nframes == 0 ||
      nframes > 64)
  {
    err = path + " is cut short";
    return false;
  }
  vector<float> frames(nframes);
  if (!r.read(frames.data(), nframes)) {
    err = path + " is cut short";
    return false;
  }
  if (size_t(nstrands) * 3 != s.colour.size()) {
    err = "the baked fur has " + std::to_string(nstrands) + " strands and the scene file " +
          std::to_string(s.colour.size() / 3);
    return false;
  }
  const uint64_t frame_bytes = npoints * 16;
  const uint64_t data_start = uint64_t(r.f.tellg());
  if (data_start + frame_bytes * nframes > r.size) {
    err = path + " is cut short";
    return false;
  }

  Hair *hair = scene->create_node<Hair>();
  hair->name = ustring("stoat_fur" + suffix);
  array<Node *> shaders;
  shaders.push_back_slow(shader);
  hair->set_used_shaders(shaders);
  /* Every strand_step-th strand, as bicycles_alabtest --strand-step keeps. */
  vector<uint64_t> first_point(size_t(nstrands) + 1, 0);
  for (uint32_t i = 0; i < nstrands; i++) {
    first_point[i + 1] = first_point[i] + uint64_t(counts[i]);
  }
  const uint32_t kept = uint32_t((uint64_t(nstrands) + strand_step - 1) / strand_step);
  uint64_t kept_points = 0;
  for (uint32_t i = 0; i < nstrands; i += uint32_t(strand_step)) {
    kept_points += uint64_t(counts[i]);
  }
  hair->resize_curves(int(kept), int(kept_points));
  {
    int *first = hair->get_curve_first_key().data();
    int *shader_ids = hair->get_curve_shader().data();
    int k = 0;
    for (uint32_t i = 0, j = 0; i < nstrands; i += uint32_t(strand_step), j++) {
      first[j] = k;
      shader_ids[j] = 0;
      k += counts[i];
    }
  }
  const int steps = use_motion ? int(s.motion_steps) : 1;
  Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
  Attribute *attr_R = hair->attributes.find(ATTR_STD_RADIUS);
  if (use_motion) {
    hair->set_use_motion_blur(true);
    hair->set_motion_steps(steps);
    attr_P->add_motion(hair);
    attr_R->add_motion(hair);
  }

  /* Two cache frames at a time. */
  vector<float> a_P(npoints * 3), a_R(npoints), b_P, b_R;
  int loaded_a = -1, loaded_b = -1;
  auto load = [&](const int fi, vector<float> &P, vector<float> &R) {
    r.f.seekg(std::streamoff(data_start + frame_bytes * uint64_t(fi)));
    P.resize(npoints * 3);
    R.resize(npoints);
    return r.read(P.data(), P.size()) && r.read(R.data(), R.size());
  };
  for (int t = 0; t < steps; t++) {
    const double time = use_motion ?
                            double(frame) + double(s.shutter) * (double(t) / (steps - 1) - 0.5) :
                            double(frame);
    int fi = 0;
    while (fi + 1 < int(nframes) - 1 && double(frames[fi + 1]) <= time) {
      fi++;
    }
    const int fj = std::min(fi + 1, int(nframes) - 1);
    if (loaded_a != fi) {
      if (loaded_b == fi) {
        std::swap(a_P, b_P);
        std::swap(a_R, b_R);
        loaded_a = fi;
        loaded_b = -1;
      }
      else if (!load(fi, a_P, a_R)) {
        err = path + " is cut short";
        return false;
      }
      loaded_a = fi;
    }
    if (loaded_b != fj && fj != fi) {
      if (!load(fj, b_P, b_R)) {
        err = path + " is cut short";
        return false;
      }
      loaded_b = fj;
    }
    const float w = (fj == fi) ? 0.0f :
                                 float((time - double(frames[fi])) /
                                       double(frames[fj] - frames[fi]));
    const int step = use_motion ? attr_P->time_step_to_attr_step(t, steps) : 0;
    packed_float3 *P = attr_P->data_for_write<packed_float3>(step);
    float *R = attr_R->data_for_write<float>(step);
    uint64_t q = 0;
    for (uint32_t i = 0; i < nstrands; i += uint32_t(strand_step)) {
      for (uint64_t p = first_point[i]; p < first_point[i + 1]; p++, q++) {
        const float *pa = &a_P[p * 3];
        if (fj == fi || w == 0.0f) {
          P[q] = make_float3(pa[0], pa[1], pa[2]);
          R[q] = a_R[p];
        }
        else {
          const float *pb = &b_P[p * 3];
          P[q] = make_float3(pa[0] + (pb[0] - pa[0]) * w,
                             pa[1] + (pb[1] - pa[1]) * w,
                             pa[2] + (pb[2] - pa[2]) * w);
          R[q] = a_R[p] + (b_R[p] - a_R[p]) * w;
        }
      }
    }
  }
  vector<float>().swap(a_P);
  vector<float>().swap(a_R);
  vector<float>().swap(b_P);
  vector<float>().swap(b_R);

  Attribute *colour = hair->attributes.add(
      ustring("strand_color"), TypeDesc::TypeColor, ATTR_ELEMENT_CURVE);
  packed_float3 *c = colour->data_for_write<packed_float3>();
  for (uint32_t i = 0, j = 0; i < nstrands; i += uint32_t(strand_step), j++) {
    c[j] = make_float3(s.colour[i * 3 + 0], s.colour[i * 3 + 1], s.colour[i * 3 + 2]);
  }
  hair->tag_update(scene, true);

  Object *object = scene->create_node<Object>();
  object->name = hair->name;
  object->set_geometry(hair);
  object->set_tfm(place);
  r_hair = hair;
  printf("Baked fur%s: %u strands, %llu points, %d motion step(s) from %u cache frames\n",
         suffix.c_str(),
         kept,
         (unsigned long long)kept_points,
         steps,
         nframes);
  return true;
}

/* The skin mesh of `s`, or null. */
static const Mesh_ *scene_skin(const Scene_ &s)
{
  for (const Mesh_ &m : s.meshes) {
    if (m.flags & 1) {
      return &m;
    }
  }
  return nullptr;
}

static BoundBox mesh_bounds(const Mesh_ &m)
{
  BoundBox b = BoundBox::empty;
  for (size_t i = 0; i + 2 < m.P.size(); i += 3) {
    b.grow(make_float3(m.P[i], m.P[i + 1], m.P[i + 2]));
  }
  return b;
}

/* Plan item 5: where copy `k` (1 and up) goes, exactly as bicycles_alabtest's
 * herd_offset places it: its skin moved back onto the first skin's centre, then
 * `slot` steps of 0.9 skin widths across the camera's line of sight (slots 1,
 * -1, 2, -2, ...). */
static float3 herd_offset(const Mesh_ &skin0, const BoundBox &bounds_k, const double *cam_m, const int k)
{
  const BoundBox b0 = mesh_bounds(skin0);
  const float3 cam_pos = make_float3(float(cam_m[12]), float(cam_m[13]), float(cam_m[14]));
  const float3 forward = normalize(b0.center() - cam_pos);
  const float3 right = normalize(cross(forward, make_float3(0.0f, 1.0f, 0.0f)));
  float lo = FLT_MAX, hi = -FLT_MAX;
  for (size_t i = 0; i + 2 < skin0.P.size(); i += 3) {
    const float d = dot(make_float3(skin0.P[i], skin0.P[i + 1], skin0.P[i + 2]), right);
    lo = min(lo, d);
    hi = max(hi, d);
  }
  const int slot = ((k + 1) / 2) * ((k % 2) ? 1 : -1);
  return (b0.center() - bounds_k.center()) + right * (0.9f * (hi - lo) * float(slot));
}

int main(const int argc, const char **argv)
{
  log_init(nullptr);
  path_init();
  string input, baked, output = "stock.png";
  int samples = 16, width = 960, strand_step = 1;
  float aim_skin = 0.0f;
  bool motion = true;
  vector<string> herd_inputs, herd_baked;
  int copies = 1;
  for (int i = 1; i + 1 < argc; i += 2) {
    const string k = argv[i];
    const char *v = argv[i + 1];
    if (k == "--input") {
      input = v;
    }
    else if (k == "--baked-fur") {
      baked = v;
    }
    else if (k == "--output") {
      output = v;
    }
    else if (k == "--samples") {
      samples = atoi(v);
    }
    else if (k == "--width") {
      width = atoi(v);
    }
    else if (k == "--aim-skin") {
      aim_skin = float(atof(v));
    }
    else if (k == "--strand-step") {
      strand_step = atoi(v);
    }
    else if (k == "--motion") {
      motion = atoi(v) != 0;
    }
    else if (k == "--herd-input") {
      herd_inputs.push_back(v);
    }
    else if (k == "--herd-baked") {
      herd_baked.push_back(v);
    }
    else if (k == "--copies") {
      copies = atoi(v);
    }
    else {
      fprintf(stderr, "Unknown option %s\n", k.c_str());
      return 1;
    }
  }
  if ((argc - 1) % 2 != 0 || input.empty() || baked.empty() || samples < 1 || width < 16 ||
      width > 16384 || strand_step < 1 || !(aim_skin >= 0.0f && aim_skin <= 1000.0f) ||
      herd_inputs.size() != herd_baked.size() || herd_inputs.size() > 7 || copies < 1 || copies > 8 ||
      (copies > 1 && !herd_inputs.empty()))
  {
    fprintf(stderr,
            "stock_alabtest --input FILE.balb --baked-fur FILE.bfrb [--output out.png] [--samples N]\n"
            "               [--width N] [--aim-skin ZOOM] [--motion 0|1] [--strand-step N]\n"
            "               [--herd-input FILE.balb --herd-baked FILE.bfrb]... | [--copies N]\n");
    return 1;
  }
  PeakSampler peak;
  Scene_ e;
  string error;
  if (!read_scene(input, e, error)) {
    fprintf(stderr, "Error: %s\n", error.c_str());
    return 2;
  }
  /* Plan item 5: the copies at other frames, checked against the first. */
  const Mesh_ *skin0 = scene_skin(e);
  const bool herd = !herd_inputs.empty() || copies > 1;
  if (herd && skin0 == nullptr) {
    fprintf(stderr, "Error: --herd-input and --copies need a skin mesh in %s\n", input.c_str());
    return 2;
  }
  vector<Scene_> herd_files(herd_inputs.size());
  for (size_t h = 0; h < herd_inputs.size(); h++) {
    Scene_ &c = herd_files[h];
    if (!read_scene(herd_inputs[h], c, error)) {
      fprintf(stderr, "Error: %s\n", error.c_str());
      return 2;
    }
    const Mesh_ *skin_c = scene_skin(c);
    bool same = skin_c != nullptr && skin_c->P.size() == skin0->P.size() && skin_c->tris == skin0->tris &&
                c.meshes.size() == e.meshes.size() && c.motion_steps == e.motion_steps;
    for (size_t mi = 0; same && mi < c.meshes.size(); mi++) {
      same = c.meshes[mi].P.size() == e.meshes[mi].P.size();
    }
    if (!same) {
      fprintf(stderr,
              "Error: %s is not a copy of %s: it needs the same meshes, skin topology and motion steps\n",
              herd_inputs[h].c_str(),
              input.c_str());
      return 2;
    }
    printf("Herd copy %zu: %s, frame %u, baked fur %s\n",
           h + 1,
           herd_inputs[h].c_str(),
           c.frame,
           herd_baked[h].c_str());
  }
  const int num_copies = herd ? (herd_inputs.empty() ? copies : int(herd_files.size()) + 1) : 1;
  vector<float3> herd_offsets(size_t(num_copies), zero_float3());
  for (int k = 1; k < num_copies; k++) {
    const BoundBox bk = herd_inputs.empty() ? mesh_bounds(*skin0) :
                                              mesh_bounds(*scene_skin(herd_files[size_t(k - 1)]));
    herd_offsets[size_t(k)] = herd_offset(*skin0, bk, e.cam_m, k);
  }
  if (herd) {
    printf("Herd: %d stoats, %s\n",
           num_copies,
           herd_inputs.empty() ? "instances at the same frame sharing one fur" :
                                 "each at its own frame with its own baked fur");
  }

  SessionParams session_params;
  session_params.background = true;
  session_params.samples = samples;
  vector<DeviceInfo> devices = Device::available_devices(DEVICE_MASK_CPU);
  if (devices.empty()) {
    fprintf(stderr, "No CPU device.\n");
    return 1;
  }
  session_params.device = devices.front();
  SceneParams scene_params;
  scene_params.hair_shape = CURVE_THICK;
  const int height = max(16, int(lroundf(float(width) * e.v_aperture / e.h_aperture)));
  unique_ptr<Session> session = make_unique<Session>(session_params, scene_params);
  session->set_output_driver(make_unique<OIIOOutputDriver>(
      output, "combined", [](const string &s) { printf("%s\n", s.c_str()); }));
  Scene *scene = session->scene.get();

  const bool use_motion = motion && e.motion_steps >= 3;
  printf("Motion blur: %s\n", use_motion ? "on" : "off");

  {
    Camera *camera = scene->camera;
    float focal = e.focal;
    BoundBox bounds = BoundBox::empty;
    if (aim_skin > 0.0f) {
      for (const Mesh_ &m : e.meshes) {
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
      /* With copies, aimed at the middle of the whole herd. */
      for (int k = 1; k < num_copies; k++) {
        const Mesh_ &mk = herd_inputs.empty() ? *skin0 : *scene_skin(herd_files[size_t(k - 1)]);
        const BoundBox bk = mesh_bounds(mk);
        bounds.grow(bk.min + herd_offsets[size_t(k)]);
        bounds.grow(bk.max + herd_offsets[size_t(k)]);
      }
      focal *= aim_skin;
    }
    auto camera_tfm = [&](const double *m) {
      Transform tfm;
      tfm.x = make_float4(float(m[0]), float(m[4]), -float(m[8]), float(m[12]));
      tfm.y = make_float4(float(m[1]), float(m[5]), -float(m[9]), float(m[13]));
      tfm.z = make_float4(float(m[2]), float(m[6]), -float(m[10]), float(m[14]));
      if (aim_skin > 0.0f) {
        const float3 pos = make_float3(tfm.x.w, tfm.y.w, tfm.z.w);
        const float3 up = make_float3(tfm.x.y, tfm.y.y, tfm.z.y);
        const float3 f = normalize(bounds.center() - pos);
        const float3 right = normalize(cross(f, up));
        const float3 up2 = cross(right, f);
        tfm.x = make_float4(right.x, up2.x, f.x, pos.x);
        tfm.y = make_float4(right.y, up2.y, f.y, pos.y);
        tfm.z = make_float4(right.z, up2.z, f.z, pos.z);
      }
      return tfm;
    };
    camera->set_matrix(camera_tfm(e.cam_m));
    if (use_motion) {
      array<Transform> m(e.motion_steps);
      for (uint32_t t = 0; t < e.motion_steps; t++) {
        m[t] = camera_tfm(e.cam_motion.data() + size_t(t) * 16);
      }
      camera->set_motion(m);
      camera->set_shuttertime(e.shutter);
    }
    camera->set_full_width(width);
    camera->set_full_height(height);
    const float short_aperture = min(e.h_aperture, e.v_aperture);
    camera->set_fov(2.0f * atanf(0.5f * short_aperture / focal));
    camera->set_nearclip(max(e.near_clip, 1e-3f));
    camera->set_farclip(e.far_clip);
    camera->compute_auto_viewplane();
  }
  scene->integrator->set_motion_blur(use_motion);
  scene->integrator->set_sample_clamp_indirect(10.0f);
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
  /* The first stoat's meshes and baked fur, then each copy's at its own frame
   * (plan item 5), each copy's objects moved to its place. */
  Shader *fur_shader = make_fur_shader(scene);
  vector<Object *> first_objects;
  for (int copy = 0; copy < int(herd_files.size()) + 1; copy++) {
    Scene_ &sc = copy == 0 ? e : herd_files[size_t(copy - 1)];
    const string suffix = copy == 0 ? string() : string_printf("_herd%d", copy);
    const Transform place = transform_translate(herd_offsets[size_t(copy)]);
    for (Mesh_ &m : sc.meshes) {
      Mesh *mesh = scene->create_node<Mesh>();
      mesh->name = ustring(m.name + suffix);
      array<Node *> shaders;
      shaders.push_back_slow(make_diffuse(
          scene,
          m.name,
          (m.flags & 1) ? make_float3(0.35f, 0.3f, 0.27f) :
                          make_float3(m.colour[0], m.colour[1], m.colour[2])));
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
      if (use_motion) {
        mesh->set_use_motion_blur(true);
        mesh->set_motion_steps(sc.motion_steps);
        Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
        attr_P->add_motion(mesh);
        for (int t = 0; t < int(sc.motion_steps); t++) {
          const int step = attr_P->time_step_to_attr_step(t, int(sc.motion_steps));
          if (step == 0) {
            continue;
          }
          packed_float3 *dst = attr_P->data_for_write<packed_float3>(step);
          const float *src = m.motion.data() + size_t(t) * nverts * 3;
          for (size_t i = 0; i < nverts; i++) {
            dst[i] = make_float3(src[i * 3 + 0], src[i * 3 + 1], src[i * 3 + 2]);
          }
        }
      }
      vector<float>().swap(m.motion);
      Object *object = scene->create_node<Object>();
      object->name = mesh->name;
      object->set_geometry(mesh);
      object->set_tfm(place);
      if (copy == 0) {
        first_objects.push_back(object);
      }
    }
    Hair *hair = nullptr;
    const size_t rss_before_fur = read_anon_rss();
    if (!make_baked_fur(scene,
                        copy == 0 ? baked : herd_baked[size_t(copy - 1)],
                        e,
                        sc.frame,
                        place,
                        suffix,
                        use_motion,
                        strand_step,
                        fur_shader,
                        hair,
                        error))
    {
      fprintf(stderr, "Error: %s\n", error.c_str());
      return 2;
    }
    /* The motion blur cache (plan item 1): the fur's keys at every motion step
     * as stock Cycles holds them on the host until the scene update, and the
     * peak while two cache frames were in memory to make them. */
    const size_t rss_after_fur = read_anon_rss();
    printf("Fur cache%s: keys held %.1f MiB, peak so far %.1f MiB (anonymous RSS %.1f before)\n",
           suffix.c_str(),
           double(rss_after_fur - min(rss_after_fur, rss_before_fur)) / double(1 << 20),
           double(peak.peak) / double(1 << 20),
           double(rss_before_fur) / double(1 << 20));
    /* Written now, so a run killed for lack of memory shows how far it got. */
    fflush(stdout);
    if (copy == 0) {
      for (Object *object : scene->objects) {
        if (object->get_geometry() == hair) {
          first_objects.push_back(object);
        }
      }
    }
    else {
      sc = Scene_();
    }
  }
  /* Plan item 5, --copies: instances of the first stoat at the same frame, its
   * meshes and its fur shared, as Cycles instances geometry. */
  for (int k = 1; herd_inputs.empty() && k < num_copies; k++) {
    for (Object *source : first_objects) {
      Object *object = scene->create_node<Object>();
      object->name = ustring(string(source->name.c_str()) + string_printf("_copy%d", k));
      object->set_geometry(source->get_geometry());
      object->set_tfm(transform_translate(herd_offsets[size_t(k)]));
    }
  }

  Pass *pass = scene->create_node<Pass>();
  pass->set_name(ustring("combined"));
  pass->set_type(PASS_COMBINED);
  BufferParams buffer_params;
  buffer_params.width = width;
  buffer_params.height = height;
  buffer_params.full_width = width;
  buffer_params.full_height = height;
  printf("%dx%d, %d samples\n", width, height, samples);

  const double t0 = time_dt();
  session->reset(session_params, buffer_params);
  session->start();
  session->wait();
  const double t1 = time_dt();
  const string render_error = session->progress.get_error_message();
  if (!render_error.empty()) {
    printf("Error: %s\n", render_error.c_str());
  }
  printf("Time %.2f s\n", t1 - t0);
  struct rusage usage;
  getrusage(RUSAGE_SELF, &usage);
  printf("Peak RSS %.1f MiB\n", double(usage.ru_maxrss) / 1024.0);
  printf("Peak anonymous RSS %.1f MiB\n", double(peak.peak) / double(1 << 20));
  session.reset();
  return render_error.empty() ? 0 : 2;
}
