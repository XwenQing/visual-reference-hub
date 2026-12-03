import json
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

import collectors
import source_discovery as discovery


@pytest.mark.parametrize("url,source,kind,canonical", [
    ("https://Behance.net/Studio/?tracking=1#x", "behance", "author", "https://www.behance.net/Studio"),
    ("http://www.behance.net:80/gallery/123/Design?x=y", "behance", "work", "https://www.behance.net/gallery/123/Design"),
    ("https://artist.artstation.com/projects/", "artstation", "author", "https://www.artstation.com/artist"),
    ("https://www.artstation.com/artist/albums/all/", "artstation", "author", "https://www.artstation.com/artist"),
    ("https://www.artstation.com/projects/AbC", "artstation", "work", "https://www.artstation.com/artwork/AbC"),
    ("https://pinterest.com/studio/type-design/?x=y", "pinterest", "board", "https://www.pinterest.com/studio/type-design/"),
    ("https://www.pinterest.com/pin/12345/", "pinterest", "work", "https://www.pinterest.com/pin/12345/"),
    ("https://www.behance.net/gallery/123/%E6%B5%B7%E6%8A%A5", "behance", "work", "https://www.behance.net/gallery/123/%E6%B5%B7%E6%8A%A5"),
    ("https://www.pinterest.com/studio/海报设计/", "pinterest", "board", "https://www.pinterest.com/studio/%E6%B5%B7%E6%8A%A5%E8%AE%BE%E8%AE%A1/"),
    ("http://twitter.com/Designer/status/123?s=1", "x", "work", "https://x.com/Designer/status/123"),
])
def test_supported_seeds_normalize_and_match_platform(url, source, kind, canonical):
    result = discovery.parse_source_link(url)
    assert (result.source, result.kind, result.url) == (source, kind, canonical)
    assert collectors.source_url_type(url) == source


@pytest.mark.parametrize("url", [
    "//behance.net/studio", "https://user:secret@behance.net/studio", "https://behance.net:444/studio",
    "https://behance.net.evil.test/studio", "https://behance.net/studio/../other", "https://behance.net/studio%2fother",
    "https://behance.net/search", "https://artstation.com/search", "https://artstation.com/artist/following",
    "https://api.artstation.com/", "https://pinterest.com/studio", "https://pinterest.com/studio/_saved/",
    "https://pinterest.com/studio/following", "https://pinterest.com/search/pins?q=gift", "https://pin.it/token",
    "https://pinterest.com.evil.test/studio/board", "https://x.com/designer", "https://huaban.com/user/123",
])
def test_unsupported_or_unsafe_seeds_fail_closed(url):
    assert discovery.parse_source_link(url) is None


def test_capabilities_explain_following_and_attribution():
    capabilities = collectors.source_capabilities()
    assert capabilities["artstation"]["max_depth"] == 1
    assert capabilities["artstation"]["max_following_authors"] == 10
    assert not capabilities["pinterest"]["following"]
    assert "收藏者" in capabilities["pinterest"]["note"]


def test_seed_scope_matching_and_no_invalid_fallback(monkeypatch):
    monkeypatch.setattr(collectors, "_search_pinterest", lambda *a: pytest.fail("keyword fallback"))
    with pytest.raises(collectors.SourceError, match="不匹配"):
        collectors.search_source("pinterest", ["anything"], 2, {"source_urls": {"pinterest": ["https://behance.net/studio"]}})
    with pytest.raises(collectors.SourceError, match="不会回退"):
        collectors.search_source("pinterest", ["anything"], 2, {"source_urls": ["https://pinterest.com/studio/_saved"]})


def test_explicit_author_uses_seed_worker_and_preserves_metadata(monkeypatch):
    seen = []
    monkeypatch.setattr(collectors, "_search_artstation", lambda *a: pytest.fail("keyword fallback"))
    item = {"source": "artstation", "title": "Work", "image_url": "https://cdna.artstation.com/image.jpg",
            "source_url": "https://www.artstation.com/artwork/abc", "author": "Author", "seed_url": "https://www.artstation.com/author",
            "author_url": "https://www.artstation.com/author", "discovery_depth": 0, "curator": ""}
    def collect(source, seeds, limit, settings):
        seen.append((source, seeds, settings))
        return [item]
    monkeypatch.setattr(discovery, "collect_seeds", collect)
    result = collectors.search_source("artstation", [], 4, {"source_urls": [item["seed_url"]], "discover_following": True})
    assert result[0].seed_url == item["seed_url"]
    assert result[0].author_url == item["author_url"]
    assert seen[0][2]["discover_following"] is True


def test_worker_failure_never_falls_back_to_keywords(monkeypatch):
    monkeypatch.setattr(collectors, "_search_behance_keywords", lambda *a: pytest.fail("keyword fallback"))
    monkeypatch.setattr(discovery, "collect_seeds", lambda *a: (_ for _ in ()).throw(discovery.DiscoveryError("blocked")))
    with pytest.raises(collectors.SourceError, match="blocked"):
        collectors.search_source("behance", ["keyword"], 2, {"source_urls": ["https://www.behance.net/studio"]})


