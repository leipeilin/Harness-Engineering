/**
 * sse.js — SSE 实时推送
 * 订阅任务事件流，收到消息后触发详情刷新
 */

/**
 * 启动 SSE 连接，监听指定任务的实时事件
 * @param {string} taskId
 */
function startSSE(taskId) {
  // 关闭旧连接，避免重复订阅
  if (sseSource) { sseSource.close(); }

  sseSource = new EventSource(`${API}/api/tasks/${encodeURIComponent(taskId)}/stream`);

  sseSource.onmessage = (e) => {
    const msg = JSON.parse(e.data);

    // ping 心跳包，忽略
    if (msg.type === 'ping') return;

    // 状态变更或任务完成时刷新详情和任务列表
    if (msg.type === 'status' || msg.type === 'done') {
      loadTaskDetail(taskId);
      refreshTasks();
    }

    // 任务结束（完成或出错），关闭 SSE 连接
    if (msg.type === 'done' || msg.type === 'error') {
      sseSource.close();
      sseSource = null;
    }
  };

  sseSource.onerror = () => {
    sseSource.close();
    sseSource = null;
  };
}
