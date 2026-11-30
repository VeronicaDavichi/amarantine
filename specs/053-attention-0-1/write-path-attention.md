# 写入时传入 attention（spec 053 T8）

> 本文件是 [spec 053 README](README.md) 的子文档。

## 背景

**用户要求**：attention 不要预先配死，让 LLM 存数据的时候能输入。

原来只有两条路：单独的 `memory_attention` 工具、管理接口 PUT。
现在三个写入入口都能带 `attention`：

| 入口 | 能影响**这条**的摘要长度 | 写表 |
|---|---|---|
| `memory_remember(attention=)` | ❌ summary 是调用方给的，已成型 | ✅ |
| `/admin/ingest(attention=)` | ✅ 在切分**之前**拿到 | ✅ |
| `/admin/realtime(attention=)` | ❌ 文本已定 | ✅ |

**优先级**：请求显式传的 > 关注度表里的 > 默认低档。

## 为什么 `memory_remember` 影响不了摘要长度

它收到的是**已经切好的 summary 字符串**，不负责切分更不负责写摘要。
所以那一层的 attention 只能做一件事：**把「我关注这个人」记进表**，
让之后 ingest 的 `_detail_level_for` 查表时用上。

这条约束必须写进文档，否则会有人以为「传了 attention，这条就会变长」。
想要「这一批记得细」必须用 `/admin/ingest`。

## 实现

| 文件 | 改动 |
|---|---|
| `core/tools.py` | `memory_remember` 加 `attention` 属性（description 限制「只在用户明确表达时填」） |
| `services/remember.py` | `remember_event(attention=)` + `_remember_attention()`（targets 从 summary 提实体，与 `_detail_level_for` 同一套提取器） |
| `services/raw_quote.py` | `run_ingest(attention=)`：传了就**直接换算档位，不查表** |
| `entrypoints/admin_http.py` | `IngestRequest` / `RealtimeRequest` 加字段并贯通 |
| `tests/test_053_attention_write.py` | 12 条 |

`_remember_attention` 的两个设计点：

1. **放在写卡之后**：表写失败不该让卡写失败（卡是主路径，表是增强）
2. **targets 从 summary 提**：与 `_detail_level_for` 用同一个提取器，
   避免「设了『乌角鲨 0.9』、查的时候提出来是『乌角鲨称』导致档位不生效」

## 端到端验证

```
1) 写入前   乌角鲨 → brief
2) 写 attention=0.9
3) 表里     乌角鲨: 0.9  by=write  note=写入时由调用方指定
4) 写入后   乌角鲨 → rich
5) 隔离     周瑞智 → brief（不受影响）
```

**测试基线**：1833 passed（新增 12 条）。

## 真实 ingest 链路验证（2026-11-30）

**为什么必须单独验这条**：单测只证明「档位进了提示词」，
`data/e2e_attention.py` 只证明「`split_all` 三档有差异」。
但用户真正用的是 `/admin/ingest(attention=...)` —— 它要经过
job 调度 → 原文落库 → 切分 → 建卡 → 写图。任何一环丢了 attention，
效果就是零。

**设计**：同一段 8 轮对话（含多件事 + 人名），灌两个临时 namespace，
唯一变量是 `attention`：`verify053lo=0.1` / `verify053hi=0.9`。

| 指标 | 低档 0.1 | 高档 0.9 |
|---|---|---|
| 卡片数 | **6** | **2** |
| 摘要平均字数 | 19.8 | **74.5** |
| 摘要 P50 | 20 | 74 |
| 摘要最长 | 28 | 96 |
| **高档/低档 长度比** | — | **3.76×** |

**内容质量差异（同一条消息）**：

```
低档：小张告知下周要交接，因家里事忙不过来
高档：小张向「我」提出下周要交接工作，因为家里的事忙不过来、时间紧张
      （母亲最近住院）；「我」追问是否换工作
```

**高档把「母亲住院」这个背景记住了** —— 低档完全丢了。
这正是 attention 想要的效果：在意的人，连他的处境一起记下来。

### ⚠️ 必须预警的副作用：卡片数 6 → 2

高档把「交接」相关的 4 段合并成了 1 张。语义上没错（一个完整事件本该
含起因和结果），但意味着：

> **attention 调高时，卡片粒度会变粗。**

检查了合并后的卡：它合并的是「同一件事的前后因果」，不是「不同事件混在一起」
（bug 相关的那张没混进母亲住院）。所以质量是可以接受的。

但这与 spec 055（每卡只挂自己的原文、要细粒度）存在张力：
attention 高 → 一条卡覆盖更多原文 → 单卡 `raw_quote_ids` 变多 → 又回到
「一张卡装多个话题」。

**当前判断**：这是产品取向的取舍，不是 bug。在意的人，你更想要
「一张卡把这件事的来龙去脉说清」，而不是「拆成 4 张各说一半」。
但如果以后发现「关注对象的记忆反而难检索」，这里是第一嫌疑点。

### 验证脚本

`harness/verify_053_ingest.py` —— 可重跑（自己清理 namespace 的提示）。
