from __future__ import annotations

import copy
import json
import os
import sys
import stat
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
try:
    import yaml
except ImportError:
    yaml = None


def shanghai_timezone():
    try:
        return ZoneInfo("Asia/Shanghai")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8))


def now():
    return datetime.now(shanghai_timezone()).isoformat()


SUPPORTED_PLATFORMS = ('artstation', 'pinterest', 'x_twitter', 'pixiv', 'weibo', 'xiaohongshu')
DEFAULT_AUTO_RUN = {'platforms': list(SUPPORTED_PLATFORMS), 'limit': 12, 'target_folder_id': '', 'query': ''}


def validate_auto_run(platforms=None, limit=None, target_folder_id=None, query=None, defaults=None):
    result = copy.deepcopy(DEFAULT_AUTO_RUN if defaults is None else defaults)
    if platforms is not None:
        if not isinstance(platforms, list) or not platforms or any(not isinstance(p, str) or p not in SUPPORTED_PLATFORMS for p in platforms):
            raise ValueError('Unsupported collection platforms')
        result['platforms'] = list(dict.fromkeys(platforms))
    if limit is not None:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Limit must be 1..100')
        result['limit'] = limit
    if target_folder_id is not None:
        if not isinstance(target_folder_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,100}', target_folder_id):
            raise ValueError('Invalid Eagle folder ID')
        result['target_folder_id'] = target_folder_id
    if query is not None:
        if not isinstance(query, str) or len(query) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in query):
            raise ValueError('Query must be a clean string of at most 500 characters')
        result['query'] = query.strip()
    return result


def read_schedule_override(data_dir):
    path = Path(data_dir) / 'schedule_override.json'
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            return {}
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def saved_auto_run(data_dir):
    block = read_schedule_override(data_dir).get('auto_run', {})
    if not isinstance(block, dict):
        raise ValueError('Invalid saved auto-run preferences')
    return validate_auto_run(**{k: block[k] for k in DEFAULT_AUTO_RUN if k in block})