def test_mixed_platform_seeds_do_not_hide_late_behance_link(monkeypatch):
    monkeypatch.setattr(collectors, "_search_behance_keywords", lambda *a: pytest.fail("keyword fallback"))
    monkeypatch.setattr(collectors.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps([
        [3, "https://cdn.behance.net/design.jpg", {"extension": "jpg", "title": "Explicit"}]
    ])))
    urls = [f"https://www.artstation.com/artist{i}" for i in range(6)] + ["https://www.behance.net/gallery/123/Design"]
    result = collectors.search_source("behance", ["unrelated"], 1, {"source_urls": urls})
    assert result[0].source_url == urls[-1]


def _settings(**updates):
    return {"timeout": 3, "deadline": time.monotonic() + 10, "warnings": [], **updates}


def test_subprocess_is_bounded_and_unsupported_following_is_explicit(monkeypatch):
    calls = []
    class Process:
        returncode = 0
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))
        def communicate(self, input=None, timeout=None):
            data = json.loads(input)
            assert data["max_following_authors"] == 10
            assert data["author_sample_limit"] == 6
            assert not data["discover_following"]
            assert 0 < timeout <= 0.2
            return json.dumps({"items": [{"source": "behance"}], "warnings": []}), None
        def poll(self):
            return 0
    monkeypatch.setattr(discovery.subprocess, "Popen", Process)
    settings = _settings(discover_following=True, max_following_authors=200)
    discovery.collect_seeds("behance", [discovery.parse_source_link("https://behance.net/studio")], 3, settings)
    assert "不支持关注发现" in settings["warnings"][0]
    assert calls[0][0][-1] == "--seed-worker"
    assert calls[0][1]["stderr"] is subprocess.DEVNULL


def test_cancellation_kills_running_metadata_worker(monkeypatch):
    event = threading.Event()
    calls = []
    class Process:
        def __init__(self, *a, **kw):
            pass
        def communicate(self, input=None, timeout=None):
            if timeout is not None:
                event.set()
                raise subprocess.TimeoutExpired("worker", timeout)
            return "", None
        def poll(self):
            return None
        def kill(self):
            calls.append("killed")
    monkeypatch.setattr(discovery.subprocess, "Popen", Process)
    with pytest.raises(InterruptedError):
        discovery.collect_seeds("behance", [discovery.parse_source_link("https://behance.net/studio")], 3, _settings(cancel_event=event))
    assert calls == ["killed"]


def _art_record(identifier=1):
    return [3, "https://cdna.artstation.com/8k/synthetic.jpg?random=value", {
        "extension": "jpg", "title": "Design", "hash_id": str(identifier),
        "user": {"username": "real_author", "full_name": "Real Author"},
        "asset": {"has_image": True, "has_embedded_player": False, "image_url": f"https://cdna.artstation.com/large/{identifier}.jpg", "width": 1000, "height": 1500},
    }]


class _Extractor:
    def __init__(self, records):
        self.records = records
        self.session = SimpleNamespace(close=lambda: None)
    def __iter__(self):
        return iter(self.records)


def test_author_sampling_retains_original_work_and_image(monkeypatch):
    monkeypatch.setattr(discovery, "_make_extractor", lambda *a, **kw: _Extractor([_art_record(i) for i in range(20)]))
    seed = discovery.parse_source_link("https://www.artstation.com/seed")
    result = discovery._collect_one(seed, seed, 6, discovery._Budget(10, 3), 1)
    assert len(result) == 6
    assert result[0]["source_url"] == "https://www.artstation.com/artwork/0"
    assert result[0]["seed_url"] == seed.url
    assert result[0]["author_url"] == "https://www.artstation.com/real_author"
    assert result[0]["image_url"] == "https://cdna.artstation.com/large/0.jpg"
    assert result[0]["discovery_depth"] == 1


def test_pinterest_board_never_labels_curator_as_original_artist():
    seed = discovery.parse_source_link("https://www.pinterest.com/curator/design/")
    item = discovery._candidate("pinterest", "https://i.pinimg.com/originals/design.jpg", {
        "id": "123", "extension": "jpg", "pinner": {"username": "uploader"},
        "board": {"owner": {"username": "curator"}}, "width": 800, "height": 1000,
    }, seed, seed, 0)
    assert item["author"] == "" and item["author_url"] == ""
    assert item["curator"] == "curator"
    assert item["source_url"] == "https://www.pinterest.com/pin/123/"


