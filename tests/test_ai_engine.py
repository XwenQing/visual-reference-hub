import copy
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from PIL import Image
import pytest

import ai_engine as ai


@pytest.fixture
def logged_in(monkeypatch):
    monkeypatch.setattr(ai, "_ensure_available", lambda: "/fake/codex")


def valid_plan():
    return {
        "keywords": ["中秋 礼盒 国风", "mid autumn gift box packaging"],
        "categories": ["包装", "主视觉", "配色"],
        "intent": "寻找适合年轻用户的中秋礼盒参考。",
    }


def valid_record(identifier):
    return {
        "id": identifier, "category": "包装", "tags": ["礼盒", "国风"],
        "palette": ["#fedcba", "#102030"], "reason": "礼盒结构与需求相关。", "score": 88,
    }


def make_item(tmp_path, identifier="ref-1"):
    path = tmp_path / f"{identifier}.png"
    Image.new("RGBA", (1600, 900), (200, 30, 80, 180)).save(path)
    return {
        "id": identifier, "source": "pinterest", "title": "礼盒参考",
        "source_url": "https://www.pinterest.com/pin/123/", "local_path": str(path),
        "width": 1600, "height": 900,
    }


def fake_codex(tmp_path, body):
    path = tmp_path / "fake-codex"
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(0o700)
    return str(path)


def test_status_uses_chatgpt_login_and_caches_without_model_call(monkeypatch):
    calls = []
    monkeypatch.setattr(ai, "_STATUS_CACHE", None)
    monkeypatch.setattr(ai, "_codex_binary", lambda: "/fake/codex")

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="Logged in using ChatGPT\n")

    monkeypatch.setattr(ai.subprocess, "run", run)
    assert ai.ai_status()["available"] is True
    copied_status = ai.ai_status()
    copied_status["available"] = False
    assert ai.ai_status()["available"] is True
    assert calls == [["/fake/codex", "login", "status"]]


def test_status_does_not_silently_use_api_key_login(monkeypatch):
    monkeypatch.setattr(ai, "_STATUS_CACHE", None)
    monkeypatch.setattr(ai, "_codex_binary", lambda: "/fake/codex")
    monkeypatch.setattr(ai.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="Logged in using an API key\n", stderr="",
    ))
    assert ai.ai_status()["available"] is False


@pytest.mark.parametrize("change", [
    {"extra": "unexpected"},
    {"keywords": ["gift box", "packaging"]},
    {"keywords": ["中秋", "gift box", "gift box"]},
    {"categories": ["包装", "包装"]},
    {"intent": ""},
])
def test_planner_rejects_invalid_or_non_bilingual_output(change):
    value = valid_plan()
    value.update(change)
    with pytest.raises(ai._OutputShapeError):
        ai._validate_plan(value)


@pytest.mark.parametrize("score", [True, -1, 101, 8.5, None, "88"])
def test_classification_rejects_invalid_score(score):
    record = valid_record("ref-1")
    record["score"] = score
    with pytest.raises(ai._OutputShapeError):
        ai._validate_classification({"items": [record]}, ["ref-1"], ["包装"])


@pytest.mark.parametrize("records", [
    [valid_record("hallucinated-id")],
    [],
    [valid_record("ref-1"), valid_record("ref-1")],
])
def test_classification_requires_exact_ids_with_no_duplicates(records):
    with pytest.raises(ai._OutputShapeError):
        ai._validate_classification({"items": records}, ["ref-1"], ["包装"])


def test_classification_rejects_wrong_category_color_and_extra_fields():
    for field, value in (("category", "不存在"), ("palette", ["red"]), ("secret", "x")):
        record = valid_record("ref-1")
        record[field] = value
        with pytest.raises(ai._OutputShapeError):
            ai._validate_classification({"items": [record]}, ["ref-1"], ["包装"])


def test_verified_records_return_in_original_order():
    records = ai._validate_classification(
        {"items": [valid_record("ref-2"), valid_record("ref-1")]},
        ["ref-1", "ref-2"], ["包装"],
    )
    assert [record["id"] for record in records] == ["ref-1", "ref-2"]
    assert records[0]["analysis_status"] == "complete"
    assert records[0]["palette"] == ["#FEDCBA", "#102030"]


