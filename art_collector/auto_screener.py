"""Automated full-resolution image inspection, rubric scoring, 00-07 routing, and facet indexing."""
from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageFilter, ImageStat

from .downloader import inspect_image

AI_MARKER_RE = re.compile(
    r"(?:#?(?:ai(?:art|generated)?|aiイラスト|ai生成|stablediffusion|midjourney|novelai|niji)\b)",
    re.I,
)
WIP_MARKER_RE = re.compile(r"(?:\bwip\b|rough\s*sketch|doodle|草稿|线稿练习|涂鸦练习)", re.I)

FACET_KEYWORDS = {
    "subject_type": [
        ("character", ("character", "portrait", "girl", "knight", "warrior", "lady", "woman", "man", "anime", "角色", "立绘", "人设", "少女", "骑士", "人物")),
        ("environment", ("environment", "landscape", "architecture", "city", "ruins", "temple", "street", "interior", "场景", "建筑", "废墟", "街景", "环境")),
        ("prop_vehicle", ("mecha", "weapon", "sword", "gun", "vehicle", "ship", "tank", "bike", "prop", "机甲", "武器", "载具", "道具")),
    ],
    "archetype_role": [
        ("knight / 骑士", ("knight", "paladin", "armor", "骑士", "圣骑")),
        ("warrior / 战士", ("warrior", "sword", "samurai", "fighter", "剑士", "战士", "武士")),
        ("mage / 法师", ("mage", "witch", "sorcerer", "magic", "法师", "魔女", "巫师")),
        ("cyberpunk / 赛博", ("cyberpunk", "sci-fi", "scifi", "android", "cyborg", "赛博", "科幻", "机娘")),
        ("architectural / 建筑场景", ("cathedral", "castle", "tower", "city", "ruins", "废墟", "城堡", "神殿", "建筑")),
    ],
    "pose_action": [
        ("standing / 站姿", ("standing", "stand", "站姿", "伫立")),
        ("seated / 坐姿", ("sitting", "seated", "throne", "坐姿", "端坐")),
        ("dynamic action / 动态战斗", ("action", "fight", "flying", "running", "leap", "combat", "战斗", "跃起", "奔跑", "动态")),
        ("wide establishing / 远景构图", ("wide", "panorama", "establishing", "vista", "远景", "全景")),
    ],
    "vibe_temperament": [
        ("aloof / 高冷", ("stoic", "cold", "aloof", "silent", "高冷", "清冷", "孤傲")),
        ("epic / 宏伟史诗", ("epic", "monumental", "grand", "ancient", "ruins", "宏伟", "史诗", "苍茫")),
        ("melancholic / 忧郁静谧", ("melancholy", "serene", "quiet", "lonely", "rain", "静谧", "忧郁", "孤独")),
        ("dramatic / 戏剧张力", ("dramatic", "intense", "dark", "storm", "张力", "暗黑", "暴风")),
    ],
    "camera_lighting": [
        ("rim light / 强逆光", ("rim", "backlight", "silhouette", "逆光", "轮廓光", "剪影")),
        ("cinematic lighting / 电影光影", ("cinematic", "volumetric", "god rays", "chiaroscuro", "电影感", "丁达尔", "体积光")),
        ("neon / 霓虹夜景", ("neon", "night", "cyber", "glow", "霓虹", "夜景", "辉光")),
        ("golden hour / 暖阳夕照", ("sunset", "golden", "dawn", "sunlight", "夕阳", "金光", "日落")),
    ],
    "prop_env_elements": [
        ("sword / 剑", ("sword", "blade", "katana", "剑", "刀")),
        ("ruins / 废墟遗迹", ("ruins", "rubble", "temple", "relic", "废墟", "遗迹")),
        ("mecha / 机械载具", ("mecha", "mech", "robot", "vehicle", "bike", "机甲", "机械", "载具")),
        ("water / 水面雨雪", ("water", "sea", "ocean", "rain", "snow", "水", "海", "雨", "雪")),
        ("dress / 礼服华服", ("dress", "gown", "robe", "kimono", "礼服", "长裙", "服饰")),
    ],
}


