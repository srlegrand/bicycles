/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* Render-time fur binding.
 *
 * FurProcedural takes a groom in rest pose (strands plus a binding of each
 * strand root to a skin triangle) and a skin object synced by the host, and
 * writes deformed strands into chunked Hair nodes at every motion step of the
 * skin. All fur logic lives here, so every host (Gaffer, Blender addon,
 * standalone) renders the same result. Hosts only set the groom source and the
 * skin object.
 *
 * The skin may be a polygon mesh or a subdivision mesh. A subdivision skin binds
 * to its cage, fanned into the same triangles as the polygon mesh (see
 * SkinSurface in fur.cpp), so the fur is made before Cycles subdivides it.
 *
 * A missing skin mesh or a groom without strands logs a warning and renders
 * without fur, as stock Cycles does with missing data. A groom that cannot be
 * read or does not validate stops the render with an error. */

#pragma once

#include <atomic>
#include <memory>

#include "scene/object.h"
#include "scene/procedural.h"
#include "scene/shader.h"

#include "util/boundbox.h"
#include "util/string.h"
#include "util/types.h"
#include "util/vector.h"

CCL_NAMESPACE_BEGIN

/* Object and Shader must be complete here: the socket setters below convert
 * them to Node pointers. */
class Camera;
class Hair;
class Mesh;
struct SkinSurface;

/* Groom in rest pose, in the skin object's space. */
struct FurGroom {
  /* Control points per strand. */
  vector<int> strand_num_cvs;
  /* Rest control points of all strands, in order. */
  vector<float3> cvs;
  /* Radius per control point. Empty uses `default_radius`. */
  vector<float> radius;
  float default_radius = 0.0005f;

  /* Binding: skin triangle of each strand root and its barycentric coordinates
   * (u, v), so that root = (1 - u - v) * p0 + u * p1 + v * p2. Triangles are
   * numbered as the mesh's own triangles, or for a subdivision skin as its cage
   * faces fanned from their first corner (p0, pj, pj+1), face by face. */
  vector<int> root_triangle;
  vector<float2> root_bary;

  /* Skin vertex positions in the pose the groom was bound in. Empty uses the
   * skin's centre motion step on the first render. */
  vector<float3> skin_rest;

  /* Optional colour per strand, written to every chunk as the curve attribute
   * "strand_color" for shaders to read ("color" would read as Cycles' standard
   * volume colour attribute). Empty writes no attribute. */
  vector<float3> strand_color;

  size_t num_strands() const
  {
    return strand_num_cvs.size();
  }

  /* Checks sizes and indices against a skin with `num_skin_verts` vertices and
   * `num_skin_triangles` triangles. */
  bool validate(size_t num_skin_verts, size_t num_skin_triangles, string &r_error) const;
};

/* A groom bound to a skin topology (FurProcedural::bind): what making the
 * fur's keys reads. Shared between furs that read the same groom file with
 * the same rest skin and skin triangles (fur_binding_cache in fur.cpp). */
struct FurBinding {
  /* The groom; its rest control points are freed once bound. */
  FurGroom groom;
  /* Strands that bound correctly, Morton-sorted by rest root position. */
  vector<int> order;
  /* First control point of each strand in `groom.cvs`. */
  vector<size_t> cv_offset;
  /* Control points in the root frame of their strand (replaces rest cvs). */
  vector<float3> local;
  size_t num_verts = 0;
  size_t num_triangles = 0;
  size_t num_strands_dropped = 0;
};

/* Reads a groom from a file. Registered by the USD reader when Bicycles is built
 * with USD. Returns false and sets `r_error` on failure. */
using FurGroomLoader = bool (*)(const string &filepath,
                                const string &prim_path,
                                FurGroom &r_groom,
                                string &r_error);
void fur_register_groom_loader(FurGroomLoader loader);

class FurProcedural : public Procedural {
 public:
  NODE_DECLARE

