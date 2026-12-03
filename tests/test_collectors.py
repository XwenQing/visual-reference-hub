from dataclasses import asdict
import json
from types import SimpleNamespace

import httpx
import pytest

import collectors
from collectors import Candidate, SourceError, dedupe_candidates, normalize_url, parse_artstation_project, parse_huaban, search_source, source_url_type


def test_urls_keep_signed_download_query_and_reject_unsafe_urls():
    assert normalize_url(" //GD-HBIMG-EDGE.huaban.com/image?auth_key=abc#preview ") == "https://gd-hbimg-edge.huaban.com/image?auth_key=abc"
    assert normalize_url("https://example.com:443/a") == "https://example.com/a"
    assert normalize_url("data:image/png;base64,aaa") == ""
    assert normalize_url("https://user:secret@example.com/image") == ""
    assert normalize_url("https://example.com:bad/image") == ""


def test_dedupe_pinterest_resized_images_preserves_first_provenance():
    items = [
        Candidate("pinterest", "Original", "https://i.pinimg.com/originals/ab/12/image.jpg", "https://www.pinterest.com/pin/123/"),
        Candidate("pinterest", "Small", "https://i.pinimg.com/736x/ab/12/image.jpg", "https://www.pinterest.com/pin/456/"),
        Candidate("huaban", "Signed 1", "https://gd-hbimg-edge.huaban.com/key?auth_key=one", "https://huaban.com/pins/1/"),
        Candidate("huaban", "Signed 2", "https://gd-hbimg-edge.huaban.com/key?auth_key=two", "https://huaban.com/pins/2/"),
    ]
    result = dedupe_candidates(items, 10)
    assert len(result) == 2
    assert result[0].source_url.endswith("/123/")
    assert result[1].image_url.endswith("auth_key=one")
    assert dedupe_candidates(items, 0) == []


def test_huaban_reads_nested_pin_metadata_without_avatar_or_video():
    payload = {"data": {"pins": [
        {"pin_id": 12, "raw_text": "礼盒排版", "file": {"url": "https://cdn.huaban.com/gift?auth_key=public", "type": "image/jpeg", "width": 1440, "height": 2000}, "user": {"username": "Designer", "avatar": {"url": "https://cdn.huaban.com/avatar"}}},
        {"pin_id": 13, "file": {"url": "https://cdn.huaban.com/video", "type": "video/mp4"}},
        {"pin_id": 14, "file": {"key": "missing-current-url", "type": "image/png"}},
    ]}}
    result = parse_huaban(payload)
    assert len(result) == 1
    assert asdict(result[0]) == {"source": "huaban", "title": "礼盒排版", "image_url": "https://cdn.huaban.com/gift?auth_key=public", "source_url": "https://huaban.com/pins/12/", "author": "Designer", "width": 1440, "height": 2000}


def test_artstation_uses_asset_images_and_marks_fallback_cover():
    project = {"hash_id": "ab12", "title": "City", "smaller_square_cover_url": "https://cdn.artstation.com/small.jpg", "user": {"full_name": "Artist"}}
    detail = {"assets": [
        {"has_image": True, "has_embedded_player": False, "image_url": "https://cdn.artstation.com/full.jpg", "width": 3000, "height": 2000},
        {"has_image": True, "has_embedded_player": True, "image_url": "https://cdn.artstation.com/video-preview.jpg"},
    ]}
    full = parse_artstation_project(project, detail)
    assert len(full) == 1 and full[0].width == 3000
    assert full[0].source_url == "https://www.artstation.com/artwork/ab12"
    fallback = parse_artstation_project(project)
    assert fallback[0].title == "City（作品封面）"
    assert fallback[0].width == 0  # Never invent dimensions for a blocked project.


def test_huaban_requests_text_and_trims_server_over_return(monkeypatch):
    calls = []
    pins = [{"pin_id": i, "file": {"url": f"https://cdn.huaban.com/{i}", "type": "image/jpeg"}} for i in range(10)]

    def response(request):
        calls.append(request)
        return httpx.Response(200, json={"pins": pins})

    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("huaban", ["海报"], 2)
    assert len(result) == 2
    assert calls[0].url.params["text"] == "海报"
    assert calls[0].url.params["limit"] == "2"
    assert "q" not in calls[0].url.params


def test_artstation_only_attempts_one_blocked_detail_and_returns_covers(monkeypatch):
    calls = []

    def response(request):
        calls.append(request)
        if request.url.path.endswith("search/projects.json"):
            assert request.url.params["per_page"] == "3"
            return httpx.Response(200, json={"data": [
                {"hash_id": str(i), "title": f"Scene {i}", "smaller_square_cover_url": f"https://cdn.artstation.com/{i}.jpg"} for i in range(3)
            ]})
        return httpx.Response(403, text="login needed")

    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("artstation", ["environment"], 2)
    assert len(result) == 2
    assert len(calls) == 2  # Search plus a single blocked detail request.
    assert all("作品封面" in item.title for item in result)


@pytest.mark.parametrize("status, expected", [(403, "拒绝"), (429, "频率"), (503, "503")])
def test_source_errors_are_actionable_and_do_not_dump_response(monkeypatch, status, expected):
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(status, text="sensitive-response-body"))
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=transport, **kwargs))
    with pytest.raises(SourceError) as error:
        search_source("huaban", ["海报"], 2)
    assert expected in str(error.value)
    assert "sensitive-response-body" not in str(error.value)


