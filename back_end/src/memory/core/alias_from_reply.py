"""从「A 用称呼点人 → B 引用回应」推断 B 的别名（spec 080）。

## 用户的判据

> 是否可以通过 a 用某个名称叫了 b，然后 b 响应了，就认为 b 可能有这个名称的别名
> 但置信度不要太高，只有反复触发这个过程才拉高置信度

给的例子：

```
A：球。今天xxx            ← A 用称呼 "球"，没 @ 任何人
B：【引用 A 这条】是这样的   ← B 明确引用 A 的那条消息
```

→ 「球」可能是 B 的别名。

## 为什么这个信号比「句子里出现名字」可信

早期试过只看「A 的句子里有名字 + 下一条来自 B」，结果全是噪声：

```
称呼='响应错误' → 可能属于 '小⑨'
称呼='failed'   → 可能属于 '小⑨'
称呼='来了来了' → 可能属于 '爱丽希雅的狗'
```

因为「句子里出现某个词」和「在叫某人」完全是两件事。

加上**引用关系**才成立：B **主动引用了 A 那条具体消息**，
等于说「我在回你这条」。这是结构化的锚点，不靠猜。

## 为什么置信度必须低起点

单一触发可能是巧合：A 在叫别人，B 只是顺手引用来插话。
所以：

- 起点 `0.25`（**低于** `uncertain` 的 0.4 —— 第 1 次不成边，只记候选）
- 重复触发才涨；用既有的 `saturating_confidence(prior, n, tau)`
- **永远不给 `exact`** —— 那是「用户自己说」的专属（`ALIAS_CONFIDENCE` 已表达这一点）

实测曲线（`tau=3`，取 3 而非 2 —— 用户要「反复触发才拉高」）：

| 触发次数 | 置信度 | 等级 |
|---|---|---|
| 1 | 0.250 | 不成边（候选）|
| 2 | 0.463 | `uncertain` |
| 3 | 0.615 | `uncertain` |
| 5 | 0.802 | `probable` |
| 7 | 0.899 | `probable` |
| 10 | 0.963 | `probable` |

## 方向

`canonical` = **回应者**（B），`alias` = **被称呼的词**（X）。
这与项目既有约定一致：本名是被叫的那个人，称呼是别人对他的叫法。

## 不做什么

- 不处理「A 在叫别人、B 插话」的情况 —— 那靠重复触发把置信度压住
- 不把 `exact` 发出去
- 不直接写库：本模块只产出 claim，落库由 `append_alias_edges` 负责
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

from memory.core.edge_confidence import saturating_confidence
from memory.core.generic_terms import is_generic
from memory.core.speaker import parse_speaker
from memory.models.event_card import (
    ALIAS_PROBABLE,
    ALIAS_PROBABLE_MIN,
    ALIAS_UNCERTAIN,
    AliasClaim,
)

logger = logging.getLogger("memory.alias_from_reply")

#: 各来源的单次触发先验。
#:
#: `mention` 取 0.7：用户认定「@账号 + 紧邻称呼」是 100% 别名，
#: 但实测整体仍有噪声（`@Ling 先生`/`@美丽的怪物 草`），且正则可能切错。
#: 曲线：n=1 → 0.700 uncertain / n=2 → 0.785 / n=3 → 0.846 probable。
PRIORS: dict[str, float] = {"reply": 0.25, "mention": 0.70}

#: 单次触发时的初始置信度（`reply` 来源，向后兼容）。**低于 `uncertain` 的 0.4**，
#: 意思是「第 1 次只记候选，不建边」——用户要求「置信度不要太高」。
PRIOR_CONFIDENCE = 0.25

#: 证据饱和时间常数。`tau=2` 时第 2 次就到 0.475。
TAU = 3.0

#: 称呼候选的最大长度
MAX_ALIAS_LEN = 6

#: 称呼候选里**不能出现**的字（虚词/代词/助动词）。
#: 有这些字基本就是句子片段而不是名字。
STOP_CHARS = frozenset(
    "的了是在有吗呢吧啊我你他她它们这那就都也很不没会与跟"
    "说问道叫来个去上下什么怎么怎样干么呀哦噢嗯呃嘛哈着过得了"
)

#: 以这些开头的**不是称呼**（实测噪声来源）
NON_NAME_PREFIXES: tuple[str, ...] = (
    "响应", "失败", "报错", "错误", "来了", "走了", "行了", "好吧",
    "对啊", "是的", "可以", "没有", "一起", "怎么", "什么", "这样",
    "那样", "哪来", "声音", "欢迎", "然后", "因为", "所以", "但是",
    "不过", "其实", "确实", "应该", "可能", "现在", "刚才", "已经",
)

#: 称呼后面的句读
VOCATIVE_SEPS = "。，！？、：:,\n"

#: 单字感叹词 —— 永远不是人名。
#: 实测 `哇，那大佬能看看仓库链接吗` 会被误当称呼。
INTERJECTIONS = frozenset("哇啊哦嗯喂欸嘿哈呀诶哎唉噢喔咦唔哼呵嘎呗呐咧咯嘞")

#: 候选里出现这些字 → 是动词短语不是名字。
#: 实测 `写代码，这我熟。` 里的「写代码」。
VERB_CHARS = frozenset(
    "写做看想要用拿放跑走坐吃喝说笑骂打听叫问找卖给送帮带开闭念读"
    "习练修改删增查试弄搞干"
)

#: 候选在语料里的消息级出现率超过这个值 → 当普通词拒掉。
#:
#: 名字是低频的；`高度近视` / `emmm` 这类会大量出现。
MAX_DF_RATIO = 0.02

#: 被引用的句子最多这么长才可能是「呼语」。
#: 呼语开头的句子通常不长，但**不能太严** —— 实测真实案例
#: `乌角鲨，你现在还有想伤害自己的念头吗`（18 字）被 16 字门槛误杀。
#: 精度靠「句首 + 紧跟句读 + 动词/感叹词黑名单」保证，不靠长度。
MAX_QUOTED_LEN = 30


@dataclass(frozen=True)
class ReplyEvidence:
    """一次「称呼 → 回应」的证据。"""

    #: 被称呼的词（候选别名）
    alias: str
    #: 回应者（候选本名）
    canonical: str
    #: 称呼者的名字（引用方）
    caller: str
    #: 被引用的原文
    quoted_text: str
    #: 回应时间
    ts: str
    #: 证据来源：`reply`（引用回应）/ `mention`（@+紧邻称呼）。
    #: 两者先验不同 —— @+称呼是显式绑定，比引用回应强得多。
    source: str = "reply"
    #: 触发这条证据的消息 id。**去重键** —— 同一消息重复记录不算新触发，
    #: 否则重跑脚本就会把「第 1 次」刷成「第 10 次」。
    msg_id: str = ""


#: 尊称/称谓 —— 不是别名（`@Ling 先生`）
TITLES = frozenset({
    "先生", "女士", "小姐", "老师", "老板", "大佬", "老大", "兄弟", "姐妹",
    "姐姐", "哥哥", "妹妹", "弟弟", "阿姨", "叔叔", "师傅", "师父", "群主",
    "管理", "管理员", "馆长", "园长", "哥们", "老哥", "老姐", "亲",
})

#: 网络语/语气词 —— 不是别名（`@美丽的怪物 草`）
SLANG = frozenset({
    "草", "靠", "卧槽", "我超", "离谱", "好家伙", "绝了", "笑死", "牛啊",
    "牛批", "厉害", "行吧", "算了", "确实", "真的", "假的", "哈哈", "嗯嗯",
})

#: `@账号` 后面必须跟空白，再紧跟「称呼 + 句读」。
#:
#: **必须有空白**：否则贪心匹配会回溯，把 `@乌角鲨邀请您加入大群` 切成
#: `@乌角鲨邀请您加入大` + 称呼 `群`（实测踩过）。
_MENTION_VOCATIVE_RE = None  # 延迟编译，见 _mention_re()


def _mention_re():
    global _MENTION_VOCATIVE_RE
    if _MENTION_VOCATIVE_RE is None:
        import re as _re
        _MENTION_VOCATIVE_RE = _re.compile(
            r"@([^\s@，。！？:：]{1,24})"      # @账号（不含空白/标点）
            r"[\s\u3000]+"                  # **必须有空白**
            r"([\u4e00-\u9fa5A-Za-z0-9_]{1,6})"   # 紧邻的称呼
            r"\s*[，。！？,]"                      # 后面是句读
        )
    return _MENTION_VOCATIVE_RE


def extract_mention_aliases(text: str) -> list[tuple[str, str]]:
    """从一条消息里抽「@账号 + 紧邻称呼」对。

    Args:
        text: 消息正文（可含 `说话人：` 前缀，会被忽略）。

    Returns:
        `[(at_name, alias), ...]`。**可能为空**。

    Examples:
        >>> extract_mention_aliases("@Valhalla 加雷斯，看看你的")
        [('Valhalla', '加雷斯')]
        >>> extract_mention_aliases("@Ling 先生，你来了")
        []
    """
    body = _body(text)
    out: list[tuple[str, str]] = []
    for mt in _mention_re().finditer(body):
        at_name = mt.group(1).strip()
        voc = mt.group(2).strip()
        if not at_name or not voc or at_name == voc:
            continue
        # 尊称/网络语不是别名
        if voc in TITLES or voc in SLANG:
            continue
        if not _looks_like_name(voc):
            continue
        # @名里已经包含这个称呼 → 是同名截断，不是别名
        if voc in at_name:
            continue
        out.append((at_name, voc))
    return out


def extract_vocative(text: str) -> str | None:
    """从句首提取称呼候选。

    只认**句首**：`球。今天xxx` / `球，你来了`。
    不认句中的词 —— 实测那会把任意短语当称呼。

    Args:
        text: 候选原文（已去掉说话人前缀）。

    Returns:
        称呼候选，或 `None`（不像称呼）。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    # 句首的 @ / 表情 / 引号先剥掉
    raw = raw.lstrip("@＠ \t\u3000\"'“”「」【】")
    if not raw:
        return None
    # 逐个字符读，遇到句读就断
    buf: list[str] = []
    for ch in raw:
        if ch in VOCATIVE_SEPS or ch.isspace():
            break
        buf.append(ch)
        if len(buf) > MAX_ALIAS_LEN:
            return None
    cand = "".join(buf).strip()
    if not cand or len(cand) < 1 or len(cand) > MAX_ALIAS_LEN:
        return None
    # 句读必须紧跟在后面（`球。` 而不是 `球是...`）
    rest = raw[len(buf):]
    if not rest or rest[0] not in VOCATIVE_SEPS:
        return None
    return cand if _looks_like_name(cand) else None


