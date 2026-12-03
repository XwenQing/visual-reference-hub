"""Explicit, idempotent imports into the currently open local Eagle library."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from file_lock import lock_file, unlock_file
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Callable
from zoneinfo import ZoneInfo

import httpx


class EagleError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def _save(path: Path, state: dict) -> None:
    state["updated_at"] = _now()
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    if os.name == 'nt':
        return  # The file was flushed; Windows does not expose POSIX directory fsync.
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _locked(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "sync.lock").open("a+b") as lock:
        try:
            lock_file(lock, blocking=False)
        except BlockingIOError:
            raise EagleError("这个参考集正在同步到 Eagle，请等待当前同步结束。") from None
        try:
            yield
        finally:
            unlock_file(lock)


def default_folder_name(job: dict) -> str:
    title = str(job.get("title") or (job.get("plan") or {}).get("title") or job.get("brief") or "参考图")
    title = re.sub(r"[\s/\\]+", " ", title).strip()[:28]
    date = str(job.get("created_at") or _now())[:10]
    return f"{title} · {date} · {str(job['id'])[:8]}"


def marker(sha256: str) -> str:
    return f"[ReferenceHub-SHA256:{sha256}]"


def _payload(job: dict, item: dict, sha256: str, folder_id: str, path: Path) -> dict:
    category = str(item.get("category") or "待分类")
    source = str(item.get("source") or "未知来源")
    tags = [f"ReferenceHub:{job['id']}", "ReferenceHub", category, source]
    tags.extend(str(tag) for tag in item.get("tags", []) if isinstance(tag, str) and tag.strip())
    annotation = "需求：\n" + str(job.get("brief") or "")
    if item.get("reason"):
        annotation += "\n\nAI 参考理由：\n" + str(item["reason"])
    if item.get("source_url"):
        annotation += "\n\n原始来源：" + str(item["source_url"])
    annotation += "\n\n" + marker(sha256)
    return {
        "path": str(path), "name": str(item.get("title") or path.stem),
        "website": str(item.get("source_url") or ""), "annotation": annotation,
        "tags": list(dict.fromkeys(tags)), "folderId": folder_id,
    }


class EagleClient:
    BASE_URL = "http://127.0.0.1:41595"

    def __init__(self, timeout: float = 10, wait_timeout: float = 45, poll_interval: float = 0.75, *, transport=None):
        self.timeout = max(0.05, min(15, float(timeout)))
        self.wait_timeout = max(0.05, min(45, float(wait_timeout)))
        self.poll_interval = max(0.01, min(2, float(poll_interval)))
        self.client = httpx.Client(base_url=self.BASE_URL, timeout=self.timeout, trust_env=False, follow_redirects=False, transport=transport)

    def close(self) -> None:
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _request(self, method: str, endpoint: str, *, deadline: float | None = None, **kwargs):
        timeout = self.timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise EagleError("等待 Eagle 确认已超时，原始图片和同步记录已保留。")
            timeout = min(timeout, remaining)
        try:
            response = self.client.request(method, endpoint, timeout=timeout, **kwargs)
            response.raise_for_status()
            result = response.json()
        except httpx.TimeoutException:
            raise EagleError("Eagle 本机 API 请求超时；提交结果可能尚未确认，原始文件已保留。") from None
        except httpx.HTTPError:
            raise EagleError("无法连接 Eagle 本机 API。请确认 Eagle 已打开并载入素材库。") from None
        except ValueError:
            raise EagleError("Eagle API 返回了无法解析的结果，请在 Eagle 中检查当前状态。") from None
        if not isinstance(result, dict) or result.get("status") != "success":
            raise EagleError("Eagle API 没有确认请求成功，请检查 Eagle 后再查看同步状态。")
        return result.get("data")

    def _library(self, deadline: float | None = None) -> dict:
        data = self._request("GET", "/api/library/info", deadline=deadline)
        library = data.get("library") if isinstance(data, dict) else None
        if not isinstance(library, dict) or not library.get("path"):
            raise EagleError("Eagle 没有返回当前素材库路径，请先打开素材库。")
        return {"path": str(Path(str(library["path"])).expanduser().resolve()), "name": str(library.get("name") or "")}

    def status(self) -> dict:
        try:
            app = self._request("GET", "/api/application/info")
            library = self._library()
            # application/info includes preferences and API tokens; expose no such data.
            application = {key: app.get(key) for key in ("version", "buildVersion", "platform") if isinstance(app, dict) and key in app}
            return {"connected": True, "application": application, "library": library, "library_path": library["path"]}
        except EagleError as exc:
            return {"connected": False, "error": str(exc)}

    def _assert_library(self, expected: str, deadline: float) -> None:
        if self._library(deadline)["path"] != expected:
            raise EagleError("当前 Eagle 素材库与首次同步的目标不同。请切回原素材库后继续，避免图片写入错误素材库。")

    def _folders(self, deadline: float) -> list[dict]:
        data = self._request("GET", "/api/folder/list", deadline=deadline)
        if not isinstance(data, list):
            raise EagleError("Eagle 文件夹列表格式不正确。")
        flattened = []

        def walk(nodes, parent=""):
            for node in nodes:
                if isinstance(node, dict) and node.get("id"):
                    flattened.append({"id": str(node["id"]), "name": str(node.get("name") or ""), "parent": parent})
                    walk(node.get("children") or [], str(node["id"]))

        walk(data)
        return flattened

    def _target_folders(self, root_id: str, subfolder_id: str, deadline: float) -> tuple[dict, dict | None]:
        folders = {folder["id"]: folder for folder in self._folders(deadline)}
        root = folders.get(root_id)
        if not root:
            raise EagleError("选定的 Eagle 合集不存在，请重新读取当前素材库的合集列表。")
        subfolder = folders.get(subfolder_id) if subfolder_id else None
        if subfolder_id:
            if not subfolder:
                raise EagleError("选定的 Eagle 子合集不存在，请重新读取合集列表。")
            parent = subfolder.get("parent", "")
            visited = {subfolder_id}
            while parent and parent != root_id and parent not in visited:
                visited.add(parent)
                parent = folders.get(parent, {}).get("parent", "")
            if parent != root_id or subfolder_id == root_id:
                raise EagleError("选定的子合集不属于当前合集，请选择该合集中的子合集。")
        return root, subfolder

    def _ensure_folder(self, node: dict, state: dict, state_path: Path, deadline: float, *, reuse_child: bool = False) -> str:
        if node.get("id"):
            if reuse_child:
                existing = next((f for f in self._folders(deadline) if f["id"] == node["id"]), None)
                if not existing or existing["parent"] != node.get("parent", ""):
                    raise EagleError("原分类子合集已删除或移出目标合集，已停止导入，请在 Eagle 中检查原子合集。")
            return node["id"]
        self._assert_library(state["library_path"], deadline)
        if node.get("attempted") or reuse_child:
            matches = [f for f in self._folders(deadline) if f["name"] == node["name"] and f["parent"] == node.get("parent", "")]
            if len(matches) > 1:
                raise EagleError("选定合集下存在多个同名子合集，请指定明确的子合集后再导入。")
            if len(matches) == 1:
                node.update(id=matches[0]["id"], status="confirmed", reused=True)
                _save(state_path, state)
                return node["id"]
            if node.get("attempted"):
                raise EagleError("上次创建 Eagle 文件夹的结果尚不确定，已停止重复创建。请在 Eagle 中检查目标文件夹。")
        node.update(attempted=True, status="submitting", submitted_at=_now())
        _save(state_path, state)  # Persist intent before the external mutation.
        payload = {"folderName": node["name"]}
        if node.get("parent"):
            payload["parent"] = node["parent"]
        try:
            data = self._request("POST", "/api/folder/create", deadline=deadline, json=payload)
            if not isinstance(data, dict) or not data.get("id"):
                raise EagleError("Eagle 未返回新文件夹 ID，创建结果尚不确定。")
            node.update(id=str(data["id"]), status="confirmed")
        except EagleError as exc:
            node.update(status="uncertain", error=str(exc))
            _save(state_path, state)
            raise
        _save(state_path, state)
        return node["id"]

    def _items_in_folder(self, folder_id: str, deadline: float) -> list[dict]:
        items = []
        for offset in range(0, 2000, 200):
            data = self._request("GET", "/api/item/list", deadline=deadline, params={"folders": folder_id, "limit": 200, "offset": offset})
            if not isinstance(data, list):
                raise EagleError("Eagle 素材列表格式不正确，尚未确认导入。")
            items.extend(i for i in data if isinstance(i, dict))
            if len(data) < 200:
                return items
        raise EagleError("目标文件夹超过了本次核对上限，已停止导入确认。")

    def _reconcile(self, state: dict, state_path: Path, deadline: float) -> None:
        self._assert_library(state["library_path"], deadline)
        outstanding = [item for item in state["items"].values() if item.get("submitted") and not item.get("confirmed")]
        groups = {item["folder_id"] for item in outstanding}
        for folder_id in groups:
            for found in self._items_in_folder(folder_id, deadline):
                if not found.get("id") or found.get("isDeleted") or folder_id not in (found.get("folders") or []):
                    continue
                annotation = str(found.get("annotation") or "")
                for item in outstanding:
                    if item["folder_id"] == folder_id and marker(item["sha256"]) in annotation:
                        item.update(confirmed=True, status="confirmed", eagle_item_id=str(found.get("id") or ""), confirmed_at=_now(), error="")
        _save(state_path, state)

    @staticmethod
    def _result(job: dict, state: dict, hashes: list[str], newly_submitted: int, errors: list[str]) -> dict:
        records = [state["items"].get(digest, {"sha256": digest, "status": "not_submitted", "submitted": False, "confirmed": False}) for digest in hashes]
        confirmed = sum(bool(item.get("confirmed")) for item in records)
        submitted = sum(bool(item.get("submitted")) for item in records)
        pending = len(records) - confirmed
        result_status = "complete" if confirmed == len(records) else "pending"
        return {
            "status": result_status, "job_id": job["id"], "library_path": state["library_path"],
            "folder_id": state["root_folder"].get("id", ""), "folder_name": state["root_folder"]["name"],
            "subfolder_id": state.get("subfolder_id", ""),
            "category_folders": {key: node.get("id", "") for key, node in state["category_folders"].items()},
            "total": len(records), "submitted": submitted, "newly_submitted": newly_submitted,
            "reused": sum(bool(item.get("reused")) for item in records),
            "confirmed": confirmed, "pending": pending, "failed": sum(bool(item.get("error")) for item in records),
            "items": [{key: item.get(key, "") for key in ("sha256", "status", "eagle_item_id", "folder_id", "error")} for item in records],
            "errors": list(dict.fromkeys(errors)), "updated_at": state.get("updated_at"),
        }

    def sync_job(self, job: dict, state_dir: Path, folder_name: str = "", on_progress: Callable[[dict], None] | None = None, *, folder_id: str = "", subfolder_id: str = "", library_path: str = "") -> dict:
        """Import once, then confirm markers and folder membership for <=45s.

        state_dir must be unique to this job. Pending/uncertain submissions are
        only reconciled on later calls; they are never automatically resubmitted.
        An existing root/subfolder is pinned on the first call. Omitted target
        parameters on later calls keep that target; supplied changes are refused.
        """
        if not isinstance(job.get("id"), str) or not job.get("id") or not job.get("items"):
            raise EagleError("参考集没有可导入的图片。")
        state_dir = Path(state_dir).expanduser().resolve()
        deadline = time.monotonic() + self.wait_timeout
        state_path = state_dir / "state.json"
        newly_submitted = 0
        errors = []
        with _locked(state_dir):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
            except (OSError, ValueError):
                raise EagleError("Eagle 同步记录无法读取；为避免重复导入，已停止提交。") from None
            library = self._library(deadline)
            if library_path and str(Path(library_path).expanduser().resolve()) != library["path"]:
                raise EagleError("选定的 Eagle 素材库与当前打开的素材库不同，请切换到选定素材库后再导入。")
            if state is not None:
                if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("root_folder"), dict) or not isinstance(state.get("items"), dict) or not isinstance(state.get("category_folders"), dict):
                    raise EagleError("Eagle 同步记录格式不正确；为避免重复导入，已停止提交。")
                if state.get("job_id") != job["id"]:
                    raise EagleError("这个同步目录属于其他参考集，请为当前参考集使用独立目录。")
                if state.get("library_path") != library["path"]:
                    raise EagleError("当前 Eagle 素材库与首次同步的目标不同，请先切回原素材库。")
                if folder_id and folder_id != state["root_folder"].get("id"):
                    raise EagleError("这个参考集已有固定的 Eagle 合集，不能改为其他合集。")
                if subfolder_id and subfolder_id != state.get("subfolder_id", ""):
                    raise EagleError("这个参考集已有固定的 Eagle 子合集，不能改为其他子合集。")
                if folder_name and not folder_id and state.get("target_mode") != "existing" and folder_name.strip() != state["root_folder"]["name"]:
                    raise EagleError("这个参考集已有固定的 Eagle 文件夹，请继续使用原文件夹名称。")
                if state["root_folder"].get("id"):
                    self._target_folders(state["root_folder"]["id"], state.get("subfolder_id", ""), deadline)
            else:
                if subfolder_id and not folder_id:
                    raise EagleError("请先选择已有 Eagle 合集，再指定其中的子合集。")
                if folder_id:
                    root, subfolder = self._target_folders(folder_id, subfolder_id, deadline)
                    root_node = {**root, "status": "confirmed", "reused": True}
                else:
                    root_node = {"name": folder_name.strip() or default_folder_name(job), "parent": "", "id": ""}
                state = {"version": 1, "job_id": job["id"], "library_path": library["path"], "root_folder": root_node, "subfolder_id": subfolder_id, "target_mode": "existing" if folder_id else "new", "category_folders": {}, "items": {}, "created_at": _now()}
                _save(state_path, state)

            # Validate actual bytes before creating any folder or submitting an image.
            unique: dict[str, tuple[dict, Path]] = {}
            for item in job["items"]:
                path = Path(str(item.get("local_path") or "")).expanduser().resolve()
                if not path.is_file():
                    raise EagleError("参考图原始文件不存在，请保留下载图片后再导入 Eagle。")
                try:
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                except OSError:
                    raise EagleError("无法读取参考图原始文件，请检查文件权限。") from None
                if item.get("sha256") and str(item["sha256"]).lower() != digest:
                    raise EagleError("参考图文件内容与下载记录不一致，已停止导入。")
                unique.setdefault(digest, (item, path))
            hashes = list(unique)

            def notify(phase: str, message: str):
                if on_progress:
                    result = self._result(job, state, hashes, newly_submitted, errors)
                    try:
                        on_progress({"phase": phase, "message": message, **{key: result[key] for key in ("total", "submitted", "confirmed", "pending")}})
                    except Exception:
                        pass  # UI progress cannot invalidate a persisted external submission.

            notify("folders", "正在准备 Eagle 参考集文件夹")
            root_id = self._ensure_folder(state["root_folder"], state, state_path, deadline)
            self._reconcile(state, state_path, deadline)
            folder_items: dict[str, list[dict]] = {}
            for digest, (item, path) in unique.items():
                if digest in state["items"]:
                    continue  # Includes requests whose response was lost or uncertain.
                if time.monotonic() >= deadline:
                    break
                category = str(item.get("category") or "待分类")
                destination_id = state.get("subfolder_id", "")
                if not destination_id:
                    node = state["category_folders"].setdefault(category, {"name": category[:80], "parent": root_id, "id": ""})
                    destination_id = self._ensure_folder(node, state, state_path, deadline, reuse_child=True)
                self._assert_library(state["library_path"], deadline)
                if destination_id not in folder_items:
                    folder_items[destination_id] = self._items_in_folder(destination_id, deadline)
                existing = next((found for found in folder_items[destination_id] if found.get("id") and not found.get("isDeleted") and destination_id in (found.get("folders") or []) and marker(digest) in str(found.get("annotation") or "")), None)
                if existing:
                    state["items"][digest] = {"sha256": digest, "source_item_id": item.get("id", ""), "folder_id": destination_id, "local_path": str(path), "status": "confirmed", "submitted": False, "confirmed": True, "reused": True, "eagle_item_id": str(existing["id"]), "confirmed_at": _now(), "error": ""}
                    _save(state_path, state)
                    notify("reusing", "目标子合集中已有相同图片，已复用 Eagle 素材")
                    continue
                self._assert_library(state["library_path"], deadline)
                record = {"sha256": digest, "source_item_id": item.get("id", ""), "folder_id": destination_id, "local_path": str(path), "status": "submitting", "submitted": True, "confirmed": False, "submitted_at": _now(), "error": ""}
                state["items"][digest] = record
                _save(state_path, state)
                newly_submitted += 1
                notify("submitting", "正在提交图片到 Eagle，随后核对实际导入")
                try:
                    self._request("POST", "/api/item/addFromPath", deadline=deadline, json=_payload(job, item, digest, destination_id, path))
                    record["status"] = "submitted"
                except EagleError as exc:
                    record.update(status="uncertain", error=str(exc))
                    errors.append(str(exc))
                _save(state_path, state)

            while time.monotonic() < deadline:
                notify("confirming", "等待 Eagle 实际导入，核对图片标记和文件夹")
                try:
                    self._reconcile(state, state_path, deadline)
                except EagleError as exc:
                    # Library switches are a hard stop, including during async imports.
                    if "素材库" in str(exc) and "不同" in str(exc):
                        raise
                    errors.append(str(exc))
                    break
                result = self._result(job, state, hashes, newly_submitted, errors)
                if result["pending"] == 0:
                    notify("complete", "Eagle 已确认全部图片和目标文件夹")
                    return result
                # New submissions may time out; next call only checks their markers.
                time.sleep(min(self.poll_interval, max(0, deadline - time.monotonic())))
            errors.append("等待 Eagle 确认已超时；原始图片和提交记录已保留，下次同步只核对未确认项，不重复提交。")
            _save(state_path, state)
            notify("pending", "提交记录已保留，部分图片尚未得到 Eagle 确认")
            return self._result(job, state, hashes, newly_submitted, errors)
