"""Develop a ONE35 V2 DNG with a film preset.

A port of the CPU path of LoFi Logic to numpy and scipy, because rawpy and OpenCV do
not exist for Home Assistant's Python. The presets, colour matrices, look tables and
grain come from that project.

Copyright (C) LoFi Logic contributors, GPL-3.0
https://github.com/lofilogic/flashback-raw-editor (commit 0f3ac65, version 1.7.2)
This file is therefore GPL-3.0 as well, see assets/LICENSE.
"""

# pylint: disable=no-member,too-many-locals

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

# Floats in most steps, bytes at the start and end.
type Array = Any

ASSETS = Path(__file__).parent / "assets"


@dataclass(frozen=True)
class Preset:
    """The settings that differ per preset; the rest are constants below."""

    suffix: str
    ca_pixels: float
    softness: float
    sharpen: float
    sharpen_radius: float
    grain: float
    vignette: float
    vignette_curve: float
    bloom: float
    exposure_ev: float = 2.0


PRESETS = {
    "disposable": Preset("disp", 8.0, 0.5, 2.0, 0.5, 1.2, 0.10, 66.0, 0.15),
    "point_shoot": Preset("ps", 2.0, 0.3, 0.5, 1.0, 0.8, 0.10, 0.0, 0.10),
    "rangefinder": Preset("rf", 0.0, 0.1, 0.8, 1.0, 0.5, 0.05, 0.0, 0.05),
    "monochrome": Preset("mono", 0.0, 0.1, 0.8, 1.0, 1.5, 0.20, 0.0, 0.05),
    "flashback_classic": Preset("v1", 5.0, 0.3, 0.8, 0.5, 2.0, 0.10, 66.0, 0.03, 0.0),
}

SENSOR_BLACK = 64
SENSOR_WHITE = 1023
# Camera white balance under D50, and white-balanced camera RGB to ACEScg.
ASN = np.array([0.541, 1.0, 0.597], dtype=np.float32)
_FORWARD = np.array(
    [
        [0.53086, 0.22116, 0.21219],
        [0.08570, 0.98930, -0.07500],
        [0.04526, -0.37228, 1.15192],
    ],
    dtype=np.float32,
)
_D50_TO_D60 = np.array(
    [
        [0.98722400, -0.00611327, 0.01595330],
        [-0.00759836, 1.00186000, 0.00533002],
        [0.00307257, -0.00509595, 1.08168000],
    ],
    dtype=np.float32,
)
_XYZ_TO_ACESCG = np.array(
    [
        [1.6410233797, -0.3248032942, -0.2364246952],
        [-0.6636628587, 1.6153315917, 0.0167563477],
        [0.0117218943, -0.0082844420, 0.9883948585],
    ],
    dtype=np.float32,
)
_ACESCG_TO_XYZ = np.array(
    [
        [0.6624541811, 0.1340042065, 0.1561876744],
        [0.2722287168, 0.6740817658, 0.0536895174],
        [-0.0055746495, 0.0040607335, 1.0103391685],
    ],
    dtype=np.float32,
)
_WHITE_XYZ = np.array([0.95265, 1.0, 1.00883], dtype=np.float32)
_CAMERA_TO_ACESCG = (_XYZ_TO_ACESCG @ _D50_TO_D60 @ _FORWARD).astype(np.float32)

# (radius multiplier, threshold offset, tint, defined halo) at 120% warmth.
_HALATION = tuple(
    (mult, offset, (w, w * green**1.2, w * blue**1.2), disc)
    for mult, offset, w, green, blue, disc in (
        (1.0, 0.0, 1.00, 0.45, 0.12, True),
        (2.5, 0.10, 0.18, 0.28, 0.05, False),
        (5.0, 0.20, 0.07, 0.16, 0.02, False),
    )
)
_HALATION_RADIUS = 8.0
_HALATION_STRENGTH = 0.75
_CNR_SIGMA = 4.0
_CNR_SIGMA_COLOR = 15.0
_DESPIKE_GREEN = 40.0 - 0.6 * 36.0
_DESPIKE_OTHER = _DESPIKE_GREEN / 0.25
_VIGNETTE_COLOR = 0.05
_GRAIN_HIGHLIGHT_BIAS = 0.3
_GRAIN_MIN = 0.2


def _threshold(stops: float) -> float:
    """Convert stops above middle grey to an ACEScct value."""
    return float((np.log2(0.18 * 2.0**stops) + 9.72) / 17.52)


