import io
import json
import threading
import zipfile
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app


def test_openapi_describes_supported_sources_and_ai_modes():
    schema = app.app.openapi()
    assert schema['info']['version'] == app.VERSION
    fields = schema['components']['schemas']['NewJob']['properties']
    assert fields['sources']['items']['enum'] == list(app.SOURCES)
    assert fields['ai_mode']['enum'] == ['api', 'codex', 'none']


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA", tmp_path)
    monkeypatch.delenv("HUABAN_BROWSER_CDP_PORT", raising=False)
    app.CANCEL.clear()
    return tmp_path


def fixture_image():
    out = io.BytesIO()
    image = Image.new("RGB", (480, 360), "#8899ab")
    for y in range(60, 300):
        for x in range(90, 390):
            image.putpixel((x, y), ((x * 5) % 256, (y * 7) % 256, (x + y) % 256))
    image.save(out, "PNG")
    return out.getvalue()


def test_huaban_configured_bridge_is_mandatory_for_direct_download(isolated_data, monkeypatch):
    import collectors

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    client = Mock()
    candidate = collectors.Candidate("huaban", "参考", "https://gd-hbimg-edge.huaban.com/a.png", "https://huaban.com/pins/1/")
    with pytest.raises(ValueError, match="浏览器桥不可用"):
        app.download_image(candidate, isolated_data, client)
    client.stream.assert_not_called()
    assert not list(isolated_data.glob("images/*"))


