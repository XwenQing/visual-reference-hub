import copy
import json
import os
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


@pytest.mark.parametrize("image_count", [1, 4])
def test_planner_can_attach_all_reference_images_in_private_normalized_files(tmp_path, monkeypatch, logged_in, image_count):
    colors = [(180, 40, 20), (20, 40, 180), (40, 180, 20), (180, 180, 20)][:image_count]
    sources = [tmp_path / f"query-{index}.png" for index in range(image_count)]
    for source, color in zip(sources, colors):
        Image.new("RGB", (1400, 900), color).save(source)
    originals = [source.read_bytes() for source in sources]
    calls = []

    def respond(prompt, schema, image_paths, private_dir, event, timeout, attempt):
        calls.append((prompt, list(image_paths)))
        assert len(image_paths) == image_count
        for path, color in zip(image_paths, colors):
            with Image.open(path) as image:
                assert image.format == "JPEG" and image.mode == "RGB" and max(image.size) <= 1024
                assert not image.getexif()
                assert all(abs(actual - expected) < 5 for actual, expected in zip(image.getpixel((100, 100)), color))
        assert all(source.name not in prompt for source in sources)
        assert "every attached reference image" in prompt and "combine complementary reference" in prompt
        assert "written constraints" in prompt
        return json.dumps(valid_plan(), ensure_ascii=False)

    monkeypatch.setattr(ai, "_invoke_codex", respond)
    assert ai.plan_brief("复古包装", ["pinterest"], 8, tmp_path,
                         image_paths=sources) == valid_plan()
    assert len(calls) == 1
    assert [source.read_bytes() for source in sources] == originals
    assert all(not path.exists() for _, attachments in calls for path in attachments)
    assert not list(tmp_path.glob("codex-plan-*"))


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


def test_codex_proxy_environment_uses_existing_loopback_settings_without_mutation():
    inherited = {"PATH": "/bin", "KEEP": "untouched"}
    configured = {"http": "http://127.0.0.1:7897", "https": "http://localhost:7897",
                  "all": "socks5://127.0.0.1:1080", "no": "*.local,10.0.0.0/8"}
    original = copy.deepcopy((inherited, configured))
    result = ai._codex_proxy_environment(inherited, configured, platform="darwin")
    assert result["HTTP_PROXY"] == configured["http"] and result["HTTPS_PROXY"] == configured["https"]
    assert set(result) == {"PATH", "KEEP", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}
    assert set(result["NO_PROXY"].split(",")) == {"*.local", "10.0.0.0/8", "localhost", "127.0.0.1", "::1"}
    assert (inherited, configured) == original


