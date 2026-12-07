"""Editable image layers in normalized base-image coordinates."""
import math
from typing import TypedDict

from PIL import Image, ImageChops, ImageDraw


class Layer(TypedDict):
    path: str
    x: float
    y: float
    width: float
    angle: float
    opacity: float
    visible: bool


class Composition(TypedDict):
    name: str
    base: str
    layers: list[Layer]


def load_sources(composition: Composition) -> dict[str, Image.Image]:
    sources = {}
    for path in [composition["base"], *(layer["path"] for layer in composition["layers"])]:
        if path not in sources:
            try:
                with Image.open(path) as source:
                    sources[path] = source.convert("RGBA")
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                raise ValueError(f"Cannot open layer image '{path}': {exc}") from exc
    return sources


def new_layer(path: str, source_size: tuple[int, int],
              base_size: tuple[int, int], outline=None) -> Layer:
    if outline:
        left, top = min(p[0] for p in outline), min(p[1] for p in outline)
        right, bottom = max(p[0] for p in outline), max(p[1] for p in outline)
    else:
        left, top, right, bottom = 0.0, 0.0, 1.0, 1.0
    width = min((right - left) * 0.6,
                (bottom - top) * 0.6 * base_size[1] / base_size[0]
                * source_size[0] / source_size[1])
    return {"path": path, "x": (left + right) / 2, "y": (top + bottom) / 2,
            "width": max(0.001, width), "angle": 0.0, "opacity": 1.0, "visible": True}


def validate_layer(layer: Layer) -> None:
    values = (layer["x"], layer["y"], layer["width"], layer["angle"], layer["opacity"])
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
        raise ValueError("Layer transforms must be finite numbers.")
    if not (-10 <= layer["x"] <= 10 and -10 <= layer["y"] <= 10
            and 0.001 <= layer["width"] <= 10 and 0 <= layer["opacity"] <= 1):
        raise ValueError("Layer position must be -1000 to 1000%, width 0.1 to 1000%, "
                         "and opacity 0 to 100%.")


def layer_corners(layer: Layer, source_size: tuple[int, int],
                  base_size: tuple[int, int]) -> list[tuple[float, float]]:
    validate_layer(layer)
    width = layer["width"] * base_size[0]
    height = width * source_size[1] / source_size[0]
    cosine, sine = math.cos(math.radians(layer["angle"])), math.sin(math.radians(layer["angle"]))
    cx, cy = layer["x"] * base_size[0], layer["y"] * base_size[1]
    return [(cx + cosine * x - sine * y, cy + sine * x + cosine * y)
            for x, y in ((-width / 2, -height / 2), (width / 2, -height / 2),
                         (width / 2, height / 2), (-width / 2, height / 2))]


def render_composition(composition: Composition, outline=None,
                       sources: dict[str, Image.Image] | None = None) -> Image.Image:
    sources = load_sources(composition) if sources is None else sources
    result = sources[composition["base"]].copy()
    for layer in composition["layers"]:
        validate_layer(layer)
        if not layer["visible"]:
            continue
        image = sources[layer["path"]]
        scale = layer["width"] * result.width / image.width
        theta = math.radians(layer["angle"])
        a, b = math.cos(theta) / scale, math.sin(theta) / scale
        d, e = -b, a
        cx, cy = layer["x"] * result.width, layer["y"] * result.height
        transformed = image.transform(
            result.size, Image.Transform.AFFINE,
            (a, b, image.width / 2 - a * cx - b * cy,
             d, e, image.height / 2 - d * cx - e * cy),
            Image.Resampling.BICUBIC)
        if layer["opacity"] != 1:
            transformed.putalpha(transformed.getchannel("A").point(
                lambda alpha: round(alpha * layer["opacity"])))
        result = Image.alpha_composite(result, transformed)
    if outline:
        mask = Image.new("L", result.size)
        ImageDraw.Draw(mask).polygon(
            [(u * (result.width - 1), v * (result.height - 1)) for u, v in outline], fill=255)
        result.putalpha(ImageChops.multiply(result.getchannel("A"), mask))
    return result
