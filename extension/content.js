(() => {
  const BUTTON_ID = "bili-local-ai-summary-button";
  const API = "http://127.0.0.1:8765";
  let polling = null;

  function setState(button, state, text) {
    button.dataset.state = state;
    button.textContent = text;
  }

  async function fetchHealth() {
    const response = await fetch(`${API}/api/health`);
    if (!response.ok) throw new Error("本地服务健康检查失败");
    return response.json();
  }

  async function ensureLocalService(button) {
    try {
      return await fetchHealth();
    } catch (_) {
      setState(button, "working", "正在启动本地服务…");
    }

    const result = await new Promise((resolve) => {
      chrome.runtime.sendMessage({type: "start-local-service"}, (response) => {
        if (chrome.runtime.lastError) {
          resolve({ok: false, error: chrome.runtime.lastError.message});
          return;
        }
        resolve(response || {ok: false, error: "扩展后台没有响应"});
      });
    });
    if (!result.ok) throw new Error(result.error || "无法启动本地服务");
    return fetchHealth();
  }

  async function pollJob(button, job) {
    clearInterval(polling);
    polling = setInterval(async () => {
      try {
        const response = await fetch(`${API}/api/jobs/${job.id}`);
        const current = await response.json();
        if (!response.ok) throw new Error(current.error || "读取任务失败");
        setState(button, "working", `${current.progress}% ${current.message || "处理中"}`);
        if (current.status === "completed") {
          clearInterval(polling);
          setState(button, "done", "✓ 报告已生成");
        } else if (current.status === "failed") {
          clearInterval(polling);
          setState(button, "error", "处理失败，点击重试");
          button.title = current.error || "处理失败";
        }
      } catch (error) {
        clearInterval(polling);
        setState(button, "error", "本地服务已断开");
        button.title = String(error);
      }
    }, 2000);
  }

  async function submit(button) {
    const reportWindow = window.open("about:blank", "_blank");
    setState(button, "working", "正在连接本地服务…");
    try {
      await ensureLocalService(button);
      const response = await fetch(`${API}/api/jobs`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({url: location.href, title: document.title})
      });
      const job = await response.json();
      if (!response.ok) throw new Error(job.error || "提交任务失败");
      if (reportWindow) reportWindow.location.href = job.report_url;
      setState(button, "working", "0% 已加入处理队列");
      pollJob(button, job);
    } catch (error) {
      if (reportWindow) reportWindow.close();
      setState(button, "error", "自动启动失败，点击重试");
      button.title = String(error);
      alert(`B站本地 AI 总结：${error}\n\n请在 Edge 扩展管理页重新加载本扩展；若仍失败，可手动运行 start.bat。`);
    }
  }

  function mount() {
    if (document.getElementById(BUTTON_ID)) return;
    const button = document.createElement("button");
    button.id = BUTTON_ID;
    button.type = "button";
    button.textContent = "AI 总结";
    button.title = "本地下载音频、转写并生成内容分析";
    button.addEventListener("click", () => submit(button));
    document.documentElement.appendChild(button);
  }

  mount();
  new MutationObserver(mount).observe(document.documentElement, {childList: true, subtree: true});
})();
