#!/usr/bin/env python3
"""生成「疑似重复的延伸事实」报告（**只读**，不改任何数据）。

## 背景

spec 078 把自由文本关系名归一到 8 个谓词后，同一 `(主体, 谓词)` 下
可能出现多条边。要不要合并？先看报告再决定。

## 为什么先看而不是直接合并

实测 9 条边、3 个同谓词组，**每一组的 state 都不一样**：

```
(🐟) --MEMBER_OF-->  '长期潜水蹲群'（行为） vs '非群主、无管理权限'（权限）
(🐟) --OWNER-->      '没有主人，自己跑出来的' vs '无，野生无主'
(🐟) --OWNS-->       '扇子' / '这张画' / '盆'   ← 三件不同的东西
```

「合并同谓词组」会把它们全压成一条，直接丢信息。
而且项目里已有明确原则（`core/rrf.py`）：

> 同一实体的两个版本必须都返回。把它们折成一条，等于丢掉「变更」，
> 而变更恰恰是记忆最该记住的信息。

## 报告的分类

| 分类 | 判据 | 建议 |
|---|---|---|
| `same_target` | 目标名归一后相同 | 真重复，可合并 |
| `likely_synonym` | 目标名不同但 state 相似度高 | **需人工判断** |
| `distinct` | 目标名不同、state 相似度低 | 不合并（不同事项） |
| `unknown` | state 为空 | 无法判断 |

相似度只是**提示**，不是决策依据 —— 上一轮我在「泛词分类」「监护人归属」
这些模糊判断上都错过，不能让它自动删数据。
"""
from __future__ import annotations

import argparse
import base64
import difflib
import json
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project  # noqa: E402

CN = timezone(timedelta(hours=8))
#: state 相似度阈值：达到就标成「疑似同义，需人工判断」
SYNONYM_HINT = 0.55

#: 否定标记。「没有主人，自己跑出来的」与「无，野生无主」字符相似度只有
#: 0.12，但人一眼看出是同一件事 —— 中文改写用字符相似度会**漏判**。
#: 所以补一条窄启发式：两边都含否定标记 → 疑似同义。
_NEGATIONS = ("没有", "无", "不是", "未", "非", "没")