def test_huaban_bridge_initialization_failure_does_not_fall_back_or_suppress_other_sources(isolated_data, monkeypatch):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    shared_url = "https://gd-hbimg-edge.huaban.com/shared.png"
    sources = {
        "huaban": [collectors.Candidate("huaban", "登录浏览器参考", shared_url, "https://huaban.com/pins/1/"),
                   collectors.Candidate("huaban", "第二张参考", "https://gd-hbimg-edge.huaban.com/b.png", "https://huaban.com/pins/2/")],
        "artstation": [collectors.Candidate("artstation", "其他来源参考", shared_url, "https://www.artstation.com/artwork/fixture")],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Mock(side_effect=RuntimeError("bridge cannot start")))
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []
    content = fixture_image()
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(200, content=content)), **kwargs))
    body = app.NewJob(brief="浏览器接入测试", ai_mode="none", sources=["huaban", "artstation"], limit=3, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    # Only ArtStation's shared URL reaches HTTP. Huaban remains failed.
    assert [str(request.url) for request in requests] == [shared_url]
    assert result["status"] == "partial" and result["items"][0]["source"] == "artstation"
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "failed" and "浏览器未连接" in huaban["message"]
    assert huaban["error_code"] == "browser_disconnected"
    assert huaban["download_failed"] == 0 and huaban["browser_skipped"] == 2
    assert huaban["download_succeeded"] == 0 and huaban["downloaded"] == 0
    assert huaban["download_duplicates"] == 0 and "浏览器桥不可用" in " ".join(huaban["warnings"])
    assert any("浏览器桥不可用" in warning for warning in result["warnings"])
    assert result["source_results"]["artstation"]["downloaded"] == 1
    assert app.read_job(result["id"])["source_results"] == result["source_results"]


@pytest.mark.parametrize("one_succeeds", [False, True])
def test_huaban_browser_download_failures_are_reported_per_source(isolated_data, monkeypatch, one_succeeds):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    urls = [f"https://gd-hbimg-edge.huaban.com/{index}.png" for index in range(2)]
    monkeypatch.setattr(collectors, "search_source", lambda *args: [
        collectors.Candidate("huaban", "参考", url, f"https://huaban.com/pins/{index}/") for index, url in enumerate(urls, 1)])
    content = fixture_image()
    downloads = []

    class Bridge:
        def __init__(self, **kwargs):
            assert kwargs["port"] == 9335
        def download(self, url, **kwargs):
            downloads.append(url)
            if one_succeeds and url == urls[0]:
                return huaban_browser.BrowserImage(content, "image/png", url)
            raise huaban_browser.HuabanBrowserError("Chrome disconnected", code="browser_disconnected")

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    original_client = httpx.Client
    requests = []
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(567)), **kwargs))
    monkeypatch.setattr(app, "check_public_url", Mock(side_effect=AssertionError("browser images must not use HTTP")))
    body = app.NewJob(brief="花瓣浏览器下载测试", ai_mode="none", sources=["huaban"], limit=2, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert requests == [] and downloads == (urls if one_succeeds else urls[:1])
    assert result["status"] == ("partial" if one_succeeds else "failed")
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == ("partial" if one_succeeds else "failed")
    assert "浏览器未连接" in huaban["message"] and "已停止" in huaban["message"]
    assert huaban["error_code"] == "browser_disconnected"
    assert huaban["download_failed"] == 1 and huaban["browser_skipped"] == (0 if one_succeeds else 1)
    assert huaban["download_succeeded"] == int(one_succeeds) and huaban["downloaded"] == int(one_succeeds)
    assert huaban["download_duplicates"] == 0
    assert huaban["warnings"]
    assert app.read_job(result["id"])["source_results"] == result["source_results"]
    if one_succeeds:
        assert Path(result["items"][0]["local_path"]).read_bytes() == content


@pytest.mark.parametrize("error_code", ["timeout", "network_error"])
def test_huaban_repeated_browser_failure_stops_after_two_requests(isolated_data, monkeypatch, error_code):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    urls = [f"https://gd-hbimg-edge.huaban.com/{index}.png" for index in range(4)]
    monkeypatch.setattr(collectors, "search_source", lambda *args: [
        collectors.Candidate("huaban", "参考", url, f"https://huaban.com/pins/{index}/")
        for index, url in enumerate(urls)])
    downloads = []

    class Bridge:
        def __init__(self, **kwargs):
            pass
        def download(self, url, **kwargs):
            downloads.append(url)
            raise huaban_browser.HuabanBrowserError("bounded failure", code=error_code)

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    original_client = httpx.Client
    requests = []
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(567)), **kwargs))
    body = app.NewJob(brief="连续错误早停", ai_mode="none", sources=["huaban"], limit=4, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert result["status"] == "failed" and downloads == urls[:2] and requests == []
    huaban = result["source_results"]["huaban"]
    assert huaban["error_code"] == error_code and huaban["status"] == "failed"
    assert huaban["download_failed"] == 2 and huaban["browser_skipped"] == 2
    assert huaban["download_succeeded"] == 0 and huaban["download_duplicates"] == 0
    assert "连续 2 次" in huaban["message"]
    assert any("未请求" in warning for warning in huaban["warnings"])


@pytest.mark.parametrize("error_code", ["browser_disconnected", "login_required", "verification_required",
                                        "rate_limited", "cdn_blocked", "cancelled", "background_unavailable"])
def test_huaban_fatal_browser_error_preserves_other_source_shared_url(isolated_data, monkeypatch, error_code):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    shared_url = "https://gd-hbimg-edge.huaban.com/shared.png"
    sources = {
        "huaban": [collectors.Candidate("huaban", "参考", url, "https://huaban.com/pins/1/") for url in
                   [shared_url, "https://gd-hbimg-edge.huaban.com/skipped.png"]],
        "artstation": [collectors.Candidate("artstation", "参考", shared_url, "https://www.artstation.com/artwork/fixture")],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    downloads = []

    class Bridge:
        def __init__(self, **kwargs):
            pass
        def download(self, url, **kwargs):
            downloads.append(url)
            raise huaban_browser.HuabanBrowserError("bounded failure", code=error_code)

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(200, content=fixture_image())), **kwargs))
    body = app.NewJob(brief="保留其它来源", ai_mode="none", sources=["huaban", "artstation"], limit=3, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert result["status"] == "partial" and downloads == [shared_url]
    assert [str(request.url) for request in requests] == [shared_url]
    assert [item["source"] for item in result["items"]] == ["artstation"]
    huaban = result["source_results"]["huaban"]
    assert huaban["error_code"] == error_code and huaban["status"] == "failed"
    assert huaban["download_failed"] == 1 and huaban["browser_skipped"] == 1
    assert huaban["download_succeeded"] == 0 and "已停止" in huaban["message"]
    if error_code in {"login_required", "verification_required"}:
        assert "图片服务器拒绝访问" in huaban["message"] and "链接过期或CDN限制" in huaban["message"]
        assert "需要登录" not in huaban["message"] and "需要完成验证" not in huaban["message"]


def test_huaban_browser_stop_requires_consecutive_same_errors_and_resets_on_success(isolated_data, monkeypatch):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    outcomes = ["timeout", "network_error", "timeout", None, "timeout", "timeout", None]
    urls = [f"https://gd-hbimg-edge.huaban.com/{index}.png" for index in range(len(outcomes))]
    monkeypatch.setattr(collectors, "search_source", lambda *args: [
        collectors.Candidate("huaban", "参考", url, "https://huaban.com/pins/1/") for url in urls])
    downloads = []

    class Bridge:
        def __init__(self, **kwargs):
            pass
        def download(self, url, **kwargs):
            downloads.append(url)
            outcome = outcomes[urls.index(url)]
            if outcome:
                raise huaban_browser.HuabanBrowserError("bounded failure", code=outcome)
            return huaban_browser.BrowserImage(fixture_image(), "image/png", url)

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setattr(app, "check_public_url", Mock(side_effect=AssertionError("must use browser")))
    body = app.NewJob(brief="连续同类错误", ai_mode="none", sources=["huaban"], limit=7, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert result["status"] == "partial" and downloads == urls[:6]
    huaban = result["source_results"]["huaban"]
    assert huaban["error_code"] == "timeout" and huaban["status"] == "partial"
    assert huaban["download_failed"] == 5 and huaban["browser_skipped"] == 1
    assert huaban["download_succeeded"] == 1 and huaban["downloaded"] == 1


def test_huaban_browser_duplicate_remains_successful_after_fatal_stop(isolated_data, monkeypatch):
    import collectors
    import huaban_browser

    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    urls = [f"https://gd-hbimg-edge.huaban.com/{index}.png" for index in range(3)]
    sources = {
        "artstation": [collectors.Candidate("artstation", "原图", "https://example.org/original.png", "https://www.artstation.com/artwork/fixture")],
        "huaban": [collectors.Candidate("huaban", "参考", url, "https://huaban.com/pins/1/") for url in urls],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    downloads = []
    content = fixture_image()

    class Bridge:
        def __init__(self, **kwargs):
            pass
        def download(self, url, **kwargs):
            downloads.append(url)
            if url == urls[0]:
                return huaban_browser.BrowserImage(content, "image/png", url)
            raise huaban_browser.HuabanBrowserError("bounded failure", code="cdn_blocked", http_status=567)

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=content)), **kwargs))
    body = app.NewJob(brief="重复素材统计", ai_mode="none", sources=["artstation", "huaban"], limit=4, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert result["status"] == "partial" and downloads == urls[:2]
    assert len(result["items"]) == 1 and result["duplicate_count"] == 1
    assert Path(result["items"][0]["local_path"]).read_bytes() == content
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "partial" and huaban["error_code"] == "cdn_blocked"
    assert huaban["download_failed"] == 1 and huaban["browser_skipped"] == 1
    assert huaban["download_succeeded"] == 1 and huaban["download_duplicates"] == 1 and huaban["downloaded"] == 0
    assert result["items"][0]["duplicate_sources"] == [{"source": "huaban", "source_url": "https://huaban.com/pins/1/"}]


@pytest.mark.parametrize(("error_code", "http_status", "wrappers"), [
    ("login_required", 401, 0), ("verification_required", 403, 1), ("rate_limited", 429, 2),
    ("cdn_blocked", 567, 3), ("timeout", None, 4),
])
def test_huaban_search_failure_preserves_safe_bridge_diagnostics(isolated_data, monkeypatch, error_code, http_status, wrappers):
    import collectors
    import huaban_browser

    marker = "UPSTREAM_RESPONSE_MUST_NOT_BE_SAVED"
    failure = huaban_browser.HuabanBrowserError(marker, code=error_code, http_status=http_status)
    for _ in range(wrappers):
        wrapper = collectors.SourceError(marker)
        wrapper.__cause__ = failure
        failure = wrapper
    def search(*args):
        raise failure
    monkeypatch.setattr(collectors, "search_source", search)
    body = app.NewJob(brief="花瓣搜索诊断", ai_mode="none", sources=["huaban"], limit=1, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    assert result["status"] == "failed"
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "failed" and huaban["found"] == 0 and huaban["error_code"] == error_code
    if http_status is None:
        assert "http_status" not in huaban
    else:
        assert huaban["http_status"] == http_status
    assert "花瓣" in huaban["message"] and marker not in json.dumps(result, ensure_ascii=False)
    assert app.read_job(result["id"])["source_results"] == result["source_results"]


@pytest.mark.parametrize("unsafe_status", [True, "403", 99, 600, None])
def test_huaban_search_bridge_diagnostics_validate_attributes(isolated_data, monkeypatch, unsafe_status):
    import collectors
    import huaban_browser

    failure = huaban_browser.HuabanBrowserError("upstream body must not escape")
    # Defend the application boundary even if an adapter bypasses the normal
    # constructor's attribute validation.
    failure.code = {"unexpected": "payload"}
    failure.http_status = unsafe_status
    def search(*args):
        raise failure
    monkeypatch.setattr(collectors, "search_source", search)
    body = app.NewJob(brief="安全搜索诊断", ai_mode="none", sources=["huaban"], limit=1, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    huaban = result["source_results"]["huaban"]
    assert huaban["error_code"] == "browser_error" and "http_status" not in huaban
    assert "upstream body" not in json.dumps(result, ensure_ascii=False)


def test_huaban_search_does_not_accept_code_attributes_from_untyped_error(isolated_data, monkeypatch):
    import collectors

    failure = collectors.SourceError("普通来源故障")
    failure.code = "rate_limited"
    failure.http_status = 429
    def search(*args):
        raise failure
    monkeypatch.setattr(collectors, "search_source", search)
    body = app.NewJob(brief="限定错误类型", ai_mode="none", sources=["huaban"], limit=1, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    huaban = result["source_results"]["huaban"]
    assert huaban["message"] == "普通来源故障"
    assert "error_code" not in huaban and "http_status" not in huaban


def test_huaban_search_bridge_cause_scan_has_a_depth_bound(isolated_data, monkeypatch):
    import collectors
    import huaban_browser

    failure = huaban_browser.HuabanBrowserError("private upstream body", code="cdn_blocked", http_status=567)
    for _ in range(5):
        wrapper = collectors.SourceError("搜索失败")
        wrapper.__cause__ = failure
        failure = wrapper
    def search(*args):
        raise failure
    monkeypatch.setattr(collectors, "search_source", search)
    body = app.NewJob(brief="限定错误深度", ai_mode="none", sources=["huaban"], limit=1, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)

    huaban = result["source_results"]["huaban"]
    assert "error_code" not in huaban and "http_status" not in huaban
    assert huaban["message"] == "搜索失败"
    assert "private upstream body" not in json.dumps(result, ensure_ascii=False)


def test_pipeline_keeps_successful_sources_when_one_fails(isolated_data, monkeypatch):
    import collectors
    def source(name, queries, limit, settings):
        if name == "pinterest":
            raise collectors.SourceError("需要登录")
        return [collectors.Candidate(name, "测试夹具", "https://example.org/sample.png", "https://example.org/reference")]
    monkeypatch.setattr(collectors, "search_source", source)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"}))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", ai_mode="none", sources=["pinterest", "huaban"], limit=2, eagle_import=False)
    job = app.make_job(body)
    result = app.execute_job(job["id"], body)
    assert result["status"] == "partial"
    assert len(result["items"]) == 1
    assert result["items"][0]["source_url"] == "https://example.org/reference"
    assert Path(result["items"][0]["local_path"]).is_file()
    assert any("Pinterest" in warning for warning in result["warnings"])


def test_huaban_567_skips_only_matching_source_host_and_keeps_other_downloads(isolated_data, monkeypatch):
    import collectors

    blocked_host = "gd-hbimg-edge.huaban.com"
    candidate_urls = [f"https://{blocked_host}/blocked.jpg?auth_key=public-signature",
                      f"https://{blocked_host}/must-not-request.jpg?auth_key=public-signature",
                      "https://hbimg.huaban.com/other-cdn.png"]
    sources = {
        "huaban": [collectors.Candidate("huaban", "图文参考", url, f"https://huaban.com/pins/{index}/") for index, url in enumerate(candidate_urls, 1)],
        "artstation": [collectors.Candidate("artstation", "另一图源", f"https://{blocked_host}/other-source.png", "https://www.artstation.com/artwork/fixture")],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []
    other_image = io.BytesIO()
    Image.new("RGB", (360, 480), "#cc8855").save(other_image, "PNG")

    def response(request):
        requests.append(request)
        if request.url.path == "/blocked.jpg":
            return httpx.Response(567, text="private CDN response public-signature")
        assert request.url.path != "/must-not-request.jpg"
        content = other_image.getvalue() if request.url.host == "hbimg.huaban.com" else fixture_image()
        return httpx.Response(200, content=content, headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="长图设计 活动 营销", ai_mode="none", sources=["huaban", "artstation"], limit=4, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert result["status"] == "partial" and len(result["items"]) == 2
    assert [request.url.path for request in requests] == ["/blocked.jpg", "/other-source.png", "/other-cdn.png"]
    assert all(Path(item["local_path"]).is_file() for item in result["items"])
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "partial" and huaban["found"] == 3 and huaban["downloaded"] == 1
    assert huaban["download_failed"] == 1 and huaban["blocked_skipped"] == 1
    assert huaban["download_succeeded"] == 1 and huaban["download_duplicates"] == 0
    assert huaban["blocked_hosts"] == [blocked_host]
    assert huaban["message"] == "花瓣图片CDN防护拦截（HTTP567）"
    assert result["source_results"]["artstation"]["status"] == "ok"
    assert result["source_results"]["artstation"]["downloaded"] == 1
    assert any("未请求" in warning for warning in result["warnings"])
    assert all("public-signature" not in warning and "private CDN response" not in warning for warning in result["warnings"])
    assert result["ai_request_count"] == 0 and result["eagle"]["status"] == "disabled"


def test_huaban_567_records_redirect_host_without_blocking_other_exact_hosts(isolated_data, monkeypatch):
    import collectors

    origin_host = "hbimg.huaban.com"
    blocked_host = "gd-hbimg-edge.huaban.com"
    urls = [f"https://{origin_host}/redirect.png", f"https://{origin_host}/same-origin.png",
            f"https://{blocked_host}/same-response-host.png", f"https://other.{blocked_host}/different-host.png"]
    monkeypatch.setattr(collectors, "search_source", lambda *args: [collectors.Candidate("huaban", "长图参考", url, "https://huaban.com/pins/1/") for url in urls])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []

    def response(request):
        requests.append(request)
        if request.url.path == "/redirect.png":
            return httpx.Response(302, headers={"Location": f"https://{blocked_host}/blocked.png"})
        if request.url.path == "/blocked.png":
            return httpx.Response(567)
        assert request.url.host == "other." + blocked_host
        return httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="文旅活动 长图设计", ai_mode="none", sources=["huaban"], limit=3, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(requests) == 3 and [request.url.path for request in requests] == ["/redirect.png", "/blocked.png", "/different-host.png"]
    assert result["status"] == "partial" and len(result["items"]) == 1
    assert Path(result["items"][0]["local_path"]).is_file()
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "partial" and huaban["blocked_hosts"] == sorted([origin_host, blocked_host])
    assert huaban["download_failed"] == 1 and huaban["blocked_skipped"] == 2 and huaban["download_succeeded"] == 1


def test_huaban_567_does_not_suppress_another_source_with_the_same_image_url(isolated_data, monkeypatch):
    import collectors

    shared_url = "https://gd-hbimg-edge.huaban.com/shared.png"
    sources = {
        "huaban": [collectors.Candidate("huaban", "访问受限", shared_url, "https://huaban.com/pins/1/"),
                   collectors.Candidate("huaban", "同域跳过", "https://gd-hbimg-edge.huaban.com/skipped.png", "https://huaban.com/pins/2/")],
        "artstation": [collectors.Candidate("artstation", "其他来源继续", shared_url, "https://www.artstation.com/artwork/fixture")],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []

    def response(request):
        requests.append(request)
        assert str(request.url) == shared_url
        return httpx.Response(567) if len(requests) == 1 else httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="长图参考", ai_mode="none", sources=["huaban", "artstation"], limit=2, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(requests) == 2 and len(result["items"]) == 1 and result["items"][0]["source"] == "artstation"
    assert result["status"] == "partial" and result["source_results"]["artstation"]["downloaded"] == 1
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "failed" and huaban["download_succeeded"] == 0
    assert huaban["download_failed"] == 1 and huaban["blocked_skipped"] == 1


def test_huaban_successful_duplicate_is_partial_after_block_not_failed(isolated_data, monkeypatch):
    import collectors

    sources = {
        "artstation": [collectors.Candidate("artstation", "保留原图", "https://cdn.artstation.com/original.png", "https://www.artstation.com/artwork/fixture")],
        "huaban": [collectors.Candidate("huaban", "同图来源", "https://hbimg.huaban.com/duplicate.png", "https://huaban.com/pins/1/"),
                   collectors.Candidate("huaban", "受限图片", "https://gd-hbimg-edge.huaban.com/blocked.png", "https://huaban.com/pins/2/"),
                   collectors.Candidate("huaban", "同CDN跳过", "https://gd-hbimg-edge.huaban.com/skipped.png", "https://huaban.com/pins/3/")],
    }
    monkeypatch.setattr(collectors, "search_source", lambda name, *args: sources[name])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []

    def response(request):
        requests.append(request)
        assert request.url.path != "/skipped.png"
        return httpx.Response(567) if request.url.path == "/blocked.png" else httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="文旅长图参考", ai_mode="none", sources=["artstation", "huaban"], limit=3, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(requests) == 3 and len(result["items"]) == 1 and result["duplicate_count"] == 1
    item = result["items"][0]
    assert item["source"] == "artstation" and Path(item["local_path"]).is_file()
    assert item["duplicate_sources"] == [{"source": "huaban", "source_url": "https://huaban.com/pins/1/"}]
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "partial" and huaban["downloaded"] == 0
    assert huaban["download_succeeded"] == 1 and huaban["download_duplicates"] == 1
    assert huaban["download_failed"] == 1 and huaban["blocked_skipped"] == 1
    assert result["status"] == "partial"


def test_huaban_all_blocked_reports_one_failed_request_and_remaining_unrequested(isolated_data, monkeypatch):
    import collectors

    urls = [f"https://gd-hbimg-edge.huaban.com/{index}.png" for index in range(3)]
    monkeypatch.setattr(collectors, "search_source", lambda *args: [collectors.Candidate("huaban", "长图参考", url, "https://huaban.com/pins/1/") for url in urls])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    requests = []
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(567)), **kwargs))
    body = app.NewJob(brief="长图设计 活动 营销", ai_mode="none", sources=["huaban"], limit=3, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(requests) == 1 and result["status"] == "failed" and result["items"] == []
    huaban = result["source_results"]["huaban"]
    assert huaban["status"] == "failed" and huaban["downloaded"] == 0
    assert huaban["download_failed"] == 1 and huaban["blocked_skipped"] == 2 and huaban["download_succeeded"] == 0
    assert huaban["download_duplicates"] == 0 and huaban["message"] == "花瓣图片CDN防护拦截（HTTP567）"
    assert app.read_job(result["id"])["source_results"] == result["source_results"]


def test_x_link_pipeline_downloads_and_keeps_original_source_when_search_source_fails(isolated_data, monkeypatch):
    import collectors

    def blocked(*args, **kwargs):
        raise collectors.SourceError("需要登录")

    monkeypatch.setattr(collectors, "_search_pinterest", blocked)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client

    def response(request):
        if request.url.host == "api.fxtwitter.com":
            return httpx.Response(200, json={"code": 200, "tweet": {
                "id": "123456789", "url": "https://x.com/Designer/status/123456789",
                "text": "包装排版参考", "author": {"name": "Designer", "screen_name": "Designer"},
                "media": {"photos": [{"url": "https://pbs.twimg.com/media/sample.png", "width": 480, "height": 360}]},
            }})
        assert request.url.host == "pbs.twimg.com"
        return httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="包装排版参考", ai_mode="none", sources=["pinterest", "x"], limit=1,
                      source_urls=["https://twitter.com/Designer/status/123456789?s=20"], eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert result["status"] == "partial"
    assert result["source_results"]["x"]["downloaded"] == 1
    item = result["items"][0]
    assert item["source"] == "x" and item["source_url"] == "https://x.com/Designer/status/123456789"
    assert item["author"] == "Designer"
    assert (item["width"], item["height"]) == (480, 360)
    assert Path(item["local_path"]).is_file()
    assert result["ai_request_count"] == 0 and result["eagle"]["status"] == "disabled"


def test_x_keyword_pipeline_searches_from_brief_and_downloads_with_public_post_source(isolated_data, monkeypatch):
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    searched = []

    def response(request):
        if request.url.host == "api.fxtwitter.com":
            assert request.url.path == "/2/search"
            assert "弗洛洛" in request.url.params["q"]
            assert "filter:images" in request.url.params["q"]
            assert "authorization" not in request.headers and "cookie" not in request.headers
            searched.append(request.url)
            return httpx.Response(200, json={"code": 200, "results": [{
                "id": "123456789", "url": "https://x.com/Designer/status/123456789",
                "text": "弗洛洛视觉参考", "author": {"name": "Designer", "screen_name": "Designer"},
                "media": {"photos": [{"type": "photo", "url": "https://pbs.twimg.com/media/sample.png", "width": 480, "height": 360}]},
            }], "cursor": {"top": None, "bottom": None}})
        assert request.url.host == "pbs.twimg.com"
        return httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"})

    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(response), **kwargs))
    body = app.NewJob(brief="弗洛洛", ai_mode="none", sources=["x"], limit=1, eagle_import=False)
    assert body.source_urls == [] and body.keywords == []
    result = app.execute_job(app.make_job(body)["id"], body)
    assert searched and result["status"] == "complete"
    assert result["source_results"]["x"] == {"status": "ok", "found": 1, "warnings": [], "downloaded": 1}
    item = result["items"][0]
    assert item["source"] == "x" and item["source_url"] == "https://x.com/Designer/status/123456789"
    assert item["author"] == "Designer" and (item["width"], item["height"]) == (480, 360)
    assert Path(item["local_path"]).is_file()
    assert result["ai_request_count"] == 0 and result["eagle"]["status"] == "disabled"


@pytest.mark.parametrize("sources, urls, message", [
    (["behance"], ["https://www.behance.net/search/projects?search=packaging"], "仅支持"),
    (["behance"], ["https://www.behance.net.evil.test/gallery/123/Gift"], "仅支持"),
    (["pinterest"], ["https://www.behance.net/gallery/123/Gift"], "同时选择"),
    (["pinterest"], ["https://x.com/Designer/status/123456789"], "同时选择"),
    (["x"], ["https://x.com/search?q=design"], "仅支持"),
    (["x"], ["https://x.com.evil.test/Designer/status/123456789"], "仅支持"),
    (["x"], ["https://private:secret@x.com/Designer/status/123456789"], "仅支持"),
    (["pinterest"], ["https://www.xiaohongshu.com/explore/65abcdef0123456789abcdef?xsec_token=sample"], "同时选择"),
    (["x"], ["https://xhslink.com/a/Sample123"], "同时选择"),
    (["pinterest"], ["https://www.douyin.com/note/123456789"], "同时选择"),
])
def test_job_validates_links_before_creating_task(sources, urls, message):
    with pytest.raises(ValueError, match=message):
        app.NewJob(brief="视觉参考", sources=sources, source_urls=urls, eagle_import=False)


@pytest.mark.parametrize("sources, urls", [
    (["x"], []),
    (["pinterest", "x"], []),
    (["behance"], []),
    (["behance", "x"], []),
    (["pinterest", "behance"], []),
    (["behance", "x"], ["https://www.behance.net/gallery/123/Gift"]),
])
def test_job_accepts_keyword_search_without_required_source_links(sources, urls):
    body = app.NewJob(brief="视觉参考", sources=sources, source_urls=urls, ai_mode="none", eagle_import=False)
    assert body.sources == sources and body.source_urls == urls


def test_job_accepts_all_supported_sources_and_mixed_project_post_links():
    behance = "https://www.behance.net/gallery/123/Gift"
    post = "https://x.com/Designer/status/123456789"
    body = app.NewJob(brief="视觉参考", sources=list(app.SOURCES),
                      source_urls=[" " + behance + " ", post, post], eagle_import=False)
    assert len(body.sources) == len(app.SOURCES) == 9
    assert body.sources == list(app.SOURCES)
    assert body.source_urls == [behance, post]


def test_source_warnings_are_isolated_and_downloads_are_retained(isolated_data, monkeypatch):
    import collectors

    project = "https://www.artstation.com/artwork/fixture"
    post = "https://x.com/Designer/status/123456789"
    barrier = threading.Barrier(2)
    warning_lists = []

    def source(name, queries, limit, settings):
        warning_lists.append(settings["warnings"])
        assert settings["source_urls"] == [post]
        if name == "artstation":
            settings["warnings"].extend(["另一个作品访问受限，已跳过", "另一个作品访问受限，已跳过"])
        barrier.wait(timeout=5)
        return [collectors.Candidate(name, "排版参考", f"https://example.org/{name}.png", project if name == "artstation" else post)]

    monkeypatch.setattr(collectors, "search_source", source)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"}))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="包装排版参考", sources=["artstation", "x"], source_urls=[post],
                      limit=2, ai_mode="none", eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len({id(warnings) for warnings in warning_lists}) == 2
    assert result["status"] == "partial"
    assert result["source_results"]["artstation"]["status"] == "partial"
    assert result["source_results"]["artstation"]["warnings"] == ["另一个作品访问受限，已跳过"]
    assert result["source_results"]["x"]["status"] == "ok"
    assert result["source_results"]["x"]["warnings"] == []
    assert result["warnings"] == ["ArtStation：另一个作品访问受限，已跳过"]
    assert result["source_results"]["artstation"]["downloaded"] == 1
    assert result["items"][0]["source_url"] == project
    assert Path(result["items"][0]["local_path"]).is_file()
    assert result["ai_request_count"] == 0 and result["eagle"]["status"] == "disabled"


@pytest.mark.parametrize("reasons", [
    ["帖子访问受限", "帖子访问受限"],
    ["帖子访问受限", "帖子访问受限", "另一个帖子已删除"],
])
def test_all_failed_post_links_show_each_failure_once_and_preserve_source_details(isolated_data, monkeypatch, reasons):
    import collectors

    def blocked(name, queries, limit, settings):
        settings["warnings"].extend(reasons)
        raise collectors.SourceError(reasons[0])

    monkeypatch.setattr(collectors, "search_source", blocked)
    body = app.NewJob(brief="包装排版参考", sources=["x"],
                      source_urls=["https://x.com/Designer/status/123", "https://x.com/Designer/status/456"],
                      ai_mode="none", eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    unique_reasons = list(dict.fromkeys(reasons))
    assert result["status"] == "failed" and result["items"] == []
    assert result["source_results"]["x"] == {
        "status": "failed", "found": 0, "message": reasons[0], "warnings": unique_reasons,
    }
    source_warnings = [warning for warning in result["warnings"] if warning.startswith("X：")]
    assert source_warnings == ["X：" + reason for reason in unique_reasons]
    assert len(result["warnings"]) == len(unique_reasons) + 1
    assert "图源没有返回可下载图片" in result["warnings"][-1]
    saved = app.read_job(result["id"])
    assert saved["warnings"] == result["warnings"]
    assert saved["source_results"] == result["source_results"]


def test_http_api_lists_social_sources_and_preserves_x_search(isolated_data, monkeypatch):
    import ai_engine
    import api_settings

    queued = Mock()
    monkeypatch.setattr(app, "QUEUE", queued)
    monkeypatch.setattr(ai_engine, "ai_status", lambda: {"available": False})
    monkeypatch.setattr(api_settings, "public_config", lambda: {"available": False, "model": ""})
    monkeypatch.setattr(app, "eagle_status", lambda: {"available": False})
    with TestClient(app.app) as client:
        status = client.get("/api/status")
        assert status.status_code == 200
        assert status.json()["version"] == app.VERSION
        assert {source["id"] for source in status.json()["sources"]} == set(app.SOURCES)
        assert {"xiaohongshu", "douyin"} <= set(app.SOURCES)
        x_source = next(source for source in status.json()["sources"] if source["id"] == "x")
        assert "关键词搜图" in x_source["detail"] and "实验" in x_source["detail"]
        behance_source = next(source for source in status.json()["sources"] if source["id"] == "behance")
        assert "关键词搜图" in behance_source["detail"] and "实验" in behance_source["detail"]
        for sources, urls, message in [
            (["x"], ["https://www.xiaohongshu.com/explore/65abcdef0123456789abcdef?xsec_token=sample"], "同时选择"),
            (["x"], ["https://xhslink.com/a/Sample123"], "同时选择"),
        ]:
            rejected = client.post("/api/jobs", json={"brief": "包装参考", "sources": sources,
                                                    "source_urls": urls, "ai_mode": "none", "eagle_import": False})
            assert rejected.status_code == 422 and message in rejected.text
            queued.submit.assert_not_called()
        assert not list(isolated_data.glob("*/job.json"))
        x_response = client.post("/api/jobs", json={"brief": "弗洛洛", "sources": ["x"],
                                                 "ai_mode": "none", "eagle_import": False})
        assert x_response.status_code == 200 and x_response.json()["sources"] == ["x"]
        queued.submit.assert_called_once()
        x_request = queued.submit.call_args.args[2]
        assert x_request.brief == "弗洛洛" and x_request.source_urls == [] and x_request.keywords == []
    assert len(list(isolated_data.glob("*/job.json"))) == 1


@pytest.mark.parametrize("keywords", [[], ["coffee packaging"]])
def test_http_api_queues_behance_keyword_search_without_links(isolated_data, monkeypatch, keywords):
    queued = Mock()
    monkeypatch.setattr(app, "QUEUE", queued)
    with TestClient(app.app) as client:
        response = client.post("/api/jobs", json={"brief": "coffee packaging", "sources": ["behance"],
                                                "keywords": keywords, "ai_mode": "none", "eagle_import": False})
    assert response.status_code == 200
    assert response.json()["sources"] == ["behance"]
    queued.submit.assert_called_once()
    request = queued.submit.call_args.args[2]
    assert request.brief == "coffee packaging" and request.keywords == keywords and request.source_urls == []
    assert request.ai_mode == "none" and request.eagle_import is False
    assert len(list(isolated_data.glob("*/job.json"))) == 1


@pytest.mark.parametrize("source, url", [
    ("x", "https://x.com/Designer/status/123456789"),
    ("x", ""),
    ("behance", "https://www.behance.net/gallery/123/Gift"),
    ("behance", ""),
])
def test_cli_accepts_link_import_and_keyword_search(monkeypatch, capsys, source, url):
    import sys
    import reference_cli

    argv = ["reference_cli.py", "run", "--brief", "包装参考", "--source", source, "--ai", "none", "--no-eagle"]
    if url:
        argv.extend(["--source-url", url])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(app, "make_job", lambda body: {"id": "fixture"})
    executed = Mock(return_value={"status": "complete", "items": []})
    monkeypatch.setattr(app, "execute_job", executed)
    assert reference_cli.main() == 0
    request = executed.call_args.args[1]
    assert request.sources == [source] and request.source_urls == ([url] if url else [])
    assert request.ai_mode == "none" and not request.eagle_import
    assert "complete" in capsys.readouterr().out


def test_cli_accepts_xiaohongshu_source_choice(monkeypatch, capsys):
    import sys
    import reference_cli

    monkeypatch.setattr(sys, "argv", [
        "reference_cli.py", "run", "--brief", "包装参考", "--source", "xiaohongshu",
        "--ai", "none", "--no-eagle",
    ])
    monkeypatch.setattr(app, "make_job", lambda body: {"id": "fixture"})
    executed = Mock(return_value={"status": "complete", "items": []})
    monkeypatch.setattr(app, "execute_job", executed)
    assert reference_cli.main() == 0
    request = executed.call_args.args[1]
    assert request.sources == ["xiaohongshu"]
    assert "complete" in capsys.readouterr().out


def test_legacy_xiaohongshu_job_remains_readable_and_exportable(isolated_data):
    job = app.make_job(app.NewJob(brief="旧小红书参考", ai_mode="none", eagle_import=False))
    source_url = "https://www.xiaohongshu.com/explore/65abcdef0123456789abcdef?xsec_token=legacy"
    image = fixture_image()
    file = app.job_dir(job["id"]) / "images" / "fixture.png"
    file.parent.mkdir()
    file.write_bytes(image)
    job.update(status="complete", sources=["xiaohongshu"], source_urls=[source_url],
               source_results={"xiaohongshu": {"status": "ok", "found": 1, "downloaded": 1, "warnings": []}})
    job["items"] = [{"id": "fixture", "title": "旧参考", "category": "包装", "filename": "fixture.png",
                     "source": "xiaohongshu", "source_url": source_url, "author": "旧作者", "local_path": str(file),
                     "duplicate_sources": [{"source": "xiaohongshu", "source_url": source_url}]}]
    app.write_job(job)
    saved_bytes = (file.parent.parent / "job.json").read_bytes()
    with TestClient(app.app) as client:
        listing = client.get("/api/jobs")
        detail = client.get(f"/api/jobs/{job['id']}")
        manifest_response = client.get(f"/api/jobs/{job['id']}/manifest.json")
        export = client.get(f"/api/jobs/{job['id']}/export.zip")
    assert all(response.status_code == 200 for response in [listing, detail, manifest_response, export])
    summary = next(entry for entry in listing.json() if entry["id"] == job["id"])
    for result in [summary, detail.json(), manifest_response.json()]:
        assert result["sources"] == job["sources"] and result["source_urls"] == job["source_urls"]
        assert result["source_results"] == job["source_results"]
    public_item = {key: value for key, value in job["items"][0].items() if key != "local_path"}
    assert detail.json()["items"] == [public_item]
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest == manifest_response.json()
        assert {key: value for key, value in manifest["items"][0].items() if key != "file"} == public_item
        assert archive.read(manifest["items"][0]["file"]) == image
        assert source_url.replace("&", "&amp;") in archive.read("index.html").decode()
    assert (file.parent.parent / "job.json").read_bytes() == saved_bytes


def test_duplicate_keeps_secondary_provenance(isolated_data, monkeypatch):
    import collectors
    def source(name, queries, limit, settings):
        return [collectors.Candidate(name, "夹具", f"https://example.org/{name}.png", f"https://example.org/{name}")]
    monkeypatch.setattr(collectors, "search_source", source)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image()))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", ai_mode="none", sources=["huaban", "artstation"], limit=2, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(result["items"]) == 1
    assert result["duplicate_count"] == 1
    assert result["items"][0]["duplicate_sources"] == [{"source": "artstation", "source_url": "https://example.org/artstation"}]
    assert Path(result["items"][0]["local_path"]).is_file()


def test_export_is_portable_and_categories_cannot_escape_archive(isolated_data):
    job = app.make_job(app.NewJob(brief="<script>alert(1)</script>", ai_mode="none"))
    file = app.job_dir(job["id"]) / "images" / "fixture.png"
    file.parent.mkdir()
    file.write_bytes(fixture_image())
    job["status"] = "complete"
    job["items"] = [{"id": "fixture", "title": "<unsafe>", "category": "../甲/乙", "filename": "fixture.png", "source": "fixture", "source_url": "https://example.org", "local_path": str(file)}]
    app.write_job(job)
    response = app.export_zip(job["id"])
    with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
        names = archive.namelist()
        assert "index.html" in names and "manifest.json" in names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["items"][0]["file"] in names
        assert all(".." not in part for name in names for part in Path(name).parts)
        assert "<script>" not in archive.read("index.html").decode()


def test_local_api_edit_persists_and_cross_origin_is_rejected(isolated_data):
    job = app.make_job(app.NewJob(brief="参考图片"))
    job["status"] = "complete"
    job["items"] = [{"id": "image1", "starred": False, "category": "待分类"}]
    app.write_job(job)
    with TestClient(app.app) as client:
        response = client.patch(f"/api/jobs/{job['id']}/items/image1", json={"starred": True})
        assert response.status_code == 200 and response.json()["starred"] is True
        assert app.read_job(job["id"])["items"][0]["starred"] is True
        bad = client.post("/api/jobs", json={"brief": "恶意请求"}, headers={"Origin": "https://another-site.example"})
        assert bad.status_code == 403


def test_ai_failure_preserves_downloads_as_unclassified(isolated_data, monkeypatch):
    import collectors
    import ai_engine
    monkeypatch.setattr(ai_engine, "plan_brief", lambda *args, **kwargs: {"keywords": ["test"], "categories": ["包装"], "intent": "test"})
    def unavailable(*args, **kwargs):
        raise RuntimeError("AI 超时")
    monkeypatch.setattr(ai_engine, "classify_images", unavailable)
    monkeypatch.setattr(collectors, "search_source", lambda *args, **kwargs: [collectors.Candidate("huaban", "夹具", "https://example.org/sample.png", "https://example.org/reference")])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image()))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", sources=["huaban"], limit=1, ai_mode='codex', eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert result["status"] == "partial"
    assert result["items"][0]["analysis_status"] == "pending"
    assert result["items"][0]["score"] is None
    assert "AI 分类未完成" in " ".join(result["warnings"])


