#!/usr/bin/env python3
"""在「无外部服务」条件下跑测试 —— 复现 CI 环境，验证 skip 真的生效。

## 为什么必须这么做

本地这些测试全过，是因为本机有 Weaviate / embedding。
但 **CI 里没有** —— 本地绿 ≠ CI 绿，这正是这次 6 连红的根因。

所以验证方式是把依赖指向一个**必然连不上的地址**，
然后看那 14 条是 skip 还是 fail。
"""
import os
import subprocess
import sys

BACK = "/mnt/e/PycharmProjects/amarantine/back_end"

# 指向黑洞地址：连接必然失败（CI 的体验）
ENV = {
    **os.environ,
    "WEAVIATE_URL": "http://127.0.0.1:19999",
    "EMBEDDING_BASE_URL": "http://127.0.0.1:19998",
    "NEO4J_URI": "bolt://127.0.0.1:19997",
    "RERANK_BASE_URL": "http://127.0.0.1:19996",
    "PYTHONIOENCODING": "utf-8",
}

TARGETS = [
    "tests/test_071_actant_coverage.py",
    "tests/test_075_need_detail.py",
    "tests/test_068_commit_review.py",
    "tests/test_time_confidence.py",
]

cmd = [f"{BACK}/.venv-linux/bin/python3", "-m", "pytest",
       *TARGETS, "-q", "--no-header", "-p", "no:cacheprovider"]
r = subprocess.run(cmd, cwd=BACK, env=ENV, capture_output=True, text=True,
                   timeout=600)
out = (r.stdout or "") + (r.stderr or "")
print(out[-2200:])
print("=" * 60)
print("退出码:", r.returncode)
print("期望：passed 或 skipped 占多数，且没有 failed")
