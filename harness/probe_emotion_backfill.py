#!/usr/bin/env python3
"""抽样：那 848 张没情绪标注的卡，现在重新打标会得到什么？

## 判断标准

- 如果重打标**大多 > 0** → 当时是打标失败（LLM 不可用/超时），不是真的平静
- 如果重打标**大多 = 0** → 那些句子确实平静，缺失只是写入 bug 的表象

这个区分决定要不要回填。
"""
import json
import os
import random
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary
from memory.services.llm_labeler import label_emotions_batch
from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings
from memory.services.weaviate_store import COLLECTION

s = load_settings_from_project()
NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
base = str(s.WEAVIATE_URL).rstrip("/")
bootstrap_dictionary(NS, s)


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id emotion_intensity summary raw_quote_ids } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

missing = [r for r in rows if r.get("emotion_intensity") is None]
print(f"缺 emotion_intensity 的卡：{len(missing)}")

random.seed(7)
sample = random.sample(missing, min(20, len(missing)))
texts = [str(r.get("summary") or "") for r in sample]

got = label_emotions_batch(texts, s)
print(f"重打标：输入 {len(texts)}，返回 {len(got)}")

if len(got) == len(texts):
    pos = sum(1 for v in got if v > 0)
    print(f"\n{'摘要':<44}{'重打标':>8}")
    print("-" * 56)
    for text, v in zip(texts, got):
        print(f"{text[:42]:<44}{v:>8}")
    print()
    print(f"重打标 > 0 的比例：{pos}/{len(got)} = {pos/len(got):.0%}")
    print()
    if pos / len(got) >= 0.7:
        print("→ **当时是打标失败**（现在大多能打出情绪）")
        print("  那 848 张应当回填，否则 importance 永远停在 0.5")
    else:
        print("→ **那些句子确实平静**（现在重打也大多是 0）")
        print("  缺失只是写入 bug 的表象，修代码即可，不需要回填")
else:
    print(f"✗ 返回条数不匹配（{len(got)} vs {len(texts)}），打标仍不稳定")
