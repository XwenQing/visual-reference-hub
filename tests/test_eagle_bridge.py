import fcntl
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from eagle_bridge import EagleClient, EagleError, default_folder_name, marker


class FakeEagle:
    def __init__(self, visible_after=0):
        self.library_path = "/fake/Original.library"
        self.requests = []
        self.folders = []
        self.submissions = []
        self.list_count = 0
        self.visible_after = visible_after
        self.fail_submit = False
        self.fail_folder = False
        self.switch_after_submit = False
        self.wrong_membership = False
        self.existing_items = []

    def request(self, request):
        self.requests.append(request)
        endpoint = request.url.path
        if endpoint == "/api/application/info":
            return httpx.Response(200, json={"status": "success", "data": {"version": "4.0.0", "buildVersion": "20240821", "platform": "darwin", "preferences": {"developer": {"apiToken": "must-not-be-exposed"}}}})
        if endpoint == "/api/library/info":
            return httpx.Response(200, json={"status": "success", "data": {"library": {"path": self.library_path, "name": "Original"}, "folders": []}})
        if endpoint == "/api/folder/create":
            payload = json.loads(request.content)
            folder = {"id": f"F{len(self.folders) + 1}", "name": payload["folderName"], "parent": payload.get("parent", "")}
            self.folders.append(folder)
            if self.fail_folder:
                raise httpx.ReadTimeout("Response lost after folder created", request=request)
            return httpx.Response(200, json={"status": "success", "data": folder})
        if endpoint == "/api/folder/list":
            def children(parent):
                return [{**folder, "children": children(folder["id"])} for folder in self.folders if folder["parent"] == parent]
            roots = children("")
            return httpx.Response(200, json={"status": "success", "data": roots})
        if endpoint == "/api/item/addFromPath":
            self.submissions.append(json.loads(request.content))
            if self.switch_after_submit:
                self.library_path = "/fake/Other.library"
            if self.fail_submit:
                raise httpx.ReadTimeout("Response lost after image submitted", request=request)
            return httpx.Response(200, json={"status": "success"})
        if endpoint == "/api/item/list":
            self.list_count += 1
            data = [item for item in self.existing_items if request.url.params["folders"] in item.get("folders", [])]
            if self.visible_after is not None and self.list_count > self.visible_after:
                for index, payload in enumerate(self.submissions):
                    if payload["folderId"] == request.url.params["folders"]:
                        data.append({"id": f"I{index + 1}", "annotation": payload["annotation"], "folders": ["wrong-folder" if self.wrong_membership else payload["folderId"]], "isDeleted": False})
            offset = int(request.url.params.get("offset", 0))
            limit = int(request.url.params.get("limit", 200))
            return httpx.Response(200, json={"status": "success", "data": data[offset:offset + limit]})
        raise AssertionError(endpoint)

    def client(self, **kwargs):
        return EagleClient(transport=httpx.MockTransport(self.request), wait_timeout=0.1, poll_interval=0.01, **kwargs)


@pytest.fixture
def job(tmp_path):
    path = tmp_path / "downloaded-image.png"
    path.write_bytes(b"the local source bytes are retained during asynchronous import")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "id": "a" * 32, "brief": "用户原始需求\n保留原样", "created_at": "2026-10-08T01:15:00+08:00", "plan": {},
        "items": [{"id": digest[:16], "sha256": digest, "local_path": str(path), "title": "礼盒留白参考", "source": "pinterest", "source_url": "https://www.pinterest.com/pin/123/", "category": "包装结构", "tags": ["国风", "柔和配色"], "reason": "可以参考盒面留白和层级。"}],
    }


def test_status_reads_nested_library_and_redacts_preferences():
    fake = FakeEagle()
    with fake.client() as client:
        status = client.status()
    assert status["connected"] is True
    assert status["library_path"] == "/fake/Original.library"
    assert status["application"]["version"] == "4.0.0"
    assert "must-not-be-exposed" not in json.dumps(status)
    assert "preferences" not in status["application"]
    assert all(request.url.host == "127.0.0.1" and request.url.port == 41595 for request in fake.requests)


