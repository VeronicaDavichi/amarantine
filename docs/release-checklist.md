# 发布检查清单（v0.1.1）

> ## 🚦 发版前必跑（不是可选）
>
> ```bash
> bash harness/ci-local.sh
> ```
>
> 它按 `.github/workflows/ci.yml` 的顺序跑五步并断言每步退出码：
> 单元测试 / 无外部服务时不失败 / spec 骨架 / 文档与代码一致 /
> 文档命令存在 / 工作区脱敏。
>
> **为什么必跑**：v0.1.1 发布时我「本地测试绿 → 直接发版」，
> 结果**连续 6 次推送 CI 全红**。根因是 CI 的检查项比本地那次多，
> 而集成测试在无 Weaviate/embedding 的 CI 里会 fail —— 本地有服务，
> 永远复现不了。这条能挡住整批红。
>
> 跑完确认最后一行是 `✓ 全部步骤通过 —— 与 CI 的检查项一致`。

对照 [spec 049](../specs/049-open-source-release/README.md) 的五道门与 A1–A7。
**这张表只写「已验证 / 未验证」，不写期望。**

## 已验证（本仓库内可复现）

| 编号 | 验收 | 证据（命令 → 结果） |
|---|---|---|
| **G1** | `/health` 汇总四依赖 | `curl /health` → `degraded=false`，四依赖 ok（含毫秒） |
| **G1** | `compose` 含 admin | `docker compose config --services` → embedding / neo4j / weaviate / admin |
| **G1** | `.env.example` 与配置对齐 | `harness/check_env_coverage.py` → 94/94 完全对齐 |
| **G2** | 备份三处齐全 | `harness/backup_state.py` → memory.db + cards.jsonl（含向量）+ graph_*.jsonl + manifest |
| **G2 · A3** | 备份→清空→还原一致 | `verify046b`：3 卡 / 10 节点 / 24 边，还原后计数一致 |
| **G2 · A4** | 旧库能迁移 | 真实库 v0→v2，重跑为空（幂等），`raw_quote` 9415 行完好 |
| **G3** | 配置清单 | `harness/gen_config_doc.py` → 94 项分组文档 |
| **G3** | 降级路径写清 | `docs/degradation.md`（五类依赖逐一写表现/丢不丢/怎么恢复） |
| **G3** | 结构化日志 | `LOG_FORMAT=json` → 实测 4 行合法 JSON / 0 非法 |
| **G4** | 许可证 | `LICENSE` = MIT（`1c21a8d` 起就有） |
| **G4** | 依赖许可清单 | `docs/third-party-licenses.md`（59 包，无 GPL/AGPL 传染） |
| **G4** | 协作文档 | `CONTRIBUTING.md`、`SECURITY.md`、README 重写 |
| **G4 · A5** | 历史无真实语料 | `git log --all --name-only` 只命中两个 spec 的 README 路径；最大 blob 是 `uv.lock` |
| **G4** | 工作区脱敏 | `harness/scrub_privacy.py` → 0 处待替换 |
| **G5** | CI | `.github/workflows/ci.yml`（test + privacy 两个 job，7 步） |
| **G5** | CHANGELOG | 本文件 |
| **A2** | 文档命令存在且可启动 | `harness/check_doc_cmds.py --run` → 44 个脚本全部 ok |
| **A6** | **CI 在 GitHub 实际跑通** | run `44653037541`：`test` 40s（1643 passed / 13 skipped）+ `privacy` 4s，两 job 全绿 |
| **A1** | **镜像构建 + 容器全链路** | 镜像 1.15GB 构建成功；`compose up -d admin` → `healthy`；`/health` 四项 ok、`degraded=false`；写入 1 卡 → 召回命中 `tr_6f693c9cd357` → purge 干净（`a1-smoke`） |
| **A7** | 静态全绿 | `bash harness/verify_all.sh --static` → 1656 passed / 50 spec / 文档一致 / 命令存在 |

### A1 的一个限定（必须说清）

A1 的构建用的是**镜像站**（`docker.m.daocloud.io`），不是 Docker Hub 直连：
本机 `registry-1.docker.io` 不可达（`dial tcp 199.59.148.222:443: i/o timeout`）。

因此准确表述是：**「`Dockerfile` + `docker-compose.yml` 在换基础镜像源后可构建、
可启动、全链路可用」已实测**；「Docker Hub 直连路径」未在本机跑过
（差异仅为基础镜像来源，与代码无关）。

`docker-compose.yml` 的 `BASE` 就是这个开关，默认 `python:3.12-slim`：

```bash
DOCKER_BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim docker compose up -d
```

## 未验证（需要你在一台干净机器上做）

| 编号 | 验收 | 为什么本机做不到 |
|---|---|---|
| **A2（人工部分）** | 照 `docs/quickstart.md` 从 clone 走到第一次 recall | 本机已有数据与 .env，不是干净状态 |
| **A1（Docker Hub 直连）** | 不配 `DOCKER_BASE_IMAGE` 直接 `docker compose up -d` | 本机拉不到 Docker Hub；且没有可上传镜像的 registry 账户 |

