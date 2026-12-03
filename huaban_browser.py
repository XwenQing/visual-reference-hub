"""Isolated Chrome/CDP bridge for Huaban search and media downloads.

This module intentionally never reads or exports browser cookies/headers.  It
executes a small ``fetch`` in a Huaban page so Chrome owns the logged-in
session, and returns only bounded JSON or image bytes to the caller.
"""
from __future__ import annotations

import base64
import contextlib
from file_lock import lock_file, unlock_file
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

try:  # Optional at import time; production requirements install websocket-client.
    import websocket  # type: ignore
except ImportError:  # pragma: no cover - exercised by environments without extra
    websocket = None  # type: ignore


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
DEFAULT_PORT = 9335
SEARCH_ENDPOINT = "https://huaban.com/v3/search/file"
PAGE_ORIGIN = "https://huaban.com/"
PAGE_URL = PAGE_ORIGIN + "robots.txt"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# These are the only image hosts accepted from an API result.  The first host
# is the current browser-serving CDN; the others are legacy signed URL hosts.
MEDIA_HOSTS = (
    "gd-hbimg-edge.huabanimg.com",
    "gd-hbimg-edge.huaban.com",
    "gd-hbimg.huabanimg.com",
    "gd-hbimg.huaban.com",
)


ERROR_CODES = {"timeout", "network_error", "browser_disconnected", "login_required", "verification_required",
               "rate_limited", "cdn_blocked", "invalid_response", "response_too_large", "cancelled", "http_error", "browser_error", "background_unavailable"}


class HuabanBrowserError(RuntimeError):
    """A bounded browser operation failed."""

    def __init__(self, message: str, *, code: str | None = None, http_status: int | None = None):
        super().__init__(message)
        inferred = code or {
            "deadline exceeded": "timeout", "browser request timed out": "timeout",
            "operation cancelled": "cancelled",
            "cannot connect to dedicated Chrome": "browser_disconnected",
            "cannot create Huaban browser tab": "browser_disconnected",
            "browser response exceeds size limit": "response_too_large",
            "image exceeds size limit": "response_too_large",
        }.get(message, "browser_error")
        self.code = inferred if inferred in ERROR_CODES else "browser_error"
        self.http_status = http_status if isinstance(http_status, int) and not isinstance(http_status, bool) and 100 <= http_status <= 599 else None


class HuabanLoginRequired(HuabanBrowserError):
    """The dedicated browser does not currently have a Huaban session."""


def user_error(exc: Exception, action: str) -> str:
    """Return a useful error without exposing browser/page exception content."""
    code = exc.code if isinstance(exc, HuabanBrowserError) else "browser_error"
    if code == "timeout":
        return f"花瓣专用浏览器{action}超时；请保持浏览器打开，稍后重试。"
    if code == "browser_disconnected":
        return "花瓣专用浏览器未连接；请启动专用 Chrome 并登录花瓣。"
    if code == "background_unavailable":
        return "当前专用 Chrome 无法创建后台采集页面；请更新 Chrome 后重试，本次未打开前台标签页。"
    if action == "下载" and code in {"login_required", "verification_required"}:
        status = 401 if code == "login_required" else 403
        return f"花瓣图片服务器拒绝访问（HTTP{status}）；可能是链接过期或CDN限制，请重新搜索，仍失败时使用其他已选来源补充。"
    if code == "login_required":
        return "花瓣登录已失效（HTTP401）；请在专用 Chrome 中重新登录。"
    if code == "verification_required":
        return "花瓣拒绝访问（HTTP403）；请在专用浏览器检查验证提示，完成后再采集。"
    if code == "rate_limited":
        return "花瓣限制请求频率（HTTP429）；本次已停止，请稍后再采集。"
    if code == "cdn_blocked":
        return "花瓣图片CDN防护拦截（HTTP567）；本次已停止，请使用其他已选来源补充。"
    if code == "network_error":
        return f"花瓣专用浏览器{action}网络连接失败；请检查专用浏览器网络后重试。"
    if code == "response_too_large":
        return f"花瓣专用浏览器{action}返回内容超过大小上限，已停止读取。"
    if code == "invalid_response":
        return f"花瓣专用浏览器{action}返回了无法解析的内容，请检查页面是否要求登录或验证。"
    if code == "cancelled":
        return f"花瓣专用浏览器{action}已停止。"
    return f"花瓣专用浏览器{action}失败；请检查专用浏览器的网络和登录状态。"