def test_different_solid_colors_are_not_near_duplicates():
    blue = {"width": 400, "height": 400, "sha256": "blue", "dhash": "0" * 16, "visual_fingerprint": [0, 0, 255] * 64}
    red = {**blue, "sha256": "red", "visual_fingerprint": [255, 0, 0] * 64}
    assert app.find_duplicate(red, [blue]) is None


def test_recovery_marks_jobs_without_live_owner_as_interrupted(isolated_data):
    job = app.make_job(app.NewJob(brief="中断任务"))
    del job['owner_pid']
    app.write_job(job)
    app.recover_interrupted_jobs()
    recovered = app.read_job(job['id'])
    assert recovered['status'] == 'failed'
    assert '上次进程已退出' in recovered['warnings'][0]


def test_eagle_confirmation_is_persisted_and_repeat_import_reports_skips(isolated_data, monkeypatch):
    import eagle_bridge
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none'))
    job['status'] = 'complete'
    job['items'] = [{'id': 'one', 'category': '包装', 'title': 'reference'}]
    app.write_job(job)
    class FakeEagle:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def sync_job(self, job, state_dir, folder_name='', on_progress=None):
            return {'status': 'complete', 'confirmed': 1, 'total': 1, 'newly_submitted': 0,
                    'pending': 0, 'folder_id': 'folder1', 'folder_name': '包装参考'}
    monkeypatch.setattr(eagle_bridge, 'EagleClient', FakeEagle)
    result = app.run_eagle(job['id'])
    assert result['status'] == 'complete' and result['skipped'] == 1
    saved = app.read_job(job['id'])
    assert saved['eagle']['folder_id'] == 'folder1'
    assert saved['status'] == 'complete'


