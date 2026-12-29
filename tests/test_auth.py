"""登录、会话与管理员账户接口测试（只用临时账本）。

覆盖：首次打开必须创建管理员；未登录时 /api/* 全部 401；会话 Cookie 与过期；普通成员不能进账户管理；
管理员建号 / 改角色 / 重置密码 / 停用 / 删除以及「最后一个管理员」保护；改密后其他会话失效；登录失败节流。
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from http import HTTPStatus
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server as server_mod
from inventory import accounts
from inventory.service import InventoryService
from server import create_server

ADMIN = {"username": "admin", "display_name": "张三", "password": "secret123"}


class AuthHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "auth.sqlite3"
        self.httpd = create_server(self.db_path, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address
        self.base = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server_mod._login_fails.clear()  # 登录失败节流是进程内内存，测试之间清掉互不影响

    # ---------- helpers ----------
    def req(self, method: str, path: str, payload=None, cookie: str | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if cookie:
            headers["Cookie"] = cookie
        request = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers.get("Set-Cookie", "")
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8")), e.headers.get("Set-Cookie", "")

    def setup_admin(self, **overrides) -> str:
        body = dict(ADMIN, **overrides)
        status, res, set_cookie = self.req("POST", "/api/auth/setup", body)
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"])
        return set_cookie.split(";", 1)[0]

    def login(self, username: str, password: str):
        status, res, set_cookie = self.req("POST", "/api/auth/login", {"username": username, "password": password})
        return status, res, (set_cookie.split(";", 1)[0] if set_cookie else "")

    # ---------- tests ----------
    def test_first_run_requires_setup_and_all_apis_need_login(self) -> None:
        status, res, _ = self.req("GET", "/api/auth/status")
        self.assertEqual(status, 200)
        self.assertEqual(res["data"], {"setup_required": True, "authenticated": False, "user": None, "demo": False, "catalog_review": False})

        for method, path, payload in [
            ("GET", "/api/state", None),
            ("GET", "/api/warehouse/state", None),
            ("GET", "/api/ai/config", None),
            ("GET", "/api/admin/users", None),
            ("POST", "/api/action", {"name": "list_products", "args": {}}),
            ("POST", "/api/chat", {"message": "查库存", "request_id": "chat-no-auth"}),
            ("POST", "/api/auth/change-password", {"current_password": "x", "new_password": "y123456"}),
        ]:
            status, body, _ = self.req(method, path, payload)
            self.assertEqual(status, HTTPStatus.UNAUTHORIZED, (method, path, body))
            self.assertEqual(body["error"]["code"], "UNAUTHENTICATED", (method, path))

        # 静态页面仍然可取（登录页要用），页面里带登录容器
        with urlopen(self.base + "/index.html", timeout=8) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('id="authGate"', html)
        self.assertIn("auth.js", html)

    def test_setup_creates_admin_and_cannot_run_twice(self) -> None:
        # 弱密码 / 非法用户名被拒，且不会留下账号
        status, res, _ = self.req("POST", "/api/auth/setup", {"username": "admin", "display_name": "张三", "password": "123"})
        self.assertEqual(status, 400)
        self.assertEqual(res["error"]["code"], "WEAK_PASSWORD")
        status, res, _ = self.req("POST", "/api/auth/setup", {"username": "a b", "display_name": "张三", "password": "secret123"})
        self.assertEqual(status, 400)
        self.assertEqual(res["error"]["code"], "INVALID_USERNAME")

        status, res, set_cookie = self.req("POST", "/api/auth/setup", ADMIN)
        self.assertEqual(status, 200, res)
        user = res["data"]["user"]
        self.assertEqual((user["username"], user["display_name"], user["role"]), ("admin", "张三", "admin"))
        self.assertNotIn("password_hash", json.dumps(user))
        self.assertNotIn('"password"', json.dumps(user))
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        cookie = set_cookie.split(";", 1)[0]

        status, res, _ = self.req("GET", "/api/auth/status", cookie=cookie)
        self.assertEqual(res["data"]["setup_required"], False)
        self.assertTrue(res["data"]["authenticated"])
        self.assertEqual(res["data"]["user"]["display_name"], "张三")

        status, state, _ = self.req("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(state["data"]["user"]["username"], "admin")

        # 已有账号后不能再走首次设置
        status, res, _ = self.req("POST", "/api/auth/setup", {"username": "other", "display_name": "x", "password": "secret123"})
        self.assertEqual(status, HTTPStatus.CONFLICT)
        self.assertEqual(res["error"]["code"], "SETUP_ALREADY_DONE")

    def test_password_and_session_are_stored_hashed(self) -> None:
        cookie = self.setup_admin()
        token = cookie.split("=", 1)[1]
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute("SELECT password_hash FROM app_users WHERE username = 'admin'").fetchone()
            self.assertTrue(row[0].startswith("pbkdf2_sha256$"))
            self.assertNotIn("secret123", row[0])
            hashes = [r[0] for r in conn.execute("SELECT token_hash FROM app_sessions").fetchall()]
            self.assertEqual(len(hashes), 1)
            self.assertNotEqual(hashes[0], token)
            self.assertEqual(len(hashes[0]), 64)  # sha256 hex
        finally:
            conn.close()

    def test_login_logout_and_wrong_password(self) -> None:
        self.setup_admin()
        status, res, cookie = self.login("admin", "wrong-password")
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(res["error"]["code"], "INVALID_CREDENTIALS")
        self.assertEqual(cookie, "")

        status, res, cookie = self.login("ADMIN", "secret123")  # 用户名不区分大小写
        self.assertEqual(status, 200, res)
        self.assertTrue(cookie.startswith("daju_session="))
        self.assertEqual(res["data"]["user"]["display_name"], "张三")

        status, state, _ = self.req("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, 200)

        status, res, set_cookie = self.req("POST", "/api/auth/logout", {}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", set_cookie)
        status, body, _ = self.req("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)

    def test_member_cannot_access_admin_api(self) -> None:
        admin_cookie = self.setup_admin()
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "create", "username": "lisi", "display_name": "李四", "password": "secret456", "role": "member"}, cookie=admin_cookie)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["user"]["role"], "member")
        lisi_id = res["data"]["user"]["id"]

        status, res, member_cookie = self.login("lisi", "secret456")
        self.assertEqual(status, 200)
        self.assertEqual(res["data"]["user"]["role_label"], "普通成员")

        # 普通成员能用业务接口
        status, state, _ = self.req("GET", "/api/state", cookie=member_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(state["data"]["user"]["display_name"], "李四")
        status, res, _ = self.req("POST", "/api/action", {"name": "list_products", "args": {}}, cookie=member_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])

        # 但账户管理接口一律 403
        status, res, _ = self.req("GET", "/api/admin/users", cookie=member_cookie)
        self.assertEqual(status, HTTPStatus.FORBIDDEN)
        self.assertEqual(res["error"]["code"], "FORBIDDEN")
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_active", "id": lisi_id, "active": True}, cookie=member_cookie)
        self.assertEqual(status, HTTPStatus.FORBIDDEN)

        # 管理员可以列出账号与角色表
        status, res, _ = self.req("GET", "/api/admin/users", cookie=admin_cookie)
        self.assertEqual(status, 200)
        usernames = [u["username"] for u in res["data"]["items"]]
        self.assertEqual(usernames, ["admin", "lisi"])
        self.assertEqual(res["data"]["roles"], {"admin": "管理员", "manager": "经理", "member": "普通成员", "customer": "顾客"})

    def test_admin_manages_users_and_last_admin_is_protected(self) -> None:
        admin_cookie = self.setup_admin()
        status, res, _ = self.req("GET", "/api/admin/users", cookie=admin_cookie)
        admin_id = res["data"]["items"][0]["id"]

        # 重名（不区分大小写）被拒
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "create", "username": "Admin", "display_name": "冒名", "password": "secret456"}, cookie=admin_cookie)
        self.assertEqual(status, 400)
        self.assertEqual(res["error"]["code"], "USERNAME_TAKEN")

        status, res, _ = self.req("POST", "/api/admin/users", {"action": "create", "username": "wangwu", "display_name": "王五", "password": "secret456", "role": "member"}, cookie=admin_cookie)
        self.assertEqual(status, 200, res)
        wang_id = res["data"]["user"]["id"]

        # 改姓名与角色
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "update", "id": wang_id, "display_name": "王五（经理）", "role": "admin"}, cookie=admin_cookie)
        self.assertEqual(status, 200, res)
        self.assertEqual((res["data"]["user"]["display_name"], res["data"]["user"]["role"]), ("王五（经理）", "admin"))

        # 最后一个管理员：不能停用、不能降级、不能删除
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_active", "id": admin_id, "active": False}, cookie=admin_cookie)
        self.assertEqual(res["error"]["code"], "CANNOT_DISABLE_SELF")
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "delete", "id": admin_id}, cookie=admin_cookie)
        self.assertEqual(res["error"]["code"], "CANNOT_DELETE_SELF")
        # 把王五降回普通成员后，admin 就是唯一管理员
        self.req("POST", "/api/admin/users", {"action": "update", "id": wang_id, "display_name": "王五", "role": "member"}, cookie=admin_cookie)
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "update", "id": admin_id, "display_name": "张三", "role": "member"}, cookie=admin_cookie)
        self.assertEqual(res["error"]["code"], "LAST_ADMIN")
        # 有两个管理员时：王五不能停用自己；admin 可以停用王五（还剩一个管理员）
        self.req("POST", "/api/admin/users", {"action": "update", "id": wang_id, "display_name": "王五", "role": "admin"}, cookie=admin_cookie)
        _, _, wang_cookie = self.login("wangwu", "secret456")
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_active", "id": wang_id, "active": False}, cookie=wang_cookie)
        self.assertEqual(res["error"]["code"], "CANNOT_DISABLE_SELF")
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_active", "id": wang_id, "active": False}, cookie=admin_cookie)
        self.assertEqual(status, 200, res)
        self.assertFalse(res["data"]["user"]["active"])
        # 被停用账号的会话立即失效，且不能再登录
        status, _, _ = self.req("GET", "/api/state", cookie=wang_cookie)
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        status, res, _ = self.login("wangwu", "secret456")
        self.assertEqual(status, HTTPStatus.FORBIDDEN)
        self.assertEqual(res["error"]["code"], "USER_DISABLED")
        # 重新启用后可以登录
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_active", "id": wang_id, "active": True}, cookie=admin_cookie)
        self.assertEqual(status, 200)
        status, res, wang_cookie = self.login("wangwu", "secret456")
        self.assertEqual(status, 200)

        # 重置密码：旧会话失效，旧密码不能再用
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "set_password", "id": wang_id, "password": "newpass789"}, cookie=admin_cookie)
        self.assertEqual(status, 200)
        status, _, _ = self.req("GET", "/api/state", cookie=wang_cookie)
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.login("wangwu", "secret456")[0], HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.login("wangwu", "newpass789")[0], 200)

        # 删除：只剩一个管理员（admin）时删除普通成员成功；最后一个管理员不可删
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "update", "id": wang_id, "display_name": "王五", "role": "member"}, cookie=admin_cookie)
        self.assertEqual(status, 200)
        status, res, _ = self.req("POST", "/api/admin/users", {"action": "delete", "id": wang_id}, cookie=admin_cookie)
        self.assertEqual(status, 200, res)
        status, res, _ = self.req("GET", "/api/admin/users", cookie=admin_cookie)
        self.assertEqual([u["username"] for u in res["data"]["items"]], ["admin"])

    def test_change_password_keeps_current_session_and_drops_others(self) -> None:
        first = self.setup_admin()
        _, _, second = self.login("admin", "secret123")
        self.assertEqual(self.req("GET", "/api/state", cookie=first)[0], 200)
        self.assertEqual(self.req("GET", "/api/state", cookie=second)[0], 200)

        status, res, _ = self.req("POST", "/api/auth/change-password", {"current_password": "bad", "new_password": "newpass456"}, cookie=first)
        self.assertEqual(res["error"]["code"], "INVALID_PASSWORD")
        status, res, _ = self.req("POST", "/api/auth/change-password", {"current_password": "secret123", "new_password": "secret123"}, cookie=first)
        self.assertEqual(res["error"]["code"], "SAME_PASSWORD")

        status, res, _ = self.req("POST", "/api/auth/change-password", {"current_password": "secret123", "new_password": "newpass456"}, cookie=first)
        self.assertEqual(status, 200, res)
        # 当前会话保留，另一个会话失效
        self.assertEqual(self.req("GET", "/api/state", cookie=first)[0], 200)
        self.assertEqual(self.req("GET", "/api/state", cookie=second)[0], HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.login("admin", "secret123")[0], HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.login("admin", "newpass456")[0], 200)

    def test_login_throttle_after_repeated_failures(self) -> None:
        self.setup_admin()
        for _ in range(10):
            status, res, _ = self.login("admin", "wrong-password")
            self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        status, res, _ = self.login("admin", "secret123")
        self.assertEqual(status, HTTPStatus.TOO_MANY_REQUESTS)
        self.assertEqual(res["error"]["code"], "TOO_MANY_ATTEMPTS")

    def test_reset_admin_helper_creates_or_resets_admin(self) -> None:
        svc = InventoryService(self.db_path)
        accounts.ensure_schema(svc)
        name, password = accounts.reset_admin(svc, "admin", "resetpass1")
        self.assertEqual(name, "admin")
        # 通过 HTTP 用重置后的密码登录
        status, res, _ = self.login("admin", "resetpass1")
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["user"]["role"], "admin")
        # 不指定密码时随机生成
        name, password = accounts.reset_admin(svc, "admin")
        self.assertEqual(name, "admin")
        self.assertGreaterEqual(len(password), 8)
        self.assertEqual(self.login("admin", "resetpass1")[0], HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self.login("admin", password)[0], 200)


if __name__ == "__main__":
    unittest.main()
