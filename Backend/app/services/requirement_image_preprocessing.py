"""截图字节校验、需求识别增强及 UI 无损参考图的共用像素处理。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import statistics
import warnings
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageStat

IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/webp")
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BASE64_LENGTH = 4 * ((MAX_SOURCE_BYTES + 2) // 3)
MAX_IMAGE_PIXELS = 24_000_000
PIXEL_LIMIT_MESSAGE = "截图超过 2400 万像素，请裁剪或缩小后重试。"
_FORMATS = {"PNG": ("image/png", "png"), "JPEG": ("image/jpeg", "jpg"), "WEBP": ("image/webp", "webp")}


@dataclass(frozen=True, slots=True)
class SourceImage:
    """记录由真实字节确定的图片身份，不信任客户端扩展名或 MIME。"""

    raw: bytes
    media_type: str
    extension: str
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class PreparedImage:
    """保存一张派生图及其原图来源，避免派生图被误认为额外页面。"""

    source_name: str
    label: str
    width: int
    height: int
    sha256: str
    pixels: bytes
    media_type: str
    operations: tuple[str, ...] = ()


def decode_source_image(data: str) -> SourceImage:
    """严格解码有界 Base64，并从实际文件头确定格式与内容摘要。"""
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("无法解码图片，请重新导出为 PNG、JPG 或 WebP 后再试。") from None
    return validate_source_image(raw)


def validate_source_image(raw: bytes) -> SourceImage:
    """校验大小、真实格式、静态帧、尺寸和像素预算后再接受图片。"""
    if not raw or len(raw) > MAX_SOURCE_BYTES:
        raise ValueError("图片不能为空，且不能超过 8 MB。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw), formats=list(_FORMATS)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError(PIXEL_LIMIT_MESSAGE)
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("暂不支持动图，请导出其中一帧后重试。")
                if image.width < 64 or image.height < 64:
                    raise ValueError("截图尺寸过小，短边和长边均需至少 64 像素。")
                media_type, extension = _FORMATS[image.format or ""]
    except ValueError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError(PIXEL_LIMIT_MESSAGE) from None
    except (KeyError, OSError, SyntaxError):
        raise ValueError("无法解码图片，请重新导出为 PNG、JPG 或 WebP 后再试。") from None
    return SourceImage(raw, media_type, extension, hashlib.sha256(raw).hexdigest(), len(raw))


def _encode(image: Image.Image, *, lossless: bool, quality: int) -> tuple[bytes, str]:
    """需求识别使用 JPEG，UI 参考使用保留颜色和透明度的无损 PNG。"""
    output = BytesIO()
    if lossless:
        image.save(output, format="PNG", optimize=True)
        return output.getvalue(), "image/png"
    with image.convert("RGBA") as rgba, Image.new("RGB", rgba.size, "white") as clean:
        clean.paste(rgba, mask=rgba.getchannel("A"))
        clean.save(output, format="JPEG", quality=quality, optimize=True, progressive=True)
    return output.getvalue(), "image/jpeg"


def _enhance(image: Image.Image) -> Image.Image:
    """轻量增强页面对比度和小字号文字边缘。"""
    return ImageEnhance.Contrast(image).enhance(1.08).filter(
        ImageFilter.UnsharpMask(radius=1.0, percent=115, threshold=3),
    )


def _fit(image: Image.Image, max_side: int) -> Image.Image:
    """保持宽高比限制最长边，不对 UI 参考图做额外放大。"""
    if max(image.size) <= max_side:
        return image
    resized = image.copy()
    resized.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return resized


def _upscale(image: Image.Image, min_side: int, max_factor: float, max_side: int) -> tuple[Image.Image, float]:
    """仅在需求识别预算内放大低分辨率截图。"""
    short_side = min(image.size)
    if min_side <= 0 or short_side >= min_side:
        return image, 1.0
    factor = min(max_factor, min_side / short_side, max_side / max(image.size))
    if factor <= 1.05:
        return image, 1.0
    size = tuple(max(1, round(value * factor)) for value in image.size)
    return image.resize(size, Image.Resampling.LANCZOS), factor


def _projection_variance(values: list[int]) -> float:
    """计算边缘投影方差，供倾斜角度评分。"""
    if not values:
        return 0.0
    mean = sum(values) / len(values)
    return sum((value - mean) ** 2 for value in values) / len(values)


def _alignment_score(edges: Image.Image, angle: float) -> float:
    """评价旋转后水平和垂直界面边缘的对齐程度。"""
    rotated = edges.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=0)
    margin_x, margin_y = max(1, rotated.width // 12), max(1, rotated.height // 12)
    cropped = rotated.crop((margin_x, margin_y, rotated.width - margin_x, rotated.height - margin_y))
    rows = list(cropped.resize((1, cropped.height), Image.Resampling.BOX).getdata())
    columns = list(cropped.resize((cropped.width, 1), Image.Resampling.BOX).getdata())
    return _projection_variance(rows) + _projection_variance(columns)


def estimate_deskew_angle(image: Image.Image, max_angle: float = 15.0) -> float:
    """估算小角度倾斜截图需要应用的校正角度。"""
    if max_angle <= 0:
        return 0.0
    sample = image.convert("L")
    sample.thumbnail((700, 700), Image.Resampling.LANCZOS)
    if ImageStat.Stat(sample).var[0] < 4:
        return 0.0
    edges = ImageOps.autocontrast(sample.filter(ImageFilter.FIND_EDGES))
    limit = max(1, int(math.floor(max_angle)))
    coarse = [(float(angle), _alignment_score(edges, float(angle))) for angle in range(-limit, limit + 1)]
    baseline = next(score for angle, score in coarse if angle == 0)
    best_angle, best_score = max(coarse, key=lambda item: item[1])
    if abs(best_angle) < 0.75 or best_score <= baseline * 1.025:
        return 0.0
    angles = [best_angle + offset / 4 for offset in range(-3, 4)
              if -max_angle <= best_angle + offset / 4 <= max_angle]
    refined_angle, refined_score = max(((angle, _alignment_score(edges, angle)) for angle in angles), key=lambda x: x[1])
    return refined_angle if refined_score > baseline * 1.025 else 0.0


def _background_color(image: Image.Image) -> tuple[int, int, int]:
    """使用四角像素中位数估算方向图和旋转补边背景色。"""
    size = max(1, min(image.size) // 20)
    boxes = ((0, 0, size, size), (image.width - size, 0, image.width, size),
             (0, image.height - size, size, image.height),
             (image.width - size, image.height - size, image.width, image.height))
    means = [ImageStat.Stat(image.crop(box).convert("RGB")).mean for box in boxes]
    return tuple(round(statistics.median(values)) for values in zip(*means))


def _orientation_guide(image: Image.Image, cell_size: int = 560) -> Image.Image:
    """生成四方向参考图，帮助视觉模型判断截图方向。"""
    canvas = Image.new("RGB", (cell_size * 2, cell_size * 2), _background_color(image))
    draw = ImageDraw.Draw(canvas)
    for index, degrees in enumerate((0, 90, 180, 270)):
        candidate = image.convert("RGB").rotate(degrees, expand=True, resample=Image.Resampling.BICUBIC)
        candidate.thumbnail((cell_size - 12, cell_size - 32), Image.Resampling.LANCZOS)
        column, row = index % 2, index // 2
        x = column * cell_size + (cell_size - candidate.width) // 2
        y = row * cell_size + 24 + (cell_size - 24 - candidate.height) // 2
        canvas.paste(candidate, (x, y))
        draw.rectangle((column * cell_size, row * cell_size, (column + 1) * cell_size, row * cell_size + 22), fill=(32, 36, 43))
        draw.text((column * cell_size + 8, row * cell_size + 5), f"rotation {degrees}", fill="white")
    return canvas


def _sample_tile_starts(starts: list[int], max_tiles: int) -> list[int]:
    """保留首尾覆盖并均匀限制超长截图切片数量。"""
    if len(starts) <= max_tiles:
        return starts
    if max_tiles <= 1:
        return [starts[0]]
    indices = {round(index * (len(starts) - 1) / (max_tiles - 1)) for index in range(max_tiles)}
    return [starts[index] for index in sorted(indices)]


def prepare_image(
    raw: bytes, source_name: str, *, max_side: int = 2048, quality: int = 88,
    enable_tiles: bool = True, min_readable_side: int = 900, max_upscale_factor: float = 3.0,
    enable_auto_deskew: bool = True, max_deskew_angle: float = 15.0,
    enable_orientation_guide: bool = True, max_tiles: int = 8, lossless: bool = False,
) -> list[PreparedImage]:
    """生成全局图、方向图和长图切片；UI 模式禁用增强、纠偏和放大。"""
    source = validate_source_image(raw)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(source.raw), formats=list(_FORMATS)) as opened:
                oriented = ImageOps.exif_transpose(opened)
                has_alpha = "A" in oriented.getbands() or "transparency" in oriented.info
                image = oriented.convert("RGBA" if lossless and has_alpha else "RGB")
    except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("无法解析截图像素，请重新导出图片。") from None
    width, height = image.size
    operations: list[str] = ["exif_orientation", "rgba_conversion" if image.mode == "RGBA" else "rgb_conversion"]
    if enable_auto_deskew and not lossless:
        angle = estimate_deskew_angle(image, max_deskew_angle)
        if angle:
            image = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=_background_color(image))
            operations.append(f"deskew:{angle:+.2f}deg")
            width, height = image.size

    def view(item: Image.Image) -> tuple[Image.Image, float]:
        """按识别或 UI 模式生成单张有界视图。"""
        resized, factor = _upscale(item, min_readable_side, max_upscale_factor, max_side)
        return _fit(resized if lossless else _enhance(resized), max_side), factor

    overview, factor = view(image)
    overview_ops = [*operations, *( [f"upscale:{factor:.2f}x"] if factor > 1 else [] )]
    if not lossless:
        overview_ops.extend(("contrast:1.08", "unsharp_mask"))
    outputs: list[tuple[str, Image.Image, tuple[str, ...]]] = [("overview", overview, tuple(overview_ops))]
    if enable_orientation_guide and not lossless:
        outputs.append(("orientation-guide", _fit(_orientation_guide(image), max_side),
                        tuple([*operations, "orientation_candidates:0,90,180,270"])))
    long_ratio = max(width / height, height / width)
    if enable_tiles and long_ratio >= 2.2:
        vertical = height > width
        long_side, short_side = (height, width) if vertical else (width, height)
        tile_long = min(long_side, max(short_side * 2, 900))
        stride = max(1, int(tile_long * 0.82))
        starts = list(range(0, max(1, long_side - tile_long + 1), stride))
        final_start = max(0, long_side - tile_long)
        if not starts or starts[-1] != final_start:
            starts.append(final_start)
        for index, start in enumerate(_sample_tile_starts(starts, max(1, max_tiles)), 1):
            box = (0, start, width, start + tile_long) if vertical else (start, 0, start + tile_long, height)
            tile, tile_factor = view(image.crop(box))
            tile_ops = [*operations, *( [f"upscale:{tile_factor:.2f}x"] if tile_factor > 1 else [] )]
            if not lossless:
                tile_ops.extend(("contrast:1.08", "unsharp_mask"))
            outputs.append((f"tile-{index}", tile, tuple(tile_ops)))
    result = []
    for label, item, item_operations in outputs:
        pixels, media_type = _encode(item, lossless=lossless, quality=quality)
        result.append(PreparedImage(source_name, label, item.width, item.height,
                                    hashlib.sha256(pixels).hexdigest(), pixels, media_type, item_operations))
    return result


def smaller_jpeg(image: bytes, max_side: int = 1024, quality: int = 76) -> bytes:
    """瞬态失败时只缩小已校验的 JPEG 派生图，不重读原图。"""
    with Image.open(BytesIO(image), formats=["JPEG"]) as source:
        source.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        pixels, _ = _encode(source, lossless=False, quality=quality)
        return pixels
