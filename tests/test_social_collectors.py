import json
import time
from types import SimpleNamespace

import httpx
import pytest

import social_collectors as social
from collectors import SourceError


def settings(**extra):
    return {"deadline": time.monotonic() + 10, "warnings": [], **extra}


def test_xhs_detail_extracts_all_note_images_and_keeps_token():
    note_id = "0123456789abcdef01234567"
    token = "xsec-token"
    note = {
        "noteId": note_id,
        "title": "版式参考",
        "user": {"nickname": "作者", "userId": "fedcba9876543210fedcba98"},
        "imageList": [
            {"urlDefault": "https://sns-img-qc.xhscdn.com/a.jpg", "width": 1080, "height": 1440},
            {"urlDefault": "https://sns-img-bd.xhscdn.com/b.jpg", "width": 800, "height": 800},
        ],
    }
    result = social._xhs_images(note, note_id, token, "https://www.xiaohongshu.com/explore/" + note_id)
    assert [item.image_url for item in result] == [
        "https://sns-img-qc.xhscdn.com/a.jpg",
        "https://sns-img-bd.xhscdn.com/b.jpg",
    ]
    assert "xsec_token=xsec-token" in result[0].source_url
    assert result[0].author == "作者"


def test_douyin_raw_image_post_uses_image_url_list_without_video_urls():
    work_id = "12345678901234567890"
    work = {
        "aweme_id": work_id,
        "desc": "图集参考",
        "author": {"nickname": "抖音作者", "secUid": "sec_uid_1"},
        "imagePost": {"images": [
            {"imageURL": {"urlList": ["https://p3.douyinpic.com/a.jpg"]}},
            {"imageURL": {"urlList": ["https://p3.douyinpic.com/b.jpg"]}},
        ]},
        "video": {"playAddr": {"urlList": ["https://v.douyin.com/video.mp4"]}},
    }
    result = social._dy_images(work, work_id)
    assert [item.image_url for item in result] == [
        "https://p3.douyinpic.com/a.jpg",
        "https://p3.douyinpic.com/b.jpg",
    ]
    assert all("video.mp4" not in item.image_url for item in result)
    assert result[0].source_url.endswith("/note/" + work_id)


def test_douyin_video_only_returns_cover_and_never_video_url():
    work_id = "987654321"
    work = {
        "aweme_id": work_id,
        "desc": "视频参考",
        "author": {"nickname": "作者", "sec_uid": "sec_uid_2"},
        "video": {
            "cover": "https://p3.douyinpic.com/cover.jpg",
            "play_addr": {"url_list": ["https://v.douyin.com/video.mp4"]},
        },
    }
    result = social._dy_images(work, work_id)
    assert len(result) == 1
    assert result[0].image_url == "https://p3.douyinpic.com/cover.jpg"
    assert "视频封面" in result[0].title
    assert result[0].source_url.endswith("/video/" + work_id)


@pytest.mark.parametrize("source", ["xiaohongshu", "douyin"])
def test_search_social_reports_unconnected_service(monkeypatch, source):
    class Client:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def stream(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(social.httpx, "Client", lambda **kwargs: Client())
    with pytest.raises(SourceError, match=f"{social.LABELS[source]}采集服务未连接"):
        social.search_social(source, ["包装"], 2, settings(), [])


def test_search_social_xhs_mock_search_and_detail(monkeypatch):
    note_id = "0123456789abcdef01234567"
    responses = [
        {"success": True, "data": {"feeds": [{"modelType": "note", "id": note_id, "xsecToken": "token"}]}},
        {"success": True, "data": {"feed_id": note_id, "data": {"note": {
            "noteId": note_id, "title": "搜索结果", "imageList": [
                {"urlDefault": "https://sns-img-qc.xhscdn.com/result.jpg"}
            ],
        }}}},
    ]

    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def iter_bytes(self, chunk_size=65536):
            yield json.dumps(responses.pop(0)).encode()

    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def stream(self, method, url, **kwargs):
            assert method == "POST"
            return Response()

    monkeypatch.setattr(social.httpx, "Client", lambda **kwargs: Client())
    result = social.search_social("xiaohongshu", ["包装"], 1, settings(), [])
    assert len(result) == 1
    assert result[0].image_url.endswith("result.jpg")


def test_search_social_douyin_mock_search_returns_image_post(monkeypatch):
    work_id = "123456789"
    payload = {"data": [{"aweme_info": {
        "aweme_id": work_id,
        "desc": "抖音图集搜索",
        "author": {"nickname": "作者", "sec_uid": "sec_uid"},
        "imagePost": {"images": [{"imageURL": {"urlList": ["https://p3.douyinpic.com/search.jpg"]}}]},
    }}]}

    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def iter_bytes(self, chunk_size=65536): yield json.dumps(payload).encode()

    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def stream(self, method, url, **kwargs):
            assert url.endswith("/douyin/search/general")
            return Response()

    monkeypatch.setattr(social.httpx, "Client", lambda **kwargs: Client())
    result = social.search_social("douyin", ["图集"], 1, settings(), [])
    assert len(result) == 1
    assert result[0].image_url.endswith("search.jpg")


def test_search_social_douyin_seed_detail_mock_returns_cover(monkeypatch):
    work_id = "987654321"
    payload = {"data": {
        "aweme_id": work_id,
        "desc": "抖音视频",
        "video": {"cover": {"url_list": ["https://p3.douyinpic.com/seed-cover.jpg"]}},
    }}

    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def iter_bytes(self, chunk_size=65536): yield json.dumps(payload).encode()

    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def stream(self, method, url, **kwargs):
            assert url.endswith("/douyin/detail")
            return Response()

    monkeypatch.setattr(social.httpx, "Client", lambda **kwargs: Client())
    result = social.search_social(
        "douyin", [], 1, settings(),
        [SimpleNamespace(kind="work", url=f"https://www.douyin.com/video/{work_id}")],
    )
    assert len(result) == 1 and result[0].image_url.endswith("seed-cover.jpg")