def _looks_like_name(cand: str) -> bool:
    """名字形状判定：长度、非数字、非泛词、无虚词、非句子开头。"""
    if len(cand) < 1 or len(cand) > MAX_ALIAS_LEN:
        return False
    if cand.isdigit():
        return False
    if is_generic(cand):
        return False
    if any(ch in STOP_CHARS for ch in cand):
        return False
    if any(cand.startswith(p) for p in NON_NAME_PREFIXES):
        return False
    # 单字感叹词（`哇`/`啊`/`哦`）永远不是人名
    if len(cand) == 1 and cand in INTERJECTIONS:
        return False
    # 多字候选含动词字 → 动词短语（`写代码`/`想吃鱼`）
    if len(cand) >= 2 and any(ch in VERB_CHARS for ch in cand):
        return False
    # **中文候选限 4 字**。昵称很少超过 4 个汉字，而 5–6 字几乎都是
    # 句子片段 —— 实测漏过一个 `肘击听着疼，不过我这尾巴挺硬`。
    if all("\u4e00" <= ch <= "\u9fff" for ch in cand) and len(cand) > 4:
        return False
    # 纯拉丁但全大写/全小写常见词也容易误判，长度 <=2 的英文不认
    if cand.isascii() and len(cand) <= 2:
        return False
    return True