def test_client_disables_environment_proxy_and_bounds_timeouts(monkeypatch):
    real_client = httpx.Client
    captured = {}

    def construct(**kwargs):
        captured.update(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr("eagle_bridge.httpx.Client", construct)
    with EagleClient(timeout=999, wait_timeout=999) as client:
        assert client.timeout == 15 and client.wait_timeout == 45
    assert captured["trust_env"] is False
    assert captured["base_url"] == "http://127.0.0.1:41595"
    assert captured["follow_redirects"] is False


def test_async_import_is_confirmed_with_marker_folder_and_preserved_source(job, tmp_path):
    fake = FakeEagle(visible_after=2)
    progress = []
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "eagle-state", on_progress=progress.append)
    assert result["status"] == "complete"
    assert result["submitted"] == result["confirmed"] == 1
    assert result["pending"] == 0 and result["newly_submitted"] == 1
    assert fake.list_count >= 3
    assert fake.folders[1]["parent"] == fake.folders[0]["id"]
    payload = fake.submissions[0]
    assert payload["website"] == job["items"][0]["source_url"]
    assert payload["name"] == "礼盒留白参考"
    assert payload["folderId"] == result["category_folders"]["包装结构"]
    assert job["brief"] in payload["annotation"]
    assert job["items"][0]["reason"] in payload["annotation"]
    assert marker(job["items"][0]["sha256"]) in payload["annotation"]
    assert {"ReferenceHub:" + job["id"], "包装结构", "pinterest", "国风", "柔和配色"} <= set(payload["tags"])
    assert Path(job["items"][0]["local_path"]).exists()
    state = json.loads((tmp_path / "eagle-state/state.json").read_text())
    record = state["items"][job["items"][0]["sha256"]]
    assert record["submitted"] and record["confirmed"] and record["eagle_item_id"] == "I1"
    assert {entry["phase"] for entry in progress} >= {"submitting", "confirming", "complete"}


def test_second_sync_does_not_create_folders_or_resubmit(job, tmp_path):
    fake = FakeEagle()
    state_dir = tmp_path / "state"
    with fake.client() as client:
        first = client.sync_job(job, state_dir)
        second = client.sync_job(job, state_dir)
    assert first["confirmed"] == second["confirmed"] == 1
    assert second["newly_submitted"] == 0
    assert len(fake.submissions) == 1 and len(fake.folders) == 2


def test_timeout_preserves_pending_state_and_second_call_only_confirms(job, tmp_path):
    fake = FakeEagle(visible_after=None)
    state_dir = tmp_path / "state"
    with fake.client() as client:
        first = client.sync_job(job, state_dir)
        assert first["status"] == "pending" and first["confirmed"] == 0
        assert first["submitted"] == 1 and first["pending"] == 1
        assert Path(job["items"][0]["local_path"]).exists()
        fake.visible_after = 0
        second = client.sync_job(job, state_dir)
    assert second["status"] == "complete" and second["newly_submitted"] == 0
    assert len(fake.submissions) == 1


def test_uncertain_post_is_not_retried_even_if_response_was_lost(job, tmp_path):
    fake = FakeEagle(visible_after=None)
    fake.fail_submit = True
    state_dir = tmp_path / "state"
    with fake.client() as client:
        first = client.sync_job(job, state_dir)
        second = client.sync_job(job, state_dir)
        assert first["items"][0]["status"] == second["items"][0]["status"] == "uncertain"
        assert second["newly_submitted"] == 0
        fake.visible_after = 0
        third = client.sync_job(job, state_dir)
    assert third["confirmed"] == 1
    assert len(fake.submissions) == 1


def test_marker_without_target_folder_membership_does_not_confirm(job, tmp_path):
    fake = FakeEagle()
    fake.wrong_membership = True
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "state")
    assert result["confirmed"] == 0 and result["pending"] == 1


def test_switching_library_rejects_next_call_without_writes(job, tmp_path):
    fake = FakeEagle()
    state_dir = tmp_path / "state"
    with fake.client() as client:
        client.sync_job(job, state_dir)
        before = len([r for r in fake.requests if r.method == "POST"])
        fake.library_path = "/fake/Other.library"
        with pytest.raises(EagleError, match="切回原素材库"):
            client.sync_job(job, state_dir)
    assert len([r for r in fake.requests if r.method == "POST"]) == before


def test_library_switch_during_async_submit_is_a_hard_stop(job, tmp_path):
    fake = FakeEagle()
    fake.switch_after_submit = True
    state_dir = tmp_path / "state"
    with fake.client() as client:
        with pytest.raises(EagleError, match="目标不同"):
            client.sync_job(job, state_dir)
    state = json.loads((state_dir / "state.json").read_text())
    assert state["library_path"] == "/fake/Original.library"
    assert state["items"][job["items"][0]["sha256"]]["submitted"] is True
    assert Path(job["items"][0]["local_path"]).exists()


def test_uncertain_folder_create_recovers_from_folder_list_without_duplicate(job, tmp_path):
    fake = FakeEagle()
    fake.fail_folder = True
    state_dir = tmp_path / "state"
    with fake.client() as client:
        with pytest.raises(EagleError, match="超时"):
            client.sync_job(job, state_dir)
        fake.fail_folder = False
        result = client.sync_job(job, state_dir)
    assert result["confirmed"] == 1 and len(fake.folders) == 2
    assert result["folder_id"] == "F1"


