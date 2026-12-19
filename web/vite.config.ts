import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// base './' 让同一份构建产物既能被容器同源直出，也能被 Tauri/Capacitor 壳以本地文件加载。
export default defineConfig({
  plugins: [react()],
  base: './',
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8930',
    },
  },
});
