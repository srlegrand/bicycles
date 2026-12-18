# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Pictures from the Cryptomatte passes of a multilayer EXR written by Blender
(Bicycles or Cycles), with Blender's own Python (numpy and OpenImageIO):

  blender -b --factory-startup --python tools/bicycles/cryptomatte_preview.py -- \\
      IN.exr OUT.png [--type CryptoObject] [--matte NAME ...]

Without --matte, OUT.png shows every ID in a colour of its own, mixed by
coverage, as Cryptomatte viewers do. With --matte, it shows the Combined pass
with the named IDs' matte in white over a darkened image beside it. Lists the
manifest and each ID's coverage. Exit code 0 on success, 1 on bad input."""

import json
import struct
import sys

import numpy as np
import OpenImageIO as oiio


def fail(msg):
    print("cryptomatte_preview: " + msg, file=sys.stderr)
    sys.exit(1)


def murmur3_32(data, seed=0):
    c1, c2 = 0xcc9e2d51, 0x1b873593
    h = seed
    n = len(data) // 4
    for i in range(n):
        k = int.from_bytes(data[4 * i:4 * i + 4], "little")
        k = (k * c1) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        k = (k * c2) & 0xffffffff
        h ^= k
        h = ((h << 13) | (h >> 19)) & 0xffffffff
        h = (h * 5 + 0xe6546b64) & 0xffffffff
    k = 0
    tail = data[4 * n:]
    for i in reversed(range(len(tail))):
        k ^= tail[i] << (8 * i)
    if tail:
        k = (k * c1) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        k = (k * c2) & 0xffffffff
        h ^= k
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85ebca6b) & 0xffffffff
    h ^= h >> 13
    h = (h * 0xc2b2ae35) & 0xffffffff
    return h ^ (h >> 16)


def id_bits(h):
    exponent = min(max((h >> 23) & 0xff, 1), 254)
    return np.uint32((h & 0x80000000) | (exponent << 23) | (h & 0x7fffff))


def read(path, crypto_type):
    inp = oiio.ImageInput.open(path)
    if inp is None:
        fail("cannot open %s: %s" % (path, oiio.geterror()))
    layers, combined, attrs, sub = {}, None, {}, 0
    while inp.seek_subimage(sub, 0):
        spec = inp.spec()
        attrs.update({a.name: a.value for a in spec.extra_attribs})
        px = inp.read_image(sub, 0, 0, spec.nchannels, oiio.FLOAT)
        if px is not None:
            px = np.asarray(px).reshape(spec.height, spec.width, spec.nchannels)
            # One pass per part, as Blender writes them: View Layer.Pass.Channel,
            # channels in upper or lower case.
            chans = {c.split(".")[-1].upper(): i for i, c in enumerate(spec.channelnames)}
            names = {".".join(c.split(".")[1:-1]) for c in spec.channelnames}
            for name in names:
                if name.startswith(crypto_type) and name[len(crypto_type):].isdigit():
                    if not all(c in chans for c in "RGBA"):
                        fail("%s in %s does not have 4 channels" % (name, path))
                    layers[int(name[len(crypto_type):])] = px[:, :, [chans[c] for c in "RGBA"]]
                elif name == "Combined" and all(c in chans for c in "RGB"):
                    combined = px[:, :, [chans[c] for c in "RGB"]]
        sub += 1
    inp.close()
    if not layers:
        fail("%s has no %s passes" % (path, crypto_type))
    manifest = None
    for key, value in attrs.items():
        if key.startswith("cryptomatte/") and key.endswith("/name") and str(value).endswith("." + crypto_type):
            try:
                manifest = json.loads(attrs.get(key[:-len("name")] + "manifest", ""))
            except ValueError:
                fail("the %s manifest is not JSON" % crypto_type)
    if manifest is None:
        fail("%s has no %s manifest" % (path, crypto_type))
    return [layers[i] for i in sorted(layers)], combined, manifest


def coverage(layers, bits):
    m = np.zeros(layers[0].shape[:2], dtype=np.float32)
    for p in layers:
        for idc, wc in ((0, 1), (2, 3)):
            m += (np.ascontiguousarray(p[:, :, idc]).view(np.uint32) == bits) * p[:, :, wc]
    return m


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(argv) < 2:
        fail("usage: cryptomatte_preview.py -- IN.exr OUT.png [--type CryptoObject] [--matte NAME ...]")
    src, dst, rest = argv[0], argv[1], argv[2:]
    crypto_type, mattes = "CryptoObject", []
    while rest:
        opt = rest.pop(0)
        if opt == "--type" and rest:
            crypto_type = rest.pop(0)
        elif opt == "--matte" and rest:
            mattes.append(rest.pop(0))
        else:
            fail("unknown option %s" % opt)
    layers, combined, manifest = read(src, crypto_type)
    h, w = layers[0].shape[:2]
    print("%s: %d passes, %d IDs" % (crypto_type, len(layers), len(manifest)))
    covers = {}
    for name, hexhash in manifest.items():
        try:
            bits = id_bits(int(hexhash, 16))
        except ValueError:
            fail("bad hash %r for %s" % (hexhash, name))
        if int(hexhash, 16) != murmur3_32(name.encode()):
            print("  warning: %s has hash %s, MurmurHash3 gives %08x" % (name, hexhash, murmur3_32(name.encode())))
        covers[name] = coverage(layers, bits)
        print("  %-40s %s  coverage %.4f" % (name, hexhash, float(covers[name].mean())))
    if mattes:
        if combined is None:
            fail("%s has no Combined pass" % src)
        missing = [m for m in mattes if m not in manifest]
        if missing:
            fail("not in the %s manifest: %s" % (crypto_type, ", ".join(missing)))
        m = np.clip(sum(covers[n] for n in mattes), 0.0, 1.0)[:, :, None]
        shown = np.clip(combined, 0.0, 1.0)
        over = shown * (0.25 + 0.75 * m)
        out = np.concatenate([over, np.repeat(m, 3, axis=2)], axis=1)
    else:
        out = np.zeros((h, w, 3), dtype=np.float32)
        for name, hexhash in manifest.items():
            v = int(hexhash, 16)
            colour = np.array([(v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff], dtype=np.float32) / 255.0
            colour = 0.2 + 0.8 * colour
            out += covers[name][:, :, None] * colour
        out = np.clip(out, 0.0, 1.0)
    out = (out ** (1.0 / 2.2) * 255.0 + 0.5).astype(np.uint8)
    spec = oiio.ImageSpec(out.shape[1], out.shape[0], 3, oiio.UINT8)
    o = oiio.ImageOutput.create(dst)
    if o is None or not o.open(dst, spec):
        fail("cannot write %s: %s" % (dst, oiio.geterror()))
    o.write_image(np.ascontiguousarray(out))
    o.close()
    print("wrote %s" % dst)


main()