def test_pinterest_subprocess_bounds_hanging_bootstrap_and_preserves_metadata(monkeypatch):
    captured = {}
    item = Candidate("pinterest", "Gift", "https://i.pinimg.com/originals/gift.jpg", "https://www.pinterest.com/pin/1/", width=1000, height=1500)

    def run(argv, **kwargs):
        captured.update(argv=argv, **kwargs)
        return SimpleNamespace(stdout=json.dumps({"items": [asdict(item)]}), returncode=0)

    monkeypatch.setattr(collectors.subprocess, "run", run)
    result = search_source("pinterest", ["gift packaging", "gift packaging"], 3)
    assert result == [item]
    assert captured["argv"][-1] == "--pinterest-worker"
    assert 1 <= captured["timeout"] <= 60
    assert json.loads(captured["input"])["queries"] == ["gift packaging"]


def test_pinterest_netscape_cookie_file_filters_unrelated_domains(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n.pinterest.com\tTRUE\t/\tTRUE\t0\t_auth\tprivate-value\n.example.com\tTRUE\t/\tTRUE\t0\tother\tignore\n")
    result = collectors._read_pinterest_cookies(str(path))
    assert len(result) == 1 and result[0]["domain"] == ".pinterest.com"
    with pytest.raises(SourceError):
        search_source("pinterest", ["gift"], 3, {"pinterest_cookies": str(tmp_path / "missing.txt")})


def test_behance_requires_project_links_before_network():
    with pytest.raises(SourceError, match="作品链接"):
        search_source("behance", ["gift"], 3, {"source_urls": ["https://www.behance.net/search/projects?search=gift"]})


def test_behance_import_retains_provided_project_url_and_ignores_video(monkeypatch):
    captured = {}
    url = "https://www.behance.net/gallery/123456/Gift"

    def run(argv, **kwargs):
        captured.update(argv=argv)
        return SimpleNamespace(stdout=json.dumps([
            [2, "", {"title": "Gift"}],
            [3, "https://cdn.behance.net/image.jpg", {"title": "Gift", "extension": "jpg", "user": "Artist", "module": {"width": 600, "height": 300, "imageSizes": {"allAvailable": [{"url": "https://cdn.behance.net/image.jpg", "width": 2000, "height": 1000}]}}}],
            [3, "https://cdn.behance.net/movie.mp4", {"extension": "mp4"}],
        ]), returncode=0)

    monkeypatch.setattr(collectors.subprocess, "run", run)
    result = search_source("behance", [], 3, {"source_urls": {"behance": [url]}})
    assert len(result) == 1 and result[0].source_url == url
    assert result[0].author == "Artist" and result[0].width == 2000
    assert "--config-ignore" in captured["argv"] and "--no-input" in captured["argv"]


def test_behance_does_not_confuse_module_layout_size_with_image_pixels():
    assert collectors._behance_dimensions({"width": 600, "height": 400}, "https://cdn.behance.net/full.jpg") == (0, 0)


def test_empty_query_and_unknown_source_fail_clearly():
    with pytest.raises(SourceError, match="搜索词"):
        search_source("huaban", ["  "], 3)
    with pytest.raises(SourceError, match="暂未接入"):
        search_source("dribbble", ["design"], 3)
    assert search_source("huaban", ["design"], 0) == []


@pytest.mark.parametrize("url", [
    "https://www.xiaohongshu.com/explore/65abcdef0123456789abcdef?xsec_token=sample",
    "https://www.xiaohongshu.com/discovery/item/65abcdef0123456789abcdef?xsec_token=sample",
    "https://xhslink.com/a/Sample123",
    "https://www.douyin.com/note/123456789",
    "https://www.douyin.com/video/123456789",
    "https://v.douyin.com/Sample123/",
])
def test_social_links_are_classified_without_network(url):
    assert source_url_type(url) in {"xiaohongshu", "douyin"}


@pytest.mark.parametrize("url", [
    "https://x.com/BarackObama/status/896523232098078720?s=20#photo",
    "http://www.twitter.com/Designer/status/123456789",
    "https://twitter.com/i/web/status/123456789",
    "https://www.x.com/_user_123/status/1/",
])
def test_x_public_status_links_are_classified_without_network(url):
    assert source_url_type(url) == "x"


@pytest.mark.parametrize("url", [
    "https://x.com/Designer/photo/123456789",
    "https://x.com/Designer/status/abc",
    "https://x.com/Designer/status/1/extra",
    "https://x.com/Designer:evil/status/123",
    "https://x.com.evil.example/Designer/status/1",
    "https://x.com./Designer/status/1",
    "https://user:password@x.com/Designer/status/1",
    "https://x.com:444/Designer/status/1",
    "https://x.com/too-long-username-123/status/1",
    "https://x.com/Designer/status/1%2F2",
    "https://x.com/Designer/status/1/../../other",
])
def test_x_public_link_classifier_rejects_non_status_or_unsafe_urls(url):
    assert source_url_type(url) == ""


def test_x_public_link_classifier_accepts_query_and_fragment_but_source_is_canonical():
    assert source_url_type("https://x.com/Designer/status/1?redirect=https://evil.example#photo") == "x"


def test_x_import_does_not_upgrade_protocol_relative_source_to_https(monkeypatch):
    with pytest.raises(SourceError, match="公开帖子链接"):
        search_source("x", [], 2, {"source_urls": ["//x.com/Designer/status/123"]})


def test_x_public_link_import_maps_photos_author_dimensions_and_canonical_source(monkeypatch):
    calls = []
    payload = {"tweet": {
        "text": "公开帖子文字，作为来源标题",
        "url": "https://x.com/BarackObama/status/896523232098078720",
        "author": {"name": "Barack Obama", "screen_name": "BarackObama", "avatar_url": "https://pbs.twimg.com/avatar.jpg"},
        "media": {
            "photos": [{"url": "https://pbs.twimg.com/media/PHOTO.jpg?name=orig", "width": 1200, "height": 800}],
            "videos": [{"url": "https://video.example/movie.mp4", "width": 1920, "height": 1080}],
        },
        "quoted_tweet": {"media": {"photos": [{"url": "https://pbs.twimg.com/media/QUOTED.jpg"}]}},
    }}

    def response(request):
        calls.append(request)
        return httpx.Response(200, json=payload)

    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", [], 3, {"source_urls": ["https://twitter.com/BarackObama/status/896523232098078720?s=20#x"]})
    assert len(result) == 1
    assert result[0] == Candidate("x", "公开帖子文字，作为来源标题", "https://pbs.twimg.com/media/PHOTO.jpg?name=orig", "https://x.com/BarackObama/status/896523232098078720", "Barack Obama", 1200, 800)
    assert calls[0].url == "https://api.fxtwitter.com/BarackObama/status/896523232098078720"
    assert calls[0].method == "GET" and calls[0].headers["user-agent"] == "ReferenceHub/0.2"
    assert "authorization" not in calls[0].headers


def test_x_public_link_import_uses_api_author_for_i_web_source_and_skips_nonphotos(monkeypatch):
    payload = {"tweet": {"text": "X 帖子", "author": {"name": "Artist", "screen_name": "Artist_01"}, "media": {
        "photos": [{"url": "https://pbs.twimg.com/media/PHOTO.jpg", "width": 100, "height": 80}, {"url": "https://pbs.twimg.com/media/BAD.mp4", "type": "video"}],
    }}}
    requested = []
    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: requested.append(request) or httpx.Response(200, json=payload)), **kwargs))
    result = search_source("x", ["ignored query"], 3, {"source_urls": ["https://x.com/i/web/status/123456789"]})
    assert len(result) == 1 and result[0].source_url == "https://x.com/Artist_01/status/123456789"
    assert requested[0].url == "https://api.fxtwitter.com/i/web/status/123456789"


