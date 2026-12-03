import io
import os
from pathlib import Path
import struct
import time
import zlib

from PIL import Image, JpegImagePlugin, PngImagePlugin
import pytest

import image_features
from image_features import (
    ImageInputError, cleanup_uploads, crop_image, extract_features,
    public_metadata, save_uploaded_image, similarity, uploaded_image,
)


def image_bytes(colour="red", size=(80, 40), mode="RGB", **save_options):
    out = io.BytesIO()
    with Image.new(mode, size, colour) as image:
        image.save(out, format="PNG", **save_options)
    return out.getvalue()


def test_upload_normalizes_orientation_and_strips_exif_from_original_and_thumbnail(tmp_path):
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees.
    exif[315] = "PRIVATE-UPLOADER"
    exif[270] = "PRIVATE-LOCATION"
    result = save_uploaded_image(image_bytes(exif=exif), tmp_path, filename="../photo.png", content_type="image/png")
    assert (result["width"], result["height"]) == (40, 80)
    assert result["filename"] == "photo.png"
    for path in (result["path"], result["thumbnail_path"]):
        with Image.open(path) as saved:
            assert not saved.getexif()
            assert "exif" not in saved.info
        assert b"PRIVATE-" not in Path(path).read_bytes()
    assert uploaded_image(tmp_path, result["image_id"])["path"] == result["path"]
    assert not {"path", "thumbnail_path", "sha256", "expires_at_epoch"}.intersection(public_metadata(result))


def test_upload_preserves_transparency_and_limits_thumbnail_size(tmp_path):
    result = save_uploaded_image(image_bytes((12, 34, 56, 0), (1200, 600), "RGBA"), tmp_path)
    with Image.open(result["path"]) as saved:
        assert saved.mode == "RGBA" and saved.getpixel((0, 0)) == (12, 34, 56, 0)
    with Image.open(result["thumbnail_path"]) as thumb:
        assert thumb.size == (900, 450)


@pytest.mark.parametrize("raw,content_type,message", [
    (b"", "", "为空"),
    (b"not an image", "image/png", "损坏"),
    (image_bytes(), "text/plain", "不支持"),
])
def test_invalid_upload_does_not_leave_files(tmp_path, raw, content_type, message):
    with pytest.raises(ImageInputError, match=message):
        save_uploaded_image(raw, tmp_path, content_type=content_type)
    assert not (tmp_path / "reference-images").exists()