  /* Groom source, read through the registered loader. */
  NODE_SOCKET_API(ustring, filepath)
  NODE_SOCKET_API(ustring, prim_path)
  /* Object whose mesh the fur is bound to. Its transform and motion are used. */
  NODE_SOCKET_API(Object *, skin_object)
  /* Further objects that place the same skin mesh elsewhere (instances of a
   * furred character): each gets the same fur, made once. Their objects share
   * the fur's Hair nodes, so the keys and the BVH of the fur are in memory once
   * however many instances there are, as Cycles shares instanced geometry. Each
   * takes its own transform and motion, and its own visibility, holdout,
   * shadow catcher, asset name, pass index, light group, AO distance and
   * shadow caustics wherever the fur takes the skin's. An object may also
   * hold a mesh of its own with the skin's cage (the same faces and the same
   * vertices at every motion step), as a host gives copies of a subdivision
   * skin, each diced on its own; the fur's Hair nodes are still shared. An
   * object whose geometry is neither gets no fur, with a warning. */
  NODE_SOCKET_API_ARRAY(array<Node *>, instance_objects)
  /* Names of the fur's objects on each instance object, in the same order
   * (Cryptomatte Object and anything else keyed on object names). A missing
   * or empty name takes the fur's own: the default, so every placement is one
   * object under the fur's name. Hosts whose instances are distinct objects of
   * their own (copies of a furred character in Gaffer) name each. */
  NODE_SOCKET_API_ARRAY(array<ustring>, instance_names)
  /* The fur's own light group, ray visibility, holdout and shadow catcher on
   * each instance object, in the same order: each replaces `lightgroup`,
   * `visibility`, `holdout` or `shadow_catcher` at that placement, with the
   * same meaning (an empty light group or -1 takes that object's). An array
   * shorter than `instance_objects`, the default empty one included, leaves
   * the instances past its end with the fur's own. Hosts sharing one fur
   * between copies whose fur locations set these differently (Gaffer) give
   * each copy's, so the copies still share the fur's keys and BVH. */
  NODE_SOCKET_API_ARRAY(array<ustring>, instance_lightgroups)
  NODE_SOCKET_API_ARRAY(array<int>, instance_visibility)
  NODE_SOCKET_API_ARRAY(array<int>, instance_holdout)
  NODE_SOCKET_API_ARRAY(array<int>, instance_shadow_catcher)
  /* The fur's own object colour on each instance object, in the same order:
   * each replaces `color` at that placement, with the same meaning (a
   * negative component takes that object's colour). As the arrays above, a
   * shorter array leaves the instances past its end with the fur's own.
   * The fur's own object attributes per instance are given through
   * `set_instance_attributes`. */
  NODE_SOCKET_API_ARRAY(array<packed_float3>, instance_colors)
  /* Surface shader for the fur. */
  NODE_SOCKET_API(Shader *, shader)
  /* Strands per Hair node. Each chunk gets its own BVH, which bounds the memory
   * of a single build. */
  NODE_SOCKET_API(int, strands_per_chunk)
  /* Multiplier on all radii. */
  NODE_SOCKET_API(float, radius_scale)
  /* Pass index of the fur (Object Index pass); -1 takes the skin's. */
  NODE_SOCKET_API(int, pass_id)
  /* Light group of the fur's emission (light group passes); empty takes the
   * skin's. */
  NODE_SOCKET_API(ustring, lightgroup)
  /* Ray visibility of the fur (PathRayVisibility bits); -1 takes the skin's.
   * Fur visible to no ray is left out of the scene. */
  NODE_SOCKET_API(int, visibility)
  /* Holdout and shadow catcher of the fur: 0 off, 1 on, -1 takes the skin's. */
  NODE_SOCKET_API(int, holdout)
  NODE_SOCKET_API(int, shadow_catcher)
  /* AO distance of the fur (Fast GI Approximation, 0 uses the world's); below
   * 0 takes the skin's. */
  NODE_SOCKET_API(float, ao_distance)
  /* Shadow caustics: casting and receiving, 0 off, 1 on, -1 takes the skin's. */
  NODE_SOCKET_API(int, caustics_caster)
  NODE_SOCKET_API(int, caustics_receiver)
  /* Object colour of the fur (Object Info Color); a negative component takes
   * the skin's. Object Info Alpha and Random are always the skin's, as the
   * fur is part of the furred object: each placement's, so copies of a furred
   * character vary their fur as they vary their skin. */
  NODE_SOCKET_API(float3, color)

