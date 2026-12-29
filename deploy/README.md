# 服务器部署指南（大橘进销存 + 安卓 App）

部署后：

- 电脑浏览器访问 `https://你的域名/` 使用现有网页版；
- 安卓 App 在登录页填写 `https://你的域名`，用账号登录；
- Python 服务只监听 `127.0.0.1:8765`，由 Caddy / Nginx 反向代理并负责 HTTPS，**不要**把 8765 端口直接暴露到公网。

以下步骤以 Ubuntu 22.04/24.04 为例。

## 1. 准备

- 一台有公网 IP 的 Linux 服务器（1 核 1G 以上即可）；
- 一个域名，解析 A 记录到服务器公网 IP（例如 `inventory.example.com`）；
- 防火墙只放行 22（SSH）、80、443。

```bash
sudo apt update
sudo apt install -y python3 python3-venv rsync
```

## 2. 建立目录与运行账号

```bash
sudo useradd --system --home /srv/daju --shell /usr/sbin/nologin daju || true
sudo mkdir -p /srv/daju/app /srv/daju/data /srv/daju/backups
sudo chown -R daju:daju /srv/daju
```

## 3. 上传程序

在本地电脑项目目录（`D:\大橘进销存`）执行，或用你习惯的工具上传；**不要**把本地 `data/` 目录直接上传覆盖服务器数据：

```bash
rsync -av --exclude data --exclude .git --exclude __pycache__ --exclude android \
  ./ user@服务器IP:/tmp/daju-app/
ssh user@服务器IP 'sudo rsync -a --delete /tmp/daju-app/ /srv/daju/app/ && sudo chown -R daju:daju /srv/daju/app'
```

## 4. 安装 Python 依赖

```bash
sudo -u daju python3 -m venv /srv/daju/venv
sudo -u daju /srv/daju/venv/bin/pip install -r /srv/daju/app/requirements.txt
```

## 5. 迁移账本（从本地电脑）

**先在本地停止写入**：关闭本地正在运行的 `server.py` 和连接同一账本的 MCP/AI 客户端，再生成一份一致的备份：

```powershell
py -3 -X utf8 -c "import sqlite3, pathlib; p=pathlib.Path('data/inventory.sqlite3').resolve(strict=True); q=p.with_name('inventory-upload.sqlite3'); src=sqlite3.connect(p.as_uri()+'?mode=ro', uri=True); dst=sqlite3.connect(q); src.backup(dst); assert dst.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; dst.close(); src.close(); print(q)"
```

把生成的 `data/inventory-upload.sqlite3` 上传到服务器并放到数据目录：

```bash
scp data/inventory-upload.sqlite3 user@服务器IP:/tmp/inventory.sqlite3
ssh user@服务器IP 'sudo mv /tmp/inventory.sqlite3 /srv/daju/data/inventory.sqlite3 && sudo chown daju:daju /srv/daju/data/inventory.sqlite3 && sudo chmod 600 /srv/daju/data/inventory.sqlite3'
```

本地原账本保留作为回退备份。若使用了 AI 模型配置，按需把本地 `data/ai_config.json` 一并安全上传（注意里面可能含 API Key，权限设 600）。

## 6. 安装 systemd 服务

```bash
sudo cp /srv/daju/app/deploy/daju.service /etc/systemd/system/daju.service
sudo systemctl daemon-reload
sudo systemctl enable --now daju
sudo systemctl status daju --no-pager
curl -s http://127.0.0.1:8765/api/server-info
```

看到 `{"ok":true,...}` 即后端已在本机运行。

## 7. 配置 HTTPS 反向代理

### 方案 A：Caddy（推荐，自动证书）

```bash
sudo apt install -y caddy
sudo cp /srv/daju/app/deploy/Caddyfile /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile   # 把 inventory.example.com 改成你的域名
sudo systemctl reload caddy
sudo systemctl status caddy --no-pager
```

### 方案 B：Nginx + Certbot

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
sudo cp /srv/daju/app/deploy/nginx.conf.example /etc/nginx/conf.d/daju.conf
sudo nano /etc/nginx/conf.d/daju.conf  # 改域名
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d inventory.example.com
```

完成后在浏览器打开 `https://你的域名/`，用原有管理员账号登录。首次登录后在「设置 › 打印中心 › 抬头设置」确认「服务器扫码网址前缀」为 `https://你的域名`（或调用 `save_app_settings` 把 `qr_base_url` 设为该域名），这样打印单据上的二维码会指向公网 HTTPS 地址。

## 8. 每日自动备份

```bash
sudo chmod +x /srv/daju/app/deploy/backup.sh
sudo crontab -e
```

加入一行（每天 03:05 备份，保留最近 30 份）：

```cron
5 3 * * * sudo -u daju /srv/daju/app/deploy/backup.sh >> /var/log/daju-backup.log 2>&1
```

备份文件在 `/srv/daju/backups/inventory-YYYYMMDD-HHMMSS.sqlite3`，建议再定期下载到异地保存。

## 9. 手机 App 与账号

1. 在电脑网页「管理 › 账户管理」创建账号并选择角色：
   - **管理员**：电脑端全部功能 + 审核过账 + 可在 App 上审核；
   - **普通成员**：电脑端全部业务功能（与原来一致）；
   - **经理**：安卓 App 看售价、查库存、开单/编辑并提交待审核，不能审核过账；
   - **顾客**：安卓 App 只看库存（无价格），可扫码看价。
2. 安卓手机安装 `app-release.apk`（可放到 `/srv/daju/app/web/download/daju.apk` 后通过 `https://你的域名/download/daju.apk` 分发）。
3. 打开 App，服务器地址填 `https://你的域名`，用对应账号登录。

## 10. 升级程序

```bash
# 本地重新上传代码后（不要带 data/）
sudo systemctl restart daju
```

数据库结构升级在启动时自动完成；升级前先执行一次 `/srv/daju/app/deploy/backup.sh`。

## 11. 安全注意事项

- 只开放 80/443；`127.0.0.1:8765` 不要暴露公网，避免绕过 HTTPS 明文传输密码和会话。
- 必须使用 HTTPS 域名；服务端通过 `X-Forwarded-Proto` / `DAJU_PUBLIC_HTTPS=1` 自动给会话 Cookie 加 `Secure`。
- App 登录使用 `Authorization: Bearer <token>`（与网页 Cookie 同一套会话表，7 天滑动续期、改密/停用立即失效）。
- 经理/顾客账号在服务端只能调用 `/api/m/*` 中允许的接口，无法通过接口拿到进价或修改库存；顾客响应不含任何价格字段。
- 不要把含真实经营数据的账本提交到公开代码仓库；`/srv/daju/data` 权限保持 `600`（仅 `daju` 用户可读）。
- 现有 AI/MCP 功能仍只适合管理员/普通成员使用，请勿把 API Key 写进代码仓库。
