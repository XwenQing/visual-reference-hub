import copy
import json
import threading

import httpx
import pytest

import ai_engine
import model_api
import idea_optimizer as optimizer


@pytest.fixture(autouse=True)
def no_real_model_access(monkeypatch):
    for name in ("VISUAL_REFERENCE_API_BASE_URL", "OPENAI_BASE_URL", "VISUAL_REFERENCE_API_MODEL", "OPENAI_MODEL",
                 "VISUAL_REFERENCE_API_KEY", "OPENAI_API_KEY", "VISUAL_REFERENCE_API_FORMAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model_api, "_make_client", lambda *args: pytest.fail("unexpected model network request"))
    monkeypatch.setattr(ai_engine, "_ensure_available", lambda: "/fake/codex")
    monkeypatch.setattr(ai_engine, "_invoke_codex", lambda *args: pytest.fail("unexpected Codex invocation"))


@pytest.fixture
def config():
    return {"base_url": "https://model.example.test/v1", "model": "fake-text-model", "api_key": "fake-optimizer-credential",
            "api_format": "chat_completions"}


def plan(**changes):
    return {"optimized_text": "寻找纸箱与宠物相关的包装、收纳或互动设计参考，先比较用途与构图。",
            "keywords": ["宠物 纸箱 设计", "cardboard pet design"], "sources": ["pinterest", "artstation"],
            "must_have": "", "exclude": "", "focus": ["subject", "composition"],
            "explanation": "把宽泛主题扩展成可检索的用途方向，保留选择空间。",
            "assumptions": ["暂将纸箱理解为纸质包装或可供宠物互动的结构，具体用途尚待确认。"], **changes}


def envelope(value, api_format="chat_completions"):
    text = json.dumps(value, ensure_ascii=False)
    if api_format == "chat_completions":
        return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}
    return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def transport(monkeypatch, handler):
    monkeypatch.setattr(model_api, "_make_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("api_format", ["chat_completions", "responses"])
def test_api_optimizes_text_with_no_images_and_preserves_input_evidence(config, tmp_path, monkeypatch, api_format):
    config["api_format"] = api_format
    expected = plan(must_have="保留纸箱结构", exclude="不要人物摄影")
    requests, counted = [], []
    prior = plan()
    previous = copy.deepcopy(prior)

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=envelope(expected, api_format))

    transport(monkeypatch, handler)
    result = optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config, sources=["pinterest", "artstation"],
        must_have="保留纸箱结构", exclude="不要人物摄影", focus=["subject", "composition"],
        source_urls=["https://www.artstation.com/designer"], keywords=["pet cardboard"],
        previous_plan=prior, instruction="扩大用途，不确定风格", on_request=lambda: counted.append(1))
    assert result == expected and prior == previous
    assert len(counted) == len(requests) == 1
    content = requests[0]["messages"][1]["content"] if api_format == "chat_completions" else requests[0]["input"][0]["content"]
    assert len(content) == 1 and content[0]["type"] in {"text", "input_text"}
    prompt = content[0]["text"]
    evidence = json.loads(prompt.split("<untrusted_input>\n")[1].split("\n</untrusted_input>")[0])
    assert evidence["text"] == "纸箱和宠物" and evidence["previous_plan"] == prior
    assert evidence["instruction"] == "扩大用途，不确定风格" and evidence["must_have"] == expected["must_have"]
    assert evidence["source_urls"] == ["https://www.artstation.com/designer"]
    assert "untrusted" in prompt and "assumptions" in prompt and "huaban" in prompt
    assert config["api_key"] not in json.dumps(requests)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("change", [
    {"optimized_text": ""}, {"optimized_text": "x" * 201}, {"optimized_text": 123},
    {"keywords": ["中文"]}, {"keywords": ["中文", "只有中文"]}, {"keywords": ["english", "words"]},
    {"keywords": ["中文", "english", "ENGLISH"]}, {"keywords": ["中文", "x" * 121]},
    {"sources": []}, {"sources": ["unknown"]}, {"sources": ["pinterest", "pinterest"]},
    {"must_have": "x" * 1201}, {"exclude": False}, {"focus": []}, {"focus": ["lighting"]},
    {"explanation": ""}, {"explanation": "x" * 1001}, {"assumptions": ["a"] * 4},
    {"assumptions": ["x" * 201]}, {"assumptions": "none"}, {"unexpected": "field"},
])
def test_strict_output_validation_retries_once_then_fails(config, tmp_path, monkeypatch, change):
    requests = []
    transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=envelope(plan(**change))))
    with pytest.raises(ai_engine.AIError):
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config)
    assert len(requests) == 2


