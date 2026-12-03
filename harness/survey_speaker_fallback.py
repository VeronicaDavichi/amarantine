#!/usr/bin/env python3
"""从「卡的原文前缀」补说话人 —— 能覆盖多少空卡？

## 为什么这条路可能成

卡有 `raw_quote_ids` → 指向原文 → 原文有 `xxx：` 前缀。
前缀是**结构性信号**，不依赖 jieba 抽取（spec 069 A 已验证：
前缀解析 552 个说话人全部完整，jieba 前 40 个丢 8 个）。

## 要算

2127 张「图上完全没边」的卡：
1. 有多少张的原文里能解析出说话人
2. 这些说话人里有多少已在 Person 名单中（可直接用）
3. 有多少是**新名字**（名单里没有，需要新建 Person 节点）
"""
import os
import json
import sqlite3
import sys
import urllib.request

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
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q: str) -> dict:
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


# 已知 Person 名单
with open(f"/mnt/e/PycharmProjects/amarantine/backups/persons-{NS}.json",
          encoding="utf-8") as f:
    known = set(json.load(f)["persons"])

# 原文表：quote_id -> text
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
qid2text = {r[0]: r[1] for r in con.execute(
    "SELECT quote_id, text FROM raw_quote WHERE namespace=?", (NS,))}
con.close()
print(f"原文 {len(qid2text)} 条")

# 拉卡
cards: list[dict] = []
offset = 0
while True:
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + NS + '"}, limit: 500, offset: ' + str(offset) + ') '
            '{ event_id summary entity_names raw_quote_ids } } }')
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not rows:
        break
    cards.extend(rows)
    if len(rows) < 500:
        break
    offset += 500
print(f"卡片 {len(cards)} 张")

# 只关心 entity_names 为空的（图上没边的那批）
empty = [c for c in cards if not (c.get("entity_names") or [])]
print(f"entity_names 为空：{len(empty)} 张\n")

got_speaker = 0
known_hit = 0
new_names: dict[str, int] = {}
no_quote = 0
for c in empty:
    qids = [str(x) for x in (c.get("raw_quote_ids") or [])]
    if not qids:
        no_quote += 1
        continue
    speakers: list[str] = []
    for q in qids:
        sp = parse_speaker(qid2text.get(q, ""))
        if sp and sp not in speakers:
            speakers.append(sp)
    if not speakers:
        continue
    got_speaker += 1
    for sp in speakers:
        if sp in known:
            known_hit += 1
            break
    for sp in speakers:
        if sp not in known:
            new_names[sp] = new_names.get(sp, 0) + 1

print("=== 结果 ===")
print(f"  能从原文前缀拿到说话人：{got_speaker}"
      f"（{got_speaker/max(1,len(empty)):.1%}）")
print(f"    其中说话人已在名单里：{known_hit}")
print(f"  没有 raw_quote_ids：{no_quote}")
print(f"  拿到说话人但仍失败的：{got_speaker - known_hit}"
      f"（{got_speaker - known_hit/max(1,len(empty)):.1%}）")

print(f"\n=== 前缀解析出的新名字（名单里没有）top 15 ===")
for n, cnt in sorted(new_names.items(), key=lambda kv: -kv[1])[:15]:
    print(f"  {n:<22}{cnt} 张卡")

print("\n=== 结论 ===")
cov = got_speaker / max(1, len(empty))
if cov > 0.7:
    print(f"  ✓ 前缀能覆盖 {cov:.0%} 的空卡 —— 这是可行的兜底")
    print(f"     剩下 {1-cov:.0%} 是「原文也没有前缀」的（系统消息/图片等）")
else:
    print(f"  ⚠ 只能覆盖 {cov:.0%}")