@pytest.mark.parametrize("key", ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "Http_Proxy"])
@pytest.mark.parametrize("value", ["", "http://existing.example:8080"])
def test_explicit_proxy_environment_even_empty_prevents_system_injection(key, value):
    inherited = {key: value, "NO_PROXY": "custom.local"}
    assert ai._codex_proxy_environment(inherited, {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"},
                                      platform="darwin") == inherited


@pytest.mark.parametrize("value", [
    "http://proxy.example:7897", "http://192.168.1.2:7897", "http://127.0.0.1.evil.test:7897",
    "http://user:password@127.0.0.1:7897", "http://127.0.0.1:7897/", "http://127.0.0.1:7897/path",
    "http://127.0.0.1:7897?", "http://127.0.0.1:7897?key=value", "http://127.0.0.1:7897#",
    "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://127.0.0.1:bad", "http://127.0.0.1",
    "socks5://127.0.0.1:7897", "http://127.0.0.1:7897\n", "http://127.0.0.1:7897 ",
    "http://[::1%lo0]:7897", "http://[::ffff:127.0.0.1]:7897", None,
])
def test_invalid_or_nonloopback_system_proxy_is_not_forwarded(value):
    inherited = {"KEEP": "untouched"}
    assert ai._codex_proxy_environment(inherited, {"http": value, "https": value}, platform="darwin") == inherited


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_nonmacos_proxy_environment_is_unchanged(platform):
    inherited = {"KEEP": "untouched"}
    assert ai._codex_proxy_environment(inherited, {"http": "http://127.0.0.1:7897"}, platform=platform) == inherited


@pytest.mark.parametrize("key,value", [("NO_PROXY", "internal.local"), ("no_proxy", ""), ("No_Proxy", "*")])
def test_existing_proxy_bypass_is_preserved_exactly(key, value):
    result = ai._codex_proxy_environment({key: value}, {"https": "https://[::1]:7897", "no": "*.local"}, platform="darwin")
    assert result == {key: value, "HTTPS_PROXY": "https://[::1]:7897"}


def test_only_configured_proxy_protocol_is_injected_and_unsafe_bypass_is_ignored():
    result = ai._codex_proxy_environment({}, {"http": "http://127.0.0.1:7897", "https": "http://remote.test:7897",
                                            "no": "localhost,https://user:pass@example.test,good.local\nBAD"}, platform="darwin")
    assert result == {"HTTP_PROXY": "http://127.0.0.1:7897", "NO_PROXY": "localhost,127.0.0.1,::1"}


def test_fake_codex_child_receives_system_proxy_but_parent_environment_is_unchanged(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.casefold() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}:
            monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", "keep.local")
    monkeypatch.setattr(ai.sys, "platform", "darwin")
    monkeypatch.setattr(ai.urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
    captured = tmp_path / "proxy-environment.json"
    binary = fake_codex(tmp_path, "import json, os, pathlib, sys\n"
        f"pathlib.Path({str(captured)!r}).write_text(json.dumps({{key: os.environ.get(key) for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')}}))\n"
        "out = sys.argv[sys.argv.index('--output-last-message') + 1]\n"
        "pathlib.Path(out).write_text('{\"ok\": true}')\n")
    monkeypatch.setattr(ai, "_ensure_available", lambda: binary)
    before = dict(os.environ)
    assert json.loads(ai._invoke_codex("prompt", {}, [], tmp_path, None, 15, 0)) == {"ok": True}
    assert json.loads(captured.read_text()) == {"HTTP_PROXY": "http://127.0.0.1:7897", "HTTPS_PROXY": "http://127.0.0.1:7897",
                                                "ALL_PROXY": None, "NO_PROXY": "keep.local"}
    assert dict(os.environ) == before


def test_system_proxy_reader_bypasses_no_proxy_only_stdlib_shadow_without_mutating_environment(monkeypatch):
    inherited = {"NO_PROXY": "keep.local", "PATH": "/bin"}
    monkeypatch.setattr(ai.os, "environ", inherited)
    monkeypatch.setattr(ai.sys, "platform", "darwin")
    monkeypatch.setattr(ai.urllib.request, "getproxies", lambda: {"no": "keep.local"})
    monkeypatch.setattr(ai.urllib.request, "getproxies_macosx_sysconf", lambda: {"https": "http://127.0.0.1:7897"}, raising=False)
    result = ai._codex_subprocess_environment()
    assert result == {**inherited, "HTTPS_PROXY": "http://127.0.0.1:7897"}
    assert inherited == {"NO_PROXY": "keep.local", "PATH": "/bin"}


@pytest.mark.parametrize("platform,inherited", [("linux", {}), ("darwin", {"HTTPS_PROXY": ""})])
def test_unnecessary_system_proxy_read_is_skipped(monkeypatch, platform, inherited):
    monkeypatch.setattr(ai.os, "environ", inherited)
    monkeypatch.setattr(ai.sys, "platform", platform)
    monkeypatch.setattr(ai.urllib.request, "getproxies", lambda: pytest.fail("must respect explicit settings and non-macOS"))
    assert ai._codex_subprocess_environment() == inherited


def test_unreadable_system_proxy_settings_preserve_original_environment(monkeypatch):
    inherited = {"PATH": "/bin"}
    monkeypatch.setattr(ai.os, "environ", inherited)
    monkeypatch.setattr(ai.sys, "platform", "darwin")
    def broken():
        raise OSError("private system configuration")
    monkeypatch.setattr(ai.urllib.request, "getproxies", broken)
    assert ai._codex_subprocess_environment() == inherited
