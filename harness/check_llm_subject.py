#!/usr/bin/env python3
"""测 LLM 抽取能否给出 subject（回填 actions 的前置验证）。"""
import os
import sys
import time

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import label_by_rules
from memory.services.llm_labeler import make_llm_labeler
from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()

SAMPLES = [
    "凉橙提醒🐟不许说脏话",
    "张三决定项目A延期到六月",
    "大肥让往汐去调教",
    "乌角鲨询问北瑀多久没吃东西，北瑀承认没吃早饭和晚饭",
    "塔子兔发了一张图片",
]

for base in ("http://198.51.100.1:3101", "http://198.51.100.1:3001"):
    print(f"\n=== 试 {base} ===")
    try:
        cfg = s.model_copy(update={"LLM_BASE_URL": base})
    except Exception:
        import copy

        cfg = copy.copy(s)
        object.__setattr__(cfg, "LLM_BASE_URL", base)
    try:
        labeler = make_llm_labeler(cfg)
    except Exception as exc:  # noqa: BLE001
        print(f"  工厂失败: {type(exc).__name__}: {exc}")
        continue

    ok = 0
    for text in SAMPLES:
        t0 = time.monotonic()
        try:
            rules = label_by_rules(text)
            got = labeler(text, list(rules.types))
        except Exception as exc:  # noqa: BLE001
            print(f"  {text[:24]:<26}✗ {type(exc).__name__}: {str(exc)[:50]}")
            continue
        ms = (time.monotonic() - t0) * 1000
        if got is None:
            print(f"  {text[:24]:<26}✗ None ({ms:.0f}ms)")
            continue
        acts = list(getattr(got, "actions", []) or [])
        subs = [getattr(a, "subject", None) for a in acts]
        has_sub = [s for s in subs if s]
        ok += 1 if has_sub else 0
        print(f"  {text[:24]:<26}{len(acts)} action, subject={has_sub} "
              f"({ms:.0f}ms)")
    print(f"  → {ok}/{len(SAMPLES)} 条抽到了 subject")
    if ok:
        print(f"  ✓ {base} 可用")
        break
