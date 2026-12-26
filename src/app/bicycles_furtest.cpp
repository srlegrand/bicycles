/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* bicycles_furtest: renders a deforming furred sphere through FurProcedural.
 *
 * Exercises render-time binding, motion blur from skin motion, chunking and the
 * memory governor without a host application. */

#include <cerrno>
#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <new>
#include <random>
#include <atomic>
#include <sstream>
#include <thread>

#include <OpenImageIO/imagebuf.h>
#include <OpenImageIO/imagebufalgo.h>

#ifndef _WIN32
#  include <sys/resource.h>
#endif

#include "device/device.h"
#include "scene/background.h"
#include "scene/camera.h"
#include "util/colorspace.h"
#include "scene/fur.h"
#include "scene/image.h"
#include "scene/image_loader.h"
#include "scene/integrator.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "scene/stats.h"
#include "session/buffers.h"
#include "session/session.h"

#include "util/log.h"
#include "util/memory_governor.h"
#include "util/path.h"
#include "util/spill_alloc.h"
#include "util/string.h"
#include "util/time.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include "app/bicycles_subd_skin.h"
#include "app/oiio_output_driver.h"

using namespace ccl;

struct Args {
  int strands = 200000;
  int cvs = 8;
  int samples = 16;
  int width = 640;
  int height = 480;
  int chunk = 1000000;
  bool motion = true;
  /* Motion steps of the skin (time steps, shutter open to close), odd. */
  int motion_steps = 3;
  /* Leave the fur without a skin object. */
  bool no_skin = false;
  /* 1: the skin is a Catmull-Clark subdivision mesh (linear in builds without
   * OpenSubdiv), 2: the same with a corner outside its vertices. */
  int subdiv = 0;
  /* Cancel the render this many seconds after it starts, 0 for never. */
  double cancel_after = 0.0;
  /* With --rerender, cancel the second render this many seconds after it
   * starts, 0 for never. */
  double rerender_cancel_after = 0.0;
  /* Samples of the second render, 0 for --samples. */
  int rerender_samples = 0;
  /* Curve shape of the scene: thick (Catmull-Rom), linear or ribbon. */
  CurveShapeType hair_shape = CURVE_THICK;
  /* Distance of the camera from the sphere's centre. */
  double camera_distance = 4.2;
  /* Furred spheres side by side, each an object placing the same skin mesh. */
  int instances = 1;
  /* Instances share one fur (FurProcedural's instance objects), or each gets
   * a fur of its own (as before instances could share). */
  bool share_fur = true;
  /* Also hand the fur an instance object holding another mesh. */
  bool instance_mismatch = false;
  /* Each instance after the first holds a mesh of its own, built as the skin
   * is (the same cage), as hosts give copies of a subdivision skin; 2 moves
   * one vertex of the last copy (wrong way: no fur there). */
  int instance_meshes = 0;
  /* The fur's own ray visibility and holdout on each instance after the
   * first (FurProcedural's instance_visibility and instance_holdout), as
   * given, any length; empty leaves the fur's own. */
  vector<int> instance_fur_visibility;
  vector<int> instance_fur_holdout;
  /* What colours the fur: 0 its Principled Hair defaults, 1 its Object Info
   * Color, 2 an object attribute `tint` (Attribute node). With 1 or 2 each
   * skin object gets an object colour and a `tint` of its own, so a fur
   * taking its placement's shows which. */
  int fur_color_source = 0;
  /* The fur's own object colour and `tint` attribute per skin object, as
   * R,G,B triples in the order of the skin objects: shared, the first goes
   * to the fur (color, set_attributes) and the others to its instance
   * objects (instance_colors, set_instance_attributes); not shared, each to
   * that object's own fur. A triple with a negative component takes the
   * placement's (no `tint` of the fur's own there). Empty: none given. */
  vector<float> fur_colors;
  vector<float> fur_tints;
  /* Added to the skin's X position (a single skin sits at the origin), so a
   * static transform moves the fur's keys into world space. */
  double skin_offset = 0.0;
  /* Keep the fur's host data after the scene update instead of releasing it
   * (plan item 4), to compare memory. */
  bool keep_host_data = false;
  /* After the render, tag the skin modified and render again into
   * OUTPUT_rerender.EXT: the fur, released after the first update, must be
   * made again, the same image. */
  bool rerender = false;
  /* Start the fur at this strand LOD level (0 to 8), whatever the budget. */
  int strand_lod = 0;
  /* An image texture of this many MiB on the skin (float RGBA, made in
   * memory), so the device holds a large texture, 0 for none. */
  int texture_mb = 0;
  /* An image file for the skin's colour instead, read by Cycles' image
   * loader: a tiled, mipmapped file (a .tx) goes through Cycles' texture
   * cache, its tiles loaded while rendering, unless --texture-cache 0. */
  string texture_file;
  bool texture_cache = true;
  /* Write --texture-file as a tiled, MIP-mapped float checker of this many
   * pixels a side, in tiles of make_texture_tile pixels, and exit without
   * rendering: a texture for the texture cache, made without any tool. */
  int make_texture_size = 0;
  /* With --rerender: the camera's distance for the render made again, 0 to
   * keep it (a closer camera reads textures at finer MIP levels). */
  double rerender_camera_distance = 0.0;
  int make_texture_tile = 0;
  string output = "furtest.png";
  string log_level;
};

/* Whole-string integer, so "--strands 1e6" or "--strands lots" is refused
 * instead of read as 1 or 0. */
static bool parse_int(const char *v, int &r_value)
{
  char *end = nullptr;
  errno = 0;
  const long n = strtol(v, &end, 10);
  if (end == v || *end != '\0' || errno != 0 || n < INT_MIN || n > INT_MAX) {
    return false;
  }
  r_value = int(n);
  return true;
}

