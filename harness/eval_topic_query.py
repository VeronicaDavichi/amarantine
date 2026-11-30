#!/usr/bin/env python3
"""第三类基准集：主题/相关性提问（spec 063）。

## 为什么需要它

前两个基准集都有「明确指向」：

| 基准集 | query 形态 | 用户心里想的是 |
|---|---|---|
| 句子级原话 | 「上厕所不冲厕所」（原话片段） | 「我记得有这句话」 |
| 人名中心 | 「关于海嗣的事」 | 「关于这个人」 |

但真实对话里更常见的是**模糊的相关性提问**：

- 「关于 token 的事」—— 主题，不是人
- 「上个月 AI 那边怎么样」—— 时间 + 主题
- 「最近有什么重要的事」—— **没有任何指向**
- 「上次说的那个怎么样了」—— 纯指代

前两类能自动评测（有 ground truth），后两类**没有**。
本脚本做能自动评测的那部分，并如实标注不能自动测的范围。

## 口径

- 主题 = 图上非 Person 的 Entity（`entity_names` 里有、且不是人）
- 目标卡 = `entity_names` 含该主题的卡
- 指标：precision@k（返回里几分之几真的提到它）
       + recall@k（提到它的事找回多少）
- **不做 hit@k**：主题型查询里「返回里有一条相关」门槛太松
  （人名基准集已经踩过这个坑：目标集 185 张时 hit@1 恒为 1）

## 用法

    python3 harness/eval_topic_query.py --namespace qq-10000000001-v2
    python3 harness/eval_topic_query.py --namespace ... --min-cards 8 --top 10
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")


def main() -> int:
    ap = argparse.ArgumentParser(description="主题/相关性提问基准集")
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--min-cards", type=int, default=8)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--max-targets", type=int, default=200)
    args = ap.parse_args()

    from memory.services.local_paths import load_settings_from_project
    from memory.services.recall import recall

    settings = load_settings_from_project()
    ns = args.namespace
    base = str(settings.WEAVIATE_URL).rstrip("/")

    def gql(q: str) -> dict:
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=300).read())

    # 1) 拉卡 + entity_names
    cards: list[dict] = []
    offset = 0
    while True:
        d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
                'valueText: "' + ns + '"}, limit: 500, offset: ' + str(offset) + ') '
                '{ event_id entity_names } } }')
        rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
        if not rows:
            break
        cards.extend(rows)
        if len(rows) < 500:
            break
        offset += 500
    print(f"卡片 {len(cards)} 张")

    # 2) 主题候选 = entity_names 里频次够高、且不像人名的
    freq: Counter[str] = Counter()
    by_name: dict[str, list[str]] = {}
    for c in cards:
        for n in c.get("entity_names") or []:
            name = str(n or "").strip()
            if not name:
                continue
            freq[name] += 1
            by_name.setdefault(name, []).append(c["event_id"])

    # 人名过滤：已知的人名会被人名基准集覆盖，这里只挑「像主题的」
    from memory.services.identity import KIND_PERSON, classify_identity_name

    topics: list[tuple[str, list[str]]] = []
    for name, n in freq.most_common():
        if n < args.min_cards:
            break
        if classify_identity_name(name)[0] == KIND_PERSON:
            continue          # 是人名 → 归人名基准集
        if not (2 <= len(name) <= 12):
            continue
        ids = list(dict.fromkeys(by_name[name]))[: args.max_targets]
        topics.append((name, ids))
        if len(topics) >= args.top:
            break

    if not topics:
        print(f"✗ 没有合格主题（--min-cards {args.min_cards}）")
        return 1

    print(f"\n挑 {len(topics)} 个主题（卡数 ≥{args.min_cards}，非人名）：")
    for name, ids in topics:
        print(f"  {name:<16}{len(ids):>5} 张卡")

    # 3) 三类问法
    TEMPLATES = [
        ("直接", "关于{name}的事"),
        ("问状态", "{name}怎么样"),
        ("问是否提过", "有没有提到过{name}"),
    ]

    print(f"\n{'query':<24}{'返回':>5}{'相关':>5}{'P':>6}{'R':>6}")
    print("-" * 54)
    per_type: dict[str, list[tuple[float, float]]] = {}
    for name, targets in topics:
        tset = set(targets)
        for tag, tpl in TEMPLATES:
            q = tpl.format(name=name)
            res = recall(q, namespace=ns, settings=settings)
            ids = [m.get("event_id") for m in (res.materials or [])]
            rel = [e for e in ids if e in tset]
            p = len(rel) / max(1, len(ids))
            r = len(rel) / max(1, len(tset))
            per_type.setdefault(tag, []).append((p, r))
            print(f"{q[:22]:<24}{len(ids):>5}{len(rel):>5}{p:>6.2f}{r:>6.2f}")

    print(f"\n=== 按问法汇总 ===")
    print(f"{'问法':<12}{'P 平均':>8}{'R 平均':>8}{'样本':>6}")
    for tag, vals in per_type.items():
        p = sum(x[0] for x in vals) / len(vals)
        r = sum(x[1] for x in vals) / len(vals)
        print(f"{tag:<12}{p:>8.3f}{r:>8.3f}{len(vals):>6}")

    allp = [x[0] for v in per_type.values() for x in v]
    allr = [x[1] for v in per_type.values() for x in v]
    print(f"\n总体：precision {sum(allp)/len(allp):.3f} / "
          f"recall {sum(allr)/len(allr):.3f}")

    print("\n**测不了的**：")
    print("  「最近有什么重要的事」「上次说的那个」这类**无明确指向**的提问")
    print("  没有 ground truth（谁也不知道用户心里指的是哪件事），")
    print("  只能人工看返回质量，不能算 P/R。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