def _fetch_value(value: Any) -> Any:
    """Interpret only the bridge's controlled failure envelope, never page text."""
    error = value.get("__reference_hub_error") if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return value
    if error.get("kind") == "http":
        status = error.get("status")
        if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
            raise HuabanBrowserError("invalid HTTP response", code="invalid_response")
        code = {401: "login_required", 403: "verification_required", 429: "rate_limited", 567: "cdn_blocked"}.get(
            status, "network_error" if status >= 500 else "http_error")
        raise HuabanBrowserError(f"HTTP {status}", code=code, http_status=status)
    code = error.get("kind")
    if code not in {"timeout", "network_error", "invalid_response", "response_too_large"}:
        code = "invalid_response"
    raise HuabanBrowserError("browser fetch failed", code=code)


@dataclass(frozen=True)
class BrowserImage:
    data: bytes
    mime: str
    url: str


def _deadline(value: float | None, default: float) -> float:
    now = time.monotonic()
    if value is None:
        return now + default
    # Public API accepts an absolute monotonic deadline.  Reject stale values
    # rather than silently extending a caller's budget.
    if value <= now:
        raise HuabanBrowserError("deadline exceeded")
    return value


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HuabanBrowserError("deadline exceeded")
    return remaining


def _check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise HuabanBrowserError("operation cancelled")


def _safe_json(value: Any, max_bytes: int = MAX_JSON_BYTES) -> Any:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > max_bytes:
        raise HuabanBrowserError("browser response exceeds size limit")
    return value


def _http_timeout(deadline: float) -> float:
    return max(0.05, min(3.0, _remaining(deadline)))


