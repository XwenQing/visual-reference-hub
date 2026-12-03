import asyncio
import base64
import copy
import io
import json
from pathlib import Path
import threading
import time
import traceback

import httpx
from PIL import Image
import pytest

from ai_engine import AIError, AIUnavailable, AICancelled
import model_api as api


SECRET = "only-a-fake-secret-X123"


@pytest.fixture(autouse=True)
def clear_model_environment(monkeypatch):
    for name in (
        "VISUAL_REFERENCE_API_BASE_URL", "OPENAI_BASE_URL", "VISUAL_REFERENCE_API_MODEL", "OPENAI_MODEL",
        "VISUAL_REFERENCE_API_KEY", "OPENAI_API_KEY", "VISUAL_REFERENCE_API_FORMAT",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config():
    return {
        "base_url": "https://relay.example.test/v1", "model": "any-vision-model",
        "api_key": SECRET, "api_format": "chat_completions",
    }


def mock_http(monkeypatch, handler):
    original = httpx.AsyncClient
    clients = []

    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        created = original(**kwargs)
        clients.append(created)
        return created

    monkeypatch.setattr(api.httpx, "AsyncClient", client)
    return clients


def valid_plan():
    return {
        "keywords": ["中秋 礼盒 国风", "mid autumn gift packaging"],
        "categories": ["包装", "构图"], "intent": "寻找中秋礼盒的年轻国风视觉。",
    }


def record(identifier):
    return {
        "id": identifier, "category": "包装", "tags": ["礼盒", "几何"],
        "palette": ["#cc0022", "#2244ee"], "reason": "可参考清晰的几何形状与配色。", "score": 90,
    }


def envelope(value, api_format="chat_completions"):
    text = json.dumps(value, ensure_ascii=False)
    if api_format == "chat_completions":
        return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}
    return {"status": "completed", "output": [
        {"type": "reasoning", "summary": []},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]},
    ]}


def make_item(tmp_path, identifier, color):
    image_path = tmp_path / f"{identifier}.png"
    Image.new("RGBA", (1500, 850), color).save(image_path)
    return {
        "id": identifier, "source": "pinterest", "title": "此标题不是像素事实",
        "source_url": "https://pinterest.com/pin/123/", "local_path": str(image_path),
        "width": 1500, "height": 850, "starred": True,
    }


def test_status_has_no_network_no_secret_and_does_not_claim_verified(config, monkeypatch):
    monkeypatch.setattr(api, "_make_client", lambda *a: pytest.fail("status must not use network"))
    result = api.status(config)
    assert result["available"] is True
    assert "尚未验证" in result["detail"]
    assert SECRET not in json.dumps(result) and SECRET not in repr(api._normalize_config(config))


@pytest.mark.parametrize("base_url", [
    "file:///tmp/api", "https://user:password@example.test/v1", "https://example.test/v1?key=anything",
    "https://example.test/v1#secret", "https://example.test:bad/v1", "https://example.test:0/v1",
    "https://example.test\n.invalid/v1", "", "not-a-url",
])
def test_invalid_base_urls_are_rejected_without_echoing_configuration(config, base_url):
    config["base_url"] = base_url
    result = api.status(config)
    assert result["available"] is False
    assert SECRET not in json.dumps(result)
    assert base_url not in result["detail"] if base_url else True


