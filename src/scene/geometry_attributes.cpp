/* SPDX-FileCopyrightText: 2011-2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "bvh/bvh.h"

#include "device/device.h"

#include "scene/attribute.h"
#include "scene/camera.h"
#include "scene/geometry.h"
#include "scene/hair.h"
#include "scene/light.h"
#include "scene/mesh.h"
#include "scene/object.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_nodes.h"

#include "util/progress.h"
#include "util/tbb.h"

CCL_NAMESPACE_BEGIN

bool Geometry::need_attribute(const Scene *scene, AttributeStandard std)
{
  if (std == ATTR_STD_NONE) {
    return false;
  }

  if (scene->need_global_attribute(std)) {
    return true;
  }

  for (Node *node : used_shaders) {
    Shader *shader = static_cast<Shader *>(node);
    if (shader->attributes.find(std)) {
      return true;
    }
  }

  return false;
}

bool Geometry::need_attribute(Scene *scene, ustring name)
{
  if (name.empty()) {
    return false;
  }

  for (const Shader *shader : scene->shaders) {
    if (shader->global_attributes.find(name)) {
      return true;
    }
  }

  for (Node *node : used_shaders) {
    Shader *shader = static_cast<Shader *>(node);
    if (shader->attributes.find(name)) {
      return true;
    }
  }

  return false;
}

AttributeRequestSet Geometry::needed_attributes()
{
  AttributeRequestSet result;

  for (Node *node : used_shaders) {
    Shader *shader = static_cast<Shader *>(node);
    result.add(shader->attributes);
  }

  return result;
}

bool Geometry::has_voxel_attributes() const
{
  for (const Attribute &attr : attributes.attributes) {
    if (attr.element & ATTR_ELEMENT_VOXEL) {
      return true;
    }
  }

  return false;
}

/* Generate a normal attribute map entry from an attribute descriptor. */
static void emit_attribute_map_entry(AttributeMap *attr_map,
                                     const size_t index,
                                     const uint64_t id,
                                     const TypeDesc type,
                                     const AttributeDescriptor &desc)
{
  attr_map[index].id = id;
  attr_map[index].element = desc.element;
  attr_map[index].offset = as_uint(desc.offset);

  if (type == TypeFloat) {
    attr_map[index].type = NODE_ATTR_FLOAT;
  }
  else if (type == TypeMatrix) {
    attr_map[index].type = NODE_ATTR_MATRIX;
  }
  else if (type == TypeFloat2) {
    attr_map[index].type = NODE_ATTR_FLOAT2;
  }
  else if (type == TypeFloat4) {
    attr_map[index].type = NODE_ATTR_FLOAT4;
  }
  else if (type == TypeRGBA) {
    attr_map[index].type = NODE_ATTR_RGBA;
  }
  else {
    attr_map[index].type = NODE_ATTR_FLOAT3;
  }
}

/* Generate an attribute map end marker, optionally including a link to another map.
 * Links are used to connect object attribute maps to mesh attribute maps. */
static void emit_attribute_map_terminator(AttributeMap *attr_map,
                                          const size_t index,
                                          const bool chain,
                                          const uint chain_link)
{
  for (int j = 0; j < ATTR_PRIM_TYPES; j++) {
    attr_map[index + j].id = ATTR_STD_NONE;
    attr_map[index + j].element = chain;                     /* link is valid flag */
    attr_map[index + j].offset = chain ? chain_link + j : 0; /* link to the correct sub-entry */
    attr_map[index + j].type = 0;
  }
}

/* Generate all necessary attribute map entries from the attribute request. */
static void emit_attribute_mapping(AttributeMap *attr_map,
                                   const size_t index,
                                   const uint64_t id,
                                   AttributeRequest &req)
{
  emit_attribute_map_entry(attr_map, index, id, req.type, req.desc);
}

