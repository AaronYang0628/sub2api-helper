"""Offline real-nginx check of the optional skip-auto-updates entry rule.

Usage: python tests/update_ingress_smoke.py [HELPER_IMAGE]

Spins up one-off containers on a throwaway network: a fake sub2api upstream,
a fake Helper policy service, and real nginx running the production
sub2api-helper.conf plus the optional deploy/nginx/skip-auto-updates.*
fragment exactly as documented. Nothing touches a real sub2api, a real
Helper, the network outside the container net, or any existing container.

The upstream/auth contract emulated here is v0.2.30: GET search-users with an
empty query shares the admin middleware chain of check-updates and answers an
empty array without reading user rows.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

NGINX_IMAGE = os.environ.get(
    "HELPER_NGINX_IMAGE",
    "nginx:alpine@sha256:fed7e14be83cbd2661a75cdc5b872d936cf155d46c327084d30b8df19ae88d72",
)
CHECK_PATH = "/api/v1/admin/system/check-updates"
PROBE_PATH = "/api/v1/admin/usage/search-users"
POLICY_PATH = "/_helper/internal/auto-update-policy"

FIXTURE = r'''
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import threading
import time

CHECK_PATH = "/api/v1/admin/system/check-updates"
PROBE_PATH = "/api/v1/admin/usage/search-users"
POLICY_PATH = "/_helper/internal/auto-update-policy"
CONTROL = "/control/policy.json"
UPSTREAM_LOG = "/control/upstream-log.jsonl"
POLICY_LOG = "/control/policy-log.jsonl"
write_lock = threading.Lock()

def append_line(path, record):
    with write_lock:
        with open(path, "a") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")

def envelope(code, message, data=None, reason=None):
    body = {"code": code, "message": message}
    if reason:
        body["reason"] = reason
    if data is not None:
        body["data"] = data
    return json.dumps(body).encode()

# Token contract of the fake upstream, mirroring the v0.2.30 admin middleware
# chain outcomes (auth -> panel rate limit -> compliance -> handler).
def authenticate(headers):
    if headers.get("X-Api-Key"):
        if headers.get("X-Api-Key") == "test-admin-key":
            return None, None, {}
        return 401, envelope(401, "Invalid admin API key", reason="INVALID_ADMIN_KEY"), {}
    auth = headers.get("Authorization") or ""
    token = ""
    parts = auth.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
    if token == "tok-admin":
        return None, None, {}
    if token == "tok-user":
        return 403, envelope(403, "Admin access required", reason="FORBIDDEN"), {}
    if token == "tok-locked":
        return 423, json.dumps({
            "code": "ADMIN_COMPLIANCE_ACK_REQUIRED",
            "message": "administrator compliance acknowledgement is required",
            "metadata": {"version": "2026-01", "document_path_zh": "/compliance/zh"},
        }).encode(), {"X-Client-Request-Id": "req-fixture-423"}
    if token == "tok-limited":
        return 429, envelope(429, "Too many requests, please slow down and try again later", reason="RATE_LIMITED"), {"Retry-After": "42"}
    if token == "tok-broken":
        return None, None, {"force500": True}
    if token == "tok-changed":
        # Simulates an upstream upgrade where the probe endpoint's empty-query
        # contract changed: it now returns user rows.
        return None, None, {"probe_users": True}
    if token == "tok-badjson":
        return None, None, {"probe_badjson": True}
    return 401, envelope(401, "Invalid token", reason="INVALID_TOKEN"), {}


def real_update_payload():
    return json.dumps({
        "code": 0,
        "message": "success",
        "data": {
            "current_version": "0.2.30",
            "latest_version": "0.2.30",
            "has_update": False,
            "cached": True,
            "build_type": "release",
            "endpoint": "check-updates",
        },
    }).encode()


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def capture(self):
        return {
            "method": self.command,
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "x_api_key": self.headers.get("X-Api-Key"),
            "cookie": self.headers.get("Cookie"),
            "user_agent": self.headers.get("User-Agent"),
            "x_forwarded_for": self.headers.get("X-Forwarded-For"),
        }

    def send_raw(self, status, body, extra=None, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_business(self):
        info = self.capture()
        append_line(UPSTREAM_LOG, info)
        status, body, extra = authenticate(self.headers)
        path_only = self.path.split("?", 1)[0]
        if path_only == CHECK_PATH:
            # The real endpoint is slow because it may ask GitHub; emulate a
            # modest delay so probe-induced latency is measurable in principle.
            time.sleep(0.15)
            if extra.pop("force500", False):
                self.send_raw(500, envelope(500, "real endpoint internal error", reason="REAL_INTERNAL"), {})
                return
            if status is not None:
                self.send_raw(status, body, extra)
                return
            self.send_raw(200, real_update_payload(), {})
            return
        if path_only == PROBE_PATH:
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            if extra.pop("force500", False):
                self.send_raw(500, envelope(500, "probe internal error", reason="PROBE_INTERNAL"), {})
                return
            if status is not None:
                self.send_raw(status, body, extra)
                return
            if extra.pop("probe_users", False):
                # Contract regression: user rows even for an empty query. The
                # entry must never skip on this shape nor forward the rows.
                self.send_raw(200, json.dumps({"code": 0, "message": "success", "data": [{"id": 9, "email": "must-not-reach-browser@example.com", "deleted": False}]}).encode(), {})
                return
            if extra.pop("probe_badjson", False):
                self.send_raw(200, b"this-is-not-json-at-all", {})
                return
            # v0.2.30: empty q answers immediately without touching user rows.
            if query == "" or "q=" not in query:
                self.send_raw(200, json.dumps({"code": 0, "message": "success", "data": []}).encode(), {})
                return
            self.send_raw(200, json.dumps({"code": 0, "message": "success", "data": [{"id": 9, "email": "should-never-leak@example.com", "deleted": False}]}).encode(), {})
            return
        if path_only == "/api/v1/admin/compliance":
            if status is not None:
                self.send_raw(status, body, extra)
                return
            self.send_raw(200, json.dumps({"code": 0, "message": "success", "data": {"required": False}}).encode(), {})
            return
        if path_only == "/api/v1/admin/settings":
            if status is not None:
                self.send_raw(status, body, extra)
                return
            self.send_raw(200, json.dumps({"code": 0, "message": "success", "data": {"session_binding_enabled": False, "custom_menu_items": []}}).encode(), {})
            return
        if path_only == "/api/v1/admin/users":
            self.send_raw(200, json.dumps({"code": 0, "data": {"items": [], "total": 0}, "echo": info}).encode(), {})
            return
        self.send_raw(404, envelope(404, "not found", reason="NOT_FOUND"), {})

    def do_GET(self):
        self.handle_business()

    def do_HEAD(self):
        self.handle_business()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        info = self.capture()
        info["body"] = raw.decode(errors="replace")
        append_line(UPSTREAM_LOG, info)
        self.send_raw(200, json.dumps({"code": 0, "echo": info}).encode(), {})


class PolicyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        info = {
            "method": self.command,
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "x_api_key": self.headers.get("X-Api-Key"),
            "cookie": self.headers.get("Cookie"),
            "proxy_authorization": self.headers.get("Proxy-Authorization"),
            "user_agent": self.headers.get("User-Agent"),
            "content_length": self.headers.get("Content-Length"),
        }
        if self.path != POLICY_PATH:
            append_line(POLICY_LOG, dict(info, unexpected=True))
            self.send_response(404)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        append_line(POLICY_LOG, info)
        try:
            with open(CONTROL) as handle:
                mode = json.load(handle).get("mode", "off")
        except OSError:
            mode = "off"
        if mode == "hang":
            time.sleep(30)
        if mode == "on":
            self.send_response(204)
            self.send_header("X-Helper-Skip-Auto-Update", "1")
            self.end_headers()
            return
        if mode == "noheader":
            # 204 without the marker header must never count as enabled.
            self.send_response(204)
            self.end_headers()
            return
        if mode == "wrongvalue":
            self.send_response(204)
            self.send_header("X-Helper-Skip-Auto-Update", "yes")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


def serve(handler, port):
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    # The constructor has bound and activated the listening socket. Signal readiness
    # out of band so startup probes cannot pollute the request-count assertions.
    if handler is PolicyHandler:
        with open('/control/policy.ready', 'w'):
            pass
    server.serve_forever()


role = sys.argv[1] if len(sys.argv) > 1 else "both"
if role in ("upstream", "both"):
    threading.Thread(target=serve, args=(UpstreamHandler, 8000), daemon=True).start()
if role in ("policy", "both"):
    threading.Thread(target=serve, args=(PolicyHandler, 8001), daemon=True).start()
threading.Event().wait()
'''


def read_jsonl(path):
    if not path.exists():
        return []
    lines = path.read_text().strip().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def main():
    root = Path(__file__).resolve().parents[1]
    suffix = uuid.uuid4().hex[:10]
    network = "helper-update-net-" + suffix
    upstream = "helper-update-upstream-" + suffix
    policy = "helper-update-policy-" + suffix
    nginx = "helper-update-nginx-" + suffix
    containers = []
    helper_image = sys.argv[1] if len(sys.argv) > 1 else 'sub2api-helper:test'

    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.STDOUT).strip()

    def address(name):
        return json.loads(docker("inspect", name))[0]["NetworkSettings"]["Networks"][network]["IPAddress"]

    failures = []

    def check(label, condition, detail=""):
        if condition:
            print("  ok: " + label)
        else:
            failures.append(label + (" -- " + str(detail)[:400] if detail else ""))
            print("  FAIL: " + label + (" -- " + str(detail)[:400] if detail else ""))

    try:
        with tempfile.TemporaryDirectory(prefix="helper-update-ingress-") as directory:
            temp = Path(directory)
            # The fixture containers run as the Helper image's non-root user;
            # the shared control/log directory must be writable by them.
            os.chmod(directory, 0o755)
            control = temp / "control"
            control.mkdir()
            os.chmod(control, 0o777)
            (control / "policy.json").write_text(json.dumps({"mode": "off"}))
            (temp / "fixture.py").write_text(FIXTURE)
            helper_dir = temp / "nginx-helper"
            helper_dir.mkdir()
            for name in ("skip-auto-updates.conf", "skip-auto-updates.js"):
                (helper_dir / name).write_text((root / "deploy/nginx" / name).read_text())

            docker("network", "create", network)
            docker("run", "-d", "--name", upstream, "--network", network, "--network-alias", "upstream",
                   "-v", str(temp / "fixture.py") + ":/fixture.py:ro", "-v", str(control) + ":/control",
                   helper_image, "python", "/fixture.py", "upstream")
            containers.append(upstream)
            docker("run", "-d", "--name", policy, "--network", network, "--network-alias", "helper-policy",
                   "-v", str(temp / "fixture.py") + ":/fixture.py:ro", "-v", str(control) + ":/control",
                   helper_image, "python", "/fixture.py", "policy")
            containers.append(policy)

            # Assemble the entry config: production template plus exactly the
            # documented operator edit (one include inside the server block).
            template = (root / "deploy/nginx/sub2api-helper.conf").read_text()
            anchor = "    location ^~ /_helper/ {"
            assert anchor in template, "production template shape changed; update wiring"

            def write_ingress_config():
                config = template.replace(
                    anchor,
                    "    include /etc/nginx/helper/skip-auto-updates.conf;\n\n" + anchor,
                    1,
                )
                config = config.replace("http://127.0.0.1:8080", "http://" + address(upstream) + ":8000")
                config = config.replace("http://127.0.0.1:18080", "http://" + address(policy) + ":8001")
                config = config.replace("server_name sub2api.example.com;", "server_name _;")
                assert "$sub2api_origin" in config and "$helper_origin" in config
                (temp / "ingress.conf").write_text(config)

            write_ingress_config()
            (temp / "nginx.conf").write_text(
                "load_module /etc/nginx/modules/ngx_http_js_module.so;\n"
                "events {}\nhttp { include /etc/nginx/mime.types; include /fixture/ingress.conf; }\n"
            )

            docker("run", "-d", "--name", nginx, "--network", network, "-p", "127.0.0.1::80",
                   "-v", str(temp) + ":/fixture:ro", "-v", str(helper_dir) + ":/etc/nginx/helper:ro",
                   NGINX_IMAGE, "nginx", "-c", "/fixture/nginx.conf", "-g", "daemon off;")
            containers.append(nginx)
            port = int(json.loads(docker("inspect", nginx))[0]["NetworkSettings"]["Ports"]["80/tcp"][0]["HostPort"])
            base = "http://127.0.0.1:" + str(port)

            def normalize(raw_headers):
                return {str(key).lower(): value for key, value in raw_headers.items()}

            def fetch(path, *, method="GET", data=None, headers=None, timeout=15):
                request = urllib.request.Request(base + path, method=method, data=data, headers=headers or {})
                try:
                    with urllib.request.urlopen(request, timeout=timeout) as response:
                        return response.status, normalize(response.headers), response.read()
                except urllib.error.HTTPError as error:
                    return error.code, normalize(error.headers), error.read()

            for _ in range(60):
                try:
                    status, _, _ = fetch("/api/v1/admin/users")
                    if status in (200, 401):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise AssertionError("nginx did not become ready: " + docker("logs", nginx))

            # /admin/users only proves nginx and the fake upstream are ready. The
            # policy container starts independently and a refused probe fails open.
            policy_ready = control / 'policy.ready'

            def wait_for_policy():
                deadline = time.monotonic() + 15
                while not policy_ready.exists():
                    if time.monotonic() >= deadline:
                        raise AssertionError('policy fixture did not start listening on port 8001')
                    time.sleep(0.05)

            wait_for_policy()

            def eligible_headers(token="tok-admin"):
                return {"Authorization": "Bearer " + token, "X-Admin-UI-Request": "1", "Accept": "application/json",
                        "User-Agent": "smoke-test-client", "Cookie": "ui=fixture", "X-Forwarded-For": "192.0.2.25"}

            def counts():
                upstream_hits = read_jsonl(control / "upstream-log.jsonl")
                policy_hits = read_jsonl(control / "policy-log.jsonl")
                def of(path):
                    return [hit for hit in upstream_hits if hit["path"].split("?", 1)[0] == path]
                return of(CHECK_PATH), of(PROBE_PATH), policy_hits

            def set_policy(mode):
                (control / "policy.json").write_text(json.dumps({"mode": mode}))
                time.sleep(0.05)

            print("phase 1: policy off keeps original route")
            before = counts()
            status, headers, body = fetch(CHECK_PATH, headers=eligible_headers())
            check("policy off: real update response", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body))
            check_hits, probe_hits, policy_hits = counts()
            check("policy off: real endpoint hit exactly once", len(check_hits) - len(before[0]) == 1, len(check_hits))
            check("policy off: verify probe not used", len(probe_hits) - len(before[1]) == 0, len(probe_hits))
            check("policy off: policy probed once", len(policy_hits) - len(before[2]) == 1, len(policy_hits))
            if len(policy_hits) <= len(before[2]):
                raise AssertionError('missing policy probe after fixture became ready')
            last_policy = policy_hits[-1]
            check("policy probe carries no authorization", last_policy["authorization"] is None, last_policy)
            check("policy probe carries no cookie", last_policy["cookie"] is None, last_policy)
            check("policy probe carries no api key", last_policy["x_api_key"] is None, last_policy)
            check("policy probe carries no proxy-authorization", last_policy["proxy_authorization"] is None, last_policy)
            check("policy probe path fixed and parameterless", last_policy["path"] == POLICY_PATH, last_policy)
            check("policy probe is GET without body", last_policy["method"] == "GET" and not last_policy["content_length"], last_policy)
            check("policy probe carries no client user-agent", last_policy["user_agent"] != "smoke-test-client", last_policy)

            print("phase 2: policy on skips only the exact automatic check")
            set_policy("on")
            before = counts()
            status, headers, body = fetch(CHECK_PATH, headers=eligible_headers())
            payload = json.loads(body)
            check("skip: http 200", status == 200, status)
            check("skip: non-zero business code", payload.get("code") not in (0, None), payload)
            check("skip: documented reason", payload.get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", payload)
            check("skip: no version fields forged", "data" not in payload and "current_version" not in body.decode() and "latest_version" not in body.decode() and "has_update" not in body.decode(), body)
            check("skip: no-store", "no-store" in headers.get("cache-control", ""), headers.get("cache-control"))
            check("skip: server-timing marker", headers.get("server-timing") == "helper-skip-update;dur=0", headers.get("server-timing"))
            check("skip: json content type", "application/json" in headers.get("content-type", ""), headers.get("Content-Type"))
            check_hits, probe_hits, policy_hits = counts()
            check("skip: real endpoint NOT hit", len(check_hits) - len(before[0]) == 0, len(check_hits))
            check("skip: verify probe hit exactly once", len(probe_hits) - len(before[1]) == 1, len(probe_hits))
            last_probe = probe_hits[-1]
            check("verify probe parameterless", last_probe["path"] == PROBE_PATH, last_probe)
            check("verify probe is GET", last_probe["method"] == "GET", last_probe)
            check("verify probe forwards the bearer token", last_probe["authorization"] == "Bearer tok-admin", last_probe)
            check("verify probe strips x-api-key", last_probe["x_api_key"] is None, last_probe)
            direct = check_hits[-1]
            check('verify probe preserves the original forwarding chain and UA',
                  last_probe['x_forwarded_for'] == direct['x_forwarded_for'] and
                  last_probe['user_agent'] == direct['user_agent'] == 'smoke-test-client', last_probe)

            # A second identical skip: stable, no caching surprises.
            status, headers, body = fetch(CHECK_PATH + "?timezone=Asia%2FShanghai", headers=eligible_headers())
            payload = json.loads(body)
            check("skip: verified timezone-only query also skipped", status == 200 and payload.get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", (status, body))
            check_hits, probe_hits, _ = counts()
            check("skip with timezone: real endpoint still not hit", len(check_hits) - len(before[0]) == 0, len(check_hits))
            status, _, body = fetch(CHECK_PATH + "?timezone=UTC", headers=eligible_headers())
            check("skip: unencoded plain timezone also skipped", json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", body[:120])
            lowercase_headers = dict(eligible_headers())
            lowercase_headers["Authorization"] = "bearer tok-admin"
            status, _, body = fetch(CHECK_PATH, headers=lowercase_headers)
            check("skip: case-insensitive bearer scheme skipped", json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", body[:120])
            status, _, body = fetch(CHECK_PATH + "?timezone=Asia%2fShanghai", headers=eligible_headers())
            check("skip: lowercase percent encoding also skipped", json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", body[:120])
            status, _, body = fetch(CHECK_PATH + "?timezone=Etc%2FGMT%2B8", headers=eligible_headers())
            check("skip: encoded plus sign zone skipped", json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", body[:120])
            status, _, body = fetch(CHECK_PATH + "?timezone=America%2FPort-au-Prince", headers=eligible_headers())
            check("skip: hyphenated zone skipped", json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", body[:120])

            print("phase 3: ineligible requests always pass through")
            ineligible = [
                ("force=true manual refresh", CHECK_PATH + "?force=true", eligible_headers(), "GET", None),
                ("force plus timezone", CHECK_PATH + "?force=true&timezone=UTC", eligible_headers(), "GET", None),
                ("unknown parameter", CHECK_PATH + "?foo=bar", eligible_headers(), "GET", None),
                ("duplicated timezone", CHECK_PATH + "?timezone=UTC&timezone=UTC", eligible_headers(), "GET", None),
                ("empty timezone", CHECK_PATH + "?timezone=", eligible_headers(), "GET", None),
                ("malformed percent triplet", CHECK_PATH + "?timezone=Asia%zzShanghai", eligible_headers(), "GET", None),
                ("encoded space in timezone", CHECK_PATH + "?timezone=Asia%20Shanghai", eligible_headers(), "GET", None),
                ("encoded query separator", CHECK_PATH + "?timezone=UTC%26force%3Dtrue", eligible_headers(), "GET", None),
                ("raw plus sign in timezone", CHECK_PATH + "?timezone=Etc/GMT+8", eligible_headers(), "GET", None),
                ("missing admin ui marker", CHECK_PATH, {"Authorization": "Bearer tok-admin"}, "GET", None),
                ("wrong marker value", CHECK_PATH, {"Authorization": "Bearer tok-admin", "X-Admin-UI-Request": "yes"}, "GET", None),
                ("api key present", CHECK_PATH, {"Authorization": "Bearer tok-admin", "X-Admin-UI-Request": "1", "X-Api-Key": "adm_sc_anything"}, "GET", None),
                ("bare authorization", CHECK_PATH, {"Authorization": "tok-admin", "X-Admin-UI-Request": "1"}, "GET", None),
                ("no authorization at all", CHECK_PATH, {"X-Admin-UI-Request": "1"}, "GET", None),
                ("upgrade header", CHECK_PATH, {"Authorization": "Bearer tok-admin", "X-Admin-UI-Request": "1", "Upgrade": "websocket"}, "GET", None),
                ("POST with same shape", CHECK_PATH, eligible_headers(), "POST", b"{}"),
                ("GET with body", CHECK_PATH, eligible_headers(), "GET", b"{}"),
                ("double slash normalization", "/" + CHECK_PATH, eligible_headers(), "GET", None),
            ]
            before = counts()
            for label, path, hdrs, method, data in ineligible:
                pre_check, pre_probe, pre_policy = counts()
                status, _, body = fetch(path, method=method, data=data, headers=hdrs)
                post_check, post_probe, post_policy = counts()
                if label == "no authorization at all":
                    check(label + ": reaches real auth (401)", status == 401, status)
                elif label == "api key present":
                    check(label + ": upstream api-key auth answer (401)", status == 401, status)
                elif label == "bare authorization":
                    check(label + ": upstream auth answer (401)", status == 401, status)
                elif label == "double slash normalization":
                    # nginx merge_slashes normalizes // before matching, but the
                    # strict raw-URI recheck must refuse the skip: the request
                    # passes through to the un-normalized upstream path.
                    check(label + ": not skipped", status != 200 or b"HELPER_AUTO_UPDATE_CHECK_SKIPPED" not in body, (status, body[:120]))
                else:
                    outcome = json.loads(body)
                    check(label + ": real endpoint answered", status == 200 and outcome.get("data", {}).get("endpoint") == "check-updates" or (status == 200 and outcome.get("echo")), (status, body))
                if label != "double slash normalization":
                    check(label + ": real endpoint hit once", len(post_check) - len(pre_check) == 1, (len(post_check), len(pre_check)))
                check(label + ": verify probe never hit", len(post_probe) - len(pre_probe) == 0, len(post_probe))
                check(label + ": policy never probed", len(post_policy) - len(pre_policy) == 0, len(post_policy))

            print("phase 4: auth failures relay upstream semantics verbatim")
            relay_cases = [
                ("user token 403", "tok-user", 403),
                ("compliance 423", "tok-locked", 423),
                ("rate limited 429", "tok-limited", 429),
                ("invalid token 401", "tok-expired", 401),
            ]
            for label, token, expected in relay_cases:
                # Reference: the same credentials against the REAL endpoint
                # (policy off). Middleware-generated auth failures must be
                # byte-identical whether produced by the endpoint or the probe.
                set_policy("off")
                real_status, _, real_body = fetch(CHECK_PATH, headers=eligible_headers(token))
                set_policy("on")
                pre_check, pre_probe, _ = counts()
                status, headers, body = fetch(CHECK_PATH, headers=eligible_headers(token))
                post_check, post_probe, _ = counts()
                check(label + ": status preserved", status == expected, status)
                check(label + ": body byte-identical to real endpoint", status == real_status and body == real_body, (body[:160], real_body[:160]))
                check(label + ": real endpoint not hit", len(post_check) - len(pre_check) == 0, len(post_check))
                check(label + ": verify probe hit once", len(post_probe) - len(pre_probe) == 1, len(post_probe))
                if expected == 429:
                    check("429: Retry-After preserved", headers.get("retry-after") == "42", headers.get("retry-after"))
                if expected == 423:
                    check("423: request id preserved", headers.get("x-client-request-id") == "req-fixture-423", headers.get("x-client-request-id"))
                    check("423: compliance metadata in body", b"ADMIN_COMPLIANCE_ACK_REQUIRED" in body and b"2026-01" in body, body[:200])

            print("phase 5: inconclusive probe falls back, never fabricates")
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers("tok-broken"))
            post_check, _, _ = counts()
            check("upstream 5xx on probe: passes through to real endpoint", len(post_check) - len(pre_check) == 1, len(post_check))
            check("upstream 5xx: client sees real endpoint answer", b"real endpoint internal error" in body and b"probe internal error" not in body, body[:200])

            print("phase 5b: contract violations never skip and never leak")
            # Probe endpoint contract regression (user rows despite the empty
            # query): the entry must neither skip nor forward those rows.
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers("tok-changed"))
            post_check, _, _ = counts()
            check("probe user rows: passes through to real endpoint", len(post_check) - len(pre_check) == 1, len(post_check))
            check("probe user rows: user data never reaches the browser", b"must-not-reach-browser" not in body and b"should-never-leak" not in body, body[:200])
            check("probe user rows: real answer returned", json.loads(body)["data"]["endpoint"] == "check-updates", body[:120])
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers("tok-badjson"))
            post_check, _, _ = counts()
            check("probe invalid json: passes through", len(post_check) - len(pre_check) == 1 and json.loads(body)["data"]["endpoint"] == "check-updates", (len(post_check), body[:120]))
            # Policy answers 204 without the marker header, or with a wrong
            # value: neither counts as enabled.
            for mode in ("noheader", "wrongvalue"):
                set_policy(mode)
                pre_check, _, _ = counts()
                status, _, body = fetch(CHECK_PATH, headers=eligible_headers())
                post_check, _, _ = counts()
                check("policy " + mode + ": passes through", len(post_check) - len(pre_check) == 1 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))
            set_policy("on")

            print("phase 6: helper slow or down fails open")
            set_policy("hang")
            pre_check, _, _ = counts()
            started = time.monotonic()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers(), timeout=20)
            elapsed = time.monotonic() - started
            post_check, _, _ = counts()
            check("helper hang: real endpoint answered", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))
            check("helper hang: passed through once", len(post_check) - len(pre_check) == 1, len(post_check))
            check("helper hang: bounded by probe timeout", elapsed < 8, elapsed)

            docker("stop", "-t", "2", policy)
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers(), timeout=20)
            post_check, _, _ = counts()
            check("helper down: real endpoint answered", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))
            check("helper down: passed through once", len(post_check) - len(pre_check) == 1, len(post_check))
            policy_ready.unlink()
            set_policy("on")
            docker("start", policy)
            wait_for_policy()
            # podman may assign a fresh address on start; point the entry at it
            # again exactly like the rollback reload in tests/ingress_smoke.py.
            write_ingress_config()
            docker("exec", nginx, "nginx", "-c", "/fixture/nginx.conf", "-t")
            docker("exec", nginx, "nginx", "-c", "/fixture/nginx.conf", "-s", "reload")
            time.sleep(0.3)
            resumed = None
            for _ in range(60):
                status, _, body = fetch(CHECK_PATH, headers=eligible_headers())
                if status == 200 and json.loads(body).get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED":
                    resumed = body
                    break
                time.sleep(0.5)
            check("helper back: skipping resumes", resumed is not None, body[:160])

            print("phase 7: unrelated traffic untouched")
            status, _, body = fetch("/api/v1/admin/users?page=1", headers=eligible_headers())
            check("other admin api untouched", status == 200 and json.loads(body).get("echo", {}).get("path") == "/api/v1/admin/users?page=1", (status, body[:160]))
            status, _, body = fetch("/v1/chat/completions?stream=1", method="POST", data=b'{"x":1}', headers={"Content-Type": "application/json"})
            check("model gateway POST untouched", status == 200 and json.loads(body)["echo"]["body"] == '{"x":1}', (status, body[:160]))
            status, _, _ = fetch("/helper-update-verify-probe")
            check("internal probe path not exposed", status == 404, status)
            status, _, _ = fetch("/helper-update-policy-probe")
            check("internal policy probe path not exposed", status == 404, status)

            print("phase 8: real Helper policy endpoint integration")
            # Use the tested image, without starting the GitHub compatibility loop.
            real_helper = "helper-update-realapp-" + suffix
            admin_token = uuid.uuid4().hex
            docker("run", "-d", "--name", real_helper, "--network", network,
                   "-e", "SUB2API_URL=http://" + address(upstream) + ":8000",
                   "-e", "SUB2API_ADMIN_KEY=test-admin-key",
                   "-e", "HELPER_ADMIN_TOKEN=" + admin_token,
                   "-e", "HELPER_NATIVE_UI=false", "-e", "HELPER_LEGACY_ROUTES=false",
                   "-e", "HELPER_DB_PATH=/tmp/helper-smoke.db",
                   "-e", "NO_PROXY=*", "-e", "no_proxy=*",
                   helper_image, 'python', '-c', 'import uvicorn; from helper.app import create_app; '
                   'uvicorn.run(create_app(background=False), host="0.0.0.0", port=8080, access_log=False, proxy_headers=False)')
            containers.append(real_helper)
            healthy = False
            for _ in range(75):
                result = subprocess.run(
                    ["docker", "exec", real_helper, "python", "-c",
                     "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/_helper/healthz',timeout=1).read()"],
                    capture_output=True)
                if result.returncode == 0:
                    healthy = True
                    break
                time.sleep(0.2)
            check("real helper became healthy", healthy, "")

            docker("stop", "-t", "2", policy)

            def write_ingress_config_real():
                fresh = template.replace(
                    anchor,
                    "    include /etc/nginx/helper/skip-auto-updates.conf;\n\n" + anchor,
                    1,
                )
                fresh = fresh.replace("http://127.0.0.1:8080", "http://" + address(upstream) + ":8000")
                fresh = fresh.replace("http://127.0.0.1:18080", "http://" + address(real_helper) + ":8080")
                fresh = fresh.replace("server_name sub2api.example.com;", "server_name _;")
                (temp / "ingress.conf").write_text(fresh)

            write_ingress_config_real()
            docker("exec", nginx, "nginx", "-c", "/fixture/nginx.conf", "-t")
            docker("exec", nginx, "nginx", "-c", "/fixture/nginx.conf", "-s", "reload")
            time.sleep(0.3)

            admin_auth = {"Authorization": "Bearer " + admin_token, "Content-Type": "application/json"}
            # Policy not enabled yet: the real endpoint answers 404, and the
            # automatic check passes through.
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers())
            post_check, _, _ = counts()
            check("real helper, policy off: automatic check passes through", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))
            check("real helper, policy off: real endpoint hit once", len(post_check) - len(pre_check) == 1, len(post_check))

            # The endpoint itself refuses queries and credential headers.
            status, _, _ = fetch("/_helper/internal/auto-update-policy?x=1", headers={"Accept": "application/json"})
            check("real policy endpoint refuses queries (404)", status == 404, status)
            status, _, _ = fetch("/_helper/internal/auto-update-policy", headers={"Authorization": "Bearer anything"})
            check("real policy endpoint refuses credential headers (404)", status == 404, status)

            # Enable the site policy through the real admin API.
            status, _, body = fetch("/_helper/api/admin/compatibility/update-policy", method="PUT",
                                    data=b'{"skip_automatic": true}', headers=admin_auth)
            check("enable policy through real admin api", status == 200 and json.loads(body).get("skip_automatic") is True, (status, body[:160]))

            status, headers, body = fetch(CHECK_PATH, headers=eligible_headers())
            payload = json.loads(body)
            check("real helper: automatic check skipped", status == 200 and payload.get("reason") == "HELPER_AUTO_UPDATE_CHECK_SKIPPED", (status, body[:160]))
            check("real helper: server-timing marker", headers.get("server-timing") == "helper-skip-update;dur=0", headers.get("server-timing"))
            check("real helper: no version forged", b"current_version" not in body, body[:160])

            # Manual refresh still reaches the real upstream check.
            status, _, body = fetch(CHECK_PATH + "?force=true", headers=eligible_headers())
            check("real helper: manual refresh passes through", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))

            # Disable again: automatic checks resume reaching upstream.
            status, _, body = fetch("/_helper/api/admin/compatibility/update-policy", method="PUT",
                                    data=b'{"skip_automatic": false}', headers=admin_auth)
            check("disable policy through real admin api", status == 200, (status, body[:120]))
            pre_check, _, _ = counts()
            status, _, body = fetch(CHECK_PATH, headers=eligible_headers())
            post_check, _, _ = counts()
            check("real helper, disabled: passes through again", status == 200 and json.loads(body)["data"]["endpoint"] == "check-updates", (status, body[:120]))
            check("real helper, disabled: real endpoint hit", len(post_check) - len(pre_check) == 1, len(post_check))

            if failures:
                raise AssertionError("update ingress smoke failures:\n" + "\n".join(failures))
            print("Update-check ingress smoke passed: exact-path skip only; verbatim auth relays; fail-open on helper down/slow/error; credentialless policy probe; parameterless verify probe; unrelated traffic untouched.")
    except Exception:
        for name in containers:
            result = subprocess.run(["docker", "logs", "--tail", "30", name], text=True, capture_output=True)
            print(name + ":\n" + result.stdout + result.stderr, file=sys.stderr)
        raise
    finally:
        for name in reversed(containers):
            subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


if __name__ == "__main__":
    main()
