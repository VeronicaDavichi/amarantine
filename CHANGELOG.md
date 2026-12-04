# 变更记录

本项目用 [LeanSpec](specs/) 记录设计决策，本文件只记**对使用者可见**的变化。
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)：`MAJOR.MINOR.PATCH`。

> 分工：本文件记**改了什么**（按版本累积）；
> [`docs/release-notes/`](docs/release-notes/) 记**怎么用、有什么限制**
> （每版一份，与 GitHub Release 正文逐字一致，含「未验证」的诚实披露）。

## [0.1.1] - 2026-12-04

> **发布包含 Docker 镜像**：`bash harness/release-build.sh 0.1.1`
> 产出 `amarantine-admin:0.1.1`（同时打 `:dev`）。
> 镜像带 OCI 版本标签，构建后会冒烟验证「镜像里真的是这版代码」。

### 新增
- **默认只查图**：`memory_recall` 加 `need_detail` 入参（默认 false）。
  日常聊天走图（广度 + 关系），只有明确要原话时才拉向量与原文 ——
  参考数据量显著下降，日常回答不再糊一堆原文
- **图查空自动回退**：query 里的词不是图实体时，自动回退向量/BM25/原文，
  返回结果里带 `fallback` 标记。修掉「图没锚点就一条也召回不到」
- **空壳提问识别**：只有「最近」「那个」「之前」这类词时不再硬查，
  返回 `empty_reason=query_too_vague` 并给出反问提示
  （原来会返回 25–53 条全不相关的卡）
- **列表模式**：「最近有什么重要的事」这类按时间 + 重视程度列，
  不再当相似度查询
- **别名自动累积**：从「A 用称呼叫 B、B 引用回应」与「@账号 + 紧邻称呼」
  两种结构推断别名，**低置信度起步、反复触发才升档**，永不自动标 exact。
  摄取时自动累积，无需人工跑脚本
- **会话身份规范化**：`qq-g-<群号>` / `qq-p-<号>`。批次信息只进幂等键，
  不再混进会话身份 —— 修掉「同一群被切成多个会话、跨窗口看不到前文」
- **importance 有了真实分布**：一日内实体提及占比作为强度加成，
  并做候选集内归一化。跨度从 0.135 提升到 0.355
- **延伸属性**：高 attention 主体的「母亲/拥有什么/身份」等事实入图（8 类谓词）
- **来源可追溯**：卡片记录 `msg_id` 与 `reply_to`，别名证据按消息去重、跨次幂等
- `harness/release-build.sh`：构建发布镜像 + 版本冒烟验证

### 变更
- **预定义语义关系分支不再维护**：`OWNS` / `MAINTAINS` / `DEPENDS_ON` /
  `COLLABORATES_WITH` 四条边在本域实测全为 0，依赖它们的交集/并集/层级/
  语义扩展四路全部空转，已删除。改用**事件桥接**（谁和谁共同参与了多少件事）
- **两跳扩展限定扩散范围**：只从「锚点 + 其一级结果」扩散，
  不从中间节点再扩（防止图打通后组合爆炸）
- `attention` 与 `importance` 明确为两个维度：前者是情感卷入，后者是当日提及强度
- 配置项减少 18 个（上述删除分支的开关），统一由 `docs/config-reference.md` 反映

### 修复
- **召回计数从未写入**：`recall_count` / `confirmed_by_use` 一直是 0 ——
  计数器写好了但召回侧从不传实例。已接线（单例 + 维护 tick 落盘）
- **情绪 0.0 被写成 None**：「平静」与「未标注」在数据里不可区分。
  现在 `[]` 表示打标失败、`0.0` 表示真的平静
- **打标失败伪装成 0**：失败不再静默写成 0，卡片留 `None`
- 会话类型判断改用源数据权威标记（群列表），不再靠发言人数猜
- `event_id` 锚定原文：summary 变为可更新字段

### 升级注意
- SQLite 与 Weaviate schema 均有**向后兼容的自动迁移**（加列 / 加属性），
  无需手动操作；旧数据可直接用
- 若此前跑过旧版重灌，`raw_quote.reply_to` 为空属正常（旧导出没带引用），
  别名推断会自动跳过这些消息