/* A comma separated list of whole numbers, at most 64. */
static bool parse_int_list(const char *v, vector<int> &r_values)
{
  r_values.clear();
  string text(v);
  size_t start = 0;
  while (true) {
    const size_t comma = text.find(',', start);
    const string item = text.substr(start, comma == string::npos ? string::npos : comma - start);
    int value = 0;
    if (!parse_int(item.c_str(), value) || r_values.size() >= 64) {
      return false;
    }
    r_values.push_back(value);
    if (comma == string::npos) {
      return true;
    }
    start = comma + 1;
  }
}

/* A comma separated list of finite numbers, a whole number of R,G,B triples,
 * at most 64 of them. */
static bool parse_triples(const char *v, vector<float> &r_values)
{
  r_values.clear();
  string text(v);
  size_t start = 0;
  while (true) {
    const size_t comma = text.find(',', start);
    const string item = text.substr(start, comma == string::npos ? string::npos : comma - start);
    char *end = nullptr;
    errno = 0;
    const double value = item.empty() ? 0.0 : strtod(item.c_str(), &end);
    if (item.empty() || end == nullptr || *end != '\0' || errno != 0 || !std::isfinite(value) ||
        std::fabs(value) > 1e6 || r_values.size() >= 64 * 3)
    {
      return false;
    }
    r_values.push_back(float(value));
    if (comma == string::npos) {
      return r_values.size() % 3 == 0;
    }
    start = comma + 1;
  }
}

/* The fur's own `tint` object attribute from an R,G,B triple: none when a
 * component is negative, so the placement's is taken. */
static vector<ParamValue> fur_tint(const float *rgb)
{
  vector<ParamValue> list;
  if (rgb[0] >= 0.0f && rgb[1] >= 0.0f && rgb[2] >= 0.0f) {
    list.push_back(ParamValue(ustring("tint"), TypeColor, 1, rgb));
  }
  return list;
}

static void usage()
{
  fprintf(stderr,
          "Usage: bicycles_furtest [--strands N] [--cvs N] [--samples N] [--width N] [--height N]\n"
          "                        [--chunk N] [--motion 0|1] [--motion-steps N] [--no-skin 0|1]\n"
          "                        [--subdiv 0|1|2] [--cancel-after SECONDS]\n"
          "                        [--hair-shape thick|linear|ribbon] [--camera-distance D]\n"
          "                        [--instances N] [--share-fur 0|1] [--instance-mismatch 0|1]\n"
          "                        [--instance-meshes 0|1|2] [--skin-offset X]\n"
          "                        [--instance-fur-visibility V,...] [--instance-fur-holdout H,...]\n"
          "                        [--fur-color-source 0|1|2] [--fur-colors R,G,B,...]\n"
          "                        [--fur-tints R,G,B,...]\n"
          "                        [--keep-host-data 0|1] [--rerender 0|1] [--strand-lod N]\n"
          "                        [--texture-mb N] [--texture-file FILE] [--texture-cache 0|1]\n"
          "                        [--make-texture SIZE,TILE] [--rerender-camera-distance D]\n"
          "                        [--rerender-samples N]\n"
          "                        [--rerender-cancel-after SECONDS]\n"
          "                        [--log-level error|warning|info|debug]\n"
          "                        [--output FILE]\n");
}

