#!/usr/bin/env bash
# 每日在线备份 SQLite 账本（使用 SQLite backup API，服务运行中也可安全执行）。
# 安装：chmod +x /srv/daju/app/deploy/backup.sh
# crontab：5 3 * * * /srv/daju/app/deploy/backup.sh >> /var/log/daju-backup.log 2>&1
set -euo pipefail

DB="${DAJU_DB:-/srv/daju/data/inventory.sqlite3}"
DEST="${DAJU_BACKUP_DIR:-/srv/daju/backups}"
KEEP="${DAJU_BACKUP_KEEP:-30}"
mkdir -p "$DEST"

ts="$(date +%Y%m%d-%H%M%S)"
out="$DEST/inventory-$ts.sqlite3"

python3 - "$DB" "$out" <<'PY'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
dst = sqlite3.connect(dst_path)
try:
    src.backup(dst)
    check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise SystemExit(f"备份校验失败: {check}")
finally:
    dst.close()
    src.close()
print(f"backup ok -> {dst_path}")
PY

find "$DEST" -maxdepth 1 -name 'inventory-*.sqlite3' -type f -printf '%T@ %p\n' \
  | sort -nr | awk -v keep="$KEEP" 'NR > keep {print $2}' | xargs -r rm -f
