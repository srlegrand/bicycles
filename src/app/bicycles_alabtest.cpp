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
 * fur, and --render-reference 1 renders the baked fur instead.
 *
 * Plan item 5, the herd: each --herd-input FILE (alab_export.py --no-fur, the
 * same character at another frame) adds a copy of the character beside the
 * first, with its own deforming skin and its own fur made from the input file's
 * groom, read and bound once for every copy. --copies N instead adds N - 1
 * instances of the first at the same frame, which share its one fur. Copies are
 * placed as gaffer.sh --herd places them: side by side across the camera's line
 * of sight, alternating right and left of the first. */

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <atomic>
#include <cfloat>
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

#include "util/boundbox.h"
#include "util/log.h"
#include "util/memory_governor.h"
#include "util/path.h"
#include "util/string.h"
#include "util/time.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include "app/bicycles_subd_skin.h"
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
  /* Render the skin as a Catmull-Clark subdivision mesh (linear in builds
   * without OpenSubdiv). */
  bool subdiv = false;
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
  /* Keep the fur's host data after the scene update instead of releasing it
   * (plan item 4), to compare memory. --compare keeps it to read it back. */
  bool keep_host_data = false;
  /* Motion blur from the file's motion steps (version 3 files with motion):
   * the meshes deform, the skin's fur with them, and the camera moves. */
  bool motion = true;
  /* Plan item 5: copies of the character at other frames (files without fur),
   * each with a fur of its own from the input file's groom. */
  vector<string> herd_inputs;
  /* Plan item 5: instances of the character at the same frame, sharing its fur. */
  int copies = 1;
};

