from __future__ import annotations
import hashlib
import ipaddress
import math
import os
import socket
import statistics
import tempfile
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from urllib.parse import urlparse, urlsplit, parse_qs
import httpx
from PIL import Image
from .config import now
from .collectors.base import PlatformCircuitBreaker

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS
REFERERS = {"pixiv": "https://www.pixiv.net/", "weibo": "https://weibo.com/"}
_TUN_FAKE_IP_NETWORKS = (
    ipaddress.ip_network("198.18.0.0/15"),  # RFC 2544 IPv4 benchmarking (TUN Fake-IP)
    ipaddress.ip_network("2001:2::/48"),    # RFC 5180 IPv6 benchmarking (TUN Fake-IP)
)
_TUN_FAKE_IP = _TUN_FAKE_IP_NETWORKS[0]
_LOCAL_SUFFIXES = ("localhost", "local", "internal")
_NON_PUBLIC_SUFFIXES = {"test", "example", "invalid", "onion", "home", "lan", "corp", "intranet", "arpa"}
_DNS_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="media-preflight-dns")
MEDIA_HOSTS = {"pixiv": ("i.pximg.net", "pximg.net"), "artstation": ("artstation.com",),
               "weibo": ("sinaimg.cn",), "x_twitter": ("pbs.twimg.com",),
               "pinterest": ("pinimg.com",), "xiaohongshu": ("xhscdn.com",)}


def is_tun_fake_ip(addr) -> bool:
    """Return True only for RFC 2544 IPv4 or RFC 5180 IPv6 TUN Fake-IP addresses."""
    return any(addr in network for network in _TUN_FAKE_IP_NETWORKS)


class MediaSecurityError(ValueError):
    def __init__(self, code, message="媒体地址不符合安全策略"):
        self.code = code
        super().__init__(message)


class DownloadFailure(ValueError):
    """A safe, structured media failure that keeps old ValueError handlers working."""

    def __init__(self, error):
        self.error = error
        super().__init__(error["error_code"])


class ProxyConfigurationError(ValueError):
    pass


def _proxy_value(url, environ=None):
    env = os.environ if environ is None else environ
    custom = str(env.get("REFERENCE_HUB_MEDIA_PROXY", "")).strip()
    scheme = urlsplit(url).scheme.lower() if url else "https"
    standard = (env.get("HTTPS_PROXY") or env.get("https_proxy") or
                env.get("HTTP_PROXY") or env.get("http_proxy") or "") if scheme == "https" else (
                env.get("HTTP_PROXY") or env.get("http_proxy") or
                env.get("HTTPS_PROXY") or env.get("https_proxy") or "")
    value = custom or str(standard).strip()
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (parsed.scheme.lower() not in {"http", "https", "socks5"} or not parsed.hostname
                or (port is not None and not 1 <= port <= 65535) or parsed.fragment):
            raise ValueError
    except ValueError:
        raise ProxyConfigurationError("invalid_proxy") from None
    return value


def _public_fqdn_for_tun(host):
    """Conservative public-host shape check used only for the RFC 2544 exception."""
    try:
        ascii_host = host.rstrip(".").encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return False
    labels = ascii_host.split(".")
    if len(labels) < 2 or any(not label or len(label) > 63 or not label[0].isalnum()
                              or not label[-1].isalnum()
                              or any(not (c.isalnum() or c == "-") for c in label)
                              for label in labels):
        return False
    tld = labels[-1]
    if tld in _NON_PUBLIC_SUFFIXES or len(tld) < 2:
        return False
    # TLDs are alphabetic or IDN A-labels. Numeric/single-label pseudo-hosts
    # must never gain the Fake-IP exception.
    return tld.isalpha() or (tld.startswith("xn--") and len(tld) > 4)


