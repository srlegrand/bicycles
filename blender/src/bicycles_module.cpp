/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* _bicycles: the compiled half of the Bicycles Blender addon.
 *
 * The addon's Python half reads the Blender scene at every motion step and
 * hands it over as one dict of plain values and float32/int32 buffers. This
 * module builds a Bicycles scene from it, renders on the CPU and returns the
 * pixels. All fur work happens in FurProcedural, as it does from Gaffer and
 * the standalone tools.
 *
 * Nothing here may take Blender down: bad input raises a Python exception,
 * render errors (memory budget, unreadable groom) and cancels come back in the
 * result dict, and C++ exceptions are caught at the boundary. */

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <algorithm>
#include <atomic>
#include <map>
#include <cmath>
#include <cstring>
#include <deque>
#include <mutex>
#include <new>
#include <thread>
#include <tuple>

#include "device/device.h"
#include "scene/background.h"
#include "scene/camera.h"
#include "scene/film.h"
#include "scene/fur.h"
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
#include "session/output_driver.h"
#include "session/session.h"

#include "util/hash.h"
#include "util/log.h"
#include "util/memory_governor.h"
#include "util/path.h"
#include "util/string.h"
#include "util/time.h"
#include "util/transform.h"
#include "util/unique_ptr.h"

#include "app/alab_file.h"

using namespace ccl;

namespace {

/* Warnings and errors logged during a render, handed back to the addon so it
 * can show them in Blender. Cycles' log function has no user data, hence the
 * globals. */
std::mutex g_log_mutex;
vector<string> g_log_lines;
bool g_log_capture = false;
/* The latest warnings and errors, numbered, for Rendered viewports to show
 * what their sessions logged (viewport_poll). */
std::deque<std::pair<uint64_t, string>> g_recent_log;
uint64_t g_recent_log_seq = 0;

void log_function(const LogLevel level, const char *file_line, const char *func, const char *msg)
{
  (void)file_line;
  (void)func;
  if (level > LOG_LEVEL_INFO_IMPORTANT) {
    return;
  }
  const char *prefix = level <= LOG_LEVEL_ERROR ? "Error" :
                       level <= LOG_LEVEL_DWARNING ? "Warning" :
                                                     "Info";
  fprintf(stderr, "Bicycles %s: %s\n", prefix, msg);
  if (level <= LOG_LEVEL_DWARNING) {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    if (g_log_capture && g_log_lines.size() < 1000) {
      g_log_lines.push_back(string(prefix) + ": " + msg);
    }
    g_recent_log.emplace_back(++g_recent_log_seq, string(prefix) + ": " + msg);
    if (g_recent_log.size() > 256) {
      g_recent_log.pop_front();
    }
  }
}

/* Keeps the final render, float RGBA, rows bottom to top as Blender wants, and
 * the latest partial result for progressive display. Tile offsets are relative
 * to the rendered region (the whole image, or the border), which is also how
 * Blender places a result. */
class CaptureOutputDriver : public OutputDriver {
 public:
  void write_render_tile(const Tile &tile) override
  {
    const size_t w = size_t(tile.size.x), h = size_t(tile.size.y);
    if (w == 0 || h == 0 || tile.offset.x < 0 || tile.offset.y < 0 ||
        tile.offset.x + tile.size.x > tile.full_size.x ||
        tile.offset.y + tile.size.y > tile.full_size.y)
    {
      return;
    }
    if (width != tile.full_size.x || height != tile.full_size.y) {
      width = tile.full_size.x;
      height = tile.full_size.y;
      pixels.assign(size_t(width) * size_t(height) * 4, 0.0f);
      for (Extra &e : extra) {
        e.pixels.assign(size_t(width) * size_t(height) * size_t(e.channels), 0.0f);
      }
      covered = 0;
    }
    if (!copy_tile(tile, "combined", 4, pixels)) {
      return;
    }
    /* Other passes: a pass Cycles could not give stays zero, as in Blender. */
    for (Extra &e : extra) {
      copy_tile(tile, e.name.c_str(), e.channels, e.pixels);
    }
    covered += w * h;
    written = covered >= size_t(width) * size_t(height);
  }

  /* Extra passes to keep, besides Combined. */
  struct Extra {
    string name;
    int channels;
    vector<float> pixels;
  };
  vector<Extra> extra;

  bool update_render_tile(const Tile &tile) override
  {
    if (!progressive || tile.size.x <= 0 || tile.size.y <= 0) {
      return false;
    }
    /* A viewport's first passes after a view move (and every pass with a
     * pixel size above 1) render at a lower resolution: the pixels come at
     * that size, to be drawn over the tile's whole size. The buffer is the
     * tile's size, as Cycles writes into it. */
    const int2 pass_size = make_int2(clamp(tile.pass_size.x, 1, tile.size.x),
                                     clamp(tile.pass_size.y, 1, tile.size.y));
    vector<float> part(size_t(tile.size.x) * size_t(tile.size.y) * 4);
    if (!tile.get_pass_pixels("combined", 4, part.data())) {
      return false;
    }
    part.resize(size_t(pass_size.x) * size_t(pass_size.y) * 4);
    std::lock_guard<std::mutex> lock(update_mutex);
    update_pixels.swap(part);
    update_rect = make_int4(tile.offset.x, tile.offset.y, pass_size.x, pass_size.y);
    update_size = tile.size;
    update_seq++;
    return true;
  }

  /* Takes the latest partial result if it is newer than `seq`. */
  bool take_update(uint64_t &seq, int4 &rect, vector<float> &r_pixels, int2 *r_size = nullptr)
  {
    std::lock_guard<std::mutex> lock(update_mutex);
    if (update_seq == seq) {
      return false;
    }
    seq = update_seq;
    rect = update_rect;
    if (r_size) {
      *r_size = update_size;
    }
    r_pixels.swap(update_pixels);
    update_pixels.clear();
    return true;
  }

  vector<float> pixels;
  int width = 0;
  int height = 0;
  size_t covered = 0;
  bool written = false;
  bool progressive = false;

 private:
  /* Copies one pass of a tile into the whole region's buffer. */
  bool copy_tile(const Tile &tile, const char *name, const int channels, vector<float> &dst)
  {
    const size_t w = size_t(tile.size.x), h = size_t(tile.size.y), c = size_t(channels);
    if (tile.size == tile.full_size) {
      return tile.get_pass_pixels(name, channels, dst.data());
    }
    vector<float> part(w * h * c);
    if (!tile.get_pass_pixels(name, channels, part.data())) {
      return false;
    }
    for (size_t y = 0; y < h; y++) {
      memcpy(&dst[((size_t(tile.offset.y) + y) * size_t(width) + size_t(tile.offset.x)) * c],
             &part[y * w * c],
             w * c * sizeof(float));
    }
    return true;
  }

  std::mutex update_mutex;
  vector<float> update_pixels;
  int4 update_rect = make_int4(0, 0, 0, 0);
  /* The size the update's pixels cover: its rect's size, or larger when they
   * were rendered at a lower resolution. */
  int2 update_size = make_int2(0, 0);
  uint64_t update_seq = 0;
};

/* Input errors, raised to Python as ValueError. */
struct InputError {
  string message;
};

PyObject *item(PyObject *dict, const char *key)
{
  if (!PyDict_Check(dict)) {
    throw InputError{string("expected a dict holding '") + key + "'"};
  }
  return PyDict_GetItemString(dict, key); /* Borrowed, may be null. */
}

PyObject *required(PyObject *dict, const char *key)
{
  PyObject *v = item(dict, key);
  if (v == nullptr) {
    throw InputError{string("missing '") + key + "'"};
  }
  return v;
}

long get_int(PyObject *dict, const char *key, const long def, const long lo, const long hi)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  const long r = PyLong_AsLong(v);
  if (r == -1 && PyErr_Occurred()) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must be a whole number"};
  }
  if (r < lo || r > hi) {
    throw InputError{string_printf("'%s' is %ld, it must be from %ld to %ld", key, r, lo, hi)};
  }
  return r;
}

float get_float(PyObject *dict, const char *key, const float def)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  const double r = PyFloat_AsDouble(v);
  if (r == -1.0 && PyErr_Occurred()) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must be a number"};
  }
  if (!std::isfinite(r)) {
    throw InputError{string("'") + key + "' is not finite"};
  }
  return float(r);
}

/* A number that must lie from lo to hi, as Blender's own limits on the
 * setting it comes from. */
float get_float_in(PyObject *dict, const char *key, const float def, const float lo, const float hi)
{
  const float r = get_float(dict, key, def);
  if (r < lo || r > hi) {
    throw InputError{string_printf("'%s' is %g, it must be from %g to %g", key, r, lo, hi)};
  }
  return r;
}

bool get_bool(PyObject *dict, const char *key, const bool def)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  const int r = PyObject_IsTrue(v);
  if (r < 0) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must be true or false"};
  }
  return r != 0;
}

string get_string(PyObject *dict, const char *key, const string &def)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  const char *s = PyUnicode_AsUTF8(v);
  if (s == nullptr) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must be a string"};
  }
  return s;
}

/* Copies a buffer of 4-byte items (float32 or int32, any C-contiguous object
 * with the buffer protocol: numpy arrays, array.array, memoryview). */
template<typename T> void copy_buffer(PyObject *obj, const char *key, vector<T> &r_values)
{
  static_assert(sizeof(T) == 4);
  Py_buffer view;
  if (PyObject_GetBuffer(obj, &view, PyBUF_C_CONTIGUOUS | PyBUF_FORMAT) != 0) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must be a contiguous buffer"};
  }
  const char *format = view.format ? view.format : "B";
  /* Skip a byte order or alignment prefix. */
  if (*format == '<' || *format == '=' || *format == '@') {
    format++;
  }
  const bool want_float = std::is_floating_point_v<T>;
  const bool ok = view.itemsize == 4 && format[1] == '\0' &&
                  (want_float ? format[0] == 'f' : (format[0] == 'i' || format[0] == 'l'));
  if (!ok) {
    PyBuffer_Release(&view);
    throw InputError{string("'") + key + "' must hold " + (want_float ? "float32" : "int32") +
                     " values"};
  }
  const size_t n = size_t(view.len) / 4;
  try {
    r_values.resize(n);
  }
  catch (...) {
    PyBuffer_Release(&view);
    throw;
  }
  if (n) {
    memcpy(r_values.data(), view.buf, n * 4);
  }
  PyBuffer_Release(&view);
}

template<typename T>
void get_buffer(PyObject *dict, const char *key, vector<T> &r_values, const size_t multiple)
{
  copy_buffer(required(dict, key), key, r_values);
  if (multiple > 1 && r_values.size() % multiple != 0) {
    throw InputError{string_printf("'%s' has %zu values, not a multiple of %zu", key, r_values.size(), multiple)};
  }
}

/* A list (or tuple) of buffers, one per motion step. */
void get_buffer_list(PyObject *dict, const char *key, vector<vector<float>> &r_lists)
{
  r_lists.clear();
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return;
  }
  if (!PyList_Check(v) && !PyTuple_Check(v)) {
    throw InputError{string("'") + key + "' must be a list"};
  }
  const Py_ssize_t n = PySequence_Size(v);
  r_lists.resize(size_t(n));
  for (Py_ssize_t i = 0; i < n; i++) {
    PyObject *b = PySequence_GetItem(v, i);
    try {
      copy_buffer(b, key, r_lists[size_t(i)]);
    }
    catch (...) {
      Py_DECREF(b);
      throw;
    }
    Py_DECREF(b);
  }
}

float3 get_float3(PyObject *dict, const char *key, const float3 def)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  PyObject *seq = PySequence_Fast(v, "");
  if (seq == nullptr || PySequence_Fast_GET_SIZE(seq) < 3) {
    PyErr_Clear();
    Py_XDECREF(seq);
    throw InputError{string("'") + key + "' must hold 3 numbers"};
  }
  float r[3];
  for (int i = 0; i < 3; i++) {
    r[i] = float(PyFloat_AsDouble(PySequence_Fast_GET_ITEM(seq, i)));
  }
  Py_DECREF(seq);
  if (PyErr_Occurred()) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must hold 3 numbers"};
  }
  return make_float3(r[0], r[1], r[2]);
}

/* Up to 4 numbers as a float4: the rest from `def`, as Blender's Cycles reads
 * an object's colour (RGBA). */
float4 get_float4(PyObject *dict, const char *key, const float4 def)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  PyObject *seq = PySequence_Fast(v, "");
  if (seq == nullptr || PySequence_Fast_GET_SIZE(seq) < 1 || PySequence_Fast_GET_SIZE(seq) > 4) {
    PyErr_Clear();
    Py_XDECREF(seq);
    throw InputError{string("'") + key + "' must hold 1 to 4 numbers"};
  }
  float r[4] = {def.x, def.y, def.z, def.w};
  for (Py_ssize_t i = 0; i < PySequence_Fast_GET_SIZE(seq); i++) {
    r[i] = float(PyFloat_AsDouble(PySequence_Fast_GET_ITEM(seq, i)));
  }
  Py_DECREF(seq);
  if (PyErr_Occurred()) {
    PyErr_Clear();
    throw InputError{string("'") + key + "' must hold 1 to 4 numbers"};
  }
  return make_float4(r[0], r[1], r[2], r[3]);
}

/* Object attributes (Attribute nodes of type Object or Instancer), as
 * Blender's Cycles gives them to an object: a list of (name, RGBA) pairs, the
 * name carrying Blender's type prefix ("\x01object:", "\x01instancer:"),
 * each value a float4. */
vector<ParamValue> get_object_attributes(PyObject *dict, const char *key)
{
  vector<ParamValue> result;
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return result;
  }
  if (!PyList_Check(v)) {
    throw InputError{string("'") + key + "' must be a list of (name, RGBA) pairs"};
  }
  for (Py_ssize_t i = 0; i < PyList_Size(v); i++) {
    PyObject *pair = PyList_GetItem(v, i);
    if (!PyTuple_Check(pair) || PyTuple_Size(pair) != 2 || !PyUnicode_Check(PyTuple_GetItem(pair, 0))) {
      throw InputError{string("'") + key + "' must be a list of (name, RGBA) pairs"};
    }
    const char *name = PyUnicode_AsUTF8(PyTuple_GetItem(pair, 0));
    if (name == nullptr) {
      PyErr_Clear();
      throw InputError{string("'") + key + "' holds a name that is not UTF-8"};
    }
    if (name[0] == '\0') {
      continue; /* As Bicycles leaves out attributes without a name. */
    }
    if (PyTuple_GetItem(pair, 1) == Py_None) {
      throw InputError{string("'") + key + "': the value of " + name + " must hold 1 to 4 numbers"};
    }
    PyObject *holder = PyDict_New();
    PyDict_SetItemString(holder, "v", PyTuple_GetItem(pair, 1));
    float4 value;
    try {
      value = get_float4(holder, "v", zero_float4());
    }
    catch (const InputError &) {
      Py_DECREF(holder);
      throw InputError{string("'") + key + "': the value of " + name + " must hold 1 to 4 numbers"};
    }
    Py_DECREF(holder);
    result.emplace_back(ustring(name), TypeFloat4, 1, &value);
  }
  return result;
}

/* Blender matrices: 16 floats, row major. */
/* Ray visibility, as Blender's Cycles reads it from an object's Visibility
 * panel: a sequence of 6 booleans, camera, diffuse, glossy, transmission,
 * shadow and volume scatter. Missing, every ray sees it. */
uint get_visibility(PyObject *dict, const char *key)
{
  PyObject *v = item(dict, key);
  if (v == nullptr || v == Py_None) {
    return PATH_RAY_VISIBILITY_ALL;
  }
  static const uint bits[6] = {PATH_RAY_VISIBILITY_CAMERA,
                               PATH_RAY_VISIBILITY_DIFFUSE,
                               PATH_RAY_VISIBILITY_GLOSSY,
                               PATH_RAY_VISIBILITY_TRANSMIT,
                               PATH_RAY_VISIBILITY_SHADOW,
                               PATH_RAY_VISIBILITY_VOLUME_SCATTER};
  PyObject *seq = PySequence_Check(v) && !PyUnicode_Check(v) ? PySequence_Fast(v, "") : nullptr;
  if (seq == nullptr || PySequence_Fast_GET_SIZE(seq) != 6) {
    Py_XDECREF(seq);
    PyErr_Clear();
    throw InputError{string("'") + key + "' must hold 6 booleans"};
  }
  uint visibility = PATH_RAY_VISIBILITY_NONE;
  for (int i = 0; i < 6; i++) {
    const int b = PyObject_IsTrue(PySequence_Fast_GET_ITEM(seq, i));
    if (b < 0) {
      Py_DECREF(seq);
      PyErr_Clear();
      throw InputError{string("'") + key + "' must hold 6 booleans"};
    }
    if (b) {
      visibility |= bits[i];
    }
  }
  Py_DECREF(seq);
  return visibility;
}

/* Holdout, shadow catcher and ray visibility of an object, as Blender's
 * Cycles sets them. */
void set_object_visibility(Object *object, PyObject *d)
{
  object->set_visibility(get_visibility(d, "visibility"));
  object->set_use_holdout(get_bool(d, "holdout", false));
  object->set_is_shadow_catcher(get_bool(d, "shadow_catcher", false));
}

/* A mesh object's settings, its transform and mesh aside, as the description
 * gives them (sync.placement): read whole before any is set, so a bad
 * description changes nothing. */
struct ObjectSettings {
  string object_name;
  string asset_name;
  int pass_id = 0;
  uint visibility = PATH_RAY_VISIBILITY_ALL;
  bool holdout = false;
  bool shadow_catcher = false;
  float shadow_terminator_shading_offset = 0.0f;
  float shadow_terminator_geometry_offset = 0.1f;
  float ao_distance = 0.0f;
  bool caustics_caster = false;
  bool caustics_receiver = false;
  string lightgroup;
  float4 color = one_float4();
  bool has_random_id = false;
  uint random_id = 0;
  float3 dupli_generated = zero_float3();
  float2 dupli_uv = zero_float2();
  vector<ParamValue> attributes;
};

ObjectSettings read_object_settings(PyObject *d, const string &name)
{
  ObjectSettings s;
  /* Cryptomatte Object and Asset names, as Blender's Cycles: the object's
   * name (instances share it) and its topmost parent's. */
  s.object_name = get_string(d, "object_name", name);
  s.asset_name = get_string(d, "asset_name", s.object_name);
  s.pass_id = int(get_int(d, "pass_index", 0, 0, INT_MAX));
  s.visibility = get_visibility(d, "visibility");
  s.holdout = get_bool(d, "holdout", false);
  s.shadow_catcher = get_bool(d, "shadow_catcher", false);
  /* Shading settings, as Blender's Cycles reads them from the object. */
  s.shadow_terminator_shading_offset = get_float_in(
      d, "shadow_terminator_shading_offset", 0.0f, 0.0f, 1.0f);
  s.shadow_terminator_geometry_offset = get_float_in(
      d, "shadow_terminator_geometry_offset", 0.1f, 0.0f, 1.0f);
  s.ao_distance = get_float_in(d, "ao_distance", 0.0f, 0.0f, FLT_MAX);
  s.caustics_caster = get_bool(d, "is_caustics_caster", false);
  s.caustics_receiver = get_bool(d, "is_caustics_receiver", false);
  /* Emission of the object goes to its light group's pass. */
  s.lightgroup = get_string(d, "lightgroup", "");
  /* Object Info Color, Alpha and Random, and Texture Coordinate's From
   * Instancer, as Blender's Cycles sets them: the object's colour; an
   * instance's random number from Blender, else one hashed from the object's
   * name. */
  s.color = get_float4(d, "object_color", one_float4());
  if (item(d, "random_id")) {
    s.has_random_id = true;
    s.random_id = uint(get_int(d, "random_id", 0, 0, long(UINT_MAX)));
  }
  if (item(d, "dupli_generated")) {
    s.dupli_generated = 0.5f * get_float3(d, "dupli_generated", zero_float3()) -
                        make_float3(0.5f, 0.5f, 0.5f);
  }
  if (PyObject *uv = item(d, "dupli_uv"); uv != nullptr && uv != Py_None) {
    const float4 duv = get_float4(d, "dupli_uv", zero_float4());
    s.dupli_uv = make_float2(duv.x, duv.y);
  }
  /* Attribute nodes of type Object and Instancer read these. */
  s.attributes = get_object_attributes(d, "object_attributes");
  return s;
}

