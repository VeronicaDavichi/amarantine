#!/usr/bin/env python3
"""用「是否说过话」判定真人 vs 泛词（项目自己的前缀解析机制）。

## 为什么这是对的信号

`parse_speaker` 从原文 `xxx：` 前缀拿说话人（spec 069 A 验证：
552 个说话人 100% 完整，比 jieba 强得多）。

**真人一定说过话**（他在群里发过言）。
**泛词不会** —— 「图片」「动画表情」「聊天记录」「有人」永远不是说话人。

这比「名册」可靠（名册过时），比 `_judge_name` 可靠（它判不出泛词）。

## 要验

高频 Person 里，哪些在说话人表里、哪些不在。
"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.speaker import parse_speaker
from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()

# 1) 从原文抽全部说话人
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute("SELECT text FROM raw_quote WHERE namespace=?", (NS,))
speakers: dict[str, int] = {}
for (text,) in rows:
    sp = parse_speaker(text)
    if sp:
        speakers[sp] = speakers.get(sp, 0) + 1
con.close()
print(f"原文说话人：{len(speakers)} 个（共 {sum(speakers.values())} 条发言）\n")

CANDIDATES = [
    ("图片", 411), ("乌角鲨", 202), ("kk", 191), ("重", 178),
    ("运营", 177), ("群友", 160), ("动画表情", 144), ("海嗣", 137),
    ("聊天记录", 112), ("有人", 110), ("胖吉小猫活力满满版", 75),
    ("周瑞智", 73), ("凉橙", 67), ("往汐（北瑀家的鱼）", 65),
    ("往汐", 64), ("北瑀", 61), ("谁给人取名叫猛虎嘉年华啊", 61),
    ("日月", 58), ("茉莉雨", 58), ("好好小谕", 51),
    ("表情", 47), ("棉棉", 47), ("時間長就習惯了", 44), ("睦头", 42),
    ("视频", 40), ("群消息", 35), ("东西", 30), ("照片", 28),
]

print(f"{'名字':<24}{'图度数':>7}{'发言数':>7}  判定")
print("-" * 60)
real, generic = [], []
for name, deg in CANDIDATES:
    spoke = speakers.get(name, 0)
    is_real = spoke > 0
    print(f"{name:<24}{deg:>7}{spoke:>7}  "
          f"{'✓ 真人（说过话）' if is_real else '✗ 泛词（从未发言）'}")
    (real if is_real else generic).append((name, deg, spoke))

print(f"\n=== 结果 ===")
print(f"  真人 {len(real)} 个：{[n for n, _, _ in real]}")
print(f"  泛词 {len(generic)} 个：{[n for n, _, _ in generic]}")

print(f"\n=== 完整泛词判定（全库 Person，从未发言且度数≥10）===")
