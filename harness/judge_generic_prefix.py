#!/usr/bin/env python3
"""泛词判定：节点名是否出现在**任何**说话人前缀里（子串匹配）。

## 为什么用「出现在前缀里」而不是「精确等于前缀」

实测两种偏差：
- `kk` 说话时前缀是 `kk（周末不在）` —— 精确相等失败
- `乌角鲨` 说话时前缀是 `乌角鲨邀请您加入大群` —— 精确相等失败

但它们**都出现在前缀里**，所以子串匹配能捞回来。

## 泛词的特征

`图片`/`动画表情`/`聊天记录`/`有人`/`表情`/`视频`/`群消息`/`东西`/`照片`
**从不出现在任何说话人前缀里** —— 它们不是人，是描述词。

`海嗣` 也从不说话 —— 它是**头衔**（「获得群主授予的海嗣头衔」），
按用户定义正是「事件的某个不确定属性」。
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

con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
prefixes: list[str] = []
for (text,) in con.execute(
        "SELECT text FROM raw_quote WHERE namespace=?", (NS,)):
    sp = parse_speaker(text)
    if sp:
        prefixes.append(sp)
con.close()
print(f"说话人前缀：{len(prefixes)} 条（去重前）\n")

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


def appears_in_prefix(name: str) -> tuple[bool, str]:
    """名字是否作为子串出现在某个说话人前缀里。"""
    for p in prefixes:
        if name in p:
            return True, p
    return False, ""


print(f"{'名字':<24}{'图度数':>7}  {'判定':<18}样例前缀")
print("-" * 76)
real, generic = [], []
for name, deg in CANDIDATES:
    ok, sample = appears_in_prefix(name)
    tag = "✓ 真人" if ok else "✗ 泛词"
    print(f"{name:<24}{deg:>7}  {tag:<18}{sample[:22]}")
    (real if ok else generic).append((name, deg))

print(f"\n=== 结果 ===")
print(f"  真人 {len(real)}：{[n for n, _ in real]}")
print(f"  泛词 {len(generic)}：{[n for n, _ in generic]}")