def _resolve_addresses(host, port):
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def _validate_media_url(url: str, resolve_dns: bool = True, *, resolver=None, metadata=None,
                        platform=None, fake_ip_policy=None) -> urlparse.__class__:
    """Validate media URLs, allowing only public names or the narrow TUN Fake-IP case."""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except (TypeError, ValueError):
        raise MediaSecurityError("media_url_invalid", "媒体地址格式无效") from None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or port not in {None, 80, 443}):
        raise MediaSecurityError("media_url_invalid", "媒体地址格式无效")
    host = parsed.hostname.lower().rstrip(".")
    if any(host == suffix or host.endswith("." + suffix) for suffix in _LOCAL_SUFFIXES):
        raise MediaSecurityError("media_host_non_public", "媒体主机不允许")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise MediaSecurityError("media_host_non_public", "媒体地址不允许")
        if metadata is not None:
            metadata["dns_mode"] = "direct"
        return parsed
    if resolve_dns:
        resolver = resolver or _resolve_addresses
        try:
            infos = resolver(host, port or (443 if parsed.scheme == "https" else 80))
        except (socket.gaierror, OSError, TimeoutError):
            raise MediaSecurityError("dns_unresolvable", "媒体主机无法解析") from None
        if not infos:
            raise MediaSecurityError("dns_unresolvable", "媒体主机无法解析")
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
            except (ValueError, IndexError, TypeError):
                raise MediaSecurityError("dns_unresolvable", "媒体主机无法解析") from None
        has_fake_ip = any(is_tun_fake_ip(addr) for addr in addresses)
        if has_fake_ip:
            domains = MEDIA_HOSTS.get(platform, ())
            host_allowed = any(host == domain or host.endswith("." + domain) for domain in domains)
            policy = fake_ip_policy or os.environ.get("REFERENCE_HUB_FAKE_IP_POLICY", "allowlist").strip().lower()
            if (not _public_fqdn_for_tun(host) or not host_allowed or policy != "allowlist"
                    or any(not is_tun_fake_ip(addr) for addr in addresses)):
                raise MediaSecurityError("download_fake_ip_blocked", "媒体地址解析到不允许的 Fake-IP 段")
            if metadata is not None:
                metadata["dns_mode"] = "tun_fake_ip"
        else:
            if any(not addr.is_global for addr in addresses):
                raise MediaSecurityError("media_host_non_public", "媒体地址不允许")
            if metadata is not None:
                metadata["dns_mode"] = "direct"
    return parsed


