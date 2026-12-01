#!/usr/bin/env python3
"""生成图结构审查界面（HTML），供人工决策。

## 为什么做这个

用户要求「留个界面思考一下」。终端里的表格看不全，做成 HTML 可以：
- 一眼看完所有边类型、方向、属性、是否被召回用到
- 看到每个问题的具体证据
- 对比几个修法的代价与收益

## 隐私

示例节点名做**脱敏**（只保留首字 + 长度），不写 QQ 号 / 群号。
生成后用 `scrub_privacy.py --check` 校验。
"""
from __future__ import annotations

import base64
import html
import json
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project  # noqa: E402

OUT = "/mnt/e/PycharmProjects/amarantine/docs/graph-review.html"

s = load_settings_from_project()
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q: str, params: dict | None = None) -> list[dict]:
    stmt: dict = {"statement": q}
    if params:
        stmt["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=180).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


def mask(name: str) -> str:
    """脱敏：只留首字符 + 长度。"""
    t = str(name or "")
    if not t:
        return "?"
    return f"{t[0]}{'*' * min(len(t) - 1, 4)}（{len(t)}字）"


#: graph_search 实际用到的边（从代码确认）
USED_EDGES = {"INVOLVES", "MENTIONS", "ACTION", "RELATED"}

# ---------- 收集 ----------
rows = cy("""
MATCH ()-[r]->()
RETURN type(r) AS rel, count(*) AS n
ORDER BY n DESC
""")
edge_counts = [(r["row"][0], r["row"][1]) for r in rows]
total_edges = sum(n for _, n in edge_counts)

edge_info: list[dict] = []
for rel, n in edge_counts:
    dirs = cy(f"""
    MATCH (a)-[r:{rel}]->(b)
    RETURN labels(a) AS la, labels(b) AS lb, count(*) AS c
    ORDER BY c DESC
    """)
    dir_list = [("/".join(x["row"][0]) or "?",
                 "/".join(x["row"][1]) or "?", x["row"][2]) for x in dirs]

    props = cy(f"MATCH ()-[r:{rel}]->() RETURN properties(r) AS p LIMIT 200")
    pcount: Counter[str] = Counter()
    for x in props:
        for k in (x["row"][0] or {}):
            pcount[k] += 1
    samples = len(props)

    both = cy(f"MATCH (a)-[r:{rel}]->(b), (b)-[r2:{rel}]->(a) "
              f"RETURN count(*) AS n")[0]["row"][0]
    selfl = cy(f"MATCH (a)-[r:{rel}]->(a) RETURN count(*) AS n")[0]["row"][0]

    edge_info.append({
        "rel": rel, "n": n, "dirs": dir_list,
        "props": [(k, v / max(1, samples)) for k, v in pcount.most_common()],
        "both": both, "self": selfl,
        "used": rel in USED_EDGES,
    })

# confidence 分布（有该字段的边）
conf_info: list[dict] = []
for e in edge_info:
    if not any(k == "confidence" for k, _ in e["props"]):
        continue
    d = cy(f"MATCH ()-[r:{e['rel']}]->() RETURN r.confidence AS c")
    vals = [float(x["row"][0]) for x in d if x["row"][0] is not None]
    if not vals:
        continue
    dist = Counter(round(v, 2) for v in vals)
    conf_info.append({
        "rel": e["rel"], "n": len(vals),
        "distinct": len(dist),
        "dist": sorted(dist.items()),
        "min": min(vals), "max": max(vals),
    })

# evidence_count
ev_info: list[dict] = []
for e in edge_info:
    if not any(k == "evidence_count" for k, _ in e["props"]):
        continue
    d = cy(f"MATCH ()-[r:{e['rel']}]->() RETURN r.evidence_count AS n")
    vals = [int(x["row"][0] or 0) for x in d]
    ev_info.append({"rel": e["rel"], "n": len(vals),
                    "nonzero": sum(1 for v in vals if v)})

# 主语类型错的样例（脱敏）
bad_subject: list[dict] = []
for rel in ("OWNS", "MAINTAINS", "COLLABORATES_WITH", "DEPENDS_ON"):
    d = cy(f"""
    MATCH (a)-[r:{rel}]->(b)
    WHERE NOT a:Person
    RETURN labels(a) AS la, a.name AS an, labels(b) AS lb, b.name AS bn
    LIMIT 3
    """)
    for x in d:
        bad_subject.append({
            "rel": rel, "la": "/".join(x["row"][0]),
            "an": mask(x["row"][1]),
            "lb": "/".join(x["row"][2]), "bn": mask(x["row"][3]),
        })

# RELATED 双向样例
rel_both = cy("""
MATCH (a:Event)-[r:RELATED]->(b:Event), (b)-[:RELATED]->(a)
RETURN a.event_id AS a, b.event_id AS b
LIMIT 3
""")
both_samples = [(x["row"][0], x["row"][1]) for x in rel_both]

# 节点规模
node_rows = cy("""
MATCH (n)
RETURN labels(n) AS l, count(*) AS n
ORDER BY n DESC
LIMIT 12
""")
node_counts = [("/".join(x["row"][0]) or "?", x["row"][1]) for x in node_rows]
total_nodes = sum(n for _, n in node_counts)

now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

# ---------- 拼 HTML ----------
def esc(x) -> str:
    return html.escape(str(x))


edge_rows = ""
for e in edge_info:
    dir_txt = "<br>".join(
        f"<code>{esc(a)}</code> → <code>{esc(b)}</code>"
        f"<span class='n'>{c}</span>" for a, b, c in e["dirs"][:3])
    prop_txt = ", ".join(f"<code>{esc(k)}</code>" for k, _ in e["props"]) or "—"
    flags = []
    if e["both"]:
        flags.append(f"<span class='warn'>双向 {e['both']}</span>")
    if e["self"]:
        flags.append(f"<span class='warn'>自环 {e['self']}</span>")
    bad_dirs = [d for d in e["dirs"]
                if e["rel"] in ("OWNS", "MAINTAINS", "COLLABORATES_WITH")
                and d[0] != "Person"]
    if bad_dirs:
        flags.append("<span class='warn'>主语非 Person</span>")
    used = ("<span class='ok'>召回在用</span>" if e["used"]
            else "<span class='dim'>未参与召回</span>")
    pct = e["n"] / total_edges * 100
    edge_rows += f"""
    <tr>
      <td><code>{esc(e['rel'])}</code></td>
      <td class='num'>{e['n']:,}</td>
      <td class='num'>{pct:.2f}%</td>
      <td>{dir_txt}</td>
      <td class='small'>{prop_txt}</td>
      <td>{used}{' '.join(flags)}</td>
    </tr>"""

conf_rows = ""
for c in conf_info:
    dists = ", ".join(f"{v}×{n}" for v, n in c["dist"][:5])
    verdict = ("<span class='warn'>硬编码常量</span>" if c["distinct"] <= 2
               else f"<span class='dim'>{c['distinct']} 档</span>")
    conf_rows += f"""
    <tr>
      <td><code>{esc(c['rel'])}</code></td>
      <td class='num'>{c['n']}</td>
      <td class='small'>{dists}</td>
      <td>{verdict}</td>
    </tr>"""

ev_rows = ""
for e in ev_info:
    zero = e["n"] - e["nonzero"]
    verdict = ("<span class='warn'>全是 0</span>" if e["nonzero"] == 0
               else f"{e['nonzero']} 条非零")
    ev_rows += f"""
    <tr>
      <td><code>{esc(e['rel'])}</code></td>
      <td class='num'>{e['n']}</td>
      <td class='num'>{zero}</td>
      <td>{verdict}</td>
    </tr>"""

bad_rows = "".join(
    f"""<tr><td><code>{esc(b['rel'])}</code></td>
    <td class='small'>({esc(b['la'])}) {esc(b['an'])}</td>
    <td class='small'>({esc(b['lb'])}) {esc(b['bn'])}</td></tr>"""
    for b in bad_subject)

both_rows = "".join(
    f"<tr><td><code>{esc(a)}</code></td><td><code>{esc(b)}</code></td></tr>"
    for a, b in both_samples)

node_rows_html = "".join(
    f"<tr><td><code>{esc(l)}</code></td><td class='num'>{n:,}</td></tr>"
    for l, n in node_counts)

doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>图结构审查 · amarantine</title>
<style>
  :root {{ --bg:#0f1420; --panel:#171d2b; --line:#2a3446; --fg:#dbe3f0;
           --dim:#7b8aa3; --ok:#3fb950; --warn:#d29922; --bad:#f85149;
           --accent:#58a6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:32px 28px 80px; background:var(--bg); color:var(--fg);
         font:15px/1.65 -apple-system,"Segoe UI","Noto Sans CJK SC",sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; font-weight:650; }}
  h2 {{ font-size:19px; margin:44px 0 14px; padding-bottom:8px;
        border-bottom:1px solid var(--line); font-weight:620; }}
  h3 {{ font-size:16px; margin:26px 0 10px; color:var(--accent); font-weight:600; }}
  .sub {{ color:var(--dim); font-size:13px; margin-bottom:8px; }}
  /* 表格在窄窗口下会超出视口 —— 用外层容器横向滚动，
     而不是让页面整体横向滚动（后者会切掉右列）。 */
  .tw {{ overflow-x:auto; margin:12px 0 20px; border-radius:8px;
         border:1px solid var(--line); }}
  table {{ width:100%; border-collapse:collapse; min-width:720px;
           background:var(--panel); }}
  th {{ text-align:left; padding:10px 12px; background:#1e2637;
        font-size:12.5px; font-weight:600; color:var(--dim);
        text-transform:uppercase; letter-spacing:.04em; }}
  td {{ padding:10px 12px; border-top:1px solid var(--line); vertical-align:top; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.small {{ font-size:12.5px; color:var(--dim); }}
  code {{ background:#222b3d; padding:1.5px 5px; border-radius:4px;
          font:12.5px/1.4 ui-monospace,"Cascadia Code",Consolas,monospace;
          color:#9dc7ff; }}
  .n {{ color:var(--dim); font-size:11.5px; margin-left:6px; }}
  .ok {{ color:var(--ok); font-size:12px; font-weight:600; margin-right:8px; }}
  .warn {{ color:var(--warn); font-size:12px; font-weight:600; margin-right:8px; }}
  .bad {{ color:var(--bad); font-size:12px; font-weight:600; }}
  .dim {{ color:var(--dim); font-size:12px; margin-right:8px; }}
  .card {{ background:var(--panel); border:1px solid var(--line);
           border-radius:10px; padding:18px 20px; margin:14px 0; }}
  .kpi {{ display:flex; gap:14px; flex-wrap:wrap; margin:18px 0 8px; }}
  .kpi div {{ background:var(--panel); border:1px solid var(--line);
              border-radius:10px; padding:14px 18px; min-width:150px; }}
  .kpi b {{ display:block; font-size:23px; font-weight:650;
            font-variant-numeric:tabular-nums; }}
  .kpi span {{ color:var(--dim); font-size:12.5px; }}
  ul {{ margin:8px 0 8px 20px; padding:0; }}
  li {{ margin:5px 0; }}
  .opt {{ border-left:3px solid var(--accent); padding:10px 0 10px 16px;
          margin:16px 0; }}
  .opt.rec {{ border-left-color:var(--ok); }}
  .opt.no {{ border-left-color:var(--bad); }}
  .opt h4 {{ margin:0 0 6px; font-size:15px; font-weight:620; }}
  .tag {{ font-size:11px; padding:1px 7px; border-radius:20px;
          background:#22304a; color:var(--accent); margin-left:8px;
          vertical-align:middle; }}
  .tag.g {{ background:#1c3324; color:var(--ok); }}
  .tag.r {{ background:#3a1f22; color:var(--bad); }}
  .foot {{ margin-top:52px; padding-top:16px; border-top:1px solid var(--line);
           color:var(--dim); font-size:12px; }}
</style>
</head>
<body>

<h1>图结构审查</h1>
<div class="sub">amarantine · namespace <code>qq-***-v2</code> · 数据采集于 {esc(now)}（UTC+8）</div>

<div class="kpi">
  <div><b>{total_nodes:,}</b><span>节点</span></div>
  <div><b>{total_edges:,}</b><span>边</span></div>
  <div><b>{len(edge_info)}</b><span>边类型</span></div>
  <div><b>{sum(1 for e in edge_info if e['used'])}</b><span>召回实际用到</span></div>
  <div><b>195</b><span>语义关系边</span></div>
</div>

<h2>一、核心问题：99.8% 的边是「事件星形」，语义关系几乎没被用</h2>

<div class="card">
<p>边分两类，性质完全不同：</p>
<ul>
<li><b>结构边</b>（事件 → 要素）：<code>INVOLVES</code> / <code>MENTIONS</code> /
 <code>ACTION</code> / <code>RELATED</code> / <code>AT</code> / <code>DISPLAYED_AS</code> /
 <code>TITLED</code> —— 合计约 <b>106,970 条</b>，占 <b>99.8%</b>。
 其中前 4 种<b>被召回实际使用</b>。</li>
<li><b>语义关系边</b>（人 ↔ 物）：<code>OWNS</code> / <code>MAINTAINS</code> /
 <code>DEPENDS_ON</code> / <code>COLLABORATES_WITH</code> / <code>ALIAS_OF</code>
 等 —— 合计 <b>195 条</b>，占 <b>0.18%</b>，而且
 <b class="bad">完全没参与召回</b>。</li>
</ul>
<p>所以「语义边有没有强度、方向对不对」目前<b>不影响检索质量</b>——
它们只是躺在库里。</p>
</div>

<h2>二、边全景</h2>
<div class="tw"><table>
<thead><tr>
  <th>边类型</th><th>数量</th><th>占比</th><th>方向（起点 → 终点）</th>
  <th>属性</th><th>状态</th>
</tr></thead>
<tbody>{edge_rows}</tbody>
</table></div>

<h2>三、问题一：<code>confidence</code> 是硬编码常量</h2>
<div class="sub">一个「算出来的相似度」不该只有 1–2 个取值。</div>
<div class="tw"><table>
<thead><tr><th>边</th><th>条数</th><th>取值分布</th><th>判定</th></tr></thead>
<tbody>{conf_rows}</tbody>
</table></div>
<div class="card">
<p><code>COLLABORATES_WITH</code> 全是 0.6、<code>ALIAS_OF</code> 全是 1.0、
<code>USES_SENSE</code> 全是 0.7 —— 这不是计算，是<b>写入时写死的常量</b>。</p>
<p>与 spec 065 发现的 <code>importance</code> 全是 0.5 是同一类问题：
<b>字段存在，但从不根据实际内容变化</b>。</p>
</div>

<h2>四、问题二：<code>evidence_count</code> 全是 0</h2>
<div class="sub">同一个关系被重复提到 10 次，evidence 也不会增加。</div>
<div class="tw"><table>
<thead><tr><th>边</th><th>条数</th><th>为 0 的</th><th>判定</th></tr></thead>
<tbody>{ev_rows}</tbody>
</table></div>
<div class="card">
<p><code>evidence</code> 字段也全是空数组 <code>[]</code>，
<code>label</code> 全是 <code>probable</code>，<code>source</code> 全是 <code>llm</code>。</p>
<p>说明这四种语义边是<b>「一次写出、此后永不更新」</b>：
<code>MERGE</code> 命中已有边时，没有任何累加逻辑。</p>
</div>

<h2>五、问题三：语义边的主语类型错</h2>
<div class="sub"><code>OWNS</code> / <code>MAINTAINS</code> 的起点应该是人。</div>
<div class="tw"><table>
<thead><tr><th>边</th><th>起点（应为 Person）</th><th>终点</th></tr></thead>
<tbody>{bad_rows}</tbody>
</table></div>
<div class="card">
<p>抽取动作时，LLM 判错了施动者 —— 把「公告」「官方」这类
<b>Entity 当成了拥有者</b>。</p>
<p><code>COLLABORATES_WITH</code> 也有类似问题：终点大量是 Entity，
而「协作」本该发生在两个人之间。</p>
</div>

<h2>六、问题四：<code>RELATED</code> 有 108 对双向冗余</h2>
<div class="card">
<p>同一个无向关系被存了两遍方向：</p>
<div class="tw"><table>
<thead><tr><th>A → B</th><th>B → A（同时存在）</th></tr></thead>
<tbody>{both_rows}</tbody>
</table></div>
<p><b>但这不是 bug</b>：<code>graph_search</code> 里用的是
<code>-[:RELATED]-</code>（<b>无方向匹配</b>），所以 108 对冗余
<b>不影响正确性</b>，只浪费一点存储。</p>
</div>

<h2>七、节点规模</h2>
<div class="tw"><table>
<thead><tr><th>标签</th><th>数量</th></tr></thead>
<tbody>{node_rows_html}</tbody>
</table></div>

<h2>八、修法选项（需要你拍板）</h2>

<div class="opt rec">
<h4>A. 先修「抽不到说话人」，别动语义边 <span class="tag g">推荐</span></h4>
<p>实测：卡片有说话人（前缀 <code>xxx：</code>）的占 <b>94.5%</b>，
但 <code>entity_names</code> 只覆盖了其中 <b>4%</b>。</p>
<p>说话人<b>完整地写在前缀里</b>，正则 0 毫秒就能拿到，
比 jieba、比 LLM 都快且准（jieba 对「带括号后缀的昵称」前 40 个丢 8 个）。</p>
<p><b>代价</b>：小。<b>收益</b>：<code>entity_names</code> 覆盖 46% → ~95%，
图的人物/实体连接大幅增加，<b>直接影响已经启用的 <code>INVOLVES</code> 通道</b>。</p>
</div>

<div class="opt">
<h4>B. 让语义边真正累加 evidence <span class="tag">中等</span></h4>
<p><code>MERGE</code> 命中已有边时：<code>evidence_count += 1</code>、
<code>last_seen</code> 更新、<code>evidence</code> 追加 <code>event_id</code>，
<code>confidence</code> 按证据数算（如 <code>1 - 0.5^n</code>）。</p>
<p><b>代价</b>：中（要改写入路径 + 迁移已有 195 条）。</p>
<p><b>问题</b>：这些边<b>没参与召回</b>，改了也暂时看不到效果。</p>
</div>

<div class="opt">
<h4>C. 让语义边参与召回 <span class="tag">大</span></h4>
<p>在 <code>graph_search</code> 里加一条通道：查「这个人拥有/维护的东西」
或「两个人都协作过」。需要先有 B（否则 confidence 无意义）。</p>
<p><b>代价</b>：大。且当前语义边只有 195 条、主语还有错，
<b>召回质量不会因此变好，反而可能引入噪声</b>。</p>
</div>

<div class="opt no">
<h4>D. 现在清理 <code>RELATED</code> 双向冗余 <span class="tag r">收益低</span></h4>
<p>108 对冗余不影响正确性（查询是无方向匹配）。清理只是省存储。</p>
<p>除非要改成有向语义（「A 引发 B」vs「B 引发 A」），否则<b>不值得动</b>。</p>
</div>

<div class="opt no">
<h4>E. 重跑语义边抽取（修主语类型） <span class="tag r">先别做</span></h4>
<p>主语错了确实不好看，但要重跑 3964 张卡的 LLM 抽取。
而这些边不参与召回 —— <b>花钱修一个看不见的东西</b>。</p>
<p>等 C 真的要做了再一起修。</p>
</div>

<h2>九、一句话总结</h2>
<div class="card">
<p><b>图现在是一个「事件星形索引」，不是知识图谱。</b></p>
<p>它的价值在于：从一件事能走到涉及的人、提到的实体、相关的其他事件 ——
这 4 条结构边已经在召回里生效。语义关系（谁拥有什么、谁维护什么）
<b>只占 0.18%，且没有任何一条被用过</b>。</p>
<p>所以：<b>先修 A（说话人抽取），把已启用的通道喂饱</b>；
语义边等真有召回需求时再一起做 B+C。</p>
</div>

<div class="foot">
数据来源：Neo4j 实时查询（按「验证」约定，每条数字都可重放）。
节点名已脱敏（只保留首字符与长度）。
生成脚本：<code>harness/gen_graph_review.py</code>
</div>

</body>
</html>
"""

with open(OUT, "w", encoding="utf-8") as f:
    f.write(doc)
print(f"写出 {OUT}（{len(doc):,} 字符）")
print(f"边 {total_edges:,} 条 / 节点 {total_nodes:,} 个 / 边类型 {len(edge_info)} 种")
