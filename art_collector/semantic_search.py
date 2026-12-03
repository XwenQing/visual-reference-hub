"""Small explainable search index. Facets come from reviewers, never inferred identity."""
from __future__ import annotations
import json
import re
import sqlite3
from pathlib import Path
from PIL import Image
from .downloader import RESAMPLE

FACETS = ("subject_type", "archetype_role", "pose_action", "vibe_temperament", "camera_lighting", "prop_env_elements")
SYNONYMS = {
    "warrior": ("战士", "剑士", "swordsman", "knight", "骑士", "武士"),
    "mage": ("法师", "魔法师", "sorcerer", "witch", "巫师"),
    "seated": ("坐姿", "坐着", "sitting", "坐"),
    "standing": ("站姿", "站立", "站着"),
    "aloof": ("高冷", "冷峻", "冷酷", "冷静", "stoic", "cool"),
    "gentle": ("温柔", "柔和", "kind"),
    "dynamic": ("动态", "战斗", "action", "combat"),
    "rimlight": ("轮廓光", "逆光", "backlight", "rim light"),
    "sword": ("剑", "刀", "katana", "blade"),
    "character": ("角色", "人物", "人像", "portrait"),
}
ARCHETYPES = {"雷电将军": "warrior aloof sword", "raiden shogun": "warrior aloof sword", "刻晴": "warrior sword", "keqing": "warrior sword", "阿尔托莉雅": "warrior sword", "artoria": "warrior sword", "2b": "warrior aloof sword", "sephiroth": "warrior aloof sword", "萨菲罗斯": "warrior aloof sword", "钟离": "aloof character", "zhongli": "aloof character"}
IP_NAMES = ("原神", "genshin impact", "明日方舟", "arknights", "崩坏星穹铁道", "honkai star rail", "final fantasy", "最终幻想", "nier automata", "尼尔")


def expand(text, aliases=None):
    text = str(text).casefold()
    for name, archetype in {**ARCHETYPES, **(aliases or {})}.items():
        text = text.replace(name.casefold(), " " + archetype + " ")
    for name in IP_NAMES:
        text = text.replace(name, " ")
    for canonical, synonyms in SYNONYMS.items():
        for synonym in sorted(synonyms, key=len, reverse=True):
            if re.search(r"[a-z]", synonym):
                text = re.sub(r"(?<!\w)" + re.escape(synonym) + r"(?!\w)", " " + canonical + " ", text)
            else:
                text = text.replace(synonym, " " + canonical + " ")
    return set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text))


def visual_features(path):
    with Image.open(path) as image:
        rgb = image.convert("RGB").resize((8, 8), RESAMPLE)
        # Spatial RGB signature retains coarse pose/composition and palette.
        return [channel / 255 for pixel in rgb.getdata() for channel in pixel]


def visual_similarity(a, b):
    if not a or not b or len(a) != len(b):
        return 0.
    return max(0., 1 - sum(abs(x - y) for x, y in zip(a, b)) / len(a))


class SemanticSearch:
    def __init__(self, db_path, use_fts=True, aliases=None):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(db_path))
        self.aliases = aliases or {}
        self.db.execute("CREATE TABLE IF NOT EXISTS references_index (id TEXT PRIMARY KEY, tokens TEXT, payload TEXT, visual TEXT)")
        self.fts = False
        if use_fts:
            try:
                self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS references_fts USING fts5(id UNINDEXED, tokens)")
                self.fts = True
            except sqlite3.OperationalError:
                pass

    @staticmethod
    def validate_item(item):
        if not item.get("id"):
            raise ValueError("Reference id required")
        score = item.get("total_score", 0)
        if type(score) not in (int, float) or not 0 <= score <= 30:
            raise ValueError("total_score must be 0..30")
        facets = item.get("facets", {})
        if set(facets) - set(FACETS):
            raise ValueError("Unknown semantic facet")
        if any(not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)) for value in facets.values()):
            raise ValueError("Facet values must be strings or string lists")

    def index(self, item):
        self.validate_item(item)
        facets = item.get("facets", {})
        normalized = {key: sorted(expand(" ".join(value) if isinstance(value, list) else value, self.aliases)) for key, value in facets.items()}
        tokens = " ".join(sorted(set().union(*(set(v) for v in normalized.values()))))
        payload = dict(item, normalized_facets=normalized)
        features = visual_features(item["local_path"]) if item.get("local_path") else []
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO references_index VALUES (?,?,?,?)", (item["id"], tokens, json.dumps(payload, ensure_ascii=False), json.dumps(features)))
            if self.fts:
                self.db.execute("DELETE FROM references_fts WHERE id=?", (item["id"],))
                self.db.execute("INSERT INTO references_fts VALUES (?,?)", (item["id"], tokens))

    def search(self, query, image_path=None, limit=10):
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1..100")
        tokens = sorted(expand(query, self.aliases))
        if not tokens and not image_path:
            return []
        if image_path:
            rows = self.db.execute("SELECT payload,visual FROM references_index")
        elif self.fts:
            expression = " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)
            rows = self.db.execute("SELECT r.payload,r.visual FROM references_index r JOIN references_fts f ON r.id=f.id WHERE references_fts MATCH ?", (expression,))
        else:
            rows = self.db.execute("SELECT payload,visual FROM references_index WHERE " + " OR ".join("tokens LIKE ? ESCAPE '\\'" for _ in tokens), tuple("%" + t.replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%") + "%" for t in tokens))
        reference_visual = visual_features(image_path) if image_path else []
        results = []
        for payload, feature in rows:
            item = json.loads(payload)
            item_tokens = set().union(*(set(v) for v in item["normalized_facets"].values()))
            matched = sorted(set(tokens) & item_tokens)
            facet = len(matched) / len(tokens) if tokens else 0.
            visual = visual_similarity(reference_visual, json.loads(feature))
            quality = item.get("total_score", 0) / 30
            item.update(match_score=round(.45 * facet + .30 * visual + .25 * quality, 6), facet_score=facet, visual_score=visual, matched_concepts=matched)
            results.append(item)
        return sorted(results, key=lambda i: (-i["match_score"], i["id"]))[:limit]

    def close(self):
        self.db.close()
