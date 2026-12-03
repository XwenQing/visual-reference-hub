from __future__ import annotations
import hashlib
import ipaddress
import math
import os
import socket
import statistics
import tempfile
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import httpx
from PIL import Image
from .config import now
from .collectors.base import PlatformCircuitBreaker

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS
REFERERS = {"pixiv": "https://www.pixiv.net/", "weibo": "https://weibo.com/"}


def _validate_media_url(url: str, resolve_dns: bool = True) -> urlparse.__class__:
    """Validate media URL scheme/host and reject loopback, LAN, and private IPs."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.port not in {None, 80, 443}:
        raise ValueError("Invalid media URL")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("Non-public media host")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise ValueError("Non-public media IP")
        return parsed
    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror:
            raise ValueError("Unable to resolve media host") from None
        if not infos:
            raise ValueError("Unable to resolve media host")
        for info in infos:
            ip_str = info[4][0].split("%", 1)[0]
            addr = ipaddress.ip_address(ip_str)
            if not addr.is_global:
                raise ValueError("Non-public media IP")
    return parsed


def image_hashes(image):
    gray = image.convert("L")
    pixels = list(gray.resize((9, 8), RESAMPLE).getdata())
    dhash = sum((pixels[y * 9 + x] > pixels[y * 9 + x + 1]) << (y * 8 + x) for y in range(8) for x in range(8))
    data = list(gray.resize((32, 32), RESAMPLE).getdata())
    cosines = [[math.cos((2 * x + 1) * u * math.pi / 64) for x in range(32)] for u in range(8)]
    rows = [[sum(data[y * 32 + x] * cosines[u][x] for x in range(32)) for u in range(8)] for y in range(32)]
    dct = [sum(rows[y][u] * cosines[v][y] for y in range(32)) for v in range(8) for u in range(8)]
    median = statistics.median(dct[1:])
    phash = sum((value > median) << i for i, value in enumerate(dct))
    return "%016x" % dhash, "%016x" % phash


def inspect_image(path):
    path = Path(path)
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        image.load()
        width, height = image.size
        dhash, phash = image_hashes(image)
        mime = Image.MIME.get(image.format, "application/octet-stream")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"local_path": str(path.resolve()), "file_size_bytes": path.stat().st_size, "sha256": digest.hexdigest(), "phash": phash, "width": width, "height": height, "mime_type": mime}, dhash


class Downloader:
    def __init__(self, staging, breaker=None, client=None, max_bytes=100 * 1024 * 1024):
        self.staging = Path(staging)
        self.breaker = breaker or PlatformCircuitBreaker()
        self._own_client = client is None
        self.client = client or httpx.Client(timeout=30, trust_env=False, follow_redirects=False)
        self.max_bytes = max_bytes

    def download(self, candidate):
        platform, url = candidate["platform"], candidate["image_url"]
        self.breaker.assert_active(platform)
        if candidate["download"]["is_original_res"] is not True:
            raise ValueError("Original resolution must be confirmed from browser detail page")
        parsed = _validate_media_url(url, resolve_dns=self._own_client)
        if platform == "x_twitter" and parsed.hostname == "pbs.twimg.com" and parse_qs(parsed.query).get("name") != ["orig"] and not url.endswith(":orig"):
            raise ValueError("X media must use name=orig")
        host = parsed.hostname or ''
        referer = 'https://weibo.com/' if host == 'sinaimg.cn' or host.endswith('.sinaimg.cn') else REFERERS.get(platform)
        headers = {"Referer": referer} if referer else {}
        self.staging.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=str(self.staging), suffix=".part")
        try:
            with os.fdopen(fd, "wb") as stream:
                with self.client.stream("GET", url, headers=headers) as response:
                    # Inspect challenge before reading any media; never retry a blocked platform.
                    self.breaker.observe(platform, response.status_code)
                    response.raise_for_status()
                    size = 0
                    prefix = bytearray()
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise ValueError("Media exceeds size limit")
                        if len(prefix) < 65536:
                            prefix.extend(chunk[:65536 - len(prefix)])
                            looks_html = bytes(prefix).lstrip().lower().startswith((b"<!doctype html", b"<html"))
                            if "text" in response.headers.get("content-type", "") or looks_html:
                                self.breaker.observe(platform, response.status_code, prefix.decode("utf-8", "replace"))
                        stream.write(chunk)
                    if "text" in response.headers.get("content-type", "") or bytes(prefix).lstrip().lower().startswith((b"<!doctype html", b"<html")):
                        raise ValueError("Expected image, got text")
                stream.flush()
                os.fsync(stream.fileno())
            metadata, _ = inspect_image(temporary)
            extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(metadata["mime_type"], ".img")
            destination = self.staging / (candidate["candidate_id"] + extension)
            os.replace(temporary, destination)
            metadata.update(local_path=str(destination.resolve()), status="downloaded", is_original_res=True, headers_used={"referer_applied": bool(headers), "referer_domain": urlparse(headers.get("Referer", "")).netloc or None}, downloaded_at=now())
            candidate["download"] = metadata
            candidate["state"] = "downloaded"
            return candidate
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
