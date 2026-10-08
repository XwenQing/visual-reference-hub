"""Read an OpenAI-compatible model directory without running model inference.

The wire shape is GET /models -> {"data": [{"id": "..."}, ...]}:
https://developers.openai.com/api/reference/resources/models/methods/list
Only model IDs leave this module. Credentials and raw provider errors never do.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx


_TIMEOUT_SECONDS = 15.0
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_MODELS = 2000
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MODEL_PUNCTUATION = frozenset("-._:/+@")
_INVALID_URL = "模型 API 地址无效；请填写不含账号、密码、查询参数或片段的 HTTP(S) Base URL。"
_INVALID_CATALOG = "模型目录返回格式无效；接口应返回 data 数组和模型 id。"


def normalize_base_url(base_url: str) -> str:
    """Validate and canonicalize an API base URL or its inference endpoint."""
    if not isinstance(base_url, str) or not base_url.strip() or len(base_url) > 2048 or _CONTROLS.search(base_url):
        raise ValueError(_INVALID_URL)
    value = base_url.strip()
    if not value.isprintable() or any(char.isspace() for char in value) or any(char in value for char in ("\\", "?", "#")):
        raise ValueError(_INVALID_URL)
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        if parsed.netloc.endswith(":") or (port is not None and not 1 <= port <= 65535) or "%" in host:
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            host = host.rstrip(".").encode("idna").decode("ascii").lower()
            if len(host) > 253 or not all(_DOMAIN_LABEL.fullmatch(label) for label in host.split(".")):
                raise ValueError()
        else:
            host = address.compressed.lower()
            if address.version == 6:
                host = "[" + host + "]"
        authority = host
        if port is not None and port != (443 if parsed.scheme == "https" else 80):
            authority += ":" + str(port)
        path = parsed.path.rstrip("/")
        for suffix in ("/chat/completions", "/responses"):
            if path.endswith(suffix):
                path = path[:-len(suffix)].rstrip("/")
                break
        return urlunsplit((parsed.scheme, authority, path, "", ""))
    except (ValueError, UnicodeError):
        raise ValueError(_INVALID_URL) from None


def _local_endpoint(base_url: str) -> bool:
    hostname = urlsplit(base_url).hostname
    if hostname == "localhost":
        return True
    try:
        address = ipaddress.ip_address(hostname or "")
    except ValueError:
        return False
    return address.is_loopback or bool(getattr(address, "ipv4_mapped", None) and address.ipv4_mapped.is_loopback)


async def _read_directory(base_url: str, api_key: str) -> bytes:
    headers = {"User-Agent": "ReferenceHub/0.2", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    try:
        # Unlike per-socket timeouts, this also bounds slow streamed responses.
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
                async with client.stream("GET", base_url + "/models", headers=headers) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError("模型目录接口返回重定向；请填写最终 Base URL。")
                    if response.status_code in {401, 403}:
                        raise ValueError("模型目录认证失败；请检查 API 密钥和接口权限。")
                    if response.status_code == 429:
                        raise ValueError("模型目录请求受限；请稍后重试。")
                    if response.status_code != 200:
                        raise ValueError("模型目录请求失败；请检查 Base URL 或接口服务。")
                    try:
                        content_length = int(response.headers.get("content-length", "0"))
                    except ValueError:
                        content_length = 0
                    if content_length > _MAX_RESPONSE_BYTES:
                        raise ValueError("模型目录响应超过 1 MB，已停止读取。")
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(chunks) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise ValueError("模型目录响应超过 1 MB，已停止读取。")
                        chunks.extend(chunk)
                    return bytes(chunks)
    except (TimeoutError, httpx.TimeoutException):
        raise ValueError("模型目录请求超时；请检查接口连接后重试。") from None
    except httpx.HTTPError:
        raise ValueError("无法连接模型目录接口；请检查 Base URL 和网络连接。") from None


def discover_models(config: dict) -> dict:
    """Return sanitized, deduplicated model IDs for explicitly supplied config.

    No model name is required. No environment lookup, persistence, inference,
    retry, pagination request, or redirect is performed.
    """
    if not isinstance(config, dict):
        raise ValueError("模型目录配置格式无效。")
    base_url = normalize_base_url(config.get("base_url"))
    api_key = config.get("api_key", "")
    if not isinstance(api_key, str) or len(api_key) > 8192 or _CONTROLS.search(api_key):
        raise ValueError("模型 API 密钥配置无效。")
    api_key = api_key.strip()
    if api_key and (not api_key.isascii() or any(not 33 <= ord(char) <= 126 for char in api_key)):
        raise ValueError("模型 API 密钥配置无效。")
    if api_key and api_key in unquote(base_url):
        raise ValueError("模型 API 密钥应单独配置，不可放入 Base URL。")
    if not api_key and not _local_endpoint(base_url):
        raise ValueError("非本机模型接口需要 API 密钥；请在设置中提供 API key。")
    raw = asyncio.run(_read_directory(base_url, api_key))
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError(_INVALID_CATALOG) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError(_INVALID_CATALOG)
    entries = payload["data"]
    if len(entries) > _MAX_MODELS:
        raise ValueError("模型目录超过 2000 条；请缩小接口返回范围后重试。")
    identifiers = set()
    for entry in entries:
        identifier = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 150:
            continue
        if any(not (char.isalnum() or char in _MODEL_PUNCTUATION) for char in identifier):
            continue
        if api_key and api_key in identifier:
            continue
        identifiers.add(identifier)
    models = [{"id": identifier} for identifier in sorted(identifiers)]
    return {"base_url": base_url, "models": models, "count": len(models)}
