import { defineConfig, loadEnv } from "vite";
import vue from "@vitejs/plugin-vue";
import UnoCSS from "unocss/vite";
import { fileURLToPath, URL } from "node:url";
import { resolve } from "node:path";

// 构建输出目录指向 web/static，使 FastAPI (web/server.py) 直接挂载
const STATIC_OUTDIR = resolve(__dirname, "../web/static");

export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.VITE_API_BASE_URL || "http://127.0.0.1:8080";
  return {
    base: "/static/",
    plugins: [vue(), UnoCSS()],
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
      },
    },
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: false,
      proxy: {
        "/api": { target: apiTarget, changeOrigin: true },
      },
    },
    build: {
      outDir: STATIC_OUTDIR,
      emptyOutDir: true,
      assetsDir: "assets",
      sourcemap: false,
      target: "es2020",
      rollupOptions: {
        output: {
          manualChunks: {
            vue: ["vue", "pinia"],
            md: ["markdown-it", "highlight.js"],
          },
        },
      },
    },
  };
});
