"""候选是不是「人的昵称」—— LLM 复核（spec 080 最后一道闸）。

## 为什么需要它

规则层能保证**形状**（句首 + 句读 + 非动词/感叹词），但保证不了**语义**：

```
'乌角鲨'   → Veronica   ✅ 真昵称（用户在群里的旧昵称）
'高度近视' → Veronica   ❌ 普通词组
'emmm'    → Veronica   ❌ 语气词
```

这三条过了完全相同的规则检查，只能靠语义区分。
候选只有个位数，问 LLM 成本极低，且**只做是/否判断**，不让它生成名字。

## 与 LLM 打标同样的原则

- 失败不伪造：调用失败返回全 `None`，调用方按「未复核」处理，**不建边**
- 不给 `exact`：LLM 复核通过最高只到 `probable`
"""

from __future__ import annotations

import json
import logging

from memory.config import Settings
from memory.services.llm import LLMError, chat

logger = logging.getLogger("memory.alias_from_reply")

_SYSTEM = (
    "你在判断一个词是不是**某个人的昵称/称呼**。\n"
    "只回答 JSON 数组，不要解释。\n"
    "判据：\n"
    "- 昵称可以是人名的简称、外号、英文名、网络ID\n"
    "- 普通词组（高度近视、写代码）、语气词（emmm、哇）、"
    "机构名、地名、作品名，都**不是**昵称\n"
    "- 拿不准就答 false\n"
    '输出格式：`[true, false, ...]`，长度与输入一致。'
)

#: 一次问多少个
MAX_BATCH = 30


def verify_candidates(
    candidates: list[str],
    settings: Settings,
    *,
    client: object | None = None,
    timeout_s: float | None = None,
) -> list[bool | None]:
    """批量判断候选是不是人名昵称。

    Args:
        candidates: 待判断的词。
        settings: 提供 LLM 配置。

    Returns:
        与输入等长的列表：`True` 像昵称 / `False` 不像 / `None` **未复核**
        （调用失败 —— 调用方必须按「不建边」处理，不能当 True）。
    """
    if not candidates:
        return []

    out: list[bool | None] = []
    for i in range(0, len(candidates), MAX_BATCH):
        chunk = candidates[i:i + MAX_BATCH]
        prompt = "判断下面每个词是不是人的昵称：\n" + "\n".join(
            f"{j + 1}. {c}" for j, c in enumerate(chunk))
        try:
            raw = chat(
                [{"role": "user", "content": prompt}],
                settings,
                system=_SYSTEM,
                max_tokens=400,
                temperature=0.0,
                client=client,      # type: ignore[arg-type]
                timeout_s=timeout_s,
            )
        except LLMError as exc:
            logger.warning("昵称复核失败（全部按未复核处理）: %s", exc)
            out.extend([None] * len(chunk))
            continue
        except Exception as exc:  # noqa: BLE001 - 增强项不拖垮主流程
            logger.warning("昵称复核异常（全部按未复核处理）: %s",
                           type(exc).__name__)
            out.extend([None] * len(chunk))
            continue

        flags = _parse_bool_array(raw)
        if len(flags) != len(chunk):
            logger.warning("昵称复核条数不符（要 %d 得 %d），按未复核处理",
                           len(chunk), len(flags))
            out.extend([None] * len(chunk))
        else:
            out.extend(flags)
    return out


def _parse_bool_array(raw: str) -> list[bool]:
    """从模型输出里抠出布尔数组。抠不出来返回空列表。"""
    text = str(raw or "").strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        got = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(got, list):
        return []
    out: list[bool] = []
    for x in got:
        if isinstance(x, bool):
            out.append(x)
        elif isinstance(x, str) and x.strip().lower() in ("true", "false"):
            out.append(x.strip().lower() == "true")
        else:
            return []
    return out
