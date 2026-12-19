# syntax=docker/dockerfile:1
# Agent 军团工作台后端：多阶段构建，非 root 运行，前端静态目录占位 /app/static
# 前端构建产物如需打进镜像，在 CI 中把 web/dist 拷到 server/static/ 后取消下面 COPY static 一行注释。

FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM python:3.12-slim AS runtime
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PORT=8930 \
    DATA_DIR=/data \
    STATIC_DIR=/app/static
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY app ./app
# COPY static ./static
RUN mkdir -p /app/static /data \
 && useradd --system --uid 10001 --home /app appuser \
 && chown -R appuser:appuser /app /data
USER appuser
VOLUME ["/data"]
EXPOSE 8930
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8930')}/api/health\", timeout=3)"
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8930}"]
