"""A1 配置加载。

优先级：显式传参 > 环境变量 / .env > yaml > 代码默认值。
所有配置项与 ADR D6 一一对应；新增字段必须同步更新 D6 表格。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

# namespace 规则与附录 B 的 JSON Schema 保持一致
NAMESPACE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# 由 load_settings() 注入，供 _YamlSource 读取
_YAML_PATH: Path | None = None


class _YamlSource(PydanticBaseSettingsSource):
    """最低优先级来源：yaml 文件。env 与 init 均可覆盖它。"""

    def __init__(self, settings_cls: type[BaseSettings], path: Path | None) -> None:
        super().__init__(settings_cls)
        self._path = path

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        # yaml 整份读入，不逐字段取值
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        if self._path is None or not self._path.exists():
            return {}
        data = yaml.safe_load(self._path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"配置文件必须是 mapping: {self._path}")
        return {str(k).upper(): v for k, v in data.items()}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------- 外部工具路径（QQ 语料相关，可选）----------
    #
    # 这些原本是「跑脚本时临时 export 的环境变量」，用户要求统一放到 .env 里配。
    # 全部可留空：留空时相关脚本自己找默认位置，或明确报错说「没配」。
    #
    # NT QQ 的消息库（`nt_msg.db` 的完整路径）。导出/清理脚本用它定位原库。
    QQ_NT_MSG_DB: str = Field(default="")
    # qq-mcp 解密副本目录（`plain/`）。留空时按
    # `~/.qq-mcp/plain` → `/mnt/c/Users/*/.qq-mcp/plain` 顺序自动找。
    QQ_MCP_PLAIN_DIR: str = Field(default="")

    # MCP 实现包（`dist/index.js` 所在目录）。默认空 = 脚本报错提示配置。
    # 想换实现（例如 im-mcp）就指到那个包的目录。
    QQ_MCP_PKG: str = Field(default="")
    # qq-mcp 的口令文件（内容是数据库口令）。
    # 也可以直接给 QQ_MCP_PASSPHRASE（明文进 .env，安全性差一些）。
    QQ_MCP_PASSPHRASE_FILE: str = Field(default="")
    QQ_MCP_PASSPHRASE: str = Field(default="")

    # ---------- 「我是谁」 ----------
    #
    # 登录语料用的账号（QQ 号）。设了它，系统才知道记忆里哪个账号是「本人」：
    # 群名片天天变，只有 uid 是稳的，所以这里给 QQ 号、由成员表反查 uid。
    SELF_QQ: str = Field(default="")
    # 权威成员表目录（`export_qq_identities.py` 的产物）。留空用默认位置。
    IDENTITY_DIR: str = Field(default="")

    # ---------- 原文分词索引（spec 051）----------
    #
    # 让「我记得有句话…」能找回卡：向量与摘要 BM25 都只看摘要，
    # 而摘要只写 30 条窗口里的一个主要话题（实测 90% 的原话与摘要零交集）。
    # 关闭时召回与材料输出与没有这个特性时**逐条一致**。
    RAW_TEXT_INDEX_ENABLED: bool = False
    #: 单卡写进 `raw_text_tokens` 的最大字符数（按整条截断，不砍半句）。
    #: 去营销后实测 P95 = 2677，取 4000 覆盖绝大多数窗口。
    RAW_TEXT_INDEX_MAX_CHARS: int = 4000
    #: 召回材料里每条卡最多带多少字原文（spec 051 定 2000）。
    RAW_MATERIAL_MAX_CHARS: int = 2000
    #: 原文通道的 RRF 权重。**默认 1.0 = 遵守 ADR C.B4 等权**。
    #:
    #: 实测（60 样本，hit@5 / 材料均条数）：
    #: 1.0 → 0.550 / 4.4、1.5 → 0.567 / 4.8、
    #: 2.0 → 0.583 / 6.0、3.0 → 0.600 / 7.7。
    #: 提高权重能持续提升召回，但**每查询多返回 1-3 条材料**；
    #: 在没有精度指标之前，默认不动（1.5 的单位噪声收益最高，需要时自己调）。
    RAW_TEXT_RRF_WEIGHT: float = 1.0

    # ---------- 身份与隔离 ----------
    MEMORY_NAMESPACE: str | None = Field(
        default=None,
        description="MCP 侧由 MCP host 通过环境变量注入；Admin 侧不使用",
    )
    #: 管理接口读 token 的 header 名。
    #: **默认 `Authorization`**：实现一直是 Bearer，ADR v0.10 写的 `X-Agent-Key`
    #: 从未实现过 —— 配置的默认值不该描述一个不存在的协议（2026-11-04 审计）。
    #: 值等于 `Authorization`（不区分大小写）时按 `Bearer <token>` 解析；
    #: 其它名字则整个 header 值就是 token。
    AGENT_KEY_HEADER: str = "Authorization"

    # ---------- 召回：条数与阈值 ----------
    ARCHIVE_WINDOW_DAYS: int = 180
    RECALL_TOP_K_MIN: int = 3
    RECALL_TOP_K_MAX: int = 120
    #: 每路召回的候选条数（ADR：候选每路 top N，再交给动态 K 截断）
    #:
    #: **50 太小了**（2026-11-30 实测）。这两个值与 `RECALL_TOP_K_MAX` 是
    #: **串联的两个闸门**，只开一个几乎没用：
    #:
    #: | 配置 | 人名查询 recall@k | 句子级 hit@5 |
    #: |---|---|---|
    #: | 30 / 50（旧） | 0.312 | 0.933 |
    #: | 只提 max_k=120 | 0.343 | — |
    #: | 只提 candidates=200 | 0.366 | — |
    #: | **120 / 200（现）** | **0.586** | **0.950** |
    #:
    #: 人名查询（「关于小张的事」）的目标集可能上百张卡，每路只取 50 个候选
    #: 根本装不下 —— 这是「给不下」，不是「找不到」。
    #:
    #: 句子级查询不但没变差，hit@10 还从 0.967 涨到 **1.000**；
    #: P50 延迟不变（218→214ms），因为向量/BM25 的 top-k 成本与 k 弱相关。
    RECALL_CANDIDATES: int = 200
    RECALL_DROP_RATIO: float = 0.5
    #: 相对最高分的衰减阈值：低于「最高分 × 该值」的候选被截掉。
    #:
    #: **0.6 → 0.5（spec 060）**。原因：spec 059 的倒排精排让分数分布变陡，
    #: 同一个 0.6 在新分布上砍得更多（材料从 10.1 掉到 5.7 条）。
    #:
    #: 实测（句子级 60 样本 seed=7，mix=0.25 固定）：
    #:
    #: | drop_ratio | hit@1 | hit@5 | MRR | 平均材料 |
    #: |---|---|---|---|---|
    #: | 0.4 | 0.867 | 1.000 | 0.921 | 9.2 |
    #: | **0.5** | **0.867** | **1.000** | **0.921** | **9.2** |
    #: | 0.6（旧） | 0.867 | 1.000 | 0.921 | 5.7 |
    #: | 0.8 | 0.867 | 0.983 | 0.912 | 2.3 |
    #:
    #: 0.4–0.7 区间内指标**完全相同**，只有材料数在变 —— 所以这是在
    #: 「指标不掉」的前提下白拿 3.5 条材料。取 0.5 而不是 0.4：
    #: 偏离原值更少，且 0.5 以下已触底（0.4 与 0.5 结果一致）。

    #: LLM 打标的输出额度（tokens）。
    #:
    #: **512 太小**：模型是 thinking 型，思考过程也吃这个额度。
    #: 摘要长、实体多时（实测一条卡能抽 5+ 实体、3+ 动作）输出被截断，
    #: JSON 不完整 → 整条打标失败。回填 3945 张卡实测 **16.9% 失败**，
    #: 错误全是「输出不是合法 JSON」。
    #:
    #: 2000 的来历：与 spec 056 的 `IMAGE_CAPTION_MAX_TOKENS` 同一个量级
    #: （那里 320 失败、1500 成功）。
    LABEL_MAX_TOKENS: int = 2000

    #: 是否让 LLM 判从属值（spec 071 抽取）。关掉则只用谓词默认值。
    #:
    #: 用 getattr 读的地方给了默认 True，但**必须在 Settings 里落字段** ——
    #: 否则它不出现在 config-reference、也不受 .env 控制，等于隐形开关。
    SUBORDINATION_LABEL_ENABLED: bool = True

    # ---------- 关注度延伸节点（spec 076）----------
    #
    # 用户：「a 的 attention 很高……可以记一个 a 延伸出去的人物节点，
    # a 的母亲，状态：已死亡」。
    #
    # 高 attention 的人才值得多花一次 LLM 调用去挖**长期背景事实**
    # （亲属生死、职业、拥有的东西）—— 这些不参与事件，只挂在主体身上。
    #
    # 低 attention 不做：成本线性增长，而且低关注度的延伸是噪声。
    SATELLITE_ENABLED: bool = True
    #: 只有 attention ≥ 这个值的主体才**考虑**建延伸节点。
    #:
    #: 注意它只是「要不要去看」的门槛，**不是边的筛选条件** ——
    #: 边能不能留由 `f(attention)` 决定（见下面两项）。
    SATELLITE_MIN_ATTENTION: float = 0.3
    #: 每条事件最多几个主体（控制 LLM 调用次数）
    SATELLITE_MAX_SUBJECTS: int = 2

    # ---------- f(attention)：可靠性阈值曲线（spec 076 修正）----------
    #
    # 用户：「延伸的时候判定有多大可靠性这里建立一条边，**不限制数量**，
    # 当边可靠性低于 f(attention) 后，该边自动丢弃，
    # f(attention) 应该是一个关于 attention 的**指数下降型函数**」。
    #
    #   f(t) = at_zero · exp(-k·t)，  k = ln(at_zero / at_one)
    #
    # 默认 at_zero=0.9 / at_one=0.1 → k≈2.197：
    #
    #   attention  0.0   0.3   0.5   0.7   1.0
    #   f          0.90  0.47  0.30  0.19  0.10
    #
    # 所以 **attention 越高，能活下来的弱边越多** —— 这正是预期倾向。
    SATELLITE_RELIABILITY_AT_ZERO: float = 0.9
    SATELLITE_RELIABILITY_AT_ONE: float = 0.1

    #: 显式声明「同一实体的多个称呼」（spec 077）。
    #:
    #: 格式：`["规范名=别名1,别名2", ...]`。等价关系无向。
    #:
    #: 为什么需要它：attention 表按名字精确匹配，而同一实体在群里可能有
    #: 好几种叫法（`鱼鱼子` / `鱼鱼子sleepy` / `🐟`）。图里的 `ALIAS_OF`
    #: 边能覆盖一部分，但「用户口头说明的等价」只能显式写。
    #:
    #: **独立运行的 bot 各自是一个实体** —— 它们的多个昵称同样按这条处理，
    #: 不因为「是 bot」就特殊对待。
    ATTENTION_ALIAS_PAIRS: list[str] = [
        "鱼鱼子=鱼鱼子sleepy,🐟",
    ]

    #: **安全上限**（不是策略）：真出现几百条说明提示词被绕过。
    #: 用户要求「不限制数量」，所以默认值远大于正常情形，只防写爆图。
    SATELLITE_MAX_PER_EVENT: int = 50
    #: LLM 输出额度
    SATELLITE_MAX_TOKENS: int = 800

    # ---------- 检索默认模式（spec 075）----------
    #
    # 用户：「recall 的时候默认状态就是只查图，只有意图判定（这个意图判定
    # 我希望成为 recall 的入参 bool）是细节再拉向量」。
    #
    # `True`（默认）= 只查图：graph / provenance / hierarchy + 交集/并集/两跳。
    #                 不跑向量、不跑原文、不附原文。
    # `False` = 旧行为（内容通道全跑）。
    #
    # 调用方仍可用 `recall(..., need_detail=True/False)` 显式覆盖。
    # 测试里 conftest 把它设成 False，存量内容通道测试零改动。
    RECALL_GRAPH_ONLY_DEFAULT: bool = True

    # ---------- 泛词（spec 073）----------
    #
    # 用户定义：「泛词不清理，它是事件的某个不确定属性，但是不从它出发
    # 构成任何关联关系」。
    #
    # 所以泛词**保留为事件属性**（节点和边都留着），只是建事件-事件
    # 关联时**不作为依据** —— 它们属于任意事件，共享它们不构成事实。
    #
    # ## 为什么是显式清单
    #
    # 试过三种自动判据，全部不可靠：
    # - QQ 名册：旧名单过时（真人「胖吉小猫活力满满版」「北瑀」都不在册）
    # - `_judge_name()`：抽词噪声过滤器，把「图片」「群友」判为名字
    # - 说话人前缀：混着系统消息（「图片」匹配到「群相册新增…[图片]」）
    #
    # 显式清单透明可审计，比「看起来智能但会静默判错」的分类器诚实。
    #
    # 默认清单在 `core/generic_terms.DEFAULT_GENERIC_TERMS`，
    # 这里写的是**追加**（新发现的描述词）。
    GENERIC_TERMS: list[str] = []

    # ---------- 两跳图扩展（spec 072）----------
    #
    # 用户的设计：「图延伸出两级，第二级只查关系……把 B 有关的其他事情
    # 和人和物、A 有关的人事物、C 有关的人事物，都拉出来。
    # 这个第二层都不需要他们之间的具体关系的事情，只需要他们之间有什么关系」
    #
    # 随后澄清：「关系类型被查出就行，不用区分但是结果要有」。
    #
    # **实现要点**：
    # - 种子是**已命中的卡**（不是 query 实体）
    # - 第二跳**只从人/物出发** —— 实测从事件出发会被 RELATED（5 万条）
    #   大网淹没（via_count=29，零区分度）
    # - 关系类型查出来进 trace，但不用于过滤
    # - 不进 RRF，取 max 合并（第二跳是间接关联，不该有投票权）
    TWO_HOP_ENABLED: bool = True
    #: 最多从几张已命中的卡出发
    TWO_HOP_SEEDS: int = 5
    #: 总配额 —— 防止一个人的几百件事全被拉进来
    TWO_HOP_TOTAL: int = 60
    #: 第二跳的基础分（间接关联，应低于直接命中）
    TWO_HOP_BASE_SCORE: float = 0.4

    # ---------- 溯源检索（spec 071）----------
    #
    # 用户方案：「常规检索图候选降权，溯源类检索图优先」。
    #
    # 依据：句子级 47 条含实体 query，图独有候选 106 条 **0 条正确**
    # （基线 9.9%）。所以常规检索里图是噪声；而溯源类（谁参与/谁受伤/
    # 谁做的）答案在 `INVOLVES` 主宾格边上，与内容相似无关。
    PROVENANCE_ENABLED: bool = True
    #: 常规检索里图的 RRF 权重。
    #:
    #: **用户指示（2026-12-01）**：「查询操作除非要找原文，否则还是尽量查图」。
    #:
    #: 实测权重扫描（句子级 60 条 = 「找原文」类）：
    #:
    #: | 权重 | hit@1 | hit@5 | MRR |
    #: |---|---|---|---|
    #: | 0.5 | 0.867 | 0.983 | 0.912 |
    #: | 1.0 | 0.867 | 0.983 | 0.912 |
    #: | **1.5** | **0.867** | **0.983** | **0.912** |
    #: | 2.0 | 0.850 | 0.967 | 0.898 |
    #: | 5.0 | 0.833 | 0.967 | 0.885 |
    #:
    #: **0.5–1.5 完全相同** —— 1.5 是不伤害「找原文」的上限，
    #: 让图的影响力是 0.5 时的 3 倍。再高就开始掉。
    NORMAL_GRAPH_WEIGHT: float = 1.5

    #: 「找原文」类 query 里图的权重 —— 这类明确降权。
    #:
    #: 实测图独有候选 106 条 **0 条正确**（基线 9.9%）——
    #: 那批 query 正是从原文清洗来的，所以结论只适用于「找原文」。
    ORIGINAL_GRAPH_WEIGHT: float = 0.5
    #: 溯源检索里图的 RRF 权重
    PROVENANCE_GRAPH_WEIGHT: float = 2.5
    #: 溯源通道（主宾格）的 RRF 权重 —— 它是这类查询的主力
    PROVENANCE_CHANNEL_WEIGHT: float = 3.0
    #: 低于此从属值不算「主导/受影响」
    PROVENANCE_MIN_SUBORDINATION: float = 0.3
    #: 溯源最多返回几条
    PROVENANCE_LIMIT: int = 50

    # ---------- 层级查询（spec 071）----------
    #
    # 按边上的 subordination（从属矢量）走一层，找「只涉及锚点、
    # 不涉及另一端」的卡 —— 那是内容相似度找不到的。
    #
    # **只在 query 有层级触发词时启用**（下级/上级/子项/包含/属于…）。
    # 无条件扩展 = 噪声放大器（spec 069 C 的教训）。
    HIERARCHY_ENABLED: bool = True
    #: 低于此从属值视为平级，不走
    HIERARCHY_MIN_SUBORDINATION: float = 0.3
    #: 最多返回几条
    HIERARCHY_LIMIT: int = 30

    # ---------- 交集查询（spec 070）----------
    #
    # 「A 和 B 之间有 0.8 的关系」这件事**本身就是证据**，与「某个内容
    # 与 query 像」是不同类型的信号。所以它是独立通道，进 RRF 平级投票。
    #
    # 用户口径的排序键是**边强度本身**（「权重按自身数据出」）。
    INTERSECTION_ENABLED: bool = True
    #: 低于此强度的关系不用
    INTERSECTION_MIN_CONFIDENCE: float = 0.0
    #: 最多返回几条
    INTERSECTION_LIMIT: int = 50
    #: 边强度乘这个权重当最终分。
    #:
    #: 边强度 0.98 是「关系很强」，不代表「这张卡最该回答当前问题」。
    #: 直接拿 0.98 当最终分会压过内容相似度（通常 0.4-0.7）。
    #: 乘 0.6 让它在「补充位」而不是「霸榜位」。
    INTERSECTION_BASE_WEIGHT: float = 0.6

    # ---------- 并集扩展（spec 070）----------
    #
    # 用户口径：边强度 0.8，目标内容相似度 0.8 → 最终 **0.64**（0.8 × 0.8）。
    #
    # **锚点是已命中的卡**，不是 query 实体 —— 这是 spec 069 C 失败后修正的
    # 关键。从「已证明与 query 相关的内容」出发，相关性才能传导。
    #
    # **不进 RRF**：它是相关性传导，不是独立证据。与主结果按 event_id
    # 取 max 合并，避免同一张卡被重复投票（那是 069 C 稀释排名的机制）。
    UNION_EXPANSION_ENABLED: bool = True
    #: 用前几张命中卡当锚点
    UNION_EXPANSION_ANCHORS: int = 5
    #: 低于此强度的边不扩
    UNION_EXPANSION_MIN_CONFIDENCE: float = 0.6
    #: 图上最多取几个目标实体
    UNION_EXPANSION_LIMIT: int = 20
    #: 实际去搜索的目标实体数（每个一次向量搜索）
    UNION_EXPANSION_MAX: int = 3
    #: 每个目标的向量搜索取几条
    UNION_EXPANSION_HITS: int = 20

    # ---------- 语义边扩展（spec 069 C）----------
    #
    # 从 query 识别的实体出发，走 OWNS/MAINTAINS/DEPENDS_ON/COLLABORATES_WITH，
    # 找到相关实体后再**进向量库搜索**，结果分**乘**边强度。
    #
    # 用户的设计（原话）：「语义边带出来的信息要再进向量库搜索，
    # 其向量值需要乘语义边强度，语义边强度很低的直接就别乘了，
    # 反正也 hit 不到它」。
    #
    # **默认关（2026-12-01 实测后改）**：7 个 query 的开关对比显示，
    # 开着会「新增 3 条、挤掉 20 条」，净负向。所有参数组合（hits 3–30、
    # max 1–3、conf 0.6–0.8）都是负的。
    #
    # 根因是结构性的：扩展找的是「关系人的**所有**卡」，而那些卡对
    # 「关于 X 的事」这类 query 是噪声；同时它占 RRF 第 5 路的权，
    # 稀释了原本正确的排名。
    #
    # 正确的方向是**交集**（卡要同时涉及 query 实体和扩展实体），
    # 不是「关系人的所有事」。见 spec 069 Notes。
    SEMANTIC_EXPAND_ENABLED: bool = False
    #: 低于此强度的边**直接跳过**，不发起向量搜索（省延迟）
    SEMANTIC_EXPAND_MIN_CONFIDENCE: float = 0.6
    #: 图上最多取几个邻居候选（按强度降序）
    SEMANTIC_EXPAND_LIMIT: int = 20
    #: 实际去搜索的实体数上限（每个一次向量搜索，3 个在预算内可控）
    SEMANTIC_EXPAND_MAX: int = 3
    #: 每个扩展实体的向量搜索取几条
    SEMANTIC_EXPAND_HITS: int = 30

    # ---------- 列表模式（spec 064）----------
    #
    # 「最近有什么重要的事」这类 query **不是相似度查询，是列表查询**。
    # 用相似度去答它，会返回 25-53 条噪声（spec 063 实测：
    # 「我记得有件事想不起来了」→「往汐说这名字除了主人，别人叫不起来」）。
    #
    # 判据：含时间词 + 含泛问词 + **不含可识别实体**。
    # 一旦有实体（「最近 AI 怎么样」）就还是精确查询。
    # ---------- 情绪强度打标（spec 066）----------
    #
    # 打标时让 LLM 判「这段话有多激动」（0–1 观察，不是「这件事多重要」）。
    # 它经现有公式转成 importance：`0.5 + EMOTION_BOOST(0.15) × 强度`。
    #
    # **为什么是 emotion 而不是 importance 分值**：ADR 第 413 行怀疑的是
    # 「LLM 给自己打重要性分数」（缺全局参照、两次不一致、被「说得多」污染）。
    # 而「情绪激不激烈」是相对客观的观察，判据明确（脏话/感叹/极端词）。
    #
    # 关掉时 behavior 与改造前一致：情绪全 0，importance 全是 0.5。
    EMOTION_LABEL_ENABLED: bool = True

    LIST_MODE_ENABLED: bool = True
    #: 兜底回看天数（query 里的时间词会覆盖它：上个月=60/最近=30/这两天=3）
    LIST_MODE_DEFAULT_DAYS: int = 30
    #: 列表模式最多给几条
    LIST_MODE_LIMIT: int = 20

    # ---------- 倒排精排（spec 059）----------
    #
    # rerank 不可用时的降级精排：用 BM25 分数重排候选。
    #
    # **为什么需要**：RRF 只看名次、丢掉各路分数；而 BM25 分含词频/IDF/
    # 长度归一化，比「第几名」有信息量。cross-encoder 在 CPU 上跑不动
    # （实测 50 条 5.6 秒 vs 800ms 预算），没有它时这是唯一的精排手段。
    #
    # 与 rerank 互斥：rerank 成功就用它，失败/关闭才走倒排。
    INVERTED_RERANK_ENABLED: bool = True
    #: 倒排权重 0–1。0 = 纯 RRF 顺序（等于不启用），1 = 纯倒排。
    #:
    #: 不能给 1.0：只有被倒排召回的卡有 BM25 分，向量/图独家的卡分是 0，
    #: 纯倒排会把它们全踹到最后 —— 丢掉语义召回的价值。
    INVERTED_RERANK_MIX: float = 0.25
    #: 断崖阈值：相邻名次的分差超过这个比例就截断（认为后面都不相关）。
    #:
    #: **0.15 是错的**（2026-11-27 实测）。RRF 融合后分数归一化，相邻名次的
    #: 相对降幅本来就常有 15–30%（`1/(60+rank)` 的天然形状），于是断崖检测
    #: **几乎每次查询都触发**，把材料截到 1–2 条。
    #:
    #: 实测（60 样本 × 3 个 seed，rerank 关）：
    #:   gap=0.15 → hit@5 平均 0.544，材料均 4.8–6.2
    #:   gap=0.35 → hit@5 平均 **0.628**（+0.083），材料均 8.9–10.7
    #: 而 `hit@1` 在三个 seed 上**完全不变** —— 只是把该给的材料给出来，
    #: 没有放进噪声。0.35 以上（0.5/0.7/关闭）收益不再增加，所以取 0.35。
    RECALL_GAP_RATIO: float = 0.35
    CONTEXT_TOKEN_BUDGET: int = 3000
    RECALL_COUNT_MIN_SCORE: float = 0.5
    RECALL_EMPTY_THRESHOLD: float = 0.35
    #: 向量通道的绝对余弦闸门。
    #: **必须在融合前过滤**：RRF 只保留排名，`normalize_relevance` 又把 top-1
    #: 归一成 1.0，于是无关查询也会拿到接近满分。绝对相似度是唯一还能区分
    #: 「真相关」和「矮子里拔将军」的信号。
    #: bge-m3 中文短句实测：相关 0.6–0.8，无关 0.35–0.50，故取 0.5。
    RECALL_VECTOR_MIN_SIM: float = 0.5

    # ---------- 召回：超时 ----------
    #: 图通道超时。
    GRAPH_TIMEOUT_MS: int = 200
    #: 向量通道超时。**不是** `COLD_QUERY_P95_MS` 的镜像 ——
    #: 它对齐的是 ADR C.B12 里那个 800ms 的**优化目标**，不是 3s 的 SLA。
    #: 超时值是「一次 HTTP 等多久算异常」，SLA 是「整次查询多久算不可接受」，
    #: 两者不该相等：把这里也改成 3000 会让单通道卡 3 秒，整次查询直接贴 SLA。
    VECTOR_TIMEOUT_MS: int = 800
    #: 整体预算：超了就降级返回 partial，是**运行时保护**不是性能目标。
    RECALL_BUDGET_MS: int = 1500

    # ---------- 时间与排序 ----------
    TIMEZONE: str = "Asia/Shanghai"
    RECENCY_HALF_LIFE_DAYS: int = 180
    W_TIME_BASE: float = 0.7
    W_IMP_BASE: float = 0.8
    TOKENIZER: str = "cl100k_base"
    ENTITY_ALIAS_SIM: float = 0.92

    # ---- 实体消歧：确定性规则层（spec 026）----
    #
    # ADR C.B3 原本的 ② 级是「实体名 embedding 余弦 >= ENTITY_ALIAS_SIM」。
    # 实测（bge-m3，14 组中文实体名对照）证明该特征**不可分**：
    #   应合并最低 0.4806（周会/每周例会）
    #   不该合并最高 0.8801（项目A/项目A组）
    # 区间完全重叠，任何单一阈值都同时误并和漏并。
    # 所以 ② 级改成确定性规则层，向量方案作废（ENTITY_ALIAS_SIM 保留待重评）。

    #: 规则层总开关。关掉 = 完全回退到「只有 ③ LLM」的旧行为。
    #: 是否允许调用 nbnhhsh 公开 API 猜缩写（spec 048）。
    #:
    #: **默认关** —— 它依赖外网，公司网/VPN 断开时会拖慢导入。
    #: 关掉后只用 `config/abbr_local.json` 的本地词典，功能仍在、只是覆盖面小。
    ABBR_NBNHHHSH_ENABLED: bool = False

    #: 召回时是否用 SAME_SENSE 边做双向扩展（spec 048 T5）。
    #: 只查本地图，不联网；默认开。
    ABBR_EXPAND_ENABLED: bool = True

    #: 别名扩展（二次召回）自己的预算。**不能吃主召回的剩余**：
    #: 实测主召回常把 RECALL_BUDGET_MS 用完，剩余为负 → 扩展永不执行。
    ABBR_EXPAND_BUDGET_MS: int = 800

    ENTITY_RULE_ENABLED: bool = True

    #: 后缀白名单：短名是长名前缀、且多出的部分在此表内 -> 判同一实体。
    #: 逗号分隔；**显式设为空字符串表示禁用这条规则**（不是用默认值）。
    #: 注意「组」故意不在默认值里 —— 项目A/项目A组 是不同实体（实测 0.8801）。
    ENTITY_SUFFIXES: str = (
        "AI,助手,公司,集团,科技,股份,有限公司,市,省,县,区,镇,部,处,科,院,局"
    )

    #: 称呼后缀：剥掉后相等 -> 判同一实体。逗号分隔；空字符串禁用。
    #: 剥离后长度必须 >= 2，否则「王总 -> 王」会被误判（单字名无法判定）。
    ENTITY_HONORIFICS: str = "总,经理,老师,哥,姐,先生,女士,同学,工"

    #: 同义词表：`a=b,c=d` 格式，双向生效。空字符串禁用。
    #: 这是**承认规则能力边界**的做法 —— 周会/每周例会 字面不包含、
    #: 余弦仅 0.4806，任何规则都判不出来，只能靠词典。
    ENTITY_SYNONYMS: str = "周会=每周例会,例会=每周例会,月会=每月例会,腾讯=Tencent,阿里=Alibaba"

    TIME_CONF_MIN: float = 0.5

    # ---------- 标签 ----------
    TYPES_VOCAB: list[str] = Field(default_factory=list)
    LABEL_DUAL_RUN: bool = True
    LABEL_DUAL_RUN_JACCARD: float = 0.8
    LABEL_LLM_TEMP: float = 0.2
    LABEL_REVIEW_BATCH: int = 50

    # ---------- 遗忘 ----------
    FORGET_SWEEP_DAYS: int = 30
    FORGET_IDLE_DAYS: int = 180
    FORGET_GRACE_DAYS: int = 90
    FORGET_MIN_RECALLS: int = 1
    PROTECT_IMPORTANCE_REVIEW: float = 0.7
    CONFIRMED_MIN: int = 2

    # ---------- chunk 层（A16，默认关）----------
    #: 关掉时写入/检索路径完全不变（连 chunk_store 都不会被 import）。
    #: 打开后长 summary 按 CHUNK_SIZE 滑窗切块、各存一个向量，
    #: 检索命中 chunk 再聚合回卡 —— 一条卡最多保留 CHUNK_KEEP_PER_EVENT 个块。
    CHUNK_ENABLED: bool = False
    #: 每块字符数。中文按字符切，256 字约 256 token，远小于 bge-m3 的 8192 上限。
    CHUNK_SIZE: int = 256
    #: 相邻块重叠字符数，防止关键信息正好被切断。
    CHUNK_OVERLAP: int = 32
    CHUNK_KEEP_PER_EVENT: int = 2

    # ---------- consolidation（P2） ----------
    CONSOLIDATE_MIN_EVENTS: int = 5000
    CONSOLIDATE_DUP_RATIO: float = 0.4
    CONSOLIDATE_LATENCY_MS: int = 300
    GRAPH_HUB_DEGREE: int = 8
    #: 孤岛判定（spec 022）：事件级邻域 <= 此值视为孤立子图。
    #:
    #: **0 = 关闭（默认）**，与 `GRAPH_HUB_DEGREE` 的 `0=关` 惯例一致。
    #: 关闭的理由不是「没做完」，是「冷启动阶段数据少，孤立是常态而非异常」——
    #: 建议等 namespace 有 50+ 条真实记忆后再设为 2。
    ISLAND_MAX_NEIGHBORS: int = 0
    #: 孤岛判定的数据量门槛：namespace 事件数低于此值时不判孤岛。
    #: 没有它，只有 3 条记忆时会把全部判成孤岛并一起加速淘汰。
    ISLAND_MIN_EVENTS: int = 50
    CLUSTER_MIN_SIZE: int = 15
    CLUSTER_MERGE_SIM: float = 0.85
    #: 冷查询**SLA 护栏**：单次召回超过它就打 WARNING。`<=0` 关闭告警。
    #:
    #: 2026-11-06 实测 P95 = 671 / 878 / 739ms（三轮，见 spec 028/029），
    #: 离 3000 还有 4 倍余量 —— 所以它只在**严重性能退化**时才响。
    #:
    #: 原来的 800 是 ADR 当初定的**优化目标**，实测未达成（瓶颈已定位在
    #: rerank 约 314ms/次 + 每次 recall 重建 3 个 httpx.Client 重载 CA 证书
    #: 约 100ms）。800 保留在 ADR C.B12 作为优化方向，不再作为告警阈值 ——
    #: 否则每次查询都告警，日志被淹，真正的退化反而看不见。
    COLD_QUERY_P95_MS: int = 3000

    # ---------- 模型供给 ----------
    EMBEDDING_PROVIDER: str = "local"
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    EMBEDDING_BASE_URL: str = "http://127.0.0.1:8082"
    EMBEDDING_DIM: int = 1024
    EMBEDDING_API_KEY: str | None = None

    RERANK_ENABLED: bool = False
    RERANK_MODEL: str = "BAAI/bge-reranker-v2-m3"
    RERANK_BASE_URL: str = "http://127.0.0.1:8083"
    #: rerank 服务的 Bearer key。为空时不发 header（本地服务不需要）。
    #: 混合部署（模型在高配机）时填上，避免任何能连到 8083 的进程都能白嫖算力。
    RERANK_API_KEY: str | None = None
    RERANK_CANDIDATES: int = 50
    #: CPU 上 bge-reranker-v2-m3 实测热身后 0.22-0.26s、冷启动更久。
    #: 原来 300ms 卡在边界上，真服务一开就几乎必然 ReadTimeout（等于白开）。
    #: 800ms 留足余量，且仍在 RECALL_BUDGET_MS=1500 之内。
    RERANK_TIMEOUT_MS: int = 800

    # ---------- 图片视觉概括（spec 056）----------
    #
    # **只在实时入口生效**：历史灌入不追溯（实测历史图只有 1% 能定位到文件）。
    # 关掉时行为与没有这个特性完全一致：图片消息只存 `[图片] <hash>` 占位符。
    IMAGE_CAPTION_ENABLED: bool = False
    #: 概括结果长度上限。
    #:
    #: **不能用小值**：带 thinking 的模型（deepseek-v4-flash 等）会把思考
    #: 也算进 max_tokens，320 会让它「想完就没额度输出」，直接空返回。
    #: 实测 320 时 3 张图失败 2 张，1500 时 3/3 成功。
    #: 提示词本身要求 40 字内，这里给宽松额度只为容纳思考过程。
    IMAGE_CAPTION_MAX_TOKENS: int = 1500
    #: 单张图概括的超时。视觉模型比纯文本慢，别用 LLM_TIMEOUT_MS 卡太死。
    IMAGE_CAPTION_TIMEOUT_MS: int = 60000

    #: `anthropic`（Messages API）或 `openai`（chat/completions）。
    #: 本机接的是 hongwang 网关，走 Anthropic 协议。
    LLM_PROVIDER: str = "anthropic"
    LLM_BASE_URL: str = "http://198.51.100.58:3000"
    LLM_MODEL: str = "deepseek-v4-flash"
    LLM_API_KEY: str | None = None
    LLM_TIMEOUT_MS: int = 60000

    # ---------- 语言信号（C.B13 v0.11 形态） ----------
    USER_DIRECTIVE_DAILY_MAX: int = 20
    EMOTION_BOOST: float = 0.15
    EXPLICIT_IMPORTANT_FLOOR: float = 0.85

    # ---------- 存储 ----------
    DATABASE_URL: str = "sqlite:///./data/memory.db"
    SQLITE_WAL: bool = True
    DB_BUSY_TIMEOUT_MS: int = 5000
    WEAVIATE_URL: str = "http://127.0.0.1:8081"
    #: gRPC 端口与 REST 不同（本机为避开 Dify 占用改成 50061）
    WEAVIATE_GRPC_PORT: int = 50061
    NEO4J_URI: str = "bolt://127.0.0.1:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "password"

    #: 语义边证据饱和公式的时间常数 τ（spec 069 B）：
    #:
    #:     confidence = 1 - (1 - prior) * exp(-(n - 1) / τ)
    #:
    #: `n` 是累计证据条数（含创建那次），`prior` 是创建时的初判。
    #: `τ` 越小越快饱和：`n = τ + 1` 时补足 `1 - 1/e ≈ 63%` 的剩余差距。
    #: 默认 2 → `n=3` 补 63%、`n=5` 补 86%。见 `core/edge_confidence.py`。
    EDGE_EVIDENCE_TAU: float = 2.0

    # ---------- 运维 ----------
    GUIDE_CHECK_CRON: str = "0 9 * * 1"
    ADMIN_TOKEN: str | None = None
    ADMIN_HOST: str = "127.0.0.1"
    ADMIN_PORT: int = 8765
    LOG_FILE: str = "logs/memory.log"
    LOG_LEVEL: str = "INFO"
    # 日志格式：text（默认，人读）或 json（一行一对象，便于采集）
    LOG_FORMAT: str = "text"

    # ---------- 校验 ----------

    @field_validator("MEMORY_NAMESPACE")
    @classmethod
    def _check_namespace(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not NAMESPACE_PATTERN.fullmatch(v):
            raise ValueError(
                f"MEMORY_NAMESPACE 非法: {v!r}；须匹配 ^[a-z0-9][a-z0-9_-]{{0,63}}$"
            )
        return v

    @field_validator("W_TIME_BASE", "W_IMP_BASE", "RECALL_DROP_RATIO", "RECALL_GAP_RATIO")
    @classmethod
    def _check_ratio(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"比例型配置须在 [0, 1]：{v}")
        return v

    @field_validator("EMBEDDING_DIM")
    @classmethod
    def _check_dim(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"EMBEDDING_DIM 必须为正：{v}")
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _YamlSource(settings_cls, _YAML_PATH),
            file_secret_settings,
        )


def load_settings(
    yaml_path: str | Path | None = None,
    **overrides: Any,
) -> Settings:
    """加载配置。

    Args:
        yaml_path: yaml 配置文件路径；None 表示不读 yaml。
        **overrides: 显式传参，优先级最高。

    Returns:
        完成校验的 Settings 实例。
    """
    global _YAML_PATH
    _YAML_PATH = Path(yaml_path) if yaml_path is not None else None
    try:
        return Settings(**overrides)
    finally:
        _YAML_PATH = None