void GeometryManager::update_svm_attributes(Device * /*unused*/,
                                            DeviceScene *dscene,
                                            Scene *scene,
                                            vector<AttributeRequestSet> &geom_attributes,
                                            vector<AttributeRequestSet> &object_attributes)
{
  /* for SVM, the attributes_map table is used to lookup the offset of an
   * attribute, based on a unique shader attribute id. */
  const bool use_osl = scene->shader_manager->use_osl();

  /* compute array stride */
  size_t attr_map_size = 0;

  for (size_t i = 0; i < scene->geometry.size(); i++) {
    Geometry *geom = scene->geometry[i];
    geom->attr_map_offset = attr_map_size;

    size_t attr_count = 0;
    if (use_osl) {
      for (const AttributeRequest &req : geom_attributes[i].requests) {
        if (req.std != ATTR_STD_NONE &&
            scene->shader_manager->get_attribute_id(req.std) != (uint64_t)req.std)
        {
          attr_count += 2;
        }
        else {
          attr_count += 1;
        }
      }
    }
    else {
      attr_count = geom_attributes[i].size();
    }

    attr_map_size += (attr_count + 1) * ATTR_PRIM_TYPES;
  }

  for (size_t i = 0; i < scene->objects.size(); i++) {
    Object *object = scene->objects[i];

    /* only allocate a table for the object if it actually has attributes */
    if (object_attributes[i].size() == 0) {
      object->attr_map_offset = 0;
    }
    else {
      object->attr_map_offset = attr_map_size;
      attr_map_size += (object_attributes[i].size() + 1) * ATTR_PRIM_TYPES;
    }
  }

  if (attr_map_size == 0) {
    return;
  }

  if ((attr_map_size == dscene->attributes_map.size()) && !dscene->attributes_map.need_realloc()) {
    return;
  }

  /* create attribute map */
  AttributeMap *attr_map = dscene->attributes_map.alloc(attr_map_size);
  memset(attr_map, 0, dscene->attributes_map.size() * sizeof(*attr_map));

  for (size_t i = 0; i < scene->geometry.size(); i++) {
    Geometry *geom = scene->geometry[i];
    AttributeRequestSet &attributes = geom_attributes[i];

    /* set geometry attributes */
    size_t index = geom->attr_map_offset;

    for (AttributeRequest &req : attributes.requests) {
      uint64_t id;
      if (req.std == ATTR_STD_NONE) {
        id = scene->shader_manager->get_attribute_id(req.name);
      }
      else {
        id = scene->shader_manager->get_attribute_id(req.std);
      }

      emit_attribute_mapping(attr_map, index, id, req);
      index += ATTR_PRIM_TYPES;

      if (use_osl) {
        /* Some standard attributes are explicitly referenced via their standard ID, so add those
         * again in case they were added under a different attribute ID. */
        if (req.std != ATTR_STD_NONE && id != (uint64_t)req.std) {
          emit_attribute_mapping(attr_map, index, (uint64_t)req.std, req);
          index += ATTR_PRIM_TYPES;
        }
      }
    }

    emit_attribute_map_terminator(attr_map, index, false, 0);
  }

  for (size_t i = 0; i < scene->objects.size(); i++) {
    Object *object = scene->objects[i];
    AttributeRequestSet &attributes = object_attributes[i];

    /* set object attributes */
    if (attributes.size() > 0) {
      size_t index = object->attr_map_offset;

      for (AttributeRequest &req : attributes.requests) {
        uint64_t id;
        if (req.std == ATTR_STD_NONE) {
          id = scene->shader_manager->get_attribute_id(req.name);
        }
        else {
          id = scene->shader_manager->get_attribute_id(req.std);
        }

        emit_attribute_mapping(attr_map, index, id, req);
        index += ATTR_PRIM_TYPES;
      }

      emit_attribute_map_terminator(attr_map, index, true, object->geometry->attr_map_offset);
    }
  }

  /* copy to device */
  dscene->attributes_map.copy_to_device();
}

