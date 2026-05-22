/**
 * P2：预览面板状态。
 *
 * - openTaskId 非空表示侧拉抽屉显示中
 * - state 来自后端 /preview/status
 * - 控制 start / stop / refresh
 */
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { api, HttpError } from "../api";

export type PreviewState =
  | { kind: "idle" }
  | { kind: "starting" }
  | {
      kind: "running";
      port: number;
      previewUrl: string;
      proxyPath: string;
      runtimeKind?: string;
    }
  | {
      kind: "failed";
      failureClass?: string;
      errorMessage: string;
      logTail?: string;
    };

export const usePreviewStore = defineStore("preview", () => {
  const openTaskId = ref<string | null>(null);
  const state = ref<PreviewState>({ kind: "idle" });
  /** 强制 iframe 重载用的递增 nonce */
  const reloadNonce = ref(0);

  const isOpen = computed(() => openTaskId.value !== null);

  async function open(taskId: string) {
    openTaskId.value = taskId;
    await refreshStatus();
    if (state.value.kind === "idle") {
      // 还没起，自动 start
      await start();
    }
  }

  function close() {
    openTaskId.value = null;
    state.value = { kind: "idle" };
  }

  async function refreshStatus() {
    if (!openTaskId.value) return;
    try {
      const s = await api.previewStatus(openTaskId.value);
      if (s.status === "running" && s.port && s.proxy_path) {
        state.value = {
          kind: "running",
          port: s.port,
          previewUrl: s.preview_url || "",
          proxyPath: s.proxy_path,
          runtimeKind: s.runtime_kind,
        };
      } else {
        state.value = { kind: "idle" };
      }
    } catch (e) {
      const msg = e instanceof HttpError ? e.detail : String(e);
      state.value = { kind: "failed", errorMessage: msg };
    }
  }

  async function start() {
    if (!openTaskId.value) return;
    state.value = { kind: "starting" };
    try {
      const r = await api.startPreview(openTaskId.value);
      if (r.status === "running" || r.status === "already_running") {
        state.value = {
          kind: "running",
          port: r.port || 0,
          previewUrl: r.preview_url || "",
          proxyPath: r.proxy_path || "",
          runtimeKind: r.runtime_kind,
        };
        bumpReload();
      } else {
        state.value = {
          kind: "failed",
          failureClass: r.failure_class,
          errorMessage: r.error_message || "未知失败",
          logTail: r.log_tail,
        };
      }
    } catch (e) {
      const msg = e instanceof HttpError ? e.detail : String(e);
      state.value = { kind: "failed", errorMessage: msg };
    }
  }

  async function stop() {
    if (!openTaskId.value) return;
    try {
      await api.stopPreview(openTaskId.value);
    } catch {
      /* ignore */
    }
    state.value = { kind: "idle" };
  }

  function bumpReload() {
    reloadNonce.value += 1;
  }

  return {
    openTaskId,
    state,
    reloadNonce,
    isOpen,
    open,
    close,
    refreshStatus,
    start,
    stop,
    bumpReload,
  };
});
