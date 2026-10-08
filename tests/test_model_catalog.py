import asyncio
import json
import time

import httpx
import pytest

import model_catalog
from model_catalog import discover_models, normalize_base_url


SECRET = "fixture-secret-never-log"
BASE = "https://models.example/v1"


@pytest.fixture
def mock_catalog(monkeypatch):
    real_client = httpx.AsyncClient

    def install(handler):
        requests, options = [], []

        async def record(request):
            requests.append(request)
            value = handler(request)
            return await value if hasattr(value, "__await__") else value

        def client_factory(*args, **kwargs):
            options.append(kwargs.copy())
            kwargs["transport"] = httpx.MockTransport(record)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(model_catalog.httpx, "AsyncClient", client_factory)
        return requests, options

    return install


def config(base_url=BASE, api_key=SECRET):
    return {"base_url": base_url, "api_key": api_key}


@pytest.mark.parametrize("value,expected", [
    ("https://saved.example/v1/responses/", "https://saved.example/v1"),
    ("https://saved.example/v1/chat/completions///", "https://saved.example/v1"),
    (" HTTPS://MODELS.EXAMPLE:443/v1/ ", BASE),
    ("http://LOCALHOST.:80/v1/", "http://localhost/v1"),
    ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
    ("http://[0:0:0:0:0:0:0:1]:80/v1/", "http://[::1]/v1"),
    ("https://models.example/chat/completions", "https://models.example"),
    ("https://models.example/responses", "https://models.example"),
    ("https://模型.example/v1", "https://xn--xgs754b.example/v1"),
    ("https://models.example:8443/custom/responses", "https://models.example:8443/custom"),
    ("https://models.example/v1/customresponses", "https://models.example/v1/customresponses"),
])
def test_normalize_base_url_canonicalizes_provider_and_endpoint(value, expected):
    assert normalize_base_url(value) == expected


@pytest.mark.parametrize("value", [
    None, "", 42, "models.example/v1", "ftp://models.example/v1", "https:///v1",
    "https://user:password@models.example/v1", "https://@models.example/v1",
    "https://models.example/v1?api_key=" + SECRET, "https://models.example/v1?",
    "https://models.example/v1#" + SECRET, "https://models.example/v1#",
    "https://models.example:0/v1", "https://models.example:65536/v1",
    "https://models.example:not-a-port/v1", "https://models.example:/v1",
    "https://models.example/v1\n", "\thttps://models.example/v1",
    "https://models.example/v 1", "https://models.example/\x00",
    "https://models.example/\x7f", "https://models.example/\x85",
    "https://models.example/\ud800", "https://models.example/\u200b",
    "https://models.example\\another/v1", "https://bad..example/v1",
    "https://-bad.example/v1", "https://models%2eexample/v1", "https://../v1",
])
def test_invalid_urls_are_rejected_without_echoing_input(value):
    with pytest.raises(ValueError, match="模型 API 地址无效") as error:
        normalize_base_url(value)
    assert SECRET not in str(error.value)


def test_directory_is_get_only_authenticates_and_preserves_config(mock_catalog):
    requests, options = mock_catalog(lambda request: httpx.Response(200, json={"data": [
        {"id": "z-model", "owned_by": SECRET, "api_key": SECRET},
        {"id": "a-model", "metadata": {"token": SECRET}}, {"id": "z-model"},
    ], "error": SECRET}))
    original = config("https://MODELS.example:443/v1/responses/")
    result = discover_models(original)
    assert result == {"base_url": BASE, "models": [{"id": "a-model"}, {"id": "z-model"}], "count": 2}
    assert SECRET not in json.dumps(result)
    assert original == config("https://MODELS.example:443/v1/responses/")
    assert len(requests) == 1 and requests[0].method == "GET"
    assert str(requests[0].url) == BASE + "/models" and requests[0].content == b""
    assert requests[0].headers["authorization"] == "Bearer " + SECRET
    assert requests[0].headers["user-agent"] == "ReferenceHub/0.2"
    assert options == [{"timeout": 15.0, "follow_redirects": False, "trust_env": False}]


@pytest.mark.parametrize("base_url", ["http://localhost:11434/v1", "http://127.0.0.1/v1", "http://127.2.3.4:8000/v1", "http://[::1]:8000/v1", "http://[::ffff:127.0.0.1]/v1"])
def test_local_catalog_needs_no_key_and_never_inherits_environment(mock_catalog, monkeypatch, base_url):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    requests, _ = mock_catalog(lambda request: httpx.Response(200, json={"data": []}))
    result = discover_models({"base_url": base_url})
    assert result["models"] == [] and result["count"] == 0
    assert "authorization" not in requests[0].headers


@pytest.mark.parametrize("base_url", [BASE, "http://192.168.1.10/v1", "http://localhost.evil.example/v1"])
def test_nonlocal_missing_key_fails_before_network_even_with_environment(mock_catalog, monkeypatch, base_url):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    requests, _ = mock_catalog(lambda request: httpx.Response(200, json={"data": []}))
    with pytest.raises(ValueError, match="API key"):
        discover_models({"base_url": base_url})
    assert requests == []


@pytest.mark.parametrize("key", [None, 42, "x" * 8193, SECRET + "\n", SECRET + "\x00", "not a key", "中文密钥"])
def test_invalid_key_never_reaches_network_or_errors(mock_catalog, key):
    requests, _ = mock_catalog(lambda request: httpx.Response(200, json={"data": []}))
    with pytest.raises(ValueError, match="密钥配置无效") as error:
        discover_models(config(api_key=key))
    assert requests == [] and SECRET not in str(error.value)