static bool parse(const int argc, const char **argv, Args &a)
{
  if ((argc - 1) % 2 != 0) {
    usage();
    return false;
  }
  bool ok = true;
  for (int i = 1; i + 1 < argc; i += 2) {
    const string k = argv[i];
    const char *v = argv[i + 1];
    if (k == "--strands") {
      ok &= parse_int(v, a.strands);
    }
    else if (k == "--cvs") {
      ok &= parse_int(v, a.cvs);
    }
    else if (k == "--samples") {
      ok &= parse_int(v, a.samples);
    }
    else if (k == "--width") {
      ok &= parse_int(v, a.width);
    }
    else if (k == "--height") {
      ok &= parse_int(v, a.height);
    }
    else if (k == "--chunk") {
      ok &= parse_int(v, a.chunk);
    }
    else if (k == "--motion") {
      a.motion = atoi(v) != 0;
    }
    else if (k == "--motion-steps") {
      ok &= parse_int(v, a.motion_steps) && a.motion_steps >= 3 && a.motion_steps <= 129 &&
            a.motion_steps % 2 == 1;
    }
    else if (k == "--log-level") {
      /* Cycles' own levels; debug names every device buffer as it is made. */
      const string level = v;
      ok &= level == "error" || level == "warning" || level == "info" || level == "debug";
      a.log_level = level;
    }
    else if (k == "--output") {
      a.output = v;
    }
    else if (k == "--no-skin") {
      a.no_skin = atoi(v) != 0;
    }
    else if (k == "--cancel-after") {
      a.cancel_after = atof(v);
    }
    else if (k == "--rerender-samples") {
      ok &= parse_int(v, a.rerender_samples) && a.rerender_samples >= 1;
    }
    else if (k == "--rerender-cancel-after") {
      char *end = nullptr;
      a.rerender_cancel_after = strtod(v, &end);
      ok &= end != v && *end == '\0' && a.rerender_cancel_after >= 0.0 &&
            a.rerender_cancel_after < 1e9;
    }
    else if (k == "--hair-shape") {
      const string shape = v;
      if (shape == "thick") {
        a.hair_shape = CURVE_THICK;
      }
      else if (shape == "linear") {
        a.hair_shape = CURVE_THICK_LINEAR;
      }
      else if (shape == "ribbon") {
        a.hair_shape = CURVE_RIBBON;
      }
      else {
        ok = false;
      }
    }
    else if (k == "--camera-distance") {
      char *end = nullptr;
      a.camera_distance = strtod(v, &end);
      ok &= end != v && *end == '\0' && a.camera_distance >= 1.5 && a.camera_distance <= 1e5;
    }
    else if (k == "--subdiv") {
      ok &= parse_int(v, a.subdiv) && a.subdiv >= 0 && a.subdiv <= 2;
    }
    else if (k == "--instances") {
      ok &= parse_int(v, a.instances) && a.instances >= 1 && a.instances <= 64;
    }
    else if (k == "--share-fur") {
      int b = 0;
      ok &= parse_int(v, b) && (b == 0 || b == 1);
      a.share_fur = b != 0;
    }
    else if (k == "--instance-mismatch") {
      int b = 0;
      ok &= parse_int(v, b) && (b == 0 || b == 1);
      a.instance_mismatch = b != 0;
    }
    else if (k == "--instance-fur-visibility") {
      ok &= parse_int_list(v, a.instance_fur_visibility);
    }
    else if (k == "--instance-fur-holdout") {
      ok &= parse_int_list(v, a.instance_fur_holdout);
    }
    else if (k == "--fur-color-source") {
      ok &= parse_int(v, a.fur_color_source) && a.fur_color_source >= 0 &&
            a.fur_color_source <= 2;
    }
    else if (k == "--fur-colors") {
      ok &= parse_triples(v, a.fur_colors);
    }
    else if (k == "--fur-tints") {
      ok &= parse_triples(v, a.fur_tints);
    }
    else if (k == "--skin-offset") {
      char *end = nullptr;
      a.skin_offset = strtod(v, &end);
      ok &= end != v && *end == '\0' && a.skin_offset >= -100.0 && a.skin_offset <= 100.0;
    }
    else if (k == "--keep-host-data") {
      int b = 0;
      ok &= parse_int(v, b) && (b == 0 || b == 1);
      a.keep_host_data = b != 0;
    }
    else if (k == "--rerender") {
      int b = 0;
      ok &= parse_int(v, b) && (b == 0 || b == 1);
      a.rerender = b != 0;
    }
    else if (k == "--strand-lod") {
      ok &= parse_int(v, a.strand_lod) && a.strand_lod >= 0 && a.strand_lod <= 8;
    }
    else if (k == "--texture-mb") {
      ok &= parse_int(v, a.texture_mb) && a.texture_mb >= 0 && a.texture_mb <= 65536;
    }
    else if (k == "--texture-file") {
      a.texture_file = v;
      ok &= !a.texture_file.empty();
    }
    else if (k == "--rerender-camera-distance") {
      char *end = nullptr;
      a.rerender_camera_distance = strtod(v, &end);
      ok &= end != v && *end == '\0' && a.rerender_camera_distance >= 1.5 &&
            a.rerender_camera_distance <= 1e5;
    }
    else if (k == "--make-texture") {
      /* SIZE,TILE: a power of two tile from 16 to 4096, a size from 16 to 16384. */
      const string spec = v;
      const string::size_type comma = spec.find(',');
      ok &= comma != string::npos &&
            parse_int(spec.substr(0, comma).c_str(), a.make_texture_size) &&
            parse_int(spec.substr(comma + 1).c_str(), a.make_texture_tile) &&
            a.make_texture_size >= 16 && a.make_texture_size <= 16384 &&
            a.make_texture_tile >= 16 && a.make_texture_tile <= 4096 &&
            (a.make_texture_tile & (a.make_texture_tile - 1)) == 0;
    }
    else if (k == "--texture-cache") {
      int b = 0;
      ok &= parse_int(v, b) && (b == 0 || b == 1);
      a.texture_cache = b != 0;
    }
    else if (k == "--instance-meshes") {
      ok &= parse_int(v, a.instance_meshes) && a.instance_meshes >= 0 && a.instance_meshes <= 2;
    }
    else {
      fprintf(stderr, "Unknown option %s\n", k.c_str());
      usage();
      return false;
    }
  }
  /* 0 strands is an empty groom, which renders without fur. Fewer than 2
   * control points per strand reach FurProcedural, which refuses the groom. */
  if (!ok || a.strands < 0 || a.cvs < 0 || a.cvs > 1024 || a.samples < 1 || a.width < 1 ||
      a.width > 16384 || a.height < 1 || a.height > 16384 || a.chunk < 1 ||
      !(a.cancel_after >= 0.0 && a.cancel_after < 1e9) ||
      (a.texture_mb > 0 && !a.texture_file.empty()) ||
      (a.make_texture_size > 0 && a.texture_file.empty()))
  {
    usage();
    return false;
  }
  return true;
}

/* Bytes build_groom needs for the groom itself, before any render data. */
static size_t groom_bytes(const int strands, const int cvs)
{
  const size_t n = size_t(strands), c = size_t(cvs);
  return n * c * (sizeof(float3) + sizeof(float)) + n * (sizeof(int) * 2 + sizeof(float2));
}

/* A float RGBA image made in memory, about `mb` MiB: a soft checker of the
 * skin's colour, so the texture shows in the picture. */
class CheckerLoader : public ImageLoader {
 public:
  explicit CheckerLoader(const int mb) : mb_(mb)
  {
    side_ = std::max<int64_t>(
        1, int64_t(std::sqrt(double(size_t(mb) << 20) / double(4 * sizeof(float)))));
  }

  bool load_metadata(ImageMetaData &metadata,
                     const ImageLoaderParams & /*params*/,
                     Progress & /*progress*/) override
  {
    metadata.width = side_;
    metadata.height = side_;
    metadata.channels = 4;
    metadata.type = IMAGE_DATA_TYPE_FLOAT4;
    metadata.is_compressible_as_srgb = false;
    return true;
  }

  bool load_pixels(const ImageMetaData & /*metadata*/, void *pixels) override
  {
    float *p = static_cast<float *>(pixels);
    const int64_t cell = std::max<int64_t>(1, side_ / 16);
    for (int64_t y = 0; y < side_; y++) {
      for (int64_t x = 0; x < side_; x++) {
        const float f = ((x / cell + y / cell) % 2) ? 1.0f : 0.8f;
        float *px = p + (y * side_ + x) * 4;
        px[0] = 0.6f * f;
        px[1] = 0.45f * f;
        px[2] = 0.35f * f;
        px[3] = 1.0f;
      }
    }
    return true;
  }

  string name() const override
  {
    return string_printf("checker_%dmb", mb_);
  }