def _is_huaban_page(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and (parts.hostname or "").lower() in {"huaban.com", "www.huaban.com"}


def _media_urls(value: str) -> list[str]:
    """Return the bounded host variants for one signed Huaban image URL."""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return []
    if parts.scheme not in {"http", "https"} or parts.username or parts.password:
        return []
    host = (parts.hostname or "").lower()
    if host not in MEDIA_HOSTS:
        return []
    # Preserve the signature query and path exactly.  Browser CDN currently
    # serves the same signature on huabanimg.com; trying fixed variants is
    # safer than accepting arbitrary redirect targets.
    result: list[str] = []
    # The search API still returns huaban.com URLs, while the site serves
    # images from huabanimg.com. Use the verified current edge first, avoiding
    # a repeat request to the legacy host that returned HTTP 567.
    current_host = MEDIA_HOSTS[0]
    ordered = list(dict.fromkeys([current_host, host, *MEDIA_HOSTS]))
    for candidate in ordered:
        value = urlunsplit(("https", candidate, parts.path or "/", parts.query, ""))
        if value not in result:
            result.append(value)
    return result


class _FileLock:
    def __init__(self, path: Path, deadline: float, cancel: Callable[[], bool] | None = None):
        self.path = path
        self.deadline = deadline
        self.cancel = cancel
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        try:
            while True:
                _check_cancel(self.cancel)
                remaining = _remaining(self.deadline)
                try:
                    lock_file(self.handle, blocking=False)
                    return self
                except BlockingIOError:
                    time.sleep(min(0.05, remaining))
        except BaseException:
            self.handle.close()
            self.handle = None
            raise

    def __exit__(self, *_exc):
        if self.handle is not None:
            try:
                unlock_file(self.handle)
            finally:
                self.handle.close()
                self.handle = None


class HuabanBrowserBridge:
    """Use a local Chrome remote-debugging session without exposing cookies.

    ``port`` is normally the isolated profile's fixed 9335 port.  ``config_dir``
    is private application state used solely for the inter-process lock.
    """

    def __init__(
        self,
        *,
        port: int = DEFAULT_PORT,
        host: str = "127.0.0.1",
        config_dir: str | os.PathLike[str] | None = None,
        connect_timeout: float = 3.0,
        max_json_bytes: int = MAX_JSON_BYTES,
        max_image_bytes: int = MAX_IMAGE_BYTES,
        opener: Any = httpx,
    ) -> None:
        if host not in LOCAL_HOSTS:
            raise ValueError("Chrome bridge must use a loopback host")
        if not 1 <= int(port) <= 65535:
            raise ValueError("invalid Chrome debugging port")
        self.host, self.port = host, int(port)
        self.connect_timeout = max(0.2, min(float(connect_timeout), 10.0))
        self.max_json_bytes = max(1, int(max_json_bytes))
        self.max_image_bytes = max(1, int(max_image_bytes))
        self.opener = opener
        root = Path(config_dir or (Path.home() / ".config" / "reference-hub"))
        self.lock_path = root / "huaban-browser.lock"
        self._thread_lock = threading.RLock()

    @property
    def _base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _tabs(self, deadline: float) -> list[dict[str, Any]]:
        try:
            response = self.opener.get(self._base + "/json/list", timeout=_http_timeout(deadline), trust_env=False)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise HuabanBrowserError("cannot connect to dedicated Chrome") from exc
        if not isinstance(body, list):
            raise HuabanBrowserError("Chrome returned invalid tab list")
        return [tab for tab in body if isinstance(tab, dict)]

    def _new_tab(self, deadline: float) -> dict[str, Any]:
        # /json/new selects the new tab and can bring Chrome to the foreground.
        # A hidden target shares the existing default profile's login session
        # but has no tab-strip entry or window. Its creating browser connection
        # must stay open for the whole operation: hidden targets die on detach.
        if websocket is None:
            raise HuabanBrowserError("websocket-client is required for Chrome bridge")
        ws = None
        try:
            response = self.opener.get(self._base + "/json/version", timeout=_http_timeout(deadline), trust_env=False)
            response.raise_for_status()
            value = response.json()
            ws_url = value.get("webSocketDebuggerUrl") if isinstance(value, dict) else None
            if not self._local_websocket(ws_url, "/devtools/browser/"):
                raise HuabanBrowserError("Chrome returned a non-local debugger URL")
            # Older CDP versions can silently ignore unknown parameters. Check
            # advertised capabilities before creating anything, so hidden=True
            # cannot accidentally turn into an ordinary background tab.
            response = self.opener.get(self._base + "/json/protocol", timeout=_http_timeout(deadline), trust_env=False)
            response.raise_for_status()
            protocol = _safe_json(response.json())
            domains = protocol.get("domains", []) if isinstance(protocol, dict) else []
            parameters = {}
            for domain in domains if isinstance(domains, list) else []:
                if not isinstance(domain, dict) or domain.get("domain") != "Target":
                    continue
                commands = domain.get("commands", [])
                for command in commands if isinstance(commands, list) else []:
                    if not isinstance(command, dict) or command.get("name") != "createTarget":
                        continue
                    fields = command.get("parameters", [])
                    parameters = {field.get("name"): field.get("type")
                                  for field in fields if isinstance(field, dict) and isinstance(field.get("name"), str)} if isinstance(fields, list) else {}
            if any(parameters.get(flag) != "boolean" for flag in ("background", "hidden")):
                raise HuabanBrowserError("Chrome does not support hidden targets", code="background_unavailable")
            ws = websocket.create_connection(
                ws_url, timeout=_http_timeout(deadline), enable_multithread=True,
                http_no_proxy=["127.0.0.1", "localhost", "::1"], max_size=self.max_json_bytes,
            )
            result = self._target_command(ws, "Target.createTarget", {
                "url": PAGE_URL, "background": True, "hidden": True,
            }, deadline, request_id=1)
            target_id = result.get("targetId")
            if (not isinstance(target_id, str) or not 1 <= len(target_id) <= 128
                    or any(not (char.isascii() and (char.isalnum() or char in "-_")) for char in target_id)):
                raise HuabanBrowserError("Chrome returned invalid target ID", code="invalid_response")
            return {
                "id": target_id, "type": "page", "url": PAGE_URL,
                "webSocketDebuggerUrl": f"ws://{self.host}:{self.port}/devtools/page/{target_id}",
                "_owner_ws": ws,
            }
        except HuabanBrowserError:
            if ws is not None:
                with contextlib.suppress(Exception):
                    ws.close()
            raise
        except Exception as exc:
            if ws is not None:
                with contextlib.suppress(Exception):
                    ws.close()
            code = "timeout" if isinstance(exc, (httpx.TimeoutException, TimeoutError,
                                                 getattr(websocket, "WebSocketTimeoutException", TimeoutError))) else "browser_disconnected"
            raise HuabanBrowserError("cannot create Huaban browser tab", code=code) from exc

    def _local_websocket(self, value: Any, prefix: str) -> bool:
        if not isinstance(value, str):
            return False
        try:
            parts = urlsplit(value)
            return (parts.scheme == "ws" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
                    and parts.port == self.port and not parts.username and not parts.password
                    and parts.path.startswith(prefix) and len(parts.path) > len(prefix)
                    and not parts.query and not parts.fragment)
        except ValueError:
            return False

    def _target_command(self, ws: Any, method: str, params: dict, deadline: float, *, request_id: int) -> dict:
        ws.settimeout(_remaining(deadline))
        ws.send(json.dumps({"id": request_id, "method": method, "params": params}, separators=(",", ":")))
        while True:
            ws.settimeout(_remaining(deadline))
            raw = ws.recv()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > self.max_json_bytes:
                raise HuabanBrowserError("browser response exceeds size limit")
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise HuabanBrowserError("Chrome returned invalid protocol response", code="invalid_response")
            if message.get("id") != request_id:
                continue
            if "error" in message:
                # Never retry with a visible page if hidden targets are refused.
                code = "background_unavailable" if method == "Target.createTarget" else "browser_error"
                raise HuabanBrowserError("Chrome background target command failed", code=code)
            result = message.get("result")
            if not isinstance(result, dict):
                raise HuabanBrowserError("Chrome returned invalid protocol response", code="invalid_response")
            return result

    def _close_tab(self, tab: dict[str, Any]) -> None:
        # Only close our own target. Closing its owner connection also destroys
        # it if the explicit cleanup command fails or the operation timed out.
        ws = tab.get("_owner_ws")
        if ws is not None:
            try:
                self._target_command(ws, "Target.closeTarget", {"targetId": tab["id"]},
                                     time.monotonic() + 2.0, request_id=2)
            except Exception:
                pass
            finally:
                with contextlib.suppress(Exception):
                    ws.close()

    @contextlib.contextmanager
    def _tab(self, deadline: float) -> Iterator[dict[str, Any]]:
        # Use a fresh hidden page; never select, navigate or activate user tabs.
        created = self._new_tab(deadline)
        try:
            self._wait_ready(created, deadline)
            yield created
        finally:
            self._close_tab(created)

    def _wait_ready(self, tab: dict[str, Any], deadline: float) -> None:
        """Wait for the fresh navigation to commit before using its session."""
        expression = "({origin:location.origin,ready:document.readyState})"
        while True:
            _remaining(deadline)
            state = self._cdp(tab, expression, deadline)
            if isinstance(state, dict) and state.get("origin") == "https://huaban.com" and state.get("ready") in {"interactive", "complete"}:
                return
            time.sleep(min(0.1, _remaining(deadline)))

    @contextlib.contextmanager
    def _operation(self, deadline: float, cancel: Callable[[], bool] | None = None) -> Iterator[None]:
        # Waiting for either lock shares the caller's budget. Blocking flock or
        # RLock acquisition would otherwise outlive a source timeout when a
        # second CLI/MCP request arrives during an ongoing browser operation.
        while True:
            _check_cancel(cancel)
            if self._thread_lock.acquire(timeout=min(0.05, _remaining(deadline))):
                break
        try:
            with _FileLock(self.lock_path, deadline, cancel):
                _check_cancel(cancel)
                _remaining(deadline)
                yield
        finally:
            self._thread_lock.release()

    def _cdp(self, tab: dict[str, Any], expression: str, deadline: float) -> Any:
        if websocket is None:
            raise HuabanBrowserError("websocket-client is required for Chrome bridge")
        ws_url = tab.get("webSocketDebuggerUrl")
        if not self._local_websocket(ws_url, "/devtools/page/"):
            raise HuabanBrowserError("Chrome returned a non-local debugger URL")
        ws = None
        try:
            ws = websocket.create_connection(
                ws_url,
                timeout=_http_timeout(deadline),
                enable_multithread=True,
                http_no_proxy=["127.0.0.1", "localhost", "::1"],
                # websocket-client defaults to 1 MiB, smaller than many
                # reference images.  Bound the frame to our decoded image
                # limit plus JSON/base64 overhead.
                max_size=max(self.max_json_bytes, (self.max_image_bytes * 4 // 3) + 1024 * 1024),
            )
            request_id = 1
            payload = {
                "id": request_id,
                "method": "Runtime.evaluate",
                "params": {"expression": expression, "awaitPromise": True, "returnByValue": True, "userGesture": True},
            }
            ws.send(json.dumps(payload, separators=(",", ":")))
            while True:
                # Navigation and fetch may take longer than the HTTP connection
                # probe's three seconds. Give the pending evaluation its full
                # remaining operation budget instead of aborting it early.
                ws.settimeout(_remaining(deadline))
                raw_message = ws.recv()
                if isinstance(raw_message, bytes):
                    raw_message = raw_message.decode("utf-8")
                if not isinstance(raw_message, str) or len(raw_message.encode("utf-8")) > max(self.max_json_bytes, (self.max_image_bytes * 4 // 3) + 1024 * 1024):
                    raise HuabanBrowserError("browser response exceeds size limit")
                message = json.loads(raw_message)
                if message.get("id") != request_id:
                    continue
                if "error" in message:
                    raise HuabanBrowserError("Chrome evaluation failed")
                if (message.get("result") or {}).get("exceptionDetails"):
                    raise HuabanBrowserError("browser fetch failed")
                result = (message.get("result") or {}).get("result") or {}
                if result.get("subtype") == "error" or result.get("description", "").startswith("Error"):
                    raise HuabanBrowserError("browser fetch failed")
                return _fetch_value(result.get("value"))
        except HuabanBrowserError:
            raise
        except Exception as exc:
            if isinstance(exc, (TimeoutError, getattr(websocket, "WebSocketTimeoutException", TimeoutError))):
                raise HuabanBrowserError("browser request timed out") from exc
            if isinstance(exc, (OSError, getattr(websocket, "WebSocketConnectionClosedException", OSError))):
                raise HuabanBrowserError("cannot connect to dedicated Chrome") from exc
            raise HuabanBrowserError("Chrome operation failed") from exc
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    def search(
        self,
        queries: list[str] | tuple[str, ...],
        limit: int = 30,
        deadline: float | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Search via the page's logged-in context.

        The historical API returns only response bodies.  Callers that need
        to retain the originating search term should use
        :meth:`search_with_queries`; keeping this wrapper avoids breaking
        existing integrations while ensuring the workbench can associate a
        response with the exact query that produced it.
        """
        return [body for _query, body in self.search_with_queries(
            queries, limit=limit, deadline=deadline, cancel=cancel,
        )]

    def search_with_queries(
        self,
        queries: list[str] | tuple[str, ...],
        limit: int = 30,
        deadline: float | None = None,
        cancel: Callable[[], bool] | None = None,
        page: int = 1,
    ) -> list[tuple[str, dict[str, Any]]]:
        """Search and retain ``(query, response_body)`` pairs.

        A malformed/non-object response is discarded together with its query,
        rather than allowing positional ``zip`` logic in callers to attribute
        a later response to the wrong search term.
        """
        if not isinstance(queries, (list, tuple)):
            raise TypeError("queries must be a list or tuple")
        page = max(1, int(page))
        limit = max(1, min(int(limit), 100))
        end = _deadline(deadline, 45.0)
        clean = [str(q).strip()[:200] for q in queries if str(q).strip()][:20]
        if not clean:
            return []
        with self._operation(end, cancel), self._tab(end) as tab:
            output: list[tuple[str, dict[str, Any]]] = []
            for query in clean:
                _check_cancel(cancel)
                _remaining(end)
                expression = self._search_expression(query, limit, int(_remaining(end) * 1000), page=page)
                value = self._cdp(tab, expression, end)
                _safe_json(value, self.max_json_bytes)
                if isinstance(value, dict):
                    output.append((query, value))
            return output

    @staticmethod
    def _search_expression(query: str, limit: int, timeout_ms: int = 18000, page: int = 1) -> str:
        # JSON literals avoid shell/JS injection while preserving Chinese text.
        q = json.dumps(query, ensure_ascii=False)
        return f'''(async()=>{{
const c=new AbortController(),timer=setTimeout(()=>c.abort(),{max(1, timeout_ms)});
const fail=(kind,status)=>({{__reference_hub_error:{{kind,status}}}});
try{{
const u=new URL({json.dumps(SEARCH_ENDPOINT)});
u.searchParams.set("text",{q});u.searchParams.set("sort","all");u.searchParams.set("limit",String({limit}));
u.searchParams.set("page","{max(1, int(page))}");u.searchParams.set("position","search_pins");
u.searchParams.set("fields","pins:PIN|total,facets,split_words,relations,rec_topic_material,topics");
const r=await fetch(u.toString(),{{credentials:"include",signal:c.signal,headers:{{Accept:"application/json"}}}});
if(!r.ok)return fail("http",r.status);
const t=await r.text();if(t.length>{MAX_JSON_BYTES})return fail("response_too_large");
try{{return JSON.parse(t)}}catch(_){{return fail("invalid_response")}}
}}catch(e){{return fail(e.name==="AbortError"?"timeout":"network_error")}}
finally{{clearTimeout(timer)}}
}})()'''

    def iter_board_pages(
        self, board_id: str, limit: int = 30, deadline: float | None = None,
        cancel: Callable[[], bool] | None = None,
        continuation: dict | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Read only this board, yielding pages so later failure keeps results."""
        board_id = str(board_id)
        if not re.fullmatch(r"[0-9]{1,30}", board_id):
            raise ValueError("invalid board ID")
        limit = max(1, min(int(limit), 100))
        end = _deadline(deadline, 60.0)
        state = continuation if isinstance(continuation, dict) else {}
        if state.get("exhausted"):
            return
        seen = state.setdefault("seen", set())
        cursors = state.setdefault("cursors", set())
        images = set()
        cursor = str(state.get("cursor") or "")
        with self._operation(end, cancel), self._tab(end) as tab:
            for _ in range(40):
                _check_cancel(cancel)
                attempt_end = min(end, time.monotonic() + 20)
                expression = self._board_expression(board_id, min(40, limit), cursor,
                                                    int(_remaining(attempt_end) * 1000))
                value = self._cdp(tab, expression, attempt_end)
                _safe_json(value, self.max_json_bytes)
                if not isinstance(value, dict) or not isinstance(value.get("pins"), list):
                    raise HuabanBrowserError("invalid board response", code="invalid_response")
                board = value.get("board") or {}
                if not isinstance(board, dict) or (board.get("board_id") is not None and str(board["board_id"]) != board_id):
                    raise HuabanBrowserError("wrong board response", code="invalid_response")
                pins = value["pins"]
                if not pins:
                    state["exhausted"] = True
                    return
                fresh = []
                for pin in pins:
                    if (not isinstance(pin, dict) or not re.fullmatch(r"[0-9]{1,30}", str(pin.get("pin_id", "")))
                            or (pin.get("board_id") is not None and str(pin["board_id"]) != board_id)):
                        raise HuabanBrowserError("invalid board pin", code="invalid_response")
                    pin_id = str(pin["pin_id"])
                    if pin_id not in seen:
                        seen.add(pin_id)
                        fresh.append(pin)
                        file = pin.get("file")
                        if isinstance(file, dict) and isinstance(file.get("url"), str) and file["url"] and (
                                not file.get("type") or str(file["type"]).startswith("image/")):
                            asset = urlsplit(file["url"])
                            # CDN signatures/sizes can differ for the same image.
                            path = re.sub(r"_fw[0-9]+.*$", "", asset.path)
                            images.add((asset.hostname, path))
                if not fresh:
                    state["exhausted"] = True
                    return
                next_cursor = str(pins[-1]["pin_id"])
                repeated = next_cursor in cursors
                state["cursor"] = next_cursor
                if repeated:
                    state["exhausted"] = True
                cursors.add(next_cursor)
                yield {"board": board, "pins": fresh}
                if len(images) >= limit:
                    return
                if repeated:
                    return
                cursor = next_cursor

    @staticmethod
    def _board_expression(board_id: str, limit: int, cursor: str, timeout_ms: int) -> str:
        endpoint = "https://huaban.com/v3/boards/" + board_id + "/pins"
        return f'''(async()=>{{
const c=new AbortController(),timer=setTimeout(()=>c.abort(),{max(1, timeout_ms)});
const fail=(kind,status)=>({{__reference_hub_error:{{kind,status}}}});
try{{
const u=new URL({json.dumps(endpoint)});
u.searchParams.set("limit",String({limit}));u.searchParams.set("sort","seq");
u.searchParams.set("fields","pins:PIN|board:BOARD_DETAIL|check");
if({json.dumps(cursor)})u.searchParams.set("max",{json.dumps(cursor)});
const r=await fetch(u.toString(),{{credentials:"include",signal:c.signal,headers:{{Accept:"application/json"}}}});
if(!r.ok)return fail("http",r.status);
const t=await r.text();if(t.length>{MAX_JSON_BYTES})return fail("response_too_large");
try{{return JSON.parse(t)}}catch(_){{return fail("invalid_response")}}
}}catch(e){{return fail(e.name==="AbortError"?"timeout":"network_error")}}
finally{{clearTimeout(timer)}}
}})()'''

    def download(
        self,
        image_url: str,
        deadline: float | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> BrowserImage:
        """Fetch a signed image through Chrome, accepting only fixed CDN hosts."""
        end = _deadline(deadline, 45.0)
        variants = _media_urls(image_url)
        if not variants:
            raise HuabanBrowserError("image URL is outside Huaban CDN allowlist")
        with self._operation(end, cancel), self._tab(end) as tab:
            last_error: Exception | None = None
            for candidate in variants:
                _check_cancel(cancel)
                _remaining(end)
                expression = self._download_expression(candidate, self.max_image_bytes, int(_remaining(end) * 1000))
                try:
                    value = self._cdp(tab, expression, end)
                    if not isinstance(value, dict) or not isinstance(value.get("b64"), str):
                        raise HuabanBrowserError("browser returned invalid image")
                    raw = base64.b64decode(value["b64"], validate=True)
                    if len(raw) > self.max_image_bytes:
                        raise HuabanBrowserError("image exceeds size limit")
                    mime = str(value.get("mime") or "application/octet-stream").split(";", 1)[0].lower()
                    if not mime.startswith("image/"):
                        raise HuabanBrowserError("browser response is not an image")
                    actual = str(value.get("url") or candidate)
                    # Do not trust redirects to arbitrary domains.
                    if (urlsplit(actual).hostname or "").lower() not in MEDIA_HOSTS:
                        raise HuabanBrowserError("image redirected outside Huaban CDN")
                    return BrowserImage(raw, mime, actual)
                except Exception as exc:
                    last_error = exc
                    # Only a missing asset may be specific to an edge alias.
                    # Authentication, protection, rate limits or a broken
                    # browser session must not trigger requests to every CDN.
                    if not isinstance(exc, HuabanBrowserError) or exc.http_status not in {404, 410}:
                        break
            if isinstance(last_error, HuabanBrowserError):
                raise last_error
            raise HuabanBrowserError("Huaban image download failed") from last_error

    @staticmethod
    def _download_expression(url: str, max_bytes: int, timeout_ms: int = 18000) -> str:
        literal = json.dumps(url, ensure_ascii=False)
        return f'''(async()=>{{
const c=new AbortController(),timer=setTimeout(()=>c.abort(),{max(1, timeout_ms)});
const fail=(kind,status)=>({{__reference_hub_error:{{kind,status}}}});
try{{
const r=await fetch({literal},{{credentials:"omit",signal:c.signal,redirect:"follow"}});
if(!r.ok)return fail("http",r.status);
const n=Number(r.headers.get("content-length")||0);if(n>{max_bytes})return fail("response_too_large");
const b=await r.arrayBuffer();if(b.byteLength>{max_bytes})return fail("response_too_large");
let s="",a=new Uint8Array(b);for(let i=0;i<a.length;i+=0x8000)s+=String.fromCharCode(...a.subarray(i,i+0x8000));
return {{b64:btoa(s),mime:r.headers.get("content-type")||"application/octet-stream",url:r.url}}
}}catch(e){{return fail(e.name==="AbortError"?"timeout":"network_error")}}
finally{{clearTimeout(timer)}}
}})()'''

    def status(self, deadline: float | None = None) -> dict[str, Any]:
        """Return local bridge/session availability without exposing credentials."""
        end = _deadline(deadline, 5.0)
        try:
            tabs = self._tabs(end)
            huaban = [tab for tab in tabs if tab.get("type") == "page" and _is_huaban_page(str(tab.get("url", "")))]
            return {"connected": True, "huaban_tabs": len(huaban), "page_open": bool(huaban), "login_verified": False}
        except HuabanBrowserError:
            return {"connected": False, "huaban_tabs": 0, "page_open": False, "login_verified": False}