def test_behance_author_queue_only_follows_same_platform_works(monkeypatch):
    visits = []
    def make(link, *a, **kw):
        visits.append(link.url)
        if link.kind == "author":
            return _Extractor([[6, "https://www.artstation.com/artwork/foreign", {}],
                               [6, "https://www.behance.net/other_author", {}],
                               [6, "https://www.behance.net/gallery/123/Design", {}]])
        return _Extractor([[3, "https://mir-s3-cdn-cf.behance.net/project_modules/source/a.jpg", {"extension": "jpg", "user": "Creator"}]])
    monkeypatch.setattr(discovery, "_make_extractor", make)
    seed = discovery.parse_source_link("https://behance.net/studio")
    items = discovery._collect_one(seed, seed, 6, discovery._Budget(10, 3), 0)
    assert len(visits) == 2
    assert items[0]["source_url"] == "https://www.behance.net/gallery/123/Design"
    assert items[0]["seed_url"] == "https://www.behance.net/studio"


def test_following_is_one_layer_and_global_author_cap(monkeypatch):
    visits, following = [], []
    def collect(link, seed, limit, budget, depth):
        visits.append((link.owner, limit, depth, seed.owner))
        return [{"author": link.owner, "discovery_depth": depth}]
    def follow(seed, limit, budget):
        following.append((seed.owner, limit))
        return [discovery.parse_source_link(f"https://artstation.com/artist{i}") for i in range(limit)]
    monkeypatch.setattr(discovery, "_collect_one", collect)
    monkeypatch.setattr(discovery, "_followed_authors", follow)
    result = discovery._worker_collect({"source": "artstation", "seeds": ["https://artstation.com/seed", "https://artstation.com/seed2"],
                                       "timeout": 3, "budget_seconds": 10, "limit": 60, "discover_following": True,
                                       "max_following_authors": 3})
    assert following == [("seed", 3)]
    assert sum(depth == 1 for _, _, depth, _ in visits) == 3
    assert all(limit <= 6 for _, limit, _, _ in visits)
    assert len(result["items"]) == 5


def test_following_deduplicates_and_rejects_non_author_targets(monkeypatch):
    records = [[6, url, {}] for url in ["https://artstation.com/seed", "https://artstation.com/other", "https://www.artstation.com/other", "https://behance.net/foreign", "https://artstation.com/artwork/abc", "https://artstation.com/last"]]
    monkeypatch.setattr(discovery, "_make_extractor", lambda *a, **kw: _Extractor(records))
    result = discovery._followed_authors(discovery.parse_source_link("https://artstation.com/seed"), 2, discovery._Budget(10, 3))
    assert [item.owner for item in result] == ["other", "last"]


def test_budget_caps_pagination_requests():
    budget = discovery._Budget(10, 3)
    for _ in range(40):
        budget.check()
        budget.requests += 1
    with pytest.raises(discovery._BudgetStop):
        budget.check()


def test_partial_results_survive_blocked_later_page(monkeypatch):
    def records():
        yield _art_record(1)
        raise discovery._AccessStop("公开访问不可用（HTTP 429）")
    monkeypatch.setattr(discovery, "_make_extractor", lambda *a, **kw: _Extractor(records()))
    result = discovery._worker_collect({"source": "artstation", "seeds": ["https://artstation.com/seed", "https://artstation.com/never"],
                                       "timeout": 3, "budget_seconds": 10, "limit": 60, "discover_following": True,
                                       "max_following_authors": 3})
    assert len(result["items"]) == 1
    assert any("HTTP 429" in message for message in result["warnings"])
    assert any("不会改为全站搜索" in message for message in result["warnings"])


def test_real_extractor_guard_rejects_redirect_and_cross_platform(monkeypatch):
    import requests
    calls = []
    def request(self, method, url, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status_code=302, close=lambda: None)
    monkeypatch.setattr(requests.Session, "request", request)
    ext = discovery._make_extractor(discovery.parse_source_link("https://artstation.com/artist"), discovery._Budget(10, 3))
    try:
        with pytest.raises(discovery._AccessStop, match="范围"):
            ext.session.request("GET", "https://evil.test/anything")
        assert not calls
        with pytest.raises(discovery._AccessStop, match="302"):
            ext.session.request("GET", "https://www.artstation.com/users/artist/projects.json")
        assert calls[0]["allow_redirects"] is False
    finally:
        ext.session.close()


def test_metadata_response_limit_stops_stream_before_unbounded_buffering(monkeypatch):
    import requests
    chunks_read, closed = [], []
    def chunks(**kwargs):
        for index in range(200):
            chunks_read.append(index)
            yield b'x' * 65536
    def request(self, method, url, **kwargs):
        assert kwargs['stream'] is True
        return SimpleNamespace(status_code=200, iter_content=chunks, close=lambda: closed.append(True))
    monkeypatch.setattr(requests.Session, 'request', request)
    ext = discovery._make_extractor(discovery.parse_source_link('https://artstation.com/artist'), discovery._Budget(10, 3))
    try:
        with pytest.raises(discovery._AccessStop, match='大小限制'):
            ext.session.request('GET', 'https://www.artstation.com/users/artist/projects.json')
        assert len(chunks_read) == 123
        assert closed == [True]
    finally:
        ext.session.close()