/* Sets an object's settings; returns whether any changed. A new object takes
 * them all; a Rendered viewport's object changed in place is tagged. */
bool apply_object_settings(Object *object, const ObjectSettings &s)
{
  const ustring object_name(s.object_name);
  bool changed = object->name != object_name;
  object->name = object_name;
  object->set_asset_name(ustring(s.asset_name));
  object->set_pass_id(s.pass_id);
  object->set_visibility(s.visibility);
  object->set_use_holdout(s.holdout);
  object->set_is_shadow_catcher(s.shadow_catcher);
  object->set_shadow_terminator_shading_offset(s.shadow_terminator_shading_offset);
  object->set_shadow_terminator_geometry_offset(s.shadow_terminator_geometry_offset);
  object->set_ao_distance(s.ao_distance);
  object->set_is_caustics_caster(s.caustics_caster);
  object->set_is_caustics_receiver(s.caustics_receiver);
  object->set_lightgroup(ustring(s.lightgroup));
  object->set_color(make_float3(s.color.x, s.color.y, s.color.z));
  object->set_alpha(s.color.w);
  object->set_random_id(s.has_random_id ? s.random_id :
                                          hash_uint2(hash_string(object->name.c_str()), 0));
  object->set_dupli_generated(s.dupli_generated);
  object->set_dupli_uv(s.dupli_uv);
  if (!FurProcedural::same_attributes(object->attributes, s.attributes)) {
    object->attributes = s.attributes;
    changed = true;
  }
  return changed || object->asset_name_is_modified() || object->pass_id_is_modified() ||
         object->visibility_is_modified() || object->use_holdout_is_modified() ||
         object->is_shadow_catcher_is_modified() ||
         object->shadow_terminator_shading_offset_is_modified() ||
         object->shadow_terminator_geometry_offset_is_modified() ||
         object->ao_distance_is_modified() || object->is_caustics_caster_is_modified() ||
         object->is_caustics_receiver_is_modified() || object->lightgroup_is_modified() ||
         object->color_is_modified() || object->alpha_is_modified() ||
         object->random_id_is_modified() || object->dupli_generated_is_modified() ||
         object->dupli_uv_is_modified();
}

Transform to_transform(const float *m)
{
  Transform t;
  t.x = make_float4(m[0], m[1], m[2], m[3]);
  t.y = make_float4(m[4], m[5], m[6], m[7]);
  t.z = make_float4(m[8], m[9], m[10], m[11]);
  return t;
}

/* One transform per motion step, or one for all. */
vector<Transform> get_matrices(PyObject *dict, const char *key, const int num_steps)
{
  vector<float> m;
  get_buffer(dict, key, m, 16);
  const size_t n = m.size() / 16;
  if (n != 1 && n != size_t(num_steps)) {
    throw InputError{string_printf("'%s' holds %zu matrices for %d motion steps", key, n, num_steps)};
  }
  vector<Transform> r;
  for (size_t i = 0; i < n; i++) {
    const Transform t = to_transform(&m[i * 16]);
    for (int k = 0; k < 12; k++) {
      if (!std::isfinite((&t.x.x)[k])) {
        throw InputError{string("'") + key + "' holds a value that is not finite"};
      }
    }
    r.push_back(t);
  }
  return r;
}

/* The graph of a material without a node tree: a Principled BSDF of the
 * material's colour, roughness and metallic; with `strand_color`, the groom's
 * per-strand colour times the colour. */
unique_ptr<ShaderGraph> surface_graph(const float3 color,
                                      const float roughness,
                                      const float metallic,
                                      const bool strand_color)
{
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  PrincipledBsdfNode *bsdf = graph->create_node<PrincipledBsdfNode>();
  bsdf->set_base_color(color);
  bsdf->set_roughness(clamp(roughness, 0.0f, 1.0f));
  bsdf->set_metallic(clamp(metallic, 0.0f, 1.0f));
  if (strand_color) {
    /* Per-strand colour from the groom, times the colour of the Fur object. */
    AttributeNode *attr = graph->create_node<AttributeNode>();
    attr->set_attribute(ustring("strand_color"));
    VectorMathNode *mul = graph->create_node<VectorMathNode>();
    mul->set_math_type(NODE_VECTOR_MATH_MULTIPLY);
    mul->set_vector2(color);
    graph->connect(attr->output("Color"), mul->input("Vector1"));
    graph->connect(mul->output("Vector"), bsdf->input("Base Color"));
  }
  graph->connect(bsdf->output("BSDF"), graph->output()->input("Surface"));
  return graph;
}

/* One of `names`, or InputError naming the setting and the choices. */
int get_choice(PyObject *d, const char *key, const vector<string> &names, const int def, const string &owner)
{
  PyObject *v = item(d, key);
  if (v == nullptr || v == Py_None) {
    return def;
  }
  const string s = get_string(d, key, "");
  for (size_t i = 0; i < names.size(); i++) {
    if (s == names[i]) {
      return int(i);
    }
  }
  string choices;
  for (const string &n : names) {
    choices += (choices.empty() ? "" : ", ") + n;
  }
  throw InputError{owner + ": '" + key + "' must be one of " + choices + ", not '" + s + "'"};
}

/* A material's or the world's Settings, as Blender's Cycles reads them:
 * Emission Sampling, Transparent Shadows and Bump Map Correction (materials
 * only), and the volume's Sampling, Interpolation and Step Rate (Step Size for
 * the world). Settings left out keep Cycles' defaults. */
void set_shader_settings(Shader *shader, PyObject *d, const string &owner, const bool world)
{
  if (d == nullptr || d == Py_None) {
    return;
  }
  if (!PyDict_Check(d)) {
    throw InputError{owner + ": the settings must be a dict"};
  }
  if (!world) {
    /* In the order of Cycles' EmissionSampling. */
    shader->set_emission_sampling_method(EmissionSampling(
        get_choice(d, "emission_sampling", {"NONE", "AUTO", "FRONT", "BACK", "FRONT_BACK"},
                   EMISSION_SAMPLING_AUTO, owner)));
    shader->set_use_transparent_shadow(get_bool(d, "use_transparent_shadow", true));
    shader->set_use_bump_map_correction(get_bool(d, "use_bump_map_correction", true));
  }
  shader->set_volume_sampling_method(VolumeSampling(
      get_choice(d, "volume_sampling", {"DISTANCE", "EQUIANGULAR", "MULTIPLE_IMPORTANCE"},
                 world ? VOLUME_SAMPLING_EQUIANGULAR : VOLUME_SAMPLING_MULTIPLE_IMPORTANCE, owner)));
  shader->set_volume_interpolation_method(
      get_choice(d, "volume_interpolation", {"LINEAR", "CUBIC"}, VOLUME_INTERPOLATION_LINEAR, owner));
  /* Blender's limits: a material's Step Rate, the world's Step Size. */
  shader->set_volume_step_rate(world ? get_float_in(d, "volume_step_rate", 1.0f, 1e-7f, 1e5f) :
                                       get_float_in(d, "volume_step_rate", 1.0f, 1e-3f, 1e3f));
}

/* Shader graphs from Blender node trees (see blender/bicycles/shading.py for
 * the dict). Socket identifiers are matched to Cycles socket names as
 * Blender's own Cycles matches them. Anything that does not fit (unknown node
 * type, socket or value) is left out with a warning, so a material never stops
 * a render. */

string normalize_enum(const string &s)
{
  string r = string_to_lower(s);
  for (char &c : r) {
    if (c == ' ' || c == '-') {
      c = '_';
    }
  }
  return r;
}

/* Blender enum identifiers whose Cycles names differ by more than case. */
const char *enum_alias(const string &blender)
{
  static const std::pair<const char *, const char *> aliases[] = {
      {"repeat", "periodic"},
      {"extend", "clamp"},
      {"clip", "black"},
      {"smooth_min", "smoothmin"},
      {"smooth_max", "smoothmax"},
      {"inverse_sqrt", "inversesqrt"},
      {"sin", "sine"},
      {"axis_angle", "axis"},
      {"absorption", "absorption_coefficient"},
      {"melanin", "melanin_concentration"},
      {"color", "direct_coloring"},
      {"fract", "fraction"},
      {"straight", "unassociated"},
      {"premul", "associated"},
      {"none", "ignore"},
  };
  for (const auto &a : aliases) {
    if (blender == a.first) {
      return a.second;
    }
  }
  return nullptr;
}

bool py_floats(PyObject *v, float *r, const int max_n, int &n)
{
  n = 0;
  if (PyFloat_Check(v) || PyLong_Check(v)) {
    r[0] = float(PyFloat_AsDouble(v));
    n = 1;
    return !PyErr_Occurred();
  }
  PyObject *seq = PySequence_Fast(v, "");
  if (seq == nullptr) {
    PyErr_Clear();
    return false;
  }
  const Py_ssize_t len = PySequence_Fast_GET_SIZE(seq);
  for (Py_ssize_t i = 0; i < len && i < max_n; i++) {
    r[i] = float(PyFloat_AsDouble(PySequence_Fast_GET_ITEM(seq, i)));
    n++;
  }
  Py_DECREF(seq);
  if (PyErr_Occurred()) {
    PyErr_Clear();
    return false;
  }
  for (int i = 0; i < n; i++) {
    if (!std::isfinite(r[i])) {
      return false;
    }
  }
  return n > 0;
}

/* Sets one socket (input value or parameter) of a node from a Python value.
 * Returns an empty string, or what was wrong. */
string set_socket(Node *node, const SocketType &st, PyObject *v)
{
  float f[4];
  int n = 0;
  switch (st.type) {
    case SocketType::FLOAT:
      if (!py_floats(v, f, 1, n)) {
        return "needs a number";
      }
      node->set(st, f[0]);
      return "";
    case SocketType::INT:
    case SocketType::UINT:
      if (!py_floats(v, f, 1, n) || std::fabs(f[0]) > 2.0e9f) {
        return "needs a whole number";
      }
      if (st.type == SocketType::UINT) {
        if (f[0] < 0.0f) {
          return "needs a whole number from 0";
        }
        node->set(st, uint(std::lround(f[0])));
      }
      else {
        node->set(st, int(std::lround(f[0])));
      }
      return "";
    case SocketType::BOOLEAN: {
      const int b = PyObject_IsTrue(v);
      if (b < 0) {
        PyErr_Clear();
        return "needs true or false";
      }
      node->set(st, b != 0);
      return "";
    }
    case SocketType::COLOR:
    case SocketType::VECTOR:
    case SocketType::POINT:
    case SocketType::NORMAL:
      if (!py_floats(v, f, 4, n) || n == 2) {
        return "needs 3 numbers";
      }
      node->set(st, n == 1 ? make_float3(f[0]) : make_float3(f[0], f[1], f[2]));
      return "";
    case SocketType::POINT2:
      if (!py_floats(v, f, 2, n) || n != 2) {
        return "needs 2 numbers";
      }
      node->set(st, make_float2(f[0], f[1]));
      return "";
    case SocketType::STRING: {
      const char *s = PyUnicode_Check(v) ? PyUnicode_AsUTF8(v) : nullptr;
      if (s == nullptr) {
        PyErr_Clear();
        return "needs a string";
      }
      node->set(st, ustring(s));
      return "";
    }
    case SocketType::ENUM: {
      const char *s = PyUnicode_Check(v) ? PyUnicode_AsUTF8(v) : nullptr;
      if (s == nullptr) {
        PyErr_Clear();
        return "needs a string";
      }
      const string want = normalize_enum(s);
      const char *alias = enum_alias(want);
      for (int pass = 0; pass < 2; pass++) {
        const string w = pass == 0 ? want : (alias ? alias : "");
        if (w.empty()) {
          continue;
        }
        for (const auto &e : *st.enum_values) {
          if (normalize_enum(e.first.string()) == w) {
            node->set(st, e.first);
            return "";
          }
        }
      }
      return string("has no value ") + s;
    }
    case SocketType::FLOAT_ARRAY: {
      vector<float> b;
      try {
        copy_buffer(v, st.name.c_str(), b);
      }
      catch (const InputError &e) {
        return e.message;
      }
      array<float> a;
      a.resize(b.size());
      std::copy(b.begin(), b.end(), a.data());
      node->set(st, a);
      return "";
    }
    case SocketType::INT_ARRAY: {
      vector<int> b;
      try {
        copy_buffer(v, st.name.c_str(), b);
      }
      catch (const InputError &e) {
        return e.message;
      }
      array<int> a;
      a.resize(b.size());
      std::copy(b.begin(), b.end(), a.data());
      node->set(st, a);
      return "";
    }
    case SocketType::COLOR_ARRAY:
    case SocketType::VECTOR_ARRAY:
    case SocketType::POINT_ARRAY:
    case SocketType::NORMAL_ARRAY: {
      vector<float> b;
      try {
        copy_buffer(v, st.name.c_str(), b);
      }
      catch (const InputError &e) {
        return e.message;
      }
      if (b.size() % 3 != 0) {
        return "needs 3 numbers per item";
      }
      array<packed_float3> a;
      a.resize(b.size() / 3);
      for (size_t i = 0; i < a.size(); i++) {
        a[i] = make_float3(b[i * 3], b[i * 3 + 1], b[i * 3 + 2]);
      }
      node->set(st, a);
      return "";
    }
    default:
      return "has a type Bicycles does not set";
  }
}

/* An input socket of a Cycles node for a Blender socket identifier, as
 * Blender's Cycles finds it. */
ShaderInput *find_input(ShaderNode *node, const string &identifier, const string &ui_name)
{
  if (ShaderInput *in = node->input(identifier.c_str())) {
    return in;
  }
  string name = identifier;
  if (string_startswith(name, "Shader")) {
    string_replace(name, "Shader", "Closure");
  }
  for (const char *suffix : {"_Float", "_Vector", "_Color", "_Rotation"}) {
    if (string_endswith(name, suffix)) {
      name = name.substr(0, name.size() - strlen(suffix));
    }
  }
  if (ShaderInput *in = node->input(name.c_str())) {
    return in;
  }
  if (string_endswith(name, "_001")) {
    name = name.substr(0, name.size() - 4) + "2";
  }
  else if (string_endswith(name, "_002")) {
    name = name.substr(0, name.size() - 4) + "3";
  }
  else {
    name += "1";
  }
  if (ShaderInput *in = node->input(name.c_str())) {
    return in;
  }
  return node->input(ui_name.c_str());
}

ShaderOutput *find_output(ShaderNode *node, const string &identifier)
{
  if (ShaderOutput *out = node->output(identifier.c_str())) {
    return out;
  }
  string name = identifier;
  if (string_startswith(name, "Shader")) {
    string_replace(name, "Shader", "Closure");
  }
  for (const char *suffix : {"_Float", "_Vector", "_Color", "_Rotation"}) {
    if (string_endswith(name, suffix)) {
      name = name.substr(0, name.size() - strlen(suffix));
    }
  }
  return node->output(name.c_str());
}

/* "Color Attribute" -> "color_attribute": string sockets in Blender that are
 * parameters in Cycles. */
string snake_case(const string &s)
{
  string r = string_to_lower(s);
  for (char &c : r) {
    if (c == ' ') {
      c = '_';
    }
  }
  return r;
}

/* Fills `graph` from the Python dict. A malformed dict raises InputError;
 * content Cycles cannot take only adds warnings. */
