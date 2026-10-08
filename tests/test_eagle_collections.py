import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import quote

import httpx
from PIL import Image
import pytest

from eagle_bridge import EagleClient, EagleError, marker
from eagle_collections import EagleCollections
import eagle_collections


SECRET = "DO-NOT-EXPOSE-APPLICATION-TOKEN"
NODE_KEYS = {"id", "name", "description", "parent_id", "image_count", "total_count", "children", "cover_url"}


def folder(identifier, name, children=None, count=100):
    return {"id": identifier, "name": name, "description": "说明", "children": children or [],
            "imageCount": count, "descendantImageCount": count, "password": SECRET, "preferences": {"token": SECRET}}


def image(identifier, folders, **kwargs):
    return {"id": identifier, "name": "Eagle改过的名称", "ext": "jpg", "folders": folders,
            "isDeleted": False, "tags": ["手动标签"], "url": "https://www.behance.net/gallery/123/example",
            "annotation": "Eagle手动改过的备注", "width": 800, "height": 600, "star": 0,
            "local_path": "/private/not-public", "application": {"apiToken": SECRET}, **kwargs}


class FakeEagle:
    def __init__(self, tmp_path):
        self.library = tmp_path / "实际图库.library"
        self.library.mkdir()
        self.other_library = tmp_path / "另一图库.library"
        self.other_library.mkdir()
        self.folders = [folder("R", "当前参考集", [folder("C", "Eagle新分类名", [folder("G", "深层分类")])]), folder("OTHER", "原有图库")]
        self.items = [image("I1", ["C"]), image("I2", ["R", "C", "G"]),
                      image("VIDEO", ["R"], ext="mp4"), image("DELETED", ["R"], isDeleted=True), image("HIDDEN", ["OTHER"])]
        self.requests = []
        self.thumbnails = {}
        self.list_override = None
        self.ignore_update = False
        self.ignore_star = False
        self.fail_create_response = False
        self.switch_after_list = False
        self.library_reads = 0
        self.switch_on_library_read = None
        self.legacy_falsy_bug = False
        self.v2_http_status = 404
        self.app_version = "4.0.0"
        self.app_build = 20240821
        self.ignore_clear = False
        self.switch_after_probe = False
        self.switch_before_script = False
        self.clear_delayed_reads = 0
        self.pending_clear = None
        for item in self.items:
            if item["ext"] != "jpg":
                continue
            directory = self.library / "images" / (item["id"] + ".info")
            directory.mkdir(parents=True)
            original = directory / (item["name"] + ".jpg")
            thumbnail = directory / (item["name"] + "_thumbnail.png")
            Image.new("RGB", (20, 10), "red").save(original)
            Image.new("RGB", (10, 5), "blue").save(thumbnail)
            self.thumbnails[item["id"]] = str(thumbnail)

    def all_folders(self):
        result = []

        def walk(nodes):
            for node in nodes:
                result.append(node)
                walk(node["children"])

        walk(self.folders)
        return result

    def handle(self, request):
        self.requests.append(request)
        path = request.url.path
        payload = json.loads(request.content) if request.content else {}
        if path in {"/api/folder/list", "/api/item/info"} and self.pending_clear:
            if self.clear_delayed_reads:
                self.clear_delayed_reads -= 1
            else:
                kind, identifier = self.pending_clear
                target = next(row for row in (self.all_folders() if kind == "folder" else self.items) if row["id"] == identifier)
                target["description" if kind == "folder" else "star"] = "" if kind == "folder" else 0
                self.pending_clear = None
        if path == "/api/library/info":
            self.library_reads += 1
            if self.switch_on_library_read == self.library_reads:
                self.library = self.other_library
            data = {"library": {"path": str(self.library), "name": "用户素材库"}, "preferences": {"apiToken": SECRET}}
        elif path == "/api/folder/list":
            data = copy.deepcopy(self.folders)
            if self.switch_after_list:
                self.library = self.other_library
        elif path == "/api/item/list":
            if self.list_override:
                data = self.list_override(request)
            else:
                scope = set(request.url.params.get("folders", "").split(","))
                selected = [row for row in self.items if scope.intersection(row["folders"])]
                offset, limit = int(request.url.params.get("offset", "0")), int(request.url.params.get("limit", "200"))
                data = selected[offset:offset + limit]
        elif path == "/api/item/info":
            data = next((copy.deepcopy(row) for row in self.items if row["id"] == request.url.params.get("id")), None)
        elif path == "/api/item/thumbnail":
            data = self.thumbnails.get(request.url.params.get("id"), "")
        elif path == "/api/folder/create":
            identifier = "NEW" + str(len(self.all_folders()))
            node = folder(identifier, payload["folderName"], count=0)
            node["description"] = ""
            parent = next((node for node in self.all_folders() if node["id"] == payload.get("parent")), None)
            (parent["children"] if parent else self.folders).append(node)
            if self.fail_create_response:
                raise httpx.ReadError(SECRET, request=request)
            data = node
        elif path == "/api/folder/update":
            node = next(node for node in self.all_folders() if node["id"] == payload["folderId"])
            if not self.ignore_update:
                if "newName" in payload:
                    node["name"] = payload["newName"]
                if "newDescription" in payload:
                    if not self.legacy_falsy_bug or payload["newDescription"]:
                        node["description"] = payload["newDescription"]
            data = node
        elif path == "/api/item/update":
            item = next(row for row in self.items if row["id"] == payload["id"])
            if not self.ignore_star and (not self.legacy_falsy_bug or payload["star"]):
                item["star"] = payload["star"]
            data = item
        elif path == "/api/v2/app/info":
            if self.switch_after_probe:
                self.library = self.other_library
            if self.v2_http_status == -1:
                raise httpx.ConnectError(SECRET, request=request)
            if self.v2_http_status != 200:
                return httpx.Response(self.v2_http_status, json={"status": "error", "message": SECRET})
            data = {"version": "4.0.0", "buildVersion": "build21", "preferences": {"token": SECRET}}
        elif path == "/api/application/info":
            data = {"version": self.app_version, "buildVersion": self.app_build, "preferences": {"token": SECRET}}
        elif path in {"/api/v2/folder/update", "/api/v2/item/update"}:
            kind = "folder" if "/folder/" in path else "item"
            target = next(row for row in (self.all_folders() if kind == "folder" else self.items) if row["id"] == payload["id"])
            if not self.ignore_clear:
                target["description" if kind == "folder" else "star"] = payload["description" if kind == "folder" else "star"]
            data = copy.deepcopy(target)
        elif path == "/api/script/inject":
            script = payload["script"]
            datum = json.loads(script.split("const DATA = ", 1)[1].split(";\n", 1)[0])
            kind = "item" if "item.star = 0;" in script else "folder"
            if self.switch_before_script:
                self.library = self.other_library
            if not self.ignore_clear and str(self.library) == datum["library_path"]:
                self.pending_clear = (kind, datum["id"])
            data = None  # The legacy endpoint acknowledges before JS completes.
        else:
            raise AssertionError("Unexpected endpoint " + path)
        return httpx.Response(200, json={"status": "success", "data": data})

    def client(self):
        return EagleClient(transport=httpx.MockTransport(self.handle), timeout=0.5)


