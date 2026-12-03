import base64
import fcntl
import json
import threading
import time
from pathlib import Path

import pytest

import huaban_browser as hb


class Resp:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http")

    def json(self):
        return self._body


class HTTP:
    def __init__(self):
        self.closed = []
        self.created = []
        self.requested = []
        self.browser_url = "ws://127.0.0.1:9335/devtools/browser/owner"
        self.protocol = {"domains": [{"domain": "Target", "commands": [{
            "name": "createTarget", "parameters": [
                {"name": "url", "type": "string"},
                {"name": "background", "type": "boolean"},
                {"name": "hidden", "type": "boolean"},
            ],
        }]}]}

    def get(self, url, **kwargs):
        self.requested.append(url)
        if url.endswith("/json/version"):
            return Resp({"webSocketDebuggerUrl": self.browser_url})
        if url.endswith("/json/protocol"):
            return Resp(self.protocol)
        if url.endswith("/json/list"):
            return Resp([{"id": "tab", "type": "page", "url": "https://huaban.com/search?q=x", "webSocketDebuggerUrl": "ws://127.0.0.1:9335/devtools/page/tab"}])
        if "/json/close/" in url:
            self.closed.append(url)
            raise AssertionError("HTTP target cleanup must not be used")
        raise AssertionError(url)

    def put(self, url, **kwargs):
        self.created.append(url)
        raise AssertionError("HTTP /json/new can steal browser focus")

    def delete(self, *args, **kwargs):
        self.closed.append(args[0])
        return Resp({})


class FakeWS:
    def __init__(self, value):
        self.value = value
        self.sent = []
        self.closed = False
        self.owner = None

    def send(self, payload):
        if self.owner is not None:
            assert not self.owner.closed, "Hidden target owner must survive page evaluation"
        self.sent.append(json.loads(payload))

    def settimeout(self, _):
        pass

    def recv(self):
        if self.owner is not None:
            assert not self.owner.closed
        expression = self.sent[-1]["params"]["expression"]
        value = {"origin": "https://huaban.com", "ready": "complete"} if "document.readyState" in expression else self.value
        return json.dumps({"id": 1, "result": {"result": {"type": "object", "value": value}}})

    def close(self):
        if self.owner is not None:
            assert not self.owner.closed
        self.closed = True


class FakeOwnerWS:
    def __init__(self, *, target_id="created-tab", create_error=None, close_error=None):
        self.target_id = target_id
        self.create_error = create_error
        self.close_error = close_error
        self.sent = []
        self.closed = False

    def send(self, payload):
        assert not self.closed
        self.sent.append(json.loads(payload))

    def settimeout(self, _):
        pass

    def recv(self):
        command = self.sent[-1]
        creating = command["method"] == "Target.createTarget"
        error = self.create_error if creating else self.close_error
        if isinstance(error, Exception):
            raise error
        if error is not None:
            return json.dumps({"id": command["id"], "error": error})
        result = {"targetId": self.target_id} if creating else {"success": True}
        return json.dumps({"id": command["id"], "result": result})

    def close(self):
        self.closed = True


def install_websockets(monkeypatch, page=None, owner=None, connections=None):
    owner = owner or FakeOwnerWS()
    if page is not None:
        page.owner = owner
    def connect(url, **kwargs):
        if connections is not None:
            connections.append(url)
        if url == "ws://127.0.0.1:9335/devtools/browser/owner":
            return owner
        assert url == "ws://127.0.0.1:9335/devtools/page/created-tab"
        assert page is not None and not owner.closed
        return page
    monkeypatch.setattr(hb, "websocket", type("W", (), {"create_connection": connect}))
    return owner


def assert_owner_cleanup(b, owner):
    assert b.opener.created == [] and b.opener.closed == []
    assert [command["method"] for command in owner.sent] == ["Target.createTarget", "Target.closeTarget"]
    assert owner.sent[-1]["params"] == {"targetId": "created-tab"}
    assert owner.closed


def bridge(tmp_path):
    b = hb.HuabanBrowserBridge(config_dir=tmp_path, opener=HTTP())
    return b


def test_media_urls_use_current_cdn_first_and_preserve_signature():
    urls = hb._media_urls("https://gd-hbimg-edge.huaban.com/image.png?auth_key=sample&x=1")
    assert urls[0] == "https://gd-hbimg-edge.huabanimg.com/image.png?auth_key=sample&x=1"
    assert len(urls) == len(set(urls)) == 4


