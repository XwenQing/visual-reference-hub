import httpx
import pytest

import collectors


EMPTY_SEARCH = {"code": 404, "results": [], "cursor": {"top": None, "bottom": None}}


def post():
    return {"id": "123", "url": "https://x.com/Designer/status/123", "text": "设计参考",
            "author": {"name": "Designer", "screen_name": "Designer"},
            "media": {"photos": [{"type": "photo", "url": "https://pbs.twimg.com/reference.jpg",
                                    "width": 1000, "height": 1400}]}}


def install_transport(monkeypatch, respond):
    original = httpx.Client
    monkeypatch.setattr(collectors.httpx, "Client", lambda **kwargs: original(
        transport=httpx.MockTransport(respond), **kwargs))


def test_http_404_search_envelope_continues_next_keyword_without_cookie(monkeypatch):
    requests = []
    warnings = []

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(404, json=EMPTY_SEARCH, headers={"Set-Cookie": "session=private; Path=/"})
        return httpx.Response(200, json={"code": 200, "results": [post()]})

    install_transport(monkeypatch, respond)
    result = collectors.search_source("x", ["长图设计 活动 营销", "campaign design"], 1, {"warnings": warnings})
    assert len(requests) == 2
    assert [r.url.params["q"] for r in requests] == ["长图设计 活动 营销 filter:images", "campaign design filter:images"]
    assert all("cookie" not in r.headers for r in requests)
    assert len(result) == 1 and result[0].source_url == "https://x.com/Designer/status/123"
    assert result[0].image_url == "https://pbs.twimg.com/reference.jpg"
    assert len(warnings) == 1 and "1 个关键词" in warnings[0] and "搜索时间线暂不可用" in warnings[0]


def test_three_empty_http_404_searches_have_accurate_bounded_failure(monkeypatch):
    requests = []
    install_transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(404, json=EMPTY_SEARCH))
    with pytest.raises(collectors.SourceError, match="没有匹配.*搜索时间线暂不可用") as error:
        collectors.search_source("x", ["first", "second", "third", "fourth"], 1)
    assert len(requests) == 3
    assert "接口当前暂不可用（HTTP 404）" not in str(error.value)


@pytest.mark.parametrize("payload", [None, {"code": 403, "results": []}, {"code": 404},
                                     {"code": 404, "results": "private"}, {"code": 404, "results": [post()]},
                                     {"code": 404.9, "results": []}, {"code": "404", "results": []},
                                     {"code": 403, "error": {"code": 404}, "results": []},
                                     {"code": 404, "error": {"code": 403}, "results": []}])
def test_invalid_http_404_search_is_not_swallowed_or_retried(monkeypatch, payload):
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(404, text="private HTML failure") if payload is None else httpx.Response(404, json=payload)
    install_transport(monkeypatch, respond)
    with pytest.raises(collectors.SourceError) as error:
        collectors.search_source("x", ["first", "second"], 1)
    assert len(requests) == 1 and "private" not in str(error.value)


def test_http_404_search_body_still_has_size_limit(monkeypatch):
    requests = []
    install_transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(404, content=b"x" * (4 * 1024 * 1024 + 1)))
    with pytest.raises(collectors.SourceError, match="过大"):
        collectors.search_source("x", ["first", "second"], 1)
    assert len(requests) == 1
