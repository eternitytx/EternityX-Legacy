"""Synthetic offline tests for the macOS signal-only helper. No external images."""

import base64
import itertools
import json
import math
import os
import random
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib


def chunk(kind, payload):
    return (struct.pack(">I", len(payload)) + kind + payload
            + struct.pack(">I", zlib.crc32(kind + payload)))


def png(w=1080, h=720, layout=0, shift=0, extra=b"", compressed=None):
    blue, red, green, white = (bytes(c) for c in (
        (25, 60, 210), (240, 22, 16), (24, 190, 41), (251, 251, 251)))
    if compressed is None:
        rows = []
        for y in range(h):
            if layout == 0:
                x = w * 2 // 3 + shift
                row = blue*x + red*(w-x)
            elif layout == 1:
                row = red*(w//3) + blue*(w-w//3)
            elif layout == 2:
                row = (green if y < h//2 else white)*w
            elif layout == 3:
                row = (white if y % 80 < 60 else blue)*w
            elif layout == 4:
                row = (red if y < h//3 else blue)*w
            else:
                row = (white*(w//4) + (green if h//4 < y < h*3//4 else white)*(w//2)
                       + white*(w-w//2-w//4))
            rows.append(b"\0" + row)
        compressed = zlib.compress(b"".join(rows))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + extra + chunk(b"IDAT", compressed) + chunk(b"IEND", b""))


def rotate(jpeg, orientation):
    tiff = b"II*\0" + struct.pack("<IHHHIH", 8, 1, 274, 3, 1, orientation) + bytes(6)
    app = b"Exif\0\0" + tiff
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(app)+2) + app + jpeg[2:]


def cosine(a, b):
    return sum(x*y for x, y in zip(a, b, strict=True))


@unittest.skipUnless(sys.platform == "darwin", "Requires Apple ImageIO")
class NativeSignals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cache = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
        tmp = tempfile.TemporaryDirectory(dir=cache)
        cls.addClassCleanup(tmp.cleanup)
        cls.bin = Path(tmp.name) / "signals"
        subprocess.run(["xcrun", "swiftc", "-O", "-module-cache-path", str(cls.bin.parent / "modules"),
                        str(Path(__file__).resolve().parents[1] / "mac/Vision.swift"),
                        "-o", str(cls.bin)], check=True, timeout=180)

    def invoke(self, payload, *args):
        return subprocess.run([self.bin, *args], input=payload, capture_output=True, timeout=20)

    def extract(self, payload, fast=False):
        proc = self.invoke(payload, *(["--similar"] if fast else []))
        self.assertEqual(proc.returncode, 0, proc.stderr[:100])
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["features"]), 768)
        self.assertAlmostEqual(math.hypot(*data["features"]), 1, places=5)
        if fast:
            self.assertEqual(set(data), {"width", "height", "features"})
        else:
            self.assertEqual(data["ocr"], "")
            self.assertLessEqual(len(data["labels"]), 24)
        return data

    def test_output_metadata_and_orientation(self):
        raw = png(extra=chunk(b"tEXt", b"Author\0synthetic-marker"))
        full = self.extract(raw)
        self.assertEqual((full["width"], full["height"]), (1080, 720))
        self.assertEqual(full["features"], self.extract(raw, True)["features"])
        self.assertIn("蓝色背景", full["labels"])
        self.assertIn("右侧红色", full["labels"])
        for key, edge, limit in (("thumbnail", 360, 100), ("preview", 896, 600)):
            data = base64.b64decode(full[key], validate=True)
            self.assertTrue(data.startswith(b"\xff\xd8"))
            self.assertLessEqual(len(data), limit*1024)
            self.assertNotIn(b"synthetic-marker", data)
            plain = self.extract(data, True)
            self.assertEqual(max(plain["width"], plain["height"]), edge)
            portrait = self.extract(rotate(data, 6))
            self.assertEqual((portrait["width"], portrait["height"]), (plain["height"], plain["width"]))
            self.assertIn("下方红色", portrait["labels"])
            self.assertNotIn(b"Exif", base64.b64decode(portrait[key]))

    def test_separation(self):
        originals, variants = [], []
        for layout in range(6):
            full = self.extract(png(layout=layout))
            original = full["features"]
            originals.append(original)
            for key in ("thumbnail", "preview"):
                variant = self.extract(base64.b64decode(full[key]), True)["features"]
                variants.append(cosine(original, variant))
        negatives = [cosine(a,b) for a,b in itertools.combinations(originals, 2)]
        shift = cosine(originals[0], self.extract(png(shift=12), True)["features"])
        print(f"signal-v1 copies {min(variants):.5f}..{max(variants):.5f}, "
              f"different {min(negatives):.5f}..{max(negatives):.5f}, shift {shift:.5f}")
        self.assertGreater(min(variants), 0.96)
        self.assertGreater(shift, 0.96)
        self.assertLess(max(negatives), 0.96)

    def test_reject(self):
        sample = png(48, 32)
        jpeg = base64.b64decode(self.extract(sample)["preview"])
        invalid = [b"", b"\xff\xd8" + bytes(128), b"GIF89a"+bytes(100), sample[:-1],
                   sample + sample, jpeg + jpeg, jpeg[:-2], jpeg[:len(jpeg)//2] + b"\xff\xd9", sample[:24]+bytes(100),
                   png(100000, 100000, compressed=b"x"), png(12000, 12000, compressed=b"x"),
                   png(1, 1, compressed=zlib.compress(bytes(500000))),
                   png(48, 32, extra=chunk(b"acTL", struct.pack(">II", 2, 0))),
                   sample + bytes(12*1024*1024)]
        for i, raw in enumerate(invalid):
            with self.subTest(case=i):
                proc = self.invoke(raw, "--similar")
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, b"")
        self.assertNotEqual(self.invoke(sample, "--unknown").returncode, 0)

    def test_noise_and_invalid_scanlines(self):
        rng = random.Random(505)
        w, h = 1440, 1031
        raster = b"".join(b"\0" + rng.randbytes(3*w) for _ in range(h))
        full = self.extract(png(w, h, compressed=zlib.compress(raster)))
        for key, limit in (("thumbnail", 100), ("preview", 600)):
            data = base64.b64decode(full[key], validate=True)
            self.assertLessEqual(len(data), limit*1024)
            self.extract(data, True)
        for bad in (bytes([5, 0, 0, 0]), bytes(3)):
            self.assertNotEqual(self.invoke(png(1, 1, compressed=zlib.compress(bad))).returncode, 0)

    def test_no_model_link(self):
        linked = subprocess.check_output(["otool", "-L", self.bin])
        for package in (b"/Vision.framework", b"/CoreML.framework"):
            self.assertNotIn(package, linked)