def test_search_runs_in_new_huaban_tab_and_bounds_input(monkeypatch, tmp_path):
    response = {"pins": [{"pin_id": 1, "file": {"url": "https://gd-hbimg-edge.huabanimg.com/a.jpg"}}]}
    ws = FakeWS(response)
    owner = install_websockets(monkeypatch, ws)
    b = bridge(tmp_path)
    result = b.search(["海报"], limit=3, deadline=time.monotonic() + 3)
    assert result == [response]
    assert owner.sent[0]["params"] == {"url": "https://huaban.com/robots.txt", "background": True, "hidden": True}
    assert_owner_cleanup(b, owner)
    sent = ws.sent[-1]["params"]["expression"]
    assert "credentials:\"include\"" in sent
    assert "v3/search/file" in sent
    assert b.opener.requested == ["http://127.0.0.1:9335/json/version", "http://127.0.0.1:9335/json/protocol"]


def test_timeout_error_reports_retry_without_claiming_login_failure():
    message = hb.user_error(hb.HuabanBrowserError("browser request timed out"), "搜索")
    assert "超时" in message and "重试" in message and "登录" not in message
    assert "private" not in hb.user_error(RuntimeError("private page response"), "下载")


@pytest.mark.parametrize("status, code", [(401, "login_required"), (403, "verification_required")])
def test_media_refusal_does_not_claim_browser_login_failure(status, code):
    exc = hb.HuabanBrowserError("private page response", code=code, http_status=status)
    message = hb.user_error(exc, "下载")
    assert f"HTTP{status}" in message and "图片服务器拒绝" in message
    assert "链接过期" in message and "CDN限制" in message
    assert "登录" not in message and "private" not in message
    assert ("登录" if status == 401 else "验证") in hb.user_error(exc, "搜索")


@pytest.mark.parametrize("status, code", [(401, "login_required"), (403, "verification_required"),
                                           (429, "rate_limited"), (567, "cdn_blocked"), (503, "network_error")])
def test_fetch_envelope_preserves_safe_http_reason_without_page_body(monkeypatch, tmp_path, status, code):
    ws = FakeWS({"__reference_hub_error": {"kind": "http", "status": status, "body": "private-page-response"}})
    owner = install_websockets(monkeypatch, ws)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == code and caught.value.http_status == status
    assert "private" not in str(caught.value) and "private" not in hb.user_error(caught.value, "搜索")
    assert_owner_cleanup(b, owner)


def test_cdn_protection_stops_download_without_requesting_other_aliases(monkeypatch, tmp_path):
    ws = FakeWS({"__reference_hub_error": {"kind": "http", "status": 567}})
    owner = install_websockets(monkeypatch, ws)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.download("https://gd-hbimg-edge.huaban.com/a.png?auth_key=sample", deadline=time.monotonic() + 3)
    assert caught.value.code == "cdn_blocked"
    fetches = [x["params"]["expression"] for x in ws.sent if "fetch(" in x["params"]["expression"]]
    assert len(fetches) == 1 and "https://gd-hbimg-edge.huabanimg.com/a.png?auth_key=sample" in fetches[0]
    assert_owner_cleanup(b, owner)


@pytest.mark.parametrize("envelope", [
    {"kind": "http", "status": True}, {"kind": "http", "status": "private"}, {"kind": "private-page-text"},
])
def test_unknown_fetch_errors_never_expose_provider_response(envelope):
    with pytest.raises(hb.HuabanBrowserError) as caught:
        hb._fetch_value({"__reference_hub_error": envelope})
    assert caught.value.code == "invalid_response" and "private" not in str(caught.value)


def test_download_returns_image_and_uses_omit_credentials(monkeypatch, tmp_path):
    body = b"fakeimage"
    ws = FakeWS({"b64": base64.b64encode(body).decode(), "mime": "image/jpeg", "url": "https://gd-hbimg-edge.huabanimg.com/a.jpg"})
    owner = install_websockets(monkeypatch, ws)
    b = bridge(tmp_path)
    out = b.download("https://gd-hbimg-edge.huaban.com/a.jpg?auth_key=x", time.monotonic() + 3)
    assert out.data == body and out.mime == "image/jpeg"
    assert 'credentials:"omit"' in ws.sent[-1]["params"]["expression"]
    assert_owner_cleanup(b, owner)


