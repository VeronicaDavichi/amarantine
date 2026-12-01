#!/usr/bin/env python3
"""验证 spec 068：commit 通道真实落库（真 Weaviate / 真 SQLite / 真图）。

## 为什么用 TestClient

`POST /admin/memory/commit` 是同步接口（不像 ingest 那样丢后台 job），
所以进程内打一次就是完整链路：路由 → 服务 → 原文 → 建卡 → 图。
不用起 uvicorn，也不用担心端口被占 —— 复现成本最低。

## 验证什么

1. **2 条 context 里 3 件事 → 3 张卡**，且每张卡挂的是**它自己**的原文
   （不是整批）—— 这是 commit 通道相对 ingest 的全部意义
2. **幂等**：同一份请求发两次 → quote_ids / event_ids 一致，第二次 created 全 False
3. **实体**：`entities` 里给的名字进了卡的 `entity_names`
4. 实际落库结果（卡数、每卡挂了几条原文、entity_names、原文条数）

## 清理

跑完自己删掉 `verify068`（图 → 卡 → SQLite）。中间不删：脚本里要查库。
失败时也会尝试清理 —— 但清理失败不掩盖失败原因。

用法：

    cd back_end && .venv-linux/bin/python3 ../harness/verify_068_commit.py
"""

from __future__ import annotations

import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient  # noqa: E402

from memory.entrypoints.admin_http import create_app  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.purge import purge_namespace  # noqa: E402
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings  # noqa: E402
from memory.services.weaviate_store import WeaviateStore  # noqa: E402

NS = "verify068"
CONFIRM = f"purge {NS}"

#: 两条消息里其实有 3 件事 —— 这是 commit 通道最典型的形态：
#: 系统如果自己切分，很可能切进 2 张卡（甚至 1 张）。
CONTEXT = [
    {"speaker": "鱼鱼子", "text": "今天好累", "ts": "2026-11-30T21:00:00+08:00"},
    {"speaker": "鱼鱼子", "text": "老板又说要加班，明天还得早起", "ts": "2026-11-30T21:02:00+08:00"},
]

EVENTS = [
    {
        "summary": "鱼鱼子今天很累",
        "source_indices": [1],
        "entities": [{"name": "鱼鱼子", "kind": "person"}],
        "attention": {"鱼鱼子": 0.9},
        "emotion_intensity": 0.6,
        "conclusion": "她的状态需要被关注",
        "unresolved": ["具体累到什么程度没说"],
    },
    {
        "summary": "老板要求鱼鱼子加班",
        "source_indices": [2],
        "entities": [
            {"name": "鱼鱼子", "kind": "person"},
            {"name": "老板", "kind": "person"},
        ],
    },
    {
        "summary": "鱼鱼子明天要早起",
        "source_indices": [1, 2],
        "entities": [{"name": "鱼鱼子", "kind": "person"}],
    },
]


def purge(settings, *, apply: bool = True) -> dict:
    return purge_namespace(settings, NS, confirm=CONFIRM, apply=apply)


def dump_cards(settings) -> list[dict]:
    store = WeaviateStore(settings)
    try:
        return store.list_all(NS)
    finally:
        store.close()