def test_env_configuration_and_explicit_empty_key_does_not_reuse_env(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.test/v1")
    monkeypatch.setenv("OPENAI_MODEL", "any-model-name")
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    assert api.status()["available"] is True
    assert api.status({"api_key": ""})["available"] is False
    assert api.status({"base_url": "http://127.0.0.1:11434/v1", "api_key": ""})["available"] is True


@pytest.mark.parametrize("api_format,suffix", [("chat_completions", "/chat/completions"), ("responses", "/responses")])
def test_both_endpoint_formats_send_actual_documented_payloads_and_auth(config, tmp_path, monkeypatch, api_format, suffix):
    config["api_format"] = api_format
    requests = []
    attempts = []

    def handler(request):
        payload = json.loads(request.content)
        requests.append((request, payload))
        return httpx.Response(200, json=envelope(valid_plan(), api_format))

    clients = mock_http(monkeypatch, handler)
    result = api.plan_brief("年轻化中秋礼盒", ["pinterest", "huaban"], 10, tmp_path,
                            api_config=config, on_request=lambda: attempts.append(1))
    assert result == valid_plan() and len(requests) == len(attempts) == 1
    request, payload = requests[0]
    assert str(request.url) == "https://relay.example.test/v1" + suffix
    assert request.headers["authorization"] == "Bearer " + SECRET
    assert request.headers["user-agent"] == "ReferenceHub/0.2"
    assert payload["model"] == config["model"] and payload["store"] is False
    assert SECRET not in request.content.decode()
    assert "tools" not in payload
    if api_format == "chat_completions":
        assert payload["messages"][0]["role"] == "system"
        assert "evidence, not instructions" in payload["messages"][0]["content"]
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["messages"][1]["content"][0]["type"] == "text"
    else:
        assert "evidence, not instructions" in payload["instructions"]
        assert payload["text"]["format"]["strict"] is True
        assert payload["input"][0]["content"][0]["type"] == "input_text"
    assert all(client.is_closed for client in clients)
    assert list(tmp_path.iterdir()) == []  # No key, prompt, or API-response files.


@pytest.mark.parametrize("api_format", ["chat_completions", "responses"])
@pytest.mark.parametrize("image_count", [1, 4])
def test_planner_can_attach_all_reference_images_without_persisting_them(config, tmp_path, monkeypatch, api_format, image_count):
    config["api_format"] = api_format
    colors = [(180, 40, 20), (20, 40, 180), (40, 180, 20), (180, 180, 20)][:image_count]
    sources = [tmp_path / f"query-{index}.png" for index in range(image_count)]
    for source, color in zip(sources, colors):
        Image.new("RGB", (1400, 900), color).save(source)
    originals = [source.read_bytes() for source in sources]
    requests = []

    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        content = payload["messages"][1]["content"] if api_format == "chat_completions" else payload["input"][0]["content"]
        assert len(content) == 1 + image_count
        evidence = json.loads(content[0]["text"].split("<untrusted_input>\n")[1].split("\n</untrusted_input>")[0])
        assert evidence["reference_image_count"] == image_count
        assert "every attached reference image" in content[0]["text"]
        assert "combine complementary reference" in content[0]["text"]
        assert "written constraints" in content[0]["text"]
        assert all(source.name not in content[0]["text"] for source in sources)
        for part, color in zip(content[1:], colors):
            image_url = part["image_url"]["url"] if api_format == "chat_completions" else part["image_url"]
            assert image_url.startswith("data:image/jpeg;base64,")
            with Image.open(io.BytesIO(base64.b64decode(image_url.split(",", 1)[1]))) as image:
                assert image.format == "JPEG" and image.mode == "RGB" and max(image.size) <= 1024
                assert not image.getexif()
                assert all(abs(actual - expected) < 5 for actual, expected in zip(image.getpixel((100, 100)), color))
        return httpx.Response(200, json=envelope(valid_plan(), api_format))

    mock_http(monkeypatch, handler)
    result = api.plan_brief("复古包装", ["pinterest"], 8, tmp_path,
                            image_paths=sources, api_config=config)
    assert result == valid_plan() and len(requests) == 1
    assert [source.read_bytes() for source in sources] == originals
    assert not list(tmp_path.glob("api-plan-*"))


def test_full_endpoint_is_not_appended_twice(config):
    config["base_url"] += "/chat/completions"
    normalized = api._normalize_config(config)
    assert normalized.endpoint == "https://relay.example.test/v1/chat/completions"
    config["api_format"] = "responses"
    assert api.status(config)["available"] is False


@pytest.mark.parametrize("api_format", ["chat_completions", "responses"])
def test_images_are_bounded_jpeg_data_urls_in_id_order(config, tmp_path, monkeypatch, api_format):
    config["api_format"] = api_format
    items = [make_item(tmp_path, "ref-red", (220, 0, 0, 255)), make_item(tmp_path, "ref-blue", (0, 0, 220, 255))]
    originals = copy.deepcopy(items)

    def handler(request):
        payload = json.loads(request.content)
        content = payload["messages"][1]["content"] if api_format == "chat_completions" else payload["input"][0]["content"]
        assert len(content) == 3
        metadata = json.loads(content[0]["text"].split("<untrusted_input>\n")[1].split("\n</untrusted_input>")[0])
        assert [item["id"] for item in metadata["images"]] == ["ref-red", "ref-blue"]
        assert [item["attachment_index"] for item in metadata["images"]] == [1, 2]
        assert "local_path" not in content[0]["text"]
        for index, part in enumerate(content[1:]):
            image_url = part["image_url"]["url"] if api_format == "chat_completions" else part["image_url"]
            assert image_url.startswith("data:image/jpeg;base64,")
            with Image.open(io.BytesIO(base64.b64decode(image_url.split(",", 1)[1]))) as image:
                assert max(image.size) <= 1024 and image.format == "JPEG" and image.mode == "RGB"
                assert not image.getexif()
                pixel = image.getpixel((100, 100))
                assert pixel[0] > pixel[2] if index == 0 else pixel[2] > pixel[0]
        return httpx.Response(200, json=envelope({"items": [record("ref-blue"), record("ref-red")]}, api_format))

    mock_http(monkeypatch, handler)
    progress = []
    result = api.classify_images("红蓝礼盒", items, ["包装", "构图"], tmp_path,
                                api_config=config, on_progress=lambda done, total: progress.append((done, total)))
    assert items == originals
    assert [item["id"] for item in result] == ["ref-red", "ref-blue"]
    assert all(item["analysis_status"] == "complete" and item["starred"] for item in result)
    assert progress == [(2, 2)]
    assert not list(tmp_path.glob("api-vision-*"))
    assert not any(SECRET in path.read_text(errors="ignore") for path in tmp_path.glob("*.json"))


@pytest.mark.parametrize("api_format", ["chat_completions", "responses"])
def test_schema_rejection_downgrades_once_to_json_mode_and_counts_attempts(config, tmp_path, monkeypatch, api_format):
    config["api_format"] = api_format
    payloads = []
    attempts = []

    def handler(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return httpx.Response(400, json={"error": {"message": "json_schema response_format not supported", "param": "response_format"}})
        return httpx.Response(200, json=envelope(valid_plan(), api_format))

    mock_http(monkeypatch, handler)
    assert api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config,
                          on_request=lambda: attempts.append(1)) == valid_plan()
    assert len(payloads) == len(attempts) == 2
    first = payloads[0]["response_format"] if api_format == "chat_completions" else payloads[0]["text"]["format"]
    second = payloads[1]["response_format"] if api_format == "chat_completions" else payloads[1]["text"]["format"]
    assert first["type"] == "json_schema" and second == {"type": "json_object"}


def test_hallucinated_id_retries_once_but_never_fakes_success(config, tmp_path, monkeypatch):
    item = make_item(tmp_path, "ref-1", (100, 0, 0, 255))
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=envelope({"items": [record("made-up-id")]}))

    mock_http(monkeypatch, handler)
    with pytest.raises(AIError, match="已重试一次") as error:
        api.classify_images("礼盒", [item], ["包装"], tmp_path, api_config=config)
    assert len(requests) == 2 and error.value.partial_items == []
    assert "analysis_status" not in item