@pytest.fixture
def setup(tmp_path):
    fake = FakeEagle(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    key = hashlib.sha256(str(fake.library.resolve()).encode()).hexdigest()[:20]
    state_dir = data / "job-1" / "eagle"
    state_dir.mkdir(parents=True)
    state = {"library_path": str(fake.library), "root_folder": {"id": "R"}, "items": {
        "digest": {"confirmed": True, "eagle_item_id": "I1", "source_item_id": "ref-1"},
    }}
    (state_dir / "state.json").write_text(json.dumps(state))
    (state_dir.parent / "job.json").write_text(json.dumps({"items": [{
        "id": "ref-1", "title": "旧任务标题", "source": "pinterest", "source_url": "https://pinterest.com/old/",
        "category": "旧任务分类", "tags": ["旧标签"], "starred": True,
        "score": 93, "palette": ["#abc123"], "reason": "旧AI理由不能覆盖用户备注", "analysis_status": "complete",
    }]}))
    stale = data / "stale-job" / "eagle"
    stale.mkdir(parents=True)
    (stale / "state.json").write_text(json.dumps({"library_path": str(fake.other_library), "root_folder": {"id": "OTHER"}}))
    return fake, data, key


def public_payload_is_safe(value, fake):
    text = json.dumps(value, ensure_ascii=False)
    assert SECRET not in text and str(fake.library) not in text and "/private/not-public" not in text


def test_overview_uses_current_library_managed_roots_only_and_unique_counts(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.overview()
    assert result["library_key"] == key and result["library_name"] == "用户素材库"
    assert [node["id"] for node in result["collections"]] == ["R"]
    assert [node["id"] for node in result["folders"]] == ["R", "OTHER"]
    root = result["collections"][0]
    assert set(root) == NODE_KEYS
    assert root["image_count"] == 1 and root["total_count"] == 2
    assert root["children"][0]["total_count"] == 2
    assert root["cover_url"] == f"/api/eagle/items/I1/thumbnail?library_key={key}"
    list_requests = [request for request in fake.requests if request.url.path == "/api/item/list"]
    assert list_requests[0].url.params["folders"] == "R,C,G"
    assert all("OTHER" not in request.url.params["folders"] for request in list_requests)
    assert not any(request.method == "POST" for request in fake.requests)
    assert not (data / ".eagle-collections.json").exists()
    public_payload_is_safe(result, fake)


def test_detail_enriches_score_palette_but_keeps_eagle_native_edits_authoritative(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.detail("C")
    assert [node["id"] for node in result["ancestors"]] == ["R"]
    assert [node["id"] for node in result["children"]] == ["G"]
    assert [item["id"] for item in result["items"]] == ["I1", "I2"]
    item = result["items"][0]
    assert item["title"] == "Eagle改过的名称" and item["category"] == "Eagle新分类名"
    assert item["source"] == "behance" and item["source_url"] == fake.items[0]["url"]
    assert item["tags"] == ["手动标签"] and item["starred"] is False
    assert item["score"] == 93 and item["palette"] == ["#ABC123"]
    assert item["reason"] == "Eagle手动改过的备注" and item["analysis_status"] == "complete"
    assert item["local_url"] == f"/api/eagle/items/I1/image?library_key={key}"
    assert result["truncated"] is False
    public_payload_is_safe(result, fake)


def test_reason_uses_native_annotation_and_filters_only_technical_tags(setup):
    fake, data, _ = setup
    fake.items[0]["annotation"] = "需求：\n礼盒\n\nAI 参考理由：\nEagle里新改的理由\n\n原始来源：https://example.com\n\n" + marker("a" * 64)
    fake.items[0]["tags"] = ["ReferenceHub", "ReferenceHub:" + "a" * 32, "ReferenceHub:手动内容", "保留标签"]
    before = list(fake.items[0]["tags"])
    with fake.client() as client, EagleCollections(data, client) as collections:
        item = collections.detail("R")["items"][0]
        assert item["reason"] == "Eagle里新改的理由"
        assert item["tags"] == ["ReferenceHub:手动内容", "保留标签"]
        fake.items[0]["annotation"] = ""
        assert collections.detail("R")["items"][0]["reason"] == ""
    assert fake.items[0]["tags"] == before


def test_detail_deduplicates_filters_nonimages_deleted_and_wrong_scope(setup):
    fake, data, _ = setup
    fake.list_override = lambda request: [fake.items[0], fake.items[0], fake.items[1], fake.items[2], fake.items[3], fake.items[4]]
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.detail("R")
    assert [item["id"] for item in result["items"]] == ["I1", "I2"]


def test_pagination_is_bounded_2000_and_reports_truncation(setup):
    fake, data, _ = setup

    def page(request):
        offset = int(request.url.params["offset"])
        return [image(f"P{offset + index}", ["R"]) for index in range(200)]

    fake.list_override = page
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.detail("R")
    requests = [request for request in fake.requests if request.url.path == "/api/item/list"]
    assert len(requests) == 10 and max(int(request.url.params["offset"]) for request in requests) == 1800
    assert len(result["items"]) == 2000 and result["truncated"] is True
    assert result["folder"]["total_count"] == 100  # Retain Eagle's count if incomplete.


def test_resolve_target_is_read_only_supports_new_root_and_checks_descendants(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        root = collections.resolve_target("", "", key)
        assert root == {"library_path": str(fake.library), "library_key": key, "folder_id": "", "subfolder_id": ""}
        assert collections.resolve_target("R", "G", key)["subfolder_id"] == "G"
        with pytest.raises(EagleError, match="不属于"):
            collections.resolve_target("R", "OTHER", key)
        with pytest.raises(EagleError, match="不属于"):
            collections.resolve_target("R", "R", key)
        with pytest.raises(EagleError):
            collections.resolve_target("", "C", key)
    assert not any(request.method == "POST" for request in fake.requests)
    assert not (data / ".eagle-collections.json").exists()


@pytest.mark.parametrize("action", ["create", "update", "star"])
def test_all_eagle_mutations_require_library_key(setup, action):
    fake, data, _ = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="素材库标识"):
            if action == "create":
                collections.create("新收藏夹")
            elif action == "update":
                collections.update("R", name="新名称")
            else:
                collections.star("I1", True)
    assert not any(request.method == "POST" for request in fake.requests)


def test_create_uses_exact_parent_and_separate_description_update_and_registers(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.create("摄影参考", description="新描述", parent_id="C", library_key=key)
        assert result["parent_id"] == "C" and result["description"] == "新描述"
        overview = collections.overview()
    posts = [request for request in fake.requests if request.method == "POST"]
    assert posts[0].url.path == "/api/folder/create"
    assert json.loads(posts[0].content) == {"folderName": "摄影参考", "parent": "C"}
    assert json.loads(posts[1].content) == {"folderId": result["id"], "newDescription": "新描述"}
    assert len(posts) == 2
    metadata = json.loads((data / ".eagle-collections.json").read_text())
    assert result["id"] in metadata["libraries"][key]["folder_ids"]
    assert str(fake.library) not in json.dumps(metadata) and SECRET not in json.dumps(metadata)
    assert [node["id"] for node in overview["collections"]] == ["R"]  # Managed child is folded into root.
    public_payload_is_safe(result, fake)


def test_existing_name_parent_is_rejected_and_lost_create_response_is_not_duplicated(setup):
    fake, data, key = setup
    fake.fail_create_response = True
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError):
            collections.create("新的独立收藏", library_key=key)
        fake.fail_create_response = False
        with pytest.raises(EagleError, match="同名"):
            collections.create("新的独立收藏", library_key=key)
        with pytest.raises(EagleError, match="同名"):
            collections.create("Eagle新分类名", parent_id="R", library_key=key)
    assert len([request for request in fake.requests if request.url.path == "/api/folder/create"]) == 1


def test_update_readback_and_ignored_update_is_rejected(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.update("C", name="重新命名", description="当前Eagle描述", library_key=key)
        assert result["name"] == "重新命名" and result["description"] == "当前Eagle描述"
        fake.ignore_update = True
        with pytest.raises(EagleError, match="尚未确认"):
            collections.update("C", name="不会成功", library_key=key)
    payload = json.loads(next(request for request in fake.requests if request.url.path == "/api/folder/update").content)
    assert payload == {"folderId": "C", "newName": "重新命名", "newDescription": "当前Eagle描述"}


def test_create_ignored_description_is_not_registered_as_success(setup):
    fake, data, key = setup
    fake.ignore_update = True
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="尚未确认"):
            collections.create("描述未写入", description="希望保存", library_key=key)
    assert not (data / ".eagle-collections.json").exists()


def test_native_star_changes_only_star_and_preserves_existing_rating(setup):
    fake, data, key = setup
    fake.items[0]["star"] = 4
    with fake.client() as client, EagleCollections(data, client) as collections:
        assert collections.star("I1", True, key) == {"id": "I1", "eagle_item_id": "I1", "starred": True}
        assert collections.star("I1", False, key)["starred"] is False
    payloads = [json.loads(request.content) for request in fake.requests if request.url.path == "/api/item/update"]
    assert payloads == [{"id": "I1", "star": 4}, {"id": "I1", "star": 0}]
    assert fake.items[0]["tags"] == ["手动标签"]


def test_ignored_star_does_not_report_success(setup):
    fake, data, key = setup
    fake.ignore_star = True
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="尚未确认"):
            collections.star("I1", True, key)


def clear_field(collections, fake, key, kind):
    if kind == "folder":
        return collections.update("C", description="", library_key=key)
    return collections.star("I1", False, library_key=key)


@pytest.mark.parametrize("kind", ["folder", "item"])
def test_legacy_falsy_clear_uses_only_fixed_scoped_template_and_native_readback(setup, kind):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    before_items, before_folders = copy.deepcopy(fake.items), copy.deepcopy(fake.folders)
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = clear_field(collections, fake, key, kind)
    injected = [request for request in fake.requests if request.url.path == "/api/script/inject"]
    assert len(injected) == 1
    payload = json.loads(injected[0].content)
    assert set(payload) == {"script"}
    script = payload["script"]
    datum = json.loads(script.split("const DATA = ", 1)[1].split(";\n", 1)[0])
    assert datum == {"library_path": str(fake.library), "id": "C" if kind == "folder" else "I1"}
    assert "scope.libraryPath !== DATA.library_path" in script
    assert SECRET not in script and "require(" not in script and "fetch(" not in script
    if kind == "folder":
        assert result["description"] == "" and fake.items == before_items
        before_folders[0]["children"][0]["description"] = ""
        assert fake.folders == before_folders
        assert "item.star" not in script
    else:
        assert result["starred"] is False and type(fake.items[0]["star"]) is int
        before_items[0]["star"] = 0
        assert fake.items == before_items and fake.folders == before_folders
        assert "folder.description" not in script


@pytest.mark.parametrize("kind", ["folder", "item"])
def test_v2_falsy_clear_uses_documented_native_types_without_legacy_injection(setup, kind):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.v2_http_status = 200
    fake.items[0]["star"] = 4
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = clear_field(collections, fake, key, kind)
    updates = [request for request in fake.requests if request.url.path == f"/api/v2/{kind}/update"]
    assert len(updates) == 1
    assert json.loads(updates[0].content) == ({"id": "C", "description": ""} if kind == "folder" else {"id": "I1", "star": 0})
    assert not any(request.url.path in {"/api/application/info", "/api/script/inject"} for request in fake.requests)
    assert result["description"] == "" if kind == "folder" else result["starred"] is False


@pytest.mark.parametrize("kind", ["folder", "item"])
def test_clear_confirmed_by_v1_never_probes_or_injects(setup, kind):
    fake, data, key = setup
    fake.items[0]["star"] = 4
    with fake.client() as client, EagleCollections(data, client) as collections:
        clear_field(collections, fake, key, kind)
    assert not any(request.url.path.startswith("/api/v2/") or request.url.path in {"/api/application/info", "/api/script/inject"} for request in fake.requests)


@pytest.mark.parametrize("version,build", [("4.1.0", 20240821), ("4.0.0", 20240822), ("4.0.0", None)])
@pytest.mark.parametrize("kind", ["folder", "item"])
def test_unknown_legacy_build_cannot_inject_and_errors_are_sanitized(setup, version, build, kind):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    fake.app_version, fake.app_build = version, build
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="Eagle 界面操作") as error:
            clear_field(collections, fake, key, kind)
    assert SECRET not in str(error.value) and str(fake.library) not in str(error.value)
    assert not any(request.url.path == "/api/script/inject" for request in fake.requests)
    assert fake.items[0]["star"] == 4


@pytest.mark.parametrize("http_status", [401, 500, -1])
def test_v2_probe_only_404_allows_legacy_fallback(setup, http_status):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    fake.v2_http_status = http_status
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="Eagle 界面操作") as error:
            collections.star("I1", False, key)
    assert SECRET not in str(error.value)
    assert not any(request.url.path in {"/api/application/info", "/api/script/inject"} for request in fake.requests)