def test_download_rejects_non_huaban_and_oversize(monkeypatch, tmp_path):
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError, match="allowlist"):
        b.download("https://example.com/a.jpg", time.monotonic() + 3)
    body = b"x" * 10
    ws = FakeWS({"b64": base64.b64encode(body).decode(), "mime": "image/jpeg", "url": "https://gd-hbimg-edge.huabanimg.com/a.jpg"})
    owner = install_websockets(monkeypatch, ws)
    b = hb.HuabanBrowserBridge(config_dir=tmp_path, opener=HTTP(), max_image_bytes=4)
    with pytest.raises(hb.HuabanBrowserError, match="size"):
        b.download("https://gd-hbimg-edge.huaban.com/a.jpg", time.monotonic() + 3)
    assert_owner_cleanup(b, owner)


def test_loopback_only_and_expired_deadline(tmp_path):
    with pytest.raises(ValueError):
        hb.HuabanBrowserBridge(host="192.0.2.1", config_dir=tmp_path)
    with pytest.raises(hb.HuabanBrowserError, match="deadline"):
        bridge(tmp_path).status(time.monotonic() - 1)


def test_existing_huaban_tabs_are_never_used_or_closed(monkeypatch, tmp_path):
    ws = FakeWS({"pins": []})
    connected = []
    owner = install_websockets(monkeypatch, ws, connections=connected)
    b = bridge(tmp_path)
    # There is an existing Huaban page in the same profile. _tab ignores it.
    assert b._tabs(time.monotonic() + 3)[0]["id"] == "tab"
    b.search(["海报"], deadline=time.monotonic() + 3)
    assert set(connected) == {"ws://127.0.0.1:9335/devtools/browser/owner", "ws://127.0.0.1:9335/devtools/page/created-tab"}
    assert_owner_cleanup(b, owner)


def test_search_retains_query_pair_when_a_non_object_body_is_skipped(monkeypatch, tmp_path):
    b = bridge(tmp_path)
    response = {"pins": [{"pin_id": 2, "file": {"url": "https://gd-hbimg-edge.huabanimg.com/b.jpg"}}]}
    values = iter([[], response])
    owner = install_websockets(monkeypatch)
    monkeypatch.setattr(b, "_wait_ready", lambda *_: None)
    monkeypatch.setattr(b, "_cdp", lambda *_: next(values))
    result = b.search_with_queries(["首个词", "第二个词"], deadline=time.monotonic() + 3)
    assert result == [("第二个词", response)]
    assert_owner_cleanup(b, owner)


@pytest.mark.parametrize("stop", ["deadline", "cancel"])
def test_busy_file_lock_stops_before_opening_a_tab_and_releases_resources(tmp_path, stop):
    b = bridge(tmp_path)
    b.lock_path.parent.mkdir(parents=True, exist_ok=True)
    cancelled = threading.Event()
    timer = threading.Timer(0.05, cancelled.set) if stop == "cancel" else None
    with b.lock_path.open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if timer:
            timer.start()
        try:
            started = time.monotonic()
            with pytest.raises(hb.HuabanBrowserError, match="cancelled" if timer else "deadline"):
                b.search(["海报"], deadline=started + (1 if timer else 0.1), cancel=cancelled.is_set)
            assert time.monotonic() - started < 0.5
            assert b.opener.created == []  # A blocked operation never contacts Chrome.
            assert b.opener.requested == []
        finally:
            if timer:
                timer.cancel()
                timer.join()
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)
    # The unsuccessful attempt also releases its thread/file lock resources.
    with b._operation(time.monotonic() + 0.5):
        pass


def test_thread_lock_wait_obeys_deadline_before_opening_a_tab(tmp_path):
    b = bridge(tmp_path)
    failures = []
    finished = threading.Event()

    def attempt():
        try:
            b.search(["海报"], deadline=time.monotonic() + 0.1)
        except Exception as exc:
            failures.append(exc)
        finally:
            finished.set()

    with b._thread_lock:
        worker = threading.Thread(target=attempt, daemon=True)
        worker.start()
        assert finished.wait(0.5)
    worker.join(timeout=0.5)
    assert len(failures) == 1 and isinstance(failures[0], hb.HuabanBrowserError)
    assert "deadline" in str(failures[0])
    assert b.opener.created == []
    assert b.opener.requested == []
    with b._operation(time.monotonic() + 0.5):
        pass


