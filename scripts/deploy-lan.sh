#!/usr/bin/env bash
# LAN 部署脚本（评审 P1-5：入库；P1-10：自带保护措施）。
#
# 用法（在服务器上，仓库根目录）：
#   bash scripts/deploy-lan.sh            # 正常部署
#   bash scripts/deploy-lan.sh --dry-run  # 只打印将执行的步骤，不落任何变更
#
# 保护措施：
#   1. 部署前自动备份 SQLite 数据库（backups/db-<时间戳>.sqlite3，保留最近 5 份）；
#   2. 部署后逐页健康检查（首页/登录页/课程列表，任何 5xx 或连接失败即视为失败）；
#   3. 健康检查失败自动回滚：数据库恢复备份 + 代码回到部署前 commit；
#   4. 记录部署前 commit，任何一步失败即退出并给出恢复指引。
#
# 依赖：systemctl 重启服务需要本机 sudo NOPASSWD（或把本脚本交给有权限的
# 账号运行）；如服务名不同，请按部署环境修改下方 UNIT_* 变量。

set -euo pipefail

cd "$(dirname "$0")/.."

UNIT_WEB="${TEACHINGSPACE_WEB_UNIT:-teaching-space-gunicorn}"
UNIT_CELERY="${TEACHINGSPACE_CELERY_UNIT:-teaching-space-celery}"
BASE_URL="${TEACHINGSPACE_BASE_URL:-http://127.0.0.1:8000}"
KEEP_BACKUPS=5

DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

say() { echo "[deploy-lan] $*"; }
run() {
    say "运行: $*"
    [ "$DRY_RUN" -eq 1 ] && return 0
    "$@"
}

# 0) 部署前状态快照
OLD_COMMIT=$(git rev-parse HEAD)
BACKUP=""
if [ -f db.sqlite3 ]; then
    mkdir -p backups
    BACKUP="backups/db-$(date +%Y%m%d-%H%M%S).sqlite3"
    say "备份数据库 -> $BACKUP"
    [ "$DRY_RUN" -eq 1 ] || cp db.sqlite3 "$BACKUP"
    # 只保留最近 KEEP_BACKUPS 份
    [ "$DRY_RUN" -eq 1 ] || ls -1t backups/db-*.sqlite3 2>/dev/null \
        | tail -n +$((KEEP_BACKUPS + 1)) | xargs -r rm -f
fi

rollback() {
    say "!! 部署失败，执行回滚"
    if [ -n "$BACKUP" ] && [ -f "$BACKUP" ]; then
        say "恢复数据库: $BACKUP"
        [ "$DRY_RUN" -eq 1 ] || cp "$BACKUP" db.sqlite3
    fi
    if [ "$(git rev-parse HEAD)" != "$OLD_COMMIT" ]; then
        say "代码回退到 $OLD_COMMIT"
        [ "$DRY_RUN" -eq 1 ] || git reset --hard "$OLD_COMMIT"
    fi
    say "重启服务…"
    [ "$DRY_RUN" -eq 1 ] || sudo systemctl restart "$UNIT_WEB" || true
    [ "$DRY_RUN" -eq 1 ] || sudo systemctl restart "$UNIT_CELERY" || true
    exit 1
}

[ "$DRY_RUN" -eq 1 ] && say "** 试运行模式：只打印步骤，不做任何变更 **"

# 1) 代码
run git pull --ff-only

# 2) 迁移
run python manage.py migrate --settings=config.settings.lan

# 3) 静态文件
run python manage.py collectstatic --noinput --settings=config.settings.lan

# 4) 重启服务
say "重启服务: $UNIT_WEB / $UNIT_CELERY（需本机 sudo NOPASSWD，见脚本头注释）"
[ "$DRY_RUN" -eq 1 ] || sudo systemctl restart "$UNIT_WEB"
[ "$DRY_RUN" -eq 1 ] || sudo systemctl restart "$UNIT_CELERY"

# 5) 健康检查：逐页 GET，5xx 或连接失败即回滚
if [ "$DRY_RUN" -eq 1 ]; then
    say "健康检查（跳过，试运行）"
else
    sleep 3   # 等服务起来
    FAIL=0
    for path in / /accounts/login/ /learning/courses/; do
        code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "$BASE_URL$path" || echo 000)
        say "健康检查 $path -> $code"
        case "$code" in
            5??|000) FAIL=1 ;;
        esac
    done
    if [ "$FAIL" -eq 1 ]; then
        say "!! 健康检查失败（出现 5xx 或连接失败），回滚"
        rollback
    fi
fi

say "部署完成（commit $(git rev-parse --short HEAD)）。"
