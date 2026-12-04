#!/usr/bin/env python3
"""CI 门禁：断言「无外部服务时，测试必须 skip 而不是 fail」。

## 为什么需要这个

本轮连续 6 次推送 CI 全红，根因都是同一类：**集成测试在无依赖环境里 fail 了**。
而问题在于**本地跑不出这个错** —— 本机有 Weaviate / embedding，
测试全绿；CI 里没有，就红。本地绿 ≠ CI 绿。

这个脚本把「离线环境」变成可本地复现的门禁，并接进 CI，
让同类问题在**推送之前**就暴露。

## 判据

把依赖地址指向黑洞端口（连接必然拒绝），跑全部测试：

- 出现在失败列表 → 退出 1（说明有测试没做「无依赖」的守卫）
- 全 passed / skipped → 退出 0

**注意**：这个脚本验证的是「不红」，不是「测了」。
真有依赖时的完整验证由正常那次 `pytest` 负责（本地/带服务环境）。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import pathlib

BACK = pathlib.Path(__file__).resolve().parents[1] / "back_end"

#: 指向必然连不上的端口 —— 模拟 CI（无 Weaviate / embedding / Neo4j）
OFFLINE_ENV = {
    "WEAVIATE_URL": "http://127.0.0.1:19999",
    "EMBEDDING_BASE_URL": "http://127.0.0.1:19998",
    "NEO4J_URI": "bolt://127.0.0.1:19997",
    "RERANK_BASE_URL": "http://127.0.0.1:19996",
    "PYTHONIOENCODING": "utf-8",
}


def main() -> int:
    env = {**os.environ, **OFFLINE_ENV}
    python = sys.executable
    # 用 back_end 自己的 venv（CI 里是 `uv run pytest`，路径不同）
    cand = BACK / ".venv-linux" / "bin" / "python3"
    if cand.exists():
        python = str(cand)

    print(f"用 {python} 在离线配置下跑全量测试…")
    r = subprocess.run(
        [python, "-m", "pytest", "-q", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=str(BACK), env=env, capture_output=True, text=True, timeout=1800,
    )
    out = (r.stdout or "") + (r.stderr or "")

    # 提取失败列表
    failed = re.findall(r"^FAILED (\S+)", out, re.M)
    m = re.search(r"(\d+) passed(?:, (\d+) skipped)?(?:, (\d+) failed)?", out)
    summary = m.group(0) if m else "（没解析到汇总行）"

    print(f"汇总：{summary}")
    if failed:
        print(f"\n✗ 有 {len(failed)} 条测试在**无外部服务**时失败：")
        for f in failed[:20]:
            print(f"  - {f}")
        print("\n这些测试需要加「依赖不可用 → skip」的守卫，"
              "否则 CI 会红，而本地永远复现不了。")
        return 1

    print("\n✓ 无外部服务时没有失败（该 skip 的都 skip 了）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
