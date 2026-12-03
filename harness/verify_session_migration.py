#!/usr/bin/env python3
"""验证迁移效果：**跨原窗口边界**能不能看到前文了？

## 用户的核心诉求

> 用这样的方式，可以看到前文导入/说的语句

所以必须验证：原来 `#w1` 结尾的消息，现在能被 `#w2` 开头取的上下文看到。
"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
LEGACY = "qq-g-485490399"       # 原 #w1..#w13 + base 合并后的身份
s = load_settings_from_project()
store = RawQuoteStore(db_path_from_settings(s))
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)

print("=" * 68)
print("1) 会话身份")
print("=" * 68)
rows = con.execute(
    "SELECT session_id, count(*) AS n FROM raw_quote WHERE namespace=? "
    "GROUP BY session_id ORDER BY n DESC", (NS,)).fetchall()
for sid, n in rows:
    print(f"  {str(sid):<26}{n}")

print()
print("=" * 68)
print("2) 上下文连续性：取该会话中间某条，看能不能拿到前面的消息")
print("=" * 68)
# 取一条中段的原文
mid = con.execute(
    "SELECT ts FROM raw_quote WHERE namespace=? AND session_id=? "
    "ORDER BY ts LIMIT 1 OFFSET 2400", (NS, LEGACY)).fetchone()
if mid:
    ts = mid[0]
    ctx = store.recent_for_session(NS, LEGACY, before_ts=ts, limit=10)
    print(f"  会话 {LEGACY}")
    print(f"  基准时间 ts={ts}")
    print(f"  取到的前文 {len(ctx)} 条：")
    for c in ctx[-5:]:
        print(f"    {str(c.get('ts'))[:19]}  {str(c.get('text'))[:52]}")
else:
    print("  没取到样本")

print()
print("=" * 68)
print("3) 卡片引用是否仍然有效（迁移不应影响 quote_id）")
print("=" * 68)
qids = {r[0] for r in con.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}
print(f"  raw_quote 里有 {len(qids)} 个 quote_id")

import json  # noqa: E402
import urllib.request  # noqa: E402

base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


ref: set[str] = set()
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id raw_quote_ids } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not got:
        break
    for r in got:
        ref.update(str(x) for x in (r.get("raw_quote_ids") or []))
    if len(got) < 500:
        break
    offset += 500

alive = ref & qids
print(f"  卡片引用 {len(ref)} 个，其中仍存在 {len(alive)}"
      f"（{len(alive)/max(1,len(ref)):.1%}）")
con.close()
