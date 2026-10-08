from dataclasses import asdict
import json
from types import SimpleNamespace

import httpx
import pytest

import collectors
from collectors import Candidate, SourceError, dedupe_candidates, normalize_url, parse_artstation_project, parse_huaban, search_source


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
        search_source("x", ["design"], 3)
    assert search_source("huaban", ["design"], 0) == []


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
