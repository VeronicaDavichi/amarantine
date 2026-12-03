#!/usr/bin/env python3
"""回填 Weaviate 的 `actions` 字段（spec 071 补：让宾格边建得出来）。

## 为什么要回填

存量 3964 张卡没有 `actions`（schema 加字段之前）。于是：
- `write_actant_edges` 建不出**宾格**边（需要 `actions.patient`）
- 主格边只能靠「原文前缀的说话人」（`extra_subjects`），那是**谁在说话**，
  不是「他做了什么」

回填 `actions` 之后，重建图能同时建出主格 + 宾格 + ACTION 边。

## 为什么用 LLM 而不是规则层

实测规则层（`label_by_rules`）：
- 10 条样本只有 3 条抽得出 action
- **0 条有 subject**（规则层根本不抽主语）
- 「大肥让往汐去调教」→ 把「大肥」当成了 patient（错）

而 LLM 5/5 都给了 subject，含多主语（`['大肥', '往汐']`）。

## 成本

实测约 2.2 秒/条。3964 张：
- 串行 ≈ 2.4 小时
- 8 并发 ≈ 20-30 分钟（取决于服务端限流）

## 断点续传

已回填的卡会跳过（读回来 `actions` 非空）。中断了重跑即可。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")


def main() -> int:
    ap = argparse.ArgumentParser(description="回填 Weaviate 的 actions 字段")
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张（调试）")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true",
                    help="已有 actions 的也重抽")
    args = ap.parse_args()

    from memory.services.labeler import bootstrap_dictionary, label_by_rules
    from memory.services.llm_labeler import make_llm_labeler
    from memory.services.local_paths import load_settings_from_project
    from memory.services.weaviate_store import (
        COLLECTION,
        _encode_actions,
        WeaviateStore,
    )

    s = load_settings_from_project()
    ns = args.namespace

    # LLM 指向能用的 relay（.env 里的 3001 未必在）——
    # 用环境变量覆盖，不改进 .env（那会影响别的进程）。
    import copy

    cfg = copy.copy(s)
    base_url = s.LLM_BASE_URL
    for cand in ("http://198.51.100.1:3101", str(base_url)):
        pass
    object.__setattr__(cfg, "LLM_BASE_URL", base_url)

    bootstrap_dictionary(ns, s)
    print(f"namespace={ns}  workers={args.workers}")
    labeler = make_llm_labeler(cfg)

    store = WeaviateStore(s)
    base = str(s.WEAVIATE_URL).rstrip("/")

    def gql(q: str) -> dict:
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())

    # ---------- 1) 拉卡 ----------
    cards: list[dict] = []
    offset = 0
    FIELDS = "event_id summary actions"
    while True:
        q = ('{ Get { ' + COLLECTION
             + f'(where: {{path:["namespace"], operator: Equal, '
               f'valueText: "{ns}"}}, limit: 500, offset: {offset}) '
             + '{ ' + FIELDS + ' } } }')
        d = gql(q)
        rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
        if not rows:
            break
        cards.extend(rows)
        if len(rows) < 500:
            break
        offset += 500
    print(f"共 {len(cards)} 张卡")

    todo = cards if args.force else [
        c for c in cards if not (c.get("actions") or [])]
    if args.limit > 0:
        todo = todo[: args.limit]
    print(f"待回填 {len(todo)} 张（已有 actions 的跳过）")
    if not todo:
        print("没有要回填的")
        store.close()
        return 0

    # ---------- 2) 并发抽取 + 回填 ----------
    import uuid as _uuid

    from memory.services.weaviate_store import deterministic_uuid

    t0 = time.monotonic()
    done = failed = 0
    errs: dict[str, int] = {}
    tpl = '{event_id} {summary} -> {n} actions, subj={subs}'

    def work(row: dict[str, Any]) -> tuple[str, list[dict] | None, str]:
        eid = str(row["event_id"])
        summary = str(row.get("summary") or "")
        try:
            rules = label_by_rules(summary)
            got = labeler(summary, list(rules.types))
            if got is None:
                return eid, None, "LLM 返回 None"
            acts = []
            for a in (getattr(got, "actions", []) or []):
                acts.append({
                    "verb": a.verb,
                    "subject": getattr(a, "subject", None),
                    "patient": getattr(a, "patient", None),
                    "primary": bool(getattr(a, "primary", True)),
                })
            return eid, acts, ""
        except Exception as exc:  # noqa: BLE001
            return eid, None, f"{type(exc).__name__}: {exc}"[:60]

    from memory.models.event_card import Action

    def patch(eid: str, acts: list[dict]) -> bool:
        objs = [Action(verb=a["verb"],
                       subject=a.get("subject"),
                       patient=a.get("patient"),
                       primary=bool(a.get("primary", True)))
                for a in acts if a.get("verb")]
        payload = {"properties": {"actions": _encode_actions(objs)}}
        uid = deterministic_uuid(ns, eid)
        try:
            resp = store._http.patch(
                f"{base}/v1/objects/{COLLECTION}/{uid}", json=payload)
            return resp.status_code in (200, 204)
        except Exception:  # noqa: BLE001
            return False

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(work, r): r for r in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            eid, acts, err = fut.result()
            if err:
                errs[err] = errs.get(err, 0) + 1
                failed += 1
            elif acts is None:
                failed += 1
                errs["无 action"] = errs.get("无 action", 0) + 1
            else:
                if patch(eid, acts):
                    done += 1
                else:
                    failed += 1
                    errs["PATCH 失败"] = errs.get("PATCH 失败", 0) + 1
            if i % 100 == 0 or i == len(todo):
                el = time.monotonic() - t0
                print(f"  {i}/{len(todo)}  成功 {done}  失败 {failed}  "
                      f"{el:.0f}s（{i/max(el,1e-6):.2f} 张/秒）")

    store.close()
    el = time.monotonic() - t0
    print(f"\n=== 完成：{done} 成功 / {failed} 失败，{el:.0f}s ===")
    for reason, n in sorted(errs.items(), key=lambda kv: -kv[1])[:6]:
        print(f"  {n}× {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
