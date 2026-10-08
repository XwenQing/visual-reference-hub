import io
import json
import threading
import zipfile
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA", tmp_path)
    app.CANCEL.clear()
    return tmp_path


def fixture_image():
    out = io.BytesIO()
    image = Image.new("RGB", (480, 360), "#8899ab")
    for y in range(60, 300):
        for x in range(90, 390):
            image.putpixel((x, y), ((x * 5) % 256, (y * 7) % 256, (x + y) % 256))
    image.save(out, "PNG")
    return out.getvalue()


def test_pipeline_keeps_successful_sources_when_one_fails(isolated_data, monkeypatch):
    import collectors
    def source(name, queries, limit, settings):
        if name == "pinterest":
            raise collectors.SourceError("需要登录")
        return [collectors.Candidate(name, "测试夹具", "https://example.org/sample.png", "https://example.org/reference")]
    monkeypatch.setattr(collectors, "search_source", source)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image(), headers={"content-type": "image/png"}))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", ai_mode="none", sources=["pinterest", "huaban"], limit=2, eagle_import=False)
    job = app.make_job(body)
    result = app.execute_job(job["id"], body)
    assert result["status"] == "partial"
    assert len(result["items"]) == 1
    assert result["items"][0]["source_url"] == "https://example.org/reference"
    assert Path(result["items"][0]["local_path"]).is_file()
    assert any("Pinterest" in warning for warning in result["warnings"])


def test_duplicate_keeps_secondary_provenance(isolated_data, monkeypatch):
    import collectors
    def source(name, queries, limit, settings):
        return [collectors.Candidate(name, "夹具", f"https://example.org/{name}.png", f"https://example.org/{name}")]
    monkeypatch.setattr(collectors, "search_source", source)
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image()))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", ai_mode="none", sources=["huaban", "artstation"], limit=2, eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert len(result["items"]) == 1
    assert result["duplicate_count"] == 1
    assert result["items"][0]["duplicate_sources"] == [{"source": "artstation", "source_url": "https://example.org/artstation"}]
    assert Path(result["items"][0]["local_path"]).is_file()


def test_export_is_portable_and_categories_cannot_escape_archive(isolated_data):
    job = app.make_job(app.NewJob(brief="<script>alert(1)</script>", ai_mode="none"))
    file = app.job_dir(job["id"]) / "images" / "fixture.png"
    file.parent.mkdir()
    file.write_bytes(fixture_image())
    job["status"] = "complete"
    job["items"] = [{"id": "fixture", "title": "<unsafe>", "category": "../甲/乙", "filename": "fixture.png", "source": "fixture", "source_url": "https://example.org", "local_path": str(file)}]
    app.write_job(job)
    response = app.export_zip(job["id"])
    with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
        names = archive.namelist()
        assert "index.html" in names and "manifest.json" in names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["items"][0]["file"] in names
        assert all(".." not in part for name in names for part in Path(name).parts)
        assert "<script>" not in archive.read("index.html").decode()


def test_local_api_edit_persists_and_cross_origin_is_rejected(isolated_data):
    job = app.make_job(app.NewJob(brief="参考图片"))
    job["status"] = "complete"
    job["items"] = [{"id": "image1", "starred": False, "category": "待分类"}]
    app.write_job(job)
    with TestClient(app.app) as client:
        response = client.patch(f"/api/jobs/{job['id']}/items/image1", json={"starred": True})
        assert response.status_code == 200 and response.json()["starred"] is True
        assert app.read_job(job["id"])["items"][0]["starred"] is True
        bad = client.post("/api/jobs", json={"brief": "恶意请求"}, headers={"Origin": "https://another-site.example"})
        assert bad.status_code == 403