  bool equals(const ImageLoader &other) const override
  {
    return mb_ == static_cast<const CheckerLoader &>(other).mb_;
  }

 private:
  int mb_;
  int64_t side_ = 1;
};

static Shader *make_shader(Scene *scene,
                           const char *name,
                           const char *output,
                           ShaderNode *(*build)(ShaderGraph *))
{
  Shader *shader = scene->create_node<Shader>();
  shader->name = ustring(name);
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  ShaderNode *node = build(graph.get());
  graph->connect(node->output(output), graph->output()->input("Surface"));
  shader->set_graph(std::move(graph));
  shader->tag_update(scene);
  return shader;
}

/* UV sphere of radius 1. */
static void build_sphere(Mesh *mesh, const int rings, const int segments)
{
  const int nverts = (rings - 1) * segments + 2;
  const int ntris = segments * 2 + (rings - 2) * segments * 2;
  mesh->resize_mesh(nverts, ntris);
  packed_float3 *P = mesh->get_position_for_write();
  int v = 0;
  P[v++] = make_float3(0.0f, 1.0f, 0.0f);
  for (int r = 1; r < rings; r++) {
    const float theta = M_PI_F * float(r) / float(rings);
    for (int s = 0; s < segments; s++) {
      const float phi = 2.0f * M_PI_F * float(s) / float(segments);
      P[v++] = make_float3(sinf(theta) * cosf(phi), cosf(theta), sinf(theta) * sinf(phi));
    }
  }
  P[v++] = make_float3(0.0f, -1.0f, 0.0f);

  int *tri = mesh->get_triangles().data();
  int t = 0;
  auto add = [&](int a, int b, int c) {
    tri[t * 3 + 0] = a;
    tri[t * 3 + 1] = b;
    tri[t * 3 + 2] = c;
    t++;
  };
  for (int s = 0; s < segments; s++) {
    add(0, 1 + (s + 1) % segments, 1 + s);
  }
  for (int r = 0; r < rings - 2; r++) {
    for (int s = 0; s < segments; s++) {
      const int a = 1 + r * segments + s;
      const int b = 1 + r * segments + (s + 1) % segments;
      const int c = 1 + (r + 1) * segments + s;
      const int d = 1 + (r + 1) * segments + (s + 1) % segments;
      add(a, b, d);
      add(a, d, c);
    }
  }
  const int last = nverts - 1;
  const int base = 1 + (rings - 2) * segments;
  for (int s = 0; s < segments; s++) {
    add(last, base + s, base + (s + 1) % segments);
  }
  std::fill(mesh->get_smooth().begin(), mesh->get_smooth().end(), true);
  std::fill(mesh->get_shader().begin(), mesh->get_shader().end(), 0);
  mesh->tag_triangles_modified();
  mesh->tag_smooth_modified();
  mesh->tag_shader_modified();
  mesh->tag_position_modified();
}

/* Skin deformation at a time in [-1, 1]: squash and twist around Y. */
static float3 deform(const float3 p, const float t)
{
  const float angle = 0.35f * t * p.y;
  const float squash = 1.0f + 0.15f * t;
  const float c = cosf(angle), s = sinf(angle);
  return make_float3((c * p.x - s * p.z) / sqrtf(squash), p.y * squash, (s * p.x + c * p.z) / sqrtf(squash));
}

static FurGroom build_groom(const Mesh *mesh, const int strands, const int cvs)
{
  FurGroom g;
  const packed_float3 *P = mesh->get_position();
  const array<int> &tris = mesh->get_triangles();
  const int ntris = int(tris.size() / 3);
  std::mt19937 rng(7);
  std::uniform_real_distribution<float> u01(0.0f, 1.0f);
  std::uniform_int_distribution<int> utri(0, ntris - 1);

  g.strand_num_cvs.assign(strands, cvs);
  g.cvs.reserve(size_t(strands) * size_t(std::max(cvs, 0)));
  g.radius.reserve(size_t(strands) * size_t(std::max(cvs, 0)));
  g.root_triangle.resize(strands);
  g.root_bary.resize(strands);
  for (int s = 0; s < strands; s++) {
    const int t = utri(rng);
    float u = u01(rng), v = u01(rng);
    if (u + v > 1.0f) {
      u = 1.0f - u;
      v = 1.0f - v;
    }
    g.root_triangle[s] = t;
    g.root_bary[s] = make_float2(u, v);
    const float3 a = P[tris[t * 3 + 0]], b = P[tris[t * 3 + 1]], c = P[tris[t * 3 + 2]];
    const float3 root = (1.0f - u - v) * a + u * b + v * c;
    const float3 n = normalize(root);
    const float length = 0.18f + 0.08f * u01(rng);
    for (int k = 0; k < cvs; k++) {
      const float f = (cvs > 1) ? float(k) / float(cvs - 1) : 0.0f;
      /* Grows out along the normal and droops under gravity. */
      const float3 p = root + n * (length * f) + make_float3(0.0f, -0.12f * f * f, 0.0f);
      g.cvs.push_back(p);
      g.radius.push_back(0.004f * (1.0f - 0.9f * f));
    }
  }
  return g;
}

/* A tiled, MIP-mapped float RGBA checker of `size` pixels a side, in tiles of
 * `tile` pixels, at `path` (its format from the extension: .exr or .tx): the
 * kind of file Cycles' texture cache reads tile by tile while rendering. A
 * 512 pixel tile makes the cache's tile pools 260 MiB each, large enough to
 * move to the scratch disk. */
