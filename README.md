# amarantine

**给大模型用的、自托管的长期记忆服务。** 通过 MCP 写入与召回记忆，人通过本地 HTTP 通道复核、纠错与遗忘。

[English](#english) · [中文](#中文)

---

## 中文

### 这是什么

大模型没有跨会话的记忆。amarantine 给它一个：记忆以**事件卡**为单位，原文、摘要与派生图分层保存，既能做语义召回，也能回答「谁参与了什么」「他原话怎么说的」「最近有什么重要的事」。

```
┌──────────────────────────────────────────────────────────┐
│ MCP Host（Claude Desktop / DSH / 其它）                    │
│   └─ 拉起子进程  env: MEMORY_NAMESPACE=xxx                 │
│        └─ memory-mcp（stdio JSON-RPC，7 个工具）             │
└──────────────────────────────────────────────────────────┘
                  ↓ 共用 service 层
┌──────────────────────────────────────────────────────────┐
│ FastAPI — 127.0.0.1:8765（管理通道 + /health）              │
└──────────────────────────────────────────────────────────┘
                  ↓
   Weaviate（事实源：事件卡 + 向量）
   Neo4j（派生图：事件参与、提及、别名、延伸属性；可整张重建）
   SQLite（原文 / job / 召回计数 / 各类留痕）
   LLM 网关 · embedding · rerank（外部依赖）
```

### 核心能力

- **7 个 MCP 工具**：`memory_recall` / `memory_remember` / `memory_forget` / `memory_block` / `memory_attention` / `memory_whoami` / `memory_feedback` —— 写入、召回、遗忘、按人屏蔽、关注度、身份查询、有效引用反馈闭环。
- **原文可溯源**：每条原文进 SQLite（不可变、幂等去重），卡片带 `raw_quote_ids`，任何摘要都能回到原话。
- **可解释的混合召回**：向量 / BM25 / 原文分词索引 / 图通道 / 溯源通道，RRF 融合（k=60），带时间衰减、token 预算、动态 K；`trace` 记录每路命中多少、为什么被过滤。
- **默认只查图，细节按需**：`need_detail=False`（生产默认）走图；需要「他原话怎么说的」时调用方传 `need_detail=True`，才加内容通道并附原文。图查空会自动回退内容通道并标记 `fallback`。
- **事件桥接的关系图**：图里是事件参与（主格/宾格 `INVOLVES`）、提及（`MENTIONS`）、事件子项（`RELATED`）、延伸属性（`EXTENDS`）与别名（`ALIAS_OF`）。关系不再预计算成 `OWNS` 等边，改为按**共同参与的事件**推导。
- **讲不清的提问不硬猜**：空壳提问返回 `empty_reason=query_too_vague` + 反问提示；「最近有什么重要的事」走列表模式（按时间 + 关注度/重要度），不当相似度查询。
- **别名自动累积**：从「A 用称呼叫 B、B 引用回应」与「@账号 + 紧邻称呼」两种结构提取证据，`msg_id` 去重、跨次幂等；低先验起步，反复触发才升档，**永不自动标 `exact`**。
- **时间与会话身份**：会话身份规范为 `qq-g-<群号>` / `qq-p-<号>`；批次窗口只进幂等键，不进会话身份，跨窗口能看到前文。
- **可运维**：Docker Compose 一条命令起依赖；备份/还原（含向量与图）、schema 自动迁移、隐私扫描、离线门禁、设计规格与测试同仓。

### 它解决什么问题

| 问题 | 做法 |
|---|---|
| 模型记不住上次的决定 | 事件卡 + 多通道召回，`recall` 带 token 预算与时间衰减 |
| 「他说过什么」查不到原话 | 原文进 SQLite，卡片带 `raw_quote_ids` 可溯源；`need_detail=True` 附原文 |
| 同名多账号、群名片天天改 | 账号锚定（uid）> 备注 > 昵称 > 姓名，按 scope 查 |
| 一张卡说错话就永远错 | 事实层只软删；卡片有版本与冲突记录 |
| 记了一堆垃圾 | 遗忘扫描（保留期 + 硬信号保护）+ 营销闸门 |
| 用户说「上次那个」说不清 | 空壳提问识别 → 先反问；列表模式接「最近有什么重要的」 |
| 同一个人的旧昵称认不出 | 引用回应 / @+称呼 → 低置信度别名证据累积 |

### 30 秒快速开始

```bash
docker compose up -d            # weaviate + neo4j + embedding + rerank + admin
curl -s http://127.0.0.1:8765/health | python3 -m json.tool
# 期望 degraded=false，四依赖 ok
```

Docker Hub 拉不动时（国内常见）：`DOCKER_BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim docker compose up -d`。

`.env` 最少改哪三项、第一次写入/召回、接 MCP 客户端、常见卡点，见 **[冷启动文档](docs/quickstart.md)**。

### 不同问法走哪条路

| 用户问法 | 走哪条 |
|---|---|
| 「某人最近在忙什么」 | 活动 / 溯源意图 → 只查图（`provenance` 通道），按时间与摘要返回 |
| 「他原话怎么说的」「具体经过」 | 调用方传 `need_detail=True` → 向量 / BM25 / 原文 + 附原文片段 |
| 「最近有什么重要的事」 | 列表模式（时间 + 关注度 / 重要度），不按语义相似度 |
| 「我记得有件事想不起来了」 | 空壳判定 → `query_too_vague`，提示调用方先反问，不返回噪声 |
| 普通关系 / 事件查询 | 图通道（默认）＋两跳扩展（只从锚点及其一级结果扩散） |

### MCP 工具

| 工具 | 作用 |
|---|---|
| `memory_recall` | 查长期记忆；`need_detail` 控制是否带原文细节 |
| `memory_remember` | 写入一条事件摘要（谁做了什么、结果如何） |
| `memory_forget` | 请求遗忘（软删，事实层保留） |
| `memory_block` | 按人/事物屏蔽，不删历史，解除即恢复 |
| `memory_attention` | 设置某人/事物的情感卷入强度（0–1），影响摘要详略与遗忘保护 |
| `memory_whoami` | 回答「我是谁」与「我与别人的关系」 |
| `memory_feedback` | 回报本次实际引用的 `event_id`，推进 `confirmed_by_use` |

### 实测数字（不是承诺，是某次真实测量的快照）

| 指标 | 值 | 说明 |
|---|---|---|
| 单测 | **2374 passed** | 本地全量（2026-12-04）；无外部服务时 28 条集成测试自动 skip（离线门禁 2346 passed / 28 skipped）|
| 召回 hit@5 | **0.983**（60 样本） | 句子级原话检索（`need_detail=True`）：用**原文片段**当 query，不拿摘要反向搜；2026-12-01 实测（spec 071）|
| 召回 hit@1 / MRR | 0.867 / 0.912 | 同一批 60 条样本（spec 071）|
| 主题型查询 | precision 0.724 / recall 0.818 | 4 个主题 × 3 种问法（spec 063）|
| 召回延迟 | P50 212 ms / P95 580 ms | 60 样本（spec 057–058 两次实测；之后未重测）|
| 设计规格 | 82 个 spec | 每个决策、取舍与踩过的坑都在 `specs/` |

> 口径：hit@5 的 0.983 是「找原文」（`need_detail=True`，跑向量 / BM25 / 原文通道）。
> 生产默认 `need_detail=False` 只查图，日常聊天与关系查询走这条路；图查空会自动回退内容通道。
> 更早的 spec 059 / 060 在倒排精排生效后曾测得 hit@5 1.000，最新一次记录是 spec 071 的 0.983。

### 质量与验收

```bash
bash harness/ci-local.sh                # 本地复现 CI 的全部检查项（发版/推送前必跑）
bash harness/verify_all.sh --static     # 单测 + spec 骨架 + 文档一致 + 环境覆盖 + 隐私扫描
bash harness/verify_all.sh              # 再加真库验收（需容器与 LLM 网关）
```

CI（`.github/workflows/ci.yml`）分 `test` 与 `privacy` 两个 job：单测、**离线门禁**（无 Weaviate/embedding 时集成测试必须 skip 而不是 fail）、spec 骨架、文档与代码一致、文档里的 harness 命令真实存在、工作区脱敏扫描。`bash harness/ci-local.sh` 与它逐项对齐。

### 文档

| 文档 | 内容 |
|---|---|
| [冷启动](docs/quickstart.md) | clone → 起服务 → 第一次 remember/recall → 接 MCP |
| [降级行为](docs/degradation.md) | LLM / 向量库 / 图库挂掉时会发生什么 |
| [配置项参考](docs/config-reference.md) | 133 项配置（自动生成，含默认值与源码注释） |
| [用户手册](docs/user-manual.md) | 导入、召回、复核、遗忘、关系层、实体抑制 |
| [架构决策记录](docs/ADR-001-memory-architecture.md) | 数据模型与关键取舍 |
| [设计规格](specs/) | 82 个 spec：每个决策与踩过的坑 |
| [发布说明](docs/release-notes/) | 每版的使用说明与已知限制（与 GitHub Release 正文一致） |
| [设计审计](docs/design-audit.md) | 对「假实现 / 接线没接」的自我审计记录 |
| [发布检查清单](docs/release-checklist.md) | 发布前的验收项与实测证据 |

### 外部依赖

| 依赖 | 用途 | 必需 |
|---|---|---|
| LLM 网关（OpenAI 兼容 / Anthropic Messages） | 事件切分、标签复核、延伸事实抽取 | **必需**（不可用时降级成原文卡） |
| Weaviate | 卡片与向量（事实源） | 必需 |
| Neo4j | 派生图 | 必需（可重建） |
| embedding / rerank | bge-m3 / bge-reranker | embedding 必需；rerank 可选且默认关闭（CPU 上超时，改用倒排精排） |
| [nbnhhsh](https://github.com/itorr/nbnhhsh) | 拼音缩写猜全称（`lysk → 恋与深空`） | 可选，默认关 |

### 已知限制

**取舍（不是 bug）**

- 单机、单租户；`namespace` 是隔离粒度，**不是鉴权边界**；只有一个 `ADMIN_TOKEN`；默认无 TLS
- 中文群聊优先；英文语料未验证
- 预定义语义关系边（`OWNS` / `MAINTAINS` / …）已移除；关系改用**事件桥接**（按共同参与的事件）推导，`EXTENDS` 延伸属性尚未接入召回
- `hit@5 = 0.983` 是句子级原话检索口径；主题型（0.724 / 0.818）与模糊型查询仍弱得多（spec 063），模糊型由列表模式与空壳提示兜底
- 仓库不含任何语料；`data/`、`corpus/`、`backups/` 全部 gitignored

**待办**

- 列表模式的去噪与排序依据（spec 082）；`EXTENDS` / `Satellite` 升格后再接入召回
- 部分能力的召回率未量化（只测了 precision）

**最近版本**：v0.1.1（2026-12-04）——默认只查图、图查空回退、空壳提问识别、别名自动累积、importance 当日提及占比加成与候选集归一化、会话身份规范化。完整变更见 [CHANGELOG](CHANGELOG.md) 与 [v0.1.1 发布说明](docs/release-notes/v0.1.1.md)。

**许可**：[MIT](LICENSE) © 2026 VeronicaDavichi。

---

## English

### What this is

A **self-hosted long-term memory service for LLMs**. Models write and recall memory through MCP (7 tools over stdio JSON-RPC); humans review, correct and forget through a local HTTP admin channel.

Memory is stored as *event cards*: raw quotes in SQLite (immutable, traceable), cards and vectors in Weaviate (source of truth), and a derived property graph in Neo4j (rebuildable). Beyond semantic search it handles time, aliases, attention, importance, conflict versions, and vague queries.

### Highlights

- **Traceable memory** — every card points back to `raw_quote_ids`; quotes live in SQLite and are never mutated.
- **Explainable hybrid recall** — vector / BM25 / raw-text index / graph / provenance channels, RRF fusion (k=60), time decay, token budget, dynamic K, and a per-query `trace`.
- **Graph-first by default** — `need_detail=False` (production default) runs graph channels; `need_detail=True` adds content channels and raw-quote detail. An empty graph automatically falls back to content channels (`trace.fallback`).
- **Event-bridged relations** — graph edges are event participation (`INVOLVES` subject/object), mentions (`MENTIONS`), event subsets (`RELATED`), extended attributes (`EXTENDS`) and aliases (`ALIAS_OF`); no precomputed `OWNS`/`MAINTAINS` edges.
- **No guessing on unclear queries** — vague queries return `empty_reason=query_too_vague` with a clarification hint; "what happened recently" uses list mode (time + attention/importance).
- **Alias evidence accumulation** — evidence from "A calls B by name, B quotes/replies" and "@account + adjacent vocative"; deduplicated by `msg_id`, idempotent across runs, low prior, promoted only on repetition, never `exact`.
- **Canonical session identity** — `qq-g-<group>` / `qq-p-<peer>`; ingestion batches live only in dedupe keys, so a session spans window boundaries.

### Quick start

```bash
docker compose up -d
curl -s http://127.0.0.1:8765/health | python3 -m json.tool   # expect degraded=false

# If Docker Hub is unreachable:
# DOCKER_BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim docker compose up -d
```

See [quickstart](docs/quickstart.md) for `.env` minimums, first write/recall, and MCP client wiring.

### Measured numbers (a snapshot, not a promise)

| Metric | Value |
|---|---|
| Unit tests | **2374 passed** (local; 28 integration tests auto-skip without external services) |
| Recall hit@5 | **0.983** (60 samples, sentence-level raw-quote lookup via `need_detail=True`; 2026-12-01, spec 071) |
| Recall hit@1 / MRR | 0.867 / 0.912 (same 60 samples) |
| Topic queries | precision 0.724 / recall 0.818 (4 topics × 3 phrasings, spec 063) |
| Recall latency | P50 212 ms / P95 580 ms (60 samples, spec 057–058 snapshots) |
| Design specs | 82 specs documenting decisions, trade-offs and failures |

`need_detail=True` is the raw-quote lookup path; the default `need_detail=False` is graph-only. Earlier snapshots after inverted rerank (spec 059/060) reported hit@5 1.000; the latest recorded measurement is 0.983 (spec 071).

### Docs

[quickstart](docs/quickstart.md) · [degradation](docs/degradation.md) ·
[config reference](docs/config-reference.md) · [user manual](docs/user-manual.md) ·
[architecture](docs/ADR-001-memory-architecture.md) · [specs](specs/) ·
[release notes](docs/release-notes/) · [design audit](docs/design-audit.md)

### License

MIT — see [LICENSE](LICENSE).