  /* Object attributes of the fur (Attribute nodes reading object attributes,
   * custom attributes from a host such as Gaffer's `user:` attributes). Each
   * placement's fur objects take the placement's (the skin's) object
   * attributes, then these, which replace a skin attribute of the same name.
   * Returns whether they changed; a host that changes them tags the
   * procedural manager, as for a socket. Parameters without a name are left
   * out. */
  bool set_attributes(const vector<ParamValue> &attributes);
  const vector<ParamValue> &get_attributes() const
  {
    return attributes_;
  }
  /* The fur's own object attributes on each instance object, in the order of
   * `instance_objects`: each list replaces the fur's own (`set_attributes`)
   * at that placement, an empty one leaving that object's attributes alone.
   * Instances past the end of the list keep the fur's own. Hosts sharing one
   * fur between copies whose fur locations set attributes differently
   * (Gaffer) give each copy's. Returns whether they changed; a host that
   * changes them tags the procedural manager, as for `set_attributes`.
   * Parameters without a name are left out, and a later parameter replaces
   * an earlier one of the same name, as in `set_attributes`. */
  bool set_instance_attributes(const vector<vector<ParamValue>> &attributes);
  const vector<vector<ParamValue>> &get_instance_attributes() const
  {
    return instance_attributes_;
  }
  /* Whether two lists of object attributes hold the same parameters, in the
   * same order: names, types and values. */
  static bool same_attributes(const vector<ParamValue> &a, const vector<ParamValue> &b);

  FurProcedural();
  ~FurProcedural() override;

  /* Provide the groom directly instead of through a file. */
  void set_groom(FurGroom &&groom);

  /* The ray visibility the fur's objects get: its own, or its skin's. */
  uint fur_visibility() const;

  /* The fur's own settings at one placement: the sockets, or an instance
   * object's values from the `instance_*` arrays. An empty light group or -1
   * takes the placement's. */
  struct OwnSettings {
    ustring lightgroup;
    int visibility = -1;
    int holdout = -1;
    int shadow_catcher = -1;
    /* A negative component takes the placement's colour. */
    float3 color = make_float3(-1.0f, -1.0f, -1.0f);
    /* Whose own object attributes: -1 the fur's (`set_attributes`), else
     * that index of `set_instance_attributes`. */
    int attributes = -1;
  };
  /* The fur's own settings on the skin object (instance -1) or on instance
   * object `instance`. */
  OwnSettings own_settings(int instance) const;

  void generate(Scene *scene, Progress &progress) override;

  /* Delete the fur chunks this procedural made. Hosts call it before deleting
   * the procedural itself, since the chunks are its own Hair and Object nodes. */
  void clear(Scene *scene)
  {
    clear_chunks(scene);
  }

  /* Degradation ladder (see DegradationLadder in util/memory_governor.h): the
   * fur keeps 2 motion keys, shutter open and close, instead of one per motion
   * step of the skin, from the next generate on. The skin itself keeps its
   * steps. `can_reduce_motion_keys` is true when the skin has more than 2 motion
   * steps and the fur does not already use 2; `reduce_motion_keys` returns
   * whether it changed anything. The setting stays for the procedural's life,
   * so an interactive render does not climb back over its budget. */
  bool can_reduce_motion_keys() const;
  bool reduce_motion_keys();
  bool motion_keys_reduced() const
  {
    return motion_keys_reduced_;
  }

  /* Degradation ladder, next rung after 2 motion keys: chunks far enough from
   * the camera that linear curves through their control points sit within
   * `fur_linear_curve_pixels()` pixels of the Catmull-Rom curves render as
   * linear curves (Embree's round linear curves, Cycles' CURVE_THICK_LINEAR),
   * whose BVH and vertex buffers are smaller. Fur rendered as thick
   * Catmull-Rom curves or as ribbons takes it: Cycles has no linear ribbons,
   * and ribbons are shaded with normals rounded to approximate thick curves,
   * so far ribbon chunks become round linear curves of the same radius,
   * covering the same width of the image. Which chunks are
   * linear is decided again at every generate from the camera, so an
   * interactive render follows it. `can_use_linear_curves` is true when the
   * rung is not taken yet and at least one chunk is far enough;
   * `use_linear_curves` takes it and returns whether it changed anything. */
  bool can_use_linear_curves(const Camera *camera) const;
  bool use_linear_curves(const Camera *camera);
  bool linear_curves_used() const
  {
    return num_chunks_linear_ > 0;
  }
  size_t num_chunks() const
  {
    return chunks_.size();
  }
  size_t num_chunks_linear() const
  {
    return num_chunks_linear_;
  }
  size_t num_strands_linear() const
  {
    return num_strands_linear_;
  }