def main() -> int:
    settings = load_settings_from_project()
    # TestClient 走的是同一个 require_token 依赖，必须给一个 token
    if not settings.ADMIN_TOKEN:
        settings.ADMIN_TOKEN = "verify068-token"
    token = settings.ADMIN_TOKEN

    print("=== 0) 清场 ===")
    before = purge(settings, apply=True)
    print(f"  删除前：{before.get('before')}")
    print(f"  删除后：{before.get('after')}")

    ok = True
    try:
        client = TestClient(create_app(settings))
        body = {
            "namespace": NS,
            "source": "verify068",
            "session_id": "verify068-session",
            "trigger": {
                "speaker": "鱼鱼子",
                "text": "老板又说要加班，明天还得早起",
                "ts": "2026-11-30T21:02:00+08:00",
            },
            "context": CONTEXT,
            "events": EVENTS,
        }

        print("\n=== 1) 第一次提交（2 条 context / 3 件事）===")
        r1 = client.post(
            "/admin/memory/commit", json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        print(f"  HTTP {r1.status_code}")
        if r1.status_code != 200:
            print(r1.text)
            return 1
        d1 = r1.json()
        print(f"  quote_ids  {len(d1['quote_ids'])} 条：{d1['quote_ids']}")
        print(f"  event_ids  {d1['event_ids']}")
        print(f"  created    {d1['created']}")
        print(f"  entities   {d1['entities_used']}")

        if len(d1["quote_ids"]) != len(CONTEXT):
            print("  ✗ quote_ids 必须与 context 等长")
            ok = False
        if d1["created"] != [True, True, True]:
            print("  ✗ 三件事应该各建一张卡")
            ok = False
        if len(set(d1["event_ids"])) != 3:
            print("  ✗ 三张卡的 event_id 不能重复")
            ok = False

        print("\n=== 2) 落库真相（Weaviate）===")
        rows = dump_cards(settings)
        by_id = {r["event_id"]: r for r in rows}
        print(f"  卡数：{len(rows)}  {'✓' if len(rows) == 3 else '✗'}")
        for want_quotes, eid in zip((1, 1, 2), d1["event_ids"]):
            card = by_id.get(eid) or {}
            quotes = card.get("raw_quote_ids") or []
            print(
                f"  - {eid} | {card.get('summary', '—')[:24]:<24} "
                f"| 原文 {len(quotes)} 条 | entities={card.get('entity_names')}"
            )
            if len(quotes) != want_quotes:
                print(f"    ✗ 该挂 {want_quotes} 条原文，实际 {len(quotes)} 条")
                ok = False
            if not set(quotes) <= set(d1["quote_ids"]):
                print("    ✗ 挂到了本请求之外的原文")
                ok = False

        print(f"  原文条数：{RawQuoteStore(db_path_from_settings(settings)).count(NS)}")

        print("\n=== 3) 幂等：同一份请求再发一次 ===")
        r2 = client.post(
            "/admin/memory/commit", json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        d2 = r2.json()
        print(f"  HTTP {r2.status_code}")
        print(f"  quote_ids 一致：{'✓' if d2['quote_ids'] == d1['quote_ids'] else '✗'}")
        print(f"  event_ids 一致：{'✓' if d2['event_ids'] == d1['event_ids'] else '✗'}")
        print(f"  created    {d2['created']}")
        print(f"  卡数不会涨：{len(dump_cards(settings))} "
              f"{'✓' if len(dump_cards(settings)) == 3 else '✗'}")
        if d2["created"] != [False, False, False]:
            print("  ✗ 第二次应该全是幂等命中")
            ok = False
        if d2["event_ids"] != d1["event_ids"] or d2["quote_ids"] != d1["quote_ids"]:
            ok = False

        print("\n=== 4) 实体：LLM 给的名字是否进了卡 ===")
        names: set[str] = set()
        for r in rows:
            names.update(r.get("entity_names") or [])
        print(f"  卡上的 entity_names 合集：{sorted(names)}")
        hit = "鱼鱼子" in names
        print(f"  含「鱼鱼子」：{'✓' if hit else '✗'}")
        ok = ok and hit

        print("\n=== 5) 原文：前缀解析 + 幂等 ===")
        raw = RawQuoteStore(db_path_from_settings(settings))
        for qid in d1["quote_ids"]:
            got = raw.get(NS, qid)
            print(f"  {qid}  {got.text if got else '—'}")
            if got is None or got.text.count("鱼鱼子") > 1:
                print("    ✗ 说话人前缀被拼了两遍 / 原文没落库")
                ok = False

    finally:
        print("\n=== 6) 清理 ===")
        try:
            after = purge(settings, apply=True)
            print(f"  清理后：{after.get('after')}")
        except Exception as exc:  # noqa: BLE001 - 清理失败不掩盖结论
            print(f"  ⚠ 清理失败：{exc}")

    print("\n=== 结论 ===")
    print("  ✓ 全部通过" if ok else "  ✗ 有失败项（见上面 ✗）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