def test_parallel_sync_is_refused_by_file_lock(job, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    fake = FakeEagle()
    with (state_dir / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with fake.client() as client, pytest.raises(EagleError, match="正在同步"):
            client.sync_job(job, state_dir)
    assert fake.requests == []


def test_corrupt_state_blocks_all_external_writes(job, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("{}")
    fake = FakeEagle()
    with fake.client() as client, pytest.raises(EagleError, match="格式不正确"):
        client.sync_job(job, state_dir)
    assert not any(request.method == "POST" for request in fake.requests)


def test_source_hash_mismatch_stops_before_eagle_folder_creation(job, tmp_path):
    job["items"][0]["sha256"] = "0" * 64
    fake = FakeEagle()
    with fake.client() as client, pytest.raises(EagleError, match="内容与下载记录不一致"):
        client.sync_job(job, tmp_path / "state")
    assert fake.folders == fake.submissions == []


def test_folder_default_uses_brief_date_and_short_job_id(job):
    name = default_folder_name(job)
    assert "用户原始需求 保留原样" in name
    assert "2026-10-08" in name and job["id"][:8] in name


def test_appends_to_selected_existing_root_using_actual_name(job, tmp_path):
    fake = FakeEagle()
    fake.folders = [{"id": "ROOT", "name": "已有咖啡参考合集", "parent": ""}]
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "state", "ignore caller label", folder_id="ROOT", library_path=fake.library_path)
    assert result["status"] == "complete" and result["folder_id"] == "ROOT"
    assert result["folder_name"] == "已有咖啡参考合集"
    assert len(fake.folders) == 2 and fake.folders[1]["parent"] == "ROOT"
    assert not any(request.method == "POST" and request.url.path == "/api/folder/create" and not json.loads(request.content).get("parent") for request in fake.requests)
    state = json.loads((tmp_path / "state/state.json").read_text())
    assert state["root_folder"]["id"] == "ROOT" and state["target_mode"] == "existing"


def test_reuses_exact_name_direct_child_only(job, tmp_path):
    fake = FakeEagle()
    fake.folders = [
        {"id": "ROOT", "name": "合集", "parent": ""},
        {"id": "CHILD", "name": "包装结构", "parent": "ROOT"},
        {"id": "OTHER", "name": "其他合集", "parent": ""},
        {"id": "OTHER_CHILD", "name": "包装结构", "parent": "OTHER"},
    ]
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "state", folder_id="ROOT")
    assert result["category_folders"]["包装结构"] == "CHILD"
    assert fake.submissions[0]["folderId"] == "CHILD"
    assert len(fake.folders) == 4
    assert not any(request.url.path == "/api/folder/create" for request in fake.requests)


def test_ambiguous_category_children_are_refused_without_external_writes(job, tmp_path):
    fake = FakeEagle()
    fake.folders = [
        {"id": "ROOT", "name": "合集", "parent": ""},
        {"id": "CHILD_1", "name": "包装结构", "parent": "ROOT"},
        {"id": "CHILD_2", "name": "包装结构", "parent": "ROOT"},
    ]
    with fake.client() as client, pytest.raises(EagleError, match="多个同名"):
        client.sync_job(job, tmp_path / "state", folder_id="ROOT")
    assert not any(request.method == "POST" for request in fake.requests)


def test_selected_nested_subfolder_receives_entire_batch_and_is_pinned(job, tmp_path):
    second_path = tmp_path / "second-image.png"
    second_path.write_bytes(b"different image content")
    second = deepcopy(job["items"][0])
    second.update(local_path=str(second_path), sha256=hashlib.sha256(second_path.read_bytes()).hexdigest(), category="不同分类")
    job["items"].append(second)
    fake = FakeEagle()
    fake.folders = [
        {"id": "ROOT", "name": "合集", "parent": ""},
        {"id": "CHILD", "name": "品牌", "parent": "ROOT"},
        {"id": "NESTED", "name": "指定用途", "parent": "CHILD"},
    ]
    state_dir = tmp_path / "state"
    with fake.client() as client:
        result = client.sync_job(job, state_dir, folder_id="ROOT", subfolder_id="NESTED")
        repeat = client.sync_job(job, state_dir)
    assert result["folder_id"] == "ROOT" and result["subfolder_id"] == "NESTED"
    assert repeat["subfolder_id"] == "NESTED" and repeat["newly_submitted"] == 0
    assert result["confirmed"] == 2 and result["category_folders"] == {}
    assert [item["folderId"] for item in fake.submissions] == ["NESTED", "NESTED"]
    assert len(fake.folders) == 3


@pytest.mark.parametrize("root_id, subfolder_id, expected", [
    ("MISSING", "", "合集不存在"),
    ("ROOT", "MISSING", "子合集不存在"),
    ("ROOT", "OTHER_CHILD", "不属于当前合集"),
    ("ROOT", "ROOT", "不属于当前合集"),
    ("", "OTHER_CHILD", "先选择已有"),
])
def test_missing_or_wrong_parent_target_is_refused_before_state_or_eagle_writes(job, tmp_path, root_id, subfolder_id, expected):
    fake = FakeEagle()
    fake.folders = [
        {"id": "ROOT", "name": "合集", "parent": ""},
        {"id": "OTHER", "name": "其他合集", "parent": ""},
        {"id": "OTHER_CHILD", "name": "子合集", "parent": "OTHER"},
    ]
    state_dir = tmp_path / "state"
    with fake.client() as client, pytest.raises(EagleError, match=expected):
        client.sync_job(job, state_dir, folder_id=root_id, subfolder_id=subfolder_id)
    assert not any(request.method == "POST" for request in fake.requests)
    assert not (state_dir / "state.json").exists()


def test_requested_library_mismatch_is_refused_without_external_writes(job, tmp_path):
    fake = FakeEagle()
    with fake.client() as client, pytest.raises(EagleError, match="选定.*素材库不同"):
        client.sync_job(job, tmp_path / "state", library_path="/fake/Other.library")
    assert not any(request.method == "POST" for request in fake.requests)


@pytest.mark.parametrize("change", [{"folder_id": "OTHER"}, {"subfolder_id": "OTHER_CHILD"}, {"library_path": "/fake/Other.library"}])
def test_retarget_request_preserves_successful_state_exactly(job, tmp_path, change):
    fake = FakeEagle()
    fake.folders = [
        {"id": "ROOT", "name": "合集", "parent": ""},
        {"id": "CHILD", "name": "子合集", "parent": "ROOT"},
        {"id": "OTHER", "name": "其他合集", "parent": ""},
        {"id": "OTHER_CHILD", "name": "其他子合集", "parent": "OTHER"},
    ]
    state_dir = tmp_path / "state"
    with fake.client() as client:
        client.sync_job(job, state_dir, folder_id="ROOT", subfolder_id="CHILD")
        before = (state_dir / "state.json").read_bytes()
        post_count = sum(request.method == "POST" for request in fake.requests)
        with pytest.raises(EagleError):
            client.sync_job(job, state_dir, **change)
    assert (state_dir / "state.json").read_bytes() == before
    assert sum(request.method == "POST" for request in fake.requests) == post_count
    assert len(fake.submissions) == 1


def test_cross_job_sha_marker_reuses_existing_item_without_import_or_metadata_write(job, tmp_path):
    fake = FakeEagle()
    fake.folders = [{"id": "ROOT", "name": "合集", "parent": ""}, {"id": "CHILD", "name": "包装结构", "parent": "ROOT"}]
    fake.existing_items = [{"id": "EXISTING_IMAGE", "annotation": "Previous job\n" + marker(job["items"][0]["sha256"]), "folders": ["CHILD", "ANOTHER_COLLECTION"], "isDeleted": False}]
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "state", folder_id="ROOT")
    assert result["confirmed"] == result["reused"] == 1
    assert result["newly_submitted"] == result["submitted"] == 0
    assert result["items"][0]["eagle_item_id"] == "EXISTING_IMAGE"
    assert not any(request.method == "POST" for request in fake.requests)
    state = json.loads((tmp_path / "state/state.json").read_text())
    assert state["items"][job["items"][0]["sha256"]]["reused"] is True


