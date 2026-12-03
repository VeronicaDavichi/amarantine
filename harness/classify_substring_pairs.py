#!/usr/bin/env python3
"""把 26 组「短名 ⊂ 长名」按**合并安全性**分类。

## 为什么不能一刀切

- `海嗣 ⊂ 海嗣（考驾照/减肥中）` → 结构后缀，安全
- `Davichi ⊂ Veronica Davichi` → **Davichi 是韩国女团专名**，不能无条件合并
- `丝萝 ⊂ 群相册新增加了2张《白丝萝莉》[图片][图片]` → **长名本身是噪声**

三类规则不同，混着做必错。
"""
import base64
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()

#: 长名里出现这些 → 长名本身是抽取噪声，不该当人名
NOISE_MARKERS = ("[图片]", "[表情]", "[视频]", "群相册", "恭喜", "@全体",
                 "拍了拍", "揉了揉")
#: 结构后缀：短名 + 这些修饰 = 同一个人
SUFFIX_RE = re.compile(r"^[（(【\[_•·\s]*|\s*[）)】\]]*\s*$")
EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    return d["results"][0]["data"] if not d.get("errors") else []


rows = cy("""
MATCH (p:Person {namespace:$ns})
RETURN p.name AS name,
       count { (p)-[:INVOLVES|MENTIONS]-(:Event) } AS deg
""", {"ns": NS})
names = [(str(r["row"][0]), int(r["row"][1])) for r in rows if r["row"][0]]

pairs = []
for short, d1 in names:
    if len(short) < 2:
        continue
    for long, d2 in names:
        if short == long or len(long) - len(short) < 2:
            continue
        if short in long:
            pairs.append((short, d1, long, d2))

print(f"{'分类':<6}{'短名':<20}{'度':>5}  ⊂  {'长名':<28}{'度':>5}")
print("=" * 78)

buckets: dict[str, list] = {"A": [], "B": [], "C": []}
for short, d1, long, d2 in sorted(pairs, key=lambda x: -x[1]):
    # C：长名是噪声
    if any(m in long for m in NOISE_MARKERS):
        kind = "C"
    else:
        # 短名出现在长名里的位置
        idx = long.find(short)
        before = long[:idx]
        after = long[idx + len(short):]
        # A：短名在**开头**，后面是纯修饰（括号/emoji/下划线/数字/·）
        is_prefix = (idx == 0)
        tail_clean = (not after) or bool(
            re.match(r"^[\s（(【\[_·•\-0-9]", after)
            or EMOJI_RE.match(after)
        )
        if is_prefix and tail_clean:
            kind = "A"
        else:
            # B：拉丁专名、或短名在长名中段
            kind = "B"
    buckets[kind].append((short, d1, long, d2))
    print(f"{kind:<6}{short:<20}{d1:>5}  ⊂  {long:<28}{d2:>5}")

print()
print("=" * 78)
print("三类汇总")
print("=" * 78)
DESC = {
    "A": "结构后缀（短名+括号/emoji/下划线/数字）→ **安全合并**",
    "B": "短名在长名中段 / 拉丁专名 → **需语境，不能自动合并**",
    "C": "长名本身是噪声 → **该丢长名**，不是合并",
}
for k in ("A", "B", "C"):
    items = buckets[k]
    print(f"\n{k} 类 {len(items)} 组：{DESC[k]}")
    for short, d1, long, d2 in items:
        print(f"    {short} ⊂ {long}")

print(f"\n合计 {len(pairs)} 组")