def default_data_dir(repo=None, platform=None):
    override = os.environ.get("ART_COLLECTOR_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if repo and (Path(repo) / "config/pipeline.yaml").is_file():
        return Path(repo).resolve() / "state"
    platform = platform or sys.platform
    if platform == "darwin":
        return Path.home() / "Library/Application Support/ArtCollector"
    if platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "ArtCollector"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "ArtCollector"


class Config:
    def __init__(self, root=None, data_dir=None):
        default_root = Path(__file__).resolve().parents[2]
        pkg_parent = Path(__file__).resolve().parents[1]
        if (pkg_parent / "art_collector_bundle/config").is_dir():
            default_root = pkg_parent / "art_collector_bundle"
        self.root = Path(root or os.environ.get("ART_COLLECTOR_ROOT") or default_root).resolve()
        self.pipeline, self.rubric, self.sources = [self._load_structured_config(name) for name in ("pipeline", "rubric", "sources")]
        self.folders = json.loads((self.root / "config/eagle-folders.json").read_text(encoding="utf-8"))
        self.baseline = json.loads((self.root / "evolution/baseline_snapshot.json").read_text(encoding="utf-8"))
        self.schemas = {p.name.split(".")[0]: json.loads(p.read_text(encoding="utf-8")) for p in (self.root / "schemas").glob("*.schema.json")}
        self.schema_compatibility_notes = []
        inside_repo = Path.cwd() == self.root or self.root in Path.cwd().parents
        self.data_dir = Path(data_dir).expanduser().resolve() if data_dir else default_data_dir(self.root if inside_repo else None)
        override = read_schedule_override(self.data_dir)
        if isinstance(override.get('schedule'), dict):
            self.pipeline['schedule'].update(override['schedule'])
        self.auto_run = saved_auto_run(self.data_dir)
        self.validate()

    def _load_structured_config(self, name):
        yaml_path = self.root / ("config/" + name + ".yaml")
        json_path = self.root / ("config/" + name + ".json")
        if yaml is not None and yaml_path.is_file():
            return yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        if json_path.is_file():
            return json.loads(json_path.read_text(encoding="utf-8"))
        if yaml_path.is_file():
            raise ImportError("PyYAML is required to load " + str(yaml_path))
        raise FileNotFoundError("Missing config for " + name)

    def validate(self):
        def require(ok, message):
            if not ok:
                raise ValueError(message)
        ids = {f["code"]: f["id"] for f in self.folders["folders"]}
        require(set(ids) == {"%02d" % n for n in range(8)}, "Exactly 00–07 required")
        require(len(set(ids.values())) == 8, "Folder IDs must be unique")
        root = self.folders["root_folder"]["id"]
        require(root == self.pipeline["eagle"]["root_folder_id"] == self.rubric["eagle_routing"]["root_folder_id"] == self.baseline["root_folder"]["id"], "Root mismatch")
        require(ids == {f["code"]: f["folder_id"] for f in self.rubric["eagle_routing"]["folders"]}, "Rubric folders mismatch")
        require(set(ids.values()) == {f["folder_id"] for f in self.baseline["folder_distribution"]}, "Baseline folders mismatch")
        require(all(self.pipeline["compliance_assertions"].values()), "Compliance disabled")
        require(all(v is True for k, v in self.sources["compliance"].items() if k.startswith(("forbid_", "pause_", "never_"))), "Source compliance disabled")
        gate = self.rubric["scoring"]["pass_gate"]
        require((gate["min_total_score"], gate["core_craft_min_score"], gate["core_craft_min_count"]) == (18, 3, 2), "Pass gate immutable")
        require(self.pipeline["dedupe_and_variants"]["duplicate_source_url_policy"] == "KEEP_BOTH", "URL policy immutable")
        require(self.pipeline["eagle"]["forbid_add_from_url"] is True, "URL import forbidden")
        require(self.pipeline["storage"]["download_first_policy"] is True, "Download first required")
        require(self.pipeline["inspection_and_scoring"]["require_local_full_res_before_scoring"] is True, "Full resolution required")
        require(self.pipeline["inspection_and_scoring"]["never_score_thumbnails"] is True, "Thumbnails forbidden")
        require(self.pipeline["schedule"]["timezone"] == "Asia/Shanghai", "Schedule timezone mismatch")
        require(set(self.pipeline["batch_targets"]["enabled_platforms"]) == set(self.sources["platforms"]), "Enabled platforms mismatch")
        require(self.pipeline["eagle"]["default_folder_id"] == ids["00"] == self.rubric["eagle_routing"]["default_fallback_folder_id"], "Fallback folder mismatch")
        require(self.pipeline["eagle"]["import_paths"] == {"single": "/api/item/addFromPath", "batch": "/api/item/addFromPaths"}, "Import endpoint mismatch")
        require(self.rubric["dedupe_and_variant_policy"]["duplicate_source_url"]["action"] == "KEEP_BOTH", "Rubric URL policy mismatch")
        require(set(self.schemas) == {"candidate", "score", "manifest", "evolution_event"}, "Missing schemas")
        for schema in self.schemas.values():
            def check(node):
                if isinstance(node, dict):
                    if "enum" in node and any(i in node["enum"] for i in ids.values()):
                        require(set(ids.values()).issubset(node["enum"]), "Schema folder mismatch")
                    for value in node.values():
                        check(value)
                elif isinstance(node, list):
                    for value in node:
                        check(value)
            check(schema)
        for platform in self.sources["platforms"].values():
            for seed in platform["seeds"]:
                require(.1 <= seed["weight"] <= 3, "Seed weight out of range")
                require(seed["status"] in self.sources["evolution_defaults"]["allowed_statuses"], "Unknown seed status")
                require(set(seed.get("target_folders", [])).issubset(ids), "Seed folder unknown")
        return True

    def folder(self, code):
        return next(f for f in self.folders["folders"] if f["code"] == code)

    def runtime_schema(self, name, mapping=None):
        """Rebind baseline folder constants only for this machine's persisted mapping."""
        schema = copy.deepcopy(self.schemas[name])
        if name == "candidate":
            download = schema.get("properties", {}).get("download", {})
            download.setdefault("properties", {}).update({
                "dns_mode": {"type": "string", "enum": ["direct", "tun_fake_ip"]},
                "proxy_configured": {"type": "boolean"},
                "error": {"oneOf": [
                    {"type": "string"}, {"type": "null"},
                    {"type": "object", "additionalProperties": False,
                     "required": ["error_code", "failed_stage", "user_message", "recoverable", "next_action", "run_id", "technical_detail"],
                     "properties": {"error_code": {"type": "string"}, "failed_stage": {"type": "string"},
                                    "user_message": {"type": "string"}, "recoverable": {"type": "boolean"},
                                    "next_action": {"type": "string"}, "run_id": {"type": ["string", "null"]},
                                    "technical_detail": {"type": "string"}}},
                ]},
            })
        if not mapping:
            path = self.data_dir / "eagle_mapping.json"
            mapping = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        replacements = {self.folder(code)["id"]: folder_id for code, folder_id in mapping.get("folders", {}).items() if folder_id}
        if mapping.get("root_folder_id"):
            replacements[self.folders["root_folder"]["id"]] = mapping["root_folder_id"]
        def walk(value):
            if isinstance(value, dict):
                return {k: walk(v) for k, v in value.items()}
            if isinstance(value, list):
                return [walk(v) for v in value]
            return replacements.get(value, value) if isinstance(value, str) else value
        return walk(schema)
