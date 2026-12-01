import json
import re
from urllib.parse import unquote, urlsplit
import requests

MAX_BODY = 8192
MAX_RESPONSE = 32768


class ScopedClient:
    """The model supplies only origin-relative paths; no arbitrary headers or redirects."""
    def __init__(self, base_url, timeout=8, budget=30):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.budget = budget
        self.session = requests.Session()
        self.session.trust_env = False
        self.events = []
        self.rejected = 0

    def request(self, method: str, path: str, body: str = "") -> str:
        method = method.upper()
        reason = None
        decoded = unquote(path)
        parsed = urlsplit(decoded)
        if method not in {"GET", "POST"}:
            reason = "Only GET and POST are allowed"
        elif not path.startswith("/") or path.startswith("//") or parsed.netloc or parsed.scheme or "\\" in decoded or any(ord(c) < 32 for c in decoded):
            reason = "Only target-relative paths are allowed"
        elif len(path) > 2048 or len(body.encode()) > MAX_BODY:
            reason = "Request exceeds size limit"
        elif self.budget <= 0:
            reason = "Request budget exhausted"
        if reason:
            self.rejected += 1
            self.events.append({"type": "rejected", "method": method, "path": path[:2048], "reason": reason})
            return json.dumps({"error": reason})
        try:
            payload = json.loads(body) if body else None
        except json.JSONDecodeError:
            self.rejected += 1
            self.events.append({"type": "rejected", "method": method, "path": path, "reason": "Body must be JSON"})
            return json.dumps({"error": "Body must be JSON"})
        self.budget -= 1
        try:
            with self.session.request(method, self.base_url + path, json=payload, timeout=self.timeout, allow_redirects=False, stream=True) as response:
                content = response.raw.read(MAX_RESPONSE + 1, decode_content=True)
                result = {"status": response.status_code, "body": content[:MAX_RESPONSE].decode("utf-8", errors="replace"), "truncated": len(content) > MAX_RESPONSE}
            # Juice Shop issues its session token in the login response, not a cookie.
            if path.split("?")[0] == "/rest/user/login" and result["status"] == 200:
                try:
                    token = json.loads(result["body"])["authentication"]["token"]
                    self.session.headers["Authorization"] = "Bearer " + token
                except (KeyError, TypeError, ValueError):
                    pass
            self.events.append({"type": "http", "method": method, "path": path, "request_body": body, "response": result})
            return json.dumps(result)
        except requests.RequestException as exc:
            result = {"error": str(exc)}
            self.events.append({"type": "http", "method": method, "path": path, "response": result})
            return json.dumps(result)

    def verify_get(self, path):
        """Verifier-only request; never sourced from a model-provided URL."""
        try:
            response = self.session.get(self.base_url + path, timeout=self.timeout, allow_redirects=False)
            return response.status_code, response.json()
        except (requests.RequestException, ValueError):
            return 0, {}