## A1 的复现命令（已验证，经镜像站）

```bash
git clone <repo> amarantine && cd amarantine
DOCKER_BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim \
  docker compose up -d                    # 含 admin，首次 3–5 分钟
docker compose ps                         # 五个服务 healthy/running
curl -s http://127.0.0.1:8765/health | python3 -m json.tool
# 期望：status=ok，degraded=false，deps 四项 ok:true
```

## 已知限制（发布时不要隐藏）

- 关系层 precision 0.95 / recall 0.67；**行为通道停用**（数据不足）
- 召回 hit@5 = 0.50（最难的那批是纯闲聊卡）
- 单机单租户；`namespace` 不是鉴权边界；单 `ADMIN_TOKEN`；默认无 TLS
- 中文群聊优先，英文语料未验证
- 仓库不含任何语料；`data/`、`corpus/`、`backups/` 全部 gitignored

---

# v0.1.1 增量（2026-12-04）

本次只列**与 v0.1.0 不同**或**需要重新验证**的项。v0.1.0 已验过的基线能力
（备份/还原、schema 迁移、脱敏、CI）不重复列，改动未触及它们。

## 已验证

| 编号 | 验收 | 证据（命令 → 结果） |
|---|---|---|
| **B1** | 全量测试 | `.venv-linux/bin/python3 -m pytest -q` → **2374 passed** |
| **B2** | spec 骨架一致 | `python3 harness/check_spec.py` → 82 个全绿 |
| **B3** | 工作区脱敏 | `harness/scrub_privacy.py --check` → 0 处待替换 |
| **B4** | 版本号统一 | `core/tools.SERVER_VERSION` 与 FastAPI `version` 均 0.1.1 |
| **B5** | **amd64 镜像构建** | `bash harness/release-build.sh 0.1.1` → 构建成功 |
| **B6** | **镜像内代码是本版** | 容器内 `SERVER_VERSION` → `0.1.1` |
| **B7** | **镜像架构** | `docker inspect -f '{{ .Architecture }}'` → `amd64` |
| **B8** | **OCI 版本标签** | `org.opencontainers.image.version` → `0.1.1` |
| **B9** | **导出 tar** | `dist/amarantine-admin-0.1.1-amd64.tar` → 290M |
| **B10** | tar 可用 | `manifest.json` RepoTags = `amarantine-admin:0.1.1`，11 层 |
| **B13** | 发布说明入库 | `docs/release-notes/v0.1.1.md`，与 `gh release view` 的 body 逐字一致（已 diff 核对）|
| **B14** | **发版前跑了 ci-local.sh** | `bash harness/ci-local.sh` → 五步全 ✓ |

### B9/B10 的校验和

```
sha256  6a93c63439685db7abaa955f989362c45d253200da98025d60eb152b4f62ec0e
file    dist/amarantine-admin-0.1.1-amd64.tar
size    290M
```

部署机导入：

```bash
docker load -i amarantine-admin-0.1.1-amd64.tar
docker run --rm amarantine-admin:0.1.1 python -c \
  "from memory.core.tools import SERVER_VERSION; print(SERVER_VERSION)"
```

## 未验证（本轮做不到 / 需干净机器）

| 编号 | 验收 | 为什么本机做不到 |
|---|---|---|
| B5' | Docker Hub 直连构建 | `registry-1.docker.io` 不可达（i/o timeout），用的是镜像站 `docker.m.daocloud.io` |
| B11 | PyPI 直连构建 | `files.pythonhosted.org` 超时；本轮靠**已有构建缓存**跳过 `apt+pip install uv` 层 |
| B12 | 部署机实跑 | 没有干净的 amd64 机器；tar 只验到结构与架构 |

### B11 的说明（重要，别被「构建成功」误导）

本轮构建**命中缓存**：`apt-get install curl` 与 `pip install uv==0.11.13`
两层复用了 `amarantine-admin:dev` 既有的层。

第一轮我失败过 —— 因为把 `LABEL/ENV` 写在 `FROM` 之后，改变了镜像 config，
导致其后所有 RUN 层失效、必须重跑 apt+pip，于是撞上 PyPI 超时。
把版本标签挪到文件末尾后才成功。

**所以准确表述是**：「本机用镜像站基础镜像 + 已有依赖缓存，可构建出 amd64 镜像」；
「在完全无缓存的干净环境里从零构建」未在本机验证 —— 那需要能连 PyPI 的网络。

## 本轮改动要点（给发布说明用）

- 默认只查图（`need_detail` 入参）+ 图查空自动回退内容通道
- 空壳提问识别 + 列表模式
- 别名从对话结构自动累积（低置信度起步、反复触发升档）
- 会话身份 `qq-g-*` / `qq-p-*`
- importance 由「当日提及占比」加成，跨度 0.135 → 0.355
- 删除预定义语义关系分支（四条边实测全 0，改用事件桥接）
- 修复召回计数从未写入（第 9 个「组件在、接线没接」）

详细条目见 `CHANGELOG.md` 的 `[0.1.1]`。
