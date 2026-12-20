"""Bounded image decoding and local comparison. No model or network in the helper."""

import runtime_config
import base64
import binascii
import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from threading import BoundedSemaphore

import numpy as np

from memory import secret
from ranking import normalize, terms

MAX_UPLOAD = 650 * 1024
MAX_MESSAGE = 960 * 1024
MAX_LEGACY = 12 * 1024 * 1024
FEATURES = 768
SLOTS = BoundedSemaphore(2)
STOP = re.compile(
    r"(?:帮我|给我|搜一下|找一下|查一下|一下|找出|找到|查找|检索|搜索|之前|以前|那张|一张|请问|有没有|那幅|的|照片|图片|图像|截图|画面)"
)
NUMBER = re.compile(r"\d+")
CODE = re.compile(r"\b[a-z]+[ \t-]*\d+[a-z0-9]*\b", re.ASCII)
COLOR_SHAPE = re.compile(r"([红橙黄绿青蓝紫黑白灰粉])色(?:的)?(圆形|方形|三角|环形图|矩形|星形)")
SHORT_COLOR = re.compile(
    r"([红橙黄绿青蓝紫黑白灰粉])(?=圆形|三角|方块|方形|矩形|星形|背景|底色|色块|环形图)"
)
ALIASES = (
    ("圆环图", "环形图"),
    ("甜甜圈图", "环形图"),
    ("圆圈", "圆形"),
    ("圆点", "圆形"),
    ("三角形", "三角"),
    ("方块", "方形"),
    ("右边", "右侧"),
    ("左边", "左侧"),
    ("上边", "上方"),
    ("下边", "下方"),
    ("排行榜", "排名"),
    ("排行", "排名"),
)


def comparable(text):
    """Canonicalize a few common shape names and OCR-spaced product codes."""
    text = normalize(text)
    for previous, replacement in ALIASES:
        text = text.replace(previous, replacement)
    text = SHORT_COLOR.sub(r"\1色", text)
    text = COLOR_SHAPE.sub(r"\1色\2", text)
    return CODE.sub(lambda m: re.sub(r"[ \t-]", "", m.group()), text)


def keywords(text):
    # A bare number can match a whole numeric part, never a substring of a longer code.
    return terms(text) | set(NUMBER.findall(text))


UNSAFE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
)


def clean(value, maximum=2000):
    if not isinstance(value, str) or len(value) > maximum or UNSAFE.search(value):
        raise ValueError("文字字段不合要求。")
    text = value.strip()
    if secret(text) or secret(normalize(text)):
        raise ValueError("文字含疑似凭据，请先遮蔽。")
    return text


def file_bytes(data):
    if not isinstance(data, str) or not 1 <= len(data) <= 4 * math.ceil(MAX_UPLOAD / 3):
        raise ValueError("请提供 650 KiB 以内的 PNG 或 JPEG。")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("图片编码无效。") from None
    if not 1 <= len(raw) <= MAX_UPLOAD:
        raise ValueError("图片过大或为空。")
    return raw


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def mime(raw):
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    raise ValueError("仅支持 PNG 或 JPEG 图片。")


def executable():
    override = os.getenv("RECALL_IMAGE_HELPER")
    if override:
        return Path(override)
    src = Path(__file__).resolve().parent / "mac" / "Vision.swift"
    if src.is_file():
        key = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
        return runtime_config.root() / "bin" / ("image-" + key)
    return None


def available():
    tool = executable()
    return bool(tool and tool.is_absolute() and tool.is_file() and os.access(tool, os.X_OK))


def unit(values, dim):
    vector = np.asarray(values, dtype="<f4")
    if vector.shape != (dim,) or not np.isfinite(vector).all():
        raise ValueError("图片索引维度无效。")
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm <= 1e-8:
        raise ValueError("图片索引无效。")
    return vector / norm


def extract(raw, *, similar=False):
    media = mime(raw)
    if len(raw) > MAX_LEGACY or not available():
        raise ValueError("请检查图片大小和本机图像处理工具。")
    if not SLOTS.acquire(timeout=2):
        raise ValueError("图片处理繁忙，请稍后重试。")
    try:
        proc = subprocess.run(
            [str(executable())] + (["--similar"] if similar else []),
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
            timeout=7,
            cwd="/",
            check=True,
        )
        result = json.loads(proc.stdout)
        dims = result["width"], result["height"]
        if not all(type(i) is int and 0 < i <= 32768 for i in dims):
            raise ValueError
        data = dict(
            width=dims[0],
            height=dims[1],
            mime=media,
            feature=unit(result["features"], FEATURES).tobytes(),
        )
        if not similar:
            labels = result["labels"]
            if not isinstance(labels, list) or len(labels) > 24:
                raise ValueError
            data["labels"] = [clean(t, 80) for t in labels]
            for field, size in (("preview", 600), ("thumbnail", 100)):
                value = base64.b64decode(result[field], validate=True)
                if len(value) > size * 1024 or mime(value) != "image/jpeg":
                    raise ValueError
                data[field] = value
        return data
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, OverflowError):
        raise ValueError("无法解析图片，请检查格式、文件完整性及分辨率。") from None
    finally:
        SLOTS.release()


