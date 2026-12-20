/* SPDX-FileCopyrightText: 2011-2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#pragma once

#include "scene/geometry.h"

CCL_NAMESPACE_BEGIN

struct KernelCurveSegment;

class Hair : public Geometry {
 public:
  NODE_DECLARE

  /* Hair Curve */
  struct Curve {
    int first_key;
    int num_keys;

    int num_segments() const
    {
      return num_keys - 1;
    }

    void bounds_grow(const int k,
                     const packed_float3 *curve_keys,
                     const float *curve_radius,
                     BoundBox &bounds) const;
    void bounds_grow(const int k, const float4 *keys, BoundBox &bounds) const;
    void bounds_grow(const float4 keys[4], BoundBox &bounds) const;
    void bounds_grow(const int k,
                     const packed_float3 *curve_keys,
                     const float *curve_radius,
                     const Transform &aligned_space,
                     BoundBox &bounds) const;

    void motion_keys(const Attribute *attr_P,
                     const Attribute *attr_R,
                     const size_t num_steps,
                     const float time,
                     size_t k0,
                     size_t k1,
                     float4 r_keys[2]) const;
    void cardinal_motion_keys(const Attribute *attr_P,
                              const Attribute *attr_R,
                              const size_t num_steps,
                              const float time,
                              size_t k0,
                              size_t k1,
                              size_t k2,
                              size_t k3,
                              float4 r_keys[4]) const;

    void keys_for_step(const Attribute *attr_P,
                       const Attribute *attr_R,
                       const size_t step,
                       size_t k0,
                       size_t k1,
                       float4 r_keys[2]) const;
    void cardinal_keys_for_step(const Attribute *attr_P,
                                const Attribute *attr_R,
                                const size_t step,
                                size_t k0,
                                size_t k1,
                                size_t k2,
                                size_t k3,
                                float4 r_keys[4]) const;
  };

  NODE_SOCKET_API_ARRAY(array<int>, curve_first_key)
  NODE_SOCKET_API_ARRAY(array<int>, curve_shader)

  /* BVH */
  size_t curve_segment_offset;
  CurveShapeType curve_shape;

  /* Bicycles (plan item 3): this hair's keys (position and radius, every
   * motion step one after the other, the centre step first) in the device's
   * curve key table, when the scene update filled that table before building
   * the BVHs; null otherwise. Embree shares them instead of copying them into
   * vertex buffers of its own (Catmull-Rom curves and ribbons padded, see
   * `pad_device_keys`). `embree_shared_keys` is what
   * the last BVH built over this hair shares (null when it copied), so the
   * geometry manager can rebuild a BVH whose table moved. */
  const float4 *device_keys = nullptr;
  const float4 *embree_shared_keys = nullptr;

  /* Bicycles (plan item 3): Catmull-Rom curves and ribbons lay out their keys
   * in the device tables as Embree reads them, with each curve's first and
   * last key written twice (Embree's extra control points), so Embree can
   * share the curve key table for them too. Every table indexed by curve key
   * (the keys at every motion step, and per-key attributes) takes this layout,
   * and the kernel's curves, which index them all through their first key and
   * the object's key count, point past each curve's first extra key: the
   * kernel never reads the extra keys and needs no change. Set by the
   * geometry manager when the BVH is Embree's and sharing is on. */
  bool pad_device_keys = false;

  /* Bicycles (plan item 4): the host copy of this hair's keys (position and
   * radius at every motion step) was freed after the scene update packed them
   * into the curve key table and before the BVH build, which reads them there
   * (`FurProcedural::release_keys_before_bvh`). The attributes keep their size
   * and motion steps but hold no data; the bounds computed before stay. */
  bool host_keys_released = false;
  /* Bicycles (plan item 6, slice 16): set at the start of a geometry update
   * for a fur chunk whose only change is its shaders (fur_chunk_keeps_bvh),
   * read before the attribute tables are filled (filling them marks every
   * attribute modified): its BVH is kept. */
  bool keep_bvh_for_shaders = false;

  /* Keys of one motion step in the device tables: with the extra keys when
   * padded. */
  size_t num_device_keys() const
  {
    return pad_device_keys ? num_keys() + 2 * num_curves() : num_keys();
  }

  /* Where curve `i`'s first key sits in the device tables. */
  int device_first_key(const size_t i) const
  {
    return pad_device_keys ? curve_first_key[i] + int(2 * i + 1) : curve_first_key[i];
  }

  /* Constructor/Destructor */
  Hair();
  ~Hair() override;

  /* Geometry */
  void clear(bool preserve_shaders = false) override;

  void resize_curves(const int numcurves, const int numkeys);

  void copy_center_to_motion_step(const int motion_step);

  void compute_bounds() override;
  void apply_transform(const Transform &tfm, const bool apply_to_motion) override;

  /* Curves */
  Curve get_curve(const size_t i) const
  {
    const int first = curve_first_key[i];
    const int next_first = (i + 1 < curve_first_key.size()) ? curve_first_key[i + 1] : num_keys();

    Curve curve = {first, next_first - first};
    return curve;
  }

  size_t num_keys() const
  {
    const Attribute *attr = attributes.find(ATTR_STD_POSITION);
    return attr ? attr->size : 0;
  }

  size_t num_curves() const
  {
    return curve_first_key.size();
  }

  size_t num_segments() const
  {
    return num_keys() - curve_first_key.size();
  }

  bool is_traceable() const
  {
    return num_segments() > 0;
  }

  /* UDIM */
  void get_uv_tiles(ustring map, unordered_set<int> &tiles) override;

  /* BVH */
  void pack_curves(Scene *scene, KernelCurve *curve, KernelCurveSegment *curve_segments);

  PrimitiveType primitive_type() const override;

  /* Attributes */
  bool need_shadow_transparency() const;
  bool need_update_shadow_transparency() const;
  bool update_shadow_transparency(Device *device, Scene *scene, Progress &progress);

 private:
  void add_builtin_attributes();
};

/* Bicycles (plan item 3): whether Embree may read curves' keys from the
 * device's curve key table (`BICYCLES_EMBREE_SHARE_KEYS`, on unless 0). */
bool embree_share_curve_keys_enabled();

CCL_NAMESPACE_END