static bool make_texture_file(const string &path, const int size, const int tile)
{
  OIIO::ImageBuf checker(OIIO::ImageSpec(size, size, 4, OIIO::TypeDesc::FLOAT));
  const float c1[4] = {0.6f, 0.45f, 0.35f, 1.0f};
  const float c2[4] = {0.3f, 0.5f, 0.25f, 1.0f};
  const int cell = std::max(1, size / 32);
  if (!OIIO::ImageBufAlgo::checker(checker, cell, cell, 1, c1, c2)) {
    fprintf(stderr, "Could not make the checker: %s\n", checker.geterror().c_str());
    return false;
  }
  OIIO::ImageSpec config;
  config.tile_width = tile;
  config.tile_height = tile;
  config.tile_depth = 1;
  config.attribute("compression", "zip");
  std::stringstream messages;
  if (!OIIO::ImageBufAlgo::make_texture(
          OIIO::ImageBufAlgo::MakeTxTexture, checker, path, config, &messages))
  {
    fprintf(stderr,
            "Could not write the texture %s: %s %s\n",
            path.c_str(),
            OIIO::geterror().c_str(),
            messages.str().c_str());
    return false;
  }
  printf("Wrote %s: %d x %d, tiles of %d\n", path.c_str(), size, size, tile);
  return true;
}

/* What Cycles' texture cache holds once a render is done: images read
 * tile by tile while rendering, and images loaded whole. */
static void print_texture_stats(Scene *scene, const char *which)
{
  RenderStats stats;
  thread_scoped_lock lock(scene->mutex);
  scene->image_manager->collect_statistics(&stats, scene);
  printf("Texture cache after %s: %zu tiled image(s), %lld tile(s) loaded, %.1f MiB of tiles at "
         "the peak, %zu image(s) loaded whole\n",
         which,
         stats.image.tiled_images.size(),
         (long long)stats.image.eviction.tiles_loaded,
         double(stats.image.tiled_images_peak_size) / double(1 << 20),
         stats.image.full_images.entries.size());
}

