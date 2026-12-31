"""Isolated Docker smoke-test fixture. Never point at a real deployment."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from threading import Lock
from urllib.parse import parse_qs, urlsplit

ACCOUNT = {"id": 1, "name": "夜间免费账号", "platform": "openai", "status": "active", "schedulable": False}
USERS = [
    {"id": 1, "username": "admin", "email": "admin@example.invalid", "role": "admin", "status": "active", "last_used_at": "2026-01-01T00:00:00Z"},
    {"id": 2, "username": "private-user", "email": "private@example.invalid", "role": "user", "status": "active", "last_used_at": "2026-01-01T00:00:00Z"},
    {"id": 4, "username": "second-user", "email": "second@example.invalid", "role": "user", "status": "active"},
    {"id": 5, "username": "third-user", "email": "third@example.invalid", "role": "user", "status": "active"},
]
GROUP = {"id": 3, "name": "订阅分组", "status": "active", "subscription_type": "subscription", "is_exclusive": False,
         "rate_multiplier": 1, "daily_limit_usd": 100, "weekly_limit_usd": 100, "monthly_limit_usd": 100}
MUTATIONS = Lock()
BALANCES = {1: 0, 2: 0, 4: 0, 5: 0}
MONTHLY_COSTS = {1: 120, 2: 100, 4: 80, 5: 60}
BALANCE_NOTES = {}
SUBSCRIPTIONS = {}
REVOKED = {}
REDEEMED = {}
SETTINGS = {"smtp_host": "", "smtp_port": 587, "smtp_username": "", "smtp_from_email": "", "smtp_from_name": "",
            "smtp_use_tls": True, "session_binding_enabled": False, "custom_menu_items": [
    {"id": "existing-docs", "label": "原有文档", "url": "https://example.invalid", "visibility": "user", "sort_order": 0, "icon_svg": ""}
]}
GIF_RESPONSE = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
# Gateway listings per ordinary key, in the gateway's own shape (no code/data envelope).
MODEL_LISTS = {
    "fixture-model-key": {"object": "list", "data": [{"id": "fixture-model", "object": "model", "owned_by": "openai"}, {"id": "fixture-model"}]},
    "fixture-other-model-key": {"object": "list", "data": [{"id": "fixture-other-model", "reasoningEffort": "high",
                                                            "reasoningEfforts": [{"value": "low"}, {"value": "high", "default": True}]}]},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def do_PUT(self):
        self.handle_api()

    def handle_api(self):
        path = self.path.split("?", 1)[0]
        query = parse_qs(urlsplit(self.path).query)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or "{}")
        if path == "/":
            output = b'<!doctype html><html><head><title>sub2api fixture</title></head><body><div id="app">Original upstream page</div><script type="module" src="/assets/fixture-app.js"></script></body></html>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)
            return
        if path.startswith("/api/v1/admin/"):
            if self.headers.get("x-api-key") != "fixture-admin-key":
                return self.reply(401, {})
        elif self.headers.get("x-api-key"):
            return self.reply(400, {"error": "management credential leaked"})
        if path in ('/fixture-prices.json', '/fixture-prices.sha256'):
            prices = (b'{"fixture-model":{"input_cost_per_token":1e-6,"output_cost_per_token":2e-6},'
                      b'"fixture-other-model":{"input_cost_per_token":3e-6,"output_cost_per_token":4e-6}}')
            payload = prices if path.endswith('.json') else hashlib.sha256(prices).hexdigest().encode('ascii')
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path.endswith("/accounts/1/schedulable"):
            ACCOUNT["schedulable"] = body["schedulable"]
            data = ACCOUNT
        elif path.endswith("/accounts"):
            data = self.page([ACCOUNT])
        elif path.endswith("/users"):
            data = self.page(USERS)
        elif re.fullmatch(r"/api/v1/admin/users/\d+/balance", path):
            uid = int(path.split("/")[-2])
            assert self.command == "POST" and self.headers.get("Idempotency-Key") and body["operation"] in ("add", "subtract")
            delta = body["balance"] if body["operation"] == "add" else -body["balance"]
            with MUTATIONS:
                if BALANCES[uid] + delta < 0:
                    return self.reply(500, {})
                BALANCE_NOTES[self.headers["Idempotency-Key"]] = body.get("notes")
                BALANCES[uid] += delta
                data = {"id": uid, "balance": BALANCES[uid]}
        elif re.fullmatch(r"/api/v1/admin/users/\d+/subscriptions", path):
            assert self.command == "GET"
            uid = int(path.split("/")[-2])
            with MUTATIONS:
                data = [row for row in SUBSCRIPTIONS.values() if row["user_id"] == uid]
        elif re.fullmatch(r"/api/v1/admin/subscriptions/\d+/(revoke|restore)", path):
            assert self.command == "POST"
            sid = int(path.split("/")[-2])
            source, target = (SUBSCRIPTIONS, REVOKED) if path.endswith("/revoke") else (REVOKED, SUBSCRIPTIONS)
            with MUTATIONS:
                if sid not in source:
                    return self.reply(404, {})
                data = target[sid] = source.pop(sid)
        elif path == "/api/v1/admin/redeem-codes/create-and-redeem":
            assert self.command == "POST" and self.headers.get("Idempotency-Key")
            assert body["type"] == "subscription" and body["value"] == body["validity_days"]
            with MUTATIONS:
                if body["code"] not in REDEEMED:
                    now = datetime.now(timezone.utc)
                    sid = max([0, *SUBSCRIPTIONS, *REVOKED]) + 1
                    SUBSCRIPTIONS[sid] = {"id": sid, "user_id": body["user_id"], "group_id": body["group_id"],
                                          "status": "active", "starts_at": now.isoformat(),
                                          "expires_at": (now + timedelta(days=body["validity_days"])).isoformat()}
                    REDEEMED[body["code"]] = SUBSCRIPTIONS[sid]
                data = REDEEMED[body["code"]]
        elif re.fullmatch(r"/api/v1/admin/users/\d+", path):
            uid = int(path.split("/")[-1])
            data = next(user for user in USERS if user["id"] == uid)
            if self.command == "PUT":
                data.update(body)
            data = {**data, "balance": BALANCES[uid]}
        elif path == "/api/v1/admin/groups":
            # The admin API returns base names together with their translations.
            data = self.page([{**GROUP, "i18n": {"zh-CN": {"name": "订阅分组（中文）"}}},
                              {**GROUP, "id": 4, "name": "第二分组", "subscription_type": "standard",
                               "i18n": {"zh-CN": {"name": "第二分组（中文）"}}}])
        elif path == "/api/v1/admin/groups/3":
            if self.command == "PUT":
                GROUP.update(body)
            data = GROUP
        elif path == "/api/v1/admin/dashboard/users-trend":
            start, end = query["start_date"][0], query["end_date"][0]
            data = {"start_date": start, "end_date": end, "granularity": query["granularity"][0],
                    "trend": [{"user_id": uid, "date": start[:7], "actual_cost": amount, "requests": 10, "tokens": 100}
                              for uid, amount in MONTHLY_COSTS.items()][:int(query["limit"][0])]}
        elif path == "/api/v1/admin/dashboard/groups":
            uid = int(query["user_id"][0])
            data = {"start_date": query["start_date"][0], "end_date": query["end_date"][0],
                    "groups": [{"group_id": 3, "actual_cost": MONTHLY_COSTS[uid], "requests": 10, "total_tokens": 100}]}
        elif path == "/api/v1/admin/usage/stats":
            assert "user_id" not in query and query["nocache"] == ["true"]
            data = {"total_actual_cost": sum(MONTHLY_COSTS.values()), "total_requests": len(MONTHLY_COSTS) * 10,
                    "total_tokens": len(MONTHLY_COSTS) * 100}
        elif path.endswith("/compliance"):
            data = {"required": False, "acknowledgement": {"admin_user_id": 1}}
        elif path.endswith("/api-keys") or path == "/api/v1/keys":
            owner = 1 if path.endswith("/api-keys") else 2
            keys = [{"id": owner, "name": "测试分组 Key", "user_id": owner,
                     "key": "fixture-model-key", "group_id": 3, "status": "active", "quota": 0,
                     "group": {"id": 3, "name": "标准分组", "status": "active"}}]
            if owner == 1:
                keys.append({"id": 9, "name": "第二分组 Key", "user_id": 1, "key": "fixture-other-model-key",
                             "group_id": 4, "status": "active", "quota": 0,
                             "group": {"id": 4, "name": "第二分组", "status": "active"}})
            else:
                keys.append({'id': 12, 'name': 'private-key-label-not-a-group', 'group_id': 4, 'user_id': owner,
                             'status': 'inactive', 'group': {'id': 4, 'name': '第二分组'}})
            data = self.page(keys)
        elif path.endswith("/settings"):
            if self.command == "PUT":
                if set(body) != {"custom_menu_items"}:
                    return self.reply(400, {})
                SETTINGS.update(body)
            data = SETTINGS
        elif path.endswith("/system/version"):
            data = {"version": "0.2.22"}
        elif path in ("/api/v1/user/profile", "/api/v1/auth/me"):
            user = USERS[0] if self.headers.get("Authorization") == "Bearer fixture-admin-jwt" else USERS[1]
            data = {**user, "balance": BALANCES[user["id"]]}
            if path == "/api/v1/auth/me":
                data["run_mode"] = "standard"
        elif path == "/api/v1/groups/available":
            if self.headers.get("Authorization") != "Bearer fixture-user-jwt":
                return self.reply(401, {})
            data = [{**GROUP, "is_exclusive": False}, {**GROUP, "id": 4, "name": "第二分组",
                    "subscription_type": "standard", "is_exclusive": False}]
            # Like sub2api's user API: names come back in the interface language that was asked for.
            if self.headers.get("Accept-Language") == "en":
                data = [{**group, "name": "Subscription group" if group["id"] == 3 else "Second group"} for group in data]
        elif path == "/v1/models":
            # Authenticated like any gateway call: the ordinary key only, never the management key.
            key = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if key not in MODEL_LISTS:
                return self.reply(401, {})
            return self.reply(200, MODEL_LISTS[key])
        elif path.endswith("/models"):
            data = {"models": [{"model": "fixture-model", "requests": 10, "input_tokens": 100,
                                "output_tokens": 20, "cache_read_tokens": 0, "cache_creation_tokens": 0,
                                "total_tokens": 120, "cost": 0.02, "actual_cost": 0.01}]}
        elif path == "/api/v1/admin/dashboard/user-breakdown":
            # Upstream defines total_tokens = input + output + cache (creation + read), so the rows follow that.
            data = {"users": [{"user_id": user_id, "email": email, "requests": requests, "input_tokens": input_tokens, "output_tokens": output_tokens,
                               "cache_tokens": cache_tokens, "total_tokens": input_tokens + output_tokens + cache_tokens, "cost": actual_cost,
                               "actual_cost": actual_cost, "account_cost": round(actual_cost / 2, 6)}
                              for user_id, email, requests, input_tokens, output_tokens, cache_tokens, actual_cost in (
                                  (1, "admin@example.invalid", 1, 10, 2, 4, 0.001),
                                  (2, "private@example.invalid", 6, 60, 12, 30, 0.006),
                                  (4, "second@example.invalid", 3, 30, 6, 15, 0.003))],
                    "start_date": query.get("start_date", [""])[0], "end_date": query.get("end_date", [""])[0]}
            sort_by = query.get("sort_by", ["actual_cost"])[0]
            assert sort_by in ("actual_cost", "total_tokens")
            data["users"].sort(key=lambda row: row[sort_by], reverse=True)
            data["users"] = data["users"][:int(query.get("limit", ["200"])[0])]
        elif path.endswith("/users-ranking"):
            data = {"ranking": [{"user_id": 2, "username": "private-user", "email": "private@example.invalid",
                                 "requests": 10, "tokens": 120, "actual_cost": 0.01}]}
        elif path in {"/v1/chat/completions", "/v1/responses"}:
            expected_key = "fixture-other-model-key" if body.get("model") == "fixture-other-model" else "fixture-model-key"
            if self.headers.get("Authorization") != f"Bearer {expected_key}":
                return self.reply(401, {})
            prompt = body["messages"][0]["content"] if "messages" in body else body["input"]
            answers = {"计算 17 × 23。只输出整数答案。": "391", "字符串 SUB2API 中有多少个字母（数字不计）？只输出整数。": "6",
                       "所有蓝球都是圆的。某个物体是蓝球。该物体是否一定是圆的？只输出 YES 或 NO。": "YES",
                       "将列表 [9, 2, 11, -1] 从小到大排序，只输出 JSON 数组，不加解释。": "[-1,2,9,11]",
                       "有 3 个盒子，每盒 4 个球，拿走 5 个球，还剩多少？只输出整数。": "7"}
            answer = answers.get(prompt)
            if answer is None:
                # Like models that ignore "no Markdown": a preamble, a tagged fence and an XML prolog.
                artwork = ('好的，这是您要的湖畔作品：\n\n```svg\n<?xml version="1.0" encoding="UTF-8"?>\n'
                           '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 60 40"><title>湖畔</title>'
                           '<rect width="60" height="40" fill="#1b766e"/><script>alert(1)</script></svg>\n```')
                if path.endswith("responses"):
                    return self.reply(200, {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": artwork}]}]})
                return self.reply(200, {"choices": [{"message": {"content": artwork}}]})
            if path.endswith("responses"):
                content = [{"type": "output_text", "text": answer}]
                if prompt.startswith("计算"):
                    content.append({"type": "output_image", "image_url": GIF_RESPONSE})
                return self.reply(200, {"output": [{"type": "message", "content": content}]})
            return self.reply(200, {"choices": [{"message": {"content": answer}}]})
        else:
            return self.reply(404, {})
        self.reply(200, {"code": 0, "message": "success", "data": data})

    @staticmethod
    def page(items):
        return {"items": items, "total": len(items), "page": 1, "page_size": 100, "pages": 1}

    def reply(self, status, payload):
        output = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(output)))
        self.end_headers()
        self.wfile.write(output)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