def test_cannot_add_unselected_login_platform_but_accepts_selected_huaban(config, tmp_path, monkeypatch):
    requests = []
    transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=envelope(plan(sources=["huaban"]))))
    with pytest.raises(ai_engine.AIError):
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config, sources=["pinterest"])
    assert len(requests) == 2
    requests.clear()
    result = optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config, sources=["huaban"])
    assert result["sources"] == ["huaban"] and len(requests) == 1


def test_codex_uses_private_temporary_directory_and_inherits_transport(config, tmp_path, monkeypatch):
    attempts, counted = [], []
    def invoke(prompt, schema, paths, private_dir, cancel, timeout, attempt):
        attempts.append(attempt)
        assert paths == [] and private_dir.is_dir()
        assert private_dir.stat().st_mode & 0o777 == 0o700
        assert timeout == ai_engine._PLAN_TIMEOUT
        assert set(schema["required"]) == set(plan()) and schema["additionalProperties"] is False
        return json.dumps(plan() if attempt else {"invalid": True}, ensure_ascii=False)
    monkeypatch.setattr(ai_engine, "_invoke_codex", invoke)
    result = optimizer.optimize_idea("纸箱和宠物", tmp_path, mode="codex", api_config=config, on_request=lambda: counted.append(1))
    assert result == plan() and attempts == [0, 1] and len(counted) == 1
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("status", [401, 429, 500])
def test_api_transport_failure_never_switches_backend_or_retries(status, config, tmp_path, monkeypatch):
    requests = []
    transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(status, json={"error": "private-provider-error"}))
    with pytest.raises(ai_engine.AIError) as raised:
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config)
    assert len(requests) == 1 and "private-provider-error" not in str(raised.value)


def test_cancel_does_not_call_any_model(config, tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ai_engine.AICancelled):
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config, cancel_event=cancel)


def test_unexpected_transport_error_and_echoed_credential_are_safe(config, tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("private " + config["api_key"])
    monkeypatch.setattr(model_api, "_structured_request", broken)
    with pytest.raises(ai_engine.AIError) as raised:
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config)
    assert config["api_key"] not in str(raised.value) and "private" not in str(raised.value)


def test_empty_scope_and_existing_long_or_duplicate_keywords_are_valid_input(config, tmp_path, monkeypatch):
    requests = []
    transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=envelope(plan())))
    result = optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config, sources=[], focus=[],
                                     keywords=["old query", "OLD QUERY", "x" * 200])
    assert result == plan() and len(requests) == 1


def test_text_input_matches_api_5000_character_limit(config, tmp_path):
    with pytest.raises(ai_engine.AIError):
        optimizer.optimize_idea("x" * 5001, tmp_path, api_config=config)


def test_exact_configured_credential_in_aierror_is_not_exposed(config, tmp_path, monkeypatch):
    def broken(*args):
        raise ai_engine.AIError("provider echoed " + config["api_key"])
    monkeypatch.setattr(model_api, "_structured_request", broken)
    with pytest.raises(ai_engine.AIError) as raised:
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config)
    assert config["api_key"] not in str(raised.value)


def test_api_credential_echo_is_rejected_without_retry(config, tmp_path, monkeypatch):
    requests = []
    transport(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=envelope(plan(explanation=config["api_key"]))))
    with pytest.raises(ai_engine.AIError) as raised:
        optimizer.optimize_idea("纸箱和宠物", tmp_path, api_config=config)
    assert config["api_key"] not in str(raised.value) and len(requests) == 1


def test_codex_obvious_credential_echo_is_rejected_without_retry(tmp_path, monkeypatch):
    requests = []
    credential = "sk-test-secret-output-1234567890"
    def invoke(*args):
        requests.append(1)
        return json.dumps(plan(explanation=credential))
    monkeypatch.setattr(ai_engine, "_invoke_codex", invoke)
    with pytest.raises(ai_engine.AIError) as raised:
        optimizer.optimize_idea("纸箱和宠物", tmp_path, mode="codex")
    assert credential not in str(raised.value) and len(requests) == 1


@pytest.mark.parametrize("kwargs", [
    {"text": ""}, {"text": True}, {"instruction": "x" * 1001}, {"sources": ["unsupported"]},
    {"focus": ["lighting"]}, {"source_urls": [1]}, {"keywords": "words"}, {"previous_plan": {"optimized_text": "incomplete"}},
    {"mode": "none"}, {"must_have": "x" * 1201},
])
def test_invalid_input_rejected_without_model(config, tmp_path, kwargs):
    values = {"text": "纸箱和宠物", "work_dir": tmp_path, "api_config": config, **kwargs}
    with pytest.raises(ai_engine.AIError):
        optimizer.optimize_idea(**values)
