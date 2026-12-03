#!/usr/bin/env python3
"""收紧判据：句首称呼 + 名字形状 + 回应方 @ 了 A。

## 上一版为什么全是噪声

正则 `(?:^|空格)...[。，！？]` 会匹配**任何短语**：
`响应错误:`、`failed:`、`来了来了。` 都被当成了称呼。

## 收紧后的判据

1. **位置**：消息**以候选开头**（`球。今天xxx` / `球，你今天`）
2. **形状**：1–6 字，且**不含**虚词/动词/代词
   （的 了 是 在 有 吗 呢 吧 啊 我 你 他 她 它 们 这 那 就 都 也 很）
3. **后面紧跟**句读：`。，！？、：` 或空白
4. 不是泛词、不是纯数字
5. **回应方 @ 了 A**（确认「我在回你」）

第 2 条是关键：`响应错误` 含「错/误」但不是虚词… 所以还要加第 6 条。

6. **名字形状**：候选必须是「已知出现过的人名」或「含人名首尾特征」
   —— 实测最有效的判据是：该候选在群里被当作**说话人**出现过，
   或它本身是图上已有的 `Person`/`Alias`。
   但这会漏掉「全新昵称」。
   折中：候选**不能**是动词短语 —— 用「是否含常见动词字」过滤。
"""
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.generic_terms import is_generic  # noqa: E402
from memory.core.speaker import parse_speaker  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")

#: 虚词 / 代词 / 助词 / 常见动词字 —— 出现在候选里就不是名字
STOP_CHARS = set("的了是在有吗呢吧啊我你他她它们这那就都也很不没有会和与跟"
                 "说问道叫来个去上下什么怎么怎样干吗么呀哦噢嗯呃啊嘛哈")
#: 常见动词（短语开头）—— 命中说明是句子不是称呼
VERB_PREFIX = ("响应", "失败", "报错", "错误", "来了", "走了", "行了", "好吧",
               "对啊", "是的", "可以", "没有", "一起", "怎么", "什么", "这样",
               "那样", "哪来", "声音", "跑", "戳", "喊", "叫", "问", "说")

con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT session_id, ts, text FROM raw_quote WHERE namespace=? "
    "ORDER BY session_id, ts", (NS,)).fetchall()
con.close()

# 群里出现过的说话人名（用于「这是个人」的判定）
speakers = {parse_speaker(str(t or "")) for _s, _ts, t in rows}
speakers.discard("")
speakers = {x for x in speakers if x}
print(f"原文 {len(rows)} 条，说话人 {len(speakers)} 个")

by_sess: dict[str, list] = defaultdict(list)
for sid, ts, text in rows:
    by_sess[str(sid)].append((str(ts or ""), str(text or "")))


def parse_ts(v: str) -> datetime | None:
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None


#: **句首**称呼：开头 1–6 字 + 紧跟句读
LEAD_CALL_RE = re.compile(
    r"^\s*([^\s@：:。，！？、]{1,6}?)\s*[。，！？、：:]")


def body_of(text: str) -> tuple[str, str]:
    sp = parse_speaker(text) or ""
    body = text.split("：", 1)[1] if "：" in text else text
    return sp, body


def name_like(c: str) -> bool:
    if len(c) < 2 or len(c) > 6:
        return False
    if c.isdigit() or is_generic(c):
        return False
    if any(ch in STOP_CHARS for ch in c):
        return False
    if any(c.startswith(v) for v in VERB_PREFIX):
        return False
    return True


WINDOW_S = 180
found: list[dict] = []
for sid, items in by_sess.items():
    items.sort()
    for i in range(len(items) - 1):
        ts1, t1 = items[i]
        sp1, body1 = body_of(t1)
        if not sp1 or "@" in body1:
            continue
        m = LEAD_CALL_RE.match(body1)
        if not m:
            continue
        cand = m.group(1).strip()
        if not name_like(cand):
            continue
        d1 = parse_ts(ts1)
        if not d1:
            continue
        for j in range(i + 1, min(i + 4, len(items))):
            ts2, t2 = items[j]
            sp2, body2 = body_of(t2)
            if not sp2 or sp2 == sp1:
                continue
            d2 = parse_ts(ts2)
            if not d2 or (d2 - d1).total_seconds() > WINDOW_S:
                break
            if f"@{sp1}" in t2:
                found.append({"session": sid, "ts": ts1, "caller": sp1,
                              "reply_by": sp2, "cand": cand,
                              "a": body1[:44], "b": body2[:44]})
                break

print(f"\n收紧后候选：{len(found)} 条")
print("=" * 80)
for f in found[:20]:
    print(f"  {f['ts'][:16]}  称呼={f['cand']!r} → 可能属于 {f['reply_by']!r}")
    print(f"    A：{f['a']}")
    print(f"    B：{f['b']}")

print()
print("=" * 80)
print("聚合（≥2 次才算有证据）")
print("=" * 80)
agg = Counter((f["cand"], f["reply_by"]) for f in found)
multi = [(k, n) for k, n in agg.items() if n >= 2]
print(f"  全部 {len(agg)} 组，其中 ≥2 次 {len(multi)} 组")
for (cand, who), n in sorted(multi, key=lambda x: -x[1])[:16]:
    print(f"    {cand!r:<12} → {who!r:<24}{n} 次")
