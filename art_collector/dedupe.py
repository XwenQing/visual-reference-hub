from __future__ import annotations
import re
from urllib.parse import urlsplit
from .state_machine import transition


def hamming(left, right):
    return bin(int(left, 16) ^ int(right, 16)).count("1")


def mark_duplicate_urls(items, history=None):
    for item in items:
        url = item["source_url"]
        others = {i["candidate_id"] for i in items if url and i["source_url"] == url and i["candidate_id"] != item["candidate_id"]}
        others.update((history(url) if history and url else []))
        others.discard(item["candidate_id"])
        if others:
            item["dedupe_and_variant"].update(duplicate_url_detected=True, duplicate_url_of=sorted(others))
            item["tags"] = list(dict.fromkeys(item["tags"] + ["dup_url"]))
    return items


def normalized_artwork_id(item):
    # Distinct pages in a multi-image post are not variants solely because URL matches.
    return item.get("artwork_id") or item.get("dedupe_and_variant", {}).get("variant_group_id")


def normalized_media_id(item):
    """Only recognized media IDs; a post URL alone is not artwork identity."""
    url = urlsplit(item.get("image_url", ""))
    if url.hostname and url.hostname.endswith("pximg.net"):
        match = re.search(r"/(\d+_p\d+)(?:_[^/]*)?\.[a-z]+$", url.path, re.I)
        return "pixiv:" + match.group(1) if match else None
    return None


def same_artwork(item, peer, threshold):
    explicit = normalized_artwork_id(item)
    if explicit and explicit == normalized_artwork_id(peer):
        return True
    left, right = item["download"], peer["download"]
    if left.get("sha256") and left["sha256"] == right.get("sha256"):
        return True
    # pHash is not an identity proof. Require corroborating media identity so
    # unrelated low-detail images cannot be collapsed just for sharing a hash.
    media = normalized_media_id(item)
    return bool(media and media == normalized_media_id(peer) and left.get("phash") and right.get("phash") and hamming(left["phash"], right["phash"]) <= threshold)


def collapse_variants(items, threshold=6):
    if not 4 <= threshold <= 10:
        raise ValueError("pHash threshold must be in [4,10]")
    groups = []
    for item in items:
        matches = []
        for group in groups:
            if any(same_artwork(item, peer, threshold) for peer in group):
                matches.append(group)
        if matches:
            merged = [item]
            for group in matches:
                merged.extend(group)
                groups.remove(group)
            groups.append(merged)
        else:
            groups.append([item])
    completeness = {"full_body": 4, "half_body": 2, "closeup": 1, "crop": 0}
    def rank(item):
        d = item["download"]
        return (completeness.get(item["dedupe_and_variant"].get("variant_reason"), 3), d["width"] * d["height"], d.get("mime_type") in ("image/png", "image/tiff", "image/bmp"), item["candidate_id"])
    for group in groups:
        best = max(group, key=rank)
        for item in group:
            representative = item is best
            item["dedupe_and_variant"].update(is_variant_representative=representative)
            if len(group) > 1:
                item["dedupe_and_variant"]["variant_group_id"] = "vg_" + best["candidate_id"]
            if not representative:
                item["dedupe_and_variant"]["collapsed_into_candidate_id"] = best["candidate_id"]
            item["state"] = transition(item["state"], "variant_resolved" if representative else "variant_collapsed")
    return items