static void usage()
{
  fprintf(stderr,
          "bicycles_alabtest --input FILE.balb [--output out.png] [--samples N] [--width N]\n"
          "                  [--chunk N] [--strand-step N] [--no-skin 1] [--no-fur 1] [--subdiv 1]\n"
          "                  [--cancel-after SECONDS] [--aim-skin ZOOM]\n"
          "                  [--compare 1] [--max-error DISTANCE] [--render-reference 1]\n"
          "                  [--keep-host-data 1] [--motion 0|1]\n"
          "                  [--herd-input FILE.balb]... | [--copies N]\n");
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
    else if (k == "--subdiv") {
      a.subdiv = atoi(v) != 0;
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
    else if (k == "--keep-host-data") {
      a.keep_host_data = atoi(v) != 0;
    }
    else if (k == "--motion") {
      a.motion = atoi(v) != 0;
    }
    else if (k == "--herd-input") {
      a.herd_inputs.push_back(v);
    }
    else if (k == "--copies") {
      a.copies = atoi(v);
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
  if (a.copies < 1 || a.copies > 8 || a.herd_inputs.size() > 7 ||
      (a.copies > 1 && !a.herd_inputs.empty()))
  {
    fprintf(stderr, "--copies takes 1 to 8, --herd-input up to 7 files, and the two do not go together\n");
    return false;
  }
  if ((a.copies > 1 || !a.herd_inputs.empty()) &&
      (a.compare || a.render_reference || a.no_skin || a.subdiv))
  {
    fprintf(stderr,
            "--herd-input and --copies do not go with --compare, --render-reference, --no-skin or "
            "--subdiv\n");
    return false;
  }
  return true;
}

#include "app/alab_file.h"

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

/* The test-only groom of `e`: every `strand_step`th strand, bound to the skin
 * as the file binds it, its rest pose the bind frame's skin when the file has
 * it, else the file's skin mesh. */
static void groom_from_export(const ExportFile &e,
                              const int strand_step,
                              const bool render_reference,
                              FurGroom &groom)
{
  groom = FurGroom();
  const size_t num_strands = e.strand_points.size();
  const size_t keep = (num_strands + size_t(strand_step) - 1) / size_t(strand_step);
  groom.strand_num_cvs.reserve(keep);
  groom.root_triangle.reserve(keep);
  groom.root_bary.reserve(keep);
  groom.strand_color.reserve(keep);
  groom.cvs.reserve(e.radius.size() / size_t(strand_step) + 64);
  groom.radius.reserve(e.radius.size() / size_t(strand_step) + 64);
  /* The reference fur is baked at the render frame, so it renders through the
   * same path with the render frame's skin as rest pose: no deformation. */
  const vector<float> &src = render_reference ? e.reference : e.points;
  size_t point = 0;
  for (size_t s = 0; s < num_strands; s++) {
    const int n = e.strand_points[s];
    if (s % size_t(strand_step) == 0) {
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
  if (!e.skin_rest.empty() && !render_reference) {
    for (size_t i = 0; i + 2 < e.skin_rest.size(); i += 3) {
      groom.skin_rest.push_back(make_float3(e.skin_rest[i + 0], e.skin_rest[i + 1], e.skin_rest[i + 2]));
    }
  }
  else {
    for (const ExportMesh &m : e.meshes) {
      if (m.flags & 1) {
        for (size_t i = 0; i + 2 < m.P.size(); i += 3) {
          groom.skin_rest.push_back(make_float3(m.P[i + 0], m.P[i + 1], m.P[i + 2]));
        }
        break;
      }
    }
  }
}

/* Plan item 5: with copies, the furs name the input file as their groom file,
 * so FurProcedural reads and binds it once and every copy's fur shares that
 * binding, as furs reading one groom file do in Gaffer. The first read takes
 * the groom already made from the file read at the start; a read after that
 * (none is expected) reads the file again. */
static string herd_groom_path;
static int herd_strand_step = 1;
static FurGroom herd_pending_groom;
static bool herd_groom_pending = false;

static bool herd_groom_loader(const string &filepath,
                              const string & /*prim_path*/,
                              FurGroom &r_groom,
                              string &r_error)
{
  if (filepath != herd_groom_path) {
    r_error = "bicycles_alabtest reads no groom file but its input (" + filepath + ")";
    return false;
  }
  if (herd_groom_pending) {
    r_groom = std::move(herd_pending_groom);
    herd_groom_pending = false;
    return true;
  }
  ExportFile e;
  if (!read_file(filepath, e, r_error)) {
    return false;
  }
  groom_from_export(e, herd_strand_step, false, r_groom);
  return true;
}

/* The skin mesh of `e`, or null. */
static const ExportMesh *export_skin(const ExportFile &e)
{
  for (const ExportMesh &m : e.meshes) {
    if (m.flags & 1) {
      return &m;
    }
  }
  return nullptr;
}

static BoundBox mesh_bounds(const ExportMesh &m)
{
  BoundBox b = BoundBox::empty;
  for (size_t i = 0; i + 2 < m.P.size(); i += 3) {
    b.grow(make_float3(m.P[i], m.P[i + 1], m.P[i + 2]));
  }
  return b;
}

/* Plan item 5: where copy `k` (1 and up) of the character goes, as gaffer.sh
 * --herd places it: its skin moved back onto the first skin's centre, then
 * `slot` steps of 0.9 skin widths across the camera's line of sight (slots 1,
 * -1, 2, -2, ... for copies 1, 2, 3, 4, ...). The width is the first skin's
 * extent along that direction. tools/bicycles/headtohead/stock_alabtest.cpp
 * places copies the same way. */
static float3 herd_offset(const ExportMesh &skin0,
                          const BoundBox &bounds_k,
                          const double *cam_m,
                          const int k)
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
  Args args;
  if (!parse(argc, argv, args)) {
    return 1;
  }
  /* The anonymous RAM the memory governor keeps under its budget, at its
   * peak: "Peak anonymous RSS" below. */
  MemoryPeakSampler peak_sampler;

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
  /* Plan item 5: the copies at other frames, read whole (their files have no
   * fur), each checked against the first: the same skin topology and the same
   * motion steps. */
  const ExportMesh *skin0 = export_skin(e);
  const bool herd = !args.herd_inputs.empty() || args.copies > 1;
  if (herd && skin0 == nullptr) {
    fprintf(stderr, "Error: --herd-input and --copies need a skin mesh in %s\n", args.input.c_str());
    return 2;
  }
  if (herd && (args.no_fur || e.strand_points.empty())) {
    fprintf(stderr, "Error: --herd-input and --copies need fur in %s\n", args.input.c_str());
    return 2;
  }
  vector<ExportFile> herd_files(args.herd_inputs.size());
  for (size_t h = 0; h < args.herd_inputs.size(); h++) {
    ExportFile &c = herd_files[h];
    if (!read_file(args.herd_inputs[h], c, error)) {
      fprintf(stderr, "Error: %s\n", error.c_str());
      return 2;
    }
    const ExportMesh *skin_c = export_skin(c);
    if (skin_c == nullptr || skin_c->P.size() != skin0->P.size() || skin_c->tris != skin0->tris ||
        c.meshes.size() != e.meshes.size() || c.motion_steps != e.motion_steps ||
        c.motion_P.size() != e.motion_P.size())
    {
      fprintf(stderr,
              "Error: %s is not a copy of %s: it needs the same meshes, skin topology and motion "
              "steps\n",
              args.herd_inputs[h].c_str(),
              args.input.c_str());
      return 2;
    }
    for (size_t mi = 0; mi < c.meshes.size(); mi++) {
      if (c.meshes[mi].P.size() != e.meshes[mi].P.size()) {
        fprintf(stderr,
                "Error: %s is not a copy of %s: mesh %s has %zu vertices there and %zu here\n",
                args.herd_inputs[h].c_str(),
                args.input.c_str(),
                e.meshes[mi].name.c_str(),
                e.meshes[mi].P.size() / 3,
                c.meshes[mi].P.size() / 3);
        return 2;
      }
    }
    if (!c.strand_points.empty()) {
      printf("%s holds fur of its own, left out: copies take the fur of %s\n",
             args.herd_inputs[h].c_str(),
             args.input.c_str());
    }
    c.strand_points.clear();
    vector<float>().swap(c.points);
    vector<float>().swap(c.radius);
    vector<float>().swap(c.colour);
    vector<float>().swap(c.reference);
    vector<float>().swap(c.skin_rest);
    printf("Herd copy %zu: %s, frame %u\n", h + 1, args.herd_inputs[h].c_str(), c.frame);
  }
  /* Where each copy goes: copy k at herd_offsets[k] (the first stays). */
  const int num_copies = herd ? (args.herd_inputs.empty() ? args.copies : int(herd_files.size()) + 1) : 1;
  vector<float3> herd_offsets(size_t(num_copies), zero_float3());
  for (int k = 1; k < num_copies; k++) {
    const BoundBox bk = args.herd_inputs.empty() ? mesh_bounds(*skin0) :
                                                   mesh_bounds(*export_skin(herd_files[size_t(k - 1)]));
    herd_offsets[size_t(k)] = herd_offset(*skin0, bk, e.cam_m, k);
  }
  if (herd) {
    printf("Herd: %d stoats, %s\n",
           num_copies,
           args.herd_inputs.empty() ? "instances at the same frame sharing one fur" :
                                      "each at its own frame with its own fur, one groom");
  }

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
  unique_ptr<OIIOOutputDriver> output_driver = make_unique<OIIOOutputDriver>(
      args.output, "combined", [](const string &s) { printf("%s\n", s.c_str()); });
  Scene *scene = session->scene.get();
  output_driver->set_metadata_function([scene]() {
    return vector<std::pair<string, string>>{{"bicycles:degradation", scene->degradation()}};
  });
  session->set_output_driver(std::move(output_driver));

  /* Motion blur when the file has motion steps (version 3) and --motion is
   * not 0. */
  const bool use_motion = args.motion && e.motion_steps >= 3 &&
                          e.cam_motion.size() == size_t(e.motion_steps) * 16 &&
                          e.motion_P.size() == e.meshes.size();
  if (use_motion) {
    printf("Motion blur: %u motion steps over a shutter of %g frames (meshes, fur and camera)\n",
           e.motion_steps,
           double(e.shutter));
  }
  else {
    printf("Motion blur: off%s\n",
           e.motion_steps >= 3 ? " (--motion 0)" : " (no motion steps in the file)");
  }

  /* USD camera: row vectors, looks down -Z. Cycles: column vectors, looks
   * down +Z, hence the flip of the third column. */
  {
    Camera *camera = scene->camera;
    float focal = e.focal;
    BoundBox bounds = BoundBox::empty;
    if (args.aim_skin > 0.0f) {
      for (const ExportMesh &m : e.meshes) {
        if (m.flags & 1) {
          for (size_t i = 0; i + 2 < m.P.size(); i += 3) {
            bounds.grow(make_float3(m.P[i], m.P[i + 1], m.P[i + 2]));
          }
        }
      }
      /* With copies, aimed at the middle of the whole herd. */
      for (int k = 1; k < num_copies; k++) {
        const ExportMesh &mk = args.herd_inputs.empty() ? *skin0 :
                                                          *export_skin(herd_files[size_t(k - 1)]);
        const BoundBox bk = mesh_bounds(mk);
        bounds.grow(bk.min + herd_offsets[size_t(k)]);
        bounds.grow(bk.max + herd_offsets[size_t(k)]);
      }
      if (!bounds.valid()) {
        fprintf(stderr, "Error: --aim-skin needs a skin mesh in the file\n");
        return 2;
      }
      focal *= args.aim_skin;
    }
    /* With --aim-skin, the camera keeps its position (at every motion step)
     * and is aimed at the centre of the skin at the render frame. */
    auto camera_tfm = [&](const double *m) {
      Transform tfm;
      tfm.x = make_float4(float(m[0]), float(m[4]), -float(m[8]), float(m[12]));
      tfm.y = make_float4(float(m[1]), float(m[5]), -float(m[9]), float(m[13]));
      tfm.z = make_float4(float(m[2]), float(m[6]), -float(m[10]), float(m[14]));
      if (args.aim_skin > 0.0f) {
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
      array<Transform> motion(e.motion_steps);
      for (uint32_t t = 0; t < e.motion_steps; t++) {
        motion[t] = camera_tfm(e.cam_motion.data() + size_t(t) * 16);
      }
      camera->set_motion(motion);
      camera->set_shuttertime(e.shutter);
    }
    camera->set_full_width(width);
    camera->set_full_height(height);
    /* The auto viewplane spans [-1, 1] along the shorter side. */
    const float short_aperture = min(e.h_aperture, e.v_aperture);
    camera->set_fov(2.0f * atanf(0.5f * short_aperture / focal));
    camera->set_nearclip(max(e.near_clip, 1e-3f));
    camera->set_farclip(e.far_clip);
    camera->compute_auto_viewplane();
  }
  scene->integrator->set_motion_blur(use_motion);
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

  /* Meshes: the first character's, then each copy's at its own frame (plan
   * item 5), each copy's objects moved to its place. */
  Object *skin_object = nullptr;
  const Mesh *skin_mesh = nullptr;
  vector<Object *> herd_skins;
  vector<Object *> first_objects;
  for (int copy = 0; copy < int(herd_files.size()) + 1; copy++) {
    ExportFile &ef = copy == 0 ? e : herd_files[size_t(copy - 1)];
    const string suffix = copy == 0 ? string() : string_printf("_herd%d", copy);
    const Transform place = transform_translate(herd_offsets.size() > size_t(copy) ? herd_offsets[size_t(copy)] :
                                                                                   zero_float3());
    for (size_t mi = 0; mi < ef.meshes.size(); mi++) {
      const ExportMesh &m = ef.meshes[mi];
      Mesh *mesh = scene->create_node<Mesh>();
      mesh->name = ustring(m.name + suffix);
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
      /* The mesh at every motion step: the middle one is the render frame (the
       * mesh's own positions, attribute step 0), the others follow it in time
       * order. */
      if (use_motion) {
        mesh->set_use_motion_blur(true);
        mesh->set_motion_steps(e.motion_steps);
        Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
        attr_P->add_motion(mesh);
        const vector<float> &steps = ef.motion_P[mi];
        for (int t = 0; t < int(e.motion_steps); t++) {
          const int step = attr_P->time_step_to_attr_step(t, int(e.motion_steps));
          if (step == 0) {
            continue;
          }
          packed_float3 *dst = attr_P->data_for_write<packed_float3>(step);
          const float *src = steps.data() + size_t(t) * nverts * 3;
          for (size_t i = 0; i < nverts; i++) {
            dst[i] = make_float3(src[i * 3 + 0], src[i * 3 + 1], src[i * 3 + 2]);
          }
        }
        vector<float>().swap(ef.motion_P[mi]);
      }
      Object *object = scene->create_node<Object>();
      object->name = mesh->name;
      object->set_geometry(mesh);
      object->set_tfm(place);
      if (copy == 0) {
        first_objects.push_back(object);
      }
      if (m.flags & 1) {
        if (copy == 0) {
          skin_object = object;
          skin_mesh = mesh;
        }
        else {
          herd_skins.push_back(object);
        }
        if (args.subdiv) {
          match_dicing_camera(scene);
          make_subdivision_skin(mesh, Mesh::SUBDIVISION_CATMULL_CLARK);
        }
      }
    }
    /* A copy's meshes are in the scene now: its file is not needed. */
    if (copy > 0) {
      ef = ExportFile();
    }
  }
  /* Plan item 5, --copies: instances of the first character at the same frame,
   * its meshes shared, its fur placed on each (FurProcedural's instance
   * objects), as Cycles shares instanced geometry. */
  vector<Object *> instance_skins;
  for (int k = 1; args.herd_inputs.empty() && k < num_copies; k++) {
    for (Object *source : first_objects) {
      Object *object = scene->create_node<Object>();
      object->name = ustring(string(source->name.c_str()) + string_printf("_copy%d", k));
      object->set_geometry(source->get_geometry());
      object->set_tfm(transform_translate(herd_offsets[size_t(k)]));
      if (source == skin_object) {
        instance_skins.push_back(object);
      }
    }
  }
  if (args.compare && skin_object == nullptr) {
    fprintf(stderr, "Error: --compare needs a skin mesh in the file\n");
    session.reset();
    return 2;
  }

  /* Fur, through FurProcedural with the test-only binding. */
  FurProcedural *fur = nullptr;
  vector<FurProcedural *> herd_furs;
  if (!args.no_fur) {
    FurGroom groom;
    const size_t num_strands = e.strand_points.size();
    groom_from_export(e, args.strand_step, args.render_reference, groom);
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
    fur->set_keep_host_data(args.keep_host_data || args.compare);
    if (herd_files.empty()) {
      fur->set_groom(std::move(groom));
    }
    else {
      /* Plan item 5: every fur names the input file, so its groom is read and
       * bound once and shared by every copy's fur. */
      herd_groom_path = args.input;
      herd_strand_step = args.strand_step;
      herd_pending_groom = std::move(groom);
      herd_groom_pending = true;
      fur_register_groom_loader(herd_groom_loader);
      fur->set_filepath(ustring(args.input));
      for (size_t h = 0; h < herd_skins.size(); h++) {
        FurProcedural *copy_fur = scene->create_node<FurProcedural>();
        copy_fur->name = ustring(string_printf("stoat_fur_herd%zu", h + 1));
        copy_fur->set_skin_object(herd_skins[h]);
        copy_fur->set_shader(fur->get_shader());
        copy_fur->set_strands_per_chunk(args.chunk);
        copy_fur->set_keep_host_data(args.keep_host_data);
        copy_fur->set_filepath(ustring(args.input));
        herd_furs.push_back(copy_fur);
      }
    }
    if (!instance_skins.empty()) {
      array<Node *> instances;
      for (Object *object : instance_skins) {
        instances.push_back_slow(object);
      }
      fur->set_instance_objects(instances);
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
    /* Cancel from another thread, the way a host stops a render, unless the
     * render ended first. A transient error the degradation ladder clears
     * again does not end it. */
    std::atomic<bool> done{false};
    std::thread canceller([&]() {
      while (!done && time_dt() - t0 < args.cancel_after) {
        time_sleep(0.01);
      }
      if (!done) {
        session->progress.set_cancel("Cancelled by --cancel-after");
      }
    });
    session->wait();
    done = true;
    canceller.join();
  }
  else {
    session->wait();
  }
  const double t1 = time_dt();
  const bool cancelled = session->progress.get_cancel();
  /* The anonymous RAM the render holds once it is done: the device scene, the
   * BVH, the render buffers and, unless released, the fur's host data. */
  const size_t rss_after = memory_read_process_rss();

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
    printf("Linear curves: %zu of %zu chunks, %zu strands\n",
           fur->num_chunks_linear(),
           fur->num_chunks(),
           fur->num_strands_linear());
    printf("Strand LOD: level %d, %zu strands left out\n",
           fur->strand_lod_level(),
           fur->num_strands_lod());
    if (herd) {
      /* The first fur at its own placement and at each instance's. */
      size_t rendered = 0, shared = 0;
      for (const FurProcedural *f : herd_furs) {
        rendered += f->num_strands_rendered();
        shared += f->binding_shared() ? 1 : 0;
      }
      printf("Herd fur: %zu strands rendered in %zu furs over %d stoats, groom reads %zu, %zu furs "
             "sharing the first fur's binding\n",
             rendered + fur->num_strands_rendered() * (instance_skins.size() + 1),
             herd_furs.size() + 1,
             num_copies,
             fur_num_groom_reads(),
             shared);
    }
  }
  printf("Degradation: %s\n", scene->degradation().c_str());
  printf("Heap allocator: %s\n", memory_heap_allocator_name(memory_heap_allocator()));
  if (fur) {
    printf("Fur host data released: %s, %.1f MiB\n",
           fur->host_data_released() ? "yes" : "no",
           double(fur->host_bytes_released()) / double(1 << 20));
    printf("Fur keys freed before the BVH build: %.1f MiB\n",
           double(fur->keys_bytes_released_before_bvh()) / double(1 << 20));
  }
  printf("Anonymous RSS after render %.1f MiB\n", double(rss_after) / double(1 << 20));
  printf("Time %.2f s\n", t1 - t0);
  printf("%s\n", MemoryGovernor::instance().describe().c_str());
#ifndef _WIN32
  struct rusage usage;
  getrusage(RUSAGE_SELF, &usage);
  printf("Peak RSS %.1f MiB\n", double(usage.ru_maxrss) / 1024.0);
  printf("Peak anonymous RSS %.1f MiB\n", double(peak_sampler.peak()) / double(1 << 20));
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

  printf("Embree after render %zu bytes\n", MemoryGovernor::instance().embree_bytes());
  session.reset();
  printf("Embree after the session ended %zu bytes\n", MemoryGovernor::instance().embree_bytes());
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