def test_only_shape_failures_retry_at_most_once(tmp_path, monkeypatch):
    calls = []

    def bad(*args):
        calls.append(args)
        return '{"items": []}'

    monkeypatch.setattr(ai, "_invoke_codex", bad)
    with pytest.raises(ai.AIError, match="已重试一次"):
        ai._structured_request("prompt", {}, ai._validate_plan, [], tmp_path, None, 1)
    assert len(calls) == 2
    calls.clear()

    def network_failure(*args):
        calls.append(args)
        raise ai.AIError("Codex 网络连接失败")

    monkeypatch.setattr(ai, "_invoke_codex", network_failure)
    with pytest.raises(ai.AIError, match="网络"):
        ai._structured_request("prompt", {}, ai._validate_plan, [], tmp_path, None, 1)
    assert len(calls) == 1


def test_single_shape_retry_can_recover(tmp_path, monkeypatch):
    responses = iter(["not JSON", json.dumps(valid_plan(), ensure_ascii=False)])
    monkeypatch.setattr(ai, "_invoke_codex", lambda *args: next(responses))
    assert ai._structured_request("prompt", {}, ai._validate_plan, [], tmp_path, None, 1) == valid_plan()


def test_cancelled_input_never_invokes_codex(tmp_path, monkeypatch):
    event = threading.Event()
    event.set()
    monkeypatch.setattr(ai, "_invoke_codex", lambda *args: pytest.fail("must not run a model"))
    with pytest.raises(ai.AICancelled):
        ai.plan_brief("中秋礼盒", ["pinterest"], 10, tmp_path, event)


def test_missing_chatgpt_login_is_actionable_and_never_runs_model(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "ai_status", lambda: {
        "available": False, "provider": "codex", "detail": "请先登录 ChatGPT。",
    })
    monkeypatch.setattr(ai, "_codex_binary", lambda: "/fake/codex")
    monkeypatch.setattr(ai, "_invoke_codex", lambda *args: pytest.fail("must not run a model"))
    with pytest.raises(ai.AIUnavailable, match="登录"):
        ai.plan_brief("中秋礼盒", ["pinterest"], 10, tmp_path)


def test_classifier_inspects_bounded_images_preserves_metadata_and_reports_progress(
    tmp_path, monkeypatch, logged_in,
):
    items = [make_item(tmp_path, f"ref-{index}") for index in range(7)]
    originals = copy.deepcopy(items)
    calls = []
    progress = []

    def respond(prompt, schema, image_paths, private_dir, event, timeout, attempt):
        assert len(image_paths) <= 6
        assert private_dir.stat().st_mode & 0o777 == 0o700
        assert "Do not invoke tools" in prompt
        for image_path in image_paths:
            with Image.open(image_path) as image:
                assert max(image.size) <= 1024
                assert image.mode == "RGB"
                assert not image.getexif()
        ids = schema["properties"]["items"]["items"]["properties"]["id"]["enum"]
        calls.append(list(image_paths))
        return json.dumps({"items": [valid_record(identifier) for identifier in reversed(ids)]})

    monkeypatch.setattr(ai, "_invoke_codex", respond)
    result = ai.classify_images(
        "年轻国风中秋礼盒", items, ["包装", "主视觉"], tmp_path,
        on_progress=lambda completed, total: progress.append((completed, total)),
    )
    assert len(calls) == 2
    assert progress == [(6, 7), (7, 7)]
    assert items == originals
    assert [item["id"] for item in result] == [item["id"] for item in items]
    assert all(item["source_url"] == originals[index]["source_url"] for index, item in enumerate(result))
    assert all(item["analysis_status"] == "complete" and item["score"] == 88 for item in result)
    assert not any(path.exists() for paths in calls for path in paths)


def test_unreadable_image_fails_without_fake_success(tmp_path, monkeypatch, logged_in):
    item = make_item(tmp_path)
    Path(item["local_path"]).write_text("not an image", encoding="utf-8")
    monkeypatch.setattr(ai, "_invoke_codex", lambda *args: pytest.fail("must not analyse corrupt bytes"))
    with pytest.raises(ai.AIError, match="无法读取"):
        ai.classify_images("礼盒", [item], ["包装"], tmp_path)