@pytest.mark.parametrize("kind", ["folder", "item"])
@pytest.mark.parametrize("v2", [False, True])
def test_fallback_acknowledgement_without_native_change_never_fakes_success(setup, monkeypatch, kind, v2):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    fake.ignore_clear = True
    fake.v2_http_status = 200 if v2 else 404
    monkeypatch.setattr(eagle_collections, "_CLEAR_CONFIRM_SECONDS", 0.015)
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="尚未确认清除"):
            clear_field(collections, fake, key, kind)
    assert fake.items[0]["star"] == 4 and fake.folders[0]["children"][0]["description"] == "说明"
    posts = [request for request in fake.requests if request.method == "POST"]
    assert len(posts) == 2  # V1 plus exactly one selected fallback, never retries JS.


@pytest.mark.parametrize("kind", ["folder", "item"])
def test_asynchronous_legacy_clear_waits_for_native_truth_without_reinjection(setup, kind):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    fake.clear_delayed_reads = 2
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = clear_field(collections, fake, key, kind)
    assert len([request for request in fake.requests if request.url.path == "/api/script/inject"]) == 1
    assert result["description"] == "" if kind == "folder" else result["starred"] is False


@pytest.mark.parametrize("kind", ["folder", "item"])
@pytest.mark.parametrize("switch_at", ["probe", "script"])
def test_library_switch_stops_falsy_fallback_and_does_not_clear_copied_ids(setup, kind, switch_at):
    fake, data, key = setup
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    fake.switch_after_probe = switch_at == "probe"
    fake.switch_before_script = switch_at == "script"
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="素材库已切换"):
            clear_field(collections, fake, key, kind)
    assert fake.items[0]["star"] == 4 and fake.folders[0]["children"][0]["description"] == "说明"
    if switch_at == "probe":
        assert not any(request.url.path == "/api/script/inject" for request in fake.requests)


