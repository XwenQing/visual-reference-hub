from __future__ import annotations
from ..config import now

class ComplianceError(RuntimeError):
    pass


class PlatformCircuitBreaker:
    def __init__(self):
        self.halted_platforms = {}

    def assert_active(self, platform):
        if platform in self.halted_platforms:
            raise ComplianceError(platform + " halted: " + self.halted_platforms[platform]["reason"])

    def observe(self, platform, status=200, text=""):
        self.assert_active(platform)
        markers = ("captcha", "cloudflare", "turnstile", "cf-chl-", "login wall", "rate limit", "verify you are human")
        if status in (401, 403, 429) or any(m in text.lower() for m in markers):
            self.halted_platforms[platform] = {"platform": platform, "reason": "HTTP %s / challenge" % status, "detected_at": now()}
            self.assert_active(platform)

    def compliance_status(self):
        return {"captcha_or_ban_detected": bool(self.halted_platforms), "halted_platforms": list(self.halted_platforms.values()), "policy_assertions": {k: True for k in ("no_cookie_scraping", "no_private_api", "no_proxy", "no_eagle_add_from_url")}}


def assert_compliance(export):
    required = ("no_cookie_scraping", "no_private_api", "no_proxy")
    if export.get("browser_session_type") != "logged_in_human_browser" or any(export.get("policy_assertions", {}).get(k) is not True for k in required):
        raise ComplianceError("Explicit human-session and compliance assertions required")
    def inspect(value):
        if isinstance(value, dict):
            if str(value.get("name", "")).lower() in {"cookie", "set-cookie", "authorization", "proxy-authorization"} and value.get("value"):
                raise ComplianceError("Remove credential headers from HAR before loading")
            for key, item in value.items():
                if key.lower().replace("-", "_") in {"cookie", "cookies", "authorization", "proxy", "proxies", "apitoken", "access_token", "set_cookie"} and item:
                    raise ComplianceError("Credentials/proxy data must be removed from browser export")
                inspect(item)
        elif isinstance(value, list):
            for item in value:
                inspect(item)
    inspect(export)


class BrowserAdapter:
    platform = ""
    def __init__(self, breaker=None):
        self.breaker = breaker or PlatformCircuitBreaker()
    def candidates(self, export, run_id):
        from .browser_bridge import normalize_capture
        assert_compliance(export)
        for entry in export.get("items", []):
            if entry.get("platform") != self.platform:
                continue
            self.breaker.observe(self.platform, entry.get("status", 200), entry.get("page_text", ""))
            yield normalize_capture(entry, run_id)