@pytest.mark.parametrize("base_url", [BASE + "/" + SECRET, BASE + "/" + "%66" + SECRET[1:]])
def test_key_in_base_path_cannot_be_returned_to_frontend(mock_catalog, base_url):
    requests, _ = mock_catalog(lambda request: httpx.Response(200, json={"data": []}))
    with pytest.raises(ValueError, match="单独配置") as error:
        discover_models(config(base_url))
    assert SECRET not in str(error.value) and requests == []


def test_model_id_validation_drops_secret_echoes_html_and_nonids(mock_catalog):
    entries = [
        {"id": "openai/gpt-4o"}, {"id": "ft:gpt-4:team:id"}, {"id": "qwen3:8b"},
        {"id": "中文模型"}, {"id": "a" * 150}, {"id": "a" * 151},
        {"id": SECRET}, {"id": "prefix/" + SECRET + "/suffix"},
        {"id": "<script>alert(1)</script>"}, {"id": "model\n"}, {"id": "model name"},
        {"id": ""}, {"id": None}, {"id": 42}, {"id": {"token": SECRET}},
        {"not_id": SECRET}, None, SECRET,
    ]
    mock_catalog(lambda request: httpx.Response(200, json={"data": entries, "token": SECRET}))
    result = discover_models(config())
    ids = [entry["id"] for entry in result["models"]]
    assert ids == sorted(["openai/gpt-4o", "ft:gpt-4:team:id", "qwen3:8b", "中文模型", "a" * 150])
    assert result["count"] == 5 and SECRET not in json.dumps(result)
    assert all(set(entry) == {"id"} for entry in result["models"])


@pytest.mark.parametrize("payload", [{}, [], {"data": None}, {"data": {}}, {"models": [{"id": "model"}]}])
def test_nonstandard_envelope_is_rejected_safely(mock_catalog, payload):
    mock_catalog(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ValueError, match="返回格式无效") as error:
        discover_models(config())
    assert SECRET not in str(error.value)


@pytest.mark.parametrize("content", [b"not-json " + SECRET.encode(), b"\xff", b'{"data":' + b"[" * 2000])
def test_invalid_json_unicode_or_nesting_is_sanitized(mock_catalog, content):
    mock_catalog(lambda request: httpx.Response(200, content=content))
    with pytest.raises(ValueError, match="返回格式无效") as error:
        discover_models(config())
    assert SECRET not in str(error.value)


@pytest.mark.parametrize("status", [301, 302, 307, 308, 401, 403, 404, 429, 500])
def test_http_errors_and_redirects_never_echo_response_or_follow_location(mock_catalog, status):
    requests, _ = mock_catalog(lambda request: httpx.Response(status, json={"message": SECRET}, headers={"Location": "https://evil.example/" + SECRET}))
    with pytest.raises(ValueError) as error:
        discover_models(config())
    assert SECRET not in str(error.value) and "evil.example" not in str(error.value)
    assert len(requests) == 1 and str(requests[0].url) == BASE + "/models"


@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ReadError, httpx.ReadTimeout])
def test_network_errors_are_fixed_messages_and_not_retried(mock_catalog, error_type):
    def fail(request):
        raise error_type(SECRET, request=request)
    requests, _ = mock_catalog(fail)
    with pytest.raises(ValueError) as error:
        discover_models(config())
    assert SECRET not in str(error.value) and len(requests) == 1


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks, delay=0):
        self.chunks, self.delay, self.reads, self.closed = chunks, delay, 0, False

    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def test_content_length_over_1mb_rejects_before_body_read(mock_catalog):
    stream = ChunkStream([SECRET.encode()])
    mock_catalog(lambda request: httpx.Response(200, stream=stream, headers={"Content-Length": str(1024 * 1024 + 1)}))
    with pytest.raises(ValueError, match="超过 1 MB"):
        discover_models(config())
    assert stream.reads == 0 and stream.closed


def test_stream_body_limit_does_not_trust_missing_content_length(mock_catalog):
    stream = ChunkStream([b"x" * (512 * 1024), b"x" * (512 * 1024), b"x", SECRET.encode()])
    mock_catalog(lambda request: httpx.Response(200, stream=stream))
    with pytest.raises(ValueError, match="超过 1 MB") as error:
        discover_models(config())
    assert stream.reads == 3 and stream.closed and SECRET not in str(error.value)


def test_exactly_1mb_valid_response_is_allowed(mock_catalog):
    content = b'{"data":[]}'
    content += b" " * (1024 * 1024 - len(content))
    mock_catalog(lambda request: httpx.Response(200, content=content))
    assert discover_models(config())["count"] == 0


@pytest.mark.parametrize("count", [2000, 2001])
def test_model_count_bound_is_enforced_before_filtering(mock_catalog, count):
    mock_catalog(lambda request: httpx.Response(200, json={"data": [{"id": "model-" + str(index)} for index in range(count)]}))
    if count == 2000:
        assert discover_models(config())["count"] == count
    else:
        with pytest.raises(ValueError, match="超过 2000 条"):
            discover_models(config())


def test_total_timeout_bounds_slow_stream_and_closes_connection(mock_catalog, monkeypatch):
    monkeypatch.setattr(model_catalog, "_TIMEOUT_SECONDS", 0.03)
    stream = ChunkStream([b'{"data":[]}', SECRET.encode()], delay=1)
    requests, _ = mock_catalog(lambda request: httpx.Response(200, stream=stream))
    start = time.monotonic()
    with pytest.raises(ValueError, match="请求超时") as error:
        discover_models(config())
    assert time.monotonic() - start < 1.5 and stream.closed
    assert SECRET not in str(error.value) and len(requests) == 1