@pytest.mark.parametrize("status, message", [(401, "拒绝"), (403, "拒绝"), (404, "不存在"), (429, "频率"), (500, "失败"), (302, "跳转")])
def test_x_public_link_http_errors_are_actionable_and_do_not_echo_body(monkeypatch, status, message):
    secret_body = "private X response body"
    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(status, text=secret_body, headers={"Location": "https://evil.example"})), **kwargs))
    with pytest.raises(SourceError) as error:
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/123"]})
    assert message in str(error.value) and secret_body not in str(error.value) and "evil.example" not in str(error.value)


def test_x_public_link_business_error_json_is_not_treated_as_photo(monkeypatch):
    real_client = httpx.Client
    payload = {"code": 404, "message": "private provider body"}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)), **kwargs))
    with pytest.raises(SourceError, match="不存在") as error:
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/123"]})
    assert "private provider body" not in str(error.value)


def test_x_public_link_rejects_video_only_and_quoted_only_posts(monkeypatch):
    real_client = httpx.Client
    payload = {"tweet": {"text": "视频", "author": {"screen_name": "Designer"}, "media": {"videos": [{"url": "https://video.example/a.mp4"}], "quoted_tweet": {"media": {"photos": [{"url": "https://pbs.twimg.com/quoted.jpg"}]}}}}}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)), **kwargs))
    with pytest.raises(SourceError, match="没有可用的原始图片"):
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/123"]})


def test_x_public_link_rejects_repost_media_even_when_top_level_has_photos(monkeypatch):
    real_client = httpx.Client
    payload = {"tweet": {"url": "https://x.com/Designer/status/123", "is_retweet": True, "author": {"screen_name": "Designer"}, "media": {"photos": [{"url": "https://pbs.twimg.com/repost.jpg"}]}}}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)), **kwargs))
    with pytest.raises(SourceError, match="没有可用的原始图片"):
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/123"]})


def test_x_public_link_bound_requests_limit_sources_timeout_and_no_retry(monkeypatch):
    calls = []
    payload = {"tweet": {"text": "X", "author": {"screen_name": "Designer"}, "media": {"photos": [{"url": "https://pbs.twimg.com/photo.jpg", "width": 1, "height": 1}]}}}
    real_client = httpx.Client
    def response(request):
        calls.append(request)
        return httpx.Response(200, json=payload)
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    urls = [f"https://x.com/Designer/status/{index}" for index in range(10)]
    result = search_source("x", [], 2, {"source_urls": urls, "timeout": 3, "source_timeout": 12})
    assert len(result) == 1 and len(calls) == 10