def _body(text: str) -> str:
    """去掉 `说话人：` 前缀。"""
    t = str(text or "")
    return t.split("：", 1)[1] if "：" in t else t


def collect_evidence(
    messages: list[dict],
) -> list[ReplyEvidence]:
    """从带引用字段的消息列表里收集证据。

    Args:
        messages: 每条含 `msg_id` / `ts` / `sender` / `text` /
            `reply_to` / `reply_summary`。缺字段的会被跳过（不报错）。

    Returns:
        证据列表。**可能为空** —— 引用数据稀疏时这是正常的。
    """
    by_id: dict[str, dict] = {}
    for m in messages:
        mid = m.get("msg_id")
        if mid:
            by_id[str(mid)] = m

    out: list[ReplyEvidence] = []
    for m in messages:
        reply_to = m.get("reply_to")
        if not reply_to:
            continue
        replier = str(m.get("sender") or "").strip()
        if not replier:
            continue

        # 被引用的原文：优先按 id 取（准确），否则用 QQ 给的 summary
        quoted_msg = by_id.get(str(reply_to))
        quoted_text = ""
        caller = ""
        if quoted_msg:
            quoted_text = str(quoted_msg.get("text") or "")
            caller = str(quoted_msg.get("sender") or "").strip()
        if not quoted_text:
            quoted_text = str(m.get("reply_summary") or "")
        if not caller:
            # summary 里可能带 `说话人：` 前缀
            sp = parse_speaker(quoted_text)
            caller = sp or ""

        # 自己引用自己 = 补发/编辑，不是称呼
        if caller and caller == replier:
            continue

        # **被引用的必须是短呼语**：长句开头的词不是称呼。
        # 实测 `哇，那大佬能看看仓库链接吗`（13 字）开头的「哇」被误判。
        quoted_body = _body(quoted_text).strip()
        if len(quoted_body) > MAX_QUOTED_LEN:
            continue
        cand = extract_vocative(quoted_body)
        if not cand:
            continue
        # 称呼不能是回应者自己的名字（那是直呼其名，不是别名）
        if cand == replier:
            continue
        # 也不能是称呼者的名字
        if caller and cand == caller:
            continue

        out.append(ReplyEvidence(
            alias=cand,
            canonical=replier,
            caller=caller,
            quoted_text=quoted_text[:120],
            ts=str(m.get("ts") or ""),
            msg_id=str(m.get("msg_id") or ""),
        ))
    return out


