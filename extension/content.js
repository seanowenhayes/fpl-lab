// Page scripts cannot reach the extension, so this passes page.js's message on.
window.addEventListener("message", (event) => {
  if (event.source !== window || event.origin !== location.origin) return;
  const message = event.data?.fplWorkspace;
  if (message && typeof message === "object") chrome.runtime.sendMessage(message);
});
