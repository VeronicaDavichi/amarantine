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