# --- reading the DNG ---------------------------------------------------------


def _tags(data: bytes) -> dict[int, tuple[Any, ...]]:
    """Numbers and text of the first image directory."""
    order = {b"II": "<", b"MM": ">"}[data[:2]]
    offset = struct.unpack_from(order + "I", data, 4)[0]
    sizes = {1: "B", 2: "s", 3: "H", 4: "I"}
    tags = {}
    for i in range(struct.unpack_from(order + "H", data, offset)[0]):
        entry = offset + 2 + 12 * i
        tag, kind, count = struct.unpack_from(order + "HHI", data, entry)
        if (code := sizes.get(kind)) is None:
            continue
        form = f"{order}{count}{code}"
        at = entry + 8
        if struct.calcsize(form) > 4:
            at = struct.unpack_from(order + "I", data, at)[0]
        tags[tag] = struct.unpack_from(form, data, at)
    return tags


def _read_raw(path: Path) -> Array:
    """Half-size camera RGB in 0..1."""
    data = path.read_bytes()
    tags = _tags(data)
    width, height = tags[256][0], tags[257][0]
    if (tags[258][0], tags[259][0], len(tags[273])) != (10, 1, 1):
        raise ValueError(f"{path.name} is not an unpacked 10-bit ONE35 V2 photo")
    packed = np.frombuffer(
        data, np.uint8, count=width * height * 10 // 8, offset=tags[273][0]
    ).reshape(height, width // 4, 5)
    high, low = packed[..., :4].astype(np.uint16), packed[..., 1:].astype(np.uint16)
    up = np.array([2, 4, 6, 8], dtype=np.uint16)
    mosaic = (((high << up) & 1023) | (low >> (8 - up))).reshape(height, width)
    planes: dict[int, list[Any]] = {0: [], 1: [], 2: []}
    for i, colour in enumerate((0, 1, 1, 2)):
        planes[colour].append(mosaic[i // 2 :: 2, i % 2 :: 2].astype(np.float32))
    rgb = np.stack([sum(planes[c]) / len(planes[c]) for c in range(3)], axis=-1)
    rgb = np.clip((rgb - SENSOR_BLACK) / (SENSOR_WHITE - SENSOR_BLACK), 0, 1)
    return rgb.astype(np.float32)


def _recover_highlights(rgb: Array, threshold: float = 0.95) -> Array:
    """White balance, and rebuild clipped channels from the other two."""
    balanced = rgb / ASN
    clipped = rgb >= threshold
    if not clipped.any():
        return balanced
    root = np.cbrt(np.maximum(0.0, balanced))
    average = np.stack(
        [
            ((root[..., a] + root[..., b]) * 0.5) ** 3
            for a, b in ((1, 2), (0, 2), (0, 1))
        ],
        axis=-1,
    )
    near = ndimage.maximum_filter(
        clipped.any(axis=-1).astype(np.uint8), 15, mode="constant"
    ).astype(bool)
    for c in range(3):
        sample = near & ~clipped[..., c]
        if sample.sum() > 30:
            average[..., c] += (balanced[..., c] - average[..., c])[sample].mean()
    return np.where(clipped, np.maximum(balanced, average), balanced)


# --- image operations --------------------------------------------------------


def _matmul(img: Array, matrix: Array) -> Array:
    return (img.reshape(-1, 3) @ matrix.T).reshape(img.shape).astype(np.float32)


def _separable(img: Array, kernel: Array) -> Array:
    for axis in (0, 1):
        img = ndimage.correlate1d(img, kernel, axis=axis, mode="mirror")
    return img


def _gaussian(img: Array, sigma: float) -> Array:
    radius = (round(sigma * 8 + 1) | 1) // 2
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-(x**2) / (2 * sigma**2))
    return _separable(img, kernel / kernel.sum())


def _shrink(img: Array, n: int) -> Array:
    h, w = img.shape[0] // n, img.shape[1] // n
    return img[: h * n, : w * n].reshape(h, n, w, n, -1).mean(axis=(1, 3))


def _sample(img: Array, at: Array, axis: int) -> Array:
    """Linear interpolation along one axis, clamped to the edge."""
    last = img.shape[axis] - 1
    at = np.clip(at, 0, last)
    low = np.floor(at).astype(np.intp)
    shape = [1] * img.ndim
    shape[axis] = -1
    frac = (at - low).astype(np.float32).reshape(shape)
    start = img.take(low, axis)
    return start + (img.take(np.minimum(low + 1, last), axis) - start) * frac


def _enlarge(img: Array, height: int, width: int) -> Array:
    for axis, size in enumerate((height, width)):
        ratio = img.shape[axis] / size
        img = _sample(img, (np.arange(size) + 0.5) * ratio - 0.5, axis)
    return img


def _acescct(img: Array) -> Array:
    img = np.maximum(img, 1e-10)
    return np.where(
        img <= 0.0078125,
        10.5402377416545 * img + 0.0729055341958355,
        (np.log2(img) + 9.72) / 17.52,
    ).astype(np.float32)


# --- effects, in the order they are applied ----------------------------------


def _halation(img: Array) -> Array:
    """Red glow around bright lights."""
    h, w = img.shape[:2]
    grey = _acescct(img.max(axis=2))
    glow = np.zeros_like(img)
    for mult, offset, tint, disc in _HALATION:
        limit = min(_threshold(4.5) + offset, 0.98)
        mask = _gaussian(1.0 / (1.0 + np.exp(-20.0 * (grey - limit))), 2.0)
        small = _shrink(img * mask[..., None] * np.array(tint, np.float32), 2)
        size = _HALATION_RADIUS * mult * 0.5
        if disc:
            r = max(1, round(size))
            y, x = np.ogrid[-r : r + 1, -r : r + 1]
            kernel = (x * x + y * y <= r * r).astype(np.float32)
            kernel /= kernel.sum()
            small = ndimage.correlate(small, kernel[..., None], mode="mirror")
        else:
            r = max(1, round(size * 4))
            kernel = np.exp(-np.abs(np.arange(-r, r + 1)) / size)
            small = _separable(small, kernel / kernel.sum())
        glow += _enlarge(small, h, w)
    return np.maximum(img + glow * _HALATION_STRENGTH, 0)


def _vignette(img: Array, strength: float, curve: float) -> Array:
    h, w = img.shape[:2]
    y = np.linspace(-1, 1, h, dtype=np.float32)[:, None]
    x = np.linspace(-1, 1, w, dtype=np.float32)[None]
    radius = np.clip(np.sqrt((x**2 + y**2) / 2), 0, 1)
    falloff = np.maximum(0.5 * (1 + np.cos(np.pi * radius)), 0) ** (
        2.0 ** (-curve / 50)
    )
    dark, edge = 1 - strength * (1 - falloff), 1 - falloff
    gain = np.stack(
        [dark - _VIGNETTE_COLOR * edge, dark, dark + _VIGNETTE_COLOR * 0.4 * edge],
        axis=-1,
    )
    return np.maximum(0, img * gain).astype(np.float32)


def _bloom(img: Array, strength: float) -> Array:
    small = _shrink(img, 4)
    limit = _threshold(3.0)
    luma = _acescct(small @ np.array([0.2722, 0.6741, 0.0537], np.float32))
    small *= np.clip((luma - limit) / max(0.01, 1 - limit), 0, 1)[..., None]
    small = _gaussian(small, max(2, max(small.shape[:2]) // 5))
    return np.maximum(0, img + _enlarge(small, *img.shape[:2]) * strength)


def _bilateral(img: Array) -> Array:
    """Smooth colour noise without blurring colour across edges."""
    radius = (int(_CNR_SIGMA) * 2 + 3) // 2
    h, w = img.shape
    padded = np.pad(img, radius, mode="reflect")
    total, weights = np.zeros_like(img), np.zeros_like(img)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if (distance := dy * dy + dx * dx) > radius * radius:
                continue
            other = padded[radius + dy : radius + dy + h, radius + dx : radius + dx + w]
            weight = (other - img) ** 2
            weight *= -0.5 / _CNR_SIGMA_COLOR**2
            weight += -0.5 * distance / _CNR_SIGMA**2
            np.exp(weight, out=weight)
            weights += weight
            weight *= other
            total += weight
    return total / weights


def _reduce_colour_noise(img: Array) -> Array:
    xyz = np.maximum(_matmul(img, _ACESCG_TO_XYZ), 0) / _WHITE_XYZ
    slope = (29 / 6) ** 2 / 3
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), slope * xyz + 4 / 29).astype(
        np.float32
    )
    fy = f[..., 1]
    a, b = 500 * (f[..., 0] - fy), 200 * (fy - f[..., 2])
    middle = ndimage.median_filter(a, 3, mode="nearest")
    a = _bilateral(np.clip(a, middle - _DESPIKE_GREEN, middle + _DESPIKE_OTHER))
    middle = ndimage.median_filter(b, 3, mode="nearest")
    b = _bilateral(np.clip(b, middle - _DESPIKE_OTHER, middle + _DESPIKE_OTHER))
    f = np.stack([a / 500 + fy, fy, fy - b / 200], axis=-1)
    xyz = np.where(f > 6 / 29, f**3, (f - 4 / 29) / slope) * _WHITE_XYZ
    return _matmul(xyz, _XYZ_TO_ACESCG)


def _apply_look(img: Array, name: str) -> Array:
    """Apply the film look: a 65-step 3D table."""
    with np.load(ASSETS / f"{name}.npz") as stored:
        table = stored["table"].astype(np.float32) / 65535
    size = table.shape[0]
    at = np.clip(_acescct(img), 0, 1) * (size - 1)
    index = np.minimum(at.astype(np.int32), size - 2)
    frac = at - index
    flat = table.reshape(-1, 3)
    base = (index[..., 0] * size + index[..., 1]) * size + index[..., 2]
    out = np.zeros_like(img)
    for corner in range(8):
        r, g, b = corner >> 2, corner >> 1 & 1, corner & 1
        weight = np.ones(img.shape[:2], np.float32)
        for channel, high in enumerate((r, g, b)):
            weight *= frac[..., channel] if high else 1 - frac[..., channel]
        out += flat[base + (r * size + g) * size + b] * weight[..., None]
    return out


def _chromatic_aberration(img: Array, pixels: float) -> Array:
    """Enlarge blue slightly, like a cheap lens."""
    h, w = img.shape[:2]
    scale = pixels / (max(h, w) / 2)
    steps = np.linspace(0, 1, 16, dtype=np.float32)
    weights = np.exp(
        -((steps[:, None] - np.array([0, 0.5, 1], np.float32)) ** 2) / 0.125
    )
    out = np.zeros_like(img)
    for step, weight in zip(steps, weights, strict=True):
        s = 1 / (1 + scale * step)
        moved = _sample(img, h / 2 + (np.arange(h) - h / 2) * s, 0)
        out += _sample(moved, w / 2 + (np.arange(w) - w / 2) * s, 1) * weight
    return out / weights.sum(axis=0)


def _grain(img: Array, strength: float) -> Array:
    with np.load(ASSETS / "grain.npz") as stored:
        tiles = stored["tiles"].astype(np.float32) / 255
    h, w = img.shape[:2]
    th, tw = tiles.shape[1:3]
    layer = np.empty_like(img)
    random = np.random.default_rng()
    for y in range(0, h, th):
        for x in range(0, w, tw):
            tile = tiles[random.integers(len(tiles))]
            if random.random() > 0.5:
                tile = tile[:, ::-1]
            if random.random() > 0.5:
                tile = tile[::-1]
            layer[y : y + th, x : x + tw] = tile[: h - y, : w - x]
    bias = _GRAIN_HIGHLIGHT_BIAS
    amount = _GRAIN_MIN + ((1 - bias) * (1 - img) + bias * img) * (1 - _GRAIN_MIN)
    return np.clip(img + (2 * layer - 1) * strength * amount, 0, 1)


def develop(source: Path, preset_id: str) -> Array:
    """Return the developed 8-bit image."""
    preset = PRESETS[preset_id]
    img = _recover_highlights(_read_raw(source))
    img = _halation(_matmul(img, _CAMERA_TO_ACESCG))
    img = img * np.float32(2.0**preset.exposure_ev)
    img = _vignette(img, preset.vignette, preset.vignette_curve)
    img = _bloom(img, preset.bloom)
    img = _reduce_colour_noise(img)
    img = _apply_look(img, preset_id)
    if preset.ca_pixels:
        img = _chromatic_aberration(img, preset.ca_pixels)
    img = _gaussian(img, preset.softness)
    img = _grain(img, preset.grain)
    img = img + (img - _gaussian(img, preset.sharpen_radius)) * preset.sharpen
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def save_preset(source: Path, folder: Path, preset_id: str) -> Path:
    """Save the preset version of a DNG in a folder."""
    target = folder / f"{source.stem}_{PRESETS[preset_id].suffix}.jpg"
    exif = Image.Exif()
    exif[271], exif[272] = "Flashback", "Flashback ONE35 V2"
    img = Image.fromarray(develop(source, preset_id))
    folder.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    img.save(partial, "JPEG", quality=95, exif=exif)
    partial.replace(target)
    return target
