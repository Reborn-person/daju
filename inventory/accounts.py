"""本机账号与会话：登录、首次创建管理员、管理员维护账号。

- 密码只保存 PBKDF2-HMAC-SHA256 的加盐哈希，不保存明文、不可逆。
- 会话令牌是随机串，数据库里只存它的 SHA-256 摘要；默认 7 天有效，使用中自动续期。
- 角色：admin（管理员，可进入「账户管理」）、member（普通成员，可用全部桌面业务功能）、
  manager（经理，使用安卓 App 看售价/开单/提交待审核）、customer（顾客，仅安卓 App 查库存与扫码看价）。
  角色存的是字符串，权限判断在 server.py / inventory/mobile.py 中按角色执行。
- 本模块不暴露给 MCP / AI 工具，只能由本机网页的登录与账户接口调用。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

ROLES = {"admin": "管理员", "manager": "经理", "member": "普通成员", "customer": "顾客"}
MODULES = {
    "business": "业务开单与单据",
    "finance": "收付款与往来账款",
    "reports": "报表中心",
    "catalog": "商品资料 / 价格 / 往来单位 / 包装",
    "warehouse": "仓库与库位",
    "printing": "打印中心与模板",
    "settings": "系统设置与 AI",
}
FINANCE_ACTIONS = frozenset({
    "save_payment", "void_payment", "list_payments", "get_payment",
    "get_partner_account", "list_partner_accounts", "save_partner_credit",
})
CATALOG_ACTIONS = frozenset({
    "create_product", "save_catalog_product", "delete_products", "import_catalog", "catalog_health",
    "list_catalog_categories", "list_brands", "save_brand", "assign_product_brand", "merge_brands",
    "save_pack_ratio", "save_partner", "list_partners", "next_partner_code",
    "save_product_unit", "list_product_units", "list_product_units_bulk", "list_price_lists", "save_price_list",
    "save_price_batch", "review_special_price", "get_trade_options", "resolve_price",
    "preview_duplicate_products", "merge_duplicate_products", "merge_duplicate_group",
})
WAREHOUSE_ACTIONS = frozenset({
    "list_warehouses", "create_warehouse", "save_warehouse", "list_locations", "save_location",
    "get_warehouse_map", "save_warehouse_layout", "get_location_stock", "list_warehouse_movements",
    "get_stock", "transfer_stock", "stocktake",
})
PRINTING_ACTIONS = frozenset({
    "save_print_template", "archive_print_template", "restore_print_template", "import_print_template",
    "export_print_template", "save_print_profile", "set_print_default", "validate_print_template",
})
SETTINGS_ACTIONS = frozenset({"get_app_settings", "save_app_settings"})
ADMIN_ONLY_ACTIONS = frozenset({"list_audit_logs"})
MANAGER_DESKTOP_EXTRA_ACTIONS = frozenset({
    "resolve_price", "catalog_health", "next_partner_code", "save_doc_draft", "void_doc_draft",
    "get_app_settings",
})
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{1,31}$")
PBKDF2_ITERATIONS = 200_000
SESSION_TTL_SECONDS = 7 * 24 * 3600
MIN_PASSWORD_LEN = 6
MAX_PASSWORD_LEN = 128
MAX_DISPLAY_LEN = 40

_SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS app_users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'member',
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_login_at TEXT,
        password_changed_at TEXT,
        permissions_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_app_users_username ON app_users(lower(username))",
    """CREATE TABLE IF NOT EXISTS app_sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_seen_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_app_sessions_user ON app_sessions(user_id)",
]


class AccountError(Exception):
    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def ensure_schema(service: Any) -> None:
    """建表（幂等）。服务启动时调用一次，之后各操作直接读写。"""
    with service.store.write() as conn:
        for stmt in _SCHEMA_STATEMENTS:
            conn.execute(stmt)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(app_users)").fetchall()}
        if "permissions_json" not in cols:
            conn.execute("ALTER TABLE app_users ADD COLUMN permissions_json TEXT NOT NULL DEFAULT '{}'")


