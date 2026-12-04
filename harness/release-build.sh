#!/usr/bin/env bash
# 构建发布镜像 → 冒烟验证 → 导出 tar（v0.1.1 起用）。
#
# 用法：
#   bash harness/release-build.sh                 # 版本取 SERVER_VERSION，平台 linux/amd64
#   bash harness/release-build.sh 0.1.1
#   DOCKER_BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim \
#     bash harness/release-build.sh 0.1.1         # Docker Hub 不可达时
#   SKIP_SAVE=1 bash harness/release-build.sh     # 只构建不导 tar
#
# ## 为什么要冒烟验证
#
# 踩过一次：`amarantine-admin:dev` 里跑的是**旧代码** —— 容器 healthy、
# `docker ps` 正常，但行为是几天前的，排查很久才发现镜像是陈的。
# 所以构建后必须验证「镜像里真的是这版代码」。
#
# ## 为什么固定 linux/amd64
#
# 目标部署机是 amd64。在 arm64 宿主上不显式指定会打出 arm 镜像，
# 到部署机 `exec format error`。显式 `--platform` 让这一点不可能搞错。
set -euo pipefail

cd "$(dirname "$0")/.."

VERSION="${1:-}"
if [[ -z "$VERSION" ]]; then
  VERSION="$(grep -oP 'SERVER_VERSION = "\K[0-9.]+' back_end/src/memory/core/tools.py)"
fi

PLATFORM="linux/amd64"
BASE_IMG="${DOCKER_BASE_IMAGE:-python:3.12-slim}"
IMAGE="amarantine-admin:${VERSION}"
OUT_DIR="dist"
OUT_TAR="${OUT_DIR}/amarantine-admin-${VERSION}-amd64.tar"

echo "== 构建 ${IMAGE}（platform=${PLATFORM} base=${BASE_IMG}）=="
docker build \
  --platform "${PLATFORM}" \
  --build-arg BASE="${BASE_IMG}" \
  --build-arg APP_VERSION="${VERSION}" \
  -t "${IMAGE}" \
  -t amarantine-admin:dev \
  back_end

echo
echo "== 冒烟 1：镜像里的代码版本 =="
GOT="$(docker run --rm --platform "${PLATFORM}" --entrypoint python "${IMAGE}" \
  -c 'from memory.core.tools import SERVER_VERSION; print(SERVER_VERSION)')"
echo "  镜像内 SERVER_VERSION = ${GOT}"
if [[ "${GOT}" != "${VERSION}" ]]; then
  echo "  ✗ 不一致：期望 ${VERSION}" >&2
  exit 1
fi

echo
echo "== 冒烟 2：OCI 标签与架构 =="
docker inspect -f '  image.version = {{ index .Config.Labels "org.opencontainers.image.version" }}' "${IMAGE}"
docker inspect -f '  architecture  = {{ .Architecture }}' "${IMAGE}"

echo
echo "== 冒烟 3：admin_http 可导入（不连外部依赖）=="
# app 由 create_app() 工厂创建，不是模块级变量 —— 验证工厂可导入、
# 能取到签名即可（不启动服务、不发网络请求）。
docker run --rm --platform "${PLATFORM}" --entrypoint python "${IMAGE}" \
  -c 'import inspect, memory.entrypoints.admin_http as m; print("  create_app:", inspect.signature(m.create_app))'

if [[ "${SKIP_SAVE:-0}" == "1" ]]; then
  echo
  echo "✓ 镜像就绪（SKIP_SAVE=1，未导出 tar）：${IMAGE}"
  exit 0
fi

mkdir -p "${OUT_DIR}"
echo
echo "== 导出 tar：${OUT_TAR} =="
docker save -o "${OUT_TAR}" "${IMAGE}"
ls -lh "${OUT_TAR}" | awk '{print "  大小:", $5}'
echo "  校验: sha256sum"
sha256sum "${OUT_TAR}" | sed 's/^/  /'

echo
echo "✓ 发布产物：${IMAGE} → ${OUT_TAR}"
echo "  部署机导入：docker load -i $(basename "${OUT_TAR}")"