  /* Degradation ladder, last rung, after linear curves: strand LOD, off unless
   * allowed by BICYCLES_STRAND_LOD_KEEP (see fur_strand_lod_max_level). Each
   * step keeps every second strand of the ones rendered before, in the fur's
   * spatial (Morton) order, so the strands kept stay spread over the skin and
   * each level's strands are among the previous level's; the strands kept are
   * widened by as much (twice as wide at every second strand), so the fur
   * covers about the same area of the image. Which strands a level keeps does
   * not depend on the chunks. `can_use_strand_lod` is true when the fur is
   * made and a further level is allowed; `use_strand_lod` takes one level and
   * returns whether it changed anything. The level stays for the procedural's
   * life, as the other rungs. The rung is also taken before the keys are made
   * when even 2 motion keys do not fit the budget (see fit_keys_in_budget). */
  bool can_use_strand_lod() const;
  bool use_strand_lod();
  int strand_lod_level() const
  {
    return lod_level_;
  }
  /* Starts the fur at a strand LOD level (0 to 8) whatever the budget and
   * BICYCLES_STRAND_LOD_KEEP say, for tests that look at the thinned fur. */
  void set_strand_lod_level_for_test(const int level)
  {
    lod_level_ = level < 0 ? 0 : (level > 8 ? 8 : level);
    tag_modified();
  }
  /* Strands the last generate left out for strand LOD. */
  size_t num_strands_lod() const
  {
    return num_strands_lod_;
  }

  /* Statistics of the last generate. Strands are counted once for the fur,
   * however many objects place it: `num_placements_rendered` is how many do
   * (the skin object and the instance objects some ray sees). */
  size_t num_strands_rendered() const
  {
    return num_strands_rendered_.load();
  }
  size_t num_placements_rendered() const
  {
    return chunks_.empty() ? 0 : placements_.size();
  }
  size_t num_strands_dropped() const
  {
    return num_strands_dropped_;
  }
  /* Plan item 5: the groom and its binding came from another fur that read
   * the same groom file, instead of being read and bound again. */
  bool binding_shared() const
  {
    return binding_shared_;
  }
  /* How many times the fur's strands were made (deformed from the bound groom
   * into its chunks) since the node was created. An edit that only moves the
   * skins (follow_placements) leaves it as it is: hosts and tests read it to
   * tell the two apart. */
  size_t num_times_made() const
  {
    return num_times_made_.load();
  }
  /* How many times a procedural update handed the fur's chunks its shader in
   * place instead of making the fur again (see set_make_when_tagged). */
  size_t num_times_shader_followed() const
  {
    return num_times_shader_followed_.load();
  }

  /* Deformed control points of every strand at attribute step `step` (0 is the
   * centre step), read back from the Hair chunks of the last generate, in groom
   * order: strand s starts at the sum of the control point counts before it.
   * Dropped strands keep zero points and get `r_rendered[s] = 0`. For tests
   * that compare the output with a reference. Returns false when there is no
   * output to read, `step` does not exist or the host data was released (see
   * release_host_data). */
  bool read_back_points(int step, vector<float3> &r_points, vector<uint8_t> &r_rendered) const;

