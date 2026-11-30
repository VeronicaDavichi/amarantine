#!/usr/bin/env python3
"""spec 053 A 层真实链路验证：ingest 带 attention，看摘要是否真的变长。

## 为什么必须走 ingest 全链路

单测只证明「档位进了提示词」，`e2e_attention.py` 只证明「split_all 三档有差异」。
但用户真正会用的是 `/admin/ingest(attention=...)` —— 那条路要经过
job 调度、原文落库、切分、建卡、写图。任何一环把 attention 丢了，
效果就是零。

## 设计

同一段 8 轮对话，灌两个临时 namespace：
- `verify053lo`：attention=0.1（低档 brief）
- `verify053hi`：attention=0.9（高档 rich）

对比两边生成的卡：条数、摘要长度。**同源文本，唯一变量是 attention。**
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8799"

# 一段有多件事的对话（够长，会切分；含人名，能验证实体链路）
DIALOG = [
    ("2026-11-28T10:01:00+08:00", "小张：下周我要交接了，家里的事忙不过来"),
    ("2026-11-28T10:02:00+08:00", "我：怎么这么突然，是换工作吗"),
    ("2026-11-28T10:03:00+08:00", "小张：算是吧，新公司在杭州，给的条件好一些"),
    ("2026-11-28T10:04:00+08:00", "我：那这边的项目怎么办"),
    ("2026-11-28T10:05:00+08:00", "小张：我先把文档整理完，月底前能交付"),
    ("2026-11-28T10:06:00+08:00", "小张：对了，上次说的那个bug我修了，是因为缓存没清"),
    ("2026-11-28T10:07:00+08:00", "我：好，那测试那边我通知一下"),
    ("2026-11-28T10:08:00+08:00", "小张：麻烦你了，另外我妈最近住院，所以时间上有点紧"),
]


def token() -> str:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("ADMIN_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("找不到 ADMIN_TOKEN")


TOKEN = token()


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def get(path: str) -> dict:
    req = urllib.request.Request(BASE + path,
                                 headers={"Authorization": f"Bearer {TOKEN}"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def GQL(q: str) -> dict:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("WEAVIATE_URL="):
            url = line.split("=", 1)[1].strip().rstrip("/")
            break
    else:
        url = "http://127.0.0.1:8081"
    req = urllib.request.Request(f"{url}/v1/graphql",
                                 data=json.dumps({"query": q}).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


def cards_of(ns: str) -> list[dict]:
    d = GQL('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + ns + '"}, limit: 200) '
            '{ event_id summary raw_quote_ids } } }')
    return ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []


def run_one(ns: str, attention: float) -> list[dict]:
    turns = [{"role": "user", "text": t, "ts": ts} for ts, t in DIALOG]
    print(f"\n=== ingest → {ns}（attention={attention}）===")
    job = post("/admin/ingest", {
        "namespace": ns, "dedupe_key": f"v053-{ns}-{int(time.time())}",
        "source": "verify053", "session_id": "s053",
        "turns": turns, "attention": attention,
    })
    jid = job.get("job_id")
    for _ in range(60):
        time.sleep(4)
        st = get(f"/admin/ingest/{jid}")
        if st.get("status") in ("done", "failed"):
            print(f"  status={st.get('status')} events={st.get('events_created')} "
                  f"err={(st.get('error') or '')[:60]}")
            break
    return cards_of(ns)


def main() -> int:
    import statistics

    lo = run_one("verify053lo", 0.1)
    hi = run_one("verify053hi", 0.9)

    print(f"\n{'指标':<18}{'低档(0.1)':>12}{'高档(0.9)':>12}")
    print("-" * 44)
    print(f"{'卡片数':<18}{len(lo):>12}{len(hi):>12}")
    if lo and hi:
        ll = [len(c.get("summary") or "") for c in lo]
        hl = [len(c.get("summary") or "") for c in hi]
        print(f"{'摘要平均字数':<18}{statistics.mean(ll):>12.1f}"
              f"{statistics.mean(hl):>12.1f}")
        print(f"{'摘要 P50':<18}{statistics.median(ll):>12.0f}"
              f"{statistics.median(hl):>12.0f}")
        print(f"{'摘要最长':<18}{max(ll):>12}{max(hl):>12}")
        ratio = statistics.mean(hl) / max(0.1, statistics.mean(ll))
        print(f"\n高档/低档 平均长度比：{ratio:.2f}×")
        if ratio > 1.5:
            print("✓ A 层在真实 ingest 链路上生效")
        else:
            print("✗ 高档没明显更长 —— attention 可能在链路里丢了")

    print(f"\n低档样例（前 3 张）：")
    for c in lo[:3]:
        print(f"  [{len(c.get('summary') or ''):>3} 字] {(c.get('summary') or '')[:50]}")
    print(f"\n高档样例（前 3 张）：")
    for c in hi[:3]:
        print(f"  [{len(c.get('summary') or ''):>3} 字] {(c.get('summary') or '')[:50]}")

    print(f"\n清理：")
    for ns in ("verify053lo", "verify053hi"):
        print(f"  python3 harness/purge_namespace.py --namespace {ns} "
              f"--confirm 'purge {ns}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
