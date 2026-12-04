"""MCP 工具契约（LLM 侧）。

`description` 会被模型直接读到，**它决定工具调不调**——措辞按「何时调 / 何时不调」写，
不要写成函数说明。完整指南见 docs/memory-tool-guide.md（E3 后由它生成 instructions）。
"""

from __future__ import annotations

from typing import Any

SERVER_NAME = "amarantine-memory"
SERVER_VERSION = "0.1.1"
PROTOCOL_VERSION = "2024-11-05"

#: M1 阶段的精简版 instructions；E3 换成从 guide 生成
INSTRUCTIONS = """\
你有 4 个长期记忆工具（跨会话持久）：
- memory_recall：用户提到过去（「上次/之前/那个」）、问你记不记得、或你要陈述具体事实时调用。纯知识问答与寒暄不要调用。
- memory_remember：用户明确要求记住、或发生长期有效的决定/约定/状态变化/偏好时调用。summary 必须写「谁+做了什么+结果如何」，禁止抽象概括。
- memory_forget：用户要求忘记或指出信息过时的时候调用；只做软删，原文仍保留。
- memory_feedback：本次回答实际引用了哪些 memory_recall 返回的 event_id 就报哪些；没用到就不要调用，不许虚报。

**调用 memory_recall 之前先看用户说清没有**：只有「最近」「那个」「之前」
这类空壳词时，先反问一句再查 —— 记忆库不知道「那个」指什么。
"""