  /* Frees the host copy of the fur's Hair chunks (control points at every
   * motion step, radii, per-curve arrays and attributes) once the scene update
   * has packed them into the device scene and built the BVH from them, both of
   * which hold copies of their own. Sessions of final renders call it
   * (fur_release_host_data, from Session::update_scene when
   * SessionParams::background is set), so the keys stay in memory twice
   * during the render instead of three times. The chunks stay, empty, without
   * being tagged modified. Should the scene update again afterwards, the fur
   * is made again first (Scene::update), as if it had never been released.
   * Returns the bytes freed, 0 when there was nothing to free, or
   * `keep_host_data` or the environment variable BICYCLES_KEEP_FUR_HOST_DATA
   * (1) is set. */
  size_t release_host_data();
  /* Whether the fur freed its keys before the BVH build or its host data after
   * the scene update since it was last made. */
  bool host_data_released() const
  {
    return host_data_released_ || keys_released_before_bvh_;
  }
  /* Bytes the last release freed (0 before any), the keys freed before the
   * BVH build included. */
  size_t host_bytes_released() const
  {
    return host_bytes_released_;
  }
  /* Bytes of keys freed before the BVH build since the fur was last made. */
  size_t keys_bytes_released_before_bvh() const
  {
    return keys_bytes_released_before_bvh_;
  }

  /* Whether the fur renders in a final render (SessionParams::background),
   * where it frees its keys before the BVH build and its host data after the
   * scene update. Set by the session before every scene update
   * (fur_set_final_render). */
  void set_final_render(const bool final_render)
  {
    final_render_ = final_render;
  }
  bool keys_released_before_bvh() const
  {
    return keys_released_before_bvh_;
  }
  /* The scene's curve key table was freed: it holds none of this fur's keys
   * until they are made and packed again (see fur_note_curve_key_table_dropped). */
  void note_curve_key_table_dropped()
  {
    curve_key_table_dropped_ = true;
  }

  /* Plan item 4, slice 2: frees the host copy of the keys (position and radius
   * at every motion step) of the fur's chunks whose keys the scene update has
   * packed into the curve key table before the BVH build, and which Embree is
   * to read there rather than copy (`Hair::device_keys`, linear curves as
   * they are, Catmull-Rom curves and ribbons padded). Nothing else reads them
   * before the render: the bounds are computed, the kernel reads the table,
   * and the degradation ladder's linear curves rung reads a summary of each
   * chunk kept here. So the keys are in memory once, in the table, while the
   * BVHs build, the memory peak of a render with fur; before, the fur's own
   * copy was there too until the end of the scene update. Only in final
   * renders, and not when `keep_host_data` or BICYCLES_KEEP_FUR_HOST_DATA is
   * set. Should the scene update again (the degradation ladder stepping down,
   * a host editing the scene), the fur is made again first. Returns the bytes
   * freed. */
  size_t release_keys_before_bvh();
  /* Moves the fur's objects to their placements' (the skin objects')
   * current transform and motion, the keys and BVHs kept: for an interactive
   * edit that only moved objects (the Blender addon's Rendered viewport). The
   * chunks' shapes (the degradation ladder's linear curves, chosen by distance
   * from the camera) are not chosen again, as for a camera move. Returns how
   * many of the fur's objects moved. */
  size_t follow_placements(Scene *scene);
  /* Gives the fur's objects their placements' settings again (visibility,
   * holdout, shadow catcher, pass index, light group, Object Info, object
   * attributes and the rest, wherever the fur takes its skin's), as the
   * chunks were made, and tags those that changed; the keys and the BVHs are
   * kept. A host that changed a skin's settings in place (a Rendered
   * viewport) calls it. Returns how many objects changed. */
  size_t follow_placement_settings(Scene *scene);
  /* Whether the skin and instance objects the fur would be placed on now (a
   * placement no ray sees has no fur) are the ones it was made for. When they
   * are not, the fur has to be made again. */
  bool same_placements() const;

