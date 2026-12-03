#!/usr/bin/env python3
"""人工复核清单：把「称呼 → 引用回应」候选和全部可扫样本摆出来（spec 080）。

## 为什么不给 LLM 判

实测候选只有 3 条，人工扫一眼比让模型判更可靠。本脚本只读，不写库。
"""
from __future__ import annotations

import json
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.alias_from_reply import (  # noqa: E402
    MAX_QUOTED_LEN,
    _body,
    collect_evidence,
    extract_vocative,
)

FILES = [
    "/tmp/full485.json", "/tmp/full718681618.json", "/tmp/full851929283.json",
    "/tmp/full860617936.json", "/tmp/full876081394.json",
    "/tmp/full1029509055.json",
]

# 用户已知的昵称（用于在样本里主动搜索）
KNOWN = ["苏联球", "希云", "乌角鲨", "薇落妮卡", "Veronica", "Вероника",
         "Bérénice", "Berenice", "鱼鱼"]

msgs: list[dict] = []
seen: set[str] = set()
for f in FILES:
    try:
        raw = open(f, encoding="utf-8").read()
        data = json.loads(raw[raw.index("{"):])
    except Exception:  # noqa: BLE001
        continue
    for m in data.get("messages") or []:
        mid = m.get("msg_id") or m.get("msgId")
        if mid and str(mid) in seen:
            continue
        if mid:
            seen.add(str(mid))
        if "msg_id" not in m and mid:
            m["msg_id"] = str(mid)
        msgs.append(m)

print(f"合并消息 {len(msgs)} 条")
replies = [m for m in msgs if m.get("reply_to")]
print(f"带引用 {len(replies)} 条")

by_id = {str(m.get("msg_id")): m for m in msgs if m.get("msg_id")}

# ---------- 1. 已知昵称在被引用的文本里出现过吗 ----------
print()
print("=" * 78)
print("1) 你已知的昵称，在被引用的原文里出现过吗")
print("=" * 78)
found_any = False
for kw in KNOWN:
    hits = [m for m in replies
            if kw in str(m.get("reply_summary") or "")]
    if hits:
        found_any = True
        print(f"  「{kw}」命中 {len(hits)} 条：")
        for m in hits[:4]:
            print(f"    {str(m.get('ts'))[:16]}  引用文本="
                  f"{str(m.get('reply_summary'))[:44]!r}")
            print(f"        回应者={m.get('sender')!r}")
    else:
        print(f"  「{kw}」命中 0 条")
if not found_any:
    print("  （一个都没有 —— 说明这些昵称在这批语料里没被引用过）")

# ---------- 2. 规则命中的候选 ----------
ev = collect_evidence(msgs)
print()
print("=" * 78)
print(f"2) 规则命中（称呼 + 引用回应）：{len(ev)} 条")
print("=" * 78)
for e in ev:
    print(f"  称呼={e.alias!r}  →  回应者={e.canonical!r}")
    print(f"    被引用的原话：{e.quoted_text[:70]!r}")
    print(f"    回应者说的：{_body(str(next((m.get('text') for m in msgs if str(m.get('msg_id')) == next((x.get('msg_id') for x in msgs if x.get('alias') == e.alias), '')), '')))[:50]!r}")

# ---------- 3. 全部短引用文本（人工扫） ----------
print()
print("=" * 78)
print(f"3) 全部 ≤{MAX_QUOTED_LEN} 字的被引用原文（供人工扫，去重）")
print("=" * 78)
shorts: dict[str, int] = {}
for m in replies:
    q = _body(str(m.get("reply_summary") or "")).strip()
    if not q or len(q) > MAX_QUOTED_LEN:
        continue
    shorts[q] = shorts.get(q, 0) + 1
print(f"  共 {len(shorts)} 条不同的短引用：")
for q, n in sorted(shorts.items(), key=lambda kv: -kv[1]):
    v = extract_vocative(q)
    mark = f"  ← 规则命中 {v!r}" if v else ""
    print(f"    ×{n}  {q!r}{mark}")
