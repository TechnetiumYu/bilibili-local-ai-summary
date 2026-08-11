const NATIVE_HOST = "com.biliai.launcher";

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "start-local-service") return false;

  chrome.runtime.sendNativeMessage(
    NATIVE_HOST,
    {action: "start"},
    (response) => {
      if (chrome.runtime.lastError) {
        sendResponse({ok: false, error: chrome.runtime.lastError.message});
        return;
      }
      sendResponse(response || {ok: false, error: "本地启动器没有返回结果"});
    }
  );
  return true;
});
