"""测试辅助：通过真实接口为临时 HTTP 服务创建管理员并取得会话 Cookie。

所有测试只用临时账本（tempfile / :memory: 对应的临时文件），不会碰 data/*.sqlite3。
"""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

DEFAULT_ADMIN = {"username": "admin", "display_name": "管理员", "password": "Admin#12345"}


def setup_admin(base_url: str, username: str = "admin", display_name: str = "管理员", password: str = "Admin#12345") -> str:
    """POST /api/auth/setup 创建第一个管理员，返回可直接放进 Cookie 头的 'daju_session=...' 字符串。"""
    req = Request(
        base_url.rstrip("/") + "/api/auth/setup",
        data=json.dumps({"username": username, "display_name": display_name, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=8) as resp:
        raw = resp.headers.get("Set-Cookie", "")
    return raw.split(";", 1)[0]


def cookie_headers(cookie: str) -> dict[str, str]:
    return {"Cookie": cookie}


def request_with_cookie(url: str, cookie: str, *, data: bytes | None = None, method: str | None = None, timeout: float = 8):
    """带会话 Cookie 的 urlopen(Request(...))；供各测试脚本从 Python 侧调用受保护接口。"""
    headers = {"Cookie": cookie}
    if data is not None:
        headers["Content-Type"] = "application/json"
    return urlopen(Request(url, data=data, headers=headers, method=method or ("POST" if data is not None else "GET")), timeout=timeout)


async def browser_login(cdp, base_url: str, cookie: str | None = None) -> str:
    """让无头浏览器页面带上管理员会话 Cookie：之后 Page.navigate 打开即是已登录状态。

    cookie 为 setup_admin() 的返回值；不传时先通过真实接口创建首个管理员。
    走 CDP Network.setCookie，是因为会话 Cookie 是 HttpOnly，页面脚本无法自己写入。
    """
    if cookie is None:
        cookie = setup_admin(base_url)
    name, _, value = cookie.partition("=")
    await cdp.call("Network.enable")
    await cdp.call("Network.setCookie", {
        "name": name,
        "value": value,
        "url": base_url.rstrip("/") + "/",
        "path": "/",
        "httpOnly": True,
        "sameSite": "Lax",
    })
    return cookie
