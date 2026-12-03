"""OpenAI-compatible model HTTP backend, with injected or environment credentials.

The public interface matches ai_engine plus keyword-only ``api_config`` and an
optional ``on_request()`` callback for counting HTTP model-request attempts.
No credential, request payload, or raw provider error is logged or saved here.

Wire formats were checked against the official primary documentation:
https://developers.openai.com/api/docs/guides/images-vision
https://developers.openai.com/api/docs/guides/structured-outputs
https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress
from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

from ai_engine import (
    AIError, AIUnavailable, AICancelled, _OutputShapeError,
    _PLAN_SCHEMA, _SAFETY_INSTRUCTIONS, _brief_input, _check_cancel,
    _classification_schema, _prepare_image, _private_parent, _string_list,
    _validate_classification, _validate_plan,
)


_BATCH_SIZE = 6
_BATCH_TIMEOUT = 90.0
_POLL_INTERVAL = 0.1
_MAX_RESPONSE_BYTES = 256 * 1024
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x20\x7f]")
_FORMATS = {"chat_completions", "responses"}
_ENDPOINTS = {"chat_completions": "/chat/completions", "responses": "/responses"}


@dataclass(frozen=True)
class _Config:
    base_url: str
    model: str
    api_format: str
    api_key: str = field(repr=False)

    @property
    def endpoint(self) -> str:
        return self.base_url + _ENDPOINTS[self.api_format]


class _SchemaRejected(Exception):
    """Only an unsupported/invalid structured-output setting may downgrade."""


def _config_value(config: dict[str, Any], key: str, env_names: tuple[str, ...], default: Any = "") -> Any:
    # An explicit empty value intentionally overrides any inherited environment.
    if key in config:
        return config[key]
    for name in env_names:
        if name in os.environ:
            return os.environ[name]
    return default


def _normalize_config(api_config: dict[str, Any] | None) -> _Config:
    if api_config is None:
        api_config = {}
    if not isinstance(api_config, dict):
        raise AIUnavailable("模型 API 配置格式无效。")
    base_url = _config_value(api_config, "base_url", ("VISUAL_REFERENCE_API_BASE_URL", "OPENAI_BASE_URL"))
    model = _config_value(api_config, "model", ("VISUAL_REFERENCE_API_MODEL", "OPENAI_MODEL"))
    key = _config_value(api_config, "api_key", ("VISUAL_REFERENCE_API_KEY", "OPENAI_API_KEY"))
    api_format = _config_value(api_config, "api_format", ("VISUAL_REFERENCE_API_FORMAT",), "chat_completions")
    if not isinstance(base_url, str) or not base_url.strip() or len(base_url) > 2048:
        raise AIUnavailable("请配置模型 API 的 Base URL。")
    base_url = base_url.strip()
    if _CONTROL_CHARACTERS.search(base_url):
        raise AIUnavailable("模型 API 地址无效；请使用完整的 HTTP 或 HTTPS 地址。")
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or (port is not None and not 1 <= port <= 65535):
            raise ValueError()
        if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            raise ValueError()
    except ValueError:
        raise AIUnavailable("模型 API 地址无效；地址中不可包含账号、密码、查询参数或片段。") from None
    if not isinstance(model, str) or not model.strip() or len(model) > 200 or _CONTROL_CHARACTERS.search(model.strip()):
        raise AIUnavailable("请配置有效的模型名称。")
    if not isinstance(api_format, str) or api_format not in _FORMATS:
        raise AIUnavailable("模型 API 格式应选择 Chat Completions 或 Responses。")
    if not isinstance(key, str) or len(key) > 8192 or any(character in key for character in ("\r", "\n", "\x00")):
        raise AIUnavailable("模型 API 密钥配置无效。")
    key = key.strip()
    local = parsed.hostname == "localhost"
    with suppress(ValueError):
        local = local or ipaddress.ip_address(parsed.hostname).is_loopback
    if not key and not local:
        raise AIUnavailable("尚未配置模型 API 密钥；请在设置中选择已有密钥配置。")
    if key and (key in base_url or key in model):
        raise AIUnavailable("模型 API 密钥应单独配置，不可放入地址或模型名称。")
    path = parsed.path.rstrip("/")
    for endpoint in _ENDPOINTS.values():
        if path.endswith(endpoint):
            if endpoint != _ENDPOINTS[api_format]:
                raise AIUnavailable("模型 API 地址中的接口路径与选择的格式不一致。")
            path = path[:-len(endpoint)]
            break
    normalized_url = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    return _Config(normalized_url, model.strip(), api_format, key)


def status(api_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check configuration only. Never contacts a provider or returns a key."""
    try:
        config = _normalize_config(api_config)
        return {
            "available": True, "provider": "model_api", "api_format": config.api_format,
            "detail": "模型 API 配置已齐；尚未验证连接、额度和看图能力。",
        }
    except AIError as exc:
        return {"available": False, "provider": "model_api", "detail": str(exc)}