template<typename T> struct AttributeTableEntry {
  device_vector<T> &data;
  size_t offset;
  size_t size;

  void reserve(const size_t attr_size)
  {
    size += attr_size;
  }

  /* Templated on U since we'll want to assign float3 values to a packed_float3 device_vector. */
  template<typename U> size_t add(const U *attr_data, const size_t attr_size, const bool modified)
  {
    assert(data.size() >= offset + attr_size);
    size_t start_offset = offset;
    if (modified) {
      for (size_t k = 0; k < attr_size; k++) {
        data[offset + k] = attr_data[k];
      }
      data.tag_modified();
    }
    offset += attr_size;
    return start_offset;
  }

  /* Bicycles (plan item 3): as add(), one motion step of a padded hair's
   * per-key data, each curve's first and last value written twice, as
   * Embree's extra control points (`Hair::pad_device_keys`). */
  template<typename U>
  size_t add_padded(const U *attr_data, const Hair *hair, const bool modified)
  {
    const size_t attr_size = hair->num_device_keys();
    assert(data.size() >= offset + attr_size);
    const size_t start_offset = offset;
    if (modified) {
      T *dst = data.data() + offset;
      const size_t num_curves = hair->num_curves();
      parallel_for(blocked_range<size_t>(0, num_curves, 4096), [&](const blocked_range<size_t> &r) {
        for (size_t i = r.begin(); i < r.end(); i++) {
          const Hair::Curve c = hair->get_curve(i);
          if (c.num_keys <= 0) {
            continue;
          }
          T *d = dst + c.first_key + 2 * i;
          d[0] = attr_data[c.first_key];
          for (int k = 0; k < c.num_keys; k++) {
            d[k + 1] = attr_data[c.first_key + k];
          }
          d[c.num_keys + 1] = attr_data[c.first_key + c.num_keys - 1];
        }
      });
      data.tag_modified();
    }
    offset += attr_size;
    return start_offset;
  }

  /* add() or add_padded(), as the hair's layout asks; `padded_hair` null for
   * every other element. */
  template<typename U>
  size_t add_elements(const U *attr_data,
                      const size_t attr_size,
                      const bool modified,
                      const Hair *padded_hair)
  {
    return padded_hair ? add_padded(attr_data, padded_hair, modified) :
                         add(attr_data, attr_size, modified);
  }

  void alloc()
  {
    data.alloc(size);
  }
};

/* The padded hair whose per-key data this attribute is, or null when the
 * attribute keeps the host's layout. */
static const Hair *padded_curve_key_hair(const Geometry *geom, const AttributeElement element)
{
  if (geom->is_hair() && (element & ATTR_ELEMENT_CURVE_KEY) &&
      static_cast<const Hair *>(geom)->pad_device_keys)
  {
    return static_cast<const Hair *>(geom);
  }
  return nullptr;
}

class AttributeTableBuilder {
 public:
  /* Bicycles: hairs whose keys, freed before the BVH build, the table no
   * longer holds where they were packed (see add_position_radius). */
  size_t num_keys_lost = 0;

  AttributeTableBuilder(DeviceScene *dscene)
      : attr_float{dscene->attributes_float, 0, 0},
        attr_float2{dscene->attributes_float2, 0, 0},
        attr_float3{dscene->attributes_float3, 0, 0},
        attr_float4{dscene->attributes_float4, 0, 0},
        attr_uchar4{dscene->attributes_uchar4, 0, 0},
        attr_normal{dscene->attributes_normal, 0, 0},
        tri_verts{dscene->tri_verts, 0, 0},
        curve_keys{dscene->curve_keys, 0, 0},
        points{dscene->points, 0, 0}
  {
  }

  AttributeTableEntry<float> attr_float;
  AttributeTableEntry<float2> attr_float2;
  AttributeTableEntry<packed_float3> attr_float3;
  AttributeTableEntry<float4> attr_float4;
  AttributeTableEntry<uchar4> attr_uchar4;
  AttributeTableEntry<packed_normal> attr_normal;

  /* Positions in dedicated arrays, gives better BVH2 performance. */
  AttributeTableEntry<packed_float3> tri_verts;
  AttributeTableEntry<float4> curve_keys;
  AttributeTableEntry<float4> points;

