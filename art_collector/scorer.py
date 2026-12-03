from __future__ import annotations
import uuid
import re
from datetime import datetime
from .config import now, shanghai_timezone
from .contracts import validate
from .downloader import inspect_image

DIMENSIONS = ("subject", "environment", "lighting", "mood", "composition", "art_style")
LABELS = dict(zip(DIMENSIONS, ("主体", "环境", "光线", "情绪", "构图", "画风")))
PLATFORM_LABELS = {"pixiv": "Pixiv", "pinterest": "Pinterest", "x_twitter": "X", "weibo": "微博", "artstation": "ArtStation", "xiaohongshu": "小红书", "manual": "手动"}


def pass_gate(dimensions, inspected_full_res=True, hard_reject_flags=()):
    if set(dimensions) != set(DIMENSIONS) or any(type(v) is not int or not 0 <= v <= 5 for v in dimensions.values()):
        raise ValueError("Six integer dimensions in 0..5 required")
    return bool(inspected_full_res and sum(dimensions.values()) >= 18 and sum(dimensions[k] >= 3 for k in ("lighting", "composition", "art_style")) >= 2 and not hard_reject_flags)


def route(config, text="", folder_code=None):
    if folder_code is not None:
        return config.folder(folder_code)
    hits = {f["code"]: sum(k.casefold() in text.casefold() for k in f["routing_rules"]["positive_keywords"]) for f in config.folders["folders"] if f["code"] != "00"}
    best = max(hits.values())
    winners = [code for code, n in hits.items() if n == best and n > 0]
    return config.folder(winners[0] if len(winners) == 1 else "00")


def format_metadata(candidate, dimensions):
    author = candidate["author"]
    name = author.get("name", "") if author.get("verified_from_source") is True else ""
    collected = datetime.fromisoformat(candidate["collected_at"].replace("Z", "+00:00"))
    if collected.tzinfo is None:
        raise ValueError("Collection timestamp must include a timezone")
    tags = ["平台:" + PLATFORM_LABELS[candidate["platform"]], "日期:" + collected.astimezone(shanghai_timezone()).date().isoformat()]
    tags.extend("匹配:" + LABELS[k] for k in DIMENSIONS if dimensions[k] >= 3)
    if name:
        tags.append("作者:" + name)
    if candidate["dedupe_and_variant"]["duplicate_url_detected"]:
        tags.append("dup_url")
    annotation = ("作者：" + name + "\n" if name else "") + "来源：" + candidate["source_url"]
    if candidate.get("reposter"):
        annotation += "\n转载：" + candidate["reposter"]
    return list(dict.fromkeys(tags)), annotation


def score_candidate(candidate, review, config):
    if candidate["state"] not in ("downloaded", "scored"):
        raise ValueError("Candidate must be downloaded before scoring")
    if review.get("inspected_full_res") is not True or not review.get("reviewer"):
        raise ValueError("Named reviewer must explicitly confirm full-resolution visual inspection")
    image, _ = inspect_image(candidate["download"]["local_path"])
    if candidate["download"].get("sha256") != image["sha256"]:
        raise ValueError("Image changed since download")
    dimensions = review["dimensions"]
    flags = list(dict.fromkeys(review.get("hard_reject_flags", [])))
    # Explicit source/reviewer evidence only; image statistics cannot establish AI authorship.
    text = candidate.get("title", "")
    if re.search(r"#(?:AI(?:art)?\b|AIイラスト|AI生成|StableDiffusion|Midjourney|NovelAI)", text, re.I) or review.get("ai_type") == 2:
        flags.append("ai_generated")
    if not candidate["download"]["is_original_res"]:
        flags.append("not_full_res")
    if min(image["width"], image["height"]) < config.rubric["mandatory_rejects"]["minimum_resolution_guidance"]["min_short_edge_px"] and not review.get("vintage_masterwork_exception"):
        flags.append("low_res_thumbnail")
    passed = pass_gate(dimensions, True, flags)
    mode = review.get("mode", "human")
    decision = "needs_human_review" if mode == "vlm_pre_score" and passed else ("pass" if passed else "reject")
    folder = route(config, candidate.get("title", ""), review.get("folder_code"))
    count = sum(dimensions[k] >= 3 for k in ("lighting", "composition", "art_style"))
    card = {"schema_version": "1.0.0", "score_id": "score_" + uuid.uuid4().hex, "candidate_id": candidate["candidate_id"], "run_id": candidate["run_id"], "inspected_full_res": True, "inspected_image_path": image["local_path"], "inspected_dimensions": {k: image[k] for k in ("width", "height")}, "scorer": {"mode": mode, "model_or_reviewer": review["reviewer"], "rubric_version": config.rubric["version"]}, "scored_at": now(), "dimensions": dimensions, "total_score": sum(dimensions.values()), "key_dimension_gate": {"key_dimensions_checked": ["lighting", "composition", "art_style"], "count_ge_3": count, "passed": count >= 2}, "hard_reject_flags": list(dict.fromkeys(flags)), "decision": decision, "decision_reason": review.get("reason") or ("Quality gate passed" if passed else "Quality gate failed"), "classification": {"primary_folder_code": folder["code"], "primary_folder_id": folder["id"], "secondary_tags": [], "confidence": review.get("confidence", .5)}}
    validate(card, config.schemas["score"])
    candidate["tags"], candidate["annotation"] = format_metadata(candidate, dimensions)
    candidate["score_id"] = card["score_id"]
    candidate["target_folder"] = {"folder_code": folder["code"], "folder_id": folder["id"], "folder_name": folder["name"]}
    candidate["state"] = "scored"
    return card