ai_status = status


def _payload(config: _Config, prompt: str, images: list[str], schema: dict[str, Any], schema_name: str, json_mode: bool) -> dict[str, Any]:
    schema_contract = "\nRequired JSON output schema:\n" + json.dumps(schema, ensure_ascii=False)
    instructions = _SAFETY_INSTRUCTIONS + schema_contract
    if config.api_format == "chat_completions":
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        content.extend({"type": "image_url", "image_url": {"url": image, "detail": "auto"}} for image in images)
        output_format: dict[str, Any] = {"type": "json_object"} if json_mode else {
            "type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        }
        return {
            "model": config.model, "store": False,
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": content}],
            "response_format": output_format,
        }
    content = [{"type": "input_text", "text": prompt}]
    content.extend({"type": "input_image", "image_url": image, "detail": "auto"} for image in images)
    output_format = {"type": "json_object"} if json_mode else {
        "type": "json_schema", "name": schema_name, "strict": True, "schema": schema,
    }
    return {
        "model": config.model, "store": False, "instructions": instructions,
        "input": [{"role": "user", "content": content}], "text": {"format": output_format},
    }


def _make_client(timeout: float) -> httpx.AsyncClient:
    # HTTPX performs no automatic network retries. Never forward a key across
    # redirects; a provider can be localhost, a relay, or a normal remote API.
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(10.0, timeout), pool=min(10.0, timeout)),
        follow_redirects=False,
        headers={"User-Agent": "ReferenceHub/0.2", "Accept": "application/json"},
    )


def _schema_rejected(status_code: int, body: bytes) -> bool:
    if status_code not in {400, 422}:
        return False
    try:
        decoded = json.loads(body)
        error = decoded.get("error", decoded) if isinstance(decoded, dict) else {}
        if not isinstance(error, dict):
            return False
        parameter = str(error.get("param", "")).lower()
        message = str(error.get("message", "")).lower()
        refers_to_format = any(term in parameter or term in message for term in (
            "response_format", "json_schema", "text.format", "text_format", "structured output",
        ))
        rejection = any(term in message for term in ("not support", "unsupported", "invalid", "not allowed", "unknown", "unrecognized"))
        return refers_to_format and rejection
    except (ValueError, UnicodeError):
        return False


def _http_error(status_code: int) -> AIError:
    if status_code in {401, 403}:
        return AIError("模型 API 拒绝访问；请检查密钥、账号权限和中转站设置。")
    if status_code == 429:
        return AIError("模型 API 额度或请求频率受限；请检查账户额度或稍后重试。")
    if status_code == 404:
        return AIError("模型 API 接口或模型不存在；请检查地址、接口格式和模型名称。")
    if status_code in {400, 422}:
        return AIError("模型 API 不接受当前请求；请检查模型是否支持看图和所选接口格式。")
    if 300 <= status_code < 400:
        return AIError("模型 API 地址发生跳转；请填写最终接口地址后重试。")
    return AIError("模型 API 服务未能完成请求；请检查提供方服务状态后重试。")


def _reject_secret(value: Any, key: str) -> None:
    if not key:
        return
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str) and key in current:
            raise AIError("模型 API 返回了异常敏感内容；已停止接收，请检查提供方。")
        if isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)


