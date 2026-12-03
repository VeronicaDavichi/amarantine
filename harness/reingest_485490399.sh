#!/usr/bin/env bash
# 重灌 qq-485490399 到 **正确域** `qq-10000000001-v2`。
#
# 四个环境要点（都踩过，按踩的先后）：
# 1. 用 8799（源码版 admin）而不是 8765（容器镜像版）——
#    容器只挂了 data 目录，代码是旧镜像，没有 spec 076 的延伸节点。
# 2. `.env` 在 `back_end/` 下，而本脚本从仓库根跑 ——
#    `Settings(env_file=".env")` 相对 CWD 解析，读不到就报「没配 ADMIN_TOKEN」。
# 3. **`.env` 里的 LLM_BASE_URL=3001 已经不通**（实测 000）。
#    可用 relay 是 3101（带 key 返回 200）。显式覆盖，否则每片等 180 秒超时。
# 4. **`--namespace` 默认是 `qq`，不是活动域** ——
#    第一次跑漏了这个参数，把 1206 条原文/19 张卡灌进了 `qq`（已清理）。
set -u
cd /mnt/e/PycharmProjects/amarantine || exit 1

set -a
# shellcheck disable=SC1091
. back_end/.env
set +a

export LLM_BASE_URL=http://198.51.100.1:3101

PY=back_end/.venv-linux/bin/python3
BASE=http://127.0.0.1:8799
GROUP=485490399
NS=qq-10000000001-v2
WINDOW=120

echo "=== 开始 $(date '+%F %T') ==="
echo "namespace=$NS  TOKEN 长度=${#ADMIN_TOKEN}  LLM=$LLM_BASE_URL"

for d in harness/corpus/qq-bigfish harness/corpus/qq-bigfish2 \
         harness/corpus/qq-houchao harness/corpus/qq-inc \
         harness/corpus/qq-r2-bigfish harness/corpus/qq-recent-bigfish \
         harness/corpus/qq-recent2-bigfish harness/corpus/qq-recent3-bigfish \
         harness/corpus/qq-latest-test; do
  f="$d/qq-$GROUP.json"
  [ -f "$f" ] || continue
  echo "--- $d ---"
  PYTHONIOENCODING=utf-8 $PY harness/seed_qq.py \
      --corpus-dir "$d" --only $GROUP \
      --namespace "$NS" \
      --base-url "$BASE" --window $WINDOW --wait 3600 \
      2>&1 | grep -vE "Loading|Prefix|Building|Dumping" | tail -8
done
echo "=== 结束 $(date '+%F %T') ==="
