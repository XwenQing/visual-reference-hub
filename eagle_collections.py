"""Browse native Eagle collections without maintaining a second asset library.

Only explicit create/register operations save local folder IDs. Browsing and
target resolution are read-only; names, tags, stars and sources come from Eagle.
Documented endpoints: https://api.eagle.cool/folder/create,
https://api.eagle.cool/folder/update, https://api.eagle.cool/item/list,
https://api.eagle.cool/item/update, https://api.eagle.cool/item/thumbnail.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from file_lock import lock_file, unlock_file
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from PIL import Image
import httpx

from eagle_bridge import EagleClient, EagleError


_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MARKER = re.compile(r"\[ReferenceHub-SHA256:[^\]\r\n]*\]")
_TECHNICAL_TAG = re.compile(r"^ReferenceHub:(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$")
_COLORS = re.compile(r"^#[0-9a-fA-F]{6}$")
_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "avif", "tif", "tiff"}
_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "AVIF", "TIFF"}
_PAGE_SIZE = 200
_MAX_ITEMS = 2000
_VISUAL_COMPARE_SECONDS = 20.0
_JSON_LIMIT = 16 * 1024 * 1024
_SECRET_QUERY = {"token", "access_token", "api_key", "apikey", "key", "password", "auth", "signature"}
_CLEAR_CONFIRM_SECONDS = 1.0
_CLEAR_UNAVAILABLE = "当前 Eagle 版本无法通过接口确认清除；请在 Eagle 界面操作，或更新 Eagle 后重试。"
# The installed 4.0.0 / 20240821 V1 handlers ignore falsy values. These two
# fixed templates use its verified native save helpers, never caller scripts.
_CLEAR_LEGACY_TEMPLATES = {
    "item": """(() => {
const DATA = __DATA__;
const scope = typeof $bodyScope !== 'undefined' ? $bodyScope : null;
if (!scope || scope.libraryPath !== DATA.library_path) return false;
if (!scope.itemMappings || !Object.prototype.hasOwnProperty.call(scope.itemMappings, DATA.id)) return false;
const item = scope.itemMappings[DATA.id];
if (!item || item.id !== DATA.id || item.isDeleted || typeof ayncsImagesChange !== 'function') return false;
item.star = 0;
ayncsImagesChange([item]);
return true;
})()""",
    "folder": """(() => {
const DATA = __DATA__;
const scope = typeof $bodyScope !== 'undefined' ? $bodyScope : null;
if (!scope || scope.libraryPath !== DATA.library_path) return false;
if (!scope.folderMappings || !Object.prototype.hasOwnProperty.call(scope.folderMappings, DATA.id)) return false;
const folder = scope.folderMappings[DATA.id];
if (!folder || folder.id !== DATA.id || typeof scope.updateSidebarList !== 'function' || typeof scope.saveFolder !== 'function') return false;
folder.description = '';
scope.updateSidebarList();
scope.saveFolder();
return true;
})()""",
}


def _text(value: Any, limit: int = 5000) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise EagleError("Eagle 文件夹或图片编号无效。")
    return value


def _safe_id(value: Any) -> str:
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def _number(value: Any, fallback: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else fallback


def _reason(value: Any) -> str:
    annotation = _MARKER.sub("", _text(value)).strip()
    heading = "AI 参考理由："
    if heading in annotation:
        annotation = annotation.split(heading, 1)[1].lstrip()
        annotation = annotation.split("\n\n原始来源：", 1)[0].strip()
    return annotation


def _library_key(path: str) -> str:
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:20]


def _safe_url(value: Any) -> str:
    value = _text(value, 4000).strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return ""
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        cleaned = [(key, item) for key, item in pairs if key.lower() not in _SECRET_QUERY]
        return value if len(pairs) == len(cleaned) else urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(cleaned), parsed.fragment))
    except ValueError:
        return ""


def _source(url: str) -> str:
    hostname = urlsplit(url).hostname if url else ""
    for domain, label in (
        ("pinterest.com", "pinterest"), ("pin.it", "pinterest"), ("artstation.com", "artstation"),
        ("huaban.com", "huaban"), ("behance.net", "behance"), ("xiaohongshu.com", "xiaohongshu"),
        ("xhslink.com", "xiaohongshu"), ("weibo.com", "weibo"), ("weibo.cn", "weibo"),
        ("x.com", "x"), ("twitter.com", "x"), ("shotdeck.com", "shotdeck"), ("xinpianchang.com", "xinpianchang"),
    ):
        if hostname == domain or (hostname and hostname.endswith("." + domain)):
            return label
    return hostname or "eagle"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > _JSON_LIMIT:
            return None
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


@dataclass
class _Snapshot:
    path: str
    name: str
    key: str
    roots: list[dict[str, Any]]
    nodes: dict[str, dict[str, Any]]


class EagleCollections:
    def __init__(self, data_dir: Path, client: EagleClient | None = None):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.client = client if client is not None else EagleClient()
        self._owns_client = client is None
        self._metadata_path = self.data_dir / ".eagle-collections.json"

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _library(self, expected_key: str = "", *, required: bool = False, deadline: float | None = None) -> tuple[str, str, str]:
        if required and not expected_key:
            raise EagleError("请先刷新 Eagle 收藏页并提供当前素材库标识，再执行修改。")
        library = self.client._library(deadline=deadline)
        path = library["path"]
        key = _library_key(path)
        if expected_key and expected_key != key:
            raise EagleError("Eagle 素材库已切换；请刷新收藏页后重试，避免操作其他素材库。")
        name = _text(library.get("name"), 300) or Path(path).stem
        return path, name, key

    def _assert_path(self, expected_path: str, deadline: float | None = None) -> None:
        if self.client._library(deadline=deadline)["path"] != expected_path:
            raise EagleError("Eagle 素材库已切换；请刷新收藏页后重试。")

    def _snapshot(self, expected_key: str = "", *, required: bool = False, deadline: float | None = None) -> _Snapshot:
        path, name, key = self._library(expected_key, required=required, deadline=deadline)
        raw = self.client._request("GET", "/api/folder/list", deadline=deadline)
        if not isinstance(raw, list):
            raise EagleError("Eagle 文件夹列表格式不正确。")
        nodes: dict[str, dict[str, Any]] = {}

        def walk(values: list[Any], parent: str = "") -> list[dict[str, Any]]:
            result = []
            for value in values:
                if not isinstance(value, dict):
                    continue
                identifier = _safe_id(value.get("id"))
                if not identifier or identifier in nodes:
                    continue
                count = _number(value.get("imageCount"))
                node = {
                    "id": identifier, "name": _text(value.get("name"), 300),
                    "description": _text(value.get("description")), "parent_id": parent,
                    "image_count": count, "total_count": _number(value.get("descendantImageCount"), count),
                    "children": [], "cover_url": "",
                }
                nodes[identifier] = node
                children = value.get("children")
                node["children"] = walk(children if isinstance(children, list) else [], identifier)
                result.append(node)
            return result

        roots = walk(raw)
        self._assert_path(path, deadline=deadline)
        return _Snapshot(path, name, key, roots, nodes)

    @staticmethod
    def _descendants(node: dict[str, Any]) -> list[str]:
        result = [node["id"]]
        for child in node["children"]:
            result.extend(EagleCollections._descendants(child))
        return result

    def _states(self, library_path: str) -> list[tuple[Path, dict[str, Any]]]:
        result = []
        for path in sorted(self.data_dir.glob("*/eagle/state.json")):
            state = _read_json(path)
            if not state or not isinstance(state.get("library_path"), str):
                continue
            try:
                same = str(Path(state["library_path"]).expanduser().resolve()) == library_path
            except (OSError, ValueError):
                same = False
            if same:
                result.append((path, state))
        return result

    def _metadata(self, *, strict: bool = False) -> dict[str, Any]:
        if not self._metadata_path.exists():
            return {"version": 1, "libraries": {}}
        value = _read_json(self._metadata_path)
        if not value or value.get("version") != 1 or not isinstance(value.get("libraries"), dict):
            if strict:
                raise EagleError("收藏夹本地记录无法读取；为保留已有记录，已停止更新。")
            return {"version": 1, "libraries": {}}
        return value

    def _managed(self, snapshot: _Snapshot) -> list[str]:
        managed = []
        for _, state in self._states(snapshot.path):
            root = state.get("root_folder")
            identifier = _safe_id(root.get("id")) if isinstance(root, dict) else ""
            if identifier in snapshot.nodes:
                managed.append(identifier)
        library = self._metadata().get("libraries", {}).get(snapshot.key, {})
        ids = library.get("folder_ids", []) if isinstance(library, dict) else []
        if isinstance(ids, list):
            managed.extend(identifier for identifier in ids if _safe_id(identifier) and identifier in snapshot.nodes)
        return list(dict.fromkeys(managed))

    def _known(self, snapshot: _Snapshot) -> dict[str, dict[str, Any]]:
        known: dict[str, dict[str, Any]] = {}
        for path, state in self._states(snapshot.path):
            job = _read_json(path.parent.parent / "job.json")
            records = state.get("items")
            if not job or not isinstance(job.get("items"), list) or not isinstance(records, dict):
                continue
            source_items = {item.get("id"): item for item in job["items"] if isinstance(item, dict) and isinstance(item.get("id"), str)}
            for record in records.values():
                if not isinstance(record, dict) or not record.get("confirmed"):
                    continue
                identifier = _safe_id(record.get("eagle_item_id"))
                source_id = record.get("source_item_id")
                source_item = source_items.get(source_id) if isinstance(source_id, str) else None
                if identifier and isinstance(source_item, dict):
                    known[identifier] = source_item
        return known

    def _scan_items(self, snapshot: _Snapshot, folder_ids: list[str] | None = None) -> tuple[list[Any], bool]:
        # Eagle 4.0.0 treats offset as a page number, whereas some integrations
        # treat it as a record offset. One bounded request avoids that ambiguity.
        params: dict[str, Any] = {"limit": _MAX_ITEMS, "offset": 0, "orderBy": "-CREATEDATE"}
        if folder_ids is not None:
            params["folders"] = ",".join(folder_ids)
        self._assert_path(snapshot.path)
        rows = self.client._request("GET", "/api/item/list", params=params)
        if not isinstance(rows, list):
            raise EagleError("Eagle 图片列表格式不正确。")
        self._assert_path(snapshot.path)
        # A response of exactly the documented default page size can also mean
        # this Eagle version silently capped our requested limit. Be conservative
        # instead of calling an unverified 200-row response the complete library.
        truncated = len(rows) >= _MAX_ITEMS or len(rows) == _PAGE_SIZE
        return rows[:_MAX_ITEMS], truncated

    def _items(self, snapshot: _Snapshot, folder_ids: list[str]) -> tuple[list[dict[str, Any]], bool]:
        scope = set(folder_ids)
        found: dict[str, dict[str, Any]] = {}
        rows, truncated = self._scan_items(snapshot, folder_ids)
        for row in rows:
            if not isinstance(row, dict) or row.get("isDeleted") or _text(row.get("ext")).lower().lstrip(".") not in _IMAGE_EXTENSIONS:
                continue
            identifier = _safe_id(row.get("id"))
            membership = row.get("folders")
            if identifier and isinstance(membership, list) and scope.intersection(folder for folder in membership if isinstance(folder, str)):
                found.setdefault(identifier, {**row, "folders": [folder for folder in membership if _safe_id(folder)]})
        return list(found.values()), truncated

    @staticmethod
    def _media_url(identifier: str, key: str, thumbnail: bool) -> str:
        return f"/api/eagle/items/{identifier}/{'thumbnail' if thumbnail else 'image'}?library_key={key}"

    def _apply_images(self, snapshot: _Snapshot, node: dict[str, Any], items: list[dict[str, Any]], truncated: bool) -> None:
        own = [item for item in items if node["id"] in item.get("folders", [])]
        descendants = set(self._descendants(node))
        under = [item for item in items if descendants.intersection(item.get("folders", []))]
        if not truncated:
            node["image_count"] = len({item["id"] for item in own})
            node["total_count"] = len({item["id"] for item in under})
        node["cover_url"] = self._media_url(under[0]["id"], snapshot.key, True) if under else ""
        for child in node["children"]:
            self._apply_images(snapshot, child, items, truncated)

    def _normalize_item(self, row: dict[str, Any], snapshot: _Snapshot, known: dict[str, dict[str, Any]], preferred_ids: set[str]) -> dict[str, Any]:
        identifier = _identifier(row.get("id"))
        url = _safe_url(row.get("url"))
        raw_tags = row.get("tags")
        tags = list(dict.fromkeys(_text(tag, 160).strip() for tag in raw_tags if isinstance(tag, str) and tag.strip() and tag != "ReferenceHub" and not _TECHNICAL_TAG.fullmatch(tag))) if isinstance(raw_tags, list) else []
        folders = row.get("folders") if isinstance(row.get("folders"), list) else []
        candidates = [snapshot.nodes[folder] for folder in folders if isinstance(folder, str) and folder in preferred_ids and folder in snapshot.nodes]

        def depth(node):
            total = 0
            while node.get("parent_id") in snapshot.nodes:
                total += 1
                node = snapshot.nodes[node["parent_id"]]
            return total

        candidates.sort(key=depth, reverse=True)
        result = {
            "id": identifier, "eagle_item_id": identifier,
            "title": _text(row.get("name"), 500) or "未命名图片", "source": _source(url), "source_url": url,
            "width": _number(row.get("width")), "height": _number(row.get("height")),
            "local_url": self._media_url(identifier, snapshot.key, False),
            "thumbnail_url": self._media_url(identifier, snapshot.key, True),
            "category": candidates[0]["name"] if candidates else "Eagle 素材",
            "tags": tags, "palette": [], "reason": _reason(row.get("annotation")),
            "score": None, "starred": _number(row.get("star")) > 0, "analysis_status": "eagle",
        }
        analysis = known.get(identifier)
        if analysis:
            score = analysis.get("score")
            if isinstance(score, int) and not isinstance(score, bool) and 0 <= score <= 100:
                result["score"] = score
            palette = analysis.get("palette")
            if isinstance(palette, list):
                result["palette"] = list(dict.fromkeys(color.upper() for color in palette if isinstance(color, str) and _COLORS.fullmatch(color)))[:8]
            if analysis.get("analysis_status") in {"complete", "pending", "failed"}:
                result["analysis_status"] = analysis["analysis_status"]
        return result

    def overview(self) -> dict[str, Any]:
        snapshot = self._snapshot()
        managed = set(self._managed(snapshot))
        selected = []
        for identifier in snapshot.nodes:
            if identifier not in managed:
                continue
            parent = snapshot.nodes[identifier]["parent_id"]
            while parent and parent not in managed:
                parent = snapshot.nodes[parent]["parent_id"]
            if not parent:
                selected.append(snapshot.nodes[identifier])
        truncated = False
        for node in selected:
            rows, limited = self._items(snapshot, self._descendants(node))
            self._apply_images(snapshot, node, rows, limited)
            truncated = truncated or limited
        self._assert_path(snapshot.path)
        return {"library_name": snapshot.name, "library_key": snapshot.key, "collections": selected, "folders": snapshot.roots, "truncated": truncated}

    def search(self, query: str, library_key: str = "", limit: int = 60, offset: int = 0) -> dict[str, Any]:
        """Search native images across the current library, without saving reads.

        ``total`` covers only the scanned records. Reaching the scan cap or an
        ambiguous default-size response leaves ``truncated`` true.
        ``has_more`` refers only to pagination of the matches already found.
        """
        if not isinstance(query, str) or not query.strip() or len(query.strip()) > 200:
            raise EagleError("搜索关键词不能为空，且最多为 200 个字符。")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise EagleError("搜索每页数量必须为 1 到 200 的整数。")
        if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= 10000:
            raise EagleError("搜索分页起点必须为 0 到 10000 的整数。")
        query = query.strip()
        terms = query.casefold().split()
        snapshot = self._snapshot(library_key)
        found: dict[str, dict[str, Any]] = {}
        rows, truncated = self._scan_items(snapshot)
        scanned_count = len(rows)
        for row in rows:
            if not isinstance(row, dict) or row.get("isDeleted") or _text(row.get("ext")).lower().lstrip(".") not in _IMAGE_EXTENSIONS:
                continue
            identifier = _safe_id(row.get("id"))
            if not identifier:
                continue
            raw_folders = row.get("folders")
            folders = list(dict.fromkeys(folder for folder in raw_folders if _safe_id(folder))) if isinstance(raw_folders, list) else []
            if identifier in found:
                found[identifier]["folders"] = list(dict.fromkeys(found[identifier]["folders"] + folders))
            else:
                found[identifier] = {**row, "folders": folders}

        known = self._known(snapshot)
        preferred_ids = set(snapshot.nodes)
        matches = []
        for row in found.values():
            item = self._normalize_item(row, snapshot, known, preferred_ids)
            memberships = []
            for identifier in row["folders"]:
                node = snapshot.nodes.get(identifier)
                if node is None:
                    continue
                names = [node["name"]]
                parent = node["parent_id"]
                while parent:
                    ancestor = snapshot.nodes[parent]
                    names.append(ancestor["name"])
                    parent = ancestor["parent_id"]
                memberships.append({"id": identifier, "name": node["name"], "path": " / ".join(reversed(names))})
            item["memberships"] = memberships
            searchable = "\n".join([item["title"], *item["tags"], item["reason"], item["category"],
                                    *(membership["path"] for membership in memberships)]).casefold()
            if all(term in searchable for term in terms):
                matches.append(item)
        self._assert_path(snapshot.path)
        total = len(matches)
        return {"library_name": snapshot.name, "library_key": snapshot.key, "query": query,
                "items": matches[offset:offset + limit], "total": total, "offset": offset, "limit": limit,
                "has_more": offset + limit < total, "truncated": truncated, "scanned_count": scanned_count}

    @staticmethod
    def _visual_text_score(item: dict[str, Any], text: str, memberships: list[dict[str, Any]]) -> tuple[float, list[str]]:
        """Score optional words against user-editable Eagle metadata.

        Title and tags are deliberately weighted above the AI reason and folder
        path.  A matching term only contributes once, so a long annotation cannot
        drown out a concise title match.
        """
        terms = [term for term in re.split(r"\s+", text.casefold().strip()) if term]
        if not terms:
            return 0.0, []
        fields = [
            ("标题", _text(item.get("title")).casefold(), 1.0),
            ("标签", " ".join(item.get("tags", [])).casefold(), 0.88),
            ("备注", _text(item.get("reason")).casefold(), 0.72),
            ("合集路径", " ".join(_text(row.get("path")) for row in memberships).casefold(), 0.62),
            ("分类", _text(item.get("category")).casefold(), 0.62),
        ]
        score = 0.0
        reasons: list[str] = []
        for term in terms:
            hit = next(((label, weight) for label, value, weight in fields if term in value), None)
            if hit:
                score += hit[1]
                reasons.append(f"{hit[0]}命中：{term}")
        return score / len(terms), reasons

    @staticmethod
    def _visual_original_path(library_path: str, row: dict[str, Any]) -> Path | None:
        """Locate an original from a list row within its own Eagle directory.

        This avoids a separate item-info request for every scanned image while
        applying the same item ownership boundary as the public media route.
        """
        try:
            identifier = _identifier(row.get("id"))
            library = Path(library_path).resolve(strict=True)
            images = library / "images"
            item_dir = images / f"{identifier}.info"
            # A linked item directory could point to a different Eagle item,
            # even when its target remains inside the current library.
            if images.is_symlink() or item_dir.is_symlink() or not item_dir.is_dir():
                return None
            resolved_dir = item_dir.resolve(strict=True)
            if not resolved_dir.is_relative_to(library) or resolved_dir != item_dir:
                return None
            supplied = row.get("path") or row.get("filePath")
            if isinstance(supplied, str) and supplied:
                candidate = Path(supplied).expanduser()
            else:
                name = _text(row.get("name"), 500)
                extension = _text(row.get("ext")).lower().lstrip(".")
                if not name or Path(name).name != name or name in {".", ".."} or extension not in _IMAGE_EXTENSIONS:
                    return None
                candidate = item_dir / (name if name.lower().endswith("." + extension) else name + "." + extension)
                if not candidate.is_file():
                    alternatives = [path for path in item_dir.iterdir()
                                    if path.is_file() and path.suffix.lower().lstrip(".") == extension
                                    and "thumbnail" not in path.stem.lower()]
                    if len(alternatives) == 1:
                        candidate = alternatives[0]
            try:
                raw_exists = candidate.exists()
            except OSError:
                raw_exists = False
            if not raw_exists:
                candidate = Path(unquote(str(candidate)))
            resolved = candidate.resolve(strict=True)
            if not resolved.is_relative_to(resolved_dir) or not resolved.is_file() or resolved.suffix.lower().lstrip(".") not in _IMAGE_EXTENSIONS:
                return None
            return resolved
        except (EagleError, OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _visual_thumbnail_path(original: Path) -> Path | None:
        """Use an existing native thumbnail from this item's own directory."""
        try:
            item_dir = original.parent
            def candidates():
                # The usual filename resolves immediately, without listing all
                # 2,000 item directories on every search.
                for extension in ("png", "jpg", "jpeg", "webp"):
                    yield item_dir / (original.stem + "_thumbnail." + extension)
                yield from sorted(path for path in item_dir.iterdir()
                                  if "thumbnail" in path.stem.lower()
                                  and path.suffix.lower().lstrip(".") in _IMAGE_EXTENSIONS)

            for path in candidates():
                if not path.is_file():
                    continue
                resolved = path.resolve(strict=True)
                if resolved.is_relative_to(item_dir) and resolved != original:
                    return resolved
        except (OSError, ValueError, RuntimeError):
            pass
        return None

    def visual_search(
        self,
        image_path: str | Path | None = None,
        text: str = "",
        library_key: str = "",
        limit: int = 60,
        offset: int = 0,
        image_paths: list[str | Path] | None = None,
    ) -> dict[str, Any]:
        """Recall Eagle images by Pillow features and optional metadata text.

        This is intentionally a bounded, read-only scan.  It provides the
        interface consumed by the first visual-search API; a later SQLite index
        can replace the scan while preserving this response shape. Multiple
        query images share one candidate scan and use their mean similarity.
        """
        if image_paths is not None and image_path is not None:
            raise EagleError("image_path 与 image_paths 不能同时提供。")
        if image_paths is not None and (not isinstance(image_paths, list) or not 1 <= len(image_paths) <= 4):
            raise EagleError("请提供 1 到 4 张查询图片。")
        query_paths = list(image_paths) if image_paths is not None else ([image_path] if image_path is not None else [])
        if not query_paths and (not isinstance(text, str) or not text.strip()):
            raise EagleError("请上传图片或填写搜索描述。")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise EagleError("搜索每页数量必须为 1 到 200 的整数。")
        if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= 10000:
            raise EagleError("搜索分页起点必须为 0 到 10000 的整数。")
        if not isinstance(text, str) or len(text.strip()) > 200:
            raise EagleError("搜索描述不能为空，且最多为 200 个字符。")

        try:
            from image_features import ImageInputError, extract_features, similarity
            query_features = [extract_features(path) for path in query_paths]
        except ImageInputError as exc:
            raise EagleError(str(exc)) from None

        snapshot = self._snapshot(library_key)
        found: dict[str, dict[str, Any]] = {}
        rows, truncated = self._scan_items(snapshot)
        scanned_count = len(rows)
        for row in rows:
            if not isinstance(row, dict) or row.get("isDeleted") or _text(row.get("ext")).lower().lstrip(".") not in _IMAGE_EXTENSIONS:
                continue
            identifier = _safe_id(row.get("id"))
            if not identifier:
                continue
            raw_folders = row.get("folders")
            folders = list(dict.fromkeys(folder for folder in raw_folders if _safe_id(folder))) if isinstance(raw_folders, list) else []
            if identifier in found:
                found[identifier]["folders"] = list(dict.fromkeys(found[identifier]["folders"] + folders))
            else:
                found[identifier] = {**row, "folders": folders}

        known = self._known(snapshot)
        preferred_ids = set(snapshot.nodes)
        matches: list[dict[str, Any]] = []
        visual_count = 0
        thumbnail_count = 0
        processed_count = 0
        comparison_deadline = time.monotonic() + _VISUAL_COMPARE_SECONDS if query_features else None
        for row in found.values():
            # The first comparison is always attempted. Subsequent candidates
            # stop at the budget so cold searches remain responsive; metadata
            # has already been scanned, giving a truthful candidate denominator.
            if comparison_deadline is not None and processed_count and time.monotonic() >= comparison_deadline:
                break
            processed_count += 1
            item = self._normalize_item(row, snapshot, known, preferred_ids)
            memberships: list[dict[str, Any]] = []
            for identifier in row["folders"]:
                node = snapshot.nodes.get(identifier)
                if node is None:
                    continue
                names = [node["name"]]
                parent = node["parent_id"]
                while parent and parent in snapshot.nodes:
                    ancestor = snapshot.nodes[parent]
                    names.append(ancestor["name"])
                    parent = ancestor["parent_id"]
                memberships.append({"id": identifier, "name": node["name"], "path": " / ".join(reversed(names))})
            item["memberships"] = memberships
            text_score, reasons = self._visual_text_score(item, text, memberships)
            visual_score = 0.0
            per_image_scores: list[float] = []
            if query_features:
                candidate_path = self._visual_original_path(snapshot.path, row)
                if candidate_path is None:
                    continue
                thumbnail_path = self._visual_thumbnail_path(candidate_path)
                try:
                    if thumbnail_path is not None:
                        try:
                            features = extract_features(thumbnail_path, original_path=candidate_path)
                            thumbnail_count += 1
                        except ImageInputError:
                            features = extract_features(candidate_path)
                    else:
                        features = extract_features(candidate_path)
                    per_image_scores = [similarity(query, features) for query in query_features]
                    visual_score = sum(per_image_scores) / len(per_image_scores)
                except ImageInputError:
                    # Missing or corrupt originals have no visual score. They
                    # must not appear as apparent low-similarity search results.
                    continue
                visual_count += 1
            if query_features and text.strip():
                score = 0.70 * visual_score + 0.30 * text_score
            elif query_features:
                score = visual_score
            else:
                score = text_score
                if score <= 0:
                    continue
            if visual_score >= 0.86:
                reasons.insert(0, "图片高度相似")
            elif visual_score >= 0.65:
                reasons.insert(0, "图片视觉相似")
            item["similarity_score"] = round(float(score), 4)
            item["visual_score"] = round(float(visual_score), 4)
            item["text_score"] = round(float(text_score), 4)
            if query_features:
                item["per_image_scores"] = [round(float(value), 4) for value in per_image_scores]
            item["match_reasons"] = reasons[:8]
            matches.append(item)
        self._assert_path(snapshot.path)
        matches.sort(key=lambda value: (-value["similarity_score"], value.get("title", "").casefold(), value["id"]))
        total = len(matches)
        unprocessed_count = len(found) - processed_count
        return {
            "library_name": snapshot.name,
            "library_key": snapshot.key,
            "query": text.strip(),
            "items": matches[offset:offset + limit],
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + limit < total,
            "truncated": truncated or unprocessed_count > 0,
            "scanned_count": scanned_count,
            "candidate_count": len(found),
            "visual_count": visual_count,
            "thumbnail_count": thumbnail_count,
            "original_count": visual_count - thumbnail_count,
            "skipped_count": processed_count - visual_count if query_features else 0,
            "unprocessed_count": unprocessed_count,
            "mode": "image_text" if query_features and text.strip() else ("image" if query_features else "text"),
            "query_image_count": len(query_features),
        }

    def detail(self, folder_id: str, library_key: str = "") -> dict[str, Any]:
        identifier = _identifier(folder_id)
        snapshot = self._snapshot(expected_key=library_key)
        if identifier not in snapshot.nodes:
            raise EagleError("这个 Eagle 文件夹已不存在；请刷新收藏页。")
        node = snapshot.nodes[identifier]
        descendants = self._descendants(node)
        rows, truncated = self._items(snapshot, descendants)
        self._apply_images(snapshot, node, rows, truncated)
        ancestors = []
        parent = node["parent_id"]
        while parent:
            ancestor = snapshot.nodes[parent]
            ancestors.append({**ancestor, "children": []})
            parent = ancestor["parent_id"]
        ancestors.reverse()
        known = self._known(snapshot)
        items = [self._normalize_item(row, snapshot, known, set(descendants)) for row in rows]
        self._assert_path(snapshot.path)
        return {"library_name": snapshot.name, "library_key": snapshot.key, "folder": node,
                "ancestors": ancestors, "children": node["children"], "items": items, "truncated": truncated}

    @contextmanager
    def _metadata_lock(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with (self.data_dir / ".eagle-collections.lock").open("a+b") as lock:
            lock_file(lock)
            try:
                yield
            finally:
                unlock_file(lock)

    def register(self, folder_id: str, library_key: str = "") -> dict[str, Any]:
        """Register an explicitly selected/imported/created folder, never on reads."""
        identifier = _identifier(folder_id)
        snapshot = self._snapshot(library_key)
        if identifier not in snapshot.nodes:
            raise EagleError("这个 Eagle 文件夹已不存在；请刷新收藏页。")
        try:
            with self._metadata_lock():
                self._assert_path(snapshot.path)
                metadata = self._metadata(strict=True)
                library = metadata["libraries"].setdefault(snapshot.key, {"folder_ids": []})
                if not isinstance(library, dict) or not isinstance(library.get("folder_ids"), list):
                    raise EagleError("收藏夹本地记录格式不正确，已停止更新。")
                library["folder_ids"] = list(dict.fromkeys([identifier for identifier in library["folder_ids"] if _safe_id(identifier)] + [identifier]))
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.data_dir, prefix=".collections-", suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    json.dump(metadata, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    temporary.replace(self._metadata_path)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            raise EagleError("收藏夹本地记录无法保存；Eagle 中的数据已保留，请检查目录权限。") from None
        return snapshot.nodes[identifier]

    def resolve_target(self, folder_id: str, subfolder_id: str = "", library_key: str = "") -> dict[str, str]:
        snapshot = self._snapshot(library_key)
        if not folder_id:
            if subfolder_id:
                raise EagleError("请选择收藏夹后再选择子文件夹。")
            return {"library_path": snapshot.path, "library_key": snapshot.key, "folder_id": "", "subfolder_id": ""}
        identifier = _identifier(folder_id)
        if identifier not in snapshot.nodes:
            raise EagleError("所选 Eagle 收藏夹已不存在；请刷新后重新选择。")
        if subfolder_id:
            child = _identifier(subfolder_id)
            if child not in self._descendants(snapshot.nodes[identifier])[1:]:
                raise EagleError("所选子文件夹不属于这个收藏夹；请重新选择。")
        return {"library_path": snapshot.path, "library_key": snapshot.key, "folder_id": identifier, "subfolder_id": subfolder_id}

    @staticmethod
    def _name(name: Any) -> str:
        if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(char in name for char in ("\x00", "\r", "\n")):
            raise EagleError("文件夹名称应为 1 到 200 字的有效文本。")
        return name.strip()

    @staticmethod
    def _description(description: Any) -> str:
        if not isinstance(description, str) or len(description) > 10000 or "\x00" in description:
            raise EagleError("文件夹描述应为 10000 字以内的文本。")
        return description

    def create(self, name: str, description: str = "", parent_id: str = "", library_key: str = "") -> dict[str, Any]:
        name, description = self._name(name), self._description(description)
        snapshot = self._snapshot(library_key, required=True)
        payload = {"folderName": name}
        if parent_id:
            parent = _identifier(parent_id)
            if parent not in snapshot.nodes:
                raise EagleError("父文件夹已不存在；请刷新后重新选择。")
            payload["parent"] = parent
        if any(node["name"] == name and node["parent_id"] == parent_id for node in snapshot.nodes.values()):
            raise EagleError("同一父文件夹下已有同名收藏夹；请选择已有收藏夹或换一个名称。")
        self._assert_path(snapshot.path)
        result = self.client._request("POST", "/api/folder/create", json=payload)
        identifier = _safe_id(result.get("id")) if isinstance(result, dict) else ""
        if not identifier:
            raise EagleError("Eagle 未返回新文件夹编号；请先在 Eagle 检查创建结果，避免重复创建。")
        self._assert_path(snapshot.path)
        if description:
            self.client._request("POST", "/api/folder/update", json={"folderId": identifier, "newDescription": description})
        current = self._snapshot(library_key, required=True)
        if identifier not in current.nodes:
            raise EagleError("新文件夹尚未在 Eagle 列表中确认；请刷新检查，避免重复创建。")
        created = current.nodes[identifier]
        if created["name"] != name or created["parent_id"] != parent_id or created["description"] != description:
            raise EagleError("Eagle 尚未确认新文件夹的名称、位置或描述；请刷新检查，避免重复创建。")
        self.register(identifier, library_key=snapshot.key)
        return current.nodes[identifier]

    def update(self, folder_id: str, name: str | None = None, description: str | None = None, library_key: str = "") -> dict[str, Any]:
        identifier = _identifier(folder_id)
        snapshot = self._snapshot(library_key, required=True)
        if identifier not in snapshot.nodes:
            raise EagleError("这个 Eagle 文件夹已不存在；请刷新收藏页。")
        payload: dict[str, Any] = {"folderId": identifier}
        if name is not None:
            payload["newName"] = self._name(name)
        if description is not None:
            payload["newDescription"] = self._description(description)
        if len(payload) > 1:
            self._assert_path(snapshot.path)
            self.client._request("POST", "/api/folder/update", json=payload)
        current = self._snapshot(library_key, required=True)
        if identifier not in current.nodes:
            raise EagleError("文件夹修改尚未在 Eagle 列表中确认；请刷新检查。")
        node = current.nodes[identifier]
        if description == "" and node["description"] != "":
            self._clear_falsy("folder", identifier, snapshot)
            current = self._confirm_clear("folder", identifier, snapshot)
            node = current.nodes[identifier]
        if (name is not None and node["name"] != payload["newName"]) or (description is not None and node["description"] != payload["newDescription"]):
            raise EagleError("Eagle 尚未确认文件夹名称或描述的修改；请刷新后检查。")
        return current.nodes[identifier]

    def _item_info(self, item_id: str, snapshot: _Snapshot, deadline: float | None = None) -> dict[str, Any]:
        self._assert_path(snapshot.path, deadline=deadline)
        row = self.client._request("GET", "/api/item/info", params={"id": item_id}, deadline=deadline)
        self._assert_path(snapshot.path, deadline=deadline)
        if not isinstance(row, dict) or row.get("id") != item_id or row.get("isDeleted") or _text(row.get("ext")).lower().lstrip(".") not in _IMAGE_EXTENSIONS:
            raise EagleError("这张 Eagle 图片不存在、已删除或不是支持的图片类型。")
        return row

    def star(self, item_id: str, starred: bool, library_key: str = "") -> dict[str, Any]:
        identifier = _identifier(item_id)
        if not isinstance(starred, bool):
            raise EagleError("标星状态应为开启或关闭。")
        snapshot = self._snapshot(library_key, required=True)
        row = self._item_info(identifier, snapshot)
        old = _number(row.get("star"))
        rating = old if starred and 1 <= old <= 5 else (1 if starred else 0)
        self._assert_path(snapshot.path)
        self.client._request("POST", "/api/item/update", json={"id": identifier, "star": rating})
        current = self._item_info(identifier, snapshot)
        if not starred and (type(current.get("star")) is not int or current["star"] != 0):
            self._clear_falsy("item", identifier, snapshot)
            current = self._confirm_clear("item", identifier, snapshot)
        actual = _number(current.get("star")) > 0
        if actual != starred:
            raise EagleError("Eagle 尚未确认标星修改；请刷新图片后检查。")
        self._last_starred_meta = {
            "title": _text(current.get("name"), 120),
            "tags": [t for t in (current.get("tags") or []) if isinstance(t, str)][:8],
        }
        return {"id": identifier, "eagle_item_id": identifier, "starred": actual}

    def _clear_falsy(self, kind: str, identifier: str, snapshot: _Snapshot) -> None:
        if kind not in _CLEAR_LEGACY_TEMPLATES:
            raise EagleError(_CLEAR_UNAVAILABLE)
        identifier = _identifier(identifier)
        self._assert_path(snapshot.path)
        # A direct read-only probe retains the HTTP 404 distinction which the
        # common EagleClient error intentionally hides from public messages.
        try:
            response = self.client.client.get("/api/v2/app/info", timeout=min(self.client.timeout, 1.0))
            if response.status_code == 404:
                v2_available = False
            else:
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, dict) or body.get("status") != "success" or not isinstance(body.get("data"), dict):
                    raise EagleError(_CLEAR_UNAVAILABLE)
                v2_available = True
        except (httpx.HTTPError, ValueError):
            raise EagleError(_CLEAR_UNAVAILABLE) from None
        self._assert_path(snapshot.path)
        if v2_available:
            payload = {"id": identifier, "description": ""} if kind == "folder" else {"id": identifier, "star": 0}
            self.client._request("POST", f"/api/v2/{kind}/update", json=payload)
            self._assert_path(snapshot.path)
            return
        app = self.client._request("GET", "/api/application/info")
        if not isinstance(app, dict) or app.get("version") != "4.0.0" or app.get("buildVersion") not in ("20240821", 20240821):
            raise EagleError(_CLEAR_UNAVAILABLE)
        self._assert_path(snapshot.path)
        data = json.dumps({"library_path": snapshot.path, "id": identifier}, ensure_ascii=True, separators=(",", ":"))
        script = _CLEAR_LEGACY_TEMPLATES[kind].replace("__DATA__", data)
        self.client._request("POST", "/api/script/inject", json={"script": script})
        self._assert_path(snapshot.path)

    def _confirm_clear(self, kind: str, identifier: str, snapshot: _Snapshot) -> Any:
        deadline = time.monotonic() + _CLEAR_CONFIRM_SECONDS
        while time.monotonic() < deadline:
            if kind == "folder":
                current = self._snapshot(snapshot.key, required=True, deadline=deadline)
                node = current.nodes.get(identifier)
                cleared = node is not None and node["description"] == ""
            else:
                current = self._item_info(identifier, snapshot, deadline=deadline)
                cleared = type(current.get("star")) is int and current["star"] == 0
            if cleared and time.monotonic() <= deadline:
                return current
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(0.05, remaining))
        raise EagleError("Eagle 尚未确认清除操作；请在 Eagle 界面操作，或更新 Eagle 后重试。")

    def media_path(self, item_id: str, thumbnail: bool = True, library_key: str = "") -> Path:
        identifier = _identifier(item_id)
        path, name, key = self._library(library_key)
        snapshot = _Snapshot(path, name, key, [], {})
        row = self._item_info(identifier, snapshot)
        library = Path(snapshot.path).resolve()
        images = (library / "images").resolve()
        item_dir = (images / f"{identifier}.info").resolve()
        if not images.is_relative_to(library) or not item_dir.is_relative_to(images):
            raise EagleError("Eagle 图片文件不在当前素材库中，已拒绝读取。")
        if thumbnail:
            value = self.client._request("GET", "/api/item/thumbnail", params={"id": identifier})
            self._assert_path(snapshot.path)
            if isinstance(value, dict):
                value = value.get("path")
            if not isinstance(value, str) or not value:
                raise EagleError("Eagle 缩略图暂不可用；请在 Eagle 中检查这张图片。")
            candidate = Path(value)
        else:
            supplied = row.get("path") or row.get("filePath")
            if isinstance(supplied, str) and supplied:
                candidate = Path(supplied)
            else:
                name = _text(row.get("name"), 500)
                if not name or Path(name).name != name or name in {".", ".."}:
                    raise EagleError("Eagle 图片文件名无效，已拒绝读取。")
                extension = _text(row.get("ext")).lower().lstrip(".")
                filename = name if name.lower().endswith("." + extension) else name + "." + extension
                candidate = item_dir / filename
                if not candidate.is_file() and item_dir.is_dir():
                    alternatives = [path for path in item_dir.iterdir() if path.suffix.lower().lstrip(".") == extension and "thumbnail" not in path.stem.lower() and path.is_file()]
                    if len(alternatives) == 1:
                        candidate = alternatives[0]
        try:
            raw_exists = candidate.exists()
        except OSError:
            # Eagle percent-encodes names; an encoded Chinese name can exceed
            # the filesystem's component limit while the real name is valid.
            raw_exists = False
        if not raw_exists:
            candidate = Path(unquote(str(candidate)))
        try:
            resolved = candidate.resolve(strict=True)
            if not resolved.is_relative_to(item_dir) or not resolved.is_file() or resolved.suffix.lower().lstrip(".") not in _IMAGE_EXTENSIONS:
                raise EagleError("Eagle 图片路径不属于当前图片目录，已拒绝读取。")
            with Image.open(resolved) as image:
                if image.format not in _IMAGE_FORMATS:
                    raise EagleError("Eagle 返回的文件不是支持的图片。")
        except (OSError, ValueError):
            raise EagleError("Eagle 图片文件暂不可读取；请在 Eagle 中检查原图和缩略图。") from None
        self._assert_path(snapshot.path)
        return resolved
