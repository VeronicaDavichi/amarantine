#!/usr/bin/env python3
"""用项目自己的 `_judge_name` 判定泛词（不另造规则）。

## 用户的定义

> 泛词不清理，它是事件的某个不确定属性，但是不从它出发构成任何关联关系

## 为什么不用「名册」判

实测名册不可靠：`胖吉小猫活力满满版`(75)、`北瑀`(61)、`茉莉雨`(58)
都是真人但不在册（旧图名单过时）。

## 用项目机制

`labeler._judge_name()` 是项目里名字判定的**唯一实现**
（`_is_clean_name` 只是它的布尔壳），已经内置：
- 代词/副词/量词开头 → 不是名字
- 「的/者/地/了/呢/吧/啊」结尾 → 不是名字
- 姓氏声明识别

直接用它判，不另写规则。
"""
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import _judge_name

# 实测的高频 Person（按度数降序）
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

print(f"{'名字':<24}{'度数':>6}  {'判为名字':<9}理由")
print("-" * 66)
generic, real = [], []
for name, deg in CANDIDATES:
    v = _judge_name(name)
    ok = bool(getattr(v, "ok", getattr(v, "is_name", False)))
    reason = str(getattr(v, "reason", "") or "")
    print(f"{name:<24}{deg:>6}  {'✓ 是' if ok else '✗ 不是':<9}{reason}")
    (real if ok else generic).append((name, deg))

print(f"\n=== 判定结果 ===")
print(f"  泛词（不用于关联）：{len(generic)} 个")
print(f"    {[n for n, _ in generic]}")
print(f"  名字（可用于关联）：{len(real)} 个")
print(f"    {[n for n, _ in real]}")
