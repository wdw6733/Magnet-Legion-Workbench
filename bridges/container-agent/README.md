# 容器智能体（container-agent）

常开在服务器容器里的智能体：工作台 webhook 派单，工具循环调 OpenAI 兼容模型，
工具含 shell（工作区沙箱+危险命令黑名单）/文件/Git/ffmpeg/HTTP GET，回调工作台报进度与结果。

## 部署
1. 复制本目录到服务器，写 `.env`（600）：AGENT_SECRET / WORKBENCH_URL / AGENT_TOKEN /
   MODEL_BASE_URL / MODEL_API_KEY / MODEL_NAME（见 agent.py 头部说明）。
2. `docker compose up -d --build`，健康检查 `curl http://<服务器地址>:8932/health`。
3. 工作台建「容器智能体」成员：服务地址 `http://<服务器地址>:8932/hook`，
   共享密钥填 AGENT_SECRET；生成回调 Token 填回 .env 的 AGENT_TOKEN 后重启容器。

只建议局域网/组网访问，不暴露公网。不给 Docker socket。