def test_x_public_link_timeout_is_not_retried(monkeypatch):
    calls = []
    real_client = httpx.Client
    def response(request):
        calls.append(request)
        raise httpx.ReadTimeout("private timeout", request=request)
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    with pytest.raises(SourceError, match="超时") as error:
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/123"]})
    assert len(calls) == 1 and "private timeout" not in str(error.value)


def test_x_photos_filter_invalid_and_duplicate_items_before_limit():
    payload = {"tweet": {"author": {"screen_name": "Designer"}, "media": {"photos": [
        None,
        {"url": "https://pbs.twimg.com/movie.mp4", "type": "video"},
        {"url": "https://pbs.twimg.com/bad.jpg", "type": {"unexpected": "object"}},
        {"url": "https://private:secret@pbs.twimg.com/private.jpg"},
        {"url": "https://pbs.twimg.com/first.jpg", "width": 1200, "height": 800},
        {"url": "https://pbs.twimg.com/first.jpg?utm_source=duplicate"},
        {"url": "https://pbs.twimg.com/second.jpg", "width": 1000, "height": 900},
        {"url": "https://pbs.twimg.com/third.jpg"},
    ]}}}
    result = collectors._x_tweet_candidates(payload, "https://x.com/Designer/status/1", "1", 2)
    assert [item.image_url for item in result] == ["https://pbs.twimg.com/first.jpg", "https://pbs.twimg.com/second.jpg"]
    assert [(item.width, item.height) for item in result] == [(1200, 800), (1000, 900)]


def test_x_multiple_posts_keep_later_unique_photo_after_repeated_images(monkeypatch):
    calls = []
    real_client = httpx.Client

    def response(request):
        calls.append(request)
        urls = ["first", "second"] if request.url.path.endswith("/1") else ["first", "third"]
        return httpx.Response(200, json={"tweet": {"author": {"screen_name": "Designer"}, "media": {
            "photos": [{"url": f"https://pbs.twimg.com/{name}.jpg"} for name in urls],
        }}})

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", [], 3, {"source_urls": ["https://x.com/Designer/status/1", "https://x.com/Designer/status/2"]})
    assert [item.image_url for item in result] == [f"https://pbs.twimg.com/{name}.jpg" for name in ("first", "second", "third")]
    assert result[2].source_url == "https://x.com/Designer/status/2"
    assert len(calls) == 2


@pytest.mark.parametrize("failed_position", [0, 1])
def test_x_one_failed_post_preserves_other_success_and_safe_warning(monkeypatch, failed_position):
    calls = []
    warnings = []
    real_client = httpx.Client
    urls = ["https://x.com/Designer/status/1?private=secret-token", "https://x.com/Designer/status/2"]

    def response(request):
        calls.append(request)
        if request.url.path.endswith(f"/{failed_position + 1}"):
            return httpx.Response(404, text="private provider response secret-token")
        return httpx.Response(200, json={"tweet": {"author": {"screen_name": "Designer"}, "media": {
            "photos": [{"url": "https://pbs.twimg.com/success.jpg"}],
        }}})

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", [], 3, {"source_urls": urls, "warnings": warnings})
    assert len(result) == 1 and result[0].source_url.endswith(f"/status/{2 - failed_position}")
    assert len(calls) == 2 and len(warnings) == 1
    assert "不存在" in warnings[0]
    assert "secret-token" not in warnings[0] and "private provider" not in warnings[0]


def test_x_all_failed_posts_report_specific_reason_after_trying_each_link(monkeypatch):
    calls = []
    warnings = []
    real_client = httpx.Client

    def response(request):
        calls.append(request)
        return httpx.Response(404 if request.url.path.endswith("/1") else 429, text="private body")

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    with pytest.raises(SourceError, match="不存在"):
        search_source("x", [], 2, {"source_urls": ["https://x.com/Designer/status/1", "https://x.com/Designer/status/2"], "warnings": warnings})
    assert len(calls) == 2 and len(warnings) == 2
    assert "频率" in warnings[1] and all("private body" not in warning for warning in warnings)


def test_x_more_than_ten_links_are_bounded_with_explicit_warning(monkeypatch):
    calls = []
    warnings = []
    real_client = httpx.Client
    payload = {"tweet": {"media": {"photos": [{"url": "https://pbs.twimg.com/same.jpg"}]}}}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, json=payload)), **kwargs))
    result = search_source("x", [], 2, {"source_urls": [f"https://x.com/Designer/status/{index}" for index in range(14)], "warnings": warnings})
    assert len(result) == 1 and len(calls) == 10
    assert len(warnings) == 1 and "10" in warnings[0] and "多出的链接未读取" in warnings[0]


def test_x_mixed_photo_and_video_only_links_keep_photo_and_report_skipped_post(monkeypatch):
    warnings = []
    real_client = httpx.Client

    def response(request):
        media = {"photos": [{"url": "https://pbs.twimg.com/original.jpg"}]} if request.url.path.endswith("/1") else {"videos": [{"url": "https://video.example/private-token.mp4"}]}
        return httpx.Response(200, json={"tweet": {"media": media}})

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", [], 3, {"source_urls": ["https://x.com/Designer/status/1", "https://x.com/Designer/status/2"], "warnings": warnings})
    assert len(result) == 1 and result[0].image_url.endswith("/original.jpg")
    assert len(warnings) == 1 and "第 2 个" in warnings[0] and "没有可用的原始图片" in warnings[0]
    assert "private-token" not in warnings[0]


