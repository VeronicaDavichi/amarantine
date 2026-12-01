#!/usr/bin/env python3
"""从 Weaviate 卡片重建图（spec 071 之后的清空重灌）。

## 为什么从卡重建，不从语料重灌

用户选的是「只清图，从现有 3964 张卡重建」：
- 卡和原文都在 → 图可以从它们重建
- 不用重跑 LLM 切分 / 摘要 / embedding（那是几小时 + 真金白银）

## 重建什么

对每张卡调 `graph_outbox.write_event_node()` —— 它会建：
1. `Event` 节点
2. `INVOLVES`（→ Person）/ `MENTIONS`（→ Entity）边
3. `AT`（→ Time）边
4. `ACTION`（→ Action）节点 + 边
5. event-event 边（依赖前面）

## 注意

- **只处理指定 namespace**，别的域不动
- 分批 + 进度输出：3964 张卡单条写图会很慢，要能看到进度
- 单条失败只跳过（图是增强项），最后汇总失败原因
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")


def main() -> int:
    ap = argparse.ArgumentParser(description="从 Weaviate 卡重建图")
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--limit", type=int, default=0,
                    help="只处理前 N 张（0 = 全部，调试用）")
    ap.add_argument("--apply", action="store_true",
                    help="真写；不加只统计")
    ap.add_argument("--speaker-fallback", action="store_true",
                    help="卡的 entity_names 为空时，从原文前缀补说话人 "
                         "（spec 071：保证每张卡至少一条主宾格边）。"
                         "实测能补 91.7% 的空卡。")
    ap.add_argument("--persons", default="",
                    help="Person 名单 JSON（由 export_person_names.py 导出）。"
                         "**必须传** —— Weaviate 的 entity_names 不存 kind，"
                         "不传的话人物会被当 topic，图会毁掉。")
    args = ap.parse_args()

    from memory.models.event_card import Action, Entity, EventCard
    from memory.services.graph_outbox import write_event_node
    # spec 071：用项目自己的抽取器补实体（不是手搓）
    from memory.services.labeler import (
        bootstrap_dictionary,
        label_by_rules,
        merge_speaker_entities,
    )
    import logging

    logger = logging.getLogger("rebuild_graph")
    from memory.services.local_paths import load_settings_from_project
    from memory.services.weaviate_store import COLLECTION, WeaviateStore

    s = load_settings_from_project()
    ns = args.namespace

    # ---------- 0) 读 Person 名单（还原 kind 的唯一依据）----------
    person_set: set[str] = set()
    if args.persons:
        with open(args.persons, encoding="utf-8") as f:
            person_set = set(json.load(f).get("persons") or [])
        print(f"Person 名单：{len(person_set)} 个")
    else:
        print("⚠ 没传 --persons —— 所有实体都会当 topic，"
              "人物不会进 INVOLVES，图结构会毁掉")
    store = WeaviateStore(s)
    base = str(s.WEAVIATE_URL).rstrip("/")

    # ---------- 0.5) 用项目自己的抽取器补实体 ----------
    #
    # **不用手搓的逻辑**（裸 sqlite3 + 手拼）—— 用 amarantine 自己的机制：
    #   `RawQuoteStore.text_map`  拿原文（项目存储层）
    #   `label_by_rules`          项目抽取器
    #   `merge_speaker_entities`  spec 069 A 的说话人注入
    #
    # 这样主代码改了抽取方式，这里自动跟着变。
    bootstrap_dictionary(ns, s)
    prefix_speakers: dict[str, list[str]] = {}
    if args.speaker_fallback:
        from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

        # 卡的 raw_quote_ids 要到拉卡后才知道，先备 store 待用
        _raw_store = RawQuoteStore(db_path_from_settings(s))
        print("前缀兜底：已加载 RawQuoteStore（项目存储层）")

    # ---------- 1) 拉全部卡的字段 ----------
    def gql(q: str) -> dict:
        req = urllib.request.Request(
            f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
            headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=600).read())

    cards: list[dict] = []
    offset = 0
    FIELDS = ("event_id summary date_start date_end types entity_names "
              "importance pinned raw_quote_ids session_id actions")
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
        print(f"  拉卡 {len(cards)}...", end="\r")
        if len(rows) < 500:
            break
        offset += 500
    print(f"\n共 {len(cards)} 张卡（namespace {ns}）")

    if args.limit > 0:
        cards = cards[: args.limit]
        print(f"  限制只处理前 {len(cards)} 张")

    if not args.apply:
        print("\n（dry-run；加 --apply 才真写图）")
        print(f"  预计建 {len(cards)} 个 Event 节点")
        return 0

    # ---------- 2) 逐张写图 ----------
    t0 = time.monotonic()
    ok = 0
    errs: Counter[str] = Counter()
    for i, row in enumerate(cards, 1):
        try:
            names = [str(n) for n in (row.get("entity_names") or [])]
            # 这张卡的原文涉及哪些说话人 —— 用项目的 `parse_speaker`。
            # 遍历该卡的 raw_quote_ids，不额外查库（text_map 已在 0.5 备好）。
            fallback_speakers: list[str] = []
            if args.speaker_fallback and not names:
                from memory.core.speaker import parse_speaker

                _texts = _raw_store.text_map(
                    ns, list(row.get("raw_quote_ids") or []))
                for _t in _texts.values():
                    _sp = parse_speaker(_t)
                    if _sp and _sp not in fallback_speakers:
                        fallback_speakers.append(_sp)
            # kind 在 Weaviate 里没单独存，统一按 topic 处理；
            # Person 的判定由 write_event_node 内部的 kind 决定 ——
            # 这里传 topic 会让人物进 MENTIONS 而不是 INVOLVES。
            #
            # **所以要从图里读不到的信息不猜**：用 `entity_names` +
            # 图上已有的 Person 名单来还原 kind。
            # spec 071：`actions` 从卡上读（schema 加字段后才有值）。
            # **不造假的 Action** —— 没有就是没有，由 `write_actant_edges`
            # 决定建不建主宾格边。
            from memory.services.weaviate_store import decode_actions

            acts = [
                Action(verb=str(a["verb"]),
                       subject=a.get("subject"),
                       patient=a.get("patient"),
                       primary=bool(a.get("primary", True)))
                for a in decode_actions(row.get("actions"))
            ]

            # **用项目自己的抽取器补实体**：卡上 entity_names 可能为空
            # （实测 53.7%），而 `label_by_rules` + `merge_speaker_entities`
            # 能从前缀说话人补上 —— 与主写入路径同一套机制。
            ent_list = [Entity(name=n,
                               kind="person" if n in person_set else "topic")
                        for n in names]
            if args.speaker_fallback:
                try:
                    _labels = label_by_rules(
                        str(row.get("summary") or ""))
                    ent_list = merge_speaker_entities(
                        _labels, fallback_speakers).entities
                    # 卡上原有的 entity_names 也要保留（抽取器可能抽不到）
                    _have = {e.name for e in ent_list}
                    for n in names:
                        if n not in _have:
                            ent_list.append(Entity(
                                name=n,
                                kind="person" if n in person_set else "topic"))
                except Exception as exc:  # noqa: BLE001 - 增强项
                    logger.debug("抽取器补实体失败 %s: %s",
                                 row.get("event_id"), exc)

            card = EventCard(
                namespace=ns,
                event_id=str(row["event_id"]),
                actions=acts,
                date_start=row["date_start"][:10],
                date_end=(row["date_end"][:10] if row.get("date_end") else None),
                types=list(row.get("types") or ["general"]),
                # kind 从 Person 名单还原：在名单里 → person，否则 topic。
                # Entity 的细分 kind（place/org/event）在 Weaviate 里没存，
                # 无从还原 —— 统一 topic 是**保守**选择：它会进 MENTIONS
                # （实体通道），不会误进 INVOLVES（人物通道）。
                entities=ent_list,
                summary=str(row.get("summary") or ""),
                retention="normal",
                importance=float(row.get("importance") or 0.5),
                pinned=bool(row.get("pinned") or False),
                raw_quote_ids=list(row.get("raw_quote_ids") or []),
                session_id=row.get("session_id"),
                ingested_at=__import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc),
            )
            # spec 071：兜底说话人**显式**作为主格传给图写入层。
            #
            # 这样「每张卡至少一条主宾格边」对存量卡也成立 ——
            # 不需要伪造 Action，也不需要 actions 有值。
            write_event_node(
                card, settings=s, weaviate_id=None,
                extra_subjects=fallback_speakers or None,
            )
            ok += 1
        except Exception as exc:  # noqa: BLE001 - 单张失败只跳过
            errs[f"{type(exc).__name__}: {exc}"[:90]] += 1
        if i % 200 == 0 or i == len(cards):
            el = time.monotonic() - t0
            print(f"  {i}/{len(cards)}  成功 {ok}  失败 {sum(errs.values())}  "
                  f"{el:.0f}s（{i / max(el, 1e-6):.1f} 卡/秒）")

    store.close()
    el = time.monotonic() - t0
    print(f"\n=== 完成：{ok}/{len(cards)} 成功，{el:.0f}s ===")
    for reason, n in errs.most_common(8):
        print(f"  失败 {n}×：{reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