  void add(Geometry *geom,
           Attribute *mattr,
           AttributePrimitive prim,
           TypeDesc &type,
           AttributeDescriptor &desc)
  {
    if (mattr == nullptr) {
      /* attribute not found */
      desc.element = ATTR_ELEMENT_NONE;
      desc.offset = 0;
      return;
    }

    /* For hair and pointcloud, pack combined position + radius as float4. */
    if (mattr->std == ATTR_STD_POSITION && (geom->is_hair() || geom->is_pointcloud())) {
      add_position_radius(geom, mattr, type, desc);
      return;
    }
    if (mattr->std == ATTR_STD_RADIUS && (geom->is_hair() || geom->is_pointcloud())) {
      desc.element = ATTR_ELEMENT_NONE;
      desc.offset = 0;
      return;
    }

    /* Store element and type. */
    desc.element = mattr->element;
    type = mattr->type;

    /* Store attribute data in arrays, including possible motion steps. */
    const size_t per_step = Attribute::element_size(geom, mattr->element, prim);
    const Hair *padded = padded_curve_key_hair(geom, mattr->element);
    const int num_motion = mattr->motion.size();

    const AttributeElement &element = desc.element;
    int &offset = desc.offset;

    if (mattr->element & ATTR_ELEMENT_VOXEL) {
      /* store slot in offset value */
      const ImageHandle &handle = mattr->data_voxel();
      offset = handle.kernel_id();
    }
    else if (mattr->element & ATTR_ELEMENT_IS_BYTE) {
      offset = attr_uchar4.add_elements(mattr->data<uchar4>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        attr_uchar4.add_elements(mattr->data<uchar4>(step), per_step, mattr->modified, padded);
      }
    }
    else if (mattr->element & ATTR_ELEMENT_IS_NORMAL) {
      offset = attr_normal.add_elements(mattr->data<packed_normal>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        attr_normal.add_elements(mattr->data<packed_normal>(step), per_step, mattr->modified, padded);
      }
    }
    else if (mattr->type == TypeFloat) {
      offset = attr_float.add_elements(mattr->data<float>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        attr_float.add_elements(mattr->data<float>(step), per_step, mattr->modified, padded);
      }
    }
    else if (mattr->type == TypeFloat2) {
      offset = attr_float2.add_elements(mattr->data<float2>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        attr_float2.add_elements(mattr->data<float2>(step), per_step, mattr->modified, padded);
      }
    }
    else if (mattr->type == TypeMatrix) {
      offset = attr_float4.add(
          (const float4 *)mattr->data<Transform>(), per_step * 3, mattr->modified);
      for (int step = 1; step <= num_motion; step++) {
        attr_float4.add(
            (const float4 *)mattr->data<Transform>(step), per_step * 3, mattr->modified);
      }
    }
    else if (mattr->type == TypeFloat4 || mattr->type == TypeRGBA) {
      offset = attr_float4.add_elements(mattr->data<float4>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        attr_float4.add_elements(mattr->data<float4>(step), per_step, mattr->modified, padded);
      }
    }
    else {
      AttributeTableEntry<packed_float3> &table = (mattr->std == ATTR_STD_POSITION) ? tri_verts :
                                                                                      attr_float3;
      offset = table.add_elements(mattr->data<packed_float3>(), per_step, mattr->modified, padded);
      for (int step = 1; step <= num_motion; step++) {
        table.add_elements(mattr->data<packed_float3>(step), per_step, mattr->modified, padded);
      }
    }

    /* Primitive index is global, not per object, so we sneak a correction
     * for that in here. Vertex index is per object. */
    if (geom->is_mesh() || geom->is_volume()) {
      Mesh *mesh = static_cast<Mesh *>(geom);
      if (element & ATTR_ELEMENT_FACE) {
        offset -= mesh->prim_offset;
      }
      else if (element & ATTR_ELEMENT_CORNER) {
        offset -= 3 * mesh->prim_offset;
      }
    }
    else if (geom->is_hair()) {
      Hair *hair = static_cast<Hair *>(geom);
      if (element & ATTR_ELEMENT_CURVE) {
        offset -= hair->prim_offset;
      }
    }
    else if (geom->is_pointcloud()) {
      if (element & ATTR_ELEMENT_VERTEX) {
        offset -= geom->prim_offset;
      }
    }
  }

