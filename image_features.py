"""Small Pillow-based image feature and temporary upload helpers.

The first version of visual search deliberately keeps the index in memory.  The
feature representation here is stable enough to be persisted by the later
SQLite index: a perceptual dHash, a compact colour histogram, and dimensions.
Uploaded query images are stored outside job manifests and expire automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_PIXELS = 64_000_000
UPLOAD_TTL_SECONDS = 60 * 60
UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{32}$")
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF", "AVIF"}
SUPPORTED_MIME_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp",
    "image/tiff", "image/avif",
}
FEATURE_CACHE_SIZE = 4096
FEATURE_PREVIEW_SIZE = (256, 256)


class ImageInputError(ValueError):
    """A user-facing validation error for uploaded/query images."""


@dataclass(frozen=True)
class ImageFeatures:
    dhash: int
    histogram: tuple[float, ...]
    width: int
    height: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dhash": f"{self.dhash:016x}",
            "histogram": list(self.histogram),
            "width": self.width,
            "height": self.height,
        }


def _safe_id(image_id: str) -> bool:
    return isinstance(image_id, str) and bool(UPLOAD_ID_RE.fullmatch(image_id))


def _upload_root(data_dir: str | Path) -> Path:
    return Path(data_dir).expanduser().resolve() / "reference-images"


def _parse_expiry(value: Any) -> float:
    try:
        expiry = float(value)
        return expiry if math.isfinite(expiry) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def cleanup_uploads(data_dir: str | Path, *, now: float | None = None) -> int:
    """Remove expired temporary query images and return the count removed.

    Cleanup is best effort so a stale or partially written upload never makes a
    search fail.  The helper is called opportunistically from upload and search
    routes; a later background cleanup can use the same function.
    """
    root = _upload_root(data_dir)
    if root.is_symlink() or not root.is_dir():
        return 0
    now = time.time() if now is None else now
    removed = 0
    try:
        directories = list(root.iterdir())
    except OSError:
        return 0
    for directory in directories:
        # Never follow a directory link during opportunistic cleanup: its
        # contents may belong to an unrelated folder outside our upload store.
        if directory.is_symlink() or not directory.is_dir() or not _safe_id(directory.name):
            continue
        metadata = directory / "metadata.json"
        expired = False
        try:
            if metadata.is_symlink():
                raise ValueError("invalid upload metadata")
            value = json.loads(metadata.read_text(encoding="utf-8"))
            expired = _parse_expiry(value.get("expires_at_epoch")) <= now
        except (OSError, ValueError, TypeError, AttributeError):
            try:
                expired = directory.stat().st_mtime + UPLOAD_TTL_SECONDS <= now
            except OSError:
                expired = False
        if not expired:
            continue
        try:
            for child in directory.iterdir():
                if child.is_file() or child.is_symlink():
                    child.unlink(missing_ok=True)
            directory.rmdir()
            removed += 1
        except OSError:
            continue
    return removed


def _validate_image_header(source: Image.Image) -> None:
    """Check format and dimensions before Pillow allocates decoded pixels."""
    if source.format not in SUPPORTED_FORMATS:
        raise ImageInputError("图片格式不支持")
    if source.width <= 0 or source.height <= 0 or source.width * source.height > MAX_UPLOAD_PIXELS:
        raise ImageInputError("图片像素超过 6400 万")


def _canonical_image(raw: bytes) -> tuple[bytes, Image.Image, str]:
    if not raw:
        raise ImageInputError("图片文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImageInputError("图片超过 20MB")
    try:
        source = Image.open(io.BytesIO(raw))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ImageInputError("图片格式不支持或文件已损坏") from None
    try:
        _validate_image_header(source)
        source.load()
        # exif_transpose applies orientation while constructing a new image;
        # saving the new image without exif strips GPS and other metadata.
        ImageOps.exif_transpose(source, in_place=True)
        if source.mode in {"RGBA", "LA"} or (source.mode == "P" and "transparency" in source.info):
            canonical = source.convert("RGBA")
            mime = "image/png"
        else:
            canonical = source.convert("RGB")
            mime = "image/png"
        # convert() preserves image.info. PNG saving can implicitly serialize
        # its EXIF payload, even without an explicit exif= argument.
        canonical.info.clear()
        out = io.BytesIO()
        canonical.save(out, format="PNG", optimize=True)
        return out.getvalue(), canonical, mime
    except ImageInputError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ImageInputError("图片格式不支持或文件已损坏") from None
    finally:
        source.close()


def save_uploaded_image(
    raw: bytes,
    data_dir: str | Path,
    *,
    filename: str = "",
    content_type: str = "",
    ttl_seconds: int = UPLOAD_TTL_SECONDS,
) -> dict[str, Any]:
    """Validate, orientation-normalize, EXIF-strip and persist a query image."""
    supplied_type = content_type.lower().split(";", 1)[0].strip()
    if supplied_type and supplied_type not in SUPPORTED_MIME_TYPES and supplied_type != "application/octet-stream":
        raise ImageInputError("图片格式不支持")
    canonical, image, mime = _canonical_image(raw)
    # A random id prevents the content digest from becoming a public identifier.
    image_id = secrets.token_hex(16)
    root = _upload_root(data_dir)
    if root.is_symlink():
        image.close()
        raise ImageInputError("临时图片目录不可用")
    directory = root / image_id
    directory.mkdir(parents=True, exist_ok=False)
    expires = time.time() + max(1, min(int(ttl_seconds), 24 * 60 * 60))
    image_path = directory / "image.png"
    thumb_path = directory / "thumbnail.png"
    metadata_path = directory / "metadata.json"
    try:
        image_path.write_bytes(canonical)
        with image.copy() as thumb:
            thumb.thumbnail((900, 900))
            thumb.save(thumb_path, format="PNG", optimize=True)
        metadata = {
            "image_id": image_id,
            "filename": os.path.basename(filename or "image"),
            "mime_type": mime,
            "width": image.width,
            "height": image.height,
            "bytes": len(canonical),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec="seconds"),
            "expires_at_epoch": expires,
            "sha256": hashlib.sha256(canonical).hexdigest(),
        }
        metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    except Exception:
        for child in directory.iterdir():
            child.unlink(missing_ok=True)
        directory.rmdir()
        raise
    finally:
        image.close()
    return {**metadata, "path": str(image_path), "thumbnail_path": str(thumb_path)}


def uploaded_image(data_dir: str | Path, image_id: str, *, cleanup: bool = True) -> dict[str, Any]:
    """Resolve a still-valid upload without allowing path traversal."""
    if cleanup:
        cleanup_uploads(data_dir)
    if not _safe_id(image_id):
        raise ImageInputError("图片编号无效或已过期")
    root = _upload_root(data_dir)
    directory = root / image_id
    metadata_path = directory / "metadata.json"
    image_path = directory / "image.png"
    thumb_path = directory / "thumbnail.png"
    if root.is_symlink() or directory.is_symlink() or any(path.is_symlink() for path in (metadata_path, image_path, thumb_path)):
        raise ImageInputError("图片编号无效或已过期")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        raise ImageInputError("图片编号无效或已过期") from None
    if not isinstance(metadata, dict) or metadata.get("image_id") != image_id:
        raise ImageInputError("图片编号无效或已过期")
    if _parse_expiry(metadata.get("expires_at_epoch")) <= time.time() or not image_path.is_file():
        raise ImageInputError("图片编号无效或已过期")
    return {**metadata, "path": str(image_path), "thumbnail_path": str(thumb_path)}


def _histogram(image: Image.Image) -> tuple[float, ...]:
    bins = [0.0] * 48
    with image.resize((64, 64)) as reduced, reduced.convert("RGB") as rgb:
        for r, g, b in rgb.get_flattened_data():
            bins[(r * 16) // 256] += 1.0
            bins[16 + (g * 16) // 256] += 1.0
            bins[32 + (b * 16) // 256] += 1.0
    total = float(sum(bins)) or 1.0
    return tuple(value / total for value in bins)


def _file_signature(path: str | Path) -> tuple[str, int, int]:
    resolved = Path(path).expanduser().resolve(strict=True)
    stat = resolved.stat()
    if not resolved.is_file():
        raise ImageInputError("图片暂不可读取")
    return str(resolved), stat.st_mtime_ns, stat.st_size


def _oriented_dimensions(source: Image.Image) -> tuple[int, int]:
    width, height = source.size
    # PNG's override of getexif() decodes the entire image to find possible
    # trailing EXIF chunks. The base method reads the available header metadata
    # without turning thumbnail aspect checks into full original decodes.
    if Image.Image.getexif(source).get(274, 1) in {5, 6, 7, 8}:
        width, height = height, width
    return width, height


@lru_cache(maxsize=FEATURE_CACHE_SIZE)
def _cached_dimensions(signature: tuple[str, int, int]) -> tuple[int, int]:
    # Reading an image header obtains the real original aspect ratio without
    # decoding its pixels, including EXIF orientation for rotated JPEGs.
    with Image.open(signature[0]) as source:
        _validate_image_header(source)
        return _oriented_dimensions(source)


@lru_cache(maxsize=FEATURE_CACHE_SIZE)
def _cached_features(
    signature: tuple[str, int, int],
    original_signature: tuple[str, int, int] | None,
) -> ImageFeatures:
    with Image.open(signature[0]) as source:
        _validate_image_header(source)
        width, height = _cached_dimensions(original_signature) if original_signature else _oriented_dimensions(source)
        # Pillow's JPEG decoder can use a reduced DCT resolution; PNG and other
        # formats simply ignore draft() and still follow the same safe path.
        source.draft("RGB", FEATURE_PREVIEW_SIZE)
        source.load()
        ImageOps.exif_transpose(source, in_place=True)
        source.thumbnail(FEATURE_PREVIEW_SIZE)
        with source.convert("L") as grayscale, grayscale.resize((9, 8)) as gray:
            pixels = gray.get_flattened_data()
        dhash = 0
        for y in range(8):
            for x in range(8):
                dhash = (dhash << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
        return ImageFeatures(dhash=dhash, histogram=_histogram(source), width=width, height=height)


def clear_feature_cache() -> None:
    """Release the bounded, process-local cache (no persistent index is built)."""
    _cached_features.cache_clear()
    _cached_dimensions.cache_clear()


def extract_features(path: str | Path, *, original_path: str | Path | None = None) -> ImageFeatures:
    """Extract inexpensive features, optionally using the original's aspect.

    Eagle can supply a native thumbnail plus its validated original. Both file
    signatures participate in the cache key, so replacing either file or
    changing the original's dimensions invalidates its previous features.
    """
    try:
        signature = _file_signature(path)
        original_signature = _file_signature(original_path) if original_path is not None else None
        return _cached_features(signature, original_signature)
    except ImageInputError:
        raise
    except (OSError, ValueError, RuntimeError, UnidentifiedImageError, Image.DecompressionBombError):
        raise ImageInputError("图片暂不可读取") from None


def crop_image(path: str | Path, crop: dict[str, Any]) -> str:
    """Create a normalized crop beside a temporary upload and return its path."""
    if not isinstance(crop, dict):
        raise ImageInputError("裁剪区域格式无效")
    try:
        x, y = float(crop.get("x")), float(crop.get("y"))
        width, height = float(crop.get("width")), float(crop.get("height"))
    except (TypeError, ValueError):
        raise ImageInputError("裁剪区域格式无效") from None
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < width <= 1 and 0 < height <= 1 and x + width <= 1 and y + height <= 1):
        raise ImageInputError("裁剪区域超出图片范围")
    try:
        with Image.open(path) as source:
            _validate_image_header(source)
            source.load()
            ImageOps.exif_transpose(source, in_place=True)
            image = source
            left, top = int(round(x * image.width)), int(round(y * image.height))
            right = max(left + 1, int(round((x + width) * image.width)))
            bottom = max(top + 1, int(round((y + height) * image.height)))
            right, bottom = min(image.width, right), min(image.height, bottom)
            if right - left < 2 or bottom - top < 2:
                raise ImageInputError("裁剪区域太小")
            # Each search owns its crop so simultaneous requests using the same
            # image cannot overwrite a crop still being read by a model worker.
            destination = Path(path).with_name(Path(path).stem + "-crop-" + secrets.token_hex(8) + ".png")
            with image.crop((left, top, right, bottom)) as cropped:
                cropped.info.clear()
                cropped.save(destination, format="PNG", optimize=True)
            return str(destination)
    except ImageInputError:
        raise
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        raise ImageInputError("图片暂不可读取") from None


def similarity(left: ImageFeatures, right: ImageFeatures) -> float:
    """Return a stable 0..1 visual similarity score."""
    hamming = (left.dhash ^ right.dhash).bit_count() / 64.0
    # Histogram intersection is robust to small crop/resize differences.
    colour = sum(min(a, b) for a, b in zip(left.histogram, right.histogram))
    aspect = min(left.width / max(left.height, 1), right.width / max(right.height, 1)) / max(
        left.width / max(left.height, 1), right.width / max(right.height, 1)
    )
    return max(0.0, min(1.0, 0.62 * (1.0 - hamming) + 0.30 * colour + 0.08 * aspect))


def public_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Strip filesystem paths before returning upload metadata to clients."""
    return {
        key: metadata[key]
        for key in ("image_id", "filename", "mime_type", "width", "height", "bytes", "created_at", "expires_at")
        if key in metadata
    }