def fetch_edges(settings, namespace: str) -> list[dict]:
    """读全部 EXTENDS 边（只读）。"""
    auth = "Basic " + base64.b64encode(
        f"{settings.NEO4J_USER}:{settings.NEO4J_PASSWORD}".encode()).decode()

    stmt = {
        "statement": """
        MATCH (p)-[r:EXTENDS]->(sat:Satellite)
        WHERE p.namespace = $ns
        RETURN p.name AS subject, r.predicate AS predicate,
               r.relation AS relation, sat.name AS target,
               sat.state AS state, r.reliability AS reliability,
               r.created_at AS created_at
        ORDER BY subject, predicate, reliability DESC
        """,
        "parameters": {"ns": namespace},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    data = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if data.get("errors"):
        raise SystemExit(f"Neo4j 错误: {data['errors']}")

    out = []
    for item in data["results"][0]["data"]:
        subj, pred, rel, target, state, reli, created = item["row"]
        out.append({
            "subject": subj, "predicate": pred, "relation": rel,
            "target": target, "state": state, "reliability": reli,
            "created_at": created,
        })
    return out


def sim(a: str, b: str) -> float:
    """字符级相似度（只作提示）。"""
    x = str(a or "").strip()
    y = str(b or "").strip()
    if not x or not y:
        return 0.0
    return difflib.SequenceMatcher(None, x, y).ratio()


#: 「目标是独立个体」的谓词：不同目标天然是不同东西，不可能重复。
#:
#: 例：OWNS 下 `扇子` / `这张画` / `盆` —— 三件物品。
#: 即使某条没有 state，也不该当成「疑似重复」。
_INDIVIDUAL_PREDICATES = ("OWNS",)


def classify(group: list[dict], predicate: str = "") -> tuple[str, str]:
    """给一个同谓词组分类，返回 `(类别, 理由)`。"""
    targets = [str(g["target"] or "").strip() for g in group]
    states = [str(g["state"] or "").strip() for g in group]

    # 目标名完全相同 → 真重复
    if len(set(targets)) < len(targets):
        dup = [t for t in set(targets) if targets.count(t) > 1]
        return "same_target", f"目标名重复：{dup}"

    # 独立个体类谓词 + 目标各不相同 → 不同事物（不合并）
    if predicate in _INDIVIDUAL_PREDICATES and len(set(targets)) == len(targets):
        return "distinct", (
            f"{predicate} 下目标各不相同（{targets}）—— 不同事物，不是重复")

    # 有 state 为空 → 无法判断
    if any(not st for st in states):
        return "unknown", "有边没有 state，无法判断是否同义"

    best = 0.0
    pair = ("", "")
    for i in range(len(states)):
        for j in range(i + 1, len(states)):
            v = sim(states[i], states[j])
            if v > best:
                best, pair = v, (states[i], states[j])

    if best >= SYNONYM_HINT:
        return "likely_synonym", (
            f"state 相似度 {best:.2f}：{pair[0]!r} vs {pair[1]!r}")

    # 否定式同义（窄启发式）：两边都带否定标记。
    #
    # 实测：'没有主人，自己跑出来的' vs '无，野生无主' 字符相似度 0.12，
    # 但语义相同。纯相似度会把它判成「不同事项」—— 那是**漏判**。
    neg = [st for st in states if any(m in st for m in _NEGATIONS)]
    if len(neg) == len(states):
        return "likely_synonym", (
            "两边都含否定（疑似同义，字符相似度低但语义可能相同）："
            f"{part_join(states)}")

    return "distinct", (
        f"state 相似度仅 {best:.2f}，且无共同否定结构（不同事项）")


def part_join(states: list[str]) -> str:
    """把几条 state 拼成好读的一行。"""
    return " / ".join(repr(x) for x in states)


def build_report(edges: list[dict], namespace: str) -> str:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in edges:
        groups[(e["subject"], e["predicate"])].append(e)

    multi = {k: v for k, v in groups.items() if len(v) > 1}
    rows = []
    counts: dict[str, int] = defaultdict(int)
    for key, items in sorted(multi.items(), key=lambda kv: -len(kv[1])):
        kind, why = classify(items, key[1])
        counts[kind] += 1
        rows.append((key, items, kind, why))

    now = datetime.now(CN).strftime("%Y-%m-%d %H:%M")
    lines: list[str] = []
    lines.append(f"# 延伸事实去重审查报告\n")
    lines.append(f"> 生成时间：{now}（UTC+8）｜域：`{namespace}`")
    lines.append(f"> **本报告只读**：没有修改任何节点或边。\n")

    lines.append("## 总览\n")
    lines.append(f"- EXTENDS 边总数：**{len(edges)}**")
    lines.append(f"- 不同「主体 + 谓词」组合：**{len(groups)}**")
    lines.append(f"- 有多条边的组合：**{len(multi)}**\n")

    if not multi:
        lines.append("**没有任何同谓词组有多条边 —— 无需去重。**\n")
        return "\n".join(lines)

    lines.append("| 分类 | 组数 | 含义 |")
    lines.append("|---|---|---|")
    meaning = {
        "same_target": "目标名完全相同 → 真重复，可合并",
        "likely_synonym": "目标不同但 state 近似 → **需人工判断**",
        "distinct": "目标不同、state 不近似 → 不同事项，**不要合并**",
        "unknown": "有边缺 state → 无法判断",
    }
    for kind in ("same_target", "likely_synonym", "distinct", "unknown"):
        if counts.get(kind):
            lines.append(f"| `{kind}` | {counts[kind]} | {meaning[kind]} |")
    lines.append("")

    lines.append("## 逐组明细\n")
    for (subj, pred), items, kind, why in rows:
        lines.append(f"### `({subj}) —{pred}→` {len(items)} 条\n")
        lines.append(f"- 分类：**`{kind}`**")
        lines.append(f"- 理由：{why}\n")
        lines.append("| 目标 | state | 可靠性 | 原始关系名 |")
        lines.append("|---|---|---|---|")
        for it in items:
            st = str(it["state"] or "（空）")
            lines.append(
                f"| {it['target']} | {st} | {it['reliability']} | "
                f"{it['relation']} |")
        lines.append("")

    lines.append("## 结论与建议\n")
    if counts.get("same_target"):
        lines.append(
            f"- **{counts['same_target']} 组是真重复**（目标名相同），"
            "可以安全合并（保留可靠性最高的那条）。")
    if counts.get("likely_synonym"):
        lines.append(
            f"- **{counts['likely_synonym']} 组疑似同义**，但相似度只是提示 —— "
            "请人工确认后再决定。")
    if counts.get("distinct"):
        lines.append(
            f"- **{counts['distinct']} 组是不同事项**（如不同物件/不同侧面），"
            "合并会丢信息，**建议保留**。")
    if counts.get("unknown"):
        lines.append(
            f"- {counts['unknown']} 组缺 state，无法判断。")

    lines.append("")
    lines.append("### 为什么不自动合并")
    lines.append("")
    lines.append(
        "项目已有明确原则（`core/rrf.py` 的注释）：同一实体的两个版本必须都返回，"
        "把它们折成一条等于丢掉「变更」，而变更恰恰是记忆最该记住的信息。")
    lines.append("")
    lines.append(
        "延伸事实同理：`鱼鱼子` 现在「没有主人」，将来若「有主人」了，"
        "两条 state 并存才是变更历史。自动去重会把它抹掉。")
    lines.append("")
    lines.append(
        "另外，判断「两条 state 是不是一回事」属于模糊判断 —— "
        "本项目在泛词分类、人名判定上都有过误判记录，不适合让它自动删数据。")
    lines.append("")
    lines.append("### 自动分类的局限（务必知道）")
    lines.append("")
    lines.append(
        "本报告用**字符相似度 + 否定结构**两条启发式，都是保守的近似：")
    lines.append("")
    lines.append(
        "- **会漏判**：中文改写的同义句字符相似度可能极低。"
        "实测「没有主人，自己跑出来的」vs「无，野生无主」相似度只有 0.12，"
        "靠「两边都含否定」才被捞回来。")
    lines.append(
        "- **会误判**：同谓词下的不同侧面可能字面相近，"
        "但其实是不同事实（如「行为」vs「权限」）。")
    lines.append("")
    lines.append(
        "所以 `likely_synonym` **只表示「请人看一眼」**，"
        "不表示「确认重复」。`distinct` 也不保证真的不同。")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default="qq-10000000001-v2")
    ap.add_argument("--out", default="docs/satellite-dedup-review.md")
    args = ap.parse_args()

    settings = load_settings_from_project()
    edges = fetch_edges(settings, args.namespace)
    report = build_report(edges, args.namespace)

    out = Path("/mnt/e/PycharmProjects/amarantine") / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"边 {len(edges)} 条 → 报告写出 {out}")
    print(f"  （{out.stat().st_size} 字节，**未修改任何数据**）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
