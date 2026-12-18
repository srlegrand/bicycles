# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""List or extract members of a remote zip through HTTP byte ranges.

Test tool only, standard library only. The ALab zips are 9 to 76 GB and the
tests need a few members of each, so this reads the zip's central directory
and then only the members asked for.

  python3 -I alab_zip.py list URL [SUBSTRING]
  python3 -I alab_zip.py get URL OUT_DIR MEMBER_OR_GLOB...

Members land in OUT_DIR under their path in the zip. A member already there
with the right size is skipped. Exit code 0 when every member asked for was
found and written, 1 on bad arguments, 2 on a network or zip error, 3 when a
pattern matched nothing.
"""

import fnmatch
import os
import struct
import sys
import urllib.error
import urllib.request
import zlib

CHUNK = 8 << 20


def fetch(url, start, end):
    """Bytes start..end inclusive."""
    req = urllib.request.Request(url, headers={"Range": "bytes=%d-%d" % (start, end)})
    with urllib.request.urlopen(req, timeout=120) as r:
        if r.status != 206:
            raise IOError("server ignored the byte range (HTTP %d)" % r.status)
        return r.read()


def size_of(url):
    # Some servers refuse HEAD on large objects: ask for the first byte instead.
    req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        content_range = r.headers.get("Content-Range", "")
        if r.status != 206 or "/" not in content_range:
            raise IOError("server does not serve byte ranges (HTTP %d)" % r.status)
        return int(content_range.rsplit("/", 1)[1])


def central_directory(url):
    total = size_of(url)
    tail = fetch(url, max(0, total - 65536 - 22), total - 1)
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise IOError("no end of central directory record: not a zip")
    count, cd_size, cd_off = struct.unpack_from("<HII", tail, eocd + 10)
    loc = tail.rfind(b"PK\x06\x07")
    if loc >= 0:
        (z64_off,) = struct.unpack_from("<Q", tail, loc + 8)
        z64 = fetch(url, z64_off, z64_off + 55)
        if z64[:4] != b"PK\x06\x06":
            raise IOError("bad zip64 end of central directory record")
        count, cd_size, cd_off = struct.unpack_from("<QQQ", z64, 32)
    cd = fetch(url, cd_off, cd_off + cd_size - 1)
    members = []
    pos = 0
    for _ in range(count):
        if cd[pos:pos + 4] != b"PK\x01\x02":
            raise IOError("bad central directory entry")
        (method, csize, usize, nlen, xlen, clen, off) = struct.unpack_from("<10xH8xIIHHH8xI", cd, pos)
        name = cd[pos + 46:pos + 46 + nlen].decode("utf-8", "replace")
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + xlen]
        e = 0
        while e + 4 <= len(extra):
            tag, ln = struct.unpack_from("<HH", extra, e)
            if tag == 1:
                vals = list(struct.unpack_from("<%dQ" % (ln // 8), extra, e + 4))
                if usize == 0xFFFFFFFF:
                    usize = vals.pop(0)
                if csize == 0xFFFFFFFF:
                    csize = vals.pop(0)
                if off == 0xFFFFFFFF:
                    off = vals.pop(0)
            e += 4 + ln
        members.append((name, method, csize, usize, off))
        pos += 46 + nlen + xlen + clen
    return members


def extract(url, member, out_dir):
    name, method, csize, usize, off = member
    dest = os.path.join(out_dir, name)
    if os.path.normpath(dest).startswith("..") or os.path.isabs(name) or ".." in name.split("/"):
        raise IOError("unsafe member name %s" % name)
    if name.endswith("/"):
        os.makedirs(dest, exist_ok=True)
        return
    if os.path.exists(dest) and os.path.getsize(dest) == usize:
        print("have %s" % name)
        return
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    head = fetch(url, off, off + 29)
    if head[:4] != b"PK\x03\x04":
        raise IOError("bad local header for %s" % name)
    nlen, xlen = struct.unpack_from("<HH", head, 26)
    start = off + 30 + nlen + xlen
    if method not in (0, 8):
        raise IOError("%s uses compression method %d" % (name, method))
    inflater = zlib.decompressobj(-15) if method == 8 else None
    tmp = dest + ".part"
    written = 0
    with open(tmp, "wb") as f:
        pos = start
        end = start + csize
        while pos < end:
            data = fetch(url, pos, min(end, pos + CHUNK) - 1)
            pos += len(data)
            data = inflater.decompress(data) if inflater else data
            f.write(data)
            written += len(data)
        if inflater:
            data = inflater.flush()
            f.write(data)
            written += len(data)
    if written != usize:
        os.remove(tmp)
        raise IOError("%s: wrote %d bytes, expected %d" % (name, written, usize))
    os.replace(tmp, dest)
    print("got %s (%.1f MB)" % (name, usize / 1e6))


def main(argv):
    if len(argv) < 3 or argv[1] not in ("list", "get") or (argv[1] == "get" and len(argv) < 5):
        print(__doc__.strip().split("\n\n")[1])
        return 1
    url = argv[2]
    try:
        members = central_directory(url)
        if argv[1] == "list":
            sub = argv[3] if len(argv) > 3 else ""
            for m in members:
                if sub in m[0]:
                    print("%14d  %s" % (m[3], m[0]))
            return 0
        out_dir = argv[3]
        missing = 0
        for pat in argv[4:]:
            hits = [m for m in members if fnmatch.fnmatchcase(m[0], pat)]
            if not hits:
                print("no member matches %s" % pat)
                missing += 1
            for m in hits:
                extract(url, m, out_dir)
        return 3 if missing else 0
    except (IOError, OSError, urllib.error.URLError, struct.error, zlib.error) as e:
        print("error: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