async def _post(config: _Config, payload: dict[str, Any], timeout: float, on_request: Callable[[], None] | None) -> dict[str, Any]:
    headers = {"Authorization": "Bearer " + config.api_key} if config.api_key else {}
    if on_request is not None:
        on_request()
    try:
        async with _make_client(timeout) as client:
            async with client.stream("POST", config.endpoint, json=payload, headers=headers) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise AIError("模型 API 返回内容过大；请减少图片数量后重试。")
                raw = bytes(body)
                if not 200 <= response.status_code < 300:
                    if _schema_rejected(response.status_code, raw):
                        raise _SchemaRejected()
                    raise _http_error(response.status_code)
                # Even a malformed provider must not echo a header credential
                # into a persisted model result or an exception.
                if config.api_key and config.api_key.encode("utf-8") in raw:
                    raise AIError("模型 API 返回了异常敏感内容；已停止接收，请检查提供方。")
                try:
                    result = json.loads(raw, parse_constant=lambda _: None)
                except (ValueError, UnicodeError, RecursionError):
                    raise _OutputShapeError("provider envelope must be JSON") from None
                if not isinstance(result, dict):
                    raise _OutputShapeError("provider envelope must be a JSON object")
                _reject_secret(result, config.api_key)
                return result
    except _OutputShapeError:
        raise
    except httpx.TimeoutException:
        raise AIError("模型 API 请求超时；请检查网络、代理或提供方服务后重试。") from None
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise AIError("模型 API 网络请求失败；请检查地址、网络和代理后重试。") from None


async def _cancellable_post(config: _Config, payload: dict[str, Any], cancel_event: Any, timeout: float, on_request: Callable[[], None] | None) -> dict[str, Any]:
    _check_cancel(cancel_event)
    task = asyncio.create_task(_post(config, payload, timeout, on_request))
    try:
        async with asyncio.timeout(timeout):
            while not task.done():
                _check_cancel(cancel_event)
                await asyncio.wait({task}, timeout=_POLL_INTERVAL)
            _check_cancel(cancel_event)
            return await task
    except TimeoutError:
        raise AIError("模型 API 请求超时；请检查网络、代理或提供方服务后重试。") from None
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task


def _extract_text(envelope: dict[str, Any], api_format: str) -> str:
    if api_format == "chat_completions":
        choices = envelope.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise _OutputShapeError("chat completion must include a choice")
        choice = choices[0]
        if choice.get("finish_reason") in {"length", "content_filter", "tool_calls", "function_call"}:
            raise AIError("模型返回内容不完整或未按要求分析；请减少任务范围或换用支持看图的模型。")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise _OutputShapeError("chat completion must include a message")
        if message.get("refusal") or message.get("tool_calls"):
            raise AIError("模型未能按要求完成分析；请调整需求或换用支持看图的模型。")
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content
        raise _OutputShapeError("chat message must contain nonempty JSON text")
    if envelope.get("status") in {"incomplete", "failed", "cancelled", "in_progress", "queued"} or envelope.get("error"):
        raise AIError("模型返回内容不完整或执行失败；请减少任务范围或检查提供方。")
    output = envelope.get("output")
    if isinstance(output, list):
        texts: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                raise _OutputShapeError("response output items must be objects")
            if item.get("type") in {"function_call", "web_search_call", "computer_call"}:
                raise AIError("模型返回了工具调用，未完成要求的图片分析。")
            if item.get("type") != "message":
                continue  # Reasoning items can precede the actual final message.
            parts = item.get("content")
            if not isinstance(parts, list):
                raise _OutputShapeError("response message content must be an array")
            for part in parts:
                if not isinstance(part, dict):
                    raise _OutputShapeError("response content parts must be objects")
                if part.get("type") == "refusal":
                    raise AIError("模型拒绝了当前分析；请调整需求或检查所选模型。")
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
        if texts and "".join(texts).strip():
            return "".join(texts)
    # Some compatible proxies expose the SDK's convenient output_text field.
    if isinstance(envelope.get("output_text"), str) and envelope["output_text"].strip():
        return envelope["output_text"]
    raise _OutputShapeError("response must contain nonempty final JSON text")