def collect_mention_evidence(messages: list[dict]) -> list[ReplyEvidence]:
    """收集「@账号 + 紧邻称呼」证据（强信号）。

    与 `collect_evidence`（引用回应）并列，但 `source="mention"`、
    先验更高。

    Args:
        messages: 每条含 `msg_id` / `ts` / `sender` / `text`。

    Returns:
        证据列表；`canonical` 记为 **@ 的账号名**（这是显式绑定的一半）。
    """
    out: list[ReplyEvidence] = []
    for m in messages:
        text = str(m.get("text") or "")
        if "@" not in text:
            continue
        pairs = extract_mention_aliases(text)
        if not pairs:
            continue
        sender = str(m.get("sender") or "").strip()
        for at_name, alias in pairs:
            # 自己 @ 自己还用别的名字叫 = 自陈别名，也算
            out.append(ReplyEvidence(
                alias=alias,
                canonical=at_name,
                caller=sender,
                quoted_text=text[:120],
                ts=str(m.get("ts") or ""),
                source="mention",
                msg_id=str(m.get("msg_id") or ""),
            ))
    return out


def document_frequency(candidates: set[str],
                       messages: list[dict]) -> dict[str, int]:
    """统计每个候选在多少条消息里出现过（消息级 DF）。"""
    text_lower = "\n\x00\n".join(
        str(m.get("text") or "") for m in messages).lower()
    if not text_lower:
        return {c: 0 for c in candidates}
    chunks = text_lower.split("\n\x00\n")
    out: dict[str, int] = {}
    for c in candidates:
        cl = c.lower()
        out[c] = sum(1 for ch in chunks if cl in ch)
    return out


