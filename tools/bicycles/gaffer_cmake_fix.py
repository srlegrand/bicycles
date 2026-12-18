# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Makes a Gaffer release's CMake package files usable from where it was unpacked.

Gaffer's release tarball ships the CMake configs of its libraries with the
absolute paths of the machine that built them, and they list programs the
tarball leaves out. This rewrites those paths to the unpacked location and
drops the missing files from the import checks, so `find_package()` finds
Gaffer's own OpenImageIO, OpenColorIO, Embree and oneTBB.

  python3 -I gaffer_cmake_fix.py GAFFER_ROOT
"""

import os
import re
import sys


def main(root):
    root = os.path.abspath(root)
    cmake_dir = os.path.join(root, "lib", "cmake")
    if not os.path.isdir(cmake_dir):
        print("%s has no lib/cmake: not a Gaffer release" % root)
        return 1
    build_prefix = re.compile(r"/__w/dependencies/dependencies/build/gafferDependencies-[^/\"; ]*")
    changed = 0
    for dirpath, _, files in os.walk(cmake_dir):
        for name in files:
            if not name.endswith(".cmake"):
                continue
            path = os.path.join(dirpath, name)
            with open(path, errors="surrogateescape") as f:
                text = f.read()
            new = build_prefix.sub(root, text)

            def keep_existing(m):
                files = re.findall(r'"([^"]+)"', m.group(2))
                files = [p for p in files if os.path.exists(p.replace("${_IMPORT_PREFIX}", root))]
                return m.group(1) + " ".join('"%s"' % p for p in files) + ")"

            new = re.sub(r"(list\(APPEND _cmake_import_check_files_for_\S+ )([^)]*)\)", keep_existing, new)
            if new != text:
                with open(path, "w", errors="surrogateescape") as f:
                    f.write(new)
                changed += 1
    print("Gaffer CMake files fixed: %d" % changed)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__.strip().split("\n\n")[-1])
        sys.exit(1)
    sys.exit(main(sys.argv[1]))