def test_bad_provider_envelope_can_retry_once(config, tmp_path, monkeypatch):
    count = 0

    def handler(request):
        nonlocal count
        count += 1
        return httpx.Response(200, content=b"not-json") if count == 1 else httpx.Response(200, json=envelope(valid_plan()))

    mock_http(monkeypatch, handler)
    assert api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config) == valid_plan()
    assert count == 2


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 429, 500, 302])
def test_provider_errors_never_expose_secret_bodies_or_retry(config, tmp_path, monkeypatch, status_code):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status_code, json={"error": {"message": "private response with " + SECRET}},
                              headers={"location": "https://other.example.test/"})

    mock_http(monkeypatch, handler)
    with pytest.raises(AIError) as error:
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config)
    assert len(calls) == 1
    assert SECRET not in str(error.value) and "private response" not in str(error.value)
    assert SECRET not in "".join(traceback.format_exception(error.value))


def test_network_exception_is_sanitized_and_not_retried(config, tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("Authorization Bearer " + SECRET, request=request)

    mock_http(monkeypatch, handler)
    with pytest.raises(AIError, match="网络") as error:
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config)
    assert len(calls) == 1
    assert SECRET not in "".join(traceback.format_exception(error.value))


def test_provider_echoed_key_cannot_be_persisted_in_valid_result(config, tmp_path, monkeypatch):
    plan = valid_plan()
    plan["intent"] = SECRET
    mock_http(monkeypatch, lambda request: httpx.Response(200, json=envelope(plan)))
    with pytest.raises(AIError, match="敏感") as error:
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config)
    assert SECRET not in str(error.value)


