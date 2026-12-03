#!/usr/bin/env python3
"""核实 rerank 到底能不能用（用户指出容器明明在跑）。

## 我之前说过的话需要核实

我在多处把 rerank 当成「不可用 / skipped」。用户发现
`amarantine-reranker` 容器 running/healthy（8083）。

## 要查四件事

1. 容器状态与端口
2. `Settings` 里的 RERANK_* 配置指向哪
3. 直接打 rerank 端点（看它认哪个路径、返回什么）
4. 走真实 recall，看 trace 里的 rerank 究竟是 skipped 还是真的生效
"""
import json
import subprocess
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()

print("=" * 66)
print("1) 容器")
print("=" * 66)
try:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=amarantine",
         "--format", "{{.Names}}\t{{.Status}}\t{{.Ports}}"],
        capture_output=True, text=True, timeout=60).stdout
    for line in out.splitlines():
        print("  ", line)
except Exception as exc:  # noqa: BLE001
    print("  docker 不可用:", exc)

print()
print("=" * 66)
print("2) 配置")
print("=" * 66)
for key in ("RERANK_ENABLED", "RERANK_URL", "RERANK_MODEL",
            "RERANK_TIMEOUT_S", "RERANK_CANDIDATES", "RERANK_TOP_K"):
    print(f"  {key:<22}{getattr(s, key, '（无此字段）')}")

print()
print("=" * 66)
print("3) 直接打端点")
print("=" * 66)
url = str(getattr(s, "RERANK_URL", "") or "").rstrip("/")
attempts = [
    (f"{url}/rerank", {"query": "便携式在忙什么", "texts": ["便携式在筹备候潮城", "今天天气不错"], "raw_scores": True}),
    (f"{url}/v1/rerank", {"query": "便携式在忙什么", "texts": ["便携式在筹备候潮城", "今天天气不错"], "raw_scores": True}),
]
for ep, payload in attempts:
    try:
        req = urllib.request.Request(
            ep, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        body = urllib.request.urlopen(req, timeout=30).read()
        print(f"  ✓ {ep}")
        print(f"    {body[:300].decode('utf-8', 'replace')}")
        break
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ {ep} → {type(exc).__name__}: {str(exc)[:90]}")

print()
print("=" * 66)
print("4) 走真实 recall 看 trace")
print("=" * 66)
from memory.services.labeler import bootstrap_dictionary  # noqa: E402
from memory.services.recall import recall  # noqa: E402

ns = "qq-10000000001-v2"
bootstrap_dictionary(ns, s)
for nd in (True,):
    r = recall("便携式在忙什么", namespace=ns, settings=s, need_detail=nd)
    tr = r.trace or {}
    print(f"  need_detail={nd}")
    print(f"    channels={list((tr.get('channels') or {}).keys())}")
    print(f"    rerank={tr.get('rerank')}")
    print(f"    materials={len(r.materials or [])}")