def test_later_batch_failure_retains_only_verified_earlier_results(tmp_path, monkeypatch, logged_in):
    items = [make_item(tmp_path, f"ref-{index}") for index in range(7)]
    original_items = copy.deepcopy(items)
    call_count = 0

    def respond(prompt, schema, image_paths, private_dir, event, timeout, attempt):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise ai.AIError("Codex 网络连接失败")
        ids = schema["properties"]["items"]["items"]["properties"]["id"]["enum"]
        return json.dumps({"items": [valid_record(identifier) for identifier in ids]})

    monkeypatch.setattr(ai, "_invoke_codex", respond)
    with pytest.raises(ai.AIError) as error:
        ai.classify_images("礼盒", items, ["包装"], tmp_path)
    assert call_count == 2
    assert [item["id"] for item in error.value.partial_items] == [item["id"] for item in items[:6]]
    assert all(item["analysis_status"] == "complete" for item in error.value.partial_items)
    assert items == original_items
    assert "analysis_status" not in items[-1]


def test_cancel_at_last_progress_callback_reports_cancellation_with_verified_partial(
    tmp_path, monkeypatch, logged_in,
):
    item = make_item(tmp_path)
    event = threading.Event()
    monkeypatch.setattr(ai, "_invoke_codex", lambda *args: json.dumps({"items": [valid_record(item["id"])]}))
    with pytest.raises(ai.AICancelled) as error:
        ai.classify_images("礼盒", [item], ["包装"], tmp_path, cancel_event=event,
                           on_progress=lambda *args: event.set())
    assert len(error.value.partial_items) == 1
    assert error.value.partial_items[0]["analysis_status"] == "complete"


def test_cli_uses_fixed_argv_stdin_read_only_and_preserves_default_model(tmp_path, monkeypatch):
    captured = tmp_path / "argv.json"
    output_prompt = tmp_path / "prompt.txt"
    body = (
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(captured)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        f"pathlib.Path({str(output_prompt)!r}).write_text(sys.stdin.read())\n"
        "out = sys.argv[sys.argv.index('--output-last-message') + 1]\n"
        "pathlib.Path(out).write_text('{\"ok\": true}')\n"
    )
    binary = fake_codex(tmp_path, body)
    monkeypatch.setattr(ai, "_ensure_available", lambda: binary)
    prompt = 'user evidence: $(touch NEVER) `touch NEVER` " ; \n private data'
    raw = ai._invoke_codex(prompt, {}, [], tmp_path, None, 15, 0)
    assert json.loads(raw) == {"ok": True}
    argv = json.loads(captured.read_text())
    assert argv[0] == "exec"
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert "--ephemeral" in argv and "--skip-git-repo-check" in argv
    assert "--model" not in argv and "--ignore-user-config" not in argv
    assert prompt not in argv and output_prompt.read_text() == prompt
    assert not (tmp_path / "NEVER").exists()


def test_process_failure_logs_never_expose_secrets(tmp_path, monkeypatch):
    binary = fake_codex(tmp_path, "import sys\nprint('sk-private-example Bearer private-token')\nsys.exit(1)\n")
    monkeypatch.setattr(ai, "_ensure_available", lambda: binary)
    with pytest.raises(ai.AIError) as error:
        ai._invoke_codex("prompt", {}, [], tmp_path, None, 15, 0)
    assert "private" not in str(error.value) and "Bearer" not in str(error.value)
    assert "未能完成" in str(error.value)


@pytest.mark.parametrize("cancel", [True, False])
def test_running_process_is_reaped_on_cancel_or_timeout(tmp_path, monkeypatch, cancel):
    binary = fake_codex(tmp_path, "import time\ntime.sleep(30)\n")
    monkeypatch.setattr(ai, "_ensure_available", lambda: binary)
    processes = []
    original_popen = subprocess.Popen

    def popen(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(ai.subprocess, "Popen", popen)
    event = threading.Event()
    timer = threading.Timer(0.1, event.set) if cancel else None
    if timer:
        timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(ai.AICancelled if cancel else ai.AIError):
            ai._invoke_codex("prompt", {}, [], tmp_path, event, 3 if cancel else 0.1, 0)
    finally:
        if timer:
            timer.cancel()
    assert time.monotonic() - started < 5
    assert len(processes) == 1 and processes[0].poll() is not None


def test_schema_objects_are_strict_and_all_properties_required():
    for schema in (ai._PLAN_SCHEMA, ai._classification_schema(["ref-1"], ["包装"])):
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
    item_schema = ai._classification_schema(["ref-1"], ["包装"])["properties"]["items"]["items"]
    assert item_schema["additionalProperties"] is False
    assert set(item_schema["required"]) == set(item_schema["properties"])