@pytest.mark.parametrize("kind", ["folder", "item"])
def test_fixed_legacy_js_guards_and_escaped_path_execute_in_isolated_fake_scope(setup, kind):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed only to execute the fixed JS regression fixture")
    fake, data, _ = setup
    fake.library = fake.library.parent / '图库";globalThis.PWNED=1;--\\字'
    key = hashlib.sha256(str(fake.library.resolve()).encode()).hexdigest()[:20]
    fake.legacy_falsy_bug = True
    fake.items[0]["star"] = 4
    with fake.client() as client, EagleCollections(data, client) as collections:
        clear_field(collections, fake, key, kind)
    script = json.loads(next(request.content for request in fake.requests if request.url.path == "/api/script/inject"))["script"]
    # Exercise actual emitted JavaScript in memory, without Eagle or filesystem
    # access. Quoted paths remain data and every guard runs before mutation.
    harness = """
const vm = require('node:vm');
const script = SCRIPT;
const expected = EXPECTED;
const kind = KIND;
const results = {};
for (const mode of ['valid','switched','missing','helper_missing','target_id_mismatch','no_scope','deleted']) {
  let calls = 0;
  const item = {id: mode === 'target_id_mismatch' ? 'OTHER' : 'I1', star:4, isDeleted:mode === 'deleted'};
  const folder = {id: mode === 'target_id_mismatch' ? 'OTHER' : 'C', description:'keep'};
  const scope = {libraryPath:mode === 'switched' ? 'wrong-library' : expected,
    itemMappings:mode === 'missing' ? {} : {I1:item},
    folderMappings:mode === 'missing' ? {} : {C:folder}};
  const context = mode === 'no_scope' ? {} : {$bodyScope:scope};
  if (mode !== 'helper_missing') {
    context.ayncsImagesChange = () => {calls++;};
    scope.updateSidebarList = () => {calls++;};
    scope.saveFolder = () => {calls++;};
  }
  const returned = vm.runInNewContext(script, context, {timeout:100});
  results[mode] = {returned,star:item.star,description:folder.description,calls,pwned:context.PWNED || false};
}
process.stdout.write(JSON.stringify(results));
""".replace("SCRIPT", json.dumps(script)).replace("EXPECTED", json.dumps(str(fake.library.resolve()))).replace("KIND", json.dumps(kind))
    process = subprocess.run([node, "-"], input=harness, text=True, capture_output=True, timeout=5, check=True)
    results = json.loads(process.stdout)
    valid = results.pop("valid")
    assert valid["returned"] is True and valid["pwned"] is False
    assert valid["star"] == 0 if kind == "item" else valid["description"] == ""
    for mode, result in results.items():
        if mode == "deleted" and kind == "folder":
            continue
        assert result == {"returned": False, "star": 4, "description": "keep", "calls": 0, "pwned": False}