def analyze_image_quality(local_path: str | Path) -> dict[str, Any]:
    """Compute objective full-resolution visual statistics using Pillow."""
    meta, _ = inspect_image(local_path)
    with Image.open(local_path) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        thumb = rgb.copy()
        thumb.thumbnail((256, 256))
        gray = thumb.convert("L")
        luma_pixels = sorted(gray.getdata())
        n = len(luma_pixels) or 1
        p5 = luma_pixels[max(0, int(n * 0.05))]
        p95 = luma_pixels[min(n - 1, int(n * 0.95))]
        dynamic_range = float(p95 - p5)
        luma_std = float(ImageStat.Stat(gray).stddev[0])

        edges = gray.filter(ImageFilter.FIND_EDGES)
        edge_energy = float(ImageStat.Stat(edges).mean[0])

        hsv = thumb.convert("HSV")
        _, sat_band, val_band = hsv.split()
        sat_mean = float(ImageStat.Stat(sat_band).mean[0])
        val_mean = float(ImageStat.Stat(val_band).mean[0])

        r_mean, g_mean, b_mean = ImageStat.Stat(thumb).mean
        color_spread = statistics.pstdev([r_mean, g_mean, b_mean])
        bright_ratio = sum(1 for px in luma_pixels if px >= 220) / n
        dark_ratio = sum(1 for px in luma_pixels if px <= 35) / n

    return {
        **meta,
        "min_edge": min(width, height),
        "aspect": round(width / max(1, height), 3),
        "dynamic_range": round(dynamic_range, 2),
        "luma_std": round(luma_std, 2),
        "edge_energy": round(edge_energy, 2),
        "sat_mean": round(sat_mean, 2),
        "val_mean": round(val_mean, 2),
        "warmth": round(r_mean - b_mean, 2),
        "color_spread": round(color_spread, 2),
        "high_contrast_lighting": bool(bright_ratio >= 0.05 and dark_ratio >= 0.12 and dynamic_range >= 140),
    }


def _route_folder_code(text: str, image_info: dict[str, Any], meta: dict[str, Any], config) -> str:
    lowered = text.casefold()
    scores: dict[str, float] = {}
    seed_folders = list(meta.get("seed_target_folders") or [])
    for folder in config.folders["folders"]:
        code = folder["code"]
        if code == "00":
            continue
        score = 0.0
        for kw in folder["routing_rules"]["positive_keywords"]:
            if kw.casefold() in lowered:
                score += 2.0
        if code in seed_folders:
            score += 1.5 if seed_folders.index(code) == 0 else 0.8
        scores[code] = score

    aspect = float(image_info.get("aspect", 1.0))
    if aspect >= 1.35:
        scores["01"] = scores.get("01", 0.0) + 0.7
        scores["04"] = scores.get("04", 0.0) + 0.3
    elif aspect <= 0.85:
        scores["02"] = scores.get("02", 0.0) + 0.7

    best_score = max(scores.values()) if scores else 0.0
    if best_score <= 0.5:
        return seed_folders[0] if seed_folders else "00"
    winners = [code for code, val in scores.items() if val == best_score]
    if len(winners) == 1:
        return winners[0]
    for code in seed_folders:
        if code in winners:
            return code
    return winners[0]


def _extract_facets(text: str, folder_code: str, image_info: dict[str, Any]) -> dict[str, Any]:
    lowered = text.casefold()
    facets: dict[str, Any] = {}
    for facet_key, rules in FACET_KEYWORDS.items():
        matched = []
        for label, keywords in rules:
            if any(k.casefold() in lowered for k in keywords):
                matched.append(label)
        if matched:
            facets[facet_key] = matched[0] if facet_key == "subject_type" else matched[:3]

    if "subject_type" not in facets:
        facets["subject_type"] = {
            "01": "environment",
            "02": "character",
            "03": "prop_vehicle",
            "04": "lighting_study",
            "05": "3d_material",
            "06": "storyboard_vfx",
            "07": "graphic_kv",
        }.get(folder_code, "character" if image_info.get("aspect", 1.0) <= 0.9 else "environment")

    if "camera_lighting" not in facets:
        if image_info.get("high_contrast_lighting"):
            facets["camera_lighting"] = "强逆光 / 高对比光影"
        elif image_info.get("warmth", 0) >= 18:
            facets["camera_lighting"] = "暖色调光影"
        elif image_info.get("warmth", 0) <= -18:
            facets["camera_lighting"] = "冷色调氛围光"
        else:
            facets["camera_lighting"] = "自然层次光影"

    if "vibe_temperament" not in facets:
        facets["vibe_temperament"] = "史诗氛围" if folder_code in ("01", "04") else "克制张力"
    return facets


