# Agent军团工作台 · PC 端（Tauri 2 壳）

只是一个壳：窗口加载仓库根 `web/` 的 React 前端构建产物，业务状态全在 服务器 容器后端。
关掉 PC 任务照常跑；重新打开登录即可（token 与后端地址存本机 localStorage）。

## 首次使用

1. 先把容器后端跑起来（见仓库根 README / compose）。
2. 打开客户端，登录页「后端地址」填 服务器 地址，局域网 / Tailscale / NetBird 均可，
   如 `http://<服务器地址>:<端口>`（不要带 `/api`，前端会自动拼）。
3. 首次设总领导密码（或在 Web 版先设好，这里直接登录）。

## 本地开发

前置：Node ≥ 20、Rust stable、对应平台 Tauri 依赖
（Windows 需 WebView2 + MSVC；见 https://tauri.app/start/prerequisites/ ）。

```bash
cd clients/pc
npm install
npm run dev     # 自动起 web dev server(5173) 并开窗口
```

## 出包（CI）

```bash
cd clients/pc
npm install
npm run icon    # 由 src-tauri/icons/icon.png 生成全平台图标（.ico/.icns/各尺寸 PNG）
npm run build   # beforeBuildCommand 会自动 npm install + build web/，产物在 src-tauri/target/release/bundle/
```

Windows 安装包在 `bundle/nsis/` 或 `bundle/msi/`。
CI 建议：windows-latest runner + `dtolnay/rust-toolchain@stable` + 上面两条命令，
把 `bundle/` 上传为 release 资产。发版沿用小补丁习惯时，壳本身很少变，
主要更新在容器后端与 Web 前端，PC 端通常不用重装。
