const result = document.getElementById("result");

document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.getElementById("key");
  result.textContent = "Checking…";
  await chrome.storage.local.set({ key: input.value.trim() });
  input.value = "";
  const got = await chrome.runtime.sendMessage({ check: true });
  result.textContent = `Key saved. ${got.text}.`;
});

chrome.storage.local.get("key").then(({ key }) => {
  if (key) result.textContent = "A key is saved. Paste another to replace it.";
});