def test_eagle_failure_keeps_existing_images_and_partial_status(isolated_data, monkeypatch):
    import eagle_bridge
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none'))
    job['status'] = 'complete'
    job['items'] = [{'id': 'one', 'category': '包装', 'title': 'reference'}]
    app.write_job(job)
    class FakeEagle:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def sync_job(self, *args, **kwargs): raise RuntimeError('Eagle 未打开')
    monkeypatch.setattr(eagle_bridge, 'EagleClient', FakeEagle)
    result = app.run_eagle(job['id'])
    saved = app.read_job(job['id'])
    assert result['status'] == 'failed' and len(saved['items']) == 1
    assert saved['status'] == 'partial'


def test_public_api_settings_never_exposes_secret(isolated_data, monkeypatch):
    import api_settings
    monkeypatch.setattr(api_settings, 'CONFIG_PATH', isolated_data / 'config' / 'ai.json')
    api_settings.save_config({'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'secret-fixture-only'})
    with TestClient(app.app) as client:
        response = client.get('/api/settings/ai')
    assert response.status_code == 200 and response.json()['key_configured']
    assert 'secret-fixture-only' not in response.text


def test_invalid_secret_input_is_not_echoed_by_validation(isolated_data):
    with TestClient(app.app) as client:
        response = client.post('/api/settings/ai', json={'api_key': ['secret-fixture-only']})
    assert response.status_code == 422
    assert 'secret-fixture-only' not in response.text