int main(const int argc, const char **argv)
{
  log_init(nullptr);
  path_init();
  Args args;
  if (!parse(argc, argv, args)) {
    return 1;
  }
  if (!args.log_level.empty()) {
    log_level_set(args.log_level);
  }
  if (args.make_texture_size > 0) {
    const bool written = make_texture_file(
        args.texture_file, args.make_texture_size, args.make_texture_tile);
    return written ? 0 : 2;
  }
  /* The anonymous RAM the memory governor keeps under its budget, at its
   * peak: "Peak anonymous RSS" below. */
  MemoryPeakSampler peak_sampler;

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
  scene_params.hair_shape = args.hair_shape;
  scene_params.use_texture_cache = args.texture_cache;

  unique_ptr<Session> session = make_unique<Session>(session_params, scene_params);
  unique_ptr<OIIOOutputDriver> output_driver = make_unique<OIIOOutputDriver>(
      args.output, "combined", [](const string &s) { printf("%s\n", s.c_str()); });
  Scene *scene = session->scene.get();
  /* The degradation ladder's rungs, in the image as in Blender's and Gaffer's. */
  output_driver->set_metadata_function([scene]() {
    return vector<std::pair<string, string>>{{"bicycles:degradation", scene->degradation()}};
  });
  session->set_output_driver(std::move(output_driver));

  /* Camera looking at the origin from -Z. */
  Camera *camera = scene->camera;
  camera->set_matrix(transform_translate(0.0f, 0.0f, -float(args.camera_distance)));
  camera->set_full_width(args.width);
  camera->set_full_height(args.height);
  camera->set_fov(0.6f);
  camera->set_shuttertime(1.0f);
  camera->compute_auto_viewplane();

  scene->integrator->set_motion_blur(args.motion);

  /* World: replace the default background graph. */
  {
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    BackgroundNode *bg = graph->create_node<BackgroundNode>();
    bg->set_color(make_float3(0.85f, 0.9f, 1.0f));
    bg->set_strength(1.0f);
    graph->connect(bg->output("Background"), graph->output()->input("Surface"));
    scene->default_background->set_graph(std::move(graph));
    scene->default_background->tag_update(scene);
  }

  Shader *skin_shader = make_shader(scene, "skin", "BSDF", [](ShaderGraph *g) -> ShaderNode * {
    DiffuseBsdfNode *n = g->create_node<DiffuseBsdfNode>();
    n->set_color(make_float3(0.6f, 0.45f, 0.35f));
    return n;
  });
  if (args.texture_mb > 0 || !args.texture_file.empty()) {
    /* The skin's colour from the texture, looked up at its object space
     * position (the sphere has no UVs). */
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    TextureCoordinateNode *coords = graph->create_node<TextureCoordinateNode>();
    ImageTextureNode *image = graph->create_node<ImageTextureNode>();
    image->set_colorspace(u_colorspace_scene_linear);
    if (args.texture_file.empty()) {
      image->handle = scene->image_manager->add_image(make_unique<CheckerLoader>(args.texture_mb),
                                                      image->image_params());
    }
    else {
      /* Read by Cycles' own loader, as hosts' image textures are. */
      image->set_filename(ustring(args.texture_file));
    }
    DiffuseBsdfNode *diffuse = graph->create_node<DiffuseBsdfNode>();
    graph->connect(coords->output("Object"), image->input("Vector"));
    graph->connect(image->output("Color"), diffuse->input("Color"));
    graph->connect(diffuse->output("BSDF"), graph->output()->input("Surface"));
    skin_shader->set_graph(std::move(graph));
    skin_shader->tag_update(scene);
  }
  Shader *fur_shader = make_shader(scene, "fur", "BSDF", [](ShaderGraph *g) -> ShaderNode * {
    return g->create_node<PrincipledHairBsdfNode>();
  });
  if (args.fur_color_source != 0) {
    /* The fur's colour from its object: Object Info Color, or the object
     * attribute `tint`, as a host's custom attribute reaches an Attribute
     * node (Gaffer's user: attributes). */
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    DiffuseBsdfNode *diffuse = graph->create_node<DiffuseBsdfNode>();
    if (args.fur_color_source == 1) {
      ObjectInfoNode *info = graph->create_node<ObjectInfoNode>();
      graph->connect(info->output("Color"), diffuse->input("Color"));
    }
    else {
      AttributeNode *attribute = graph->create_node<AttributeNode>();
      attribute->set_attribute(ustring("tint"));
      graph->connect(attribute->output("Color"), diffuse->input("Color"));
    }
    graph->connect(diffuse->output("BSDF"), graph->output()->input("Surface"));
    fur_shader->set_graph(std::move(graph));
    fur_shader->tag_update(scene);
  }

  /* Skin. */
  Mesh *skin = scene->create_node<Mesh>();
  skin->name = ustring("skin");
  array<Node *> skin_shaders;
  skin_shaders.push_back_slow(skin_shader);
  skin->set_used_shaders(skin_shaders);
  build_sphere(skin, 48, 96);
  /* A groom bigger than the memory budget would be an out-of-memory kill
   * while it is built, before the render can stop cleanly. */
  const size_t need = groom_bytes(args.strands, args.cvs);
  if (!MemoryGovernor::instance().fits_in_ram(need)) {
    fprintf(stderr,
            "Error: a groom of %d strands x %d control points needs %.2f GiB, over the memory "
            "budget\n%s\n",
            args.strands,
            args.cvs,
            double(need) / double(size_t(1) << 30),
            MemoryGovernor::instance().describe().c_str());
    return 2;
  }
  FurGroom groom;
  try {
    groom = build_groom(skin, args.strands, args.cvs);
  }
  catch (const std::bad_alloc &) {
    fprintf(stderr, "Error: out of memory building a groom of %d strands\n", args.strands);
    return 2;
  }

  /* The skin's motion and subdivision, also given to the instances' own
   * meshes (--instance-meshes). */
  auto finish_skin = [&](Mesh *mesh) {
    if (args.motion) {
      mesh->set_use_motion_blur(true);
      mesh->set_motion_steps(args.motion_steps);
      Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
      attr_P->add_motion(mesh);
      const packed_float3 *rest = mesh->get_position();
      const size_t nverts = mesh->num_verts();
      /* Time steps run from shutter open (-1) to close (1); the centre one is
       * the rest pose in attribute step 0, the others follow it in time order. */
      for (int t = 0; t < args.motion_steps; t++) {
        const int step = attr_P->time_step_to_attr_step(t, args.motion_steps);
        if (step == 0) {
          continue;
        }
        const float time = mesh->motion_time(t);
        packed_float3 *dst = attr_P->data_for_write<packed_float3>(step);
        for (size_t i = 0; i < nverts; i++) {
          dst[i] = deform(rest[i], time);
        }
      }
    }

    if (args.subdiv) {
      match_dicing_camera(scene);
      make_subdivision_skin(mesh, Mesh::SUBDIVISION_CATMULL_CLARK);
      if (args.subdiv == 2) {
        /* A host bug: a cage corner past the last vertex. */
        mesh->get_subd_face_corners()[5] = int(mesh->num_verts()) + 7;
      }
    }
  };
  finish_skin(skin);

  /* One object per instance, all placing the same skin mesh, side by side
   * along X. With more than one instance and motion blur, each also moves
   * up over the shutter, by more the further right it is. */
  vector<Object *> skin_objects;
  for (int k = 0; k < args.instances; k++) {
    Object *object = scene->create_node<Object>();
    object->name = ustring(k == 0 ? string("skin") : string_printf("skin%d", k));
    Mesh *mesh = skin;
    if (k > 0 && args.instance_meshes) {
      mesh = scene->create_node<Mesh>();
      mesh->name = ustring(string_printf("skin%d", k));
      mesh->set_used_shaders(skin_shaders);
      build_sphere(mesh, 48, 96);
      if (args.instance_meshes == 2 && k + 1 == args.instances) {
        /* Wrong way: one vertex moved, so the cage is not the skin's. */
        packed_float3 *P = mesh->get_position_for_write();
        P[100] = make_float3(P[100].x, P[100].y, P[100].z + 0.01f);
      }
      finish_skin(mesh);
    }
    object->set_geometry(mesh);
    const float x = (float(k) - 0.5f * float(args.instances - 1)) * 2.6f +
                    float(args.skin_offset);
    object->set_tfm(transform_translate(x, 0.0f, 0.0f));
    if (args.instances > 1 && args.motion) {
      array<Transform> motion(args.motion_steps);
      for (int t = 0; t < args.motion_steps; t++) {
        const float time = -1.0f + 2.0f * float(t) / float(args.motion_steps - 1);
        motion[t] = transform_translate(x, 0.04f * float(k + 1) * time, 0.0f);
      }
      object->set_motion(motion);
    }
    if (args.fur_color_source != 0) {
      /* A colour and a `tint` of each skin's own, for a fur taking its
       * placement's: greys, lighter the further right. */
      const float grey = 0.2f + 0.6f * float(k) / float(std::max(args.instances - 1, 1));
      object->set_color(make_float3(grey, grey, grey));
      const float rgb[3] = {grey, grey, grey};
      object->attributes.push_back(ParamValue(ustring("tint"), TypeColor, 1, rgb));
    }
    skin_objects.push_back(object);
  }
  Object *skin_object = skin_objects.front();

  /* Fur: one placed on every instance, or one per instance, each with its
   * own copy of the groom. */
  vector<FurProcedural *> furs;
  const int num_furs = args.share_fur ? 1 : args.instances;
  for (int k = 0; k < num_furs; k++) {
    FurProcedural *f = scene->create_node<FurProcedural>();
    f->name = ustring("fur");
    if (!args.no_skin) {
      f->set_skin_object(skin_objects[k]);
      if (args.share_fur) {
        array<Node *> others;
        for (size_t i = 1; i < skin_objects.size(); i++) {
          others.push_back_slow(skin_objects[i]);
        }
        if (args.instance_mismatch) {
          /* Wrong way: an object holding another mesh. */
          Mesh *other = scene->create_node<Mesh>();
          other->name = ustring("other");
          other->set_used_shaders(skin_shaders);
          build_sphere(other, 8, 16);
          Object *o = scene->create_node<Object>();
          o->name = ustring("other");
          o->set_geometry(other);
          o->set_tfm(transform_translate(0.0f, 1.6f, 0.0f));
          others.push_back_slow(o);
        }
        f->set_instance_objects(others);
        array<int> visibility;
        for (const int value : args.instance_fur_visibility) {
          visibility.push_back_slow(value);
        }
        f->set_instance_visibility(visibility);
        array<int> holdout;
        for (const int value : args.instance_fur_holdout) {
          holdout.push_back_slow(value);
        }
        f->set_instance_holdout(holdout);
        array<packed_float3> colors;
        vector<vector<ParamValue>> tints;
        for (size_t i = 3; i + 2 < args.fur_colors.size(); i += 3) {
          colors.push_back_slow(packed_float3(
              make_float3(args.fur_colors[i], args.fur_colors[i + 1], args.fur_colors[i + 2])));
        }
        for (size_t i = 3; i + 2 < args.fur_tints.size(); i += 3) {
          tints.push_back(fur_tint(&args.fur_tints[i]));
        }
        f->set_instance_colors(colors);
        f->set_instance_attributes(tints);
      }
    }
    /* The fur's own colour and tint: the first triple when shared, this
     * object's own when not. */
    const size_t own = args.share_fur ? 0 : size_t(k) * 3;
    if (own + 2 < args.fur_colors.size()) {
      f->set_color(
          make_float3(args.fur_colors[own], args.fur_colors[own + 1], args.fur_colors[own + 2]));
    }
    if (own + 2 < args.fur_tints.size()) {
      f->set_attributes(fur_tint(&args.fur_tints[own]));
    }
    f->set_shader(fur_shader);
    f->set_strands_per_chunk(args.chunk);
    f->set_keep_host_data(args.keep_host_data);
    if (args.strand_lod > 0) {
      f->set_strand_lod_level_for_test(args.strand_lod);
    }
    if (k + 1 < num_furs) {
      FurGroom copy = groom;
      f->set_groom(std::move(copy));
    }
    else {
      f->set_groom(std::move(groom));
    }
    furs.push_back(f);
  }
  FurProcedural *fur = furs.front();

  Pass *pass = scene->create_node<Pass>();
  pass->set_name(ustring("combined"));
  pass->set_type(PASS_COMBINED);

  BufferParams buffer_params;
  buffer_params.width = args.width;
  buffer_params.height = args.height;
  buffer_params.full_width = args.width;
  buffer_params.full_height = args.height;

  if (args.texture_mb > 0) {
    printf("Skin texture %d MiB\n", args.texture_mb);
  }
  if (!args.texture_file.empty()) {
    printf("Skin texture file %s, texture cache %s\n",
           args.texture_file.c_str(),
           args.texture_cache ? "on" : "off");
  }
  printf("Strands %d, CVs per strand %d, motion %s, chunk %d, skin %s, %d instance(s), %s\n",
         args.strands,
         args.cvs,
         args.motion ? string_printf("%d steps", args.motion_steps).c_str() : "off",
         args.chunk,
         args.subdiv ? "subdivision" : "triangles",
         args.instances,
         args.share_fur ? "one fur" : "one fur each");
  printf("%s\n", MemoryGovernor::instance().describe().c_str());

  const double t0 = time_dt();
  /* Cancel from another thread, the way a host stops a render, unless the
   * renders ended first; with --rerender, the second render too. A transient
   * error the degradation ladder clears again does not end a render. */
  std::atomic<bool> done{false};
  std::atomic<bool> cancel_fired{false};
  std::thread canceller;
  if (args.cancel_after > 0.0) {
    canceller = std::thread([&]() {
      while (!done && time_dt() - t0 < args.cancel_after) {
        time_sleep(0.01);
      }
      if (!done) {
        cancel_fired = true;
        session->progress.set_cancel("Cancelled by --cancel-after");
      }
    });
  }
  session->reset(session_params, buffer_params);
  session->start();
  session->wait();
  if (!args.rerender) {
    done = true;
  }
  double t1 = time_dt();
  bool cancelled = session->progress.get_cancel() || cancel_fired;
  string error = session->progress.get_error_message();
  /* The anonymous RAM the render holds once it is done: the device scene, the
   * BVH, the render buffers and, unless released, the fur's host data. */
  const size_t rss_after = memory_read_process_rss();
  /* Large buffers in RAM that may move to disk (host vectors and device
   * buffers, image textures among them), and those already on disk. */
  const size_t movable_after = spill_movable_bytes();
  const size_t spilled_after = MemoryGovernor::instance().spilled_bytes();
  size_t released = 0;
  size_t released_before_bvh = 0;
  for (const FurProcedural *f : furs) {
    released += f->host_bytes_released();
    released_before_bvh += f->keys_bytes_released_before_bvh();
  }
  if (!args.texture_file.empty()) {
    print_texture_stats(scene, "render");
  }
  bool released_all = !furs.empty();
  for (const FurProcedural *f : furs) {
    released_all &= f->host_data_released();
  }

  if (args.rerender && error.empty() && !cancelled) {
    /* As a host editing the scene after a final render: the skin changes
     * (here, to the same mesh), so geometry updates and the fur, released,
     * must be made again before its chunks are packed. */
    const string::size_type dot = args.output.rfind('.');
    const string second = dot == string::npos ? args.output + "_rerender" :
                                                args.output.substr(0, dot) + "_rerender" +
                                                    args.output.substr(dot);
    unique_ptr<OIIOOutputDriver> driver = make_unique<OIIOOutputDriver>(
        second, "combined", [](const string &s) { printf("%s\n", s.c_str()); });
    driver->set_metadata_function([scene]() {
      return vector<std::pair<string, string>>{{"bicycles:degradation", scene->degradation()}};
    });
    {
      thread_scoped_lock lock(scene->mutex);
      session->set_output_driver(std::move(driver));
      skin->tag_modified();
      skin->tag_update(scene, true);
      if (args.rerender_camera_distance > 0.0) {
        camera->set_matrix(transform_translate(0.0f, 0.0f, -float(args.rerender_camera_distance)));
        camera->compute_auto_viewplane();
      }
    }
    if (args.rerender_samples > 0) {
      session_params.samples = args.rerender_samples;
    }
    session->reset(session_params, buffer_params);
    const double t_rerender = time_dt();
    session->start();
    if (cancel_fired) {
      /* The cancel came between the renders: it holds for this one too. */
      session->progress.set_cancel("Cancelled by --cancel-after");
    }
    std::atomic<bool> rerender_done{false};
    std::thread rerender_canceller;
    if (args.rerender_cancel_after > 0.0) {
      rerender_canceller = std::thread([&]() {
        while (!rerender_done && time_dt() - t_rerender < args.rerender_cancel_after) {
          time_sleep(0.01);
        }
        if (!rerender_done) {
          cancel_fired = true;
          session->progress.set_cancel("Cancelled by --rerender-cancel-after");
        }
      });
    }
    session->wait();
    rerender_done = true;
    if (rerender_canceller.joinable()) {
      rerender_canceller.join();
    }
    t1 = time_dt();
    cancelled = session->progress.get_cancel() || cancel_fired;
    error = session->progress.get_error_message();
    printf("Rerender: %s\n", second.c_str());
    if (!args.texture_file.empty()) {
      print_texture_stats(scene, "rerender");
    }
    printf("Movable RAM after rerender %.1f MiB, on disk %.1f MiB\n",
           double(spill_movable_bytes()) / double(1 << 20),
           double(MemoryGovernor::instance().spilled_bytes()) / double(1 << 20));
  }

  done = true;
  if (canceller.joinable()) {
    canceller.join();
  }

  string status, substatus;
  session->progress.get_status(status, substatus);
  printf("Status: %s %s\n", status.c_str(), substatus.c_str());
  if (!error.empty()) {
    printf("Error: %s\n", error.c_str());
  }
  /* Strands of every placement, the same whether instances share a fur. */
  size_t rendered = 0, dropped = 0, placements = 0, hair_nodes = 0;
  for (const FurProcedural *f : furs) {
    const size_t places = f->num_placements_rendered();
    rendered += f->num_strands_rendered() * places;
    dropped += f->num_strands_dropped() * std::max<size_t>(places, 1);
    placements += places;
    hair_nodes += places > 0 ? f->num_chunks() : 0;
  }
  printf("Fur: %zu strands rendered, %zu dropped\n", rendered, dropped);
  printf("Fur placements: %zu, fur Hair nodes: %zu\n", placements, hair_nodes);
  /* The skins keep their own object motion once the fur took it: before
   * 18/12/2026 the fur's objects took the skin's motion array away (socket
   * array setters steal it), so the skin rendered without transform blur. */
  size_t skin_motion = SIZE_MAX;
  for (const Object *o : skin_objects) {
    skin_motion = std::min(skin_motion, o->get_motion().size());
  }
  printf("Skin object motion: %zu transforms\n", skin_motion);
  if (args.fur_color_source != 0) {
    /* The colour and tint each fur object took, left to right (one line per
     * placement and chunk). */
    vector<const Object *> fur_objects;
    for (const Object *o : scene->objects) {
      if (o->get_geometry() && o->get_geometry()->is_hair()) {
        fur_objects.push_back(o);
      }
    }
    std::stable_sort(fur_objects.begin(), fur_objects.end(), [](const Object *a, const Object *b) {
      return a->get_tfm().x.w < b->get_tfm().x.w;
    });
    for (const Object *o : fur_objects) {
      const float3 c = o->get_color();
      string tint = "none";
      for (const ParamValue &p : o->attributes) {
        if (p.name() == "tint" && p.type() == TypeColor && p.nvalues() == 1) {
          const float *t = static_cast<const float *>(p.data());
          tint = string_printf("%.2f %.2f %.2f", t[0], t[1], t[2]);
        }
      }
      printf("Fur object x %.2f: colour %.2f %.2f %.2f, tint %s\n",
             o->get_tfm().x.w,
             c.x,
             c.y,
             c.z,
             tint.c_str());
    }
  }
  printf("Linear curves: %zu of %zu chunks, %zu strands\n",
         fur->num_chunks_linear(),
         fur->num_chunks(),
         fur->num_strands_linear());
  printf("Strand LOD: level %d, %zu strands left out\n",
         fur->strand_lod_level(),
         fur->num_strands_lod());
  printf("Degradation: %s\n", scene->degradation().c_str());
  printf("Heap allocator: %s\n", memory_heap_allocator_name(memory_heap_allocator()));
  printf("Fur host data released: %s, %.1f MiB\n",
         released_all ? "yes" : "no",
         double(released) / double(1 << 20));
  printf("Fur keys freed before the BVH build: %.1f MiB\n",
         double(released_before_bvh) / double(1 << 20));
  printf("Anonymous RSS after render %.1f MiB\n", double(rss_after) / double(1 << 20));
  printf("Movable RAM after render %.1f MiB, on disk %.1f MiB\n",
         double(movable_after) / double(1 << 20),
         double(spilled_after) / double(1 << 20));
  printf("Time %.2f s\n", t1 - t0);
  printf("%s\n", MemoryGovernor::instance().describe().c_str());
#ifndef _WIN32
  struct rusage usage;
  getrusage(RUSAGE_SELF, &usage);
  printf("Peak RSS %.1f MiB\n", double(usage.ru_maxrss) / 1024.0);
  printf("Peak anonymous RSS %.1f MiB\n", double(peak_sampler.peak()) / double(1 << 20));
#endif

  printf("Embree after render %zu bytes\n", MemoryGovernor::instance().embree_bytes());
  session.reset();
  printf("Embree after the session ended %zu bytes\n", MemoryGovernor::instance().embree_bytes());
  if (!error.empty()) {
    return 2;
  }
  if (cancelled) {
    printf("Cancelled\n");
    return 3;
  }
  return 0;
}