def test_upload_checks_byte_limit_before_opening(tmp_path, monkeypatch):
    monkeypatch.setattr(image_features, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(Image, "open", lambda *_: pytest.fail("oversized bytes were decoded"))
    with pytest.raises(ImageInputError, match="20MB"):
        save_uploaded_image(b"x" * 11, tmp_path)


def oversized_png_header():
    raw = bytearray(image_bytes(size=(2, 2)))
    raw[16:24] = struct.pack(">II", 9000, 9000)
    raw[29:33] = struct.pack(">I", zlib.crc32(raw[12:29]))
    return bytes(raw)


def test_pixel_limit_is_checked_before_decode_for_upload_features_and_crop(tmp_path, monkeypatch):
    raw = oversized_png_header()
    path = tmp_path / "too-large.png"
    path.write_bytes(raw)
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", lambda *_: pytest.fail("pixel limit checked after decoding"))
    with pytest.raises(ImageInputError, match="6400"):
        save_uploaded_image(raw, tmp_path)
    with pytest.raises(ImageInputError):
        extract_features(path)
    with pytest.raises(ImageInputError):
        crop_image(path, {"x": 0, "y": 0, "width": 1, "height": 1})


def test_truncated_image_is_rejected_during_upload_and_feature_extraction(tmp_path):
    raw = image_bytes()[:50]
    path = tmp_path / "broken.png"
    path.write_bytes(raw)
    with pytest.raises(ImageInputError):
        save_uploaded_image(raw, tmp_path)
    with pytest.raises(ImageInputError):
        extract_features(path)


@pytest.mark.parametrize("image_id", ["../outside", "not-a-query", "A" * 32, ""])
def test_upload_lookup_rejects_invalid_identifiers(tmp_path, image_id):
    with pytest.raises(ImageInputError, match="无效或已过期"):
        uploaded_image(tmp_path, image_id)


def test_expired_uploads_and_their_crops_are_cleaned_but_active_images_remain(tmp_path, monkeypatch):
    monkeypatch.setattr(image_features.time, "time", lambda: 1000)
    expired = save_uploaded_image(image_bytes(), tmp_path, ttl_seconds=1)
    active = save_uploaded_image(image_bytes(), tmp_path, ttl_seconds=60)
    cropped = crop_image(expired["path"], {"x": 0, "y": 0, "width": 0.5, "height": 1})
    monkeypatch.setattr(image_features.time, "time", lambda: 1002)
    with pytest.raises(ImageInputError, match="已过期"):
        uploaded_image(tmp_path, expired["image_id"], cleanup=False)
    assert cleanup_uploads(tmp_path) == 1
    assert not Path(cropped).exists()
    assert Path(uploaded_image(tmp_path, active["image_id"])["path"]).exists()


@pytest.mark.parametrize("metadata", ["not JSON", "[]", '{"expires_at_epoch": "NaN"}'])
def test_corrupt_metadata_does_not_crash_lookup_or_stale_cleanup(tmp_path, metadata):
    result = save_uploaded_image(image_bytes(), tmp_path)
    directory = Path(result["path"]).parent
    (directory / "metadata.json").write_text(metadata)
    os.utime(directory, (1, 1))
    with pytest.raises(ImageInputError):
        uploaded_image(tmp_path, result["image_id"], cleanup=False)
    assert cleanup_uploads(tmp_path, now=time.time() + image_features.UPLOAD_TTL_SECONDS) == 1


@pytest.mark.parametrize("target", ["directory", "metadata.json", "image.png", "thumbnail.png", "root"])
def test_upload_store_never_follows_symlinks_for_read_or_cleanup(tmp_path, target):
    data = tmp_path / "data"
    result = save_uploaded_image(image_bytes(), data)
    directory = Path(result["path"]).parent
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "keep.txt"
    protected.write_text("do not remove")
    linked = data / "reference-images" if target == "root" else (directory if target == "directory" else directory / target)
    if linked.is_dir():
        moved = outside / "moved"
        linked.rename(moved)
        linked.symlink_to(moved, target_is_directory=True)
    else:
        linked.unlink()
        linked.symlink_to(protected)
    with pytest.raises(ImageInputError):
        uploaded_image(data, result["image_id"], cleanup=False)
    cleanup_uploads(data, now=time.time() + 100_000)
    assert protected.read_text() == "do not remove"


def test_crop_selects_requested_pixels_and_multiple_searches_do_not_overwrite(tmp_path):
    path = tmp_path / "halves.png"
    with Image.new("RGB", (100, 60), "red") as image:
        image.paste("blue", (50, 0, 100, 60))
        image.save(path)
    left = crop_image(path, {"x": 0, "y": 0, "width": 0.5, "height": 1})
    right = crop_image(path, {"x": 0.5, "y": 0, "width": 0.5, "height": 1})
    assert left != right
    with Image.open(left) as image:
        assert image.size == (50, 60) and image.getpixel((20, 20)) == (255, 0, 0)
    with Image.open(right) as image:
        assert image.size == (50, 60) and image.getpixel((20, 20)) == (0, 0, 255)


@pytest.mark.parametrize("crop", [
    None, {}, {"x": "bad", "y": 0, "width": 1, "height": 1},
    {"x": -0.1, "y": 0, "width": 1, "height": 1},
    {"x": 0.5, "y": 0, "width": 1, "height": 1},
    {"x": float("nan"), "y": 0, "width": 1, "height": 1},
    {"x": 0, "y": 0, "width": 0.001, "height": 0.001},
])
def test_crop_rejects_invalid_or_tiny_selection(tmp_path, crop):
    path = tmp_path / "reference.png"
    path.write_bytes(image_bytes())
    with pytest.raises(ImageInputError):
        crop_image(path, crop)
    assert list(tmp_path.glob("*-crop*.png")) == []


def test_colour_and_aspect_features_rank_the_matching_image_first(tmp_path):
    paths = []
    for name, colour, size in (("query", "red", (80, 40)), ("resize", "red", (40, 20)),
                               ("other-colour", "blue", (80, 40)), ("other-aspect", "red", (40, 80))):
        path = tmp_path / (name + ".png")
        path.write_bytes(image_bytes(colour, size))
        paths.append(path)
    query, resized, different_colour, different_aspect = map(extract_features, paths)
    assert similarity(query, resized) == pytest.approx(1.0)
    assert similarity(query, different_colour) < similarity(query, resized)
    assert similarity(query, different_aspect) < similarity(query, resized)
    assert len(query.histogram) == 48 and sum(query.histogram) == pytest.approx(1)


def test_feature_cache_reuses_decode_and_invalidates_when_file_changes(tmp_path, monkeypatch):
    image_features.clear_feature_cache()
    path = tmp_path / "cached.png"
    path.write_bytes(image_bytes("red"))
    original_open = Image.open
    opened = []

    def tracked_open(value, *args, **kwargs):
        opened.append(value)
        return original_open(value, *args, **kwargs)

    monkeypatch.setattr(Image, "open", tracked_open)
    red = extract_features(path)
    assert extract_features(path) == red and len(opened) == 1
    original_mtime = path.stat().st_mtime_ns
    path.write_bytes(image_bytes("blue"))
    os.utime(path, ns=(original_mtime + 1_000_000, original_mtime + 1_000_000))
    blue = extract_features(path)
    assert len(opened) == 2 and blue.histogram != red.histogram
    path.unlink()
    with pytest.raises(ImageInputError):
        extract_features(path)


def test_thumbnail_cache_includes_original_signature_and_preserves_its_aspect(tmp_path, monkeypatch):
    image_features.clear_feature_cache()
    original = tmp_path / "original.png"
    thumbnail = tmp_path / "thumbnail.png"
    original.write_bytes(image_bytes(size=(400, 100)))
    thumbnail.write_bytes(image_bytes(size=(40, 40)))
    actual_load = PngImagePlugin.PngImageFile.load

    def guarded_load(self, *args, **kwargs):
        assert getattr(self, "filename", "") != str(original), "reading original aspect decoded PNG pixels"
        return actual_load(self, *args, **kwargs)

    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", guarded_load)
    first = extract_features(thumbnail, original_path=original)
    assert (first.width, first.height) == (400, 100)
    previous_mtime = original.stat().st_mtime_ns
    original.write_bytes(image_bytes(size=(100, 400)))
    os.utime(original, ns=(previous_mtime + 1_000_000, previous_mtime + 1_000_000))
    second = extract_features(thumbnail, original_path=original)
    assert (second.width, second.height) == (100, 400)
    assert first.histogram == second.histogram
    assert image_features._cached_features.cache_info().misses == 2
    previous_thumb_mtime = thumbnail.stat().st_mtime_ns
    thumbnail.write_bytes(image_bytes("blue", size=(40, 40)))
    os.utime(thumbnail, ns=(previous_thumb_mtime + 1_000_000, previous_thumb_mtime + 1_000_000))
    third = extract_features(thumbnail, original_path=original)
    assert (third.width, third.height) == (100, 400) and third.histogram != second.histogram
    assert image_features._cached_features.cache_info().misses == 3
    assert image_features._cached_features.cache_info().maxsize == image_features.FEATURE_CACHE_SIZE


def test_jpeg_draft_reduces_decoder_resolution_but_preserves_oriented_original_dimensions(tmp_path, monkeypatch):
    image_features.clear_feature_cache()
    path = tmp_path / "large.jpg"
    exif = Image.Exif()
    exif[274] = 6
    with Image.new("RGB", (3200, 1600), "red") as image:
        image.save(path, format="JPEG", exif=exif)
    actual_load = JpegImagePlugin.JpegImageFile.load
    decode_sizes = []

    def tracked_load(self, *args, **kwargs):
        decode_sizes.append(self.size)
        return actual_load(self, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", tracked_load)
    features = extract_features(path)
    assert (features.width, features.height) == (1600, 3200)
    assert decode_sizes and decode_sizes[0][0] < 3200 and decode_sizes[0][1] < 1600