  /* Plan item 6, slice 16: when on, a procedural update makes the fur again
   * only when it has to: the first time, when the host asked (tag_make), when
   * one of its settings other than its shader changed (the degradation
   * ladder's rungs tag every setting), or when its keys or host data were
   * freed. Any other procedural update hands the chunks the fur's shader in
   * place (follow_shader), keys and BVHs kept. Cycles tags every procedural
   * when a shader's attribute requests change, which a new shader's always
   * do: GafferBicycles makes a new shader at each shader edit, so before this
   * any shader edit in an interactive render, a skin's too, made every fur
   * again. Off by default: every procedural update makes the fur again, as
   * before (the Blender addon, the standalone tests). */
  void set_make_when_tagged(const bool on)
  {
    make_when_tagged_ = on;
  }
  bool make_when_tagged() const
  {
    return make_when_tagged_;
  }
  /* With set_make_when_tagged: makes the fur again at the next procedural
   * update, for changes the fur's settings do not show (its skins' meshes or
   * object attributes, say). The host still tags the procedural manager. */
  void tag_make()
  {
    need_make_ = true;
  }
  /* Hands every chunk the fur's shader, keys and BVHs kept. Returns false,
   * changing nothing, when the fur has to be made again for it: not made yet
   * or made without strands, its keys or host data freed, the scene's hair
   * shape changed, or the shader reads a Hair Info output (Intercept, Length,
   * Random) the fur did not write. */
  bool follow_shader(Scene *scene);

  /* Keeps the host data in final renders, for tests reading the fur back. */
  void set_keep_host_data(const bool keep)
  {
    keep_host_data_ = keep;
  }

 private:
  /* Sets the fur object at placement `k` from that placement's object and
   * the fur's own settings there, its transform aside; returns whether
   * anything changed. */
  bool apply_placement_settings(Scene *scene, size_t k, Object *object);
  struct Chunk {
    Hair *hair = nullptr;
    /* One object per placement (`placements_`), all sharing `hair`. */
    vector<Object *> objects;
    /* Range of the chunk's strands in `order_`, before strand LOD. */
    size_t range_first = 0;
    size_t range_count = 0;
    /* The strands rendered: `order_[first + i * stride]` for i below `count`
     * (strand LOD keeps the positions in `order_` that are multiples of
     * `stride`), with `num_cvs` control points in all. */
    size_t first = 0;
    size_t count = 0;
    size_t stride = 1;
    size_t num_cvs = 0;
    /* Rendered as linear curves (degradation ladder). */
    bool linear = false;
    /* What the linear curves rung measures of the chunk's keys (see
     * measure_chunk), kept when the keys are freed before the BVH build. */
    bool measured = false;
    BoundBox measured_bounds = BoundBox::empty;
    float measured_deviation = 0.0f;
  };

  bool load_groom(Progress &progress);
  /* Plan item 5: the groom file's binding shared between furs (see
   * fur_binding_cache in fur.cpp). */
  string binding_key(const SkinSurface &surface) const;
  bool take_shared_binding(const SkinSurface &surface);
  void share_binding(const SkinSurface &surface);
  bool bind(const SkinSurface &surface, Progress &progress);
  /* RAM the chunks' buffers, and the scene's curve key table that packs them for
   * the render, take beyond what they hold now when the keys are made at
   * `attr_steps` position steps, counting only the buffers the memory
   * governor cannot place on disk: those below the spill size, or every buffer
   * when `spill_usable` is false. These land in RAM whatever the budget says. */
  size_t ram_bytes_for_keys(int attr_steps, bool spill_usable, int lod_level) const;
  /* Sets the strands `chunk` renders at strand LOD level `lod_level`. */
  void select_strands(Chunk &chunk, int lod_level) const;
  /* Degradation ladder before the keys are made: when the fur's keys at every
   * motion step would not fit the memory budget, moves idle buffers to disk,
   * then drops to 2 motion keys, then, when allowed, to fewer strands (strand
   * LOD). Returns false, with the render stopped by an error, when even that
   * does not fit. */
  bool fit_keys_in_budget(int skin_time_steps, int skin_attr_steps, Progress &progress);
  /* Whether `chunk`, as its keys are now and placed by `tfm`, is far enough from
   * `camera` for linear curves (see can_use_linear_curves). */
  bool chunk_far_enough(const Chunk &chunk, const Transform &tfm, const Camera *camera) const;
  /* The bounds (radius included) of `chunk`'s keys at every motion step, in
   * the fur's object space, and the largest distance between its Catmull-Rom
   * curves and the lines through the same control points. False when the
   * chunk has no keys to measure. */
  static bool measure_chunk(const Chunk &chunk, BoundBox &r_bounds, float &r_deviation);
  /* The same at every placement of the chunk. */
  bool chunk_far_enough_everywhere(const Chunk &chunk, const Camera *camera) const;
  /* The ray visibility the fur's objects get at a placement: the fur's own, or
   * that object's. */
  uint fur_visibility_at(const Object *placement, const OwnSettings &own) const;
  /* Whether a colour is an object colour of the fur's own (`color`,
   * `instance_colors`) rather than one that takes the placement's. */
  static bool has_color(const float3 c)
  {
    return c.x >= 0.0f && c.y >= 0.0f && c.z >= 0.0f;
  }
  /* The fur's own object attributes in `own` (see OwnSettings::attributes). */
  const vector<ParamValue> &own_attributes(const OwnSettings &own) const;
  /* The object attributes of the fur's objects at a placement: the
   * placement's, each replaced by the fur's own of the same name, then the
   * fur's others. */
  vector<ParamValue> placement_attributes(const Object *placement, const OwnSettings &own) const;
  /* The objects that place the fur: the skin object and the instance objects
   * that hold its mesh, those some ray sees, without repeats. */
  vector<Object *> find_placements(vector<ustring> *r_names = nullptr,
                                   vector<OwnSettings> *r_own = nullptr) const;
  void build_chunks(Scene *scene, size_t num_placements);
  /* Frees each chunk's own BVH (a degradation ladder rung is taken). */
  void drop_chunk_bvhs();
  void clear_chunks(Scene *scene);

