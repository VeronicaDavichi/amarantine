#!/usr/bin/env python3
"""验证：规则层 `label_by_rules` 能抽出 actions（不必调 LLM）？

## 为什么先验证这个

「重跑抽取拿 actions」听起来要调 3964 次 LLM —— 几小时 + 花钱。

但 `label_by_rules` 是纯规则，**也能抽 actions**（`labels.actions`）。
如果它的质量够，就用它，不用 LLM。

## 要看的

1. 规则层抽出的 actions 覆盖多少卡
2. subject / patient 的填充率
3. 抽取质量抽样
"""
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary, label_by_rules
from memory.services.local_paths import load_settings_from_project

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()
bootstrap_dictionary(NS, s)

# 真实摘要样本（从之前的调查里取的形态）
SAMPLES = [
    "凉橙提醒🐟不许说脏话",
    "星落落说明音频包括翻唱和原唱，并提到前面的let me go部分",
    "张三决定项目A延期到六月",
    "棉棉说久倾倾不服自己并问羽生是否也是",
    "乌角鲨询问北瑀多久没吃东西，北瑀承认没吃早饭和晚饭",
    "便携式🦆🍗夸小鲸鱼超级可爱，小鲸鱼回应说尾巴都翘起来了",
    "大肥让往汐去调教",
    "004自称是管理，要求所有人去看他的新视频",
    "塔子兔发了一张图片",
    "凉橙发了一张图片，并称画得比本人好看",
]

print("=== 规则层抽 actions 的样例 ===")
has_action = 0
has_subject = 0
has_patient = 0
for text in SAMPLES:
    labels = label_by_rules(text)
    acts = list(getattr(labels, "actions", []) or [])
    print(f"\n  {text[:44]}")
    if not acts:
        print("    （无 action）")
        continue
    has_action += 1
    for a in acts:
        sub = getattr(a, "subject", None)
        pat = getattr(a, "patient", None)
        if sub:
            has_subject += 1
        if pat:
            has_patient += 1
        print(f"    verb={a.verb!r:<10} subject={sub!r:<12} "
              f"patient={pat!r:<12} primary={a.primary}")

print(f"\n=== 统计（{len(SAMPLES)} 条样本）===")
print(f"  有 action 的：{has_action}/{len(SAMPLES)}")
print(f"  有 subject 的 action：{has_subject}")
print(f"  有 patient 的 action：{has_patient}")

print("\n=== 结论 ===")
if has_action == 0:
    print("  ✗ 规则层抽不出 action —— 必须用 LLM")
elif has_subject == 0:
    print("  ⚠ 规则层能抽 action 但**没有 subject** ——")
    print("     主格/宾格都建不出来，等于白跑")
    print("     → 需要 LLM（它在提示词里已经要求给 subject）")
else:
    print(f"  ✓ 规则层能抽 {has_action}/{len(SAMPLES)}，"
          f"subject {has_subject} / patient {has_patient}")
    print("     → 可以用规则层回填，不必调 LLM")
