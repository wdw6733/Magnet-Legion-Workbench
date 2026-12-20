FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git curl ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY agent.py /app/agent.py
VOLUME ["/workspace"]
EXPOSE 8932
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://127.0.0.1:8932/health || exit 1
CMD ["python3", "/app/agent.py"]
