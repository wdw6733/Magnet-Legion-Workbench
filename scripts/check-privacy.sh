#!/usr/bin/env bash
# 隐私检查：仓库与镜像默认内容不得包含任何个人数据
# （私有 IP 段地址、个人账号名、个人服务名等）。CI 中运行，命中即失败。
set -u
cd "$(dirname "$0")/.."

PATTERNS='192\.168\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+|66012943|WorkBuddy|Magpie|muse2api|workbuddy2api|Publish Hub|闲鱼|微信社区|acct-[0-9]'

HITS=$(grep -rnE "$PATTERNS" \
  --exclude-dir=node_modules --exclude-dir=dist --exclude-dir=__pycache__ \
  --exclude-dir=.pytest_cache --exclude-dir=.git \
  --exclude=package-lock.json --exclude=check-privacy.sh . || true)

if [ -n "$HITS" ]; then
  echo "隐私检查失败：发现疑似个人数据"
  echo "$HITS"
  exit 1
fi
echo "隐私检查通过"