  void reserve(Geometry *geom, Attribute *mattr, AttributePrimitive prim)
  {
    if (mattr == nullptr) {
      return;
    }

    /* Must match the number of steps written by add(), which is derived from
     * the attribute's own stored motion steps rather than geom->get_motion_steps(). */
    const int steps = mattr->num_motion_steps();
    const Hair *padded = padded_curve_key_hair(geom, mattr->element);
    const size_t size = (padded ? padded->num_device_keys() :
                                  Attribute::element_size(geom, mattr->element, prim)) *
                        steps;

    if (mattr->element & ATTR_ELEMENT_VOXEL) {
      /* pass */
    }
    else if (mattr->element & ATTR_ELEMENT_IS_BYTE) {
      attr_uchar4.reserve(size);
    }
    else if (mattr->element & ATTR_ELEMENT_IS_NORMAL) {
      attr_normal.reserve(size);
    }
    else if (mattr->type == TypeFloat) {
      attr_float.reserve(size);
    }
    else if (mattr->type == TypeFloat2) {
      attr_float2.reserve(size);
    }
    else if (mattr->type == TypeMatrix) {
      attr_float4.reserve(size * 3);
    }
    else if (mattr->type == TypeFloat4 || mattr->type == TypeRGBA) {
      attr_float4.reserve(size);
    }
    else {
      AttributeTableEntry<packed_float3> &table = (mattr->std == ATTR_STD_POSITION) ? tri_verts :
                                                                                      attr_float3;
      table.reserve(size);
    }
  }

  /* Pack combined position + radius for hair and point cloud. */
  void add_position_radius(Geometry *geom,
                           Attribute *attr_P,
                           TypeDesc &type,
                           AttributeDescriptor &desc)
  {
    Attribute *attr_R = geom->attributes.find(ATTR_STD_RADIUS);
    const Hair *padded = padded_curve_key_hair(geom, attr_P->element);
    const size_t base_size = padded ? padded->num_device_keys() : attr_P->size;
    const int steps = attr_P->has_motion() ? geom->get_motion_steps() : 1;
    const size_t total_size = base_size * steps;

    desc.element = attr_P->element;
    type = TypeFloat4;

    int &offset = desc.offset;
    bool modified = attr_P->modified || attr_R->modified;
    AttributeTableEntry<float4> &table = geom->is_hair() ? curve_keys : points;
    /* Bicycles (plan item 4): a fur's keys freed before the BVH build are in
     * the table already, where they were packed (filling the tables again
     * keeps them in place): there is nothing to pack them from. Should the
     * table have moved after all, they are lost, and the update stops with an
     * error rather than render garbage. */
    if (geom->is_hair() && static_cast<Hair *>(geom)->host_keys_released) {
      modified = false;
      if (static_cast<Hair *>(geom)->device_keys != table.data.data() + table.offset) {
        num_keys_lost++;
      }
    }

    /* Bicycles: pack position and radius straight into the device table. The
     * previous code built a temporary copy of every key at every motion step
     * first, and did so even when nothing had changed. */
    assert(table.data.size() >= table.offset + total_size);
    offset = table.offset;
    if (modified) {
      float4 *dst = table.data.data() + table.offset;
      for (int step = 0; step < steps; step++) {
        const packed_float3 *P = attr_P->data<packed_float3>(step);
        const float *R = attr_R->data<float>(step);
        float4 *dst_step = dst + size_t(step) * base_size;
        if (padded) {
          /* Each curve's first and last key twice, as Embree's Catmull-Rom
           * curves read them (`Hair::pad_device_keys`). */
          parallel_for(blocked_range<size_t>(0, padded->num_curves(), 4096),
                       [&](const blocked_range<size_t> &range) {
                         for (size_t i = range.begin(); i < range.end(); i++) {
                           const Hair::Curve c = padded->get_curve(i);
                           if (c.num_keys <= 0) {
                             continue;
                           }
                           float4 *d = dst_step + c.first_key + 2 * i;
                           for (int k = 0; k < c.num_keys; k++) {
                             d[k + 1] = make_float4(P[c.first_key + k], R[c.first_key + k]);
                           }
                           d[0] = d[1];
                           d[c.num_keys + 1] = d[c.num_keys];
                         }
                       });
          continue;
        }
        parallel_for(blocked_range<size_t>(0, base_size, 65536),
                     [&](const blocked_range<size_t> &range) {
                       for (size_t i = range.begin(); i < range.end(); i++) {
                         dst_step[i] = make_float4(P[i], R[i]);
                       }
                     });
      }
      table.data.tag_modified();
    }
    table.offset += total_size;

    /* Bicycles: where this hair's keys sit in the table, for Embree to share. */
    if (geom->is_hair()) {
      static_cast<Hair *>(geom)->device_keys = table.data.data() + offset;
    }

    /* Pointcloud uses global primitive index. */
    if (geom->is_pointcloud()) {
      offset -= geom->prim_offset;
    }
  }