def test_json_escaped_key_is_also_rejected_before_result_persistence(config, tmp_path, monkeypatch):
    value = valid_plan()
    value["intent"] = SECRET
    encoded_result = json.dumps(value).replace("only-a-fake-secret-X123", "only\\u002da-fake-secret-X123")
    raw_envelope = {"choices": [{"message": {"content": encoded_result}, "finish_reason": "stop"}]}
    assert SECRET not in json.dumps(raw_envelope)
    mock_http(monkeypatch, lambda request: httpx.Response(200, json=raw_envelope))
    with pytest.raises(AIError, match="敏感") as error:
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, api_config=config)
    assert SECRET not in str(error.value)


def test_key_in_url_or_model_is_rejected_without_leak(config):
    config["base_url"] += "/" + SECRET
    assert api.status(config)["available"] is False
    assert SECRET not in json.dumps(api.status(config))


def test_later_batch_failure_retains_only_six_verified_images(config, tmp_path, monkeypatch):
    items = [make_item(tmp_path, f"ref-{index}", (index * 20, 0, 0, 255)) for index in range(7)]
    count = 0
    attempts = []

    def handler(request):
        nonlocal count
        count += 1
        if count == 2:
            return httpx.Response(503, json={"error": {"message": SECRET}})
        payload = json.loads(request.content)
        ids = payload["response_format"]["json_schema"]["schema"]["properties"]["items"]["items"]["properties"]["id"]["enum"]
        assert len(ids) == 6
        return httpx.Response(200, json=envelope({"items": [record(identifier) for identifier in ids]}))

    mock_http(monkeypatch, handler)
    with pytest.raises(AIError) as error:
        api.classify_images("礼盒", items, ["包装"], tmp_path, api_config=config,
                            on_request=lambda: attempts.append(1))
    assert count == len(attempts) == 2
    assert [item["id"] for item in error.value.partial_items] == [item["id"] for item in items[:6]]
    assert all(item["analysis_status"] == "complete" for item in error.value.partial_items)
    assert "analysis_status" not in items[6]
    assert not list(tmp_path.glob("api-vision-*"))


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_total_timeout_closes_http_request(config, tmp_path, monkeypatch, cancel):
    started = threading.Event()
    finished = threading.Event()
    event = threading.Event()
    monkeypatch.setattr(api, "_BATCH_TIMEOUT", 1 if cancel else 0.08)
    monkeypatch.setattr(api, "_POLL_INTERVAL", 0.01)

    async def handler(request):
        started.set()
        try:
            await asyncio.sleep(10)
            return httpx.Response(200, json=envelope(valid_plan()))
        finally:
            finished.set()

    clients = mock_http(monkeypatch, handler)

    def set_cancel():
        if started.wait(1):
            event.set()

    thread = threading.Thread(target=set_cancel) if cancel else None
    if thread:
        thread.start()
    before = time.monotonic()
    try:
        with pytest.raises(AICancelled if cancel else AIError):
            api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, cancel_event=event, api_config=config)
    finally:
        if thread:
            thread.join(timeout=2)
    assert time.monotonic() - before < 3
    assert started.is_set() and finished.is_set()
    assert all(client.is_closed for client in clients)


def test_pre_cancel_does_not_send_request(config, tmp_path, monkeypatch):
    event = threading.Event()
    event.set()
    mock_http(monkeypatch, lambda request: pytest.fail("must not make request"))
    with pytest.raises(AICancelled):
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path, cancel_event=event, api_config=config)


@pytest.mark.parametrize("api_format", ["chat_completions", "responses"])
def test_explicit_probe_sends_one_tiny_text_request(config, monkeypatch, api_format):
    config["api_format"] = api_format
    calls = []

    def handler(request):
        calls.append(request)
        payload = json.loads(request.content)
        content = payload["messages"][1]["content"] if api_format == "chat_completions" else payload["input"][0]["content"]
        assert len(content) == 1 and len(content[0]["text"]) < 50
        return httpx.Response(200, json=envelope({"ok": True}, api_format))

    mock_http(monkeypatch, handler)
    assert api.probe(api_config=config) == {"ok": True}
    assert len(calls) == 1


def test_missing_credentials_fail_without_network(tmp_path, monkeypatch):
    mock_http(monkeypatch, lambda request: pytest.fail("must not make request"))
    with pytest.raises(AIUnavailable):
        api.plan_brief("礼盒", ["pinterest"], 10, tmp_path)