@pytest.mark.parametrize("action", ["create", "update", "star", "register", "resolve", "media"])
def test_switch_library_with_copied_ids_rejects_stale_key(setup, action):
    fake, data, key = setup
    fake.library = fake.other_library
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="素材库已切换"):
            if action == "create":
                collections.create("new", library_key=key)
            elif action == "update":
                collections.update("R", name="new", library_key=key)
            elif action == "star":
                collections.star("I1", True, library_key=key)
            elif action == "register":
                collections.register("R", library_key=key)
            elif action == "resolve":
                collections.resolve_target("R", library_key=key)
            else:
                collections.media_path("I1", library_key=key)
    assert not any(request.method == "POST" for request in fake.requests)


def test_switch_between_folder_read_and_mutation_stops_post(setup):
    fake, data, key = setup
    fake.switch_after_list = True
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError, match="素材库已切换"):
            collections.create("不能写入其他库", library_key=key)
    assert not any(request.method == "POST" for request in fake.requests)


def test_media_reads_only_current_item_original_and_thumbnail(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        thumbnail = collections.media_path("I1", library_key=key)
        original = collections.media_path("I1", thumbnail=False, library_key=key)
    assert thumbnail.name.endswith("_thumbnail.png") and original.suffix == ".jpg"
    assert thumbnail.parent == original.parent == fake.library / "images/I1.info"
    assert not any(request.url.path == "/api/folder/list" for request in fake.requests)


def test_url_encoded_unicode_space_thumbnail_is_decoded_only_if_needed(setup):
    fake, data, key = setup
    directory = fake.library / "images/I1.info"
    thumbnail = directory / "中秋 礼盒_thumbnail.png"
    Image.new("RGB", (10, 10), "green").save(thumbnail)
    fake.thumbnails["I1"] = str(directory) + "/" + quote(thumbnail.name)
    with fake.client() as client, EagleCollections(data, client) as collections:
        assert collections.media_path("I1", library_key=key) == thumbnail


def test_url_encoded_long_chinese_thumbnail_exceeds_raw_filesystem_limit(setup):
    fake, data, key = setup
    directory = fake.library / "images/I1.info"
    thumbnail = directory / ("中秋礼盒" * 12 + " 展示_thumbnail.png")
    assert len(thumbnail.name.encode("utf-8")) < 255
    encoded_name = quote(thumbnail.name)
    assert len(encoded_name.encode("utf-8")) > 255
    Image.new("RGB", (10, 10), "green").save(thumbnail)
    fake.thumbnails["I1"] = str(directory) + "/" + encoded_name
    with fake.client() as client, EagleCollections(data, client) as collections:
        assert collections.media_path("I1", library_key=key) == thumbnail


@pytest.mark.parametrize("escape", ["outside", "other_item", "symlink", "encoded_escape", "wrong_extension", "not_image"])
def test_media_rejects_arbitrary_outside_symlink_encoded_and_nonimage_paths(setup, tmp_path, escape):
    fake, data, key = setup
    outside = tmp_path / "outside.png"
    Image.new("RGB", (10, 10), "blue").save(outside)
    item_dir = fake.library / "images/I1.info"
    if escape == "outside":
        value = outside
    elif escape == "other_item":
        value = Path(fake.thumbnails["I2"])
    elif escape == "symlink":
        value = item_dir / "escape.png"
        value.symlink_to(outside)
    elif escape == "encoded_escape":
        value = str(item_dir) + "/%2e%2e/%2e%2e/%2e%2e/outside.png"
    elif escape == "wrong_extension":
        value = item_dir / "metadata.json"
        value.write_text('{"token":"not-an-image"}')
    else:
        value = item_dir / "pretend.png"
        value.write_text("not actual image bytes")
    fake.thumbnails["I1"] = str(value)
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError):
            collections.media_path("I1", library_key=key)