def test_ai_failure_preserves_downloads_as_unclassified(isolated_data, monkeypatch):
    import collectors
    import ai_engine
    monkeypatch.setattr(ai_engine, "plan_brief", lambda *args, **kwargs: {"keywords": ["test"], "categories": ["包装"], "intent": "test"})
    def unavailable(*args, **kwargs):
        raise RuntimeError("AI 超时")
    monkeypatch.setattr(ai_engine, "classify_images", unavailable)
    monkeypatch.setattr(collectors, "search_source", lambda *args, **kwargs: [collectors.Candidate("huaban", "夹具", "https://example.org/sample.png", "https://example.org/reference")])
    monkeypatch.setattr(app, "check_public_url", lambda url: None)
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=fixture_image()))
    monkeypatch.setattr(app.httpx, "Client", lambda **kwargs: original_client(transport=transport, **kwargs))
    body = app.NewJob(brief="测试素材", sources=["huaban"], limit=1, ai_mode='codex', eagle_import=False)
    result = app.execute_job(app.make_job(body)["id"], body)
    assert result["status"] == "partial"
    assert result["items"][0]["analysis_status"] == "pending"
    assert result["items"][0]["score"] is None
    assert "AI 分类未完成" in " ".join(result["warnings"])


def test_different_solid_colors_are_not_near_duplicates():
    blue = {"width": 400, "height": 400, "sha256": "blue", "dhash": "0" * 16, "visual_fingerprint": [0, 0, 255] * 64}
    red = {**blue, "sha256": "red", "visual_fingerprint": [255, 0, 0] * 64}
    assert app.find_duplicate(red, [blue]) is None


def test_recovery_marks_jobs_without_live_owner_as_interrupted(isolated_data):
    job = app.make_job(app.NewJob(brief="中断任务"))
    del job['owner_pid']
    app.write_job(job)
    app.recover_interrupted_jobs()
    recovered = app.read_job(job['id'])
    assert recovered['status'] == 'failed'
    assert '上次进程已退出' in recovered['warnings'][0]


def test_eagle_confirmation_is_persisted_and_repeat_import_reports_skips(isolated_data, monkeypatch):
    import eagle_bridge
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none'))
    job['status'] = 'complete'
    job['items'] = [{'id': 'one', 'category': '包装', 'title': 'reference'}]
    app.write_job(job)
    class FakeEagle:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def sync_job(self, job, state_dir, folder_name='', on_progress=None):
            return {'status': 'complete', 'confirmed': 1, 'total': 1, 'newly_submitted': 0,
                    'pending': 0, 'folder_id': 'folder1', 'folder_name': '包装参考'}
    monkeypatch.setattr(eagle_bridge, 'EagleClient', FakeEagle)
    result = app.run_eagle(job['id'])
    assert result['status'] == 'complete' and result['skipped'] == 1
    saved = app.read_job(job['id'])
    assert saved['eagle']['folder_id'] == 'folder1'
    assert saved['status'] == 'complete'


def test_eagle_failure_keeps_existing_images_and_partial_status(isolated_data, monkeypatch):
    import eagle_bridge
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none'))
    job['status'] = 'complete'
    job['items'] = [{'id': 'one', 'category': '包装', 'title': 'reference'}]
    app.write_job(job)
    class FakeEagle:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def sync_job(self, *args, **kwargs): raise RuntimeError('Eagle 未打开')
    monkeypatch.setattr(eagle_bridge, 'EagleClient', FakeEagle)
    result = app.run_eagle(job['id'])
    saved = app.read_job(job['id'])
    assert result['status'] == 'failed' and len(saved['items']) == 1
    assert saved['status'] == 'partial'


def test_public_api_settings_never_exposes_secret(isolated_data, monkeypatch):
    import api_settings
    monkeypatch.setattr(api_settings, 'CONFIG_PATH', isolated_data / 'config' / 'ai.json')
    api_settings.save_config({'base_url': 'https://example.org/v1', 'model': 'test', 'api_key': 'secret-fixture-only'})
    with TestClient(app.app) as client:
        response = client.get('/api/settings/ai')
    assert response.status_code == 200 and response.json()['key_configured']
    assert 'secret-fixture-only' not in response.text


def test_invalid_secret_input_is_not_echoed_by_validation(isolated_data):
    with TestClient(app.app) as client:
        response = client.post('/api/settings/ai', json={'api_key': ['secret-fixture-only']})
    assert response.status_code == 422
    assert 'secret-fixture-only' not in response.text