void build_graph(PyObject *g, ShaderGraph *graph, vector<string> &warnings, string &displacement_method)
{
  const string owner = get_string(g, "name", "material");
  displacement_method = get_string(g, "displacement_method", "BUMP");
  PyObject *nodes = item(g, "nodes");
  vector<ShaderNode *> created;
  if (nodes != nullptr) {
    if (!PyList_Check(nodes)) {
      throw InputError{owner + ": 'nodes' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(nodes); i++) {
      PyObject *nd = PyList_GetItem(nodes, i);
      const string type = get_string(nd, "type", "");
      const string name = get_string(nd, "name", type);
      const NodeType *node_type = NodeType::find(ustring(type));
      if (node_type == nullptr || node_type->type != NodeType::SHADER || node_type->create == nullptr ||
          type == "output")
      {
        warnings.push_back(owner + ": node " + name + " has the unknown type " + type + ": left out");
        created.push_back(nullptr);
        continue;
      }
      ShaderNode *node = graph->create_node(node_type);
      created.push_back(node);
      if (PyObject *params = item(nd, "params")) {
        if (!PyDict_Check(params)) {
          throw InputError{owner + ": 'params' of node " + name + " must be a dict"};
        }
        PyObject *key, *value;
        Py_ssize_t pos = 0;
        while (PyDict_Next(params, &pos, &key, &value)) {
          const char *k = PyUnicode_Check(key) ? PyUnicode_AsUTF8(key) : nullptr;
          if (k == nullptr) {
            PyErr_Clear();
            continue;
          }
          const SocketType *st = node_type->find_input(ustring(k));
          if (st == nullptr) {
            warnings.push_back(owner + ": node " + name + " (" + type + ") has no setting " + k);
            continue;
          }
          const string err = set_socket(node, *st, value);
          if (!err.empty()) {
            warnings.push_back(owner + ": node " + name + " setting " + k + " " + err);
          }
        }
      }
      if (PyObject *inputs = item(nd, "inputs")) {
        if (!PyList_Check(inputs)) {
          throw InputError{owner + ": 'inputs' of node " + name + " must be a list"};
        }
        for (Py_ssize_t k = 0; k < PyList_Size(inputs); k++) {
          PyObject *t = PyList_GetItem(inputs, k);
          if (!PyTuple_Check(t) || PyTuple_Size(t) != 3 || !PyUnicode_Check(PyTuple_GetItem(t, 0)) ||
              !PyUnicode_Check(PyTuple_GetItem(t, 1)))
          {
            throw InputError{owner + ": inputs of node " + name + " must be (identifier, name, value)"};
          }
          const string id = PyUnicode_AsUTF8(PyTuple_GetItem(t, 0));
          const string ui = PyUnicode_AsUTF8(PyTuple_GetItem(t, 1));
          PyObject *value = PyTuple_GetItem(t, 2);
          const SocketType *st = nullptr;
          if (ShaderInput *in = find_input(node, id, ui)) {
            if (in->type() == SocketType::CLOSURE) {
              continue;
            }
            st = &in->socket_type;
          }
          else {
            st = node_type->find_input(ustring(snake_case(id)));
          }
          if (st == nullptr) {
            warnings.push_back(owner + ": node " + name + " (" + type + ") has no input " + id);
            continue;
          }
          const string err = set_socket(node, *st, value);
          if (!err.empty()) {
            warnings.push_back(owner + ": node " + name + " input " + id + " " + err);
          }
        }
      }
    }
  }

  auto connect = [&](ShaderOutput *from, ShaderInput *to, const string &what) {
    if ((from->type() == SocketType::CLOSURE) != (to->type() == SocketType::CLOSURE)) {
      warnings.push_back(owner + ": " + what + " links a shader to a value or a value to a shader: left out");
      return;
    }
    if (to->link) {
      warnings.push_back(owner + ": " + what + " is linked twice: the second link is left out");
      return;
    }
    graph->connect(from, to);
  };
  auto node_at = [&](PyObject *v, const char *what) -> ShaderNode * {
    const long i = PyLong_Check(v) ? PyLong_AsLong(v) : -1;
    if (PyErr_Occurred()) {
      PyErr_Clear();
    }
    if (i < 0 || size_t(i) >= created.size()) {
      throw InputError{owner + ": a link " + what + " a node that does not exist"};
    }
    return created[size_t(i)];
  };

  if (PyObject *links = item(g, "links")) {
    if (!PyList_Check(links)) {
      throw InputError{owner + ": 'links' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(links); i++) {
      PyObject *l = PyList_GetItem(links, i);
      if (!PyTuple_Check(l) || PyTuple_Size(l) != 4 || !PyUnicode_Check(PyTuple_GetItem(l, 1)) ||
          !PyUnicode_Check(PyTuple_GetItem(l, 3)))
      {
        throw InputError{owner + ": links must be (from node, output, to node, input)"};
      }
      ShaderNode *from = node_at(PyTuple_GetItem(l, 0), "from");
      ShaderNode *to = node_at(PyTuple_GetItem(l, 2), "to");
      if (from == nullptr || to == nullptr) {
        continue; /* A left-out node: the input keeps its value. */
      }
      const string out_id = PyUnicode_AsUTF8(PyTuple_GetItem(l, 1));
      const string in_id = PyUnicode_AsUTF8(PyTuple_GetItem(l, 3));
      ShaderOutput *out = find_output(from, out_id);
      ShaderInput *in = find_input(to, in_id, in_id);
      if (out == nullptr || in == nullptr) {
        warnings.push_back(owner + ": link from " + from->type->name.string() + " " + out_id + " to " +
                           to->type->name.string() + " " + in_id + " has no matching Cycles socket");
        continue;
      }
      connect(out, in, "the link to " + to->type->name.string() + " " + in_id);
    }
  }

  if (PyObject *outputs = item(g, "outputs")) {
    if (!PyList_Check(outputs)) {
      throw InputError{owner + ": 'outputs' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(outputs); i++) {
      PyObject *o = PyList_GetItem(outputs, i);
      if (!PyTuple_Check(o) || PyTuple_Size(o) != 3 || !PyUnicode_Check(PyTuple_GetItem(o, 1)) ||
          !PyUnicode_Check(PyTuple_GetItem(o, 2)))
      {
        throw InputError{owner + ": outputs must be (from node, output, Surface | Volume | Displacement)"};
      }
      ShaderNode *from = node_at(PyTuple_GetItem(o, 0), "from");
      if (from == nullptr) {
        continue;
      }
      const string out_id = PyUnicode_AsUTF8(PyTuple_GetItem(o, 1));
      const string slot = PyUnicode_AsUTF8(PyTuple_GetItem(o, 2));
      if (slot != "Surface" && slot != "Volume" && slot != "Displacement") {
        throw InputError{owner + ": unknown output " + slot};
      }
      ShaderOutput *out = find_output(from, out_id);
      if (out == nullptr) {
        warnings.push_back(owner + ": " + from->type->name.string() + " has no output " + out_id);
        continue;
      }
      connect(out, graph->output()->input(slot.c_str()), "the " + slot + " output");
    }
  }
}

/* UV maps, generated coordinates and colour attributes of a mesh, for its
 * shaders. Per triangle corner, or per vertex for generated coordinates.
 * Cycles computes the tangents of UV maps itself where shaders need them. */
void add_shading_attributes(Mesh *mesh, PyObject *attrs, const string &name, const size_t nverts, const size_t ntris)
{
  const size_t ncorners = ntris * 3;
  if (PyObject *maps = item(attrs, "uv_maps")) {
    if (!PyList_Check(maps)) {
      throw InputError{"mesh " + name + ": 'uv_maps' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(maps); i++) {
      PyObject *m = PyList_GetItem(maps, i);
      const string uv_name = get_string(m, "name", "UVMap");
      const bool active = get_bool(m, "active_render", false);
      vector<float> uv;
      get_buffer(m, "uv", uv, 2);
      if (uv.size() != ncorners * 2) {
        throw InputError{"mesh " + name + ": UV map " + uv_name + " needs 2 values per triangle corner"};
      }
      Attribute *a = active ? mesh->attributes.add(ATTR_STD_UV, ustring(uv_name)) :
                              mesh->attributes.add(ustring(uv_name), TypeFloat2, ATTR_ELEMENT_CORNER);
      memcpy(a->data_for_write<float2>(), uv.data(), uv.size() * sizeof(float));
    }
  }
  if (item(attrs, "generated")) {
    vector<float> gen;
    get_buffer(attrs, "generated", gen, 3);
    if (gen.size() != nverts * 3) {
      throw InputError{"mesh " + name + ": 'generated' needs 3 values per vertex"};
    }
    Attribute *a = mesh->attributes.add(ATTR_STD_GENERATED);
    packed_float3 *gd = a->data_for_write<packed_float3>();
    for (size_t v = 0; v < nverts; v++) {
      gd[v] = make_float3(gen[v * 3], gen[v * 3 + 1], gen[v * 3 + 2]);
    }
  }
  if (PyObject *colors = item(attrs, "colors")) {
    if (!PyList_Check(colors)) {
      throw InputError{"mesh " + name + ": 'colors' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(colors); i++) {
      PyObject *c = PyList_GetItem(colors, i);
      const string cname = get_string(c, "name", "Color");
      vector<float> col;
      get_buffer(c, "color", col, 4);
      if (col.size() != ncorners * 4) {
        throw InputError{"mesh " + name + ": colour attribute " + cname + " needs 4 values per triangle corner"};
      }
      Attribute *a = mesh->attributes.add(ustring(cname), TypeRGBA, ATTR_ELEMENT_CORNER);
      if (get_bool(c, "active", false)) {
        a->std = ATTR_STD_VERTEX_COLOR;
      }
      float4 *cd = a->data_for_write<float4>();
      for (size_t k = 0; k < ncorners; k++) {
        cd[k] = make_float4(col[k * 4], col[k * 4 + 1], col[k * 4 + 2], col[k * 4 + 3]);
      }
    }
  }
}

struct FurResult {
  FurProcedural *node = nullptr;
  string name;
};

/* Render passes besides Combined, as Blender's Cycles maps its view layer
 * passes: the Cycles pass type and the channels Blender keeps for it. */
struct PassKind {
  const char *type;
  PassType pass_type;
  int channels;
};

const PassKind pass_kinds[] = {
    {"depth", PASS_DEPTH, 1},
    {"mist", PASS_MIST, 1},
    {"position", PASS_POSITION, 3},
    {"normal", PASS_NORMAL, 3},
    {"motion", PASS_MOTION, 4},
    {"uv", PASS_UV, 3},
    {"object_id", PASS_OBJECT_ID, 1},
    {"material_id", PASS_MATERIAL_ID, 1},
    {"diffuse_direct", PASS_DIFFUSE_DIRECT, 3},
    {"diffuse_indirect", PASS_DIFFUSE_INDIRECT, 3},
    {"diffuse_color", PASS_DIFFUSE_COLOR, 3},
    {"glossy_direct", PASS_GLOSSY_DIRECT, 3},
    {"glossy_indirect", PASS_GLOSSY_INDIRECT, 3},
    {"glossy_color", PASS_GLOSSY_COLOR, 3},
    {"transmission_direct", PASS_TRANSMISSION_DIRECT, 3},
    {"transmission_indirect", PASS_TRANSMISSION_INDIRECT, 3},
    {"transmission_color", PASS_TRANSMISSION_COLOR, 3},
    {"volume_direct", PASS_VOLUME_DIRECT, 3},
    {"volume_indirect", PASS_VOLUME_INDIRECT, 3},
    {"emission", PASS_EMISSION, 3},
    {"background", PASS_BACKGROUND, 3},
    {"ao", PASS_AO, 3},
    {"shadow_catcher", PASS_SHADOW_CATCHER, 3},
    /* Shader AOVs, named as the view layer's AOVs: AOV Output nodes of the
     * same name write into them. */
    {"aov_color", PASS_AOV_COLOR, 4},
    {"aov_value", PASS_AOV_VALUE, 1},
};

struct PassRequest {
  string name; /* Blender's name, also the Cycles pass name. */
  PassType type;
  int channels;
  /* Light group of a Combined pass of one light group, else empty. */
  string lightgroup;
};

/* desc["passes"]: a list of (name, type) pairs, type as in pass_kinds. */
vector<PassRequest> get_passes(PyObject *desc)
{
  vector<PassRequest> passes;
  PyObject *list = item(desc, "passes");
  if (list == nullptr || list == Py_None) {
    return passes;
  }
  if (!PyList_Check(list)) {
    throw InputError{"'passes' must be a list"};
  }
  for (Py_ssize_t i = 0; i < PyList_Size(list); i++) {
    PyObject *p = PyList_GetItem(list, i);
    if (!PyTuple_Check(p) || PyTuple_Size(p) != 2 || !PyUnicode_Check(PyTuple_GetItem(p, 0)) ||
        !PyUnicode_Check(PyTuple_GetItem(p, 1)))
    {
      throw InputError{"each pass must be a (name, type) pair of strings"};
    }
    const char *name = PyUnicode_AsUTF8(PyTuple_GetItem(p, 0));
    const char *type = PyUnicode_AsUTF8(PyTuple_GetItem(p, 1));
    if (name == nullptr || type == nullptr) {
      PyErr_Clear();
      throw InputError{"a pass name or type is not valid text"};
    }
    const PassKind *kind = nullptr;
    for (const PassKind &k : pass_kinds) {
      if (strcmp(k.type, type) == 0) {
        kind = &k;
      }
    }
    if (kind == nullptr) {
      throw InputError{string("unknown pass type '") + type + "'"};
    }
    if (name[0] == '\0' || strcmp(name, "combined") == 0 || strcmp(name, "Combined") == 0) {
      throw InputError{string("pass name '") + name + "' is not allowed"};
    }
    for (const PassRequest &r : passes) {
      if (r.name == name) {
        throw InputError{string("pass '") + name + "' is listed twice"};
      }
    }
    passes.push_back({name, kind->pass_type, kind->channels, ""});
  }

  /* desc["lightgroups"]: the view layer's light group names. As Blender's
   * Cycles, each is a Combined pass of the light reaching the camera from the
   * lights, emissive objects and world in that group, named "Combined_<name>",
   * RGB. */
  PyObject *groups = item(desc, "lightgroups");
  if (groups == nullptr || groups == Py_None) {
    return passes;
  }
  if (!PyList_Check(groups)) {
    throw InputError{"'lightgroups' must be a list"};
  }
  for (Py_ssize_t i = 0; i < PyList_Size(groups); i++) {
    PyObject *g = PyList_GetItem(groups, i);
    const char *group = PyUnicode_Check(g) ? PyUnicode_AsUTF8(g) : nullptr;
    if (group == nullptr) {
      PyErr_Clear();
      throw InputError{"each light group must be a name"};
    }
    if (group[0] == '\0') {
      throw InputError{"a light group has no name"};
    }
    const string name = string("Combined_") + group;
    for (const PassRequest &r : passes) {
      if (r.name == name) {
        throw InputError{"pass '" + name + "' is listed twice"};
      }
    }
    passes.push_back({name, PASS_COMBINED, 3, group});
  }
  return passes;
}

/* desc["cryptomatte"]: {"types": a list of "object", "material" and "asset",
 * "layers": RGBA passes per type, 1 to 8}, as Blender's Cycles renders its view
 * layer's Cryptomatte: passes "CryptoObject00" and on, two ID and weight pairs
 * per pass. */
struct CryptomatteRequest {
  CryptomatteType types = CRYPT_NONE;
  int layers = 0;
  /* Pass name, Cycles pass name, type name, in the order asked for. */
  vector<std::pair<string, string>> passes;
  vector<string> kinds;
};

CryptomatteRequest get_cryptomatte(PyObject *desc, const vector<PassRequest> &others)
{
  CryptomatteRequest r;
  PyObject *c = item(desc, "cryptomatte");
  if (c == nullptr || c == Py_None) {
    return r;
  }
  if (!PyDict_Check(c)) {
    throw InputError{"'cryptomatte' must be a dict"};
  }
  PyObject *types = item(c, "types");
  if (types == nullptr || types == Py_None) {
    return r;
  }
  if (!PyList_Check(types)) {
    throw InputError{"'cryptomatte' 'types' must be a list"};
  }
  if (PyList_Size(types) == 0) {
    return r;
  }
  r.layers = int(get_int(c, "layers", 3, 1, 8));
  for (Py_ssize_t i = 0; i < PyList_Size(types); i++) {
    PyObject *t = PyList_GetItem(types, i);
    const char *type = PyUnicode_Check(t) ? PyUnicode_AsUTF8(t) : nullptr;
    if (type == nullptr) {
      PyErr_Clear();
      throw InputError{"each Cryptomatte type must be text"};
    }
    CryptomatteType bit = CRYPT_NONE;
    const char *prefix = nullptr;
    if (strcmp(type, "object") == 0) {
      bit = CRYPT_OBJECT;
      prefix = "CryptoObject";
    }
    else if (strcmp(type, "material") == 0) {
      bit = CRYPT_MATERIAL;
      prefix = "CryptoMaterial";
    }
    else if (strcmp(type, "asset") == 0) {
      bit = CRYPT_ASSET;
      prefix = "CryptoAsset";
    }
    else {
      throw InputError{string("unknown Cryptomatte type '") + type + "'"};
    }
    if (r.types & bit) {
      throw InputError{string("Cryptomatte type '") + type + "' is listed twice"};
    }
    r.types = CryptomatteType(r.types | bit);
    r.kinds.emplace_back(type);
    for (int l = 0; l < r.layers; l++) {
      const string name = string_printf("%s%02d", prefix, l);
      for (const PassRequest &o : others) {
        if (o.name == name) {
          throw InputError{"pass '" + name + "' is listed twice"};
        }
      }
      r.passes.emplace_back(name, type);
    }
  }
  return r;
}

struct RenderOutput {
  vector<float> pixels;
  int width = 0;
  int height = 0;
  string error;
  bool cancelled = false;
  double time = 0.0;
  double render_time = 0.0;
  size_t memory_peak = 0;
  size_t spilled_peak = 0;
  /* Blender's RSS when the render ended, the scene still in memory: what the
   * process held while it sampled, after what the render freed (the fur's host
   * data) went back to the system. */
  size_t rss_rendered = 0;
  /* Rungs of the degradation ladder the render used (Scene::degradation). */
  string degradation = "none";
  int samples = 0;
  /* Strands each Fur object rendered, dropped, rendered as linear curves and
   * left out by the degradation ladder's strand LOD. */
  struct FurCount {
    size_t rendered = 0, dropped = 0, linear = 0, lod = 0;
    /* Objects the fur was placed on (its skin and the instances sharing it). */
    size_t placements = 0;
  };
  vector<FurCount> fur_counts;
  /* Pass name, channels, pixels (rows bottom to top). */
  vector<std::tuple<string, int, vector<float>>> passes;
  /* Cryptomatte type and its manifest (names and their hashes, JSON). */
  vector<std::pair<string, string>> cryptomatte_manifests;
};

int time_to_attr_step(const int step, const int num_steps)
{
  const int center = (num_steps - 1) / 2;
  return (step == center) ? 0 : (step < center) ? step + 1 : step;
}

/* A camera description, read and checked (parse_camera) before anything is
 * changed. */
/* Blender's hair curves (Curves objects) as a Cycles Hair: points per curve
 * ("curve_counts"), keys ("keys", x y z per point) and radii ("radius"), at
 * every motion step when they move ("motion_keys", "motion_radius"), linear
 * segments or the scene's curve shape ("linear"), a material slot per curve
 * ("curve_material", optional: Blender's Cycles 5.2.0 renders every curve of
 * a Curves object with its first material, and the addon sends none), the UV map Blender keeps per curve
 * ("surface_uv_coordinate", as "uv") and generic point and curve attributes.
 * Hair Info's Intercept, Length and Random are written when a shader reads
 * them, as Blender's Cycles writes them. Curves of fewer than 2 points and
 * curves with a key that is not a finite number are left out, with a
 * warning. */
Hair *make_curves(Scene *scene,
                  PyObject *d,
                  const string &name,
                  array<Node *> shaders,
                  const int num_steps)
{
  vector<int> counts, curve_material;
  vector<float> keys, radius;
  get_buffer(d, "curve_counts", counts, 1);
  get_buffer(d, "keys", keys, 3);
  get_buffer(d, "radius", radius, 1);
  const size_t nkeys = keys.size() / 3;
  if (radius.size() != nkeys) {
    throw InputError{"curves " + name + ": 'radius' needs one value per point"};
  }
  if (nkeys > size_t(INT_MAX) || counts.size() > size_t(INT_MAX)) {
    throw InputError{"curves " + name + " are too large"};
  }
  size_t total = 0;
  for (const int c : counts) {
    if (c < 0) {
      throw InputError{"curves " + name + ": a curve has a negative point count"};
    }
    total += size_t(c);
  }
  if (total != nkeys) {
    throw InputError{string_printf(
        "curves %s: the curves hold %zu points, 'keys' %zu", name.c_str(), total, nkeys)};
  }
  if (item(d, "curve_material")) {
    get_buffer(d, "curve_material", curve_material, 1);
    if (curve_material.size() != counts.size()) {
      throw InputError{"curves " + name + ": 'curve_material' needs one value per curve"};
    }
  }
  vector<vector<float>> motion_keys, motion_radius;
  if (num_steps > 1) {
    get_buffer_list(d, "motion_keys", motion_keys);
    get_buffer_list(d, "motion_radius", motion_radius);
    if (!motion_keys.empty() || !motion_radius.empty()) {
      if (motion_keys.size() != size_t(num_steps) || motion_radius.size() != size_t(num_steps)) {
        throw InputError{string_printf("curves %s have %zu motion steps, the render %d",
                                       name.c_str(),
                                       motion_keys.size(),
                                       num_steps)};
      }
      for (int step = 0; step < num_steps; step++) {
        if (motion_keys[step].size() != keys.size() || motion_radius[step].size() != nkeys) {
          throw InputError{"curves " + name + " change their point count during the shutter"};
        }
      }
    }
  }

  /* The curves kept: 2 points or more, every key finite at every step. */
  auto finite_key = [](const vector<float> &k, const vector<float> &r, const size_t i) {
    return std::isfinite(k[i * 3]) && std::isfinite(k[i * 3 + 1]) && std::isfinite(k[i * 3 + 2]) &&
           std::isfinite(r[i]);
  };
  vector<char> keep(counts.size(), 0);
  vector<size_t> first(counts.size(), 0);
  size_t kept_curves = 0, kept_keys = 0, short_curves = 0, bad_curves = 0;
  {
    size_t k = 0;
    for (size_t c = 0; c < counts.size(); k += size_t(counts[c]), c++) {
      first[c] = k;
      if (counts[c] < 2) {
        short_curves++;
        continue;
      }
      bool ok = true;
      for (size_t i = k; ok && i < k + size_t(counts[c]); i++) {
        ok = finite_key(keys, radius, i);
        for (int step = 0; ok && step < int(motion_keys.size()); step++) {
          ok = finite_key(motion_keys[step], motion_radius[step], i);
        }
      }
      if (!ok) {
        bad_curves++;
        continue;
      }
      keep[c] = 1;
      kept_curves++;
      kept_keys += size_t(counts[c]);
    }
  }
  if (short_curves > 0) {
    LOG_WARNING << "Curves " << name << ": " << short_curves
                << " curve(s) of fewer than 2 points left out.";
  }
  if (bad_curves > 0) {
    LOG_WARNING << "Curves " << name << ": " << bad_curves
                << " curve(s) with a point that is not a finite number left out.";
  }

  /* Hair Info is written when a shader reads it, as Blender's Cycles writes
   * it. Read before the shaders go to the Hair: Cycles' socket setters take
   * the array they are given and leave it empty. */
  const size_t num_shaders = shaders.size();
  bool need_intercept = false, need_length = false, need_random = false;
  for (const Node *node : shaders) {
    const Shader *shader = static_cast<const Shader *>(node);
    need_intercept |= shader->attributes.find(ATTR_STD_CURVE_INTERCEPT);
    need_length |= shader->attributes.find(ATTR_STD_CURVE_LENGTH);
    need_random |= shader->attributes.find(ATTR_STD_CURVE_RANDOM);
  }

  Hair *hair = scene->create_node<Hair>();
  hair->name = ustring(name);
  hair->set_used_shaders(shaders);
  hair->curve_shape = get_bool(d, "linear", false) ? CURVE_THICK_LINEAR : scene->params.hair_shape;
  const bool use_motion = !motion_keys.empty();
  hair->set_use_motion_blur(use_motion);
  hair->set_motion_steps(use_motion ? num_steps : 3);
  hair->resize_curves(int(kept_curves), int(kept_keys));
  Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
  Attribute *attr_R = hair->attributes.find(ATTR_STD_RADIUS);
  if (use_motion) {
    attr_P->add_motion(hair);
    attr_R->add_motion(hair);
  }
  packed_float3 *P = hair->get_position_for_write();
  float *R = hair->get_radius_for_write();
  int *first_key = hair->get_curve_first_key().data();
  int *curve_shader = hair->get_curve_shader().data();
  vector<size_t> src_curve;
  src_curve.reserve(kept_curves);
  {
    size_t dst = 0;
    for (size_t c = 0; c < counts.size(); c++) {
      if (!keep[c]) {
        continue;
      }
      first_key[src_curve.size()] = int(dst);
      const int m = curve_material.empty() ? 0 : curve_material[c];
      curve_shader[src_curve.size()] = clamp(m, 0, int(num_shaders) - 1);
      src_curve.push_back(c);
      for (size_t i = first[c]; i < first[c] + size_t(counts[c]); i++, dst++) {
        P[dst] = make_float3(keys[i * 3], keys[i * 3 + 1], keys[i * 3 + 2]);
        R[dst] = std::max(radius[i], 0.0f);
      }
    }
  }
  if (use_motion) {
    for (int step = 0; step < num_steps; step++) {
      const int attr_step = time_to_attr_step(step, num_steps);
      if (attr_step == 0) {
        continue; /* The centre step is `keys`. */
      }
      packed_float3 *mP = attr_P->data_for_write<packed_float3>(attr_step);
      float *mR = attr_R->data_for_write<float>(attr_step);
      size_t dst = 0;
      for (const size_t c : src_curve) {
        for (size_t i = first[c]; i < first[c] + size_t(counts[c]); i++, dst++) {
          const vector<float> &k = motion_keys[size_t(step)];
          mP[dst] = make_float3(k[i * 3], k[i * 3 + 1], k[i * 3 + 2]);
          mR[dst] = std::max(motion_radius[size_t(step)][i], 0.0f);
        }
      }
    }
  }
  hair->tag_position_modified();
  hair->tag_radius_modified();
  hair->tag_curve_first_key_modified();
  hair->tag_curve_shader_modified();

  /* Hair Info, as Blender's Cycles writes it for its curves: Intercept by
   * length along the curve (0 at the root, 1 at the tip), Length, and Random
   * hashed from the curve's index. */
  if (need_intercept || need_length) {
    float *intercept = need_intercept ?
                           hair->attributes.add(ATTR_STD_CURVE_INTERCEPT)->data_for_write<float>() :
                           nullptr;
    float *length = need_length ?
                        hair->attributes.add(ATTR_STD_CURVE_LENGTH)->data_for_write<float>() :
                        nullptr;
    for (size_t c = 0; c < src_curve.size(); c++) {
      const size_t k0 = size_t(first_key[c]);
      const size_t n = size_t(counts[src_curve[c]]);
      float along = 0.0f;
      if (intercept) {
        intercept[k0] = 0.0f;
      }
      for (size_t i = 1; i < n; i++) {
        along += len(float3(P[k0 + i]) - float3(P[k0 + i - 1]));
        if (intercept) {
          intercept[k0 + i] = along;
        }
      }
      if (intercept && along > 0.0f) {
        for (size_t i = 1; i < n; i++) {
          intercept[k0 + i] /= along;
        }
      }
      if (length) {
        length[c] = along;
      }
    }
  }
  if (need_random) {
    float *random = hair->attributes.add(ATTR_STD_CURVE_RANDOM)->data_for_write<float>();
    for (size_t c = 0; c < src_curve.size(); c++) {
      random[c] = hash_uint2_to_float(uint(src_curve[c]), 0u);
    }
  }

  /* The UV map Blender keeps per curve, and generic attributes, per point or
   * per curve, of the curves kept. */
  auto copy_values = [&](const vector<float> &values, const bool per_point, const int width,
                         float *dst, const int dst_width) {
    size_t out = 0;
    for (const size_t c : src_curve) {
      const size_t from = per_point ? first[c] : c;
      const size_t n = per_point ? size_t(counts[c]) : 1;
      for (size_t i = from; i < from + n; i++, out++) {
        for (int w = 0; w < dst_width; w++) {
          dst[out * dst_width + w] = w < width ? values[i * width + w] : 0.0f;
        }
      }
    }
  };
  if (item(d, "uv")) {
    vector<float> uv;
    get_buffer(d, "uv", uv, 2);
    if (uv.size() != counts.size() * 2) {
      throw InputError{"curves " + name + ": 'uv' needs 2 values per curve"};
    }
    Attribute *a = hair->attributes.add(ATTR_STD_UV, ustring("surface_uv_coordinate"));
    copy_values(uv, false, 2, reinterpret_cast<float *>(a->data_for_write<float2>()), 2);
  }
  if (PyObject *attrs = item(d, "attributes"); attrs != nullptr && attrs != Py_None) {
    if (!PyList_Check(attrs)) {
      throw InputError{"curves " + name + ": 'attributes' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(attrs); i++) {
      PyObject *a = PyList_GetItem(attrs, i);
      const string aname = get_string(a, "name", "");
      const string domain = get_string(a, "domain", "POINT");
      const string type = get_string(a, "type", "FLOAT");
      if (aname.empty() || hair->attributes.find(ustring(aname))) {
        continue;
      }
      if (domain != "POINT" && domain != "CURVE") {
        throw InputError{"curves " + name + ": attribute " + aname + " has domain " + domain};
      }
      const bool per_point = domain == "POINT";
      const int width = type == "FLOAT" ? 1 : type == "FLOAT2" ? 2 : type == "FLOAT_VECTOR" ? 3 : 4;
      vector<float> values;
      get_buffer(a, "values", values, size_t(width));
      if (values.size() != (per_point ? nkeys : counts.size()) * size_t(width)) {
        throw InputError{"curves " + name + ": attribute " + aname + " has the wrong size"};
      }
      const AttributeElement element = per_point ? ATTR_ELEMENT_CURVE_KEY : ATTR_ELEMENT_CURVE;
      if (width == 1) {
        copy_values(values, per_point, 1,
                    hair->attributes.add(ustring(aname), TypeFloat, element)->data_for_write<float>(), 1);
      }
      else if (width == 2) {
        copy_values(values, per_point, 2,
                    reinterpret_cast<float *>(
                        hair->attributes.add(ustring(aname), TypeFloat2, element)->data_for_write<float2>()),
                    2);
      }
      else if (width == 3) {
        packed_float3 *dst =
            hair->attributes.add(ustring(aname), TypeVector, element)->data_for_write<packed_float3>();
        vector<float> tmp((per_point ? kept_keys : kept_curves) * 3);
        copy_values(values, per_point, 3, tmp.data(), 3);
        for (size_t k = 0; k < tmp.size() / 3; k++) {
          dst[k] = make_float3(tmp[k * 3], tmp[k * 3 + 1], tmp[k * 3 + 2]);
        }
      }
      else {
        copy_values(values, per_point, 4,
                    reinterpret_cast<float *>(
                        hair->attributes.add(ustring(aname), TypeRGBA, element)->data_for_write<float4>()),
                    4);
      }
    }
  }
  return hair;
}

struct CameraDesc {
  vector<Transform> matrices;
  bool ortho = false;
  vector<float> viewplane;
  float clip_start = 0.1f;
  float clip_end = 1000.0f;
};

/* Reads a camera description: `num_steps` matrices, or one. An orthographic
 * camera may clip behind its position (a negative clip_start), as Blender's
 * orthographic viewport does. */
CameraDesc parse_camera(PyObject *cam, const int num_steps)
{
  CameraDesc c;
  c.matrices = get_matrices(cam, "matrices", num_steps);
  c.ortho = get_string(cam, "type", "PERSP") == "ORTHO";
  /* The viewplane is given in units where the perspective field of view is
   * 90 degrees: the tangent of the half angle for a perspective camera, half
   * the view size for an orthographic one. */
  get_buffer(cam, "viewplane", c.viewplane, 4);
  if (c.viewplane.size() != 4 || !(c.viewplane[1] > c.viewplane[0]) || !(c.viewplane[3] > c.viewplane[2])) {
    throw InputError{"'viewplane' must be left, right, bottom, top with right > left, top > bottom"};
  }
  c.clip_end = max(get_float(cam, "clip_end", 1000.0f), 1e-4f);
  c.clip_start = get_float(cam, "clip_start", 0.1f);
  c.clip_start = (c.ortho && c.clip_start < 0.0f) ? c.clip_start : max(c.clip_start, 1e-5f);
  if (!std::isfinite(c.clip_start) || !std::isfinite(c.clip_end)) {
    throw InputError{"the camera's clip_start and clip_end must be finite"};
  }
  return c;
}

/* Sets the camera: Blender cameras look down -Z, Cycles cameras down +Z. With
 * `motion`, every matrix as a motion step. */
void apply_camera(
    Camera *camera, const CameraDesc &c, const int width, const int height, const bool motion, const float shutter)
{
  const Transform flip = transform_scale(1.0f, 1.0f, -1.0f);
  camera->set_matrix(c.matrices[c.matrices.size() / 2] * flip);
  if (motion) {
    const int num_steps = int(c.matrices.size());
    array<Transform> steps;
    steps.resize(size_t(num_steps));
    for (int i = 0; i < num_steps; i++) {
      steps[i] = c.matrices[size_t(i)] * flip;
    }
    camera->set_motion(steps);
    camera->set_shuttertime(shutter);
    camera->set_motion_position(MOTION_POSITION_CENTER);
  }
  camera->set_camera_type(c.ortho ? CAMERA_ORTHOGRAPHIC : CAMERA_PERSPECTIVE);
  camera->set_fov(M_PI_2_F);
  /* The same before and after the frame: the Vector pass would read a
   * zoom between them otherwise. */
  camera->set_fov_pre(M_PI_2_F);
  camera->set_fov_post(M_PI_2_F);
  camera->set_full_width(width);
  camera->set_full_height(height);
  camera->set_viewplane_left(c.viewplane[0]);
  camera->set_viewplane_right(c.viewplane[1]);
  camera->set_viewplane_bottom(c.viewplane[2]);
  camera->set_viewplane_top(c.viewplane[3]);
  camera->set_nearclip(c.clip_start);
  camera->set_farclip(c.clip_end);
}

/* Fast GI Approximation: ambient occlusion tinted by the world after
 * `ao_bounces` bounces, replacing indirect light or added to it, with World >
 * Ambient Occlusion's factor, as Blender's Cycles. Also the world's Ambient
 * Occlusion distance and Mist Pass. */
void set_world_integrator(Scene *scene, PyObject *desc)
{
  Integrator *integrator = scene->integrator;
  if (item(desc, "ao_distance")) {
    integrator->set_ao_distance(max(get_float(desc, "ao_distance", 10.0f), 1e-4f));
  }
  const string fast_gi = get_string(desc, "fast_gi", "");
  const float ao_factor = get_float_in(desc, "ao_factor", 1.0f, 0.0f, 1e8f);
  const int ao_bounces = int(get_int(desc, "ao_bounces", 1, 0, 1024));
  if (fast_gi.empty()) {
    integrator->set_ao_factor(0.0f);
    integrator->set_ao_additive_factor(0.0f);
    integrator->set_ao_bounces(0);
  }
  else if (fast_gi == "REPLACE" || fast_gi == "ADD") {
    integrator->set_ao_factor(fast_gi == "REPLACE" ? ao_factor : 0.0f);
    integrator->set_ao_additive_factor(fast_gi == "ADD" ? ao_factor : 0.0f);
    integrator->set_ao_bounces(ao_bounces);
  }
  else {
    throw InputError{"'fast_gi' must be '', 'REPLACE' or 'ADD', not '" + fast_gi + "'"};
  }
  if (PyObject *mist = item(desc, "mist"); mist != nullptr && mist != Py_None) {
    /* World > Mist Pass, as Blender's Cycles reads it. */
    scene->film->set_mist_start(get_float(mist, "start", 5.0f));
    scene->film->set_mist_depth(max(get_float(mist, "depth", 25.0f), 0.0f));
    scene->film->set_mist_falloff(get_float(mist, "falloff", 2.0f));
  }
}

/* desc["world"], or nullptr for none. */
PyObject *world_of(PyObject *desc)
{
  PyObject *world = item(desc, "world");
  return world == Py_None ? nullptr : world;
}

/* The world's Sampling Method: NONE, AUTOMATIC or MANUAL. */
string world_sampling(PyObject *world)
{
  const string sampling = world ? get_string(world, "sampling_method", "AUTOMATIC") : "NONE";
  if (sampling != "NONE" && sampling != "AUTOMATIC" && sampling != "MANUAL") {
    throw InputError{"the world's 'sampling_method' must be NONE, AUTOMATIC or MANUAL, not '" +
                     sampling + "'"};
  }
  return sampling;
}

/* The world's shader: its node tree, or its colour and strength, and its
 * volume Sampling, Interpolation and Step Size. Also its light group and Ray
 * Visibility (its shadow setting does not apply). */
void set_world(Scene *scene, PyObject *world)
{
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  if (PyObject *g = world ? item(world, "graph") : nullptr; g != nullptr && g != Py_None) {
    /* The world's node tree. */
    vector<string> warnings;
    string displacement;
    build_graph(g, graph.get(), warnings, displacement);
    for (const string &w : warnings) {
      LOG_WARNING << w;
    }
  }
  else {
    const float3 color = world ? get_float3(world, "color", make_float3(0.05f)) : make_float3(0.05f);
    const float strength = world ? get_float(world, "strength", 1.0f) : 1.0f;
    BackgroundNode *bg = graph->create_node<BackgroundNode>();
    bg->set_color(color);
    bg->set_strength(strength);
    graph->connect(bg->output("Background"), graph->output()->input("Surface"));
  }
  scene->default_background->set_graph(std::move(graph));
  set_shader_settings(scene->default_background, world, "the world", true);
  scene->default_background->tag_update(scene);
  /* The world's light group, as Blender's Cycles. */
  scene->background->set_lightgroup(ustring(world ? get_string(world, "lightgroup", "") : ""));
  scene->background->set_visibility(world ? get_visibility(world, "visibility") :
                                            uint(PATH_RAY_VISIBILITY_ALL));
  scene->background->tag_update(scene);
}

/* The world as a light's settings: Map Resolution (Manual) or 0 (Cycles
 * chooses), Max Bounces, caustics and shadows. */
void set_background_light(BackgroundLight *light, PyObject *world, const string &sampling)
{
  light->set_use_mis(true);
  light->set_map_resolution(
      sampling == "MANUAL" ? int(get_int(world, "map_resolution", 1024, 4, 8192)) : 0);
  light->set_max_bounces(int(get_int(world, "max_bounces", 1024, 0, 1024)));
  light->set_use_caustics(get_bool(world, "is_caustics_light", false));
  light->set_cast_shadow(get_bool(world, "use_shadows", true));
}

/* A light of Blender's type `type`: SUN, SPOT, AREA or POINT. */
Light *create_light(Scene *scene, const string &type)
{
  if (type == "SUN") {
    return scene->create_node<SunLight>();
  }
  if (type == "SPOT") {
    return scene->create_node<SpotLight>();
  }
  if (type == "AREA") {
    return scene->create_node<AreaLight>();
  }
  if (type == "POINT") {
    return scene->create_node<PointLight>();
  }
  throw InputError{"unknown light type " + type};
}

/* A light's settings, with Blender's units: colour times power, through a
 * white emission of strength 1. `light` is of the type create_light() made for
 * `type`. */
void set_light(Light *light, const string &type, PyObject *l)
{
  if (type == "SUN") {
    static_cast<SunLight *>(light)->set_angle(get_float(l, "angle", 0.0f));
  }
  else if (type == "SPOT") {
    SpotLight *spot = static_cast<SpotLight *>(light);
    spot->set_radius(get_float(l, "radius", 0.0f));
    spot->set_angle(get_float(l, "spot_size", 0.785f));
    spot->set_smooth(get_float(l, "spot_blend", 0.15f));
    spot->set_is_sphere(get_bool(l, "is_sphere", true));
  }
  else if (type == "AREA") {
    AreaLight *area = static_cast<AreaLight *>(light);
    area->set_sizeu(get_float(l, "size_x", 1.0f));
    area->set_sizev(get_float(l, "size_y", 1.0f));
    area->set_ellipse(get_bool(l, "ellipse", false));
    area->set_spread(get_float(l, "spread", M_PI_F));
    /* A portal guides the world's sampling and does not emit. */
    area->set_is_portal(get_bool(l, "is_portal", false));
  }
  else if (type == "POINT") {
    PointLight *point = static_cast<PointLight *>(light);
    point->set_radius(get_float(l, "radius", 0.0f));
    point->set_is_sphere(get_bool(l, "is_sphere", true));
  }
  light->set_strength(get_float3(l, "color", one_float3()) * get_float(l, "energy", 10.0f));
  light->set_cast_shadow(get_bool(l, "cast_shadow", true));
  light->set_use_mis(get_bool(l, "use_mis", true));
  /* Blender's Cycles' own light settings, and Normalize. */
  light->set_max_bounces(int(get_int(l, "max_bounces", 1024, 0, 1024)));
  light->set_use_caustics(get_bool(l, "is_caustics_light", false));
  light->set_normalize(get_bool(l, "normalize", true));
}

/* A light's object: its names, light group, visibility and transform. */
void set_light_object(Object *object, PyObject *l, const Transform &tfm)
{
  object->name = ustring(get_string(l, "name", "light"));
  object->set_asset_name(ustring(get_string(l, "asset_name", object->name.string())));
  object->set_lightgroup(ustring(get_string(l, "lightgroup", "")));
  /* A light lights shadow catchers when it is one itself, as in Blender's
   * Cycles (lights are by default). */
  set_object_visibility(object, l);
  object->set_tfm(tfm);
}

/* The world as a light, as Blender's Cycles makes it for any world unless its
 * Sampling Method is None, emitting through the world's shader. Sets `object`
 * to its object. */
BackgroundLight *add_background_light(Scene *scene, PyObject *world, const string &sampling, Object *&object)
{
  BackgroundLight *light = scene->create_node<BackgroundLight>();
  set_background_light(light, world, sampling);
  array<Node *> used_shaders;
  used_shaders.push_back_slow(scene->default_background);
  light->set_used_shaders(used_shaders);
  object = scene->create_node<Object>();
  object->name = ustring("background_light");
  /* As Blender's Cycles lists the world in Cryptomatte Asset. */
  object->set_asset_name(ustring("World"));
  /* As Blender's Cycles: the world lights shadow catchers. */
  object->set_is_shadow_catcher(true);
  object->set_geometry(light);
  return light;
}

/* The white emission of strength 1 lights emit through, with Blender's units
 * in their strength (Cycles' default light shader emits nothing). */
Shader *add_light_shader(Scene *scene)
{
  Shader *light_shader = scene->create_node<Shader>();
  light_shader->name = ustring("light");
  unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
  EmissionNode *emission = graph->create_node<EmissionNode>();
  emission->set_color(one_float3());
  emission->set_strength(1.0f);
  graph->connect(emission->output("Emission"), graph->output()->input("Surface"));
  light_shader->set_graph(std::move(graph));
  light_shader->tag_update(scene);
  return light_shader;
}

/* A light and its object from the light's description, emitting through
 * `light_shader`, at the middle of its motion steps. */
std::pair<Light *, Object *> add_light(Scene *scene,
                                       Shader *light_shader,
                                       PyObject *l,
                                       const string &type,
                                       const vector<Transform> &m)
{
  Light *light = create_light(scene, type);
  set_light(light, type, l);
  array<Node *> shaders;
  shaders.push_back_slow(light_shader);
  light->set_used_shaders(shaders);
  Object *object = scene->create_node<Object>();
  set_light_object(object, l, m[m.size() / 2]);
  object->set_geometry(light);
  return {light, object};
}

/* A material's shader from its description: its node tree, or a Principled
 * BSDF of its colour, roughness and metallic (with `strand_color`, times the
 * groom's per-strand colour); its pass index and Settings. `settings` holds
 * the Settings (the material itself for meshes, "material_settings" for
 * fur). */
void set_material(Scene *scene,
                  Shader *shader,
                  PyObject *mat,
                  PyObject *graph_desc,
                  PyObject *settings,
                  const float3 default_color,
                  const float default_roughness,
                  const bool strand_color,
                  const char *pass_index_key,
                  const string &owner)
{
  if (graph_desc != nullptr && graph_desc != Py_None) {
    unique_ptr<ShaderGraph> graph = make_unique<ShaderGraph>();
    vector<string> warnings;
    string displacement;
    build_graph(graph_desc, graph.get(), warnings, displacement);
    for (const string &w : warnings) {
      LOG_WARNING << w;
    }
    shader->set_displacement_method(displacement == "TRUE" ? DISPLACE_TRUE :
                                    displacement == "BOTH" ? DISPLACE_BOTH :
                                                             DISPLACE_BUMP);
    shader->set_graph(std::move(graph));
  }
  else {
    shader->set_graph(surface_graph(get_float3(mat, "color", default_color),
                                    get_float(mat, "roughness", default_roughness),
                                    get_float(mat, "metallic", 0.0f),
                                    strand_color));
  }
  shader->set_pass_id(int(get_int(mat, pass_index_key, 0, 0, INT_MAX)));
  set_shader_settings(shader, settings, owner, false);
  shader->tag_update(scene);
}

/* What a Rendered viewport's session can change in place: the shaders of
 * materials (by name; a material without a node tree has a shader per mesh),
 * of furs (by fur name), the lights in the order the description gave them
 * (added, removed and changed by name), and the world as a light (made or
 * removed when its Sampling Method goes to or from None). */
struct ViewportShading {
  std::map<string, vector<Shader *>> materials;
  struct Fur {
    Shader *shader = nullptr;
    bool strand_color = false;
  };
  std::map<string, Fur> furs;
  struct LightNodes {
    string type;
    string name;
    Light *light = nullptr;
    Object *object = nullptr;
  };
  vector<LightNodes> lights;
  bool has_lights = false;
  /* The white emission every light emits through, made with the first. */
  Shader *light_shader = nullptr;
  BackgroundLight *background_light = nullptr;
  Object *background_object = nullptr;
  /* What viewport_transforms moves in place: the mesh objects by the names
   * the description gave them, and the furs, whose objects follow their
   * skins. */
  std::map<string, Object *> objects;
  /* A name two mesh objects share: no transform can be matched to it. */
  string duplicate_name;
  vector<FurProcedural *> fur_nodes;
};

/* A Rendered viewport: an interactive session, kept while the view moves
 * (viewport_view resets it with the new camera) and stopped when the scene
 * changes or the viewport closes. */
struct ViewportSession {
  unique_ptr<Session> session;
  /* Owned by the session. */
  CaptureOutputDriver *capture = nullptr;
  SessionParams session_params;
  BufferParams buffer_params;
  int width = 0;
  int height = 0;
  int samples = 0;
  /* Held while stopping, and by calls from the UI, which skip a busy session
   * rather than wait for it. */
  std::mutex mutex;
  bool stopped = false;
  /* The last line of g_recent_log handed to the addon. */
  uint64_t log_seen = 0;
  /* What viewport_update changes in place. */
  ViewportShading shading;
};

/* Releases the GIL for its lifetime when `on`. */
struct GilRelease {
  PyThreadState *state = nullptr;
  explicit GilRelease(const bool on) : state(on ? PyEval_SaveThread() : nullptr) {}
  ~GilRelease()
  {
    if (state) {
      PyEval_RestoreThread(state);
    }
  }
  GilRelease(const GilRelease &) = delete;
  GilRelease &operator=(const GilRelease &) = delete;
};

/* The integrator's and the film's settings a Rendered viewport changes in
 * place (viewport_update's 'integrator'), as Blender's Cycles syncs its
 * integrator at every update: the seed, clamping, adaptive sampling, Render >
 * Volumes, Light Paths, Fast GI Approximation (with the world's settings,
 * set_world_integrator) and Film > Transparent. The integrator's and the
 * film's values are all read before any is set. */
void set_integrator(Scene *scene, PyObject *desc)
{
  const int seed = int(get_int(desc, "seed", 0, 0, 0x7fffffff));
  const float clamp_indirect = get_float(desc, "clamp_indirect", 10.0f);
  const bool use_adaptive_sampling = get_bool(desc, "use_adaptive_sampling", true);
  const float adaptive_threshold = max(get_float(desc, "adaptive_threshold", 0.01f), 0.0f);
  const bool volume_ray_marching = get_bool(desc, "volume_ray_marching", false);
  const float volume_step_rate = get_float_in(desc, "volume_step_rate", 1.0f, 0.01f, 100.0f);
  const int volume_max_steps = int(get_int(desc, "volume_max_steps", 1024, 2, 65536));
  const int min_bounce = int(get_int(desc, "min_light_bounces", 0, 0, 1024));
  const int max_bounce = int(get_int(desc, "max_bounces", 12, 0, 1024));
  const int diffuse_bounce = int(get_int(desc, "diffuse_bounces", 4, 0, 1024));
  const int glossy_bounce = int(get_int(desc, "glossy_bounces", 4, 0, 1024));
  const int transmission_bounce = int(get_int(desc, "transmission_bounces", 12, 0, 1024));
  const int volume_bounce = int(get_int(desc, "volume_bounces", 0, 0, 1024));
  const int transparent_min = int(get_int(desc, "min_transparent_bounces", 0, 0, 1024));
  const int transparent_max = int(get_int(desc, "transparent_max_bounces", 8, 0, 1024));
  const bool caustics_reflective = get_bool(desc, "caustics_reflective", true);
  const bool caustics_refractive = get_bool(desc, "caustics_refractive", true);
  const float blur_glossy = get_float_in(desc, "blur_glossy", 1.0f, 0.0f, 10.0f);
  const float clamp_direct = get_float_in(desc, "clamp_direct", 0.0f, 0.0f, 1e8f);
  const bool use_light_tree = get_bool(desc, "use_light_tree", true);
  const float light_threshold = get_float_in(desc, "light_sampling_threshold", 0.01f, 0.0f, 1.0f);
  const bool film_transparent = get_bool(desc, "film_transparent", false);
  const bool transparent_glass = film_transparent && get_bool(desc, "film_transparent_glass", false);
  const float transparent_roughness =
      film_transparent ? clamp(get_float(desc, "film_transparent_roughness", 0.1f), 0.0f, 1.0f) : 0.0f;
  Integrator *integrator = scene->integrator;
  integrator->set_seed(seed);
  integrator->set_sample_clamp_indirect(clamp_indirect);
  integrator->set_use_adaptive_sampling(use_adaptive_sampling);
  integrator->set_adaptive_threshold(adaptive_threshold);
  /* Render > Volumes, with Blender's limits: Biased is ray marching, with its
   * Step Rate and Max Steps. */
  integrator->set_volume_ray_marching(volume_ray_marching);
  integrator->set_volume_step_rate(volume_step_rate);
  integrator->set_volume_max_steps(volume_max_steps);
  /* Light Paths, as Blender's Cycles reads them, with its defaults (a bare
   * Cycles scene has 7 bounces of every kind, no glossy filter and no light
   * threshold). */
  integrator->set_min_bounce(min_bounce);
  integrator->set_max_bounce(max_bounce);
  integrator->set_max_diffuse_bounce(diffuse_bounce);
  integrator->set_max_glossy_bounce(glossy_bounce);
  integrator->set_max_transmission_bounce(transmission_bounce);
  integrator->set_max_volume_bounce(volume_bounce);
  integrator->set_transparent_min_bounce(transparent_min);
  integrator->set_transparent_max_bounce(transparent_max);
  integrator->set_caustics_reflective(caustics_reflective);
  integrator->set_caustics_refractive(caustics_refractive);
  integrator->set_filter_glossy(blur_glossy);
  integrator->set_sample_clamp_direct(clamp_direct);
  integrator->set_use_light_tree(use_light_tree);
  integrator->set_light_sampling_threshold(light_threshold);
  /* Fast GI Approximation, the world's Ambient Occlusion distance and Mist
   * Pass. */
  set_world_integrator(scene, desc);
  /* Film > Transparent, as Blender's Cycles: the world is left out of the
   * Combined pass's colour and alpha, and with Transparent Glass so are
   * transmissive surfaces smoother than the threshold. */
  scene->background->set_transparent(film_transparent);
  scene->background->set_transparent_glass(transparent_glass);
  scene->background->set_transparent_roughness_threshold(transparent_roughness);
}

/* Builds the scene from `desc` (GIL held), then renders with the GIL released,
 * calling `callback` with the GIL held every 0.2 s, and `update` with each new
 * partial result. With `viewport`, the session is built as an interactive one
 * and handed to it, started, instead of rendering here; the groom files are
 * then read with the GIL released. */
void render(PyObject *desc,
            PyObject *callback,
            PyObject *update,
            RenderOutput &out,
            ViewportSession *viewport = nullptr)
{
  const int width = int(get_int(desc, "width", 0, 1, 65536));
  const int height = int(get_int(desc, "height", 0, 1, 65536));
  const int samples = int(get_int(desc, "samples", 16, 1, 1 << 24));
  const int threads = int(get_int(desc, "threads", 0, 0, 4096));
  const bool motion_blur = get_bool(desc, "motion_blur", false);
  const vector<PassRequest> passes = get_passes(desc);
  const CryptomatteRequest cryptomatte = get_cryptomatte(desc, passes);
  /* The Vector pass without motion blur, as Blender's Cycles renders it: the
   * scene at the frames before and after (3 steps) gives the motion. */
  const bool motion_pass = !motion_blur &&
                           std::any_of(passes.begin(), passes.end(), [](const PassRequest &p) {
                             return p.type == PASS_MOTION;
                           });
  const int num_steps = motion_blur ? int(get_int(desc, "motion_steps", 3, 3, 129)) :
                        motion_pass ? 3 :
                                      1;
  if (num_steps % 2 == 0) {
    throw InputError{"'motion_steps' must be odd"};
  }
  const float shutter = get_float(desc, "shutter", 0.5f);
  for (const PassRequest &p : passes) {
    if (p.type == PASS_MOTION && motion_blur) {
      /* As in Cycles: motion vectors are not rendered with motion blur. */
      LOG_WARNING << "The " << p.name << " pass is empty with motion blur on, as in Cycles.";
    }
  }

  /* Tiles as Blender's Cycles: 0 renders the whole region at once, else tiles
   * of this size are rendered one after the other and kept in a file in
   * `temp_dir`, read back when the render ends. */
  const int tile_size = int(get_int(desc, "tile_size", 0, 0, 65536));
  const string temp_dir = get_string(desc, "temp_dir", "");
  if (tile_size > 0 && tile_size < 8) {
    throw InputError{"'tile_size' must be 0 (no tiles) or at least 8"};
  }

  /* The rendered region: the whole image, or the render border as x, y,
   * width, height in pixels from the bottom left corner. */
  int region[4] = {0, 0, width, height};
  if (PyObject *b = item(desc, "border"); b != nullptr && b != Py_None) {
    vector<int> border;
    copy_buffer(b, "border", border);
    if (border.size() != 4) {
      throw InputError{"'border' must hold x, y, width, height"};
    }
    if (border[2] < 1 || border[3] < 1) {
      throw InputError{"the render border is empty"};
    }
    if (border[0] < 0 || border[1] < 0 || border[0] > width - border[2] ||
        border[1] > height - border[3])
    {
      throw InputError{"the render border is outside the image"};
    }
    std::copy(border.begin(), border.end(), region);
  }

  SessionParams session_params;
  /* A viewport renders as Blender's Cycles renders its viewport: an
   * interactive session that waits for the next view once its samples are
   * done. After each reset (a view move) its first passes render at a lower
   * resolution, as Cycles' render scheduler chooses from the time a sample
   * takes, down to Performance > Viewport > Pixel Size (`pixel_size`, 1, 2, 4
   * or 8, Blender's `get_preview_pixel_size`). `resolution_divider` False
   * renders every pixel from the first pass. Final renders: every pixel. */
  session_params.background = viewport == nullptr;
  session_params.headless = viewport == nullptr && get_bool(desc, "headless", false);
  session_params.use_resolution_divider = viewport != nullptr &&
                                          get_bool(desc, "resolution_divider", true);
  session_params.pixel_size = viewport != nullptr ? int(get_int(desc, "pixel_size", 1, 1, 8)) : 1;
  session_params.samples = samples;
  session_params.threads = threads;
  if (viewport && tile_size > 0) {
    throw InputError{"a viewport renders without tiles ('tile_size' 0)"};
  }
  session_params.use_auto_tile = tile_size > 0;
  session_params.tile_size = tile_size > 0 ? tile_size : 2048;
  session_params.temp_dir = temp_dir;
  vector<DeviceInfo> devices = Device::available_devices(DEVICE_MASK_CPU);
  if (devices.empty()) {
    out.error = "no CPU device";
    return;
  }
  session_params.device = devices.front();

  SceneParams scene_params;
  scene_params.hair_shape = CURVE_THICK;

  unique_ptr<Session> session = make_unique<Session>(session_params, scene_params);
  CaptureOutputDriver *capture = new CaptureOutputDriver();
  capture->progressive = viewport != nullptr || (update != nullptr && update != Py_None);
  for (const PassRequest &p : passes) {
    capture->extra.push_back({p.name, p.channels, {}});
  }
  for (const auto &[name, type] : cryptomatte.passes) {
    capture->extra.push_back({name, 4, {}});
  }
  session->set_output_driver(unique_ptr<OutputDriver>(capture));
  /* Tiled renders end with every tile in one file, read back once the render
   * has stopped, as Blender's Cycles does. */
  vector<string> full_buffer_files;
  session->full_buffer_written_cb = [&full_buffer_files](string_view filename) {
    full_buffer_files.emplace_back(filename);
  };
  Scene *scene = session->scene.get();

  scene->integrator->set_motion_blur(motion_blur);
  set_integrator(scene, desc);

  /* Shadow catchers, as Blender's Cycles: without a Shadow Catcher pass the
   * shadows they catch go into Combined (approximate); with one, Combined
   * holds the scene without the catchers and the pass the shadows. */
  scene->film->set_use_approximate_shadow_catcher(
      std::none_of(passes.begin(), passes.end(), [](const PassRequest &p) {
        return p.type == PASS_SHADOW_CATCHER;
      }));

  /* Camera. */
  {
    CameraDesc c = parse_camera(required(desc, "camera"), num_steps);
    if (c.matrices.size() == 1 && num_steps > 1) {
      c.matrices.assign(size_t(num_steps), c.matrices[0]);
    }
    apply_camera(scene->camera, c, width, height, motion_blur || motion_pass, shutter);
  }

  /* World. */
  ViewportShading shading;
  {
    PyObject *world = world_of(desc);
    set_world(scene, world);
    /* The world as a light, as Blender's Cycles makes it for any world unless
     * its Sampling Method is None: importance sampled through a map of
     * Map Resolution (Manual) or of a size Cycles chooses (Auto). Cycles turns
     * the sampling off for a world that does not vary, unless a portal needs
     * it. */
    const string sampling = world_sampling(world);
    if (sampling != "NONE") {
      shading.background_light = add_background_light(scene, world, sampling, shading.background_object);
    }
    /* The view layer's Filter > Environment: off, the world neither shows
     * nor lights, as Blender's Cycles. */
    scene->background->set_use_shader(get_bool(desc, "use_sky", true));
  }

  /* Lights, with Blender's units: colour times power, through a white
   * emission of strength 1 (Cycles' default light shader emits nothing). */
  if (PyObject *lights = item(desc, "lights")) {
    Shader *light_shader = add_light_shader(scene);
    shading.light_shader = light_shader;
    if (!PyList_Check(lights)) {
      throw InputError{"'lights' must be a list"};
    }
    shading.has_lights = true;
    for (Py_ssize_t i = 0; i < PyList_Size(lights); i++) {
      PyObject *l = PyList_GetItem(lights, i);
      const string type = get_string(l, "type", "POINT");
      const vector<Transform> m = get_matrices(l, "matrices", num_steps);
      auto [light, object] = add_light(scene, light_shader, l, type, m);
      shading.lights.push_back({type, object->name.string(), light, object});
    }
  }

  std::map<string, Shader *> graph_shaders;
  /* One shader per material slot of a mesh or Curves entry; a material with
   * a node graph is one shader, shared by every object using it. */
  auto slot_shaders = [&](PyObject *d, const string &name) {
    array<Node *> shaders;
    if (PyObject *mats = item(d, "materials")) {
      if (!PyList_Check(mats)) {
        throw InputError{"'materials' must be a list"};
      }
      for (Py_ssize_t k = 0; k < PyList_Size(mats); k++) {
        PyObject *mat = PyList_GetItem(mats, k);
        const string mat_name = get_string(mat, "name", name);
        PyObject *g = item(mat, "graph");
        const bool has_graph = g != nullptr && g != Py_None;
        if (has_graph) {
          /* One shader per material, shared by every mesh using it. */
          Shader *&shared = graph_shaders[mat_name];
          if (shared == nullptr) {
            shared = scene->create_node<Shader>();
            shared->name = ustring(mat_name);
            set_material(scene, shared, mat, g, mat, make_float3(0.8f), 0.5f, false, "pass_index",
                         "material " + mat_name);
            shading.materials[mat_name].push_back(shared);
          }
          shaders.push_back_slow(shared);
          continue;
        }
        Shader *flat = scene->create_node<Shader>();
        flat->name = ustring(mat_name);
        set_material(scene, flat, mat, nullptr, mat, make_float3(0.8f), 0.5f, false, "pass_index",
                     "material " + mat_name);
        shading.materials[mat_name].push_back(flat);
        shaders.push_back_slow(flat);
      }
    }
    if (shaders.empty()) {
      shaders.push_back_slow(scene->default_surface);
    }
    return shaders;
  };

  /* Meshes. An entry with "mesh_ref" (the index of an earlier entry) places
   * that entry's mesh again with its own object: instances of one object share
   * one Mesh, which Cycles builds once and instances, and the fur bound to it
   * can be shared too. */
  vector<Object *> mesh_objects;
  vector<Mesh *> mesh_nodes;
  if (PyObject *meshes = item(desc, "meshes")) {
    if (!PyList_Check(meshes)) {
      throw InputError{"'meshes' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(meshes); i++) {
      PyObject *d = PyList_GetItem(meshes, i);
      const string name = get_string(d, "name", string_printf("mesh%d", int(i)));
      const vector<Transform> m = get_matrices(d, "matrices", num_steps);
      Mesh *mesh = nullptr;
      if (PyObject *ref = item(d, "mesh_ref"); ref != nullptr && ref != Py_None) {
        if (i == 0) {
          throw InputError{"mesh " + name + ": 'mesh_ref' needs an earlier mesh"};
        }
        mesh = mesh_nodes[size_t(get_int(d, "mesh_ref", 0, 0, long(i) - 1))];
      }
      else {
        vector<float> verts;
        vector<int> tris, tri_material;
        get_buffer(d, "verts", verts, 3);
        get_buffer(d, "tris", tris, 3);
        const size_t nverts = verts.size() / 3, ntris = tris.size() / 3;
        if (nverts > size_t(INT_MAX) || ntris > size_t(INT_MAX)) {
          throw InputError{"mesh " + name + " is too large"};
        }
        for (const int t : tris) {
          if (t < 0 || size_t(t) >= nverts) {
            throw InputError{"mesh " + name + " has a triangle index outside its vertices"};
          }
        }
        if (item(d, "tri_material")) {
          get_buffer(d, "tri_material", tri_material, 1);
          if (tri_material.size() != ntris) {
            throw InputError{"mesh " + name + ": 'tri_material' needs one value per triangle"};
          }
        }
        vector<int> tri_smooth;
        if (item(d, "tri_smooth")) {
          get_buffer(d, "tri_smooth", tri_smooth, 1);
          if (tri_smooth.size() != ntris) {
            throw InputError{"mesh " + name + ": 'tri_smooth' needs one value per triangle"};
          }
        }
        vector<vector<float>> motion_verts;
        if (num_steps > 1) {
          get_buffer_list(d, "motion_verts", motion_verts);
          if (!motion_verts.empty()) {
            if (motion_verts.size() != size_t(num_steps)) {
              throw InputError{string_printf("mesh %s has %zu motion steps, the render %d",
                                             name.c_str(),
                                             motion_verts.size(),
                                             num_steps)};
            }
            for (const vector<float> &v : motion_verts) {
              if (v.size() != verts.size()) {
                throw InputError{"mesh " + name + " changes its vertex count during the shutter"};
              }
            }
          }
        }
        /* One shader per material slot. */
        array<Node *> shaders = slot_shaders(d, name);

        mesh = scene->create_node<Mesh>();
        mesh->name = ustring(name);
        /* Cycles' socket setters take the array they are given and leave it
         * empty: the number of slots is kept first. Before 20/12/2026 every
         * triangle of a mesh of several material slots took the first. */
        const size_t num_shaders = shaders.size();
        mesh->set_used_shaders(shaders);
        mesh->resize_mesh(int(nverts), int(ntris));
        packed_float3 *P = mesh->get_position_for_write();
        for (size_t v = 0; v < nverts; v++) {
          P[v] = make_float3(verts[v * 3 + 0], verts[v * 3 + 1], verts[v * 3 + 2]);
        }
        std::copy(tris.begin(), tris.end(), mesh->get_triangles().data());
        for (size_t t = 0; t < ntris; t++) {
          mesh->get_smooth()[t] = tri_smooth.empty() ? true : tri_smooth[t] != 0;
          /* A material index past the slots takes the last, as Blender's
           * Cycles clamps it. */
          const int s = tri_material.empty() ? 0 : tri_material[t];
          mesh->get_shader()[t] = clamp(s, 0, int(num_shaders) - 1);
        }
        mesh->tag_triangles_modified();
        mesh->tag_smooth_modified();
        mesh->tag_shader_modified();
        mesh->tag_position_modified();
        if (PyObject *attrs = item(d, "attributes"); attrs != nullptr && attrs != Py_None) {
          add_shading_attributes(mesh, attrs, name, nverts, ntris);
        }
        if (!motion_verts.empty()) {
          mesh->set_use_motion_blur(true);
          mesh->set_motion_steps(num_steps);
          Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
          attr_P->add_motion(mesh);
          for (int step = 0; step < num_steps; step++) {
            const int attr_step = time_to_attr_step(step, num_steps);
            if (attr_step == 0) {
              continue; /* The centre step is `verts`. */
            }
            packed_float3 *dst = attr_P->data_for_write<packed_float3>(attr_step);
            const vector<float> &src = motion_verts[size_t(step)];
            for (size_t v = 0; v < nverts; v++) {
              dst[v] = make_float3(src[v * 3 + 0], src[v * 3 + 1], src[v * 3 + 2]);
            }
          }
        }
      }
      mesh_nodes.push_back(mesh);

      Object *object = scene->create_node<Object>();
      object->set_geometry(mesh);
      apply_object_settings(object, read_object_settings(d, name));
      object->set_tfm(m[m.size() / 2]);
      if (num_steps > 1 && m.size() > 1) {
        array<Transform> motion;
        motion.resize(m.size());
        for (size_t k = 0; k < m.size(); k++) {
          motion[k] = m[k];
        }
        object->set_motion(motion);
      }
      mesh_objects.push_back(object);
      if (!shading.objects.emplace(name, object).second && shading.duplicate_name.empty()) {
        shading.duplicate_name = name;
      }
    }
  }

  /* Curves objects (Blender's hair curves: ALab's whiskers) as Cycles hair.
   * An entry with "curves_ref" (the index of an earlier entry) places that
   * entry's Hair again with its own object, as meshes are shared. */
  vector<Hair *> curves_nodes;
  if (PyObject *curves = item(desc, "curves"); curves != nullptr && curves != Py_None) {
    if (!PyList_Check(curves)) {
      throw InputError{"'curves' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(curves); i++) {
      PyObject *d = PyList_GetItem(curves, i);
      const string name = get_string(d, "name", string_printf("curves%d", int(i)));
      const vector<Transform> m = get_matrices(d, "matrices", num_steps);
      Hair *hair = nullptr;
      if (PyObject *ref = item(d, "curves_ref"); ref != nullptr && ref != Py_None) {
        if (i == 0) {
          throw InputError{"curves " + name + ": 'curves_ref' needs earlier curves"};
        }
        hair = curves_nodes[size_t(get_int(d, "curves_ref", 0, 0, long(i) - 1))];
      }
      else {
        hair = make_curves(scene, d, name, slot_shaders(d, name), num_steps);
      }
      curves_nodes.push_back(hair);

      Object *object = scene->create_node<Object>();
      object->set_geometry(hair);
      apply_object_settings(object, read_object_settings(d, name));
      object->set_tfm(m[m.size() / 2]);
      if (num_steps > 1 && m.size() > 1) {
        array<Transform> motion;
        motion.resize(m.size());
        for (size_t k = 0; k < m.size(); k++) {
          motion[k] = m[k];
        }
        object->set_motion(motion);
      }
      if (!shading.objects.emplace(name, object).second && shading.duplicate_name.empty()) {
        shading.duplicate_name = name;
      }
    }
  }

  /* Fur. Instances of one Fur object (a furred character as a collection
   * instance) share a groom file and a skin: the file is read and bound once,
   * kept while instances still to come share it ("groom_key", "groom_shares"),
   * and copied into each. */
  struct SharedGroom {
    long key = -1;
    long remaining = 0;
    vector<float3> rest;
    vector<int> tris;
    FurGroom groom;
  };
  vector<SharedGroom> shared_grooms;
  vector<FurResult> furs;
  if (PyObject *fur_list = item(desc, "furs")) {
    if (!PyList_Check(fur_list)) {
      throw InputError{"'furs' must be a list"};
    }
    for (Py_ssize_t i = 0; i < PyList_Size(fur_list); i++) {
      PyObject *d = PyList_GetItem(fur_list, i);
      const string name = get_string(d, "name", string_printf("fur%d", int(i)));
      const string filepath = get_string(d, "filepath", "");
      const long skin = get_int(d, "skin", -1, -1, long(mesh_objects.size()) - 1);
      const int strand_step = int(get_int(d, "strand_step", 1, 1, 1 << 20));
      FurProcedural *fur = scene->create_node<FurProcedural>();
      fur->name = ustring(name);
      fur->set_strands_per_chunk(int(get_int(d, "chunk", 500000, 1000, INT_MAX)));
      fur->set_radius_scale(get_float(d, "radius_scale", 1.0f));
      if (item(d, "pass_index")) {
        fur->set_pass_id(int(get_int(d, "pass_index", 0, 0, INT_MAX)));
      }
      fur->set_lightgroup(ustring(get_string(d, "lightgroup", "")));
      /* The Fur object's own visibility, holdout and shadow catcher; without
       * them the fur takes its skin's. */
      if (item(d, "visibility")) {
        fur->set_visibility(int(get_visibility(d, "visibility")));
      }
      if (item(d, "holdout")) {
        fur->set_holdout(get_bool(d, "holdout", false) ? 1 : 0);
      }
      if (item(d, "shadow_catcher")) {
        fur->set_shadow_catcher(get_bool(d, "shadow_catcher", false) ? 1 : 0);
      }
      /* The Fur object's AO Distance (0 uses the world's) and shadow
       * caustics; without them the fur takes its skin's. */
      if (item(d, "ao_distance")) {
        fur->set_ao_distance(get_float_in(d, "ao_distance", 0.0f, 0.0f, FLT_MAX));
      }
      if (item(d, "is_caustics_caster")) {
        fur->set_caustics_caster(get_bool(d, "is_caustics_caster", false) ? 1 : 0);
      }
      if (item(d, "is_caustics_receiver")) {
        fur->set_caustics_receiver(get_bool(d, "is_caustics_receiver", false) ? 1 : 0);
      }
      /* The Fur object's own Object Info Color and object attributes, when
       * they differ from its skin's; without them the fur takes its skin's at
       * each placement (Alpha and Random always). */
      if (item(d, "object_color")) {
        fur->set_color(get_float3(d, "object_color", make_float3(-1.0f, -1.0f, -1.0f)));
      }
      if (item(d, "object_attributes")) {
        fur->set_attributes(get_object_attributes(d, "object_attributes"));
      }
      fur->set_filepath(ustring(filepath));
      Object *skin_object = skin >= 0 ? mesh_objects[size_t(skin)] : nullptr;
      fur->set_skin_object(skin_object);
      /* Further skins placing the same skin mesh (instances of a furred
       * character): FurProcedural makes the fur once and places it on each. */
      if (PyObject *inst = item(d, "instances"); inst != nullptr && inst != Py_None) {
        if (!PyList_Check(inst)) {
          throw InputError{"fur " + name + ": 'instances' must be a list"};
        }
        if (skin_object == nullptr && PyList_Size(inst) > 0) {
          throw InputError{"fur " + name + ": 'instances' needs a skin"};
        }
        array<Node *> objects;
        for (Py_ssize_t k = 0; k < PyList_Size(inst); k++) {
          const long index = PyLong_AsLong(PyList_GetItem(inst, k));
          if (index == -1 && PyErr_Occurred()) {
            PyErr_Clear();
            throw InputError{"fur " + name + ": 'instances' must hold mesh indices"};
          }
          if (index < 0 || size_t(index) >= mesh_objects.size()) {
            throw InputError{string_printf(
                "fur %s: instance %ld is not a mesh index", name.c_str(), index)};
          }
          Object *object = mesh_objects[size_t(index)];
          if (object->get_geometry() != skin_object->get_geometry()) {
            throw InputError{string_printf("fur %s: instance %ld does not share its skin's mesh",
                                           name.c_str(),
                                           index)};
          }
          objects.push_back_slow(object);
        }
        fur->set_instance_objects(objects);
        /* The Fur object's own visibility, holdout and shadow catcher at each
         * further placement, in the same order as "instances": a dict as the
         * fur's own keys, or None where the fur takes that skin's. Instances
         * whose instancers' Visibility differs share one fur this way. */
        if (PyObject *masks = item(d, "instance_masks"); masks != nullptr && masks != Py_None) {
          if (!PyList_Check(masks) || PyList_Size(masks) != PyList_Size(inst)) {
            throw InputError{"fur " + name +
                             ": 'instance_masks' must be a list as long as 'instances'"};
          }
          array<int> visibility, holdout, shadow_catcher;
          for (Py_ssize_t k = 0; k < PyList_Size(masks); k++) {
            PyObject *m = PyList_GetItem(masks, k);
            int v = -1, h = -1, s = -1;
            if (m != Py_None) {
              if (!PyDict_Check(m)) {
                throw InputError{"fur " + name +
                                 ": 'instance_masks' must hold dicts or None"};
              }
              if (item(m, "visibility")) {
                v = int(get_visibility(m, "visibility"));
              }
              if (item(m, "holdout")) {
                h = get_bool(m, "holdout", false) ? 1 : 0;
              }
              if (item(m, "shadow_catcher")) {
                s = get_bool(m, "shadow_catcher", false) ? 1 : 0;
              }
            }
            visibility.push_back_slow(v);
            holdout.push_back_slow(h);
            shadow_catcher.push_back_slow(s);
          }
          fur->set_instance_visibility(visibility);
          fur->set_instance_holdout(holdout);
          fur->set_instance_shadow_catcher(shadow_catcher);
        }
        /* The Fur object's own Object Info Color and object attributes at each
         * further placement, in the same order as "instances": a dict with
         * "object_color" and "object_attributes" as the fur's own keys, either
         * left out where the fur takes that skin's, or None where it takes
         * both. Instances whose Fur object's own differ from their skin's at
         * some placements only share one fur this way. */
        if (PyObject *infos = item(d, "instance_infos"); infos != nullptr && infos != Py_None) {
          if (!PyList_Check(infos) || PyList_Size(infos) != PyList_Size(inst)) {
            throw InputError{"fur " + name +
                             ": 'instance_infos' must be a list as long as 'instances'"};
          }
          array<packed_float3> colors;
          vector<vector<ParamValue>> attributes;
          for (Py_ssize_t k = 0; k < PyList_Size(infos); k++) {
            PyObject *m = PyList_GetItem(infos, k);
            float3 c = make_float3(-1.0f, -1.0f, -1.0f);
            vector<ParamValue> a;
            if (m != Py_None) {
              if (!PyDict_Check(m)) {
                throw InputError{"fur " + name + ": 'instance_infos' must hold dicts or None"};
              }
              if (item(m, "object_color")) {
                c = get_float3(m, "object_color", c);
              }
              a = get_object_attributes(m, "object_attributes");
            }
            colors.push_back_slow(packed_float3(c));
            attributes.push_back(std::move(a));
          }
          fur->set_instance_colors(colors);
          fur->set_instance_attributes(attributes);
        }
      }
      else if (PyObject *masks = item(d, "instance_masks"); masks != nullptr && masks != Py_None) {
        throw InputError{"fur " + name + ": 'instance_masks' needs 'instances'"};
      }
      else if (PyObject *infos = item(d, "instance_infos"); infos != nullptr && infos != Py_None) {
        throw InputError{"fur " + name + ": 'instance_infos' needs 'instances'"};
      }

      /* Test grooms written by alab_export.py are bound to the skin here, with
       * the test-only closest-point binding. Other files go through the groom
       * loader FurProcedural has registered (the USD one, once its schema is
       * settled). Without a skin there is nothing to bind to: FurProcedural
       * warns and renders without fur. */
      bool has_strand_color = false;
      if (skin_object && string_endswith(string_to_lower(filepath), ".balb")) {
        const Mesh *skin_mesh = static_cast<const Mesh *>(skin_object->get_geometry());
        vector<float3> rest;
        if (item(d, "skin_rest")) {
          vector<float> r;
          get_buffer(d, "skin_rest", r, 3);
          for (size_t k = 0; k + 2 < r.size(); k += 3) {
            rest.push_back(make_float3(r[k], r[k + 1], r[k + 2]));
          }
        }
        else {
          const packed_float3 *P = skin_mesh->get_position();
          rest.assign(P, P + skin_mesh->num_verts());
        }
        if (rest.size() != skin_mesh->num_verts()) {
          out.error = string_printf("Fur %s: 'skin_rest' has %zu vertices, the skin %zu",
                                    name.c_str(),
                                    rest.size(),
                                    skin_mesh->num_verts());
          return;
        }
        const array<int> &t = skin_mesh->get_triangles();
        vector<int> tris(t.begin(), t.end());
        const long groom_key = item(d, "groom_key") ? get_int(d, "groom_key", -1, -1, LONG_MAX) : -1;
        const long groom_shares = item(d, "groom_shares") ? get_int(d, "groom_shares", 1, 1, LONG_MAX) : 1;
        auto same_rest = [](const vector<float3> &a, const vector<float3> &b) {
          if (a.size() != b.size()) {
            return false;
          }
          for (size_t k = 0; k < a.size(); k++) {
            if (a[k].x != b[k].x || a[k].y != b[k].y || a[k].z != b[k].z) {
              return false;
            }
          }
          return true;
        };
        SharedGroom *shared = nullptr;
        for (SharedGroom &g : shared_grooms) {
          if (groom_key >= 0 && g.key == groom_key && g.remaining > 0 && g.tris == tris &&
              same_rest(g.rest, rest))
          {
            shared = &g;
          }
        }
        FurGroom groom;
        if (shared != nullptr) {
          /* The last instance takes the kept groom, so no copy outlives the
           * scene's own. */
          if (--shared->remaining == 0) {
            groom = std::move(shared->groom);
            shared->groom = FurGroom();
            shared->rest.clear();
            shared->tris.clear();
          }
          else {
            groom = shared->groom;
          }
        }
        else {
          ExportFile e;
          string error;
          bool read = false;
          {
            /* A viewport is built in a thread of its own: the UI's Python
             * runs while the groom is read and bound. */
            GilRelease gil(viewport != nullptr);
            read = read_file(filepath, e, error) &&
                   groom_for_skin(e, rest, tris, strand_step, groom, error);
          }
          if (!read) {
            out.error = "Fur " + name + ": " + error;
            return;
          }
          if (groom_key >= 0 && groom_shares > 1) {
            SharedGroom g;
            g.key = groom_key;
            g.remaining = groom_shares - 1;
            g.rest = rest;
            g.tris = std::move(tris);
            g.groom = groom;
            shared_grooms.push_back(std::move(g));
          }
        }
        has_strand_color = !groom.strand_color.empty();
        fur->set_groom(std::move(groom));
      }
      {
        /* The fur's material: its node tree reads the groom's strand_color
         * through an Attribute node, as any curve attribute; without one, the
         * Fur object's colour times strand_color. Named after the material,
         * as Cryptomatte Material lists it. */
        PyObject *g = item(d, "graph");
        const bool has_graph = g != nullptr && g != Py_None;
        Shader *shader = scene->create_node<Shader>();
        shader->name = ustring(has_graph ? get_string(d, "material_name", name) : name);
        set_material(scene,
                     shader,
                     d,
                     g,
                     item(d, "material_settings"),
                     one_float3(),
                     1.0f,
                     has_strand_color,
                     "material_pass_index",
                     "fur " + name + "'s material");
        fur->set_shader(shader);
        shading.furs[name] = {shader, has_strand_color};
      }
      shading.fur_nodes.push_back(fur);
      FurResult r;
      r.node = fur;
      r.name = name;
      furs.push_back(r);
    }
  }
  /* A kept groom no later instance took (its skin differed) is not kept
   * through the render. */
  shared_grooms.clear();
  shared_grooms.shrink_to_fit();

  Pass *pass = scene->create_node<Pass>();
  pass->set_name(ustring("combined"));
  pass->set_type(PASS_COMBINED);
  for (const PassRequest &p : passes) {
    Pass *extra = scene->create_node<Pass>();
    extra->set_name(ustring(p.name));
    extra->set_type(p.type);
    extra->set_lightgroup(ustring(p.lightgroup));
  }
  /* Cryptomatte: two ID and weight pairs per RGBA pass, as Blender's Cycles. */
  scene->film->set_cryptomatte_passes(cryptomatte.types);
  scene->film->set_cryptomatte_depth(cryptomatte.layers);
  for (const auto &[name, type] : cryptomatte.passes) {
    Pass *crypto = scene->create_node<Pass>();
    crypto->set_name(ustring(name));
    crypto->set_type(PASS_CRYPTOMATTE);
  }

  BufferParams buffer_params;
  buffer_params.full_x = region[0];
  buffer_params.full_y = region[1];
  buffer_params.width = region[2];
  buffer_params.height = region[3];
  buffer_params.full_width = width;
  buffer_params.full_height = height;
  /* The window is the whole region (no overscan). Tiled renders keep it in
   * their file and the read back image takes its size from it. */
  buffer_params.window_x = 0;
  buffer_params.window_y = 0;
  buffer_params.window_width = region[2];
  buffer_params.window_height = region[3];

  if (viewport) {
    session->full_buffer_written_cb = nullptr;
    viewport->capture = capture;
    viewport->session_params = session_params;
    viewport->buffer_params = buffer_params;
    viewport->width = width;
    viewport->height = height;
    viewport->samples = samples;
    viewport->shading = std::move(shading);
    viewport->session = std::move(session);
    viewport->session->reset(session_params, buffer_params);
    viewport->session->start();
    return;
  }

  /* Render with the GIL released; poll progress and cancel with it held. */
  const double t0 = time_dt();
  MemoryGovernor::instance().reset_spilled_peak();
  std::atomic<bool> done(false);
  string thread_error;
  PyThreadState *ts = PyEval_SaveThread();
  std::thread worker([&]() {
    try {
      session->reset(session_params, buffer_params);
      session->start();
      session->wait();
      for (const string &filename : full_buffer_files) {
        if (session->progress.get_error_message().empty()) {
          session->process_full_buffer_from_disk(filename);
        }
        path_remove(filename);
      }
      full_buffer_files.clear();
    }
    catch (const std::bad_alloc &) {
      thread_error = "out of memory";
      session->progress.set_cancel("out of memory");
    }
    catch (const std::exception &ex) {
      thread_error = ex.what();
      session->progress.set_cancel(ex.what());
    }
    for (const string &filename : full_buffer_files) {
      path_remove(filename);
    }
    done = true;
  });
  bool callback_failed = false, update_failed = false;
  uint64_t update_seq = 0;
  vector<float> update_pixels;
  while (!done) {
    time_sleep(0.2);
    if (done) {
      continue;
    }
    /* Progressive display: hand the latest partial result to `update`. */
    int4 rect;
    if (capture->progressive && !update_failed && !session->progress.get_cancel() &&
        capture->take_update(update_seq, rect, update_pixels) &&
        update_pixels.size() == size_t(rect.z) * size_t(rect.w) * 4)
    {
      PyEval_RestoreThread(ts);
      PyObject *bytes = PyBytes_FromStringAndSize(
          reinterpret_cast<const char *>(update_pixels.data()),
          Py_ssize_t(update_pixels.size() * sizeof(float)));
      PyObject *r = bytes ? PyObject_CallFunction(update, "iiiiO", rect.x, rect.y, rect.z, rect.w, bytes) :
                            nullptr;
      Py_XDECREF(bytes);
      if (r == nullptr) {
        /* A failing display update is reported once; the render goes on. */
        PyErr_Print();
        update_failed = true;
      }
      Py_XDECREF(r);
      ts = PyEval_SaveThread();
    }
    if (callback == nullptr || callback == Py_None || callback_failed) {
      continue;
    }
    string status, substatus;
    session->progress.get_status(status, substatus);
    const double progress = session->progress.get_progress();
    PyEval_RestoreThread(ts);
    PyObject *r = PyObject_CallFunction(
        callback, "ds", progress, (status + (substatus.empty() ? "" : " | " + substatus)).c_str());
    bool cancel = false;
    if (r == nullptr) {
      /* An exception in the callback cancels the render; it is reported. */
      PyErr_Print();
      callback_failed = true;
      cancel = true;
    }
    else {
      cancel = PyObject_IsTrue(r) == 1;
      Py_DECREF(r);
    }
    ts = PyEval_SaveThread();
    if (cancel && !session->progress.get_cancel()) {
      session->progress.set_cancel("Cancelled");
    }
  }
  worker.join();
  out.time = time_dt() - t0;
  out.cancelled = session->progress.get_cancel();
  out.error = session->progress.get_error_message();
  if (out.error.empty()) {
    out.error = thread_error;
  }
  for (const FurResult &f : furs) {
    /* Strands of every placement of the fur, as when each instance had its
     * own fur. */
    const size_t places = std::max<size_t>(f.node->num_placements_rendered(), 1);
    out.fur_counts.push_back({f.node->num_strands_rendered() * places,
                              f.node->num_strands_dropped() * places,
                              f.node->num_strands_linear() * places,
                              f.node->num_strands_lod() * places,
                              f.node->num_placements_rendered()});
  }
  /* A cancelled render keeps what it rendered, as in Blender's Cycles. Free the
   * scene before taking the GIL back: it can be large. */
  if (out.error.empty() && capture->written) {
    out.pixels = std::move(capture->pixels);
    out.width = capture->width;
    out.height = capture->height;
    for (CaptureOutputDriver::Extra &e : capture->extra) {
      out.passes.emplace_back(e.name, e.channels, std::move(e.pixels));
    }
  }
  double total_time = 0.0;
  session->progress.get_time(total_time, out.render_time);
  out.samples = samples;
  out.memory_peak = session->stats.mem_peak;
  out.spilled_peak = MemoryGovernor::instance().spilled_peak();
  out.rss_rendered = MemoryGovernor::instance().snapshot(true).process_rss;
  out.degradation = session->scene->degradation();
  /* The manifests list every object, asset and shader of the scene, fur
   * chunks under their fur's name, as Blender's Cycles writes them. */
  if (out.error.empty() && capture->written) {
    for (const string &kind : cryptomatte.kinds) {
      Scene *s = session->scene.get();
      const string manifest = kind == "object" ? s->object_manager->get_cryptomatte_objects(s) :
                              kind == "asset"  ? s->object_manager->get_cryptomatte_assets(s) :
                                                 s->shader_manager->get_cryptomatte_materials(s);
      out.cryptomatte_manifests.emplace_back(kind, manifest);
    }
  }
  session.reset();
  PyEval_RestoreThread(ts);
}

PyObject *py_render(PyObject * /*self*/, PyObject *args)
{
  PyObject *desc = nullptr, *callback = Py_None, *update = Py_None;
  if (!PyArg_ParseTuple(args, "O!|OO", &PyDict_Type, &desc, &callback, &update)) {
    return nullptr;
  }
  if ((callback != Py_None && !PyCallable_Check(callback)) ||
      (update != Py_None && !PyCallable_Check(update)))
  {
    PyErr_SetString(PyExc_TypeError, "the callbacks must be callable or None");
    return nullptr;
  }
  {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    g_log_lines.clear();
    g_log_capture = true;
  }
  RenderOutput out;
  bool input_error = false;
  string message;
  try {
    render(desc, callback, update, out);
  }
  catch (const InputError &e) {
    input_error = true;
    message = e.message;
  }
  catch (const std::bad_alloc &) {
    out.error = "out of memory while building the scene";
  }
  catch (const std::exception &e) {
    out.error = e.what();
  }
  vector<string> log_lines;
  {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    g_log_capture = false;
    log_lines.swap(g_log_lines);
  }
  if (input_error) {
    PyErr_SetString(PyExc_ValueError, message.c_str());
    return nullptr;
  }

  PyObject *result = PyDict_New();
  PyObject *pixels = PyBytes_FromStringAndSize(reinterpret_cast<const char *>(out.pixels.data()),
                                               Py_ssize_t(out.pixels.size() * sizeof(float)));
  if (pixels == nullptr) {
    Py_DECREF(result);
    return nullptr;
  }
  PyDict_SetItemString(result, "pixels", pixels);
  Py_DECREF(pixels);
  auto set = [&](const char *key, PyObject *v) {
    PyDict_SetItemString(result, key, v);
    Py_DECREF(v);
  };
  set("width", PyLong_FromLong(out.width));
  set("height", PyLong_FromLong(out.height));
  set("error", PyUnicode_DecodeUTF8(out.error.data(), Py_ssize_t(out.error.size()), "replace"));
  set("cancelled", PyBool_FromLong(out.cancelled ? 1 : 0));
  set("time", PyFloat_FromDouble(out.time));
  set("render_time", PyFloat_FromDouble(out.render_time));
  set("samples", PyLong_FromLong(out.samples));
  set("memory_peak", PyLong_FromSize_t(out.memory_peak));
  set("spilled_peak", PyLong_FromSize_t(out.spilled_peak));
  set("rss_rendered", PyLong_FromSize_t(out.rss_rendered));
  {
    const char *allocator = memory_heap_allocator_name(memory_heap_allocator());
    set("heap_allocator", PyUnicode_FromString(allocator));
  }
  set("degradation",
      PyUnicode_DecodeUTF8(
          out.degradation.data(), Py_ssize_t(out.degradation.size()), "replace"));
  set("memory_budget", PyLong_FromSize_t(MemoryGovernor::instance().budget()));
  PyObject *pass_dict = PyDict_New();
  for (const auto &[name, channels, data] : out.passes) {
    PyObject *t = Py_BuildValue("(iy#)",
                                channels,
                                reinterpret_cast<const char *>(data.data()),
                                Py_ssize_t(data.size() * sizeof(float)));
    if (t == nullptr) {
      Py_DECREF(pass_dict);
      Py_DECREF(result);
      return nullptr;
    }
    PyDict_SetItemString(pass_dict, name.c_str(), t);
    Py_DECREF(t);
  }
  set("passes", pass_dict);
  PyObject *manifests = PyDict_New();
  for (const auto &[kind, manifest] : out.cryptomatte_manifests) {
    PyObject *m = PyUnicode_DecodeUTF8(manifest.data(), Py_ssize_t(manifest.size()), "replace");
    if (m == nullptr) {
      PyErr_Clear();
      continue;
    }
    PyDict_SetItemString(manifests, kind.c_str(), m);
    Py_DECREF(m);
  }
  set("cryptomatte", manifests);
  PyObject *log = PyList_New(0);
  for (const string &s : log_lines) {
    PyObject *line = PyUnicode_DecodeUTF8(s.data(), Py_ssize_t(s.size()), "replace");
    PyList_Append(log, line);
    Py_DECREF(line);
  }
  set("log", log);
  PyObject *fur = PyList_New(0);
  for (const auto &c : out.fur_counts) {
    PyObject *t = Py_BuildValue("{s:n,s:n,s:n,s:n,s:n}",
                                "rendered",
                                Py_ssize_t(c.rendered),
                                "dropped",
                                Py_ssize_t(c.dropped),
                                "linear",
                                Py_ssize_t(c.linear),
                                "lod",
                                Py_ssize_t(c.lod),
                                "placements",
                                Py_ssize_t(c.placements));
    PyList_Append(fur, t);
    Py_DECREF(t);
  }
  set("fur", fur);
  const string memory = MemoryGovernor::instance().describe();
  set("memory", PyUnicode_DecodeUTF8(memory.data(), Py_ssize_t(memory.size()), "replace"));
  return result;
}

/* Header of a test groom file (alab_export.py), without its data. */
PyObject *py_groom_info(PyObject * /*self*/, PyObject *args)
{
  const char *path = nullptr;
  if (!PyArg_ParseTuple(args, "s", &path)) {
    return nullptr;
  }
  ExportFile e;
  string error;
  bool ok = false;
  Py_BEGIN_ALLOW_THREADS;
  try {
    ok = read_file(path, e, error, true);
  }
  catch (const std::bad_alloc &) {
    error = "out of memory";
  }
  Py_END_ALLOW_THREADS;
  if (!ok) {
    PyErr_SetString(PyExc_ValueError, error.c_str());
    return nullptr;
  }
  uint32_t skin_verts = 0;
  for (const ExportMesh &m : e.meshes) {
    if (m.flags & 1) {
      skin_verts = m.num_verts;
    }
  }
  return Py_BuildValue("{s:I,s:I,s:n,s:K,s:I}",
                       "frame",
                       e.frame,
                       "bind_frame",
                       e.bind_frame,
                       "strands",
                       Py_ssize_t(e.strand_points.size()),
                       "points",
                       (unsigned long long)e.num_points,
                       "skin_verts",
                       skin_verts);
}

PyObject *py_memory(PyObject * /*self*/, PyObject * /*args*/)
{
  const string memory = MemoryGovernor::instance().describe();
  return PyUnicode_DecodeUTF8(memory.data(), Py_ssize_t(memory.size()), "replace");
}

/* check_graph(graph) -> list of warnings: builds a shader graph from a node
 * tree description without rendering, for tests and for the addon to check
 * a material. */
PyObject *py_check_graph(PyObject * /*self*/, PyObject *args)
{
  PyObject *g = nullptr;
  if (!PyArg_ParseTuple(args, "O!", &PyDict_Type, &g)) {
    return nullptr;
  }
  vector<string> warnings;
  try {
    ShaderGraph graph;
    string displacement;
    build_graph(g, &graph, warnings, displacement);
  }
  catch (const InputError &e) {
    PyErr_SetString(PyExc_ValueError, e.message.c_str());
    return nullptr;
  }
  catch (const std::exception &e) {
    PyErr_SetString(PyExc_RuntimeError, e.what());
    return nullptr;
  }
  PyObject *r = PyList_New(0);
  for (const string &w : warnings) {
    PyObject *line = PyUnicode_DecodeUTF8(w.data(), Py_ssize_t(w.size()), "replace");
    PyList_Append(r, line);
    Py_DECREF(line);
  }
  return r;
}

/* Rendered viewport. viewport_start builds an interactive session in the
 * calling thread (the addon calls it from a thread of its own); the others are
 * called from Blender's UI thread and never wait for a busy session. */
constexpr const char *VIEWPORT_CAPSULE = "bicycles.viewport";

void viewport_stop(ViewportSession *vp)
{
  const std::lock_guard<std::mutex> lock(vp->mutex);
  if (vp->stopped) {
    return;
  }
  vp->stopped = true;
  vp->capture = nullptr;
  if (vp->session) {
    vp->session->cancel(true);
    /* Ends the session's thread and frees the scene and its device memory. */
    vp->session.reset();
  }
}

void viewport_capsule_free(PyObject *capsule)
{
  ViewportSession *vp = static_cast<ViewportSession *>(PyCapsule_GetPointer(capsule, VIEWPORT_CAPSULE));
  if (vp == nullptr) {
    PyErr_Clear();
    return;
  }
  {
    GilRelease gil(!Py_IsFinalizing());
    viewport_stop(vp);
  }
  delete vp;
}

ViewportSession *viewport_from(PyObject *capsule)
{
  if (!PyCapsule_IsValid(capsule, VIEWPORT_CAPSULE)) {
    PyErr_SetString(PyExc_TypeError, "not a viewport session");
    return nullptr;
  }
  return static_cast<ViewportSession *>(PyCapsule_GetPointer(capsule, VIEWPORT_CAPSULE));
}

PyObject *py_viewport_start(PyObject * /*self*/, PyObject *args)
{
  PyObject *desc = nullptr;
  if (!PyArg_ParseTuple(args, "O!", &PyDict_Type, &desc)) {
    return nullptr;
  }
  unique_ptr<ViewportSession> vp = make_unique<ViewportSession>();
  {
    std::lock_guard<std::mutex> lock(g_log_mutex);
    vp->log_seen = g_recent_log_seq;
  }
  RenderOutput out;
  try {
    render(desc, Py_None, Py_None, out, vp.get());
  }
  catch (const InputError &e) {
    PyErr_SetString(PyExc_ValueError, e.message.c_str());
    return nullptr;
  }
  catch (const std::bad_alloc &) {
    out.error = "out of memory while building the scene";
  }
  catch (const std::exception &e) {
    out.error = e.what();
  }
  if (!out.error.empty() || !vp->session) {
    {
      GilRelease gil(true);
      viewport_stop(vp.get());
    }
    PyErr_SetString(PyExc_RuntimeError,
                    out.error.empty() ? "the viewport session could not start" : out.error.c_str());
    return nullptr;
  }
  PyObject *capsule = PyCapsule_New(vp.get(), VIEWPORT_CAPSULE, viewport_capsule_free);
  if (capsule == nullptr) {
    GilRelease gil(true);
    viewport_stop(vp.get());
    return nullptr;
  }
  vp.release();
  return capsule;
}

PyObject *py_viewport_view(PyObject * /*self*/, PyObject *args)
{
  PyObject *capsule = nullptr, *cam = nullptr;
  int width = 0, height = 0;
  if (!PyArg_ParseTuple(args, "OO!ii", &capsule, &PyDict_Type, &cam, &width, &height)) {
    return nullptr;
  }
  ViewportSession *vp = viewport_from(capsule);
  if (vp == nullptr) {
    return nullptr;
  }
  if (width < 1 || height < 1 || width > 65536 || height > 65536) {
    PyErr_SetString(PyExc_ValueError, "the viewport's width and height must be 1 to 65536");
    return nullptr;
  }
  /* A bad description is an error even while the session is busy. */
  CameraDesc c;
  try {
    c = parse_camera(cam, 1);
  }
  catch (const InputError &e) {
    PyErr_SetString(PyExc_ValueError, e.message.c_str());
    return nullptr;
  }
  std::unique_lock<std::mutex> lock(vp->mutex, std::try_to_lock);
  if (!lock.owns_lock()) {
    Py_RETURN_FALSE;
  }
  if (vp->stopped || !vp->session) {
    PyErr_SetString(PyExc_RuntimeError, "the viewport session has stopped");
    return nullptr;
  }
  Scene *scene = vp->session->scene.get();
  /* The session's thread holds the scene while it updates it (building the
   * BVH, say): try again at the next redraw rather than wait. */
  std::unique_lock<thread_mutex> scene_lock(scene->mutex, std::try_to_lock);
  if (!scene_lock.owns_lock()) {
    Py_RETURN_FALSE;
  }
  apply_camera(scene->camera, c, width, height, false, 0.5f);
  BufferParams &b = vp->buffer_params;
  b.full_x = 0;
  b.full_y = 0;
  b.width = width;
  b.height = height;
  b.full_width = width;
  b.full_height = height;
  b.window_x = 0;
  b.window_y = 0;
  b.window_width = width;
  b.window_height = height;
  vp->width = width;
  vp->height = height;
  scene_lock.unlock();
  vp->session->reset(vp->session_params, b);
  Py_RETURN_TRUE;
}

/* Why `desc`'s lights cannot change the session's in place (the description
 * has no lights where the session was built with them, or the reverse), or ""
 * when they can. Lights added, removed, renamed or of another type, and the
 * world's Sampling Method to or from None, change in place. Checks every
 * light's type and matrices first, so a bad description changes nothing. */
string viewport_update_mismatch(const ViewportShading &shading, PyObject *desc)
{
  PyObject *lights = item(desc, "lights");
  if (lights != nullptr && !PyList_Check(lights)) {
    throw InputError{"'lights' must be a list"};
  }
  if ((lights != nullptr) != shading.has_lights) {
    return lights ? "the description has lights, the session was built without them" :
                    "the description has no lights, the session was built with them";
  }
  const size_t num_lights = lights ? size_t(PyList_Size(lights)) : 0;
  for (size_t i = 0; i < num_lights; i++) {
    PyObject *l = PyList_GetItem(lights, Py_ssize_t(i));
    const string type = get_string(l, "type", "POINT");
    if (type != "SUN" && type != "SPOT" && type != "AREA" && type != "POINT") {
      throw InputError{"unknown light type " + type};
    }
    get_matrices(l, "matrices", 1);
  }
  world_sampling(world_of(desc));
  return "";
}

/* Makes the session's lights those of `lights` (checked by
 * viewport_update_mismatch), in its order: a light of the session with the
 * same name and type (the k-th light of a name matching the k-th: instances
 * of one light share its name) is changed in place, any other is made, and
 * the session's lights left over are removed, their objects with them. */
void viewport_update_lights(Scene *scene, ViewportShading &shading, PyObject *lights)
{
  std::map<std::pair<string, int>, size_t> old_index;
  std::map<string, int> seen;
  for (size_t i = 0; i < shading.lights.size(); i++) {
    old_index[{shading.lights[i].name, seen[shading.lights[i].name]++}] = i;
  }
  seen.clear();
  vector<bool> kept(shading.lights.size(), false);
  vector<ViewportShading::LightNodes> next;
  for (Py_ssize_t i = 0; i < PyList_Size(lights); i++) {
    PyObject *l = PyList_GetItem(lights, i);
    const string type = get_string(l, "type", "POINT");
    const string name = get_string(l, "name", "light");
    const vector<Transform> m = get_matrices(l, "matrices", 1);
    auto it = old_index.find({name, seen[name]++});
    if (it != old_index.end() && shading.lights[it->second].type == type) {
      const ViewportShading::LightNodes &n = shading.lights[it->second];
      kept[it->second] = true;
      set_light(n.light, n.type, l);
      set_light_object(n.object, l, m[m.size() / 2]);
      n.light->tag_update(scene);
      n.object->tag_update(scene);
      next.push_back(n);
      continue;
    }
    if (shading.light_shader == nullptr) {
      shading.light_shader = add_light_shader(scene);
    }
    auto [light, object] = add_light(scene, shading.light_shader, l, type, m);
    next.push_back({type, name, light, object});
  }
  int removed = 0;
  for (size_t i = 0; i < shading.lights.size(); i++) {
    if (!kept[i]) {
      scene->delete_node(shading.lights[i].object);
      scene->delete_node(shading.lights[i].light);
      removed++;
    }
  }
  const int added = int(next.size()) - (int(shading.lights.size()) - removed);
  if (added != 0 || removed != 0) {
    LOG_INFO << "Bicycles viewport: added " << added << " light(s) and removed " << removed << " in place.";
  }
  shading.lights = std::move(next);
}

/* Changes a Rendered viewport's materials, furs' materials, world, lights,
 * integrator, film and samples in place, the fur and every BVH kept, and
 * starts sampling again. */
PyObject *py_viewport_update(PyObject * /*self*/, PyObject *args)
{
  PyObject *capsule = nullptr, *desc = nullptr;
  if (!PyArg_ParseTuple(args, "OO!", &capsule, &PyDict_Type, &desc)) {
    return nullptr;
  }
  ViewportSession *vp = viewport_from(capsule);
  if (vp == nullptr) {
    return nullptr;
  }
  std::unique_lock<std::mutex> lock(vp->mutex, std::try_to_lock);
  if (!lock.owns_lock()) {
    return PyUnicode_FromString("busy");
  }
  if (vp->stopped || !vp->session) {
    PyErr_SetString(PyExc_RuntimeError, "the viewport session has stopped");
    return nullptr;
  }
  Scene *scene = vp->session->scene.get();
  /* The session's thread holds the scene while it updates it: try again at
   * the next redraw rather than wait. */
  std::unique_lock<thread_mutex> scene_lock(scene->mutex, std::try_to_lock);
  if (!scene_lock.owns_lock()) {
    return PyUnicode_FromString("busy");
  }
  ViewportShading &shading = vp->shading;
  try {
    const string mismatch = viewport_update_mismatch(shading, desc);
    if (!mismatch.empty()) {
      return PyUnicode_FromString(("rebuild: " + mismatch).c_str());
    }
    /* The integrator and the film (Light Paths, Viewport Sampling, Render >
     * Volumes, Film > Transparent), as Blender's Cycles syncs them at every
     * update: changed in place, the viewport's samples with them. A
     * description without them changes only Fast GI and the world's
     * settings. */
    PyObject *integ = item(desc, "integrator");
    if (integ != nullptr && integ != Py_None) {
      if (!PyDict_Check(integ)) {
        throw InputError{"'integrator' must be a dict"};
      }
      const int samples = int(get_int(integ, "samples", vp->samples, 1, 1 << 24));
      set_integrator(scene, integ);
      vp->samples = samples;
      vp->session_params.samples = samples;
    }
    else {
      set_world_integrator(scene, desc);
    }
    PyObject *world = world_of(desc);
    set_world(scene, world);
    /* The world as a light, made or removed when its Sampling Method goes to
     * or from None, as Blender's Cycles' sync does. */
    const string sampling = world_sampling(world);
    if (sampling == "NONE" && shading.background_light) {
      scene->delete_node(shading.background_object);
      scene->delete_node(static_cast<Light *>(shading.background_light));
      shading.background_light = nullptr;
      shading.background_object = nullptr;
    }
    else if (sampling != "NONE" && !shading.background_light) {
      shading.background_light = add_background_light(scene, world, sampling, shading.background_object);
    }
    else if (shading.background_light) {
      set_background_light(shading.background_light, world, sampling);
      shading.background_light->tag_update(scene);
    }
    if (PyObject *lights = item(desc, "lights")) {
      viewport_update_lights(scene, shading, lights);
    }
    /* Materials by name; one the session does not hold (used by no object
     * it renders) is left out. */
    if (PyObject *mats = item(desc, "materials"); mats != nullptr && mats != Py_None) {
      if (!PyList_Check(mats)) {
        throw InputError{"'materials' must be a list"};
      }
      for (Py_ssize_t k = 0; k < PyList_Size(mats); k++) {
        PyObject *mat = PyList_GetItem(mats, k);
        const string mat_name = get_string(mat, "name", "");
        auto it = shading.materials.find(mat_name);
        if (it == shading.materials.end()) {
          continue;
        }
        PyObject *g = item(mat, "graph");
        for (Shader *shader : it->second) {
          set_material(scene, shader, mat, g, mat, make_float3(0.8f), 0.5f, false, "pass_index",
                       "material " + mat_name);
        }
      }
    }
    if (PyObject *furs = item(desc, "furs"); furs != nullptr && furs != Py_None) {
      if (!PyList_Check(furs)) {
        throw InputError{"'furs' must be a list"};
      }
      for (Py_ssize_t k = 0; k < PyList_Size(furs); k++) {
        PyObject *d = PyList_GetItem(furs, k);
        const string name = get_string(d, "name", "");
        auto it = shading.furs.find(name);
        if (it == shading.furs.end()) {
          continue;
        }
        /* A Hair Info attribute the new material reads and the fur has not
         * written makes Cycles make the fur again (Shader::tag_update tags
         * the procedurals when the shader's attributes change), its groom
         * still bound. */
        set_material(scene,
                     it->second.shader,
                     d,
                     item(d, "graph"),
                     item(d, "material_settings"),
                     one_float3(),
                     1.0f,
                     it->second.strand_color,
                     "material_pass_index",
                     "fur " + name + "'s material");
      }
    }
  }
  catch (const InputError &e) {
    PyErr_SetString(PyExc_ValueError, e.message.c_str());
    return nullptr;
  }
  scene_lock.unlock();
  vp->session->reset(vp->session_params, vp->buffer_params);
  return PyUnicode_FromString("applied");
}

/* Moves a Rendered viewport's mesh objects in place, by name, and gives them
 * the settings each description holds (sync.placement: pass index, Object
 * Info, visibility and the rest; a description without them changes only the
 * transform), the furs following their skins, the meshes, the fur's keys and
 * every object's BVH kept (only the scene's top level BVH is built again),
 * and starts sampling again. Lights move through viewport_update. */
PyObject *py_viewport_transforms(PyObject * /*self*/, PyObject *args)
{
  PyObject *capsule = nullptr, *objects = nullptr;
  if (!PyArg_ParseTuple(args, "OO!", &capsule, &PyList_Type, &objects)) {
    return nullptr;
  }
  ViewportSession *vp = viewport_from(capsule);
  if (vp == nullptr) {
    return nullptr;
  }
  /* Read and checked whole before anything moves: a bad description leaves
   * the session as it was. */
  struct Wanted {
    Transform tfm;
    bool has_settings = false;
    ObjectSettings settings;
  };
  std::map<string, Wanted> wanted;
  try {
    for (Py_ssize_t i = 0; i < PyList_Size(objects); i++) {
      PyObject *d = PyList_GetItem(objects, i);
      if (!PyDict_Check(d)) {
        throw InputError{"the objects must be dicts"};
      }
      const string name = get_string(d, "name", "");
      if (name.empty()) {
        throw InputError{"an object has no name"};
      }
      Wanted &w = wanted[name];
      w.tfm = get_matrices(d, "matrices", 1)[0];
      /* The settings come whole, with the pass index among them. */
      w.has_settings = item(d, "pass_index") != nullptr;
      if (w.has_settings) {
        w.settings = read_object_settings(d, name);
      }
    }
  }
  catch (const InputError &e) {
    PyErr_SetString(PyExc_ValueError, e.message.c_str());
    return nullptr;
  }
  std::unique_lock<std::mutex> lock(vp->mutex, std::try_to_lock);
  if (!lock.owns_lock()) {
    return PyUnicode_FromString("busy");
  }
  if (vp->stopped || !vp->session) {
    PyErr_SetString(PyExc_RuntimeError, "the viewport session has stopped");
    return nullptr;
  }
  const ViewportShading &shading = vp->shading;
  if (!shading.duplicate_name.empty()) {
    return PyUnicode_FromString(
        ("rebuild: two objects are named " + shading.duplicate_name).c_str());
  }
  for (const auto &[name, object] : shading.objects) {
    if (wanted.find(name) == wanted.end()) {
      return PyUnicode_FromString(("rebuild: object " + name + " is gone").c_str());
    }
  }
  Scene *scene = vp->session->scene.get();
  /* The session's thread holds the scene while it updates it: try again at
   * the next redraw rather than wait. */
  std::unique_lock<thread_mutex> scene_lock(scene->mutex, std::try_to_lock);
  if (!scene_lock.owns_lock()) {
    return PyUnicode_FromString("busy");
  }
  size_t moved = 0, changed = 0;
  for (const auto &[name, object] : shading.objects) {
    const Wanted &w = wanted[name];
    object->set_tfm(w.tfm);
    /* Viewports render without motion blur: one transform per object. */
    array<Transform> no_motion;
    object->set_motion(no_motion);
    const bool is_moved = object->tfm_is_modified() || object->motion_is_modified();
    const bool is_changed = w.has_settings && apply_object_settings(object, w.settings);
    if (is_moved || is_changed) {
      object->tag_update(scene);
    }
    moved += is_moved;
    changed += is_changed;
  }
  size_t fur_moved = 0, fur_changed = 0;
  if (moved > 0 || changed > 0) {
    for (FurProcedural *fur : shading.fur_nodes) {
      if (changed > 0 && !fur->same_placements()) {
        /* A skin no ray saw is seen now, or the other way round: the fur
         * is made again for its new placements. */
        return PyUnicode_FromString(
            ("rebuild: fur " + fur->name.string() + " is placed on other objects").c_str());
      }
      fur_moved += fur->follow_placements(scene);
      if (changed > 0) {
        fur_changed += fur->follow_placement_settings(scene);
      }
    }
  }
  scene_lock.unlock();
  if (moved == 0 && changed == 0) {
    return PyUnicode_FromString("unchanged");
  }
  LOG_INFO << "Bicycles viewport: moved " << moved << " object(s) and " << fur_moved
           << " fur object(s), changed the settings of " << changed << " object(s) and "
           << fur_changed << " fur object(s) in place.";
  vp->session->reset(vp->session_params, vp->buffer_params);
  return PyUnicode_FromString("applied");
}

/* viewport_poll(session, seq) -> dict: the latest pixels when newer than seq. */
PyObject *py_viewport_poll(PyObject * /*self*/, PyObject *args)
{
  PyObject *capsule = nullptr;
  unsigned long long seq = 0;
  if (!PyArg_ParseTuple(args, "OK", &capsule, &seq)) {
    return nullptr;
  }
  ViewportSession *vp = viewport_from(capsule);
  if (vp == nullptr) {
    return nullptr;
  }
  std::unique_lock<std::mutex> lock(vp->mutex, std::try_to_lock);
  if (!lock.owns_lock()) {
    Py_RETURN_NONE;
  }
  if (vp->stopped || !vp->session || vp->capture == nullptr) {
    return Py_BuildValue("{s:s,s:O}", "error", "the viewport session has stopped", "done", Py_True);
  }
  string status, substatus;
  vp->session->progress.get_status(status, substatus);
  const double progress = vp->session->progress.get_progress();
  string error = vp->session->progress.get_error_message();
  uint64_t new_seq = seq;
  int4 rect = make_int4(0, 0, 0, 0);
  int2 full = make_int2(0, 0);
  vector<float> pixels;
  const bool fresh = vp->capture->take_update(new_seq, rect, pixels, &full) &&
                     pixels.size() == size_t(rect.z) * size_t(rect.w) * 4;
  /* Done once the render of the latest view has finished (Cycles' status
   * still says "Rendering Done" for a while after a reset). */
  const bool done = !error.empty() || vp->session->progress.get_cancel() ||
                    (vp->session->get_resets_finished() == vp->session->get_resets_requested() &&
                     string_startswith(status, "Rendering Done"));
  PyObject *r = Py_BuildValue("{s:K,s:s,s:d,s:O,s:i,s:i}",
                              "seq",
                              (unsigned long long)new_seq,
                              "status",
                              (status + (substatus.empty() ? "" : " | " + substatus)).c_str(),
                              "progress",
                              progress,
                              "done",
                              done ? Py_True : Py_False,
                              "width",
                              vp->width,
                              "height",
                              vp->height);
  if (r == nullptr) {
    return nullptr;
  }
  PyObject *e = PyUnicode_DecodeUTF8(error.data(), Py_ssize_t(error.size()), "replace");
  PyDict_SetItemString(r, "error", e ? e : Py_None);
  Py_XDECREF(e);
  PyErr_Clear();
  {
    /* What was logged since the session started: its warnings (a fur
     * rendering bald, a step down of the degradation ladder) and errors. Other
     * renders running at the same time log here too. */
    vector<string> lines;
    {
      std::lock_guard<std::mutex> log_lock(g_log_mutex);
      for (const auto &[n, line] : g_recent_log) {
        if (n > vp->log_seen) {
          lines.push_back(line);
        }
      }
      vp->log_seen = g_recent_log_seq;
    }
    PyObject *log = PyList_New(0);
    for (const string &line : lines) {
      PyObject *l = PyUnicode_DecodeUTF8(line.data(), Py_ssize_t(line.size()), "replace");
      if (l) {
        PyList_Append(log, l);
        Py_DECREF(l);
      }
    }
    PyErr_Clear();
    PyDict_SetItemString(r, "log", log);
    Py_DECREF(log);
  }
  {
    /* How many times the session's furs were made, all furs together: an
     * edit changed in place leaves it as it is. */
    size_t fur_made = 0;
    for (const FurProcedural *fur : vp->shading.fur_nodes) {
      fur_made += fur->num_times_made();
    }
    PyObject *m = PyLong_FromSize_t(fur_made);
    if (m) {
      PyDict_SetItemString(r, "fur_made", m);
      Py_DECREF(m);
    }
    PyErr_Clear();
  }
  if (fresh) {
    PyObject *bytes = PyBytes_FromStringAndSize(reinterpret_cast<const char *>(pixels.data()),
                                                Py_ssize_t(pixels.size() * sizeof(float)));
    if (bytes == nullptr) {
      Py_DECREF(r);
      return nullptr;
    }
    PyObject *rr = Py_BuildValue("(iiii)", rect.x, rect.y, rect.z, rect.w);
    /* The size the pixels cover: rect's own, or larger when they were
     * rendered at a lower resolution (the resolution divider). */
    PyObject *fs = Py_BuildValue("(ii)", max(full.x, rect.z), max(full.y, rect.w));
    PyDict_SetItemString(r, "pixels", bytes);
    PyDict_SetItemString(r, "rect", rr);
    if (fs) {
      PyDict_SetItemString(r, "size", fs);
    }
    Py_DECREF(bytes);
    Py_XDECREF(rr);
    Py_XDECREF(fs);
    PyErr_Clear();
  }
  return r;
}

PyObject *py_viewport_stop(PyObject * /*self*/, PyObject *args)
{
  PyObject *capsule = nullptr;
  if (!PyArg_ParseTuple(args, "O", &capsule)) {
    return nullptr;
  }
  ViewportSession *vp = viewport_from(capsule);
  if (vp == nullptr) {
    return nullptr;
  }
  {
    GilRelease gil(true);
    viewport_stop(vp);
  }
  Py_RETURN_NONE;
}

PyMethodDef methods[] = {
    {"check_graph",
     py_check_graph,
     METH_VARARGS,
     "check_graph(graph) -> list of str: the warnings building this shader graph gives, without rendering"},
    {"render",
     py_render,
     METH_VARARGS,
     "render(scene: dict, callback=None, update=None) -> dict\n\n"
     "Renders a scene described by the addon. callback(progress, status) is called\n"
     "every 0.2 s; a true return cancels the render. update(x, y, width, height,\n"
     "pixels) is called with each partial result while rendering, in pixels of the\n"
     "rendered region. Returns pixels (float32 RGBA, rows bottom to top) of the\n"
     "rendered region (the image, or the border), width, height, error, cancelled,\n"
     "time, log, fur, memory."},
    {"groom_info",
     py_groom_info,
     METH_VARARGS,
     "groom_info(path) -> dict: frame, bind_frame, strands, points and skin_verts of a\n"
     "test groom file, without reading its data. Raises ValueError for a bad file."},
    {"memory", py_memory, METH_NOARGS, "The memory budget, as text."},
    {"viewport_start",
     py_viewport_start,
     METH_VARARGS,
     "viewport_start(scene: dict) -> session\n\n"
     "Builds the scene as an interactive session for a Rendered viewport and starts\n"
     "it. Call it from a thread of its own: the groom files are read with the GIL\n"
     "released. Raises ValueError for a bad description, RuntimeError when the\n"
     "scene cannot be built."},
    {"viewport_view",
     py_viewport_view,
     METH_VARARGS,
     "viewport_view(session, camera: dict, width, height) -> bool\n\n"
     "Moves the session's camera and size and starts sampling again. False when the\n"
     "session is busy (updating its scene, stopping): try again later."},
    {"viewport_update",
     py_viewport_update,
     METH_VARARGS,
     "viewport_update(session, shading: dict) -> str\n\n"
     "Changes the session's materials ('materials', by name), furs' materials ('furs',\n"
     "by fur name), world ('world', 'ao_distance', 'ao_factor', 'fast_gi',\n"
     "'ao_bounces', 'mist'), lights ('lights', in the order the scene gave them;\n"
     "lights added, removed, renamed or of another type, and the world's Sampling\n"
     "Method to or from None, too) and, given 'integrator' (a dict of the keys\n"
     "viewport_start reads for the integrator, the film and 'samples'), Light Paths,\n"
     "clamping, seed, adaptive sampling, volumes, Film Transparent and the samples\n"
     "in place, keeping the fur and the BVHs, and starts\n"
     "sampling again. 'applied'; 'busy' when the session is updating its scene (try\n"
     "again later); or 'rebuild: <why>' when the description has no 'lights' and the\n"
     "session was built with them, or the reverse, which then needs viewport_start\n"
     "again. Raises ValueError\n"
     "for a bad description, after which the session needs viewport_start again."},
    {"viewport_transforms",
     py_viewport_transforms,
     METH_VARARGS,
     "viewport_transforms(session, objects: list) -> str\n\n"
     "Moves the session's mesh objects in place and changes their settings: each a\n"
     "dict with 'name' (the name the scene description gave it) and 'matrices' (one\n"
     "4x4 matrix), and with 'pass_index' the object's other settings as a mesh of\n"
     "the scene description gives them (Object Info, visibility, holdout, shadow\n"
     "catcher, light group, object attributes, shading settings); every object of\n"
     "the session must be there, others are left out. Furs follow their skins,\n"
     "their keys and the BVHs kept, and sampling starts again. 'applied';\n"
     "'unchanged' when nothing changed; 'busy' when the session is updating its\n"
     "scene (try again later); or 'rebuild: <why>' when an object of the session is\n"
     "not given, two share a name or a fur is now placed on other objects (a skin\n"
     "no ray saw is seen, or the other way round), which then needs viewport_start\n"
     "again. Raises ValueError for a bad description, leaving the session as it was."},
    {"viewport_poll",
     py_viewport_poll,
     METH_VARARGS,
     "viewport_poll(session, seq) -> dict or None\n\n"
     "seq, status, progress, done, error, width, height, fur_made (how many times\n"
     "the session's furs were made, all together), and pixels (float32 RGBA,\n"
     "rows bottom to top) and rect (x, y, width, height) when newer than seq. None\n"
     "when the session is busy stopping."},
    {"viewport_stop",
     py_viewport_stop,
     METH_VARARGS,
     "viewport_stop(session): cancels the session and frees its scene. Safe to call\n"
     "more than once; dropping the session does it too."},
    {nullptr, nullptr, 0, nullptr}};

PyModuleDef module_def = {PyModuleDef_HEAD_INIT, "_bicycles", nullptr, -1, methods};

}  // namespace

extern "C" __attribute__((visibility("default"))) PyObject *PyInit__bicycles()
{
  log_init(log_function);
  path_init();
  PyObject *m = PyModule_Create(&module_def);
  if (m) {
    PyModule_AddStringConstant(m, "version", "Bicycles (Cycles 5.2.0)");
    PyModule_AddStringConstant(m, "python", PY_VERSION);
  }
  return m;
}
