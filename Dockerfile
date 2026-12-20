# Magnet Legion Workbench —— 全量镜像（CI / GHCR 用这个）
#
# 分工说明（与 server/Dockerfile 不冲突）：
#   - 根 Dockerfile（本文件）：多阶段构建，先在 node 阶段构建 web 前端，
#     再把 server 后端 + web/dist 一起打进 python 运行时镜像。
#     CI（.github/workflows/docker.yml）与 deploy/docker-compose.build.yml 用它，
#     产物即 NAS 上跑的完整镜像：后端 API + 容器直出 Web 前端（/app/static）。
#   - server/Dockerfile：后端单独开发/调试用的镜像，只含 server/，不含前端，
#     构建上下文是 server/ 目录本身。两者端口（8930）与 DATA_DIR=/data 约定一致，
#     只是打包范围不同，不会互相覆盖。
#
# 约定：后端入口为 server/app/main.py 中的 FastAPI 实例 `app`
#       （可用环境变量 APP_MODULE 覆盖，如 main:app）；
#       依赖清单 server/requirements.txt；前端构建产物 web/dist。

# ---------- 阶段 1：构建前端 ----------
FROM node:20-alpine AS web-build
WORKDIR /build/web
COPY web/package.json web/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY web/ ./
RUN npm run build

# ---------- 阶段 2：运行时 ----------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data \
    PORT=8930 \
    APP_MODULE=app.main:app \
    STATIC_DIR=/app/static

WORKDIR /app

# 代码渲染适配器：headless chromium 逐帧截图 + ffmpeg 合成 MP4
RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium ffmpeg fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

# 先装依赖（利用层缓存），requirements.txt 不存在时跳过
COPY server/requirements.txt* /tmp/
RUN if [ -f /tmp/requirements.txt ]; then \
      pip install --no-cache-dir -r /tmp/requirements.txt; \
    fi

# 后端代码 + 前端构建产物（容器直出 Web 版）
COPY server/ /app/
COPY --from=web-build /build/web/dist /app/static

# 数据与密钥目录（compose 会挂载覆盖）
RUN mkdir -p /data /secrets
VOLUME ["/data"]

EXPOSE 8930

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8930/api/health', timeout=4).status == 200 else 1)"

CMD ["sh", "-c", "exec uvicorn ${APP_MODULE} --host 0.0.0.0 --port ${PORT}"]
