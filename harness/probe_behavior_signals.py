import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")
#: 记忆域**只从环境/配置读**，不写号码字面量 ——
#: `harness/scrub_privacy.py --apply` 会把真实群号改写成占位符，
#: 写死会让守卫测试反复报警。
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


rows = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id importance recall_count confirmed_by_use pinned } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

print(f"卡片 {len(rows)} 张")
rc = Counter(r.get("recall_count") for r in rows)
cb = Counter(r.get("confirmed_by_use") for r in rows)
pn = Counter(bool(r.get("pinned")) for r in rows)
print(f"  recall_count   分布: {dict(sorted(rc.items(), key=lambda x: (x[0] is None, x[0])))}")
print(f"  confirmed_by_use 分布: {dict(sorted(cb.items(), key=lambda x: (x[0] is None, x[0])))}")
print(f"  pinned 分布: {dict(pn)}")
