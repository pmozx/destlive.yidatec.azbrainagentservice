import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

// 浏览器只访问本前端；/api 代理到 GSI BFF（Spring 样例默认 8080）。
// 前端不直连 AI 服务，也不持签名密钥。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    plugins: [vue()],
    server: {
      port: 5173,
      proxy: {
        '/api': {
          target: env.BFF_BASE_URL || 'http://127.0.0.1:8080',
          changeOrigin: true,
        },
      },
    },
  }
})