TOOLS: dict[str, dict[str, Any]] = {
    "memory_recall": {
        "name": "memory_recall",
        "description": (
            "查长期记忆。当用户提到过去发生的事（「上次」「之前」「那个项目」「我们说好的」）、"
            "问你记不记得、或你需要陈述具体事实（日期/决定/偏好/承诺）时调用。"
            "纯知识问答、寒暄、答案已在本轮上下文中时不要调用。"
            "返回 materials=[] 表示确实没有相关记忆，此时不要编造。"
            "\n\n"
            "**need_detail 怎么定**（这是你的判断，不要靠关键词猜）：\n"
            "· 默认 false = 只查图（广度 + 关系），返回摘要。日常聊天、"
            "「某人最近在忙什么」「谁和谁有什么」「谁参与过」都用这个。\n"
            "· 传 true 只在用户**明确要字面**时：「他原话怎么说的」「具体细节」"
            "「完整经过」「一字不差」——它会额外跑向量与原文检索，"
            "把原文带进材料，参考数据量会明显变大。\n"
            "· 判断口诀：**要「意思相关」用 false，要「一字不差」用 true**。"
            "\n\n"
            "**用户没说清找什么时，先反问，不要直接查**：\n"
            "如果用户只说了「最近」「那个」「之前」「有件事」「怎么怎么样了」"
            "这类空壳词，没有给出人名、主题或时间范围 —— 记忆库不知道"
            "「那个」指什么，硬查只会返回一堆不相关的卡。\n"
            "这时先问他一句「你想找哪方面的事？」补一个关键词再调用。\n"
            "服务端也会兜底：这种 query 返回 materials=[]，"
            "trace.empty_reason=`query_too_vague`，并在 trace.vague.hint 里给提示 ——"
            "看到这个就把提示转述给用户，不要编造记忆。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索意图，用关键词组合而非整句问话",
                    "minLength": 1,
                },
                "need_detail": {
                    "type": "boolean",
                    "description": (
                        "要不要原文细节。**默认 false = 只查图** —— "
                        "图的广度与关系足够应对日常聊天，返回的是摘要。"
                        "只有需要「他原话怎么说的」「具体细节」「完整经过」时"
                        "才传 true：这时会额外跑向量/原文检索，并把原文带进材料。"
                        "这是**你的判断**，不要因为 query 里出现某些词就猜。"
                    ),
                    "default": False,
                },
                "token_budget": {
                    "type": "integer",
                    "description": "返回材料的 token 预算，缺省取服务端配置",
                    "minimum": 200,
                    "default": 3000,
                },
                "top_k": {
                    "type": ["integer", "null"],
                    "description": "调试用硬上限；null 表示走动态截断",
                    "default": None,
                },
                "budget_ms": {
                    "type": "integer",
                    "description": "整体耗时预算",
                    "default": 1500,
                },
                "now": {
                    "type": "string",
                    "description": "当前时间（ISO 8601），用于时效计算与相对时间解析",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    "memory_remember": {
        "name": "memory_remember",
        "description": (
            "记下值得长期保留的事。当用户明确要求「记住」、或发生长期有效的决定/约定/状态变化/稳定偏好时调用。"
            "临时信息、闲聊、可从上下文推出的内容不要调用。"
            "summary 必须具体：谁 + 做了什么 + 结果如何；"
            "写成抽象概括会让这张卡和其它卡在向量空间里糊在一起。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "事件摘要：谁做了什么、结果如何。必须具体，禁止抽象概括",
                    "minLength": 1,
                },
                "date_hint": {
                    "type": "string",
                    "description": "自然语言时间线索（如「上个月」「去年底」），服务端会解析",
                },
                "pinned": {
                    "type": "boolean",
                    "description": "只有用户明确要求记住时才填 true；不要因为你觉得重要就填",
                    "default": False,
                },
                "important": {
                    "type": "boolean",
                    "description": "用户强调「这很重要」「千万别忘」时填 true",
                    "default": False,
                },
                "emotion_intensity": {
                    "type": "number",
                    "description": "用户情绪强度 0–1；只影响重要度加成，不构成保护",
                    "minimum": 0,
                    "maximum": 1,
                    "default": 0.0,
                },
                "context": {
                    "type": "string",
                    "description": (
                        "当前对话在聊什么话题（如「A股」「跳槽」）。"
                        "给了才能在图上把这条记忆挂到该话题下，"
                        "将来按话题回溯时才能串起来。不填则不建话题关联。"
                    ),
                },
                "attention": {
                    "type": "number",
                    "description": (
                        "对 summary 里那些实体的**情感卷入强度** 0–1（可选）。"
                        "**不分正负**：极度喜欢、极度在意、极度恐慌、极度厌恶都算高值。"
                        "**只在用户明确表达强烈情绪时填**"
                        "（「我很在意小张」「一想到这事就后怕」「我特别讨厌他」），"
                        "不要从聊天频次或你自己的猜测里推断。"
                        "填了会记下这个强度，之后关于他们的记忆会更详细；"
                        "不填就保持原样。"
                    ),
                    "minimum": 0,
                    "maximum": 1,
                },
            },
            "required": ["summary"],
            "additionalProperties": False,
        },
    },
    "memory_forget": {
        "name": "memory_forget",
        "description": (
            "遗忘一条记忆。当用户说「忘了这个」「删掉那条」「不用记了」，"
            "或明确指出某条信息已过时且不需要保留时调用。"
            "不要因为你觉得自己判断某条不重要就调用。只做软删：检索不到，但原文保留供审计。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {
                    "type": "string",
                    "description": "要遗忘的事件卡 id（通常先用 memory_recall 定位）",
                    "pattern": "^evt_[0-9a-f]{16}$",
                },
                "reason": {
                    "type": "string",
                    "enum": ["user_forget", "outdated"],
                    "description": "遗忘原因",
                    "default": "user_forget",
                },
            },
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
    "memory_block": {
        "name": "memory_block",
        "description": (
            "屏蔽某人/某事物：**它的事不再出现在召回结果里**。"
            "\n\n**不删历史** —— 事实层完整保留，解除后立刻回来。"
            "这与 `memory_forget` 不同：那个是软删单条（事实层也不再用）。"
            "\n\n**只在这些情况下调用**：用户明确说不想再看到某人/某事"
            "（「别再提他了」「我不想再看到这个人的事」「把他屏蔽掉」）。"
            "\n**绝对不要**因为「用户好像不喜欢某人」就自己猜着屏蔽 —— "
            "被屏蔽的内容用户真的会看不到，猜错等于帮他丢记忆。"
            "\n\n想解除用 `action=unblock`。想看当前名单用 `action=list`。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["block", "unblock", "list"],
                    "description": "block=屏蔽，unblock=解除，list=查看名单",
                    "default": "block",
                },
                "name": {
                    "type": "string",
                    "description": "实体名（action=block/unblock 时必填）",
                },
                "reason": {
                    "type": "string",
                    "description": "屏蔽原因（可空，便于日后回顾）",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    "memory_attention": {
        "name": "memory_attention",
        "description": (
            "设置对某人/某事物的**情感卷入强度**（0–1）。强度越高，"
            "之后关于它的事记得越细（摘要更长）、越不容易被遗忘。"
            "\n\n**它不是「亲密度」** —— 凡是情感激烈的都算高，不分正负："
            "极度喜欢、极度在意、极度恐慌、极度厌恶，都该给高值。"
            "你极度厌恶的人，你会记得他做的每件小事；你极度恐慌的时刻，"
            "每个细节都刻着。记忆强度由情绪唤醒驱动，不由喜欢与否。"
            "\n\n**只在这些情况下调用**：用户明确表达了强烈情绪或重视"
            "（「我很在意小张」「以后小张的事多记点」「一想到这事就后怕」"
            "「我特别讨厌他」）。"
            "\n**绝对不要**从聊天频次、被提到的次数、你的猜测里推断 —— "
            "那会长期影响之后所有记忆的详略，一旦猜错很难纠正。"
            "\n用户没有明确表达时，不要调用这个工具。"
            "\n\n`note` 必填：写清用户的原话依据，便于人审计与推翻。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "实体名（人名或事物名），与记忆里用的是同一个名字",
                },
                "attention": {
                    "type": "number",
                    "description": "关注度 0–1。0.3 以下=日常，0.3–0.7=比较在意，0.7 以上=很在意",
                    "minimum": 0,
                    "maximum": 1,
                },
                "note": {
                    "type": "string",
                    "description": (
                        "必填。用户的原话依据，例如「用户说：小张的事多记一点」"
                    ),
                },
            },
            "required": ["name", "attention", "note"],
            "additionalProperties": False,
        },
    },
    "memory_whoami": {
        "name": "memory_whoami",
        "description": (
            "回答「我是谁」：当前记忆域里，登录账号对应的身份，以及我与别人的关系。"
            "用户问「我是谁」「你记得我是谁吗」「我和某人是什么关系」时调用。"
            "只读，不写记忆。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_relations": {
                    "type": "boolean",
                    "description": "是否附上「我与别人的关系」（默认 true）",
                    "default": True,
                },
            },
            "additionalProperties": False,
        },
    },
    "memory_feedback": {
        "name": "memory_feedback",
        "description": (
            "回报本次回答实际引用了哪些记忆材料。"
            "只报真正用到的 event_id；一条都没用到就不要调用。"
            "虚报会污染「有效引用」统计，导致保护机制失效。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "trace_id": {
                    "type": "string",
                    "description": "memory_recall 返回的 trace_id",
                    "minLength": 1,
                },
                "used_material_ids": {
                    "type": "array",
                    "description": "本次实际引用的 event_id 列表",
                    "items": {"type": "string", "pattern": "^evt_[0-9a-f]{16}$"},
                    "minItems": 1,
                },
            },
            "required": ["trace_id", "used_material_ids"],
            "additionalProperties": False,
        },
    },
}

TOOL_NAMES: tuple[str, ...] = tuple(TOOLS)