  void reserve_position_radius(Geometry *geom, Attribute *attr_P)
  {
    const int steps = attr_P->has_motion() ? geom->get_motion_steps() : 1;
    const Hair *padded = padded_curve_key_hair(geom, attr_P->element);
    const size_t total_size = (padded ? padded->num_device_keys() : attr_P->size) * steps;
    AttributeTableEntry<float4> &table = geom->is_hair() ? curve_keys : points;
    table.reserve(total_size);
  }

  void alloc()
  {
    attr_float.alloc();
    attr_float2.alloc();
    attr_float3.alloc();
    attr_float4.alloc();
    attr_uchar4.alloc();
    attr_normal.alloc();
    tri_verts.alloc();
    curve_keys.alloc();
    points.alloc();
  }

  void copy_to_device_if_modified()
  {
    attr_float.data.copy_to_device_if_modified();
    attr_float2.data.copy_to_device_if_modified();
    attr_float3.data.copy_to_device_if_modified();
    attr_float4.data.copy_to_device_if_modified();
    attr_uchar4.data.copy_to_device_if_modified();
    attr_normal.data.copy_to_device_if_modified();
    tri_verts.data.copy_to_device_if_modified();
    curve_keys.data.copy_to_device_if_modified();
    points.data.copy_to_device_if_modified();
  }
};