def test_x_slow_stream_obeys_total_source_deadline_and_preserves_earlier_photo(monkeypatch):
    clock = {"now": 0.0}
    calls = []
    warnings = []
    closed = []
    real_client = httpx.Client
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock["now"])

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            clock["now"] = 5.0
            yield b'{"tweet":'
            clock["now"] = 11.0
            yield b'{"media":{"photos":[]}}}'

        def close(self):
            closed.append(True)

    def response(request):
        calls.append(request)
        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"tweet": {"media": {"photos": [{"url": "https://pbs.twimg.com/first.jpg"}]}}})
        return httpx.Response(200, stream=SlowStream())

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", [], 3, {"source_urls": [f"https://x.com/Designer/status/{index}" for index in (1, 2, 3)], "source_timeout": 10, "warnings": warnings})
    assert len(result) == 1 and result[0].source_url.endswith("/status/1")
    assert len(calls) == 2 and closed == [True]
    assert any("时间上限" in warning for warning in warnings)
    assert any("剩余帖子未读取" in warning for warning in warnings)


def test_x_expired_deadline_reports_time_limit_before_network_request(monkeypatch):
    calls = []
    warnings = []
    real_client = httpx.Client
    monkeypatch.setattr(collectors.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: calls.append(request)), **kwargs))
    with pytest.raises(SourceError, match="时间上限"):
        collectors._search_x([], 2, {"source_urls": ["https://x.com/Designer/status/1"], "timeout": 3, "deadline": 10, "warnings": warnings})
    assert calls == [] and len(warnings) == 1 and "剩余帖子未读取" in warnings[0]


def x_search_post(status_id="1", image_name="reference"):
    return {"id": status_id, "url": f"https://twitter.com/Designer/status/{status_id}?s=20", "text": "真实搜索帖子",
            "author": {"name": "原作者", "screen_name": "Designer", "avatar_url": "https://pbs.twimg.com/avatar.jpg"},
            "media": {"photos": [{"type": "photo", "url": f"https://pbs.twimg.com/{image_name}.jpg?name=orig", "width": 1200, "height": 800}]}}


@pytest.mark.parametrize("query", ["弗洛洛", "弗洛洛 filter:images"])
def test_x_keyword_search_requests_media_without_credentials_and_keeps_post_source(monkeypatch, query):
    calls = []
    real_client = httpx.Client
    payload = {"code": 200, "results": [x_search_post()]}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, json=payload)), **kwargs))
    result = search_source("x", [query], 3)
    assert len(calls) == 1 and calls[0].method == "GET"
    request = calls[0]
    assert request.url.host == "api.fxtwitter.com" and request.url.path == "/2/search"
    assert request.url.params["q"] == "弗洛洛 filter:images"
    assert request.url.params["feed"] == "media" and request.url.params["count"] == "10"
    assert "authorization" not in request.headers and "cookie" not in request.headers
    assert result == [Candidate("x", "真实搜索帖子", "https://pbs.twimg.com/reference.jpg?name=orig", "https://x.com/Designer/status/1", "原作者", 1200, 800)]


def test_x_keyword_search_tries_empty_results_up_to_three_terms_without_reusing_cookies(monkeypatch):
    calls = []
    real_client = httpx.Client

    def response(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json={"code": 404, "message": "private provider body"}, headers={"Set-Cookie": "session=provider-secret; Path=/"})
        return httpx.Response(200, json={"code": 200, "results": [] if len(calls) == 2 else [x_search_post()]})

    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", ["first", "second", "third", "fourth"], 2)
    assert len(result) == 1 and len(calls) == 3
    assert [request.url.params["q"] for request in calls] == [word + " filter:images" for word in ("first", "second", "third")]
    assert all("cookie" not in request.headers and "authorization" not in request.headers for request in calls)


def test_x_keyword_search_filters_mismatched_sources_reposts_and_nonphotos_before_limit(monkeypatch):
    mismatched = x_search_post("1")
    mismatched["url"] = "https://x.com/Designer/status/2"
    unsafe = x_search_post("3")
    unsafe["url"] = "https://user:secret@x.com/Designer/status/3"
    no_id = x_search_post("4")
    no_id.pop("id")
    repost = x_search_post("5")
    repost["reposted_by"] = {"screen_name": "Reposter"}
    quoted = x_search_post("6")
    quoted["quoted_tweet"] = {"media": quoted.pop("media")}
    valid = x_search_post("7", "first")
    valid["media"]["photos"] = [
        {"type": "video", "url": "https://pbs.twimg.com/video.mp4"},
        {"type": "image", "url": "https://pbs.twimg.com/not-photo.jpg"},
        {"type": {"invalid": "object"}, "url": "https://pbs.twimg.com/bad.jpg"},
        valid["media"]["photos"][0], valid["media"]["photos"][0],
        {"type": "photo", "url": "https://pbs.twimg.com/second.jpg", "width": 900, "height": 1200},
    ]
    real_client = httpx.Client
    payload = {"code": 200, "results": [None, mismatched, unsafe, no_id, repost, quoted, valid]}
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)), **kwargs))
    result = search_source("x", ["design"], 2)
    assert [item.image_url for item in result] == ["https://pbs.twimg.com/first.jpg?name=orig", "https://pbs.twimg.com/second.jpg"]
    assert all(item.source_url == "https://x.com/Designer/status/7" for item in result)


