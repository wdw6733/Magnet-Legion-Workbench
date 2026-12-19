# Agent军团工作台 · 安卓端（Capacitor 壳）

只是一个壳：WebView 加载仓库根 `web/` 的 React 前端构建产物，业务状态全在 服务器 容器后端。
前端已做手机窄屏适配（单列 + 频道/成员抽屉）。

## 首次使用

1. 先把容器后端跑起来（见仓库根 README / compose）。
2. 装上 APK 打开，登录页「后端地址」填 服务器 地址，
   如 `http://<服务器地址>:<端口>`（不要带 `/api`，前端自动拼）；
   在外用 Tailscale / NetBird 地址。
3. 登录总领导账号即可，token 与后端地址存本机 localStorage。

## 生成安卓工程（只需一次，产物提交进仓库）

前置：Node ≥ 20、JDK 21、Android SDK（或 Android Studio）。

```bash
cd clients/android
npm install
npm run build:web     # 先产出 ../../web/dist
npm run add:android   # 生成 android/ 原生工程
```

生成后检查 `android/app/src/main/AndroidManifest.xml`：
局域网 http 后端需要明文流量，在 `<application>` 上加
`android:usesCleartextTraffic="true"`（capacitor.config.ts 已开 cleartext，
但 Manifest 属性以原生工程为准）。同时确认有
`<uses-permission android:name="android.permission.INTERNET" />`（Capacitor 默认带）。

应用图标：把 `clients/pc/src-tauri/icons/icon.png` 复制为
`android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png` 等各密度，
或用 Android Studio 的 Image Asset 工具从该 PNG 生成。

## 出包

```bash
cd clients/android
npm install
npm run apk:debug     # 调试包：android/app/build/outputs/apk/debug/
npm run apk:release   # 正式包（需在 android/ 配置签名 keystore，keystore 不进仓库）
```

`sync` 脚本会自动先构建 web 再 `cap sync`，前端改完重跑即可，不用动原生工程。

CI 建议：ubuntu runner + JDK 21 + Android SDK，
`npm ci && npm run apk:debug`（或 release + secrets 注入 keystore），
APK 上传为 release 资产。壳很少变，主要更新在容器与 Web 端。