void GeometryManager::device_update_attributes(Device *device,
                                               DeviceScene *dscene,
                                               Scene *scene,
                                               Progress &progress)
{
  progress.set_status("Updating Mesh", "Computing attributes");

  /* gather per mesh requested attributes. as meshes may have multiple
   * shaders assigned, this merges the requested attributes that have
   * been set per shader by the shader manager */
  vector<AttributeRequestSet> geom_attributes(scene->geometry.size());
  AttributeRequestSet global_attributes;
  scene->need_global_attributes(global_attributes);

  for (size_t i = 0; i < scene->geometry.size(); i++) {
    Geometry *geom = scene->geometry[i];

    geom->index = i;
    geom_attributes[i].add(global_attributes);

    for (Node *node : geom->get_used_shaders()) {
      Shader *shader = static_cast<Shader *>(node);
      geom_attributes[i].add(shader->attributes);
    }

    for (const Attribute &attr : geom->attributes.attributes) {
      switch (attr.std) {
        case ATTR_STD_POSITION:
        case ATTR_STD_VERTEX_NORMAL:
        case ATTR_STD_CORNER_NORMAL:
        case ATTR_STD_SHADOW_TRANSPARENCY:
          geom_attributes[i].add(attr.std);
          break;
        default:
          break;
      }
    }
  }

  /* convert object attributes to use the same data structures as geometry ones */
  vector<AttributeRequestSet> object_attributes(scene->objects.size());
  vector<AttributeSet> object_attribute_values;

  object_attribute_values.reserve(scene->objects.size());

  for (size_t i = 0; i < scene->objects.size(); i++) {
    Object *object = scene->objects[i];
    Geometry *geom = object->geometry;
    const size_t geom_idx = geom->index;

    assert(geom_idx < scene->geometry.size() && scene->geometry[geom_idx] == geom);

    object_attribute_values.push_back(AttributeSet(geom, ATTR_PRIM_GEOMETRY));

    AttributeRequestSet &geom_requests = geom_attributes[geom_idx];
    AttributeRequestSet &attributes = object_attributes[i];
    AttributeSet &values = object_attribute_values[i];

    for (size_t j = 0; j < object->attributes.size(); j++) {
      const ParamValue &param = object->attributes[j];

      /* Bicycles: a parameter without a name (a default constructed ParamValue from a
       * host) matched the unnamed standard attribute requests, was given attribute id
       * 0 (ATTR_STD_NONE) in OSL, and so ended the object's attribute map early: the
       * kernel then read curve keys at ATTR_STD_NOT_FOUND and crashed. */
      if (param.name().empty()) {
        continue;
      }

      /* add attributes that are requested and not already handled by the mesh */
      if (geom_requests.find(param.name()) && !geom->attributes.find(param.name())) {
        attributes.add(param.name());

        Attribute *attr = values.add(param.name(), param.type(), ATTR_ELEMENT_OBJECT);
        assert(param.nvalues() == attr->size);
        memcpy(attr->data_for_write(), param.data(), param.datasize());
      }
    }
  }

  /* mesh attribute are stored in a single array per data type. here we fill
   * those arrays, and set the offset and element type to create attribute
   * maps next */

  /* Pre-allocate attributes to avoid arrays re-allocation which would
   * take 2x of overall attribute memory usage.
   */
  AttributeTableBuilder builder(dscene);

  for (size_t i = 0; i < scene->geometry.size(); i++) {
    Geometry *geom = scene->geometry[i];
    AttributeRequestSet &attributes = geom_attributes[i];
    for (AttributeRequest &req : attributes.requests) {
      Attribute *attr = geom->attributes.find(req);
      if (attr && (geom->is_hair() || geom->is_pointcloud())) {
        /* Special cases for packed position + radius. */
        if (attr->std == ATTR_STD_POSITION) {
          builder.reserve_position_radius(geom, attr);
          continue;
        }
        if (attr->std == ATTR_STD_RADIUS) {
          continue;
        }
      }
      builder.reserve(geom, attr, ATTR_PRIM_GEOMETRY);
    }
  }

  for (size_t i = 0; i < scene->objects.size(); i++) {
    Object *object = scene->objects[i];

    for (Attribute &attr : object_attribute_values[i].attributes) {
      builder.reserve(object->geometry, &attr, ATTR_PRIM_GEOMETRY);
    }
  }

  builder.alloc();

  /* The order of those flags needs to match that of AttrKernelDataType. */
  const bool attributes_need_realloc[AttrKernelDataType::NUM] = {
      dscene->attributes_float.need_realloc(),
      dscene->attributes_float2.need_realloc(),
      dscene->attributes_float3.need_realloc(),
      dscene->attributes_float4.need_realloc(),
      dscene->attributes_uchar4.need_realloc(),
      dscene->attributes_normal.need_realloc(),
  };

  /* Fill in attributes. */
  for (size_t i = 0; i < scene->geometry.size(); i++) {
    Geometry *geom = scene->geometry[i];
    AttributeRequestSet &attributes = geom_attributes[i];

    /* todo: we now store std and name attributes from requests even if
     * they actually refer to the same mesh attributes, optimize */
    for (AttributeRequest &req : attributes.requests) {
      Attribute *attr = geom->attributes.find(req);

      if (attr) {
        /* force a copy if we need to reallocate all the data */
        attr->modified |= attributes_need_realloc[Attribute::kernel_type(*attr)];
      }

      builder.add(geom, attr, ATTR_PRIM_GEOMETRY, req.type, req.desc);

      if (progress.get_cancel()) {
        return;
      }
    }
  }

  for (size_t i = 0; i < scene->objects.size(); i++) {
    Object *object = scene->objects[i];
    AttributeRequestSet &attributes = object_attributes[i];
    AttributeSet &values = object_attribute_values[i];

    for (AttributeRequest &req : attributes.requests) {
      Attribute *attr = values.find(req);

      if (attr) {
        attr->modified |= attributes_need_realloc[Attribute::kernel_type(*attr)];
      }

      builder.add(object->geometry, attr, ATTR_PRIM_GEOMETRY, req.type, req.desc);

      if (progress.get_cancel()) {
        return;
      }
    }
  }

  if (builder.num_keys_lost > 0) {
    progress.set_error(string_printf(
        "Bicycles: the curve key table moved after the keys of %zu fur chunks were freed before "
        "the BVH build; they cannot be packed again (render again with "
        "BICYCLES_KEEP_FUR_HOST_DATA=1)",
        builder.num_keys_lost));
    return;
  }

  /* create attribute lookup maps */
  if (scene->shader_manager->use_osl()) {
    update_osl_globals(device, scene);
  }

  update_svm_attributes(device, dscene, scene, geom_attributes, object_attributes);

  if (progress.get_cancel()) {
    return;
  }

  /* copy to device */
  progress.set_status("Updating Mesh", "Copying Attributes to device");

  builder.copy_to_device_if_modified();

  if (progress.get_cancel()) {
    return;
  }

  /* After mesh attributes and patch tables have been copied to device memory,
   * we need to update offsets in the objects. */
  scene->object_manager->device_update_geom_offsets(device, dscene, scene);
}

CCL_NAMESPACE_END
