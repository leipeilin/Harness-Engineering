import { defineConfig, presetUno, presetIcons, presetAttributify } from "unocss";

export default defineConfig({
  presets: [
    presetUno({ dark: "media" }), // 跟随系统主题
    presetAttributify(),
    presetIcons({ scale: 1.1, warn: false }),
  ],
  theme: {
    colors: {
      brand: {
        50: "#eef2ff",
        100: "#e0e7ff",
        200: "#c7d2fe",
        300: "#a5b4fc",
        400: "#818cf8",
        500: "#6366f1",
        600: "#4f46e5",
        700: "#4338ca",
        800: "#3730a3",
        900: "#312e81",
      },
    },
    fontFamily: {
      sans: '"Inter", "PingFang SC", "Helvetica Neue", -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif',
      mono: '"JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
    },
  },
  shortcuts: {
    "btn-base":
      "inline-flex items-center justify-center gap-1.5 rounded-lg px-3.5 h-9 text-sm font-medium transition-all duration-150 select-none focus-visible:(outline-none ring-2 ring-brand-500/40) disabled:(opacity-50 cursor-not-allowed)",
    "btn-primary":
      "btn-base bg-brand-600 hover:bg-brand-500 text-white shadow-sm",
    "btn-ghost":
      "btn-base bg-transparent hover:bg-[var(--surface-2)] text-[var(--text-1)]",
    "btn-soft":
      "btn-base bg-[var(--surface-2)] hover:bg-[var(--surface-3)] text-[var(--text-1)]",
    "card":
      "rounded-xl bg-[var(--surface-1)] border border-[var(--border-1)] shadow-sm",
    "chip":
      "inline-flex items-center gap-1 px-2 h-6 rounded-full text-xs font-medium",
  },
});