@pytest.mark.parametrize("status, code, message", [(403, None, "拒绝"), (429, None, "频率"), (200, 403, "拒绝"), (200, 429, "频率")])
def test_x_keyword_search_denied_or_rate_limited_stops_without_retry_or_error_body(monkeypatch, status, code, message):
    calls = []
    warnings = []
    real_client = httpx.Client
    def response(request):
        calls.append(request)
        if code is not None:
            return httpx.Response(status, json={"code": code, "message": "private provider secret"})
        return httpx.Response(status, text="private provider secret")
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    with pytest.raises(SourceError, match=message) as error:
        search_source("x", ["first", "second", "third"], 3, {"warnings": warnings})
    assert len(calls) == 1 and len(warnings) == 1
    assert "private provider secret" not in str(error.value) and "密钥" not in str(error.value)
    assert "private provider secret" not in warnings[0]


@pytest.mark.parametrize("status", [429, 500])
def test_x_keyword_search_keeps_prior_success_and_warning_when_next_term_fails(monkeypatch, status):
    calls = []
    warnings = []
    real_client = httpx.Client
    def response(request):
        calls.append(request)
        return httpx.Response(200, json={"code": 200, "results": [x_search_post()]}) if len(calls) == 1 else httpx.Response(status, text="private provider secret")
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", ["first", "second", "third"], 3, {"warnings": warnings})
    assert len(result) == 1 and result[0].source_url == "https://x.com/Designer/status/1"
    assert len(calls) == 2 and len(warnings) == 1 and "第 2 次" in warnings[0]
    assert "private provider secret" not in warnings[0]


@pytest.mark.parametrize("payload", [{"code": 404, "message": "invalid API key private provider secret"}, {"code": 200, "results": []}])
def test_x_keyword_search_empty_results_report_no_match_or_unavailable_without_key_claim(monkeypatch, payload):
    calls = []
    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, json=payload)), **kwargs))
    with pytest.raises(SourceError, match="没有匹配.*暂不可用") as error:
        search_source("x", ["first", "second", "third", "fourth"], 3)
    assert len(calls) == 3
    assert "API key" not in str(error.value) and "密钥" not in str(error.value) and "private provider" not in str(error.value)


def test_x_keyword_search_slow_stream_obeys_source_deadline_without_losing_prior_results(monkeypatch):
    clock = {"now": 0.0}
    calls = []
    warnings = []
    closed = []
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock["now"])
    real_client = httpx.Client

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            clock["now"] = 5.0
            yield b'{"results":'
            clock["now"] = 11.0
            yield b'"private provider response"}'
        def close(self):
            closed.append(True)

    def response(request):
        calls.append(request)
        return httpx.Response(200, json={"code": 200, "results": [x_search_post()]}) if len(calls) == 1 else httpx.Response(200, stream=SlowStream())
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(response), **kwargs))
    result = search_source("x", ["first", "second", "third"], 3, {"source_timeout": 10, "warnings": warnings})
    assert len(result) == 1 and len(calls) == 2 and closed == [True]
    assert len(warnings) == 1 and "时间上限" in warnings[0] and "private provider" not in warnings[0]


@pytest.mark.parametrize("body, message", [(b"x" * (4 * 1024 * 1024 + 1), "过大"), (b"private invalid JSON", "无法解析"), (b'{"results":"private secret"}', "有效搜索结果")])
def test_x_keyword_search_rejects_oversized_or_malformed_response_without_retry(monkeypatch, body, message):
    calls = []
    real_client = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200, content=body)), **kwargs))
    with pytest.raises(SourceError, match=message) as error:
        search_source("x", ["first", "second"], 3)
    assert len(calls) == 1 and "private" not in str(error.value)


@pytest.mark.parametrize("post", [{"id": "2", "url": "https://x.com/Designer/status/1"}, {"id": "1", "url": "https://x.com/Designer/status/2"}])
def test_x_post_id_and_url_mismatch_never_attributes_media_to_requested_link(post):
    post = {**post, "media": {"photos": [{"url": "https://pbs.twimg.com/wrong-source.jpg"}]}}
    assert collectors._x_tweet_candidates({"tweet": post}, "https://x.com/Designer/status/1", "1", 2) == []


@pytest.mark.parametrize("source, expected", [
    ("artstation", ["Mooncake Packaging", "Young Chinese style", "Cinematic Gift Box", "国风 3D Art", "礼盒 Packaging", "中秋礼盒"]),
    ("huaban", ["中秋礼盒", "年轻化国风", "包装排版", "节庆设计", "品牌活动", "国风 3D Art"]),
    ("pinterest", ["中秋礼盒", "年轻化国风", "包装排版", "节庆设计", "品牌活动", "Mooncake Packaging"]),
])
def test_source_language_priority_happens_before_six_query_cutoff(monkeypatch, source, expected):
    captured = {}
    queries = ["中秋礼盒", "年轻化国风", "包装排版", "节庆设计", "品牌活动", "Mooncake Packaging", "Young Chinese style", "Cinematic Gift Box", "国风 3D Art", "礼盒 Packaging"]

    def collector(actual_queries, limit, settings):
        captured["queries"] = actual_queries
        return [Candidate(source, "Reference", "https://example.com/image.jpg", "https://example.com/project")]

    monkeypatch.setattr(collectors, "_search_" + source, collector)
    search_source(source, queries, 1)
    assert captured["queries"] == expected
    assert all(query in queries for query in captured["queries"])