def test_cdp_pending_evaluation_can_take_more_than_three_seconds(monkeypatch, tmp_path):
    # Advancing a fake clock keeps this test fast while modeling a fetch that
    # needs four seconds before Chrome emits an event and then its result.
    ticks = [100.0]
    connection = {}
    waits = []

    class SlowWS(FakeWS):
        closed = False
        calls = 0
        def settimeout(self, seconds):
            waits.append(seconds)
        def recv(self):
            self.calls += 1
            if self.calls == 1:
                if waits[-1] < 4:
                    raise TimeoutError("evaluation needs four seconds")
                ticks[0] += 4
                return json.dumps({"method": "Runtime.consoleAPICalled"})
            return json.dumps({"id": 1, "result": {"result": {"type": "object", "value": {"pins": []}}}})
        def close(self):
            self.closed = True

    ws = SlowWS(None)
    def connect(url, **kwargs):
        connection.update(kwargs)
        return ws
    monkeypatch.setattr(hb.time, "monotonic", lambda: ticks[0])
    monkeypatch.setattr(hb, "websocket", type("W", (), {"create_connection": connect}))
    result = bridge(tmp_path)._cdp({"webSocketDebuggerUrl": "ws://127.0.0.1:9335/devtools/page/test"}, "fetch('bounded')", 110.0)
    assert result == {"pins": []}
    assert connection["timeout"] == 3  # Connection probe stays short.
    assert waits == [10, 6]  # Pending evaluation uses the remaining caller budget.
    assert ws.closed


def test_cdp_exception_details_fail_without_leaking_page_error(monkeypatch, tmp_path):
    class ExceptionWS(FakeWS):
        closed = False
        def recv(self):
            return json.dumps({"id": 1, "result": {
                "exceptionDetails": {"text": "Uncaught private-page-content"},
                "result": {"type": "undefined"},
            }})
        def close(self):
            self.closed = True

    ws = ExceptionWS(None)
    monkeypatch.setattr(hb, "websocket", type("W", (), {"create_connection": lambda *a, **k: ws}))
    with pytest.raises(hb.HuabanBrowserError, match="browser fetch failed") as caught:
        bridge(tmp_path)._cdp({"webSocketDebuggerUrl": "ws://127.0.0.1:9335/devtools/page/test"}, "bad_fetch()", time.monotonic() + 3)
    assert "private-page-content" not in str(caught.value)
    assert ws.closed


@pytest.mark.parametrize("stage", ["ready", "search", "download"])
def test_hidden_target_owner_survives_until_failed_evaluation_is_cleaned_up(monkeypatch, tmp_path, stage):
    class FailingPage(FakeWS):
        def recv(self):
            assert not self.owner.closed
            expression = self.sent[-1]["params"]["expression"]
            if stage == "ready" or "fetch(" in expression:
                raise TimeoutError("private page timed out")
            return super().recv()

    page = FailingPage(None)
    owner = install_websockets(monkeypatch, page)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        if stage == "download":
            b.download("https://gd-hbimg-edge.huabanimg.com/a.jpg", time.monotonic() + 3)
        else:
            b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == "timeout"
    assert page.closed
    assert_owner_cleanup(b, owner)


@pytest.mark.parametrize("bad_field", [None, "string", "integer"])
def test_chrome_protocol_without_boolean_hidden_never_creates_a_page(monkeypatch, tmp_path, bad_field):
    b = bridge(tmp_path)
    fields = b.opener.protocol["domains"][0]["commands"][0]["parameters"]
    fields[:] = [field for field in fields if field["name"] != "hidden"]
    if bad_field is not None:
        fields.append({"name": "hidden", "type": bad_field})
    connected = []
    owner = install_websockets(monkeypatch, connections=connected)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == "background_unavailable"
    assert connected == [] and owner.sent == []
    assert b.opener.created == [] and b.opener.closed == []
    message = hb.user_error(caught.value, "搜索")
    assert "后台" in message and "未打开前台" in message


def test_refused_hidden_target_closes_owner_without_visible_fallback(monkeypatch, tmp_path):
    owner = FakeOwnerWS(create_error={"code": -32602, "message": "private unsupported option"})
    connected = []
    install_websockets(monkeypatch, owner=owner, connections=connected)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == "background_unavailable"
    assert "private" not in str(caught.value) and "private" not in hb.user_error(caught.value, "搜索")
    assert connected == [b.opener.browser_url]
    assert len(owner.sent) == 1 and owner.sent[0]["params"]["hidden"] is True
    assert owner.closed and b.opener.created == []


