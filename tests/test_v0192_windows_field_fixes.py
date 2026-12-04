"""v0.19.2 regression tests for Windows field verification findings."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import socket
import httpx
import pytest
from fastapi.testclient import TestClient

import app as hub
import art_collector_routes as routes
from art_collector import auto_discovery, downloader
from art_collector.config import Config
from art_collector.eagle_client import EagleClient

ROOT = Path(__file__).resolve().parents[1]


def _dns(*ips):
    rows = []
    for ip in ips:
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, 443, 0, 0) if fam == socket.AF_INET6 else (ip, 443)
        rows.append((fam, socket.SOCK_STREAM, 6, "", sockaddr))
    return lambda host, port: rows


@pytest.mark.parametrize("platform,url", [
    ("pixiv", "https://i.pximg.net/img-original/img/1_p0.jpg"),
    ("artstation", "https://cdna.artstation.com/p/assets/images/images/001/large/a.jpg"),
    ("weibo", "https://wx2.sinaimg.cn/large/abc123.jpg"),
    ("pinterest", "https://i.pinimg.com/originals/aa/bb/cc.jpg"),
    ("xiaohongshu", "https://sns-img-bd.xhscdn.com/1040g008312345"),
])
def test_mixed_ipv4_and_ipv6_tun_fake_ip_allowed_for_platform_cdn(platform, url):
    meta = {}
    parsed = downloader._validate_media_url(
        url,
        resolver=_dns("198.18.0.138", "2001:2::4f"),
        metadata=meta,
        platform=platform,
        fake_ip_policy="allowlist",
    )
    assert parsed.hostname
    assert meta["dns_mode"] == "tun_fake_ip"


@pytest.mark.parametrize("url,ips,platform,policy", [
    ("https://[2001:2::4f]/a.jpg", ("2001:2::4f",), "pixiv", "allowlist"),
    ("https://i.pximg.net/a.jpg", ("2001:2::4f", "10.0.0.1"), "pixiv", "allowlist"),
    ("https://i.pximg.net/a.jpg", ("2001:2::4f", "fc00::1"), "pixiv", "allowlist"),
    ("https://i.pximg.net/a.jpg", ("198.18.0.138", "::1"), "pixiv", "allowlist"),
    ("https://evil.example/a.jpg", ("198.18.0.138", "2001:2::4f"), "pixiv", "allowlist"),
    ("https://i.pximg.net/a.jpg", ("198.18.0.138", "2001:2::4f"), "weibo", "allowlist"),
    ("https://i.pximg.net/a.jpg", ("198.18.0.138", "2001:2::4f"), "pixiv", "off"),
])
def test_ipv6_fake_ip_rejects_literals_mixed_private_non_allowlist_and_off(url, ips, platform, policy):
    with pytest.raises(downloader.MediaSecurityError):
        downloader._validate_media_url(
            url, resolver=_dns(*ips), platform=platform, fake_ip_policy=policy
        )


def test_preflight_classifies_mixed_ipv4_ipv6_fake_ip_as_fake_ip_tun(monkeypatch):
    monkeypatch.setenv("REFERENCE_HUB_FAKE_IP_POLICY", "allowlist")
    monkeypatch.setattr(routes, "_resolve_addresses", _dns("198.18.0.138", "2001:2::4f"))
    with TestClient(hub.app) as client:
        res = client.post("/api/art-collector/download/preflight", json={"platforms": ["pixiv", "artstation", "weibo"]})
    assert res.status_code == 200
    body = res.json()
    assert body["network_mode"] == "fake_ip_tun"
    assert body["summary"]["ok"] is True
    for host in body["hosts"]:
        assert host["resolved_class"] == "fake_ip"
        assert host["verdict"] == "ok_fake_ip_allowlisted"
        assert host["error_code"] is None


def test_windows_eagle_missing_image_count_falls_back_to_unique_item_list_and_verifies():
    folder_items = {
        "f_scene": [{"id": f"scene_{i}", "folders": ["f_scene"], "tags": []} for i in range(12)],
        "f_char": [{"id": f"char_{i}", "folders": ["f_char"], "tags": []} for i in range(86)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/folder/list":
            # Windows Eagle omits imageCount on folder entries
            return httpx.Response(200, json={"status": "success", "data": [
                {"id": "f_root", "name": "画师日更", "children": [
                    {"id": "f_scene", "name": "01 场景环境"},
                    {"id": "f_char", "name": "02 角色与二次元"},
                ]}
            ]})
        if request.url.path == "/api/item/list":
            fid = request.url.params.get("folders", "")
            return httpx.Response(200, json={"status": "success", "data": folder_items.get(fid, [])})
        raise AssertionError(f"Unexpected Eagle path: {request.url.path}")

    eagle = EagleClient(client=httpx.Client(transport=httpx.MockTransport(handler)), verify_timeout=0.5, poll_interval=0.05)
    before = eagle.counts(["f_scene", "f_char"])
    assert before == {"f_scene": 12, "f_char": 86}

    # Simulate adding 1 new item to f_scene without Eagle populating imageCount
    folder_items["f_scene"].append({
        "id": "item1",
        "folders": ["f_scene"],
        "url": "https://www.pixiv.net/artworks/1",
        "annotation": "note",
        "tags": ["ac_queue:q1", "pixiv"],
    })
    verification = eagle.verify_import_counts(
        before,
        {"f_scene": 1},
        queue_ids=["q1"],
        expected_metadata={"q1": {"folder_id": "f_scene", "source_url": "https://www.pixiv.net/artworks/1", "annotation": "note", "tags": ["ac_queue:q1", "pixiv"]}},
    )
    assert verification["count_mismatch_detected"] is False
    assert verification["actual_delta_by_folder"] == {"f_scene": 1}
    assert verification["verified_item_ids"] == ["item1"]


def test_auto_discovery_enforces_20pct_per_term_3_per_author_and_rotates_seeds_in_backfill(tmp_path, monkeypatch):
    config = Config(ROOT / "art_collector_bundle", tmp_path / "state")
    queried_terms = []

    def fake_pixiv(queries, needed, known_ids, known_urls, breaker, client=None, config=None):
        term = queries[0][1]
        queried_terms.append(term)
        # Return 15 candidates from the SAME author + 15 from diverse authors so caps are stressed
        out, meta = [], {}
        for i in range(12):
            author = "single_hog_artist" if i < 6 else f"artist_{term}_{i}"
            cid = f"pixiv_{term}_{i}"
            out.append({
                "candidate_id": cid,
                "platform": "pixiv",
                "title": f"{term}-{i}",
                "author": author,
                "source_url": f"https://www.pixiv.net/artworks/{len(queried_terms)}_{i}",
                "image_url": f"https://i.pximg.net/img-original/{len(queried_terms)}_{i}.jpg",
                "seed_term": term,
            })
            meta[cid] = {"seed_term": term, "tags": [term]}
        return out[:needed], auto_discovery._platform_status("pixiv", status="ok", found=min(len(out), needed)), meta

    monkeypatch.setattr(auto_discovery, "_discover_pixiv", fake_pixiv)
    result = auto_discovery.discover_from_sources(config, platforms=["pixiv"], query="", limit=50, strategy="balanced")
    entries = result["entries"]
    assert entries
    # Each term gets at most 20% of 50 = 10 items
    by_term = Counter(e["seed_term"] for e in entries)
    assert max(by_term.values()) <= 10
    # Each author on the same platform gets at most 3 items across ALL terms
    by_author = Counter(e["author"] for e in entries)
    assert max(by_author.values()) <= 3
    # Multiple distinct seeds were queried (no single seed monopolized all 50, no duplicate repeat of term #1)
    assert len(queried_terms) >= 5
    assert len(set(queried_terms)) == len(queried_terms)
    assert result["diversity_caps"]["author_capped"] > 0