def test_huaban_prioritizes_later_chinese_queries_before_truncation(monkeypatch):
    captured = {}
    english = [f"English Term {i}" for i in range(7)]
    chinese = ["中秋包装", "礼盒海报", "年轻国风"]

    def collector(queries, limit, settings):
        captured["queries"] = queries
        return [Candidate("huaban", "Reference", "https://example.com/image.jpg", "https://example.com/project")]

    monkeypatch.setattr(collectors, "_search_huaban", collector)
    search_source("huaban", english + chinese, 1)
    assert captured["queries"] == chinese + english[:3]


def test_huaban_browser_preserves_result_query_and_config(monkeypatch, tmp_path):
    import huaban_browser

    captured = {"queries": []}

    class Bridge:
        def __init__(self, **kwargs):
            captured["config"] = kwargs

        def search_with_queries(self, queries, **kwargs):
            captured["queries"].append(queries)
            captured["search"] = kwargs
            # The first term has no usable response. This result belongs only
            # to the later term, even when its pin has no text or board title.
            if queries == ["首个词"]:
                return []
            return [("第二个词", {"pins": [{"pin_id": 2, "file": {"url": "https://gd-hbimg-edge.huabanimg.com/b.jpg"}}]})]

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    monkeypatch.setenv("HUABAN_BROWSER_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(collectors.httpx, "Client", lambda **_: pytest.fail("must use browser rather than HTTP"))
    result = search_source("huaban", ["首个词", "第二个词"], 3)
    assert len(result) == 1
    assert result[0].title == "第二个词"
    assert captured["config"] == {"port": 9335, "config_dir": str(tmp_path)}
    assert captured["queries"] == [["首个词"], ["第二个词"]]
    assert captured["search"]["limit"] == 3
    assert captured["search"]["deadline"] > 0


def test_huaban_browser_explicit_config_precedes_environment_and_does_not_fallback(monkeypatch, tmp_path):
    import huaban_browser

    captured = {}

    class Bridge:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def search_with_queries(self, *args, **kwargs):
            raise huaban_browser.HuabanBrowserError("Chrome unavailable")

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    monkeypatch.setenv("HUABAN_BROWSER_CONFIG_DIR", "environment-config")
    monkeypatch.setattr(collectors.httpx, "Client", lambda **_: pytest.fail("browser failure must not fallback to HTTP"))
    with pytest.raises(SourceError, match="专用浏览器搜索失败"):
        search_source("huaban", ["海报"], 3, {"huaban_browser_port": 9336, "huaban_browser_config_dir": str(tmp_path)})
    assert captured == {"port": 9336, "config_dir": str(tmp_path)}


def huaban_pin_payload(*ids):
    return {"pins": [{"pin_id": pin_id, "file": {"url": f"https://gd-hbimg-edge.huabanimg.com/{pin_id}.jpg"}} for pin_id in ids]}


def install_huaban_search_bridge(monkeypatch, search):
    import huaban_browser

    class Bridge:
        def __init__(self, **kwargs):
            pass

        def search_with_queries(self, queries, **kwargs):
            return search(queries, **kwargs)

    monkeypatch.setattr(huaban_browser, "HuabanBrowserBridge", Bridge)
    monkeypatch.setenv("HUABAN_BROWSER_CDP_PORT", "9335")
    monkeypatch.setattr(collectors.httpx, "Client", lambda **_: pytest.fail("browser search must not fall back to HTTP"))


def test_huaban_browser_stops_when_first_keyword_fills_candidate_limit(monkeypatch):
    calls = []

    def search(queries, **kwargs):
        calls.append(queries)
        return [(queries[0], huaban_pin_payload(1, 2, 3))]

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "后面的慢关键词"], 2)
    assert [item.source_url for item in result] == ["https://huaban.com/pins/1/", "https://huaban.com/pins/2/"]
    assert calls == [["首个词"]]


def test_huaban_browser_combines_distinct_candidates_before_stopping_later_keywords(monkeypatch):
    calls = []

    def search(queries, **kwargs):
        calls.append(queries)
        return [(queries[0], huaban_pin_payload(1) if len(calls) == 1 else huaban_pin_payload(1, 2))]

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "第二个词", "不必搜索的词"], 2)
    assert len(result) == 2
    assert result[0].title == "首个词" and result[1].title == "第二个词"
    assert calls == [["首个词"], ["第二个词"]]


def test_huaban_browser_preserves_earlier_candidates_and_specific_warning_when_later_keyword_fails(monkeypatch):
    import huaban_browser

    calls = []
    warnings = []

    def search(queries, **kwargs):
        calls.append(queries)
        if len(calls) == 1:
            return [(queries[0], huaban_pin_payload(1))]
        raise huaban_browser.HuabanBrowserError("private response", code="verification_required")

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "第二个词", "第三个词"], 3, {"warnings": warnings})
    assert len(result) == 1 and result[0].source_url == "https://huaban.com/pins/1/"
    assert calls == [["首个词"], ["第二个词"]]
    assert len(warnings) == 1 and "第 2 个关键词" in warnings[0] and "验证" in warnings[0]
    assert "private response" not in warnings[0]


