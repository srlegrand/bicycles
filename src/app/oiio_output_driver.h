/* SPDX-FileCopyrightText: 2021-2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include <functional>
#include <utility>

#include "session/output_driver.h"

#include "util/string.h"
#include "util/vector.h"

CCL_NAMESPACE_BEGIN

class OIIOOutputDriver : public OutputDriver {
 public:
  using LogFunction = std::function<void(const string &)>;

  OIIOOutputDriver(const string_view filepath, const string_view pass, LogFunction log);
  ~OIIOOutputDriver() override;

  void write_render_tile(const Tile &tile) override;

  /* Bicycles: name and value pairs written into the image's metadata (EXR
   * header attributes, PNG text chunks), asked for when the image is written. */
  using MetadataFunction = std::function<vector<std::pair<string, string>>()>;
  void set_metadata_function(MetadataFunction metadata)
  {
    metadata_ = std::move(metadata);
  }

 protected:
  MetadataFunction metadata_;
  string filepath_;
  string pass_;
  LogFunction log_;
};

CCL_NAMESPACE_END
