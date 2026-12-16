import vue from '@vitejs/plugin-vue'
import { defineConfig, loadEnv } from 'vite'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    // 生产构建可把静态资源指向 CDN；未配置时保持同源部署
    base: env.VITE_CDN_BASE || '/',
    plugins: [vue()],
    server: {
      // 本地开发也走相对路径 /api，由这里代理到本机后端；ws 用于聊天长连接
      proxy: {
        '/api': { target: 'http://127.0.0.1:8001', changeOrigin: true, ws: true },
        '/static': { target: 'http://127.0.0.1:8001', changeOrigin: true },
        '/health': { target: 'http://127.0.0.1:8001', changeOrigin: true },
      },
    },
    build: {
      assetsDir: 'assets',
      sourcemap: false,
    },
  }
})