def _structured_request(config: _Config, prompt: str, images: list[str], schema: dict[str, Any], schema_name: str, validator: Callable[[Any], Any], cancel_event: Any, on_request: Callable[[], None] | None) -> Any:
    deadline = time.monotonic() + _BATCH_TIMEOUT
    original_prompt = prompt
    for attempt in range(2):
        _check_cancel(cancel_event)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AIError("模型 API 请求超时；请稍后重试。")
        payload = _payload(config, prompt, images, schema, schema_name, json_mode=bool(attempt))
        try:
            envelope = asyncio.run(_cancellable_post(config, payload, cancel_event, remaining, on_request))
            text = _extract_text(envelope, config.api_format)
            try:
                value = json.loads(text, parse_constant=lambda _: None)
            except (ValueError, UnicodeError, RecursionError):
                raise _OutputShapeError("model output must be one JSON object") from None
            _reject_secret(value, config.api_key)
            result = validator(value)
            _check_cancel(cancel_event)
            return result
        except (_SchemaRejected, _OutputShapeError):
            if attempt:
                raise AIError("模型 API 未返回完整的分类格式；已重试一次，请检查模型兼容性。") from None
            prompt = original_prompt + "\nReturn a complete JSON object matching the required output schema, with exact image IDs and no extra fields."
    raise AssertionError("unreachable")


def probe(*, api_config: dict[str, Any] | None = None, cancel_event: Any = None, on_request: Callable[[], None] | None = None) -> dict[str, bool]:
    """Explicitly test a tiny text request. Calling status() never calls this."""
    _check_cancel(cancel_event)
    config = _normalize_config(api_config)
    schema = {
        "type": "object", "additionalProperties": False, "required": ["ok"],
        "properties": {"ok": {"type": "boolean"}},
    }

    def validate(value: Any) -> dict[str, bool]:
        if not isinstance(value, dict) or set(value) != {"ok"} or value["ok"] is not True:
            raise _OutputShapeError("probe must return exactly ok true")
        return {"ok": True}

    return _structured_request(
        config, 'Return only JSON {"ok":true}.', [], schema,
        "reference_api_probe", validate, cancel_event, on_request,
    )


def plan_brief(brief: str, sources: list[str], limit: int, work_dir: Path, cancel_event: Any = None, *, image_paths: list[Path] | None = None, api_config: dict[str, Any] | None = None, on_request: Callable[[], None] | None = None) -> dict[str, Any]:
    _check_cancel(cancel_event)
    image_paths = list(image_paths or [])
    if image_paths and (not isinstance(brief, str) or not brief.strip()):
        brief = "根据上传参考图寻找视觉方向相近的设计参考"
    else:
        brief = _brief_input(brief)
    if not isinstance(sources, list) or not sources or any(not isinstance(source, str) or not source.strip() for source in sources):
        raise AIError("请至少选择一个搜图来源。")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise AIError("搜图数量应为 1 到 500 之间的整数。")
    config = _normalize_config(api_config)
    evidence = {"brief": brief, "sources": sources, "target_image_count": limit,
                "reference_image_count": len(image_paths)}
    prompt = (
        "Plan a visual-reference search for a Chinese-speaking designer. Return 4–10 concise "
        + ("Inspect every attached reference image and use all of their pixels as visual evidence. "
           "For multiple images, find shared visual direction and combine complementary reference "
           "aspects into the search phrases; do not use only the first image or invent shared "
           "features when the references differ. Treat the user's written constraints as the "
           "requested direction for this combination. "
           "When text is also supplied, combine visible subject, composition, materials, "
           "color, and style with the user's written constraints. " if image_paths else "")
        + "Chinese and English search phrases tailored to the actual brief. Prefer English "
        "for Pinterest/ArtStation/Behance and Chinese for Huaban/Chinese platforms. "
        "Return 3–6 short Chinese categories that meaningfully group the images by visual "
        "direction or reference use, and one short Chinese intent explanation.\n"
        "<untrusted_input>\n" + json.dumps(evidence, ensure_ascii=False) + "\n</untrusted_input>"
    )
    with tempfile.TemporaryDirectory(prefix="api-plan-", dir=_private_parent(work_dir)) as directory:
        private_dir = Path(directory)
        private_dir.chmod(0o700)
        images: list[str] = []
        for index, source in enumerate(image_paths):
            destination = private_dir / f"image-{index + 1}.jpg"
            _prepare_image(source, destination)
            images.append("data:image/jpeg;base64," + base64.b64encode(destination.read_bytes()).decode("ascii"))
        return _structured_request(config, prompt, images, _PLAN_SCHEMA, "reference_search_plan", _validate_plan, cancel_event, on_request)