def test_invalid_ids_are_rejected_before_item_api(setup):
    fake, data, key = setup
    with fake.client() as client, EagleCollections(data, client) as collections:
        with pytest.raises(EagleError):
            collections.media_path("../../secret", library_key=key)
        with pytest.raises(EagleError):
            collections.star("I1,I2", True, key)
    assert not fake.requests


def test_corrupt_optional_job_state_does_not_leak_or_block_native_browsing(setup):
    fake, data, _ = setup
    (data / "job-1/job.json").write_text("not-json")
    with fake.client() as client, EagleCollections(data, client) as collections:
        result = collections.detail("R")
    assert result["items"][0]["score"] is None and result["items"][0]["analysis_status"] == "eagle"
    public_payload_is_safe(result, fake)


def test_register_is_explicit_and_preserves_other_library_metadata(setup):
    fake, data, key = setup
    other_key = hashlib.sha256(str(fake.other_library).encode()).hexdigest()[:20]
    metadata_path = data / ".eagle-collections.json"
    metadata_path.write_text(json.dumps({"version": 1, "libraries": {other_key: {"folder_ids": ["OTHER"]}}}))
    with fake.client() as client, EagleCollections(data, client) as collections:
        collections.register("OTHER", library_key=key)
        result = collections.overview()
    assert {node["id"] for node in result["collections"]} == {"R", "OTHER"}
    metadata = json.loads(metadata_path.read_text())
    assert metadata["libraries"][other_key]["folder_ids"] == ["OTHER"]
    assert metadata["libraries"][key]["folder_ids"] == ["OTHER"]
