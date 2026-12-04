#!/usr/bin/env bash
# 在本地**复现 CI 的每一步**（推送前跑一遍，避免又红）。
#
# ## 为什么要这个
#
# 本轮连续 6 次推送 CI 全红，根因都是「本地绿、CI 红」：
# 集成测试在无 Weaviate/embedding 的 CI 里 fail，而本机有服务、永远复现不了。
#
# 这个脚本按 .github/workflows/ci.yml 的顺序逐步跑，**断言每步退出码**，
# 任何一步非 0 立即停止并指出是哪一步。
#
# 用法：bash harness/ci-local.sh
set -uo pipefail

cd "$(dirname "$0")/.."

PY="back_end/.venv-linux/bin/python3"
if [[ ! -x "$PY" ]]; then
  PY="python3"
fi

FAILED=""
step() {
  local name="$1"; shift
  echo
  echo "=============================================================="
  echo "▶ $name"
  echo "=============================================================="
  if "$@"; then
    echo "  ✓ $name"
  else
    echo "  ✗ $name（退出码 $?）"
    FAILED="$FAILED\n  - $name"
  fi
}

# ---- 与 ci.yml 的 test job 对齐 ----
# 用绝对路径，避免在 `bash -c` 里 `$PWD` 已被 cd 改写导致拼错
ABS_PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")"
step "单元测试" bash -c "cd back_end && PYTHONIOENCODING=utf-8 '$ABS_PY' -m pytest -q"

step "无外部服务时不失败" bash -c "PYTHONIOENCODING=utf-8 $PY harness/check_offline_skips.py"

step "spec 骨架" "$PY" harness/check_spec.py

step "文档与代码一致" "$PY" harness/check_guide.py

step "文档里的 harness 命令都真实存在" "$PY" harness/check_doc_cmds.py

# ---- 与 ci.yml 的 privacy job 对齐 ----
step "工作区敏感串扫描" "$PY" harness/scrub_privacy.py --check

echo
echo "=============================================================="
if [[ -n "$FAILED" ]]; then
  echo "✗ 有步骤失败："
  echo -e "$FAILED"
  exit 1
fi
echo "✓ 全部步骤通过 —— 与 CI 的检查项一致"