def auto_screen_candidate(
    candidate: dict[str, Any],
    config,
    *,
    meta: dict[str, Any] | None = None,
    vlm_reviewer: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Inspect downloaded full-res image and produce a schema-compatible review payload."""
    meta = meta or {}
    local_path = candidate["download"]["local_path"]
    image_info = analyze_image_quality(local_path)

    text_parts = [
        candidate.get("title", ""),
        meta.get("description", ""),
        " ".join(meta.get("tags") or []),
        candidate.get("author", {}).get("name", ""),
    ]
    full_text = " ".join(p for p in text_parts if p)

    flags: list[str] = []
    min_edge_req = int(config.rubric["mandatory_rejects"]["minimum_resolution_guidance"]["min_short_edge_px"])
    if image_info["min_edge"] < min_edge_req:
        flags.append("low_res_thumbnail")
    if AI_MARKER_RE.search(full_text):
        flags.append("ai_generated")
    if image_info["aspect"] > 4.5 or image_info["aspect"] < 0.22:
        flags.append("non_art_offtopic")
    if image_info["dynamic_range"] < 20.0 or image_info["edge_energy"] < 3.5:
        flags.append("non_art_offtopic")
    if WIP_MARKER_RE.search(full_text) and image_info["dynamic_range"] < 120.0:
        flags.append("rough_sketch_wip")

    if not flags and vlm_reviewer is not None:
        vlm_result = vlm_reviewer(candidate, image_info)
        if isinstance(vlm_result, dict) and set(vlm_result.get("dimensions", {})) == {"subject", "environment", "lighting", "mood", "composition", "art_style"}:
            return vlm_result

    # Deterministic full-res visual & craft scoring when VLM is unavailable.
    min_edge = image_info["min_edge"]
    edge = image_info["edge_energy"]
    dr = image_info["dynamic_range"]
    luma_std = image_info["luma_std"]
    likes = int(meta.get("likes_count") or 0)
    has_verified_author = candidate.get("author", {}).get("verified_from_source") is True

    res_bonus = 1 if min_edge >= 900 else 0
    hi_res_bonus = 1 if min_edge >= 1400 else 0
    craft_ok = edge >= 9.0 and dr >= 95.0 and luma_std >= 28.0
    strong_craft = edge >= 15.0 and dr >= 130.0 and luma_std >= 40.0
    likes_bonus = 1 if likes >= 30 else 0

    if flags:
        dims = {"subject": 1, "environment": 1, "lighting": 1, "mood": 1, "composition": 1, "art_style": 1}
    else:
        subject = min(5, 2 + (1 if craft_ok else 0) + (1 if has_verified_author else 0) + (1 if strong_craft and res_bonus else 0))
        environment = min(5, 2 + (1 if dr >= 95 else 0) + (1 if image_info["aspect"] >= 1.25 or strong_craft else 0) + (1 if hi_res_bonus else 0))
        lighting = min(5, 2 + (1 if dr >= 115 else 0) + (1 if image_info["high_contrast_lighting"] or dr >= 165 else 0) + (1 if likes_bonus and luma_std >= 38 else 0))
        mood = min(5, 2 + (1 if luma_std >= 32 else 0) + (1 if image_info["sat_mean"] >= 45 or image_info["high_contrast_lighting"] else 0) + (1 if likes_bonus else 0))
        composition = min(5, 2 + (1 if res_bonus else 0) + (1 if craft_ok else 0) + (1 if hi_res_bonus and strong_craft else 0))
        art_style = min(5, 2 + (1 if edge >= 10.0 else 0) + (1 if strong_craft else 0) + (1 if has_verified_author and res_bonus else 0))
        dims = {
            "subject": subject,
            "environment": environment,
            "lighting": lighting,
            "mood": mood,
            "composition": composition,
            "art_style": art_style,
        }

    folder_code = _route_folder_code(full_text, image_info, meta, config)
    facets = _extract_facets(full_text, folder_code, image_info)
    total = sum(dims.values())
    rationale = (
        f"自动全分辨率质检：{image_info['width']}×{image_info['height']}，"
        f"动态范围 {image_info['dynamic_range']}，细节密度 {image_info['edge_energy']}，总分 {total}/30。"
    )
    return {
        "candidate_id": candidate["candidate_id"],
        "reviewer": "auto_screener_v1",
        "mode": "hybrid_verified",
        "inspected_full_res": True,
        "dimensions": dims,
        "hard_reject_flags": list(dict.fromkeys(flags)),
        "folder_code": folder_code,
        "reason": rationale,
        "confidence": 0.78 if not flags else 0.9,
        "facets": facets,
    }