- 已删除的语义关系配置项若仍写在 `.env` 里会被忽略（不会报错）

## [0.1.0] - 2026-11-20

### 新增
- `docker-compose.yml` 增加 `admin` 服务（后端镜像 `back_end/Dockerfile`），
  一条 `docker compose up -d` 起全套依赖 + 后端
- `GET /health` 汇总四项依赖状态（`degraded` / `deps` / `down`），5 秒缓存
- 备份 / 还原：`harness/backup_state.py`（SQLite 在线备份 + 卡片 JSONL 含向量 + 图 JSONL）、
  `harness/restore_state.py`（按 namespace 还原并校验条数）
- SQLite schema 版本与迁移：`memory/services/schema.py`（`PRAGMA user_version`，
  有序幂等迁移，拒绝降级）
- `memory_whoami` MCP 工具 + `GET /admin/whoami`：回答「我是谁」与「我与别人的关系」
- 「我」参与关系层：账号昵称 / 群名片 / 第一人称代词统一归到 `acct_<self_uid>`
- `harness/rebind_self_edges.py`（已有边重指）、`harness/scan_self_mentions.py`（看多少卡提到我）
- 文档：`docs/quickstart.md`（冷启动）、`docs/degradation.md`（依赖挂掉会怎样）、
  `docs/config-reference.md`（86 项配置，自动生成）
- 协作文件：`CONTRIBUTING.md`、`SECURITY.md`、`.github/workflows/ci.yml`
- 实体抑制：`entity_suppress` 表 + `GET /admin/entities/suppress`
  （人名碎片不再被建成实体；写图侧也过滤，重放不复活）
- emoji 昵称派生别名：`harness/emoji_alias_scan.py`（`便携式🦆🍗 → 便携式`，
  候选须在语料出现 ≥3 次才采纳）

### 变更
- **营销内容不再参与关系抽取**（营销只用于「有没有关注的子项」）
- 关系层只保留陈述通道；行为通道停用（数据凑不齐，映射表保留）
- 空名字/连续串切片不再当人名（`新机子瓦一兔子` 这类谐音不拆）

### 修复
- 别名扩展召回从未生效（预算被主召回耗尽）→ 改「从总预算预留」
- 会话内 `merge_into` 从未生效（提示词没把已有卡给模型）→ 注入 + 白名单
- 越界 `source_indices` 静默丢卡 → 计数 + 不建卡

### 安全 / 隐私
- 工作区脱敏（真实姓名 / 内网 IP / QQ 号），映射表外置且不入库
- `data/`、`corpus/`、`backups/`、`docs/labeling-data.js`、`.env`、
  `harness/.privacy-map.json` 全部 gitignored

---

## 发布前检查（全部通过）

| 项 | 状态 | 证据 |
|---|---|---|
| G1 可安装 | ✅ | 镜像 1.15GB 构建成功；`compose up -d admin` → healthy；`/health` 四项 ok |
| G2 数据安全 | ✅ | 备份含向量；A3 还原一致；A4 库 v0→v2 幂等迁移 |
| G3 可运维 | ✅ | 配置 94 项；降级五类；`LOG_FORMAT=json` 实测合法 |
| G4 合规 | ✅ | LICENSE MIT；依赖 59 包无 GPL；A5 历史干净；脱敏 0 残留 |
| G5 可验证 | ✅ | CI 两 job 全绿；A7 `verify_all --static` 全绿 |
| A1 | ✅ | 容器全链路：写入 1 卡 → 召回命中 → purge 干净 |
| A2 | ✅ | `check_doc_cmds.py --run`：44 个脚本存在且可启动 |
| A3–A7 | ✅ | 见 [发布检查清单](docs/release-checklist.md) |

**已知限制（不隐藏）**

- 关系层 precision 0.95 / recall 0.67；行为通道停用（数据不足）
- 召回 hit@5 = 0.50
- 单机单租户；`namespace` 不是鉴权边界；单 `ADMIN_TOKEN`；默认无 TLS
- 中文群聊优先，英文语料未验证

许可证：MIT（见 [LICENSE](LICENSE)）。
