#!/usr/bin/env python3
"""人名中心基准集：验证「关于某人」这类查询的召回质量。

## 为什么需要第二个基准集

现有 `eval_recall.py` 的 query 是**句子级原话**（从 raw_quote 清洗），
答案卡是「这句话建出来的那张卡」。它测的是「我记得原话，能找回吗」。

但真实用法还有另一类：**人名中心查询**
——「关于小张的事」「小张最近怎么样」「小张说过什么」。
这类 query 里**不含任何原话措辞**，只含一个人名。

实测（60 句子级 query）：vector / bm25 / raw_text 三路各 100% 有候选，
图通道只有 10%。所以图重建的价值在旧基准集上完全被掩盖。

## 口径（避免循环论证）

- **query 只用人名 + 通用疑问词**，不用卡摘要里的任何其他词
- 人名来自**图的 Person 节点**（实体，不是摘要措辞）—— 合规
- 目标卡 = `(e)-[:INVOLVES]->(该人)` 的所有卡
- 命中判定：返回的 top-k 材料里**至少有一条**在目标集里

## 过滤误抽

图里有明显误抽（`张图`=「这张图」、`大肥`=「大肥鱼」截断、
`乌角鲨称` 粘连）。用三条启发式挡掉：
- 长度 < 2 或 > 6
- 含「图」「称」「说」这类动作/指代字结尾
- 是纯功能词

## 用法

    python3 harness/eval_person_query.py --namespace qq-10000000001-v2
    python3 harness/eval_person_query.py --namespace ... --min-cards 5 --top 20
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")


def main() -> int:
    ap = argparse.ArgumentParser(description="人名中心基准集（spec 057 配套）")
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--min-cards", type=int, default=5,
                    help="只挑卡数 ≥ 此值的人（太少则 hit@k 没区分度）")
    ap.add_argument("--top", type=int, default=15, help="最多挑几个人")
    ap.add_argument("--max-targets", type=int, default=200,
                    help="目标卡上限（避免某人 185 张卡把分母撑爆）")
    args = ap.parse_args()

    from memory.services.local_paths import load_settings_from_project
    from memory.services.recall import recall

    settings = load_settings_from_project()
    ns = args.namespace
    NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
    auth = "Basic " + __import__("base64").b64encode(
        f"{settings.NEO4J_USER}:{settings.NEO4J_PASSWORD}".encode()).decode()

    def cy(q, params=None):
        stmt = {"statement": q}
        if params:
            stmt["parameters"] = params
        req = urllib.request.Request(
            NEO, data=json.dumps({"statements": [stmt]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": auth})
        d = json.loads(urllib.request.urlopen(req, timeout=180).read())
        if d.get("errors"):
            raise SystemExit(str(d["errors"])[:300])
        return d["results"][0]["data"]

    # ---------- 1) 取人 + 他们的卡 ----------
    rows = cy("""
    MATCH (p:Person {namespace: $ns})<-[:INVOLVES]-(e:Event {namespace: $ns})
    WITH p.name AS name, collect(DISTINCT e.event_id) AS ids
    WHERE size(ids) >= $min
    RETURN name, ids ORDER BY size(ids) DESC
    """, {"ns": ns, "min": args.min_cards})

    # 误抽过滤
    BAD_TAIL = ("图", "称", "说", "道", "了", "的", "是")
    BAD_EXACT = {"东西", "QQ", "AI", "大肥", "小鲸", "张图"}

    people: list[tuple[str, list[str]]] = []
    for r in rows:
        name = str(r["row"][0] or "").strip()
        ids = [str(x) for x in (r["row"][1] or [])]
        if not (2 <= len(name) <= 6):
            continue
        if name in BAD_EXACT:
            continue
        if any(name.endswith(t) for t in BAD_TAIL):
            continue
        # 必须是中文名或像人名的英文名
        if not (all("\u4e00" <= c <= "\u9fa5" for c in name) or name.isalpha()):
            continue
        people.append((name, ids[: args.max_targets]))
        if len(people) >= args.top:
            break

    if not people:
        print("✗ 没有合格的人名（检查 --min-cards）")
        return 1

    print(f"挑了 {len(people)} 个人（卡数 ≥{args.min_cards}）：")
    for name, ids in people:
        print(f"  {name:<14}{len(ids):>5} 张卡")

    # ---------- 2) 造 query + 跑召回 ----------
    TEMPLATES = [
        "关于{name}的事",
        "{name}最近怎么样",
        "{name}说过什么",
    ]

    print(f"\n{'query':<20}{'返回':>5}{'关于他':>7}{'P@k':>7}{'R@k':>7}  通道")
    print("-" * 82)
    hits = {1: 0, 5: 0, 10: 0}
    total = 0
    prec_sum = 0.0
    rec_sum = 0.0
    norm_sum = 0.0
    channel_stat: dict[str, int] = {}

    for name, targets in people:
        target_set = set(targets)
        for tpl in TEMPLATES:
            q = tpl.format(name=name)
            res = recall(q, namespace=ns, settings=settings)
            ids = [m.get("event_id") for m in (res.materials or [])]
            relevant = [e for e in ids if e in target_set]
            rank = next((i for i, e in enumerate(ids, 1) if e in target_set), None)
            tr = res.trace or {}
            ch = tr.get("channels") or {}
            for k, v in ch.items():
                if v:
                    channel_stat[k] = channel_stat.get(k, 0) + 1
            total += 1
            if rank:
                for k in hits:
                    if rank <= k:
                        hits[k] += 1
            p_at_k = len(relevant) / max(1, len(ids))
            r_at_k = len(relevant) / max(1, len(target_set))
            # 容量上限：能返回的材料条数 / 该人的卡数
            cap = min(1.0, len(ids) / max(1, len(target_set)))
            n_at_k = (r_at_k / cap) if cap > 0 else 0.0
            prec_sum += p_at_k
            rec_sum += r_at_k
            norm_sum += n_at_k
            short_ch = " ".join(f"{k}:{v}" for k, v in ch.items() if v)
            print(f"{q:<20}{len(ids):>5}{len(relevant):>7}"
                  f"{p_at_k:>7.2f}{r_at_k:>7.2f}  {short_ch[:30]}")

    print(f"\n=== 人名中心 query（{total} 条）===")
    print(f"  hit@1  {hits[1]}/{total}")
    print(f"  **precision@k 平均 {prec_sum/max(1,total):.3f}**"
          f"（返回的材料里几分之几真是关于他）")
    print(f"  **recall@k    平均 {rec_sum/max(1,total):.3f}**"
          f"（关于他的事找回了多少）")
    print(f"  **归一化 recall {norm_sum/max(1,total):.3f}**"
          f"（除掉「材料上限给不下」，检索本身尽力了没有）")
    print(f"\n通道有候选的 query 数：")
    for k in ("vector", "bm25", "raw_text", "graph"):
        n = channel_stat.get(k, 0)
        print(f"  {k:<10}{n:>4}/{total}{n/max(1,total):>8.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