def test_sha_marker_in_other_folder_or_trash_does_not_reuse(job, tmp_path):
    fake = FakeEagle()
    fake.folders = [{"id": "ROOT", "name": "合集", "parent": ""}, {"id": "CHILD", "name": "包装结构", "parent": "ROOT"}]
    annotation = marker(job["items"][0]["sha256"])
    fake.existing_items = [{"id": "OTHER_IMAGE", "annotation": annotation, "folders": ["OTHER_FOLDER"]}, {"id": "DELETED_IMAGE", "annotation": annotation, "folders": ["CHILD"], "isDeleted": True}]
    with fake.client() as client:
        result = client.sync_job(job, tmp_path / "state", folder_id="ROOT")
    assert result["reused"] == 0 and result["newly_submitted"] == 1
    assert len(fake.submissions) == 1


def test_legacy_success_state_keeps_original_target_and_idempotence(job, tmp_path):
    fake = FakeEagle()
    state_dir = tmp_path / "state"
    with fake.client() as client:
        first = client.sync_job(job, state_dir)
        state = json.loads((state_dir / "state.json").read_text())
        state.pop("target_mode")
        state.pop("subfolder_id")
        (state_dir / "state.json").write_text(json.dumps(state))
        second = client.sync_job(job, state_dir)
    assert second["folder_id"] == first["folder_id"] and second["subfolder_id"] == ""
    assert second["newly_submitted"] == 0 and second["confirmed"] == 1
    assert len(fake.submissions) == 1 and len(fake.folders) == 2
