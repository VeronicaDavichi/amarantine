#!/usr/bin/env python3
"""回填 848 张卡的 emotion_intensity + importance（spec 065 复核）。

## 为什么可以回填

抽样 20 张缺失的卡，用现在的 labeler 重打标 **20/20 全部 > 0**（0.1~0.6）
→ 它们当时是**打标失败**，不是真的平静。失败的原因已经修掉
（`.env` 的 LLM 端点曾指向已死的 3001，8799 已重启到可用的 3101）。

## 改哪两个字段

| 字段 | 新值 |
|---|---|
| `emotion_intensity` | LLM 重打标结果（0–1） |
| `importance` | `0.5 + EMOTION_BOOST × emotion`，上限 1.0 |

`EMOTION_BOOST` 从配置读（默认 0.1），与 `guards.py` 的公式一致。
实测印证：emotion 0.2 → importance 0.52（0.5 + 0.1×0.2）。

## 只改这两个字段

不碰 summary / entity_names / 向量 —— PATCH 只带这两个属性，
Weaviate 的 PATCH 是部分更新，其它字段保持不变。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    ns = args.namespace

    from memory.services.labeler import bootstrap_dictionary
    from memory.services.llm_labeler import label_emotions_batch
    from memory.services.local_paths import load_settings_from_project
    from memory.services.weaviate_store import (
        COLLECTION,
        deterministic_uuid,
    )

    s = load_settings_from_project()
    bootstrap_dictionary(ns, s)
    base = str(s.WEAVIATE_URL).rstrip("/")
    boost = float(getattr(s, "EMOTION_BOOST", 0.1))

    class _Http:
        def __init__(self):
            import httpx
            self.c = httpx.Client(timeout=60.0)

        def patch(self, url, **kw):
            return self.c.patch(url, **kw)

    http = _Http()

    def gql(q):
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=300).read())

    # 1) 找出缺 emotion 的卡
    cards: list[dict] = []
    offset = 0
    while True:
        q = ('{ Get { ' + COLLECTION
             + f'(where: {{path:["namespace"], operator: Equal, '
               f'valueText: "{ns}"}}, limit: 500, offset: {offset}) '
             + "{ event_id emotion_intensity summary } } }")
        d = gql(q)
        rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
        if not rows:
            break
        cards.extend(rows)
        if len(rows) < 500:
            break
        offset += 500

    missing = [c for c in cards if c.get("emotion_intensity") is None]
    if args.limit:
        missing = missing[: args.limit]
    print(f"域 {ns}：{len(cards)} 张，缺情绪 {len(missing)} 张")
    if not missing:
        print("没有要回填的")
        return 0

    # 2) 分批重打标
    done = failed = 0
    changed = []
    for i in range(0, len(missing), args.batch):
        chunk = missing[i:i + args.batch]
        texts = [str(c.get("summary") or "") for c in chunk]
        vals = label_emotions_batch(texts, s)
        if len(vals) != len(texts):
            failed += len(chunk)
            print(f"  [{i+1}-{i+len(chunk)}] 打标失败（返回 {len(vals)} 条），跳过")
            continue

        for card, emo in zip(chunk, vals):
            eid = str(card["event_id"])
            importance = min(1.0, 0.5 + boost * float(emo))
            changed.append({"event_id": eid, "emo": float(emo),
                            "imp": importance})

        if not args.apply:
            done += len(chunk)
            continue

        for card, emo in zip(chunk, vals):
            eid = str(card["event_id"])
            uid = deterministic_uuid(ns, eid)
            payload = {"properties": {
                "emotion_intensity": float(emo),
                "importance": min(1.0, 0.5 + boost * float(emo)),
            }}
            try:
                r = http.patch(f"{base}/v1/objects/{COLLECTION}/{uid}",
                               json=payload)
                if r.status_code in (200, 204):
                    done += 1
                else:
                    failed += 1
            except Exception:  # noqa: BLE001
                failed += 1
        print(f"  [{i+1}-{i+len(chunk)}] 成功 {done} 失败 {failed}")

    print(f"\n{'=== 完成' if args.apply else '=== dry-run'} ===")
    print(f"  打标成功 {done}，失败 {failed}")
    if changed:
        vals = [c["emo"] for c in changed]
        print(f"  情绪范围 {min(vals):.2f}~{max(vals):.2f}，"
              f"均值 {sum(vals)/len(vals):.3f}")
        imp = [c["imp"] for c in changed]
        print(f"  importance 范围 {min(imp):.2f}~{max(imp):.2f}，"
              f"均值 {sum(imp)/len(imp):.3f}")
    if not args.apply:
        print("\n（未加 --apply，未写入）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