  /* The groom and its binding: read and bound once, then shared by every fur
   * that reads the same groom file with the same rest skin and topology (plan
   * item 5, copies of a character offset in time). Only the fur that made it
   * changes it, before it is shared. */
  std::shared_ptr<FurBinding> binding_ = std::make_shared<FurBinding>();
  bool groom_loaded_ = false;
  /* The binding came from another fur that read the same groom. */
  bool binding_shared_ = false;
  /* The groom was read from `filepath` (not given by the host). */
  bool groom_from_file_ = false;
  bool bound_ = false;
  /* Skin topology the groom was bound to. */
  size_t bound_num_verts_ = 0;
  size_t bound_num_triangles_ = 0;


  vector<Chunk> chunks_;
  /* Objects placing the fur at the last generate (see find_placements). */
  vector<Object *> placements_;
  /* The fur's own object attributes (set_attributes). */
  vector<ParamValue> attributes_;
  /* The fur's own object attributes per instance (set_instance_attributes). */
  vector<vector<ParamValue>> instance_attributes_;
  /* The name of the fur's objects at each placement. */
  vector<ustring> placement_names_;
  /* The fur's own settings at each placement. */
  vector<OwnSettings> placement_own_;
  /* Atomic: hosts read these from other threads while the fur is being made
   * (GafferBicycles' bicycles:queryFurs, which must not wait for the scene's
   * lock: it runs holding Python's lock, which a render thread logging
   * through a Python message handler waits for). */
  std::atomic<size_t> num_strands_rendered_ = 0;
  size_t num_strands_dropped_ = 0;
  std::atomic<size_t> num_times_made_ = 0;
  std::atomic<size_t> num_times_shader_followed_ = 0;
  bool make_when_tagged_ = false;
  /* Made again at the next procedural update when make_when_tagged_ is on. */
  bool need_make_ = true;
  /* The scene's hair shape when the fur was last made. */
  int made_hair_shape_ = -1;
  bool motion_keys_reduced_ = false;
  /* Hair Info outputs the fur's shader reads (Intercept, Length, Random), set
   * at each generate: only those are written. */
  bool need_intercept_ = false;
  bool need_length_ = false;
  bool need_random_ = false;
  bool linear_curves_ = false;
  size_t num_chunks_linear_ = 0;
  size_t num_strands_linear_ = 0;
  /* Strand LOD level: every (1 << lod_level_)th strand is rendered. */
  int lod_level_ = 0;
  size_t num_strands_lod_ = 0;
  /* Bytes of the curve key table that chunks emptied for a strand LOD step
   * held, set by fit_keys_in_budget (see ram_bytes_for_keys). */
  size_t table_bytes_freed_ = 0;
  bool host_data_released_ = false;
  size_t host_bytes_released_ = 0;
  bool keep_host_data_ = false;
  bool final_render_ = false;
  bool keys_released_before_bvh_ = false;
  size_t keys_bytes_released_before_bvh_ = 0;
  bool curve_key_table_dropped_ = false;
};

