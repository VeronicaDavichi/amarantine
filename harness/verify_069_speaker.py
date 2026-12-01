#!/usr/bin/env python3
"""验证 spec 069 A：真实 ingest 后，带括号的昵称能进 entity_names。

## 为什么要端到端

单测只证明「merge_speaker_entities 能加」。真正要证的是：
**从 ingest 入口到 Weaviate 的 entity_names，这条链路是通的**。

用 jieba **必定抽不出**的昵称做对照：
- 修复前：entity_names 里没有，或只有被切碎的前半截
- 修复后：完整名字在卡上
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8799"
NS = "verify069a"

# jieba 对这几个全都失败（实测）
HARD_NAMES = [
    ("海嗣（考驾照/减肥中）", "今天去体检了，一切正常"),
    ("kk（周末不在）", "周末不在，有事留言"),
    ("胖吉小猫活力满满版", "今天心情特别好"),
    ("索琳家的🐟", "新人来了 报个名号"),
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


def req(path: str, *, method: str = "GET", body=None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(r, timeout=300) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def gql(q: str) -> dict:
    import pathlib

    for line in pathlib.Path(
            "/mnt/e/PycharmProjects/amarantine/back_end/.env").read_text(
                encoding="utf-8").splitlines():
        if line.startswith("WEAVIATE_URL="):
            url = line.split("=", 1)[1].strip().rstrip("/")
            break
    else:
        url = "http://127.0.0.1:8081"
    r = urllib.request.Request(
        f"{url}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=300).read())


def main() -> int:
    # 构造带前缀的对话（模拟真实语料形态）
    turns = []
    for i, (name, text) in enumerate(HARD_NAMES):
        turns.append({
            "role": "user",
            "text": f"{name}：{text}",
            "ts": f"2026-12-01T10:{i:02d}:00+08:00",
        })

    print("=== 1) ingest（每条自带 `昵称：内容` 前缀）===")
    for t in turns:
        print(f"  {t['text'][:46]}")

    job = req("/admin/ingest", method="POST", body={
        "namespace": NS, "dedupe_key": f"v069a-{int(time.time())}",
        "source": "verify069a", "session_id": "s069a", "turns": turns,
    })
    jid = job.get("job_id")
    for _ in range(50):
        time.sleep(3)
        st = req(f"/admin/ingest/{jid}")
        if st.get("status") in ("done", "failed"):
            print(f"\n  status={st.get('status')} events={st.get('events_created')}")
            break

    print("\n=== 2) 落库真相：entity_names ===")
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + NS + '"}, limit: 30) '
            '{ event_id summary entity_names } } }')
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    print(f"  卡片 {len(rows)} 张")

    all_entities: set[str] = set()
    for r in rows:
        names = r.get("entity_names") or []
        all_entities |= set(names)
        print(f"    {r['event_id']} | {(r.get('summary') or '')[:30]:<32} | {names}")

    print("\n=== 3) 逐个检查那 4 个「jieba 必失败」的昵称 ===")
    print(f"  {'昵称':<24}{'是否在 entity_names':<20}")
    ok = 0
    for name, _ in HARD_NAMES:
        hit = name in all_entities
        ok += hit
        print(f"  {name:<24}{'✓ 在' if hit else '✗ 不在'}")

    print(f"\n  结果：{ok}/{len(HARD_NAMES)} 个完整落库")

    # 对照：jieba 单独抽会怎样
    print("\n=== 4) 对照：jieba 单独抽这些名字 ===")
    from memory.services.labeler import _extract_with_jieba

    for name, _ in HARD_NAMES:
        got = [e.name for e in _extract_with_jieba(f"{name}：随便说点")]
        mark = "✗ 抽不出/切碎" if name not in got else "✓ 抽到了"
        print(f"  {name:<24}{mark}  实际抽出={got or '（空）'}")

    print(f"\n判定：{'✓ 前缀注入救回了 jieba 抽不出的名字' if ok == len(HARD_NAMES) else '⚠ 有遗漏'}")
    print(f"\n清理：python3 harness/purge_namespace.py --namespace {NS} "
          f"--confirm 'purge {NS}' --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