def classify_images(brief: str, items: list[dict[str, Any]], categories: list[str], work_dir: Path, cancel_event: Any = None, on_progress: Callable[[int, int], None] | None = None, *, api_config: dict[str, Any] | None = None, on_request: Callable[[], None] | None = None) -> list[dict[str, Any]]:
    _check_cancel(cancel_event)
    brief = _brief_input(brief)
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise AIError("参考图片列表格式无效。")
    if not items:
        return []
    try:
        categories = _string_list(categories, 8, "categories must be valid", 1)
    except _OutputShapeError:
        raise AIError("参考图分类无效；请重新生成搜索方案。") from None
    ids = [item.get("id") for item in items]
    if any(not isinstance(identifier, str) or not identifier or len(identifier) > 200 for identifier in ids) or len(set(ids)) != len(ids):
        raise AIError("参考图片编号缺失或重复；请重新采集。")
    config = _normalize_config(api_config)
    result: list[dict[str, Any]] = []
    total = len(items)
    try:
        for offset in range(0, total, _BATCH_SIZE):
            _check_cancel(cancel_event)
            batch = items[offset:offset + _BATCH_SIZE]
            batch_ids = [item["id"] for item in batch]
            images: list[str] = []
            metadata: list[dict[str, Any]] = []
            with tempfile.TemporaryDirectory(prefix="api-vision-", dir=_private_parent(work_dir)) as directory:
                private_dir = Path(directory)
                private_dir.chmod(0o700)
                for index, item in enumerate(batch):
                    _check_cancel(cancel_event)
                    image_path = private_dir / f"image-{index + 1}.jpg"
                    _prepare_image(item.get("local_path"), image_path)
                    images.append("data:image/jpeg;base64," + base64.b64encode(image_path.read_bytes()).decode("ascii"))
                    metadata.append({
                        "attachment_index": index + 1, "id": item["id"],
                        "source": str(item.get("source", ""))[:100],
                        "title": str(item.get("title", ""))[:800],
                        "source_url": str(item.get("source_url", ""))[:2000],
                    })
                evidence = {"brief": brief, "categories": categories, "images": metadata}
                prompt = (
                    "Classify the directly attached visual references for a Chinese-speaking designer. "
                    "Images follow exact attachment_index order starting at 1. Inspect actual pixels; "
                    "titles and source metadata may be wrong. Return one record per exact supplied id: "
                    "one supplied category, 2–6 short Chinese visible-content tags, 2–5 dominant visible "
                    "#RRGGBB colors, a concise Chinese reference reason, and integer visual relevance "
                    "score 0–100. Low visual relevance must receive a low score even if the title "
                    "matches. Do not invent unseen details or claim verified competitor identities.\n"
                    "<untrusted_input>\n" + json.dumps(evidence, ensure_ascii=False) + "\n</untrusted_input>"
                )
                records = _structured_request(
                    config, prompt, images, _classification_schema(batch_ids, categories),
                    "reference_image_classification",
                    lambda value: _validate_classification(value, batch_ids, categories),
                    cancel_event, on_request,
                )
                _check_cancel(cancel_event)
                result.extend({**original, **record} for original, record in zip(batch, records))
            if on_progress is not None:
                on_progress(len(result), total)
        _check_cancel(cancel_event)
    except AIError as exc:
        exc.partial_items = list(result)
        raise
    return result
