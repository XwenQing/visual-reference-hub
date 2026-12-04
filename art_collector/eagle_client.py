from __future__ import annotations
import os
import time
from pathlib import Path
from urllib.parse import urlparse
import httpx


class ForbiddenEndpointError(ValueError):
    pass


class EagleError(RuntimeError):
    pass


class ImportVerificationError(EagleError):
    def __init__(self, verification):
        self.verification = verification
        super().__init__("Post-import verification failed")


def flatten_folders(folders):
    result = []
    for folder in folders:
        result.append(folder)
        result.extend(flatten_folders(folder.get("children", [])))
    return result


def item_matches_queue(item, entry):
    return (entry["folder_id"] in item.get("folders", [])
            and item.get("url", item.get("website", "")) == entry["source_url"]
            and item.get("annotation", "") == entry["annotation"]
            and set(entry["tags"]).issubset(item.get("tags", [])))


class EagleClient:
    def __init__(self, base_url="http://localhost:41595", client=None, verify_timeout=15.0, poll_interval=0.5):
        if base_url.rstrip("/") not in ("http://localhost:41595", "http://127.0.0.1:41595"):
            raise ValueError("Eagle must be local localhost:41595")
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=15, trust_env=False)
        self.verify_timeout = max(0.0, float(verify_timeout))
        self.poll_interval = max(0.05, float(poll_interval))

    def request(self, path, method="GET", payload=None, params=None):
        if "addfromurl" in path.lower():
            raise ForbiddenEndpointError("URL imports forbidden; use local files")
        allowed = {"/api/application/info", "/api/folder/list", "/api/item/list", "/api/item/addFromPath", "/api/item/addFromPaths", "/api/folder/create"}
        if path not in allowed:
            raise ForbiddenEndpointError("Endpoint not allowed")
        query = dict(params or {})
        body = dict(payload or {})
        token = os.environ.get("EAGLE_API_TOKEN")
        if token:
            (query if method == "GET" else body)["token"] = token
        try:
            response = self.client.request(method, self.base_url + path, params=query, json=body if method != "GET" else None)
            response.raise_for_status()
            result = response.json()
            if result.get("status") != "success":
                raise EagleError("Eagle returned unsuccessful status")
            return result.get("data")
        except (httpx.HTTPError, ValueError) as error:
            # Do not expose request URLs, which can contain the runtime token.
            raise EagleError("Eagle unavailable or invalid response") from None

    def healthcheck(self):
        try:
            info = self.request("/api/application/info") or {}
            safe_info = {
                k: info.get(k)
                for k in ("version", "prereleaseVersion", "buildVersion", "platform")
                if k in info
            }
            return {"online": True, "application": safe_info}
        except EagleError:
            return {"online": False}

    def list_folders(self):
        return self.request("/api/folder/list") or []

    def list_items(self, folder_ids=None):
        items, offset, page_size = [], 0, 100
        while True:
            params = {"limit": page_size, "offset": offset}
            if folder_ids:
                params["folders"] = ",".join(folder_ids)
            page = self.request("/api/item/list", params=params) or []
            if not isinstance(page, list):
                raise EagleError("Eagle item response must be an array")
            items.extend(page)
            if len(page) < page_size:
                return items
            offset += len(page)

    @staticmethod
    def _check_item(item):
        folder_id = item.get("folderId")
        folders = item.get("folders")
        if not folder_id and folders and all(isinstance(f, str) and f for f in folders):
            folder_id = folders[0]
        if not isinstance(folder_id, str) or not folder_id:
            raise ValueError("Explicit destination folder required")
        path = Path(item.get("path", ""))
        if not path.is_file() or not path.is_absolute():
            raise ValueError("Existing absolute local path required")
        clean = {k: v for k, v in item.items() if k != "folders"}
        clean["folderId"] = folder_id
        return clean

    def add_from_path(self, item):
        return self.request("/api/item/addFromPath", "POST", self._check_item(item))

    def add_from_paths(self, items):
        if not items:
            return []
        grouped = {}
        for raw in items:
            clean = self._check_item(raw)
            fid = clean.pop("folderId")
            grouped.setdefault(fid, []).append(clean)
        results = []
        for fid, batch in grouped.items():
            res = self.request("/api/item/addFromPaths", "POST", {"items": batch, "folderId": fid})
            if isinstance(res, list):
                results.extend(res)
            elif res is not None:
                results.append(res)
        return results

    @staticmethod
    def _unique_item_count(items):
        ids = {item.get("id") for item in items if isinstance(item, dict) and item.get("id")}
        return len(ids) if ids or not items else len(items)

    def counts(self, folder_ids=None):
        folders = flatten_folders(self.list_folders())
        by_id = {f["id"]: f for f in folders if isinstance(f, dict) and f.get("id")}
        targets = list(dict.fromkeys(f for f in (folder_ids or []) if f)) if folder_ids is not None else list(by_id)
        result = {}
        missing = []
        for fid in targets:
            meta = by_id.get(fid)
            if meta is not None and meta.get("imageCount") is not None:
                result[fid] = int(meta["imageCount"])
            else:
                missing.append(fid)
        for fid in missing:
            try:
                result[fid] = self._unique_item_count(self.list_items([fid]))
            except EagleError:
                result[fid] = 0
        return result

    def verify_import_counts(self, before, expected, queue_ids=None, expected_metadata=None):
        deadline = time.monotonic() + self.verify_timeout
        while True:
            folders_meta = {f["id"]: f for f in flatten_folders(self.list_folders()) if isinstance(f, dict) and f.get("id")}
            after = {}
            ids, found, item_details = [], set(), []
            for folder in expected:
                items = self.list_items([folder])
                meta = folders_meta.get(folder)
                if meta is not None and meta.get("imageCount") is not None:
                    after[folder] = int(meta["imageCount"])
                else:
                    after[folder] = self._unique_item_count(items)
                for item in items:
                    for queue_id in queue_ids or []:
                        if "ac_queue:" + queue_id in item.get("tags", []):
                            if queue_id in found:
                                item_details.append("Multiple items share queue marker " + queue_id)
                            found.add(queue_id)
                            ids.append(item["id"])
                            metadata = (expected_metadata or {}).get(queue_id)
                            if metadata and not item_matches_queue(item, metadata):
                                item_details.append("Imported metadata mismatch for " + queue_id)
            actual = {f: after.get(f, 0) - before.get(f, 0) for f in expected}
            details = ["%s: expected %+d, actual %+d" % (f, n, actual[f]) for f, n in expected.items() if n != actual[f]] + item_details
            for q in queue_ids or []:
                if q not in found:
                    details.append("Missing imported queue item " + q)
            result = {"pre_import_counts_by_folder": {f: before.get(f, 0) for f in expected}, "expected_delta_by_folder": expected, "post_import_counts_by_folder": {f: after.get(f, 0) for f in expected}, "actual_delta_by_folder": actual, "verified_item_ids": sorted(set(ids)), "count_mismatch_detected": bool(details), "mismatch_details": details}
            if not details:
                return result
            if time.monotonic() >= deadline:
                raise ImportVerificationError(result)
            time.sleep(min(self.poll_interval, max(0.01, deadline - time.monotonic())))

    def init_eagle_folders(self, template, dry_run=False):
        roots = self.list_folders()
        matches = [f for f in flatten_folders(roots) if f.get("name") == template["root_folder"]["name"]]
        if len(matches) > 1:
            raise EagleError("Multiple matching root folders; resolve ambiguity in Eagle")
        root = matches[0] if matches else None
        operations = []
        if root is None:
            operations.append({"create": template["root_folder"]["name"], "parent": None})
            if not dry_run:
                root = self.request("/api/folder/create", "POST", {"folderName": template["root_folder"]["name"]})
        root_id = root["id"] if root else None
        children = root.get("children", []) if root else []
        mapping = {}
        for target in template["folders"]:
            found = [f for f in children if f.get("name") == target["name"]]
            if len(found) > 1:
                raise EagleError("Duplicate child folder " + target["name"])
            folder = found[0] if found else None
            if folder is None:
                operations.append({"create": target["name"], "parent": root_id})
                if not dry_run:
                    folder = self.request("/api/folder/create", "POST", {"folderName": target["name"], "parent": root_id})
            mapping[target["code"]] = folder["id"] if folder else None
        return {"dry_run": dry_run, "root_folder_id": root_id, "root_name": template["root_folder"]["name"], "folders": mapping, "operations": operations}


def init_eagle_folders(client, template, dry_run=False):
    return client.init_eagle_folders(template, dry_run)