def confidence_for(n: int, prior: float = PRIOR_CONFIDENCE) -> float:
    """n 次触发后的置信度（`n>=1`）。

    Args:
        n: 触发次数。
        prior: 该来源的单次先验（见 `PRIORS`）。
    """
    return saturating_confidence(prior, max(1, int(n)), TAU)


def prior_for(sources: set[str]) -> float:
    """一组证据里取**最强的先验**（mention 压过 reply）。"""
    if not sources:
        return PRIOR_CONFIDENCE
    return max(PRIORS.get(x, PRIOR_CONFIDENCE) for x in sources)


def label_for(conf: float) -> str | None:
    """置信度 → 等级。**`exact` 永远不发**。

    Returns:
        `"probable"` / `"uncertain"`，或 `None` 表示「还不够，只留候选」。
    """
    if conf >= ALIAS_PROBABLE_MIN:
        return ALIAS_PROBABLE
    if conf >= 0.4:                     # ALIAS_CONFIDENCE[uncertain]
        return ALIAS_UNCERTAIN
    return None


def build_claims(
    evidence: list[ReplyEvidence],
    *,
    min_evidence: int = 2,
    messages: list[dict] | None = None,
    max_df_ratio: float = MAX_DF_RATIO,
) -> tuple[list[AliasClaim], list[dict]]:
    """聚合证据 → 别名声明。

    Args:
        evidence: `collect_evidence` 的输出。
        min_evidence: 至少几次触发才产出声明。默认 2 ——
            用户要求「置信度不要太高」，第 1 次只记候选。

    Returns:
        `(claims, candidates)`：

        - `claims`：够格的声明，可直接喂 `append_alias_edges`
        - `candidates`：**没够格的候选**（含只触发 1 次的），
          供排查「为什么没建边」
    """
    grouped: dict[tuple[str, str], list[ReplyEvidence]] = defaultdict(list)
    for e in evidence:
        grouped[(e.alias, e.canonical)].append(e)

    # 常见词过滤：名字是低频的，`高度近视`/`emmm` 会大量出现
    dfs: dict[str, int] = {}
    total_msgs = len(messages or [])
    if messages:
        dfs = document_frequency({a for a, _c in grouped}, messages)

    claims: list[AliasClaim] = []
    candidates: list[dict] = []
    for (alias, canonical), items in grouped.items():
        n = len(items)
        prior = prior_for({x.source for x in items})
        # **词频过高 → 普通词，不是名字**
        if total_msgs and dfs.get(alias, 0) / total_msgs > max_df_ratio:
            candidates.append({
                "alias": alias,
                "canonical": canonical,
                "evidence_count": n,
                "confidence": round(confidence_for(n, prior), 3),
                "label": None,
                "reason": "too_common",
                "df_ratio": round(dfs.get(alias, 0) / total_msgs, 4),
                "samples": [{"ts": x.ts, "caller": x.caller,
                             "quoted": x.quoted_text} for x in items[:3]],
            })
            continue
        conf = confidence_for(n, prior)
        label = label_for(conf)
        if n < min_evidence or label is None:
            candidates.append({
                "alias": alias,
                "canonical": canonical,
                "evidence_count": n,
                "confidence": round(conf, 3),
                "label": label,
                "reason": ("below_min_evidence" if n < min_evidence
                           else "below_uncertain"),
                "samples": [{"ts": x.ts, "caller": x.caller,
                             "quoted": x.quoted_text} for x in items[:3]],
            })
            continue
        claims.append(AliasClaim(
            alias=alias,
            canonical=canonical,
            label=label,          # type: ignore[arg-type]
            # `rule` 而不是 `user_declared`：这是系统从对话结构推出来的，
            # 不是用户明说的。混用会毁掉「这条关系谁说的」的可追溯性。
            source="rule",
        ))

    claims.sort(key=lambda c: -confidence_for(len(grouped[(c.alias,
                                                           c.canonical)])))
    return claims, candidates