def test_hidden_target_creation_timeout_disconnects_owner_without_retry(monkeypatch, tmp_path):
    owner = FakeOwnerWS(create_error=TimeoutError("private connection problem"))
    install_websockets(monkeypatch, owner=owner)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == "timeout"
    assert "private" not in str(caught.value)
    assert owner.closed and len(owner.sent) == 1
    assert b.opener.created == [] and b.opener.closed == []


@pytest.mark.parametrize("target_id", [None, "", "private/path", "a?auth=secret", "目标", "a" * 129, 17])
def test_invalid_hidden_target_id_is_rejected_and_owner_disconnected(monkeypatch, tmp_path, target_id):
    owner = FakeOwnerWS(target_id=target_id)
    connected = []
    install_websockets(monkeypatch, owner=owner, connections=connected)
    b = bridge(tmp_path)
    with pytest.raises(hb.HuabanBrowserError) as caught:
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert caught.value.code == "invalid_response"
    assert connected == [b.opener.browser_url] and owner.closed
    assert b.opener.created == [] and b.opener.closed == []


@pytest.mark.parametrize("browser_url", [
    "ws://example.com:9335/devtools/browser/owner",
    "ws://127.0.0.1:80/devtools/browser/owner",
    "wss://127.0.0.1:9335/devtools/browser/owner",
    "ws://user:secret@127.0.0.1:9335/devtools/browser/owner",
    "ws://127.0.0.1:9335/devtools/page/tab",
    "ws://127.0.0.1:9335/devtools/browser/",
    "ws://127.0.0.1:9335/devtools/browser/owner?auth=secret",
    "ws://127.0.0.1:9335/devtools/browser/owner#fragment",
    "ws://127.0.0.1:invalid/devtools/browser/owner",
])
def test_untrusted_browser_debugger_url_is_rejected_before_websocket_connection(monkeypatch, tmp_path, browser_url):
    b = bridge(tmp_path)
    b.opener.browser_url = browser_url
    connected = []
    install_websockets(monkeypatch, connections=connected)
    with pytest.raises(hb.HuabanBrowserError, match="non-local"):
        b.search(["海报"], deadline=time.monotonic() + 3)
    assert connected == [] and b.opener.created == []


@pytest.mark.parametrize("close_error", [TimeoutError("private cleanup timeout"), {"message": "private close refusal"}])
def test_hidden_target_cleanup_command_failure_still_disconnects_owner(monkeypatch, tmp_path, close_error):
    owner = FakeOwnerWS(close_error=close_error)
    page = FakeWS({"pins": []})
    install_websockets(monkeypatch, page, owner)
    b = bridge(tmp_path)
    assert b.search(["海报"], deadline=time.monotonic() + 3) == [{"pins": []}]
    assert page.closed
    assert_owner_cleanup(b, owner)


def test_cdp_evaluation_accepts_same_port_ipv6_loopback_and_closes_page_connection(monkeypatch, tmp_path):
    page = FakeWS({"pins": []})
    connected = []
    url = "ws://[::1]:9335/devtools/page/created-tab"
    def connect(value, **kwargs):
        connected.append(value)
        return page
    monkeypatch.setattr(hb, "websocket", type("W", (), {"create_connection": connect}))
    b = hb.HuabanBrowserBridge(host="[::1]", config_dir=tmp_path, opener=HTTP())
    result = b._cdp({"webSocketDebuggerUrl": url}, "fetch('bounded')", time.monotonic() + 3)
    assert result == {"pins": []} and connected == [url]
    assert page.sent[0]["method"] == "Runtime.evaluate"
    assert page.closed


@pytest.mark.parametrize("page_url", [
    "ws://127.0.0.1:80/devtools/page/created-tab",
    "ws://[::1]:9336/devtools/page/created-tab",
    "ws://user:secret@127.0.0.1:9335/devtools/page/created-tab",
    "ws://127.0.0.1:9335/devtools/page/created-tab#fragment",
])
def test_cdp_rejects_untrusted_page_debugger_url_before_connection(monkeypatch, tmp_path, page_url):
    connected = []
    def connect(value, **kwargs):
        connected.append(value)
        raise AssertionError("Invalid page debugger must never be contacted")
    monkeypatch.setattr(hb, "websocket", type("W", (), {"create_connection": connect}))
    with pytest.raises(hb.HuabanBrowserError, match="non-local"):
        bridge(tmp_path)._cdp({"webSocketDebuggerUrl": page_url}, "fetch('bounded')", time.monotonic() + 3)
    assert connected == []