def embed(store, title, caption, labels, ocr):
    """Pool short semantic passages. The full OCR text remains available for literal matching."""
    if not store.encoder:
        return None, ""
    prefix = " ".join([title, *labels])
    text = "\n".join([prefix, caption, ocr]).strip()
    if not text:
        return None, ""
    vectors = [
        unit(store.encoder.encode(text[i : i + 330]), store.encoder.dims)
        for i in range(0, len(text), 310)
    ]
    return np.stack(vectors).astype("<f4").tobytes(), store.encoder.key


def snippet(value, query, limit=500):
    if len(value) <= limit:
        return value
    target = normalize(value)
    indices = [
        target.find(x)
        for x in [normalize(query), *sorted(terms(query), key=lambda a: (-len(a), a))]
        if x
    ]
    i = next((i for i in indices if i >= 0), 0)
    start = min(len(value) - limit + 2, max(0, i - limit // 3))
    return (
        ("…" if start else "")
        + value[start : start + limit - 2]
        + ("…" if start + limit - 2 < len(value) else "")
    )


class Query:
    def __init__(self, store, text="", feature=None):
        self.text = clean(text)
        self.feature = np.frombuffer(feature, dtype="<f4") if feature else None
        if not self.text and self.feature is None:
            raise ValueError("请输入查询文字或提供图片。")
        self.phrase = comparable(self.text)
        self.keywords = keywords(STOP.sub(" ", self.phrase)) or keywords(self.phrase)
        self.numbers = set(NUMBER.findall(self.phrase))
        self.codes = set(CODE.findall(self.phrase))
        self.pairs = COLOR_SHAPE.findall(self.phrase)
        self.semantic = None
        if self.text and store.encoder and self.keywords:
            self.key = store.encoder.key
            self.semantic = unit(store.encoder.encode(self.text), store.encoder.dims)

    def score(self, row):
        why = []
        visual = lexical = semantic = 0.0
        if self.feature is not None:
            vector = np.frombuffer(row["feature"], dtype="<f4")
            if vector.shape != self.feature.shape:
                return None
            visual = float(vector @ self.feature)
            if not math.isfinite(visual) or visual < 0.72:
                return None
            why.append("近似副本" if visual >= 0.96 else "画面相似")
        if self.text:
            fields = [
                (row["title"], "标题"),
                (row["caption"], "描述"),
                (row["ocr"], "图中文字"),
                (" ".join(json.loads(row["labels"])), "颜色和标签"),
            ]
            normalized = [(comparable(text), name) for text, name in fields]
            content = "\n".join(text for text, _ in normalized)
            if self.numbers and not self.numbers.issubset(NUMBER.findall(content)):
                return None
            if self.codes and not self.codes.issubset(CODE.findall(content)):
                return None
            if self.pairs:
                # Do not turn a blue background and a yellow circle into a blue circle.
                known = COLOR_SHAPE.findall(content)
                for color, shape in self.pairs:
                    if (color, shape) not in known and any(s == shape for _, s in known):
                        return None
            exact = False
            matched = set()
            for text, name in normalized:
                if not text:
                    continue
                found = self.keywords & keywords(text)
                if self.phrase in text:
                    exact = True
                elif not found:
                    continue
                why.append(name)
                matched.update(found)
            lexical = 1.0 if exact else len(matched) / max(1, len(self.keywords))
            if self.semantic is not None and row["embedding"] and self.key == row["encoder"]:
                vecs = np.frombuffer(row["embedding"], dtype="<f4").reshape(-1, len(self.semantic))
                semantic = float(np.max(vecs @ self.semantic))
                if not math.isfinite(semantic):
                    return None
            if not lexical and (semantic < 0.68 or len(self.keywords) < 2):
                return None
            if lexical < 0.18 and semantic < 0.57:
                return None
            if semantic >= 0.68:
                why.append("语义")
            text_score = 0.60 * lexical + 0.32 * max(0.0, semantic) + 0.08 * exact
            score = text_score if self.feature is None else (text_score + visual) / 2
        else:
            score = visual
        return round(max(0.0, min(1.0, score)), 5), why
