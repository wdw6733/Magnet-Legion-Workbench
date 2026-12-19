import type { CapacitorConfig } from '@capacitor/cli';

// Agent军团工作台安卓壳：加载 web/ 前端构建产物，业务状态全在 NAS 容器后端。
// 后端地址由前端存 localStorage.server_url，首次启动在登录页填写（局域网/Tailscale/NetBird）。
const config: CapacitorConfig = {
  appId: 'com.magnetlegion.workbench',
  appName: 'Agent军团工作台',
  webDir: '../../web/dist',
  server: {
    // 后端走局域网 http 时需要允许明文流量（AndroidManifest 里 usesCleartextTraffic 同步开启，见 README）。
    cleartext: true,
    androidScheme: 'http',
  },
  android: {
    allowMixedContent: true,
  },
};

export default config;