def diagnose_download(url: str | None, *, resolver=None, environ=None, timeout=1.5, platform=None) -> dict:
    """Bounded, secret-free DNS/proxy preflight for one candidate URL."""
    env = os.environ if environ is None else environ
    raw_proxy = str(env.get("REFERENCE_HUB_MEDIA_PROXY") or env.get("HTTPS_PROXY") or env.get("https_proxy")
                   or env.get("HTTP_PROXY") or env.get("http_proxy") or "").strip()
    result = {"ok": False, "stage": "input", "error_code": None, "dns_mode": "unknown",
              "proxy_configured": bool(raw_proxy), "user_message": "", "next_action": "", "technical_detail": ""}
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        result.update(error_code="media_url_required", user_message="请提供待检查的图片地址。",
                      next_action="传入一条候选图片 URL 后重试。")
        return result
    try:
        _proxy_value(url, env)
    except ProxyConfigurationError:
        result.update(stage="proxy", error_code="invalid_proxy_configuration",
                      user_message="代理设置格式无法识别。", next_action="检查参考图下载代理地址；不要粘贴包含令牌的日志。",
                      technical_detail="proxy_url_parse_failed")
        return result
    dns_metadata = {}
    dns_resolver = resolver or _resolve_addresses
    future = _DNS_POOL.submit(_validate_media_url, url, True, resolver=dns_resolver, metadata=dns_metadata,
                              platform=platform)
    try:
        future.result(timeout=max(0.05, min(float(timeout), 2.0)))
    except FutureTimeout:
        future.cancel()
        result.update(stage="dns", error_code="dns_timeout", user_message="图片域名解析超时。",
                      next_action="检查网络或代理设置后重试。", technical_detail="resolver_timeout")
        return result
    except ValueError as exc:
        reason = str(exc)
        if isinstance(exc, MediaSecurityError):
            code = exc.code
            stage = "dns" if code == "dns_unresolvable" else "validation"
            message = str(exc)
            action = "检查域名解析和下载网络后重试。" if stage == "dns" else "确认媒体来源地址符合安全策略。"
        else:
            code, stage, message, action = "dns_unresolvable", "dns", "图片域名无法解析。", "检查 DNS 或网络后重试。"
        result.update(stage=stage, error_code=code, user_message=message, next_action=action,
                      technical_detail=reason.replace(" ", "_")[:80])
        return result
    except OSError as exc:
        result.update(stage="dns", error_code="dns_resolution_failed", user_message="图片域名无法解析。",
                      next_action="检查 DNS 或代理设置后重试。", technical_detail=type(exc).__name__[:80])
        return result
    result.update(ok=True, stage="complete", dns_mode=dns_metadata.get("dns_mode", "direct"),
                  user_message="下载地址预检通过。", next_action="可以开始采集下载。", technical_detail="")
    return result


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
        self.proxy_configured = False
        self.proxy_error = False
        if client is None:
            env_proxy = bool(os.environ.get("REFERENCE_HUB_MEDIA_PROXY") or os.environ.get("HTTPS_PROXY")
                             or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY")
                             or os.environ.get("http_proxy"))
            self.proxy_configured = env_proxy
            kwargs = {"timeout": 30, "trust_env": False, "follow_redirects": False}
            self.client = httpx.Client(**kwargs)
        else:
            self.client = client
        self.max_bytes = max_bytes

    @staticmethod
    def _failure(candidate, code, stage, message, next_action, technical="", recoverable=True):
        error = {"error_code": code, "failed_stage": stage, "user_message": message,
                 "recoverable": bool(recoverable), "next_action": next_action,
                 "run_id": candidate.get("run_id"), "technical_detail": str(technical)[:120]}
        candidate.setdefault("download", {}).update(status="failed", error=error)
        return DownloadFailure(error)

    def download(self, candidate):
        platform, url = candidate["platform"], candidate["image_url"]
        self.breaker.assert_active(platform)
        stage = "download"
        temporary = None
        try:
            if self.proxy_error:
                raise self._failure(candidate, "invalid_proxy_configuration", "proxy",
                                    "下载代理设置格式无法识别。", "检查参考图下载代理地址后重试。",
                                    "proxy_url_parse_failed")
            if candidate["download"]["is_original_res"] is not True:
                raise self._failure(candidate, "original_res_unconfirmed", stage,
                                    "尚未确认这是原图地址。", "使用来源页面提供的原图地址后重试。",
                                    "original_resolution_unconfirmed")
            dns_meta = {}
            parsed = _validate_media_url(url, resolve_dns=self._own_client, metadata=dns_meta, platform=platform)
            if platform == "x_twitter" and parsed.hostname == "pbs.twimg.com" and parse_qs(parsed.query).get("name") != ["orig"] and not url.endswith(":orig"):
                raise self._failure(candidate, "non_original_media", stage,
                                    "X 图片地址不是原图规格。", "使用 name=orig 的图片地址后重试。",
                                    "x_media_not_original")
            host = parsed.hostname or ''
            referer = 'https://weibo.com/' if host == 'sinaimg.cn' or host.endswith('.sinaimg.cn') else REFERERS.get(platform)
            headers = {"Referer": referer} if referer else {}
            self.staging.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(dir=str(self.staging), suffix=".part")
            stage = "download"
            with os.fdopen(fd, "wb") as stream:
                with self.client.stream("GET", url, headers=headers) as response:
                    # Inspect challenge before reading any media; never retry a blocked platform.
                    self.breaker.observe(platform, response.status_code)
                    if response.is_redirect or response.is_informational:
                        raise self._failure(candidate, "download_redirect_refused", stage,
                                            "图片服务器要求跳转，出于安全考虑未跟随。", "检查来源图片地址后重试。",
                                            "redirect_disabled")
                    response.raise_for_status()
                    size = 0
                    prefix = bytearray()
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise self._failure(candidate, "media_too_large", stage,
                                                "图片文件超过允许大小。", "选择较小的原图后重试。", "size_limit")
                        if len(prefix) < 65536:
                            prefix.extend(chunk[:65536 - len(prefix)])
                            looks_html = bytes(prefix).lstrip().lower().startswith((b"<!doctype html", b"<html"))
                            if "text" in response.headers.get("content-type", "") or looks_html:
                                self.breaker.observe(platform, response.status_code, prefix.decode("utf-8", "replace"))
                        stream.write(chunk)
                    if "text" in response.headers.get("content-type", "") or bytes(prefix).lstrip().lower().startswith((b"<!doctype html", b"<html")):
                        raise self._failure(candidate, "media_not_image", stage,
                                            "图片地址返回了网页内容，不是图片。", "检查来源页面是否要求登录或验证。",
                                            "html_or_text_response")
                stream.flush()
                os.fsync(stream.fileno())
            stage = "inspection"
            metadata, _ = inspect_image(temporary)
            extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(metadata["mime_type"], ".img")
            destination = self.staging / (candidate["candidate_id"] + extension)
            os.replace(temporary, destination)
            temporary = None
            metadata.update(local_path=str(destination.resolve()), status="downloaded", is_original_res=True,
                            dns_mode=dns_meta.get("dns_mode", "direct"), proxy_configured=self.proxy_configured,
                            headers_used={"referer_applied": bool(headers), "referer_domain": urlparse(headers.get("Referer", "")).netloc or None}, downloaded_at=now())
            candidate["download"] = metadata
            candidate["state"] = "downloaded"
            return candidate
        except DownloadFailure:
            raise
        except Exception as exc:
            if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
                code, message, action = "timeout", "下载图片时网络超时。", "检查网络或代理后重试。"
            elif isinstance(exc, httpx.HTTPStatusError):
                code, message, action = "download_http_error", "图片服务器拒绝或无法提供图片。", "确认来源仍可访问后重试。"
            elif isinstance(exc, httpx.RequestError):
                code, message, action = "network_error", "无法连接图片服务器。", "检查网络、DNS 或下载代理后重试。"
            elif isinstance(exc, (OSError, PermissionError)) and stage == "download":
                code, message, action = "download_storage_error", "无法保存图片到本机暂存目录。", "检查磁盘空间和文件权限后重试。"
            elif stage == "inspection":
                code, message, action = "media_not_image", "下载内容无法作为有效图片读取。", "重新获取原图地址后重试。"
            elif isinstance(exc, MediaSecurityError):
                code = exc.code
                message = str(exc)
                action = "检查媒体地址和 DNS 后重试；安全策略不会允许访问内网地址。"
            elif isinstance(exc, ValueError):
                raw = str(exc)
                if raw == "Non-public media host":
                    code, message, action = "media_host_non_public", "图片地址指向本地或内部主机。", "改用公开图片地址。"
                elif raw == "Non-public media IP":
                    code, message, action = "media_host_non_public", "图片地址解析到受保护的非公网 IP。", "检查来源域名和 DNS；不要关闭地址保护。"
                elif raw == "Unable to resolve media host":
                    code, message, action = "dns_unresolvable", "图片域名无法解析。", "检查 DNS 或网络后重试。"
                else:
                    code, message, action = "media_url_invalid", "图片地址未通过安全校验。", "确认使用公开 HTTP/HTTPS 图片地址后重试。"
            else:
                code, message, action = "download_error", "下载图片时发生错误。", "稍后重试；如持续失败请提供运行编号。"
            raise self._failure(candidate, code, stage, message, action, type(exc).__name__) from None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
