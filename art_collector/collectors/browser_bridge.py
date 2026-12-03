from __future__ import annotations
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse
from ..config import now
from .base import assert_compliance, ComplianceError

PLATFORMS = {"pixiv", "pinterest", "x_twitter", "artstation", "xiaohongshu", "weibo", "manual"}


def load_capture(path):
    """Read sanitized normalized JSON, or HAR with explicit _art_collector metadata.

    HAR response bodies are never reverse-engineered into private API captures.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert_compliance(data)
    if "log" in data:
        entries = data["log"].get("entries", [])
        data["items"] = [dict(e["_art_collector"], status=e.get("response", {}).get("status", 200)) for e in entries if "_art_collector" in e]
        if not data["items"]:
            raise ComplianceError("HAR needs explicit _art_collector normalized media metadata")
    return data


def normalize_capture(entry, run_id):
    platform = entry.get("platform", "manual")
    if platform not in PLATFORMS:
        raise ValueError("Unsupported platform")
    source, image = entry.get("source_url", ""), entry.get("image_url", "")
    for url in (source, image):
        if url and (urlparse(url).scheme not in ("https", "http") or not urlparse(url).netloc):
            raise ValueError("Invalid public URL")
    author = entry.get("author") or {}
    verified_author = author.get("verified_from_source") is True
    author = {k: author.get(k, "") for k in ("name", "handle", "profile_url")} if author.get("verified_from_source") is True else dict.fromkeys(("name", "handle", "profile_url"), "")
    author["verified_from_source"] = verified_author
    fingerprint = "|".join((platform, source, image, entry.get("local_path", ""), entry.get("content_sha256", "")))
    discovery_mode = entry.get("discovery_mode", "manual")
    if discovery_mode not in ("search", "artist_watchlist", "following_feed", "manual"):
        discovery_mode = "manual"
    discovery_source = {"discovery_mode": discovery_mode, "browser_session_type": "manual_user_import" if platform == "manual" else "logged_in_human_browser"}
    for key in ("query_id", "query_text", "account_handle"):
        if entry.get(key):
            discovery_source[key] = entry[key]
    return {"schema_version": "1.0.0", "candidate_id": "cand_" + platform + "_" + hashlib.sha256(fingerprint.encode()).hexdigest()[:16], "run_id": run_id, "platform": platform, "source_url": source, "image_url": image, "author": author, "title": entry.get("title", ""), "collected_at": now(), "state": "candidate", "download": {"status": "not_started", "is_original_res": entry.get("is_original_res") is True}, "dedupe_and_variant": {"duplicate_url_detected": False, "duplicate_url_of": [], "url_duplicate_policy": "keep_both", "is_variant_representative": True}, "tags": [], "annotation": "", "discovery_source": discovery_source}