# ---------------- 模块/仓库权限与信用字段 ----------------
def default_permissions() -> dict[str, Any]:
    return {"modules": {k: True for k in MODULES}, "warehouse_ids": [], "desktop_access": False}


def normalize_permissions(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    mods_in = raw.get("modules") if isinstance(raw.get("modules"), dict) else {}
    modules = {k: bool(mods_in.get(k, True)) for k in MODULES}
    wh_raw = raw.get("warehouse_ids")
    warehouse_ids: list[str] = []
    if isinstance(wh_raw, list):
        for item in wh_raw[:200]:
            s = str(item or "").strip()
            if s and len(s) <= 64 and s not in warehouse_ids:
                warehouse_ids.append(s)
    return {"modules": modules, "warehouse_ids": warehouse_ids, "desktop_access": bool(raw.get("desktop_access", False))}


def _permissions_from_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    raw = row["permissions_json"] if "permissions_json" in keys else "{}"
    return normalize_permissions(raw)


def action_module(name: str) -> str:
    if name.startswith("report_"):
        return "reports"
    if name in FINANCE_ACTIONS:
        return "finance"
    if name in CATALOG_ACTIONS:
        return "catalog"
    if name in WAREHOUSE_ACTIONS:
        return "warehouse"
    if name in PRINTING_ACTIONS:
        return "printing"
    if name in SETTINGS_ACTIONS:
        return "settings"
    return "business"


def manager_desktop_action_allowed(name: str) -> bool:
    if name.startswith(("list_", "get_", "report_")):
        return True
    return name in MANAGER_DESKTOP_EXTRA_ACTIONS


# ---------------- 密码哈希 ----------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters_s, salt_hex, hash_hex = str(stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters_s))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


# ---------------- 字段校验 ----------------
def _clean_username(raw: Any) -> str:
    name = str(raw or "").strip()
    if not USERNAME_RE.match(name):
        raise AccountError("INVALID_USERNAME", "用户名需为 2–32 位字母、数字、下划线、点或短横线，且以字母或数字开头。")
    return name


def _clean_display(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        raise AccountError("INVALID_DISPLAY_NAME", "请填写姓名（会显示在单据的制单人里）。")
    if len(text) > MAX_DISPLAY_LEN:
        raise AccountError("INVALID_DISPLAY_NAME", f"姓名不能超过 {MAX_DISPLAY_LEN} 个字。")
    if any(ord(c) < 32 for c in text):
        raise AccountError("INVALID_DISPLAY_NAME", "姓名不能包含控制字符。")
    return text


def _clean_password(raw: Any) -> str:
    pw = str(raw if raw is not None else "")
    if len(pw) < MIN_PASSWORD_LEN:
        raise AccountError("WEAK_PASSWORD", f"密码至少 {MIN_PASSWORD_LEN} 位。")
    if len(pw) > MAX_PASSWORD_LEN:
        raise AccountError("WEAK_PASSWORD", f"密码不能超过 {MAX_PASSWORD_LEN} 位。")
    if pw.strip() != pw:
        raise AccountError("WEAK_PASSWORD", "密码首尾不能有空格。")
    return pw


def _clean_role(raw: Any) -> str:
    role = str(raw or "member").strip()
    if role not in ROLES:
        raise AccountError("INVALID_ROLE", "角色只能是管理员、经理、普通成员或顾客。")
    return role


def _public(row: sqlite3.Row) -> dict[str, Any]:
    perms = _permissions_from_row(row)
    if row["role"] == "admin":
        perms["modules"] = {k: True for k in MODULES}
        perms["warehouse_ids"] = []
        perms["desktop_access"] = True
    return {
        "id": row["id"], "username": row["username"], "display_name": row["display_name"],
        "role": row["role"], "role_label": ROLES.get(row["role"], row["role"]),
        "active": bool(row["active"]), "created_at": row["created_at"], "updated_at": row["updated_at"],
        "last_login_at": row["last_login_at"], "password_changed_at": row["password_changed_at"],
        "permissions": perms,
    }


def _fetch_user(conn: sqlite3.Connection, user_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM app_users WHERE id = ?", (user_id,)).fetchone()


def _active_admin_count(conn: sqlite3.Connection, exclude_id: str | None = None) -> int:
    if exclude_id:
        row = conn.execute("SELECT COUNT(*) AS c FROM app_users WHERE role = 'admin' AND active = 1 AND id != ?", (exclude_id,)).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) AS c FROM app_users WHERE role = 'admin' AND active = 1").fetchone()
    return int(row["c"])


# ---------------- 首次设置 / 登录 ----------------
def setup_required(service: Any) -> bool:
    with service.store.read() as conn:
        return int(conn.execute("SELECT COUNT(*) AS c FROM app_users").fetchone()["c"]) == 0


def create_first_admin(service: Any, username: Any, display_name: Any, password: Any) -> dict[str, Any]:
    """首次打开时创建管理员；已经存在任何账号后拒绝再次调用。"""
    name = _clean_username(username)
    display = _clean_display(display_name)
    pw = _clean_password(password)
    now = _iso(_now())
    with service.store.write() as conn:
        if int(conn.execute("SELECT COUNT(*) AS c FROM app_users").fetchone()["c"]) > 0:
            raise AccountError("SETUP_ALREADY_DONE", "已经存在账号，请直接登录。")
        uid = "U-" + uuid_hex()[:12].upper()
        conn.execute(
            "INSERT INTO app_users (id, username, display_name, password_hash, role, active, created_at, updated_at, password_changed_at) "
            "VALUES (?, ?, ?, ?, 'admin', 1, ?, ?, ?)",
            (uid, name, display, hash_password(pw), now, now, now),
        )
        return _public(_fetch_user(conn, uid))


def uuid_hex() -> str:
    return secrets.token_hex(8)


def authenticate(service: Any, username: Any, password: Any) -> dict[str, Any] | None:
    """校验用户名与密码。账号不存在或密码错误返回 None；账号停用抛 AccountError。"""
    name = str(username or "").strip()
    pw = str(password if password is not None else "")
    if not name or not pw:
        return None
    with service.store.write() as conn:
        row = conn.execute("SELECT * FROM app_users WHERE lower(username) = lower(?)", (name,)).fetchone()
        if not row or not verify_password(pw, row["password_hash"]):
            return None
        if not row["active"]:
            raise AccountError("USER_DISABLED", "该账号已停用，请联系管理员启用。")
        conn.execute("UPDATE app_users SET last_login_at = ? WHERE id = ?", (_iso(_now()), row["id"]))
        return _public(_fetch_user(conn, row["id"]))


def create_session(service: Any, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    with service.store.write() as conn:
        conn.execute(
            "INSERT INTO app_sessions (token_hash, user_id, created_at, expires_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (_token_hash(token), user_id, _iso(now), _iso(now + timedelta(seconds=SESSION_TTL_SECONDS)), _iso(now)),
        )
    return token


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def resolve_session(service: Any, token: str | None) -> dict[str, Any] | None:
    """根据会话令牌取当前登录账号；过期或停用返回 None。使用中自动续期。"""
    if not token:
        return None
    th = _token_hash(token)
    now = _now()
    with service.store.read() as conn:
        sess = conn.execute("SELECT * FROM app_sessions WHERE token_hash = ?", (th,)).fetchone()
        if not sess:
            return None
        exp = _parse_iso(sess["expires_at"])
        if not exp or exp <= now:
            expired = True
            user = None
        else:
            expired = False
            row = _fetch_user(conn, sess["user_id"])
            user = _public(row) if row and row["active"] else None
    if expired or user is None:
        with service.store.write() as conn:
            conn.execute("DELETE FROM app_sessions WHERE token_hash = ?", (th,))
        return None
    # 剩余有效期不足 6 天时续到 7 天，避免频繁重登
    if exp - now < timedelta(seconds=SESSION_TTL_SECONDS - 86400):
        with service.store.write() as conn:
            conn.execute("UPDATE app_sessions SET expires_at = ?, last_seen_at = ? WHERE token_hash = ?",
                         (_iso(now + timedelta(seconds=SESSION_TTL_SECONDS)), _iso(now), th))
    return user


def destroy_session(service: Any, token: str | None) -> None:
    if not token:
        return
    with service.store.write() as conn:
        conn.execute("DELETE FROM app_sessions WHERE token_hash = ?", (_token_hash(token),))


def change_password(service: Any, user_id: str, current_password: Any, new_password: Any, keep_token: str | None = None) -> None:
    pw_new = _clean_password(new_password)
    with service.store.write() as conn:
        row = _fetch_user(conn, user_id)
        if not row:
            raise AccountError("USER_NOT_FOUND", "账号不存在。")
        if not verify_password(str(current_password or ""), row["password_hash"]):
            raise AccountError("INVALID_PASSWORD", "当前密码不正确。")
        if verify_password(pw_new, row["password_hash"]):
            raise AccountError("SAME_PASSWORD", "新密码不能与当前密码相同。")
        now = _iso(_now())
        conn.execute("UPDATE app_users SET password_hash = ?, password_changed_at = ?, updated_at = ? WHERE id = ?",
                     (hash_password(pw_new), now, now, user_id))
        # 改密后让该账号的其他会话失效，只保留当前这一个
        if keep_token:
            conn.execute("DELETE FROM app_sessions WHERE user_id = ? AND token_hash != ?", (user_id, _token_hash(keep_token)))
        else:
            conn.execute("DELETE FROM app_sessions WHERE user_id = ?", (user_id,))


# ---------------- 管理员维护账号 ----------------
def list_users(service: Any) -> list[dict[str, Any]]:
    with service.store.read() as conn:
        rows = conn.execute("SELECT * FROM app_users ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, created_at, username").fetchall()
        return [_public(r) for r in rows]


def create_user(service: Any, username: Any, display_name: Any, password: Any, role: Any = "member",
                permissions: Any = None) -> dict[str, Any]:
    name = _clean_username(username)
    display = _clean_display(display_name)
    pw = _clean_password(password)
    role = _clean_role(role)
    perms = normalize_permissions(permissions)
    now = _iso(_now())
    with service.store.write() as conn:
        if conn.execute("SELECT 1 FROM app_users WHERE lower(username) = lower(?)", (name,)).fetchone():
            raise AccountError("USERNAME_TAKEN", f"用户名「{name}」已被使用。")
        uid = "U-" + uuid_hex()[:12].upper()
        conn.execute(
            "INSERT INTO app_users (id, username, display_name, password_hash, role, active, created_at, updated_at, password_changed_at, permissions_json) "
            "VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
            (uid, name, display, hash_password(pw), role, now, now, now, json.dumps(perms, ensure_ascii=False)),
        )
        return _public(_fetch_user(conn, uid))


def update_user(service: Any, user_id: str, display_name: Any = None, role: Any = None,
                permissions: Any = None) -> dict[str, Any]:
    with service.store.write() as conn:
        row = _fetch_user(conn, user_id)
        if not row:
            raise AccountError("USER_NOT_FOUND", "账号不存在。")
        new_display = _clean_display(display_name) if display_name is not None else row["display_name"]
        new_role = _clean_role(role) if role is not None else row["role"]
        if row["role"] == "admin" and row["active"] and new_role != "admin" and _active_admin_count(conn, exclude_id=user_id) == 0:
            raise AccountError("LAST_ADMIN", "至少保留一个启用的管理员账号，不能把最后一个管理员改成普通成员。")
        perms_json = json.dumps(normalize_permissions(permissions), ensure_ascii=False) if permissions is not None else row["permissions_json"]
        conn.execute("UPDATE app_users SET display_name = ?, role = ?, permissions_json = ?, updated_at = ? WHERE id = ?",
                     (new_display, new_role, perms_json, _iso(_now()), user_id))
        return _public(_fetch_user(conn, user_id))


def set_user_password(service: Any, user_id: str, password: Any) -> None:
    pw = _clean_password(password)
    with service.store.write() as conn:
        row = _fetch_user(conn, user_id)
        if not row:
            raise AccountError("USER_NOT_FOUND", "账号不存在。")
        now = _iso(_now())
        conn.execute("UPDATE app_users SET password_hash = ?, password_changed_at = ?, updated_at = ? WHERE id = ?",
                     (hash_password(pw), now, now, user_id))
        conn.execute("DELETE FROM app_sessions WHERE user_id = ?", (user_id,))


def set_user_active(service: Any, user_id: str, active: bool, actor_id: str | None = None) -> dict[str, Any]:
    active = bool(active)
    with service.store.write() as conn:
        row = _fetch_user(conn, user_id)
        if not row:
            raise AccountError("USER_NOT_FOUND", "账号不存在。")
        if not active:
            if actor_id and actor_id == user_id:
                raise AccountError("CANNOT_DISABLE_SELF", "不能停用当前登录的账号。")
            if row["role"] == "admin" and row["active"] and _active_admin_count(conn, exclude_id=user_id) == 0:
                raise AccountError("LAST_ADMIN", "至少保留一个启用的管理员账号，不能停用最后一个管理员。")
        conn.execute("UPDATE app_users SET active = ?, updated_at = ? WHERE id = ?", (1 if active else 0, _iso(_now()), user_id))
        if not active:
            conn.execute("DELETE FROM app_sessions WHERE user_id = ?", (user_id,))
        return _public(_fetch_user(conn, user_id))


def delete_user(service: Any, user_id: str, actor_id: str | None = None) -> None:
    with service.store.write() as conn:
        row = _fetch_user(conn, user_id)
        if not row:
            raise AccountError("USER_NOT_FOUND", "账号不存在。")
        if actor_id and actor_id == user_id:
            raise AccountError("CANNOT_DELETE_SELF", "不能删除当前登录的账号。")
        if row["role"] == "admin" and row["active"] and _active_admin_count(conn, exclude_id=user_id) == 0:
            raise AccountError("LAST_ADMIN", "至少保留一个启用的管理员账号，不能删除最后一个管理员。")
        conn.execute("DELETE FROM app_sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM app_users WHERE id = ?", (user_id,))


# ---------------- 命令行兜底：重置/重建管理员 ----------------
def reset_admin(service: Any, username: str = "admin", password: str | None = None) -> tuple[str, str]:
    """忘记管理员密码时使用：把 admin 账号重置为启用状态并设置新密码（没有则创建）。返回 (用户名, 新密码)。"""
    ensure_schema(service)
    name = _clean_username(username)
    pw = _clean_password(password) if password else secrets.token_urlsafe(9)
    now = _iso(_now())
    with service.store.write() as conn:
        row = conn.execute("SELECT * FROM app_users WHERE lower(username) = lower(?)", (name,)).fetchone()
        if row:
            conn.execute("UPDATE app_users SET password_hash = ?, role = 'admin', active = 1, password_changed_at = ?, updated_at = ? WHERE id = ?",
                         (hash_password(pw), now, now, row["id"]))
            uid = row["id"]
        else:
            uid = "U-" + uuid_hex()[:12].upper()
            conn.execute(
                "INSERT INTO app_users (id, username, display_name, password_hash, role, active, created_at, updated_at, password_changed_at) "
                "VALUES (?, ?, ?, ?, 'admin', 1, ?, ?, ?)",
                (uid, name, "管理员", hash_password(pw), now, now, now),
            )
        conn.execute("DELETE FROM app_sessions WHERE user_id = ?", (uid,))
    return name, pw