@pytest.mark.parametrize("code", ["timeout", "network_error"])
def test_huaban_browser_retries_transient_failure_once_and_can_recover(monkeypatch, code):
    import huaban_browser

    calls = []
    warnings = []

    def search(queries, **kwargs):
        calls.append(queries)
        if len(calls) == 1:
            raise huaban_browser.HuabanBrowserError("private response", code=code)
        return [(queries[0], huaban_pin_payload(1))]

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "第二个词"], 1, {"warnings": warnings})
    assert len(result) == 1 and calls == [["首个词"], ["首个词"]]
    assert warnings == []


def test_huaban_browser_repeated_timeout_stops_source_after_one_retry(monkeypatch):
    import huaban_browser

    calls = []
    warnings = []

    def search(queries, **kwargs):
        calls.append(queries)
        raise huaban_browser.HuabanBrowserError("private response", code="timeout")

    install_huaban_search_bridge(monkeypatch, search)
    with pytest.raises(SourceError, match="超时") as error:
        search_source("huaban", ["首个词", "第二个词", "第三个词"], 3, {"warnings": warnings})
    assert calls == [["首个词"], ["首个词"]]
    assert len(warnings) == 1 and "重试" in warnings[0]
    assert "private response" not in str(error.value)


def test_huaban_browser_one_retry_budget_is_shared_across_keywords(monkeypatch):
    import huaban_browser

    calls = []
    warnings = []

    def search(queries, **kwargs):
        calls.append(queries)
        if len(calls) == 2:
            return [(queries[0], huaban_pin_payload(1))]
        raise huaban_browser.HuabanBrowserError("private response", code="network_error")

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "第二个词", "第三个词"], 3, {"warnings": warnings})
    assert len(result) == 1
    assert calls == [["首个词"], ["首个词"], ["第二个词"]]
    assert len(warnings) == 1 and "第 2 个关键词" in warnings[0] and "已使用 1 次重试" in warnings[0]


@pytest.mark.parametrize("code,http_status", [
    ("browser_disconnected", None), ("login_required", None), ("verification_required", None),
    ("rate_limited", 429), ("cdn_blocked", 567), ("invalid_response", 503),
    ("network_error", 503), ("timeout", 408),
])
def test_huaban_browser_fatal_or_http_errors_are_never_retried(monkeypatch, code, http_status):
    import huaban_browser

    calls = []
    warnings = []

    def search(queries, **kwargs):
        calls.append(queries)
        raise huaban_browser.HuabanBrowserError("private response", code=code, http_status=http_status)

    install_huaban_search_bridge(monkeypatch, search)
    with pytest.raises(SourceError) as error:
        search_source("huaban", ["首个词", "第二个词"], 3, {"warnings": warnings})
    assert calls == [["首个词"]]
    assert len(warnings) == 1
    assert "private response" not in str(error.value) and "private response" not in warnings[0]


def test_huaban_browser_caps_each_attempt_without_extending_shared_source_budget(monkeypatch):
    import huaban_browser

    clock = {"now": 100.0}
    calls = []
    warnings = []
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock["now"])

    def search(queries, **kwargs):
        calls.append((queries, kwargs["deadline"]))
        if len(calls) == 1:
            clock["now"] = 120.0
            raise huaban_browser.HuabanBrowserError("private response", code="timeout")
        if len(calls) == 2:
            clock["now"] = 139.0
            return [(queries[0], huaban_pin_payload(1))]
        clock["now"] = 145.0
        raise huaban_browser.HuabanBrowserError("private response", code="timeout")

    install_huaban_search_bridge(monkeypatch, search)
    result = search_source("huaban", ["首个词", "第二个词", "第三个词"], 3, {"source_timeout": 45, "warnings": warnings})
    assert len(result) == 1
    assert calls == [(["首个词"], 120.0), (["首个词"], 140.0), (["第二个词"], 145.0)]
    assert len(warnings) == 1 and "第 2 个关键词" in warnings[0]


def test_huaban_browser_does_not_retry_when_first_timeout_exhausts_source_budget(monkeypatch):
    import huaban_browser

    clock = {"now": 100.0}
    calls = []
    monkeypatch.setattr(collectors.time, "monotonic", lambda: clock["now"])

    def search(queries, **kwargs):
        calls.append((queries, kwargs["deadline"]))
        clock["now"] = 110.0
        raise huaban_browser.HuabanBrowserError("private response", code="timeout")

    install_huaban_search_bridge(monkeypatch, search)
    with pytest.raises(SourceError, match="超时"):
        search_source("huaban", ["首个词", "第二个词"], 3, {"source_timeout": 10})
    assert calls == [(["首个词"], 110.0)]


def test_huaban_browser_expired_source_deadline_does_not_start_a_search(monkeypatch):
    calls = []
    warnings = []
    monkeypatch.setattr(collectors.time, "monotonic", lambda: 100.0)
    install_huaban_search_bridge(monkeypatch, lambda queries, **kwargs: calls.append(queries))
    with pytest.raises(SourceError, match="时间上限"):
        collectors._search_huaban(["首个词"], 3, {"deadline": 100.0, "warnings": warnings})
    assert calls == [] and len(warnings) == 1
