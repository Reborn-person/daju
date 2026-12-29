"""大橘进销存本机宿主服务。

同时提供原生网页工作台、HTTP 业务 API 和可选的 OpenAI 兼容聊天入口。
服务默认只绑定 127.0.0.1，不应直接暴露到公网。
除 /api/auth/status、/api/auth/login、/api/auth/setup 外，所有 /api/* 接口都要求已登录（会话 Cookie）；
账户管理接口 /api/admin/users 还要求管理员角色。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from inventory import accounts
from inventory.service import InventoryService

ROOT = Path(__file__).resolve().parent
WEB_ROOT = (ROOT / "web").resolve()
DEFAULT_DB = ROOT / "data" / "inventory.sqlite3"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 1_048_576
MAX_OCR_BODY_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BODY_BYTES = 6 * 1024 * 1024
SESSION_COOKIE = "daju_session"
# 仅允许通过安卓 App 接口访问的角色（经理/顾客不能使用桌面端全量 API）
MOBILE_ONLY_ROLES = frozenset({"manager", "customer"})
CUSTOMER_MOBILE_PATHS = frozenset({
    "/api/m/bootstrap", "/api/m/products", "/api/m/product", "/api/m/scan",
})
# 登录失败节流（内存）：同一用户名 5 分钟内失败 10 次后暂时锁定，防止脚本猜密码
LOGIN_FAIL_WINDOW_SECONDS = 300
LOGIN_FAIL_LIMIT = 10
_login_fail_lock = threading.Lock()
_login_fails: dict[str, list[float]] = {}


def _login_blocked(key: str) -> bool:
    now = time.time()
    with _login_fail_lock:
        stamps = [t for t in _login_fails.get(key, []) if now - t < LOGIN_FAIL_WINDOW_SECONDS]
        _login_fails[key] = stamps
        return len(stamps) >= LOGIN_FAIL_LIMIT


def _record_login_fail(key: str) -> None:
    with _login_fail_lock:
        _login_fails.setdefault(key, []).append(time.time())


def _clear_login_fail(key: str) -> None:
    with _login_fail_lock:
        _login_fails.pop(key, None)

# 核心旧动作保持不变；新增仓库/单据动作显式列入白名单，绝不开放任意方法名。
CORE_ALLOWED_ACTIONS = frozenset({
    "create_product", "purchase", "sale", "preview_catalog_import", "import_catalog",
    "catalog_health", "list_catalog_categories",
    "save_doc_draft", "get_doc_draft", "list_doc_drafts", "post_doc_draft", "void_doc_draft",
    "get_app_settings", "save_app_settings",
})
WAREHOUSE_ALLOWED_ACTIONS = frozenset({
    "list_warehouses", "create_warehouse", "save_warehouse",
    "list_locations", "save_location", "get_stock", "list_products",
    "get_warehouse_map",
    "save_warehouse_layout",
    "get_location_stock",
    "list_warehouse_movements",
    "purchase",
    "sale",
    "transfer_stock",
    "stocktake",
    "return_goods",
    "get_document",
    "list_documents",
    "list_movements",
})
ALLOWED_ACTIONS = frozenset(CORE_ALLOWED_ACTIONS | WAREHOUSE_ALLOWED_ACTIONS)
ALLOWED_MODULE_PACKAGES = {
    "brands": "inventory.brands.integration",
    "trade": "inventory.trade.integration",
    "printing": "inventory.printing.integration",
    "finance": "inventory.finance.integration",
    "reports": "inventory.reports.integration",
    "oplog": "inventory.oplog.integration",
    "notify": "inventory.notify.integration",
}
MAX_WAREHOUSE_ID_LEN = 128


def read_ai_config() -> dict[str, Any]:
    """从环境变量读取模型配置（兼容原有启动方式与测试替换）。"""
    mode = os.environ.get("DAJU_AI_MODE", "read").strip().lower() or "read"
    if mode not in {"read", "preview", "write"}:
        mode = "read"
    base_url = os.environ.get("DAJU_BASE_URL", "").strip()
    api_key = os.environ.get("DAJU_API_KEY", "").strip()
    model = os.environ.get("DAJU_MODEL", "").strip()
    return {
        "configured": bool(base_url and api_key and model),
        "mode": mode,
        "model": model if model else "",
        "base_url": base_url,
        "api_key": api_key,
        "confirm_writes": True,
    }


def effective_ai_config(app: "InventoryApp") -> dict[str, Any]:
    """Merge environment config with local settings saved via the web UI (UI overrides env)."""
    from ai.settings import load_config_file

    cfg = dict(read_ai_config())
    saved = load_config_file(app.ai_config_path)
    if saved:
        for key in ("base_url", "api_key", "model"):
            val = saved.get(key)
            if isinstance(val, str) and val.strip():
                cfg[key] = val.strip()
        mode = str(saved.get("mode") or "").strip().lower()
        if mode in {"read", "preview", "write"}:
            cfg["mode"] = mode
        if isinstance(saved.get("confirm_writes"), bool):
            cfg["confirm_writes"] = saved["confirm_writes"]
        providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
        active_prof = providers.get(saved.get("active_provider")) if isinstance(providers.get(saved.get("active_provider")), dict) else {}
        cfg["protocol"] = str(active_prof.get("protocol") or saved.get("protocol") or "openai-compatible").strip()
        cfg["active_provider_id"] = str(saved.get("active_provider") or "").strip()
    cfg["configured"] = bool(cfg.get("base_url") and cfg.get("api_key") and cfg.get("model"))
    if cfg.get("mode") not in {"read", "preview", "write"}:
        cfg["mode"] = "read"
    cfg.setdefault("confirm_writes", True)
    cfg.setdefault("protocol", "openai-compatible")
    cfg.setdefault("active_provider_id", "")
    return cfg


def public_chat_config(cfg: dict[str, Any]) -> dict[str, Any]:
    key = str(cfg.get("api_key") or "")
    preview = ("•" * 6 + key[-4:]) if len(key) >= 8 else ("••••••" if key else "")
    return {
        "configured": bool(cfg.get("configured")),
        "mode": cfg.get("mode", "read"),
        "model": cfg.get("model", ""),
        "base_url": cfg.get("base_url", ""),
        "confirm_writes": bool(cfg.get("confirm_writes", True)),
        "has_api_key": bool(key),
        "api_key_preview": preview,
    }


def json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def success(data: Any, **extra: Any) -> dict[str, Any]:
    return {"ok": True, "data": data, **extra}


def failure(code: str, message: str, *, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"ok": False, "error": error}


def ensure_demo_data(service: InventoryService) -> None:
    """第一次启动演示账本时写入一组可核对的橙子示例。"""
    products = service.execute("list_products", {}, source="demo")
    if not products.get("ok") or products.get("data", {}).get("items"):
        return
    product = service.execute(
        "create_product",
        {
            "sku": "ORANGE-001",
            "name": "脐橙",
            "unit": "箱",
            "low_stock": 5,
            "request_id": "demo-orange-product-v1",
        },
        source="demo",
    )
    if not product.get("ok") and product.get("error", {}).get("code") != "SKU_ALREADY_EXISTS":
        return
    service.execute(
        "purchase",
        {
            "sku": "ORANGE-001",
            "unit": "箱",
            "quantity": 20,
            "unit_price_cents": 5000,
            "partner": "演示供应商",
            "note": "演示账本初始化",
            "request_id": "demo-orange-purchase-v1",
        },
        source="demo",
    )
    service.execute(
        "sale",
        {
            "sku": "ORANGE-001",
            "unit": "箱",
            "quantity": 3,
            "unit_price_cents": 6500,
            "partner": "演示客户",
            "note": "演示账本初始化",
            "request_id": "demo-orange-sale-v1",
        },
        source="demo",
    )


def detect_modules(service: Any) -> list[str]:
    """按服务实际注册的动作显示入口，旧宿主不因目录里有模块就显示空页面。"""
    if not callable(getattr(service, "_handlers", None)):
        probe = service.execute("list_warehouses", {}, source="web")
        return ["warehouse"] if probe.get("ok") else []
    handlers = service._handlers()
    entries = {"warehouse": "list_warehouses", "brands": "list_brands",
               "trade": "get_trade_options", "printing": "list_print_templates",
               "docs": "save_doc_draft", "audit": "save_doc_draft",
               "finance": "list_payments", "reports": "report_sales_summary",
               "oplog": "list_audit_logs", "notify": "get_notifications"}
    return [label for label, name in entries.items() if name in handlers]


def module_allowed_actions(service: Any) -> frozenset[str]:
    """显式核心白名单 + 已安装 trade/printing 模块通过 actions(service) 声明的动作名。"""
    import importlib

    names = set(ALLOWED_ACTIONS)
    for label, module_name in ALLOWED_MODULE_PACKAGES.items():
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            missing = exc.name or ""
            if missing and (module_name == missing or module_name.startswith(missing + ".")):
                continue
            raise RuntimeError(f"模块 {module_name} 内部依赖导入失败（{missing}）：{exc}") from exc
        factory = getattr(module, "actions", None)
        if callable(factory):
            handlers = factory(service)
            if isinstance(handlers, dict):
                conflicts = names.intersection(handlers)
                if conflicts:
                    raise RuntimeError(f"{module_name} 注册了重名动作：{sorted(conflicts)}")
                names.update(handlers)
    return frozenset(names)


def build_chat_public_state(app: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    from ai.model_core import public_model_options_for_picker
    from ai.providers import build_providers_state
    from ai.settings import load_config_file

    base = {
        "configured": cfg["configured"], "mode": cfg["mode"], "model": cfg["model"],
        "confirm_writes": bool(cfg.get("confirm_writes", True)),
    }
    if app is None:
        return base
    try:
        saved = load_config_file(app.ai_config_path)
        rows, _, _ = build_providers_state(saved)
        picker = public_model_options_for_picker(saved, rows, cfg)
        resolved = picker.get("resolved", {}).get("chat")
        from ai.model_core import pretty_model_name
        if resolved:
            base["model"] = resolved["model_id"]
            base["model_label"] = pretty_model_name(resolved["model_id"], resolved.get("name") or "")
            base["model_provider_name"] = resolved["provider_name"]
            base["model_provider_id"] = resolved["provider_id"]
            base["offering_count"] = resolved["offering_count"]
            base["configured"] = True
        elif base["model"]:
            base["model_label"] = pretty_model_name(base["model"])
        else:
            base["model_label"] = ""
        base["model_options"] = picker
    except Exception:
        pass
    return base


def _num_or_zero(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _collect_warehouse_ids(args: Any) -> list[str]:
    """从动作参数中收集显式指定的仓库 ID（顶层与 lines 明细）。"""
    out: list[str] = []

    def add(val: Any) -> None:
        if isinstance(val, str) and val.strip() and val.strip() not in out:
            out.append(val.strip())

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 3 or not isinstance(obj, dict):
            return
        for key in ("warehouse_id", "from_warehouse_id", "to_warehouse_id"):
            add(obj.get(key))
        for key in ("lines", "items", "upserts"):
            val = obj.get(key)
            if isinstance(val, list):
                for item in val[:500]:
                    if isinstance(item, dict):
                        walk(item, depth + 1)

    walk(args)
    return out


def _warehouse_scope(user: dict[str, Any] | None) -> list[str]:
    if not isinstance(user, dict) or user.get("role") == "admin":
        return []
    perms = user.get("permissions") if isinstance(user.get("permissions"), dict) else {}
    ids = perms.get("warehouse_ids") if isinstance(perms.get("warehouse_ids"), list) else []
    return [str(x) for x in ids if isinstance(x, str) and x]


def build_state(service: InventoryService, *, demo: bool, app: Any = None, user: dict[str, Any] | None = None) -> dict[str, Any]:
    products = service.execute("list_products", {}, source="web")
    documents = service.execute("list_documents", {}, source="web")
    movements = service.execute("list_movements", {}, source="web")
    for result, label in ((products, "商品"), (documents, "单据"), (movements, "流水")):
        if not result.get("ok"):
            raise RuntimeError(f"读取{label}失败")
    doc_items = documents["data"]["items"]
    mov_items = movements["data"]["items"]
    scope = _warehouse_scope(user)
    if scope:
        allowed = set(scope)
        doc_items = [d for d in doc_items if d.get("warehouse_id") in allowed or any(
            ln.get("warehouse_id") in allowed or ln.get("to_warehouse_id") in allowed for ln in (d.get("lines") or [])
        )]
        mov_items = [m for m in mov_items if m.get("warehouse_id") in allowed]
    cfg = effective_ai_config(app) if app is not None else read_ai_config()
    return {
        "products": products["data"]["items"],
        "documents": doc_items,
        "movements": mov_items,
        "chat": build_chat_public_state(app, cfg),
        "demo": demo,
        "modules": detect_modules(service),
        "module_actions": sorted(module_allowed_actions(service) - ALLOWED_ACTIONS),
        "user": user,
    }


def build_warehouse_state(service: Any, warehouse_id: str | None, allowed_ids: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    """按需读取仓库平面图状态（不进入 /api/state 全量轮询）。"""
    warehouses_res = service.execute("list_warehouses", {}, source="web")
    if not warehouses_res.get('ok'):
        return HTTPStatus.SERVICE_UNAVAILABLE, warehouses_res
    warehouses = warehouses_res['data']['items']
    if allowed_ids:
        allowed = set(allowed_ids)
        warehouses = [w for w in warehouses if (w.get("id") or w.get("warehouse_id")) in allowed]
        if warehouse_id and warehouse_id not in allowed:
            return HTTPStatus.FORBIDDEN, failure("WAREHOUSE_FORBIDDEN", "当前账号没有该仓库的权限。")

    target_id = warehouse_id
    if target_id is None or target_id == "":
        if warehouses:
            first = next((w for w in warehouses if w.get("id") == "WH-DEFAULT"), warehouses[0])
            target_id = str(first.get("id") or first.get("warehouse_id") or "") or None
        else:
            # 尚未建仓时仍返回合法空结构，前端可正常渲染空状态
            return HTTPStatus.OK, success({
                "warehouse": None,
                "warehouses": warehouses,
                "layout_revision": 0,
                "locations": [],
                "summary": {},
            })

    map_res = service.execute("get_warehouse_map", {"warehouse_id": target_id}, source="web")
    if not isinstance(map_res, dict) or "ok" not in map_res:
        return HTTPStatus.INTERNAL_SERVER_ERROR, failure("INVALID_SERVICE_RESPONSE", "仓库地图服务返回格式异常。")
    if not map_res.get("ok"):
        err = map_res.get("error") if isinstance(map_res.get("error"), dict) else {}
        code = str(err.get("code") or "")
        status = HTTPStatus.NOT_FOUND if code in {"WAREHOUSE_NOT_FOUND", "NOT_FOUND"} else (
            HTTPStatus.SERVICE_UNAVAILABLE if code == "UNKNOWN_TOOL" else HTTPStatus.BAD_REQUEST
        )
        return status, map_res

    data = dict(map_res.get("data") or {}) if isinstance(map_res.get("data"), dict) else {}
    data.setdefault("warehouses", warehouses)
    return HTTPStatus.OK, success(data)


class InventoryRequestHandler(BaseHTTPRequestHandler):
    server_version = "DajuInventory/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> "InventoryApp":
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        # 保持 stdout 干净，便于把 MCP stdio 与 HTTP 服务分开调试。
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, status: int, payload: Any, *, content_type: str = "application/json; charset=utf-8",
              extra_headers: list[tuple[str, str]] | None = None) -> None:
        body = payload if isinstance(payload, bytes) else json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or []):
            self.send_header(name, value)
        # 没读完请求体的 POST（如 401 拒绝、404 未知接口）不能复用连接，否则残留的 JSON 会被当成下一条请求
        if getattr(self, "command", "") in ("POST", "PUT", "PATCH") and not getattr(self, "_body_consumed", False):
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    # ---------------- 会话与鉴权 ----------------
    def _session_token(self) -> str | None:
        # 安卓 App 使用 Authorization: Bearer <token>；浏览器仍用 HttpOnly Cookie
        auth = self.headers.get("Authorization") or ""
        if auth[:7].lower() == "bearer ":
            token = auth[7:].strip()
            if token:
                return token
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _is_https_request(self) -> bool:
        env = (os.environ.get("DAJU_PUBLIC_HTTPS") or "").strip().lower()
        if env in {"1", "true", "yes", "on"}:
            return True
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _api_path_allowed_for_role(self, user: dict[str, Any], path: str) -> bool:
        role = user.get("role")
        if role in ("admin", "member"):
            return True
        if path.startswith("/api/auth/"):
            return True
        if role == "manager":
            perms = user.get("permissions") if isinstance(user.get("permissions"), dict) else {}
            if perms.get("desktop_access"):
                if path.startswith("/api/m/"):
                    return True
                return path in ("/api/state", "/api/action", "/api/warehouse/state", "/api/product-image")
            return path.startswith("/api/m/")
        if role == "customer":
            return path.startswith("/api/m/") and path in CUSTOMER_MOBILE_PATHS
        return False

    def _action_permission_error(self, user: dict[str, Any], name: str, args: dict[str, Any]) -> str | None:
        """按账号角色、模块权限和仓库范围校验 /api/action；返回错误信息或 None 表示允许。"""
        role = user.get("role")
        if role == "admin":
            return None
        if name in accounts.ADMIN_ONLY_ACTIONS:
            return "仅管理员可以查看该数据。"
        perms = user.get("permissions") if isinstance(user.get("permissions"), dict) else {}
        if role == "manager":
            if not perms.get("desktop_access"):
                return "当前经理账号未开通电脑端权限，请使用安卓 App。"
            if not accounts.manager_desktop_action_allowed(name):
                return "经理账号在电脑端只能查看数据和保存待审核单据，不能直接过账或修改基础资料。"
        mod = accounts.action_module(name)
        mods = perms.get("modules") if isinstance(perms.get("modules"), dict) else {}
        if mods.get(mod, True) is False:
            return f"当前账号没有「{accounts.MODULES.get(mod, mod)}」模块权限。"
        allowed_wh = [str(x) for x in (perms.get("warehouse_ids") or []) if isinstance(x, str) and x]
        if allowed_wh and role != "admin":
            allowed = set(allowed_wh)
            requested = _collect_warehouse_ids(args)
            bad = [w for w in requested if w not in allowed]
            if bad:
                return f"当前账号没有仓库 {', '.join(sorted(set(bad)))} 的权限。"
            if name in ("purchase", "sale", "transfer_stock", "stocktake") and not requested and "WH-DEFAULT" not in allowed:
                return "未指定仓库且默认仓库不在您的仓库权限范围，请选择有权限的仓库。"
        return None

    def _current_user(self) -> dict[str, Any] | None:
        token = self._session_token()
        if not token:
            return None
        try:
            return accounts.resolve_session(self.app.service, token)
        except Exception:
            return None

    def _require_user(self) -> dict[str, Any] | None:
        user = self._current_user()
        if not user:
            self._send_json_result(failure("UNAUTHENTICATED", "请先登录。"), success_status=HTTPStatus.UNAUTHORIZED)
            return None
        return user

    def _require_admin(self) -> dict[str, Any] | None:
        user = self._require_user()
        if user is None:
            return None
        if user.get("role") != "admin":
            self._send_json_result(failure("FORBIDDEN", "需要管理员权限。"), success_status=HTTPStatus.FORBIDDEN)
            return None
        return user

    def _session_cookie_header(self, token: str, *, clear: bool = False) -> tuple[str, str]:
        secure = "; Secure" if self._is_https_request() else ""
        if clear:
            return ("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}")
        return ("Set-Cookie", f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={accounts.SESSION_TTL_SECONDS}{secure}")

    def _account_failure(self, err: "accounts.AccountError") -> dict[str, Any]:
        status = HTTPStatus.BAD_REQUEST
        if err.code == "SETUP_ALREADY_DONE":
            status = HTTPStatus.CONFLICT
        self._send_json_result(failure(err.code, err.message, details=err.details), success_status=status)
        return {"status": status}

    def _audit_event(self, category: str, action: str, summary: str, actor: dict[str, Any] | None = None,
                     detail: Any = None, source: str = "web") -> None:
        try:
            from inventory.oplog import service as oplog_service
            oplog_service.record(
                self.app.service, category=category, action=action, summary=summary,
                actor=actor, detail=detail, source=source,
            )
        except Exception:
            pass

    def _handle_auth_status(self) -> None:
        try:
            setup_required = accounts.setup_required(self.app.service)
            user = None if setup_required else self._current_user()
            demo = bool(getattr(self.app, "demo", False))
            db_path = getattr(self.app, "db_path", None)
            catalog_review = db_path is not None and Path(db_path).name == "catalog-review.sqlite3"
            self._send_json_result(success({"setup_required": setup_required, "authenticated": bool(user), "user": user, "demo": demo, "catalog_review": catalog_review}))
        except Exception:
            self._send_json_result(failure("AUTH_STATUS_ERROR", "读取账号状态失败。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_auth_setup(self) -> None:
        body = self._read_json()
        if body is None:
            return
        try:
            user = accounts.create_first_admin(self.app.service, body.get("username"), body.get("display_name"), body.get("password"))
            token = accounts.create_session(self.app.service, user["id"])
        except accounts.AccountError as err:
            self._account_failure(err)
            return
        self._audit_event("auth", "首次设置", f"创建首个管理员账号「{user['username']}」", actor=user,
                          detail={"username": user["username"], "ip": self._client_ip()})
        self._send(HTTPStatus.OK, success({"user": user, "token": token}), extra_headers=[self._session_cookie_header(token)])

    def _handle_auth_login(self) -> None:
        body = self._read_json()
        if body is None:
            return
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") if body.get("password") is not None else "")
        key = username.lower() or "-"
        if _login_blocked(key):
            self._audit_event("auth", "登录失败", f"登录失败（尝试次数过多被临时限制）：{username or '空用户名'}",
                              actor={"id": "", "name": username or "未知", "role": "未登录"},
                              detail={"username": username, "reason": "TOO_MANY_ATTEMPTS", "ip": self._client_ip()})
            self._send_json_result(failure("TOO_MANY_ATTEMPTS", "登录尝试次数过多，请 5 分钟后再试。"), success_status=HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            user = accounts.authenticate(self.app.service, username, password)
        except accounts.AccountError as err:
            _clear_login_fail(key)
            self._audit_event("auth", "登录失败", f"登录失败：{username or '空用户名'}（{err.message}）",
                              actor={"id": "", "name": username or "未知", "role": "未登录"},
                              detail={"username": username, "reason": err.code, "ip": self._client_ip()})
            self._send_json_result(failure(err.code, err.message), success_status=HTTPStatus.FORBIDDEN)
            return
        if not user:
            _record_login_fail(key)
            self._audit_event("auth", "登录失败", f"登录失败：{username or '空用户名'}（用户名或密码错误）",
                              actor={"id": "", "name": username or "未知", "role": "未登录"},
                              detail={"username": username, "reason": "INVALID_CREDENTIALS", "ip": self._client_ip()})
            self._send_json_result(failure("INVALID_CREDENTIALS", "用户名或密码不正确。"), success_status=HTTPStatus.UNAUTHORIZED)
            return
        _clear_login_fail(key)
        token = accounts.create_session(self.app.service, user["id"])
        self._audit_event("auth", "登录成功", f"{user['display_name']}（{user['username']}）登录成功", actor=user,
                          detail={"username": user["username"], "role": user.get("role"), "ip": self._client_ip()})
        # token 供安卓 App 以 Authorization: Bearer 使用；网页端继续依赖 HttpOnly Cookie
        self._send(HTTPStatus.OK, success({"user": user, "token": token}), extra_headers=[self._session_cookie_header(token)])

    def _handle_auth_logout(self) -> None:
        if self.headers.get("Content-Length") and self._read_json() is None:
            return
        token = self._session_token()
        cur = self._current_user() if token else None
        try:
            accounts.destroy_session(self.app.service, token)
        except Exception:
            pass
        if cur:
            self._audit_event("auth", "退出登录", f"{cur.get('display_name') or cur.get('username')} 退出登录", actor=cur,
                              detail={"ip": self._client_ip()})
        self._send(HTTPStatus.OK, success({"logged_out": True}), extra_headers=[self._session_cookie_header("", clear=True)])

    def _handle_change_password(self, user: dict[str, Any]) -> None:
        body = self._read_json()
        if body is None:
            return
        try:
            accounts.change_password(self.app.service, user["id"], body.get("current_password"), body.get("new_password"), keep_token=self._session_token())
        except accounts.AccountError as err:
            self._account_failure(err)
            return
        self._audit_event("account", "修改密码", f"{user.get('display_name') or user.get('username')} 修改了登录密码", actor=user,
                          detail={"username": user.get("username"), "ip": self._client_ip()})
        self._send_json_result(success({"changed": True}))

    def _handle_admin_users_list(self, admin: dict[str, Any]) -> None:
        try:
            items = accounts.list_users(self.app.service)
        except Exception:
            self._send_json_result(failure("USERS_READ_ERROR", "读取账号列表失败。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        self._send_json_result(success({"items": items, "roles": accounts.ROLES}))

    def _handle_admin_users_post(self, admin: dict[str, Any]) -> None:
        body = self._read_json()
        if body is None:
            return
        action = str(body.get("action") or "")
        try:
            if action == "create":
                user = accounts.create_user(self.app.service, body.get("username"), body.get("display_name"), body.get("password"), body.get("role") or "member", body.get("permissions"))
                self._audit_event("account", "新建账号", f"新建账号「{user['display_name']}（{user['username']}）」角色：{user.get('role_label') or user.get('role')}",
                                  actor=admin, detail={"target_user_id": user["id"], "role": user.get("role"), "permissions": user.get("permissions"), "ip": self._client_ip()})
                self._send_json_result(success({"user": user}))
            elif action == "update":
                user = accounts.update_user(self.app.service, str(body.get("id") or ""), body.get("display_name"), body.get("role"), body.get("permissions"))
                self._audit_event("account", "修改账号", f"修改账号「{user['display_name']}（{user['username']}）」角色：{user.get('role_label') or user.get('role')}",
                                  actor=admin, detail={"target_user_id": user["id"], "role": user.get("role"), "permissions": user.get("permissions"), "ip": self._client_ip()})
                self._send_json_result(success({"user": user}))
            elif action == "set_password":
                target_id = str(body.get("id") or "")
                accounts.set_user_password(self.app.service, target_id, body.get("password"))
                self._audit_event("account", "重置密码", f"重置账号 {target_id} 的登录密码", actor=admin,
                                  detail={"target_user_id": target_id, "ip": self._client_ip()})
                self._send_json_result(success({"changed": True}))
            elif action == "set_active":
                user = accounts.set_user_active(self.app.service, str(body.get("id") or ""), bool(body.get("active")), actor_id=admin.get("id"))
                self._audit_event("account", "停用账号" if not body.get("active") else "启用账号",
                                  f"{'停用' if not body.get('active') else '启用'}账号「{user['display_name']}（{user['username']}）」",
                                  actor=admin, detail={"target_user_id": user["id"], "active": bool(user.get("active")), "ip": self._client_ip()})
                self._send_json_result(success({"user": user}))
            elif action == "delete":
                target_id = str(body.get("id") or "")
                accounts.delete_user(self.app.service, target_id, actor_id=admin.get("id"))
                self._audit_event("account", "删除账号", f"删除账号 {target_id}", actor=admin,
                                  detail={"target_user_id": target_id, "ip": self._client_ip()})
                self._send_json_result(success({"deleted": True}))
            else:
                self._send_json_result(failure("INVALID_REQUEST", "未知的账号操作。"))
        except accounts.AccountError as err:
            self._account_failure(err)

    def _send_json_result(self, payload: dict[str, Any], *, success_status: int = HTTPStatus.OK) -> None:
        # 显式传入的状态码适用于成功与失败结果，默认业务错误仍返回 400。
        status = success_status if payload.get("ok") else (success_status if success_status != HTTPStatus.OK else HTTPStatus.BAD_REQUEST)
        self._send(status, payload)

    def _read_json(self, max_bytes: int | None = None) -> dict[str, Any] | None:
        limit = int(max_bytes or MAX_BODY_BYTES)
        if self.headers.get_content_type() != "application/json":
            self.close_connection = True
            self._send(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, failure("INVALID_CONTENT_TYPE", "请使用 application/json 提交请求。"))
            return None
        raw_length = self.headers.get("Content-Length", "")
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self._send_json_result(failure("INVALID_REQUEST", "请求必须包含有效的 Content-Length。"), success_status=HTTPStatus.LENGTH_REQUIRED)
            return None
        if length < 0 or length > limit:
            mb = max(1, limit // (1024 * 1024))
            self._send_json_result(failure("REQUEST_TOO_LARGE", f"请求体过大，单次最多接受 {mb} MiB。"), success_status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return None
        try:
            decoded = self.rfile.read(length).decode("utf-8")
            self._body_consumed = True
            value = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json_result(failure("INVALID_JSON", "请求体必须是 UTF-8 编码的合法 JSON。"), success_status=HTTPStatus.BAD_REQUEST)
            return None
        if not isinstance(value, dict):
            self._send_json_result(failure("INVALID_REQUEST", "请求体必须是 JSON 对象。"), success_status=HTTPStatus.BAD_REQUEST)
            return None
        return value

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/api/auth/status":
            self._handle_auth_status()
            return
        if path == "/api/server-info":
            self._send_json_result({"ok": True, "started_at": getattr(self.app, "started_at", 0)})
            return
        if path.startswith("/d/"):
            self._handle_public_doc(path)
            return
        if path.startswith("/api/"):
            user = self._require_user()
            if user is None:
                return
            if not self._api_path_allowed_for_role(user, path):
                self._send_json_result(failure("FORBIDDEN", "当前账号角色无权访问该功能。"), success_status=HTTPStatus.FORBIDDEN)
                return
            if path.startswith("/api/m/"):
                qs = parse_qs(parsed.query, keep_blank_values=True)
                self._handle_mobile_get(path, qs, user)
                return
            if path == "/api/product-image":
                self._handle_product_image_get(parsed.query)
                return
        if path == "/api/admin/users":
            admin = self._require_admin()
            if admin is None:
                return
            self._handle_admin_users_list(admin)
            return
        if path == "/api/state":
            try:
                state = build_state(self.app.service, demo=self.app.demo, app=self.app, user=self._current_user())
                if self.app.db_path.name == 'catalog-review.sqlite3':
                    state['catalog_review'] = True
                self._send_json_result(success(state))
            except Exception:
                self._send_json_result(failure("STATE_ERROR", "读取本地账本失败，请检查数据库路径和权限。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path == "/api/ai/config":
            self._send_json_result(success(self._public_ai_payload()))
            return
        if path == "/api/ai/history":
            self._send_json_result(success({"items": self.app.load_chat_history()}))
            return
        if path == "/api/warehouse/state":
            qs = parse_qs(parsed.query, keep_blank_values=True)
            raw_ids = qs.get("warehouse_id")
            if raw_ids is not None and (len(raw_ids) != 1 or len(raw_ids[0]) > MAX_WAREHOUSE_ID_LEN or any(ord(c) < 32 for c in raw_ids[0])):
                self._send_json_result(failure("INVALID_REQUEST", "warehouse_id 必须是长度不超过 128 的单个字符串参数。"))
                return
            wid = raw_ids[0].strip() if raw_ids else None
            if raw_ids and not wid:
                self._send_json_result(failure("INVALID_REQUEST", "warehouse_id 不能为空或纯空白。"))
                return
            try:
                status, payload = build_warehouse_state(self.app.service, wid, _warehouse_scope(user) or None)
                self._send(status, payload)
            except Exception:
                self._send_json_result(failure("WAREHOUSE_STATE_ERROR", "读取仓库平面图失败，请确认仓库模块已接入。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        self._serve_static(path)

    def _handle_mobile_get(self, path: str, query: dict[str, Any], user: dict[str, Any]) -> None:
        from inventory import mobile
        from inventory.oplog import context as oplog_context
        token = oplog_context.set_actor(user, self._client_ip())
        try:
            status, payload = mobile.handle_get(self.app.service, user, path, query)
        finally:
            oplog_context.reset_actor(token)
        self._send(status, payload)

    def _handle_mobile_post(self, path: str, user: dict[str, Any]) -> None:
        from inventory import mobile
        body = self._read_json()
        if body is None:
            return
        from inventory.oplog import context as oplog_context
        token = oplog_context.set_actor(user, self._client_ip())
        try:
            status, payload = mobile.handle_post(self.app.service, user, path, body)
        finally:
            oplog_context.reset_actor(token)
        self._send(status, payload)

    def _handle_public_doc(self, path: str) -> None:
        token = path[3:].split("/")[0].split("?")[0]
        try:
            from inventory.printing import share
            info = share.lookup_shared(self.app.service, token)
        except Exception:
            info = None
        if not info:
            body = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>单据不存在或链接已失效</title></head><body style="font-family:-apple-system,'Microsoft YaHei',sans-serif;background:#f5f4f0;padding:40px 20px;text-align:center;color:#444"><h3>单据不存在或二维码链接已失效</h3><p>请核对单据编号，或在电脑上重新打印带二维码的单据。</p></body></html>"""
            self._send(HTTPStatus.NOT_FOUND, body.encode("utf-8"), content_type="text/html; charset=utf-8")
            return
        html_text = share.render_public_doc_html(info)
        self._send(HTTPStatus.OK, html_text.encode("utf-8"), content_type="text/html; charset=utf-8")

    def _serve_static(self, path: str) -> None:
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        candidate = (WEB_ROOT / relative).resolve()
        try:
            candidate.relative_to(WEB_ROOT)
        except ValueError:
            self._send_json_result(failure("NOT_FOUND", "页面不存在。"), success_status=HTTPStatus.NOT_FOUND)
            return
        if not candidate.is_file():
            self._send_json_result(failure("NOT_FOUND", "页面不存在。"), success_status=HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or candidate.suffix in {".js", ".svg"}:
            content_type += "; charset=utf-8"
        try:
            self._send(HTTPStatus.OK, candidate.read_bytes(), content_type=content_type)
        except OSError:
            self._send_json_result(failure("READ_ERROR", "页面文件读取失败。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/auth/setup":
            self._handle_auth_setup()
            return
        if path == "/api/auth/login":
            self._handle_auth_login()
            return
        if path == "/api/auth/logout":
            self._handle_auth_logout()
            return
        if path.startswith("/api/"):
            user = self._require_user()
            if user is None:
                return
            if not self._api_path_allowed_for_role(user, path):
                self._send_json_result(failure("FORBIDDEN", "当前账号角色无权访问该功能。"), success_status=HTTPStatus.FORBIDDEN)
                return
            if path.startswith("/api/m/"):
                self._handle_mobile_post(path, user)
                return
        else:
            self._send_json_result(failure("NOT_FOUND", "接口不存在。"), success_status=HTTPStatus.NOT_FOUND)
            return
        if path == "/api/auth/change-password":
            self._handle_change_password(user)
        elif path == "/api/admin/users":
            admin = self._require_admin()
            if admin is not None:
                self._handle_admin_users_post(admin)
        elif path == "/api/action":
            self._handle_action()
        elif path == "/api/chat":
            self._handle_chat()
        elif path == "/api/ai/config":
            self._handle_ai_save_config()
        elif path == "/api/ai/models":
            self._handle_ai_models()
        elif path == "/api/ai/test":
            self._handle_ai_test()
        elif path == "/api/ai/recognize":
            self._handle_ai_recognize()
        elif path == "/api/ai/ocr_order":
            self._handle_ai_ocr_order()
        elif path == "/api/ai/analyze":
            self._handle_ai_analyze()
        elif path == "/api/product-image":
            self._handle_product_image_update(user)
        elif path == "/api/ai/history/clear":
            if self.headers.get("Content-Length") and self._read_json() is None:
                return
            self.app.save_chat_history([])
            self.app.pending_chats.clear()
            self._send_json_result(success({"cleared": True}))
        else:
            self._send_json_result(failure("NOT_FOUND", "接口不存在。"), success_status=HTTPStatus.NOT_FOUND)

    def _product_image_dir(self) -> Path:
        return Path(self.app.db_path).parent / "product_images" / Path(self.app.db_path).stem

    def _handle_product_image_get(self, query_raw: str) -> None:
        qs = parse_qs(query_raw or "", keep_blank_values=True)
        sku = (qs.get("sku") or [""])[0].strip()
        if not sku or len(sku) > 64 or any(ord(c) < 32 for c in sku):
            self._send_json_result(failure("INVALID_ARGUMENT", "sku 参数不正确。"), success_status=HTTPStatus.BAD_REQUEST)
            return
        try:
            with self.app.service.store.read() as conn:
                row = conn.execute("SELECT image_file FROM products WHERE sku = ?", (sku,)).fetchone()
        except Exception:
            row = None
        if row is None or not row["image_file"]:
            self._send_json_result(failure("IMAGE_NOT_FOUND", "该商品暂无图片。"), success_status=HTTPStatus.NOT_FOUND)
            return
        image_dir = self._product_image_dir().resolve()
        filename = Path(str(row["image_file"])).name
        path = (image_dir / filename).resolve()
        try:
            path.relative_to(image_dir)
        except ValueError:
            self._send_json_result(failure("IMAGE_NOT_FOUND", "该商品暂无图片。"), success_status=HTTPStatus.NOT_FOUND)
            return
        if not path.is_file():
            self._send_json_result(failure("IMAGE_NOT_FOUND", "该商品暂无图片。"), success_status=HTTPStatus.NOT_FOUND)
            return
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        try:
            self._send(HTTPStatus.OK, path.read_bytes(), content_type=mime)
        except OSError:
            self._send_json_result(failure("IMAGE_READ_ERROR", "图片读取失败。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_product_image_update(self, user: dict[str, Any]) -> None:
        body = self._read_json(MAX_IMAGE_BODY_BYTES)
        if body is None:
            return
        allowed = {"sku", "image_base64", "mime_type", "remove"}
        if any(k not in allowed for k in body):
            self._send_json_result(failure("INVALID_ARGUMENT", "包含不支持的参数。"))
            return
        sku = body.get("sku")
        if not isinstance(sku, str) or not sku.strip() or len(sku.strip()) > 64 or any(ord(c) < 32 for c in sku):
            self._send_json_result(failure("INVALID_ARGUMENT", "sku 不正确。"))
            return
        sku = sku.strip()
        perm_err = self._action_permission_error(user, "save_catalog_product", {})
        if perm_err:
            self._send_json_result(failure("FORBIDDEN", perm_err), success_status=HTTPStatus.FORBIDDEN)
            return
        try:
            with self.app.service.store.read() as conn:
                row = conn.execute("SELECT sku, name, image_file FROM products WHERE sku = ?", (sku,)).fetchone()
        except Exception:
            row = None
        if row is None:
            self._send_json_result(failure("PRODUCT_NOT_FOUND", f"未找到商品：{sku}", details={"sku": sku}), success_status=HTTPStatus.NOT_FOUND)
            return
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        image_dir = self._product_image_dir()
        prefix = hashlib.sha256(sku.encode("utf-8")).hexdigest()[:24] + "."
        if body.get("remove") is True:
            try:
                if image_dir.is_dir():
                    for f in image_dir.iterdir():
                        if f.name.startswith(prefix) and f.is_file():
                            try:
                                f.unlink()
                            except OSError:
                                pass
            except OSError:
                pass
            with self.app.service.store.write() as conn:
                conn.execute("UPDATE products SET image_file = NULL, image_updated_at = NULL, updated_at = ? WHERE sku = ?", (now, sku))
            self._audit_event("catalog", "移除商品图片", f"移除商品图片「{row['name']}」({sku})", actor=user, detail={"sku": sku})
            self._send_json_result(success({"sku": sku, "has_image": False}))
            return
        image = body.get("image_base64")
        if not isinstance(image, str) or not image.strip():
            self._send_json_result(failure("INVALID_ARGUMENT", "请选择一张图片。"))
            return
        image = image.strip()
        mime = str(body.get("mime_type") or "image/jpeg").strip().lower()
        if image.startswith("data:"):
            head, _, rest = image.partition(",")
            image = rest
            if ";" in head and head.startswith("data:"):
                mime = head[5:].split(";", 1)[0] or mime
        ext_map = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
        if mime not in ext_map:
            self._send_json_result(failure("INVALID_ARGUMENT", "仅支持 JPG、PNG、WebP、GIF 图片。"))
            return
        if len(image) > 6 * 1024 * 1024:
            self._send_json_result(failure("REQUEST_TOO_LARGE", "图片过大，请选择小于 4 MB 的图片。"), success_status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        try:
            raw = base64.b64decode(image, validate=True)
        except Exception:
            self._send_json_result(failure("INVALID_IMAGE", "图片数据格式不正确。"))
            return
        if not raw or len(raw) > 4 * 1024 * 1024:
            self._send_json_result(failure("REQUEST_TOO_LARGE", "图片过大，请选择小于 4 MB 的图片。"), success_status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        filename = prefix + ext_map[mime]
        try:
            image_dir.mkdir(parents=True, exist_ok=True)
            tmp = image_dir / (filename + ".tmp")
            tmp.write_bytes(raw)
            tmp.replace(image_dir / filename)
            for f in image_dir.iterdir():
                if f.name.startswith(prefix) and f.name != filename and f.is_file():
                    try:
                        f.unlink()
                    except OSError:
                        pass
        except OSError:
            self._send_json_result(failure("IMAGE_SAVE_ERROR", "图片保存失败，请检查数据目录权限。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        with self.app.service.store.write() as conn:
            conn.execute("UPDATE products SET image_file = ?, image_updated_at = ?, updated_at = ? WHERE sku = ?",
                         (filename, now, now, sku))
        self._audit_event("catalog", "上传商品图片", f"上传商品图片「{row['name']}」({sku})", actor=user,
                          detail={"sku": sku, "mime_type": mime, "bytes": len(raw)})
        self._send_json_result(success({"sku": sku, "has_image": True, "image_file": filename, "image_updated_at": now}))

    def _handle_ai_ocr_order(self) -> None:
        body = self._read_json(MAX_OCR_BODY_BYTES)
        if body is None:
            return
        allowed = {"image_base64", "mime_type", "filename", "hint"}
        if any(k not in allowed for k in body):
            self._send_json_result(failure("INVALID_ARGUMENT", "包含不支持的识别参数。"))
            return
        image = body.get("image_base64")
        if not isinstance(image, str) or not image.strip():
            self._send_json_result(failure("INVALID_ARGUMENT", "请先选择一张单据图片。"))
            return
        image = image.strip()
        mime = str(body.get("mime_type") or "image/jpeg").strip().lower()
        if image.startswith("data:"):
            head, _, rest = image.partition(",")
            image = rest
            if ";" in head and head.startswith("data:"):
                mime = head[5:].split(";", 1)[0] or mime
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            self._send_json_result(failure("INVALID_ARGUMENT", "仅支持 JPG、PNG、WebP、GIF 图片。"))
            return
        if len(image) > 8 * 1024 * 1024:
            self._send_json_result(failure("REQUEST_TOO_LARGE", "图片过大，请压缩后再试（建议不超过 4 MB）。"), success_status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        hint = body.get("hint") if isinstance(body.get("hint"), str) else None
        try:
            from ai.vision import AIAssistError, recognize_order
            cfg = effective_ai_config(self.app)
            products_res = self.app.service.execute("list_products", {}, source="web")
            products = (products_res.get("data") or {}).get("items") if products_res.get("ok") else []
            data = recognize_order(cfg, products or [], image, mime, hint)
            self._send_json_result(success(data))
        except AIAssistError as exc:
            self._send_json_result(failure(exc.code, exc.message, details=exc.details))
        except Exception:
            self._send_json_result(failure("OCR_ERROR", "图片识别失败，请稍后重试或手动开单。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _build_analysis_metrics(self, date_from: str, date_to: str) -> dict[str, Any]:
        svc = self.app.service

        def run(name: str, args: dict[str, Any]) -> dict[str, Any]:
            res = svc.execute(name, args, source="web")
            return res.get("data") if isinstance(res, dict) and res.get("ok") else {}

        rng = {"date_from": date_from, "date_to": date_to}
        sales_day = run("report_sales_summary", dict(rng, group_by="day"))
        sales_partner = run("report_sales_summary", dict(rng, group_by="partner"))
        sales_product = run("report_sales_summary", dict(rng, group_by="product"))
        purchase_day = run("report_purchase_summary", dict(rng, group_by="day"))
        purchase_product = run("report_purchase_summary", dict(rng, group_by="product"))
        profit = run("report_profit", dict(rng, group_by="product"))
        inventory = run("report_inventory", {})
        stock = run("report_stock_summary", rng)
        notif = run("get_notifications", {})

        def top(items: Any, key: str, n: int, reverse: bool = True) -> list[dict[str, Any]]:
            if not isinstance(items, list):
                return []
            ordered = sorted(items, key=lambda x: _num_or_zero(x.get(key)), reverse=reverse)
            return ordered[:n]

        def slim(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
            return {k: row.get(k) for k in keys if k in row}

        profit_items = profit.get("items") if isinstance(profit.get("items"), list) else []
        loss_items = [r for r in profit_items if _num_or_zero(r.get("profit_cents")) < 0]
        notif_counts = notif.get("counts") if isinstance(notif.get("counts"), dict) else {}
        metrics = {
            "period": {"date_from": date_from, "date_to": date_to},
            "sales": {
                "totals": sales_day.get("totals") or {},
                "top_partners": [slim(r, ("partner_name", "label", "sale_cents", "return_cents", "net_cents", "doc_count")) for r in top(sales_partner.get("items"), "net_cents", 8)],
                "top_products": [slim(r, ("sku", "name", "unit", "net_qty", "sale_cents", "return_cents", "net_cents")) for r in top(sales_product.get("items"), "net_cents", 10)],
                "daily": [slim(r, ("date", "sale_cents", "return_cents", "net_cents")) for r in (sales_day.get("items") or [])[-50:]],
            },
            "purchase": {
                "totals": purchase_day.get("totals") or {},
                "top_products": [slim(r, ("sku", "name", "unit", "net_qty", "sale_cents", "return_cents", "net_cents")) for r in top(purchase_product.get("items"), "net_cents", 8)],
            },
            "profit": {
                "totals": profit.get("totals") or {},
                "top_products": [slim(r, ("sku", "name", "unit", "revenue_cents", "cost_cents", "profit_cents", "margin_bps", "net_qty")) for r in top(profit_items, "profit_cents", 8)],
                "loss_products": [slim(r, ("sku", "name", "unit", "revenue_cents", "profit_cents", "margin_bps")) for r in top(loss_items, "profit_cents", 5, reverse=False)],
            },
            "inventory": {
                "totals": inventory.get("totals") or {},
                "top_value_items": [slim(r, ("sku", "name", "unit", "stock", "avg_cost_cents", "cost_value_cents")) for r in top(inventory.get("items"), "cost_value_cents", 8)],
            },
            "stock_flow": {"totals": stock.get("totals") or {}},
            "alerts": {
                "counts": {k: notif_counts.get(k, 0) for k in ("pending_drafts", "low_stock", "credit_limit", "overdue")},
                "low_stock_items": [i.get("title") for i in ((notif.get("low_stock") or {}).get("items") or [])[:5]],
                "receivable_items": [i.get("title") for i in ((notif.get("receivables") or {}).get("items") or [])[:5]],
            },
        }
        return metrics

    def _handle_ai_analyze(self) -> None:
        body = self._read_json()
        if body is None:
            return
        allowed = {"date_from", "date_to"}
        if any(k not in allowed for k in body):
            self._send_json_result(failure("INVALID_ARGUMENT", "包含不支持的参数。"))
            return
        from datetime import datetime as _dt, date as _date, timedelta as _td
        today = _dt.now().astimezone().date()
        def parse_day(val: Any, field: str) -> str:
            if val is None or val == "":
                return ""
            if not isinstance(val, str):
                raise ValueError(field)
            _dt.strptime(val.strip(), "%Y-%m-%d")
            return val.strip()
        try:
            date_from = parse_day(body.get("date_from"), "date_from") or today.replace(day=1).isoformat()
            date_to = parse_day(body.get("date_to"), "date_to") or today.isoformat()
        except ValueError:
            self._send_json_result(failure("INVALID_ARGUMENT", "日期必须是 YYYY-MM-DD 格式。"))
            return
        if date_from > date_to:
            self._send_json_result(failure("INVALID_ARGUMENT", "开始日期不能晚于结束日期。"))
            return
        try:
            from ai.vision import AIAssistError, generate_analysis
            cfg = effective_ai_config(self.app)
            metrics = self._build_analysis_metrics(date_from, date_to)
            report = generate_analysis(cfg, metrics, f"{date_from} 至 {date_to}")
            model = str(cfg.get("model") or "")
            self._send_json_result(success({
                "report": report, "date_from": date_from, "date_to": date_to, "model": model,
                "generated_at": _dt.now().astimezone().isoformat(timespec="seconds"),
                "totals": {
                    "sales_net_cents": (metrics["sales"].get("totals") or {}).get("net_cents", 0),
                    "profit_cents": (metrics["profit"].get("totals") or {}).get("profit_cents", 0),
                    "inventory_value_cents": (metrics["inventory"].get("totals") or {}).get("total_cost_value_cents", 0),
                },
            }))
        except AIAssistError as exc:
            self._send_json_result(failure(exc.code, exc.message, details=exc.details))
        except Exception:
            self._send_json_result(failure("ANALYSIS_ERROR", "生成经营分析失败，请稍后重试。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _public_ai_payload(self) -> dict[str, Any]:
        from ai.providers import PROVIDER_CATALOG, build_providers_state, public_protocols
        from ai.settings import load_config_file

        saved = load_config_file(self.app.ai_config_path)
        rows, active, selected = build_providers_state(saved)
        payload = dict(public_chat_config(effective_ai_config(self.app)))
        payload["providers"] = rows
        payload["active_provider"] = active
        payload["selected_provider"] = selected
        payload["catalog"] = [
            {k: (list(v) if isinstance(v, list) else v) for k, v in item.items()}
            for item in PROVIDER_CATALOG
        ]
        payload["protocols"] = public_protocols()
        from ai.model_core import public_key_pool, get_slot_policies, public_model_options_for_picker
        payload["key_pool"] = public_key_pool(saved)
        payload["slot_policies"] = get_slot_policies(saved)
        payload["picker"] = public_model_options_for_picker(saved, rows, effective_ai_config(self.app))
        return payload

    def _handle_ai_provider_ops(self, body: dict[str, Any], saved: dict[str, Any]) -> str | None:
        from ai.providers import apply_provider_ops
        from ai.model_core import apply_slot_policy_op, canonical_key_for_model, add_key_to_pool

        if "key_pool_import" in body:
            kp = body["key_pool_import"]
            if not isinstance(kp, dict):
                return "key_pool_import 格式不正确。"
            key = str(kp.get("api_key") or "").strip()
            if not key:
                return "API Key 不能为空。"
            pid = str(kp.get("provider_id") or "").strip()
            providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
            add_key_to_pool(saved, pid, key)
            prof = providers.get(pid) if pid and isinstance(providers.get(pid), dict) else None
            if prof is not None and not prof.get("api_key"):
                prof["api_key"] = key

        if "provider_remove_pool_key" in body:
            kid = str(body.get("provider_remove_pool_key") or "").strip()
            pool = saved.get("key_pool") if isinstance(saved.get("key_pool"), list) else []
            removed_key = next((str(e.get("key") or "") for e in pool if isinstance(e, dict) and e.get("id") == kid), "")
            saved["key_pool"] = [e for e in pool if not (isinstance(e, dict) and e.get("id") == kid)]
            providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
            for prof in providers.values():
                if isinstance(prof, dict) and removed_key and prof.get("api_key") == removed_key:
                    prof.pop("api_key", None)

        err = apply_provider_ops(body, saved)
        if err:
            return err
        err = apply_slot_policy_op(body, saved)
        if err:
            return err

        providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
        sp_pol = saved.setdefault("slot_policies", {}).setdefault("chat", {})
        if "provider_activate" in body:
            pid = str(saved.get("active_provider") or "")
            mdl = str(providers.get(pid, {}).get("model") or "").strip()
            sp_pol["canonical_model_id"] = canonical_key_for_model(mdl) if mdl else ""
            sp_pol["model"] = mdl
            sp_pol["preferred_offering_ids"] = [f"{pid}::{mdl}"] if mdl else []
        ps = body.get("provider_save")
        if isinstance(ps, dict) and ps.get("activate") is True:
            pid = str(ps.get("id") or "")
            mdl = str(providers.get(pid, {}).get("model") or "").strip()
            sp_pol["canonical_model_id"] = canonical_key_for_model(mdl) if mdl else ""
            sp_pol["model"] = mdl
            sp_pol["preferred_offering_ids"] = [f"{pid}::{mdl}"] if mdl else []

        if "bind_offering" in body:
            bo = body["bind_offering"]
            if not isinstance(bo, dict):
                return "bind_offering 格式不正确。"
            pid = str(bo.get("provider_id") or "").strip()
            mid = str(bo.get("model_id") or "").strip()
            slot = str(bo.get("slot") or "chat").strip()
            if slot not in ("chat", "planning"):
                return "不支持的模型槽位。"
            if pid not in providers or not mid:
                return "通路对应的供应商或模型不存在。"
            oid = f"{pid}::{mid}"
            pol = saved["slot_policies"].setdefault(slot, {})
            pol["canonical_model_id"] = canonical_key_for_model(mid)
            pol["model"] = mid
            pol["follow_chat"] = False
            pref = [oid] + [x for x in (pol.get("preferred_offering_ids") or []) if x != oid]
            pol["preferred_offering_ids"] = pref
            if slot == "chat":
                saved["active_provider"] = pid
                providers[pid]["model"] = mid
                from ai.providers import sync_active_provider
                sync_active_provider(saved)
        return None

    def _handle_ai_save_config(self) -> None:
        from ai.settings import load_config_file, save_config_file

        body = self._read_json()
        if body is None:
            return
        allowed_keys = {
            "base_url", "api_key", "model", "mode", "confirm_writes", "clear_api_key",
            "provider_save", "provider_activate", "provider_delete", "provider_add", "provider_remove_from_list",
            "slot_policy", "key_pool_import", "provider_remove_pool_key", "bind_offering",
        }
        if any(k not in allowed_keys for k in body):
            self._send_json_result(failure("INVALID_ARGUMENT", "包含不支持的配置字段。"))
            return
        saved = load_config_file(self.app.ai_config_path)
        cfg_env = read_ai_config()

        if "base_url" in body:
            val = body["base_url"]
            if val is None:
                val = ""
            if not isinstance(val, str) or len(val.strip()) > 300:
                self._send_json_result(failure("INVALID_ARGUMENT", "接口地址（Base URL）长度或格式不正确。"))
                return
            val = val.strip()
            if val and not (val.startswith("https://") or val.startswith("http://")):
                self._send_json_result(failure("INVALID_ARGUMENT", "接口地址（Base URL）必须以 https:// 或 http:// 开头。"))
                return
            if val:
                saved["base_url"] = val
            else:
                saved.pop("base_url", None)

        if body.get("clear_api_key") is True:
            saved.pop("api_key", None)
        elif "api_key" in body and body["api_key"] is not None:
            key = body["api_key"]
            if not isinstance(key, str) or len(key) > 300 or any(ord(c) < 32 for c in key):
                self._send_json_result(failure("INVALID_ARGUMENT", "API Key 格式不正确。"))
                return
            key = key.strip()
            # Do not overwrite a real key when the UI sends back its masked preview.
            if key and not key.startswith("•"):
                saved["api_key"] = key

        if "model" in body:
            val = body["model"] if body["model"] is not None else ""
            if not isinstance(val, str) or len(val.strip()) > 120:
                self._send_json_result(failure("INVALID_ARGUMENT", "模型名称长度不正确（最多 120 字符）。"))
                return
            val = val.strip()
            if val:
                saved["model"] = val
            else:
                saved.pop("model", None)

        if "mode" in body:
            mode = str(body.get("mode") or "read").strip().lower()
            if mode not in {"read", "preview", "write"}:
                self._send_json_result(failure("INVALID_ARGUMENT", "权限模式只能是 read / preview / write。"))
                return
            saved["mode"] = mode

        if "confirm_writes" in body:
            if not isinstance(body["confirm_writes"], bool):
                self._send_json_result(failure("INVALID_ARGUMENT", "confirm_writes 必须是布尔值。"))
                return
            saved["confirm_writes"] = body["confirm_writes"]

        provider_op_err = self._handle_ai_provider_ops(body, saved)
        if provider_op_err:
            self._send_json_result(failure("INVALID_ARGUMENT", provider_op_err))
            return

        # Legacy flat writes also sync into the active provider entry so both views agree.
        legacy_touched = any(k in body for k in ("base_url", "api_key", "model", "clear_api_key"))
        has_provider_op = any(k in body for k in ("provider_save", "provider_activate", "provider_add", "provider_remove_from_list"))
        if legacy_touched and not has_provider_op:
            from ai.providers import sync_active_provider
            from ai.providers import match_catalog_by_url
            providers = saved.setdefault("providers", {})
            if isinstance(providers, dict):
                cat = match_catalog_by_url(str(saved.get("base_url") or ""))
                active = str(saved.get("active_provider") or (cat["id"] if cat else "custom-default"))
                prof = providers.get(active) if isinstance(providers.get(active), dict) else {}
                prof["display_name"] = str(prof.get("display_name") or (cat["display_name"] if cat else "自定义模型接口"))
                prof["base_url"] = str(saved.get("base_url") or "")
                if saved.get("api_key"):
                    prof["api_key"] = saved["api_key"]
                else:
                    prof.pop("api_key", None)
                if "model" in body and saved.get("model"):
                    prof["model"] = saved["model"]
                    ms = [m["id"] if isinstance(m, dict) else m for m in (prof.get("models") or [])]
                    if saved["model"] not in ms:
                        prof["models"] = [saved["model"]] + ms
                providers[active] = prof
                saved["active_provider"] = active
                sync_active_provider(saved)

        try:
            save_config_file(self.app.ai_config_path, saved)
        except OSError as exc:
            self._send_json_result(failure("SAVE_FAILED", f"写入本地 AI 配置失败：{exc}"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        _ = cfg_env
        self._send_json_result(success(self._public_ai_payload()))

    def _handle_ai_models(self) -> None:
        from ai.providers import list_provider_models_remote, resolve_connection_params
        from ai.settings import load_config_file

        body = self._read_json()
        if body is None:
            return
        cfg = effective_ai_config(self.app)
        saved_cfg = load_config_file(self.app.ai_config_path)
        base_url, api_key, _, protocol = resolve_connection_params(saved_cfg, body, cfg)
        try:
            models = list_provider_models_remote(base_url, api_key, protocol)
        except ValueError as exc:
            self._send_json_result(failure("MODEL_LIST_ERROR", str(exc)))
            return
        except Exception:
            self._send_json_result(failure("MODEL_LIST_ERROR", "获取模型列表失败，请稍后重试或手工添加模型 ID。"))
            return
        from ai.model_core import recognize_model_profile
        for item in models:
            item["profile"] = recognize_model_profile(item.get("id", ""), None, None)
        self._send_json_result(success({"models": [m["id"] for m in models], "items": models}))

    def _handle_ai_test(self) -> None:
        from ai.providers import resolve_connection_params, test_model_connection
        from ai.settings import load_config_file

        body = self._read_json()
        if body is None:
            return
        cfg = effective_ai_config(self.app)
        saved_cfg = load_config_file(self.app.ai_config_path)
        base_url, api_key, model, protocol = resolve_connection_params(saved_cfg, body, cfg)
        try:
            result = test_model_connection(base_url, api_key, model, protocol)
        except Exception as exc:
            self._send_json_result(success({"ok": False, "error": f"测试连接异常：{type(exc).__name__}"}))
            return
        self._send_json_result(success(result))

    def _handle_ai_recognize(self) -> None:
        from ai.model_core import recognize_model_profile

        body = self._read_json()
        if body is None:
            return
        model_id = str(body.get("model_id") or "").strip()
        self._send_json_result(success({"profile": recognize_model_profile(model_id)}))

    def _client_ip(self) -> str | None:
        try:
            return str(self.client_address[0]) if self.client_address else None
        except Exception:
            return None

    def _handle_action(self) -> None:
        body = self._read_json()
        if body is None:
            return
        name = body.get("name")
        args = body.get("args")
        allowed = getattr(self.app, "allowed_actions", ALLOWED_ACTIONS)
        if not isinstance(name, str) or name not in allowed:
            self._send_json_result(failure("UNKNOWN_TOOL", "该动作不在网页允许调用的动作白名单内。"))
            return
        if not isinstance(args, dict):
            self._send_json_result(failure("INVALID_ARGUMENT", "args 必须是 JSON 对象。"))
            return
        cur = self._current_user() or {}
        perm_err = self._action_permission_error(cur, name, args)
        if perm_err:
            self._send_json_result(failure("FORBIDDEN", perm_err), success_status=HTTPStatus.FORBIDDEN)
            return
        if name == "post_doc_draft" and cur.get("role") not in ("admin", "member"):
            self._send_json_result(failure("FORBIDDEN", "仅管理员或普通成员可以审核过账。"), success_status=HTTPStatus.FORBIDDEN)
            return
        if name == "import_catalog" and not (args.get("preview_ref") and args.get("request_id")):
            self._send_json_result(failure("PREVIEW_REQUIRED", "请先预览这份商品资料，再确认导入。"))
            return
        from inventory.oplog import context as oplog_context
        token = oplog_context.set_actor(cur, self._client_ip())
        try:
            # demo 只标记初始化样例；之后从网页提交的业务单据仍记录真实来源 web。
            result = self.app.service.execute(name, args, source="web")
        finally:
            oplog_context.reset_actor(token)
        scope = _warehouse_scope(cur)
        if name == "list_warehouses" and scope and isinstance(result, dict) and result.get("ok"):
            data = result.get("data") if isinstance(result.get("data"), dict) else {}
            items = data.get("items") if isinstance(data.get("items"), list) else []
            allowed_ids = set(scope)
            data["items"] = [w for w in items if (w.get("id") or w.get("warehouse_id")) in allowed_ids]
            result["data"] = data
        self._send_json_result(result)

    def _handle_chat(self) -> None:
        from inventory.oplog import context as oplog_context
        token = oplog_context.set_actor(self._current_user(), self._client_ip())
        try:
            self._handle_chat_inner()
        finally:
            oplog_context.reset_actor(token)

    def _handle_chat_inner(self) -> None:
        body = self._read_json()
        if body is None:
            return
        cfg = effective_ai_config(self.app)

        # Resume a paused write plan after human confirmation / cancellation.
        confirm = body.get("confirm")
        if confirm in ("approve", "reject"):
            pending_id = body.get("pending_id")
            if not isinstance(pending_id, str) or not pending_id:
                self._send_json_result(failure("INVALID_REQUEST", "确认执行需要有效的 pending_id。"))
                return
            entry = self.app.pop_pending(pending_id)
            if entry is None:
                self._send_json_result(failure("PENDING_EXPIRED", "该待确认计划已过期或已处理，请重新发送指令。"))
                return
            try:
                from ai.chat import ChatAssistant

                assistant = ChatAssistant(
                    self.app.service,
                    base_url=cfg["base_url"] or entry.get("base_url"),
                    api_key=cfg["api_key"] or entry.get("api_key"),
                    model=cfg["model"] or entry.get("model"),
                    mode=entry.get("mode") or "read",
                    confirm_writes=False,
                    protocol=cfg.get("protocol", "openai-compatible"),
                )
                result = assistant.resolve_confirmation(entry["pending_state"], approve=(confirm == "approve"))
                if confirm == "reject":
                    # Cancellation is a normal user choice, not an error banner.
                    steps = result.get("steps") or []
                    result = {
                        "ok": True,
                        "data": {
                            "reply": "已取消本次执行计划，所有未执行的写操作均已放弃，账本未发生变化。",
                            "steps": steps, "mode": entry.get("mode") or "read",
                            "refresh_state": False, "awaiting_confirmation": False,
                        },
                        "steps": steps, "refresh_state": False,
                    }
                self.app.record_chat_turn(
                    result,
                    user_label="【确认执行】" if confirm == "approve" else "【取消执行】",
                    pending_id_for_reply=None,
                )
                if isinstance(result.get("data"), dict):
                    result["data"]["pending_id"] = self._stash_pending_from_result(result, cfg, entry)
                self._send_json_result(result, success_status=HTTPStatus.OK)
            except Exception:
                self._send_json_result(failure("CHAT_ERROR", "处理确认请求时出错。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        message = body.get("message")
        request_id = body.get("request_id")
        if not isinstance(message, str) or not message.strip() or not isinstance(request_id, str) or not request_id.strip():
            self._send_json_result(failure("INVALID_REQUEST", "message 和 request_id 都必须是非空字符串。"))
            return
        try:
            from ai.chat import ChatAssistant, sanitize_history
            from ai.model_core import resolve_slot_candidates
            from ai.providers import build_providers_state
            from ai.settings import load_config_file, save_config_file

            raw_history = body.get("history")
            if raw_history is None:
                history = self.app.recent_chat_context()
            else:
                history = sanitize_history(raw_history)

            saved_cfg = load_config_file(self.app.ai_config_path)
            rows, _, _ = build_providers_state(saved_cfg)
            slot_name = str(body.get("slot") or "chat").strip()
            if slot_name not in ("chat", "planning"):
                slot_name = "chat"
            resolved = resolve_slot_candidates(saved_cfg, rows, cfg, slot=slot_name, advance_rotation=True)
            candidates = resolved["candidates"]
            try:
                save_config_file(self.app.ai_config_path, saved_cfg)
            except OSError:
                pass

            if not candidates:
                self._send_json_result(
                    failure("MISSING_CONFIG", "AI 尚未配置可用对话模型。请点击「模型设置」添加提供商并填入 API Key（非文本或不支持工具的模型不能作为对话模型）。"),
                    success_status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
                return

            attempts: list[dict[str, Any]] = []
            result: dict[str, Any] = {}
            for idx, cand in enumerate(candidates):
                assistant = ChatAssistant(
                    self.app.service,
                    base_url=cand["base_url"],
                    api_key=cand["api_key"],
                    model=cand["model_id"],
                    mode=cfg["mode"],
                    confirm_writes=bool(cfg.get("confirm_writes", True)),
                    protocol=cand.get("protocol") or "openai-compatible",
                    context_window=cand.get("profile", {}).get("context_window"),
                    tools_supported=cand.get("tools_supported", True),
                )
                result = assistant.run(message, request_id, history=history)
                err = result.get("error") if isinstance(result.get("error"), dict) else {}
                can_failover = (not result.get("ok")) and bool(err.get("failover")) and not result.get("refresh_state")
                attempts.append({
                    "offering_id": cand["id"],
                    "provider_name": cand["provider_name"],
                    "model_id": cand["model_id"],
                    "ok": bool(result.get("ok")),
                    "error": str(err.get("message") or "")[:200] if not result.get("ok") else "",
                })
                if result.get("ok") or not can_failover:
                    break

            pending_id = self._stash_pending_from_result(result, cfg)
            if isinstance(result.get("data"), dict):
                result["data"]["pending_id"] = pending_id
                result["data"]["route"] = {
                    "provider_name": attempts[-1]["provider_name"] if attempts else "",
                    "model_id": attempts[-1]["model_id"] if attempts else "",
                    "offering_count": len({c["id"] for c in candidates}),
                    "switched": bool(result.get("ok")) and len(attempts) > 1 and not attempts[0]["ok"],
                    "attempts": attempts,
                }
            self.app.record_chat_turn(result, user_message=message.strip(), pending_id_for_reply=pending_id)
            self._send_json_result(result, success_status=HTTPStatus.OK)
        except Exception:
            self._send_json_result(failure("CHAT_ERROR", "AI 对话入口初始化失败，请检查服务端模型配置。"), success_status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _stash_pending_from_result(self, result: dict[str, Any], cfg: dict[str, Any], prev_entry: dict[str, Any] | None = None) -> str | None:
        pending_state = result.get("pending_state")
        if not pending_state:
            return None
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        if not data.get("awaiting_confirmation"):
            return None
        return self.app.save_pending(pending_state, {
            "base_url": cfg.get("base_url"), "api_key": cfg.get("api_key"), "model": cfg.get("model"),
            "mode": prev_entry.get("mode") if prev_entry else cfg.get("mode"),
        })


class InventoryApp:
    def __init__(self, db_path: str | os.PathLike[str], *, demo: bool = False) -> None:
        self.started_at = int(time.time() * 1000)
        self.db_path = Path(db_path).expanduser().resolve()
        self.service = InventoryService(self.db_path)
        self.demo = bool(demo)
        if hasattr(self.service, "store"):
            accounts.ensure_schema(self.service)
        self.allowed_actions = module_allowed_actions(self.service)
        # Settings file sits beside the ledger DB; chat history and pending plans are per-ledger.
        self.ai_config_path = self.db_path.parent / "ai_config.json"
        self.chat_history_path = self.db_path.parent / f"ai_chat_history.{self.db_path.stem}.json"
        self.pending_chats: dict[str, dict[str, Any]] = {}
        self._ai_lock = threading.Lock()
        if self.demo:
            ensure_demo_data(self.service)

    def _load_json_list(self, path: Path) -> list[dict[str, Any]]:
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                return raw if isinstance(raw, list) else []
        except (OSError, json.JSONDecodeError):
            pass
        return []

    def load_chat_history(self) -> list[dict[str, Any]]:
        with self._ai_lock:
            return self._load_json_list(self.chat_history_path)

    def save_chat_history(self, items: list[dict[str, Any]]) -> None:
        from ai.settings import save_config_file
        try:
            save_config_file(self.chat_history_path, items[-100:])
        except OSError:
            pass

    def recent_chat_context(self, limit: int = 12) -> list[dict[str, Any]]:
        out: list[dict[str, str]] = []
        for item in self.load_chat_history()[-limit:]:
            if not isinstance(item, dict):
                continue
            text = item.get("text") or item.get("reply")
            if not isinstance(text, str) or not text.strip() or text.startswith("【"):
                continue
            role = item.get("role")
            if role == "user":
                out.append({"role": "user", "content": text.strip()[:4000]})
            elif role == "ai":
                out.append({"role": "assistant", "content": text.strip()[:4000]})
        return out[-12:]

    def record_chat_turn(self, result: dict[str, Any], *, user_message: str | None = None, user_label: str | None = None, pending_id_for_reply: str | None = None) -> None:
        items = self.load_chat_history()
        stamp = time.strftime("%H:%M:%S")
        if user_message or user_label:
            items.append({"role": "user", "text": user_message or user_label, "time": stamp})
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        if result.get("ok") and data:
            items.append({
                "role": "ai", "reply": data.get("reply") or "已完成。",
                "steps": data.get("steps") or result.get("steps") or [],
                "time": stamp, "pending_id": pending_id_for_reply,
            })
        elif not result.get("ok"):
            err = result.get("error") if isinstance(result.get("error"), dict) else {}
            items.append({
                "role": "ai", "reply": "本次指令未完成：" + str(err.get("message") or "处理失败"),
                "steps": result.get("steps") or [], "time": stamp, "is_error": True,
            })
        self.save_chat_history(items)

    def save_pending(self, pending_state: dict[str, Any], meta: dict[str, Any]) -> str:
        token = uuid.uuid4().hex
        now = time.time()
        with self._ai_lock:
            expired = [k for k, v in self.pending_chats.items() if now - v["created_at"] > 1800]
            for k in expired:
                self.pending_chats.pop(k, None)
            while len(self.pending_chats) >= 50:
                oldest = min(self.pending_chats, key=lambda k: self.pending_chats[k]["created_at"])
                self.pending_chats.pop(oldest, None)
            self.pending_chats[token] = {"pending_state": pending_state, "created_at": now, **meta}
        return token

    def pop_pending(self, token: str) -> dict[str, Any] | None:
        with self._ai_lock:
            entry = self.pending_chats.get(token)
            if not entry:
                return None
            if time.time() - entry["created_at"] > 1800:
                self.pending_chats.pop(token, None)
                return None
            # Keep until confirm finishes? Pop on first use to prevent double execution.
            self.pending_chats.pop(token, None)
            return entry


def create_server(db_path: str | os.PathLike[str] | None = None, *, demo: bool = False, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    resolved = Path(db_path) if db_path else (ROOT / "data" / ("demo.sqlite3" if demo else "inventory.sqlite3"))
    app = InventoryApp(resolved, demo=demo)
    httpd = ThreadingHTTPServer((host, int(port)), InventoryRequestHandler)
    httpd.app = app  # type: ignore[attr-defined]
    return httpd


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="大橘进销存本机工作台服务")
    parser.add_argument("--db", help="SQLite 账本路径，默认 data/inventory.sqlite3 或演示账本 data/demo.sqlite3")
    parser.add_argument("--demo", action="store_true", help="使用独立演示账本并在空账本中写入橙子样例")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机 127.0.0.1；局域网扫码用 --lan")
    parser.add_argument("--lan", action="store_true", help="允许局域网手机扫码访问单据二维码页面（监听所有网卡）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP 端口，默认 8765")
    parser.add_argument("--reset-admin", action="store_true", help="忘记管理员密码时使用：重置（或创建）管理员账号并打印新密码，不启动服务")
    parser.add_argument("--admin-username", default="admin", help="配合 --reset-admin 指定管理员用户名，默认 admin")
    parser.add_argument("--admin-password", default=None, help="配合 --reset-admin 直接指定新密码（不填则随机生成并打印）")
    args = parser.parse_args(argv)
    if args.lan and args.host in {"127.0.0.1", "localhost"}:
        args.host = "0.0.0.0"
    if args.host not in {"127.0.0.1", "localhost"} and not (args.lan and args.host in {"0.0.0.0", "::"}):
        parser.error("为避免把账本暴露到网络，默认只允许 127.0.0.1 / localhost；如需手机扫码请加 --lan")
    if not (1 <= args.port <= 65535):
        parser.error("port 必须在 1 到 65535 之间")
    if args.reset_admin:
        resolved = Path(args.db) if args.db else (ROOT / "data" / ("demo.sqlite3" if args.demo else "inventory.sqlite3"))
        svc = InventoryService(resolved)
        accounts.ensure_schema(svc)
        try:
            name, password = accounts.reset_admin(svc, args.admin_username, args.admin_password)
        except accounts.AccountError as err:
            parser.error(err.message)
        print(f"已重置管理员账号：{name}", flush=True)
        print(f"新密码：{password}", flush=True)
        print(f"账本：{Path(resolved).expanduser().resolve()}", flush=True)
        return
    httpd = create_server(args.db, demo=args.demo, host=args.host, port=args.port)
    print(f"大橘进销存已启动：http://{args.host}:{args.port}/", flush=True)
    print(f"账本：{httpd.app.db_path}", flush=True)  # type: ignore[attr-defined]
    if args.lan:
        from inventory.printing.share import lan_ipv4
        ip = lan_ipv4()
        if ip:
            print(f"局域网扫码地址：http://{ip}:{args.port}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