/* Releases the host data of every FurProcedural of a scene (see
 * FurProcedural::release_host_data) and returns the bytes freed. */
size_t fur_release_host_data(Scene *scene);
/* Plan item 6, slice 16: a fur chunk whose only change is its shaders
 * (FurProcedural::follow_shader: its used shaders and the curves' shader
 * index) keeps its BVH as it is: Embree's BVH holds nothing of a curve's
 * shader. Cycles refits a geometry's BVH at any change (an interactive
 * render's dynamic BVH), which on the ALab stoat's 3,936,441 strands took
 * 15 s of the 16 s a shader edit took to show. Only for chunks a
 * FurProcedural owns, with a BVH of their own and nothing else modified. */
bool fur_chunk_keeps_bvh(const Scene *scene, const Geometry *geom);
/* Whether any FurProcedural of the scene released its host data. */
bool fur_host_data_released(const Scene *scene);
/* Whether any FurProcedural of the scene freed its keys before the BVH build
 * since it was last made. */
bool fur_keys_released_before_bvh(const Scene *scene);
/* Tells every FurProcedural of a scene that the curve key table was freed
 * (the degradation ladder after keys were freed before the BVH build), so its
 * estimate of the room its keys need counts the table from nothing. */
void fur_note_curve_key_table_dropped(Scene *scene);
/* Tells every FurProcedural of a scene whether it renders in a final render
 * (see FurProcedural::set_final_render). */
void fur_set_final_render(Scene *scene, bool final_render);
/* Frees the keys of every FurProcedural of a scene that Embree reads from the
 * curve key table, before the BVH build (see
 * FurProcedural::release_keys_before_bvh), and returns the bytes freed. */
size_t fur_release_keys_before_bvh(Scene *scene);

/* Degradation ladder over every FurProcedural of a scene: whether any can still
 * drop to 2 motion keys, and dropping them all. */
bool fur_can_reduce_motion_keys(const Scene *scene);
bool fur_reduce_motion_keys(Scene *scene);
bool fur_motion_keys_reduced(const Scene *scene);
/* The same for linear curves beyond a camera distance. */
bool fur_can_use_linear_curves(const Scene *scene);
bool fur_use_linear_curves(Scene *scene);
bool fur_linear_curves_used(const Scene *scene);
/* Plan item 0: the rungs that change the picture are opt-in. 2 motion keys
 * only with BICYCLES_LADDER_MOTION_KEYS=1, linear curves only with
 * BICYCLES_LADDER_LINEAR_CURVES=1 (strand LOD only with
 * BICYCLES_STRAND_LOD_KEEP below 1). */
bool fur_ladder_motion_keys_allowed();
bool fur_ladder_linear_curves_allowed();
/* What a render that runs out of memory with no rung left adds to its error. */
std::string fur_ladder_kept_picture_note();
/* Most pixels linear curves may sit from the Catmull-Rom curves they replace:
 * BICYCLES_LINEAR_CURVE_PIXELS, 0.5 by default; 0 turns the rung off. 0 unless
 * BICYCLES_LADDER_LINEAR_CURVES=1. */
float fur_linear_curve_pixels();
/* The same for strand LOD. */
bool fur_can_use_strand_lod(const Scene *scene);
bool fur_use_strand_lod(Scene *scene);
bool fur_strand_lod_used(const Scene *scene);
/* Strand LOD levels the degradation ladder may take, from
 * BICYCLES_STRAND_LOD_KEEP, the smallest fraction of a fur's strands it may
 * keep: 1 (the default) takes none, so the rung is off; 0.5 one level (every
 * second strand), 0.25 two (every fourth), and so on to 8 levels (every 256th
 * strand). A value that is not a number above 0 and at most 1 warns and turns
 * the rung off. */
int fur_strand_lod_max_level();
/* Groom files read by every fur of this process (plan item 5: copies of a
 * character share one read). */
size_t fur_num_groom_reads();

CCL_NAMESPACE_END
