// Sends the team to the dashboard on this Mac, and shows the result on the icon.
const RECEIVER = chrome.runtime.getManifest().host_permissions[0].replace("/*", "");
const FPL = "https://fantasy.premierleague.com";
const GREEN = "#1a7f37", GREY = "#57606a", RED = "#b42318";

// Content scripts can read this storage by default. Only this extension's own pages may.
const ready = chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

async function post(path, body) {
  await ready;
  const { key } = await chrome.storage.local.get("key");
  if (!key) return { badge: "KEY", color: RED, text: "Click to paste the dashboard's key" };
  let response, reply;
  try {
    response = await fetch(RECEIVER + path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-FPL-Key": key },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(10000),
    });
    reply = await response.json();
  } catch {
    return { badge: "OFF", color: GREY,
      text: "The dashboard is not running. Start ./weekly ui, then reload the FPL page" };
  }
  if (response.ok) return { ok: true, badge: "OK", color: GREEN, text: reply.message };
  if (response.status === 409) return { badge: "WAIT", color: GREY, text: reply.message };
  return { badge: "!", color: RED, text: reply.message };
}

function show(tabId, { badge, color, text }) {
  // The tab may have closed in the meantime, which is not a problem.
  const ignore = () => {};
  chrome.action.setBadgeText({ tabId, text: badge }).catch(ignore);
  chrome.action.setBadgeBackgroundColor({ tabId, color }).catch(ignore);
  chrome.action.setTitle({ tabId, title: `FPL workspace: ${text}` }).catch(ignore);
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id) return;
  if (sender.origin === location.origin && message.check) {         // the options page
    post("/check", {}).then(reply);
    return true;                                                    // replies later
  }
  if (sender.origin !== FPL || !sender.tab) return;
  if (message.problem) {
    show(sender.tab.id, { badge: "!", color: RED, text: String(message.problem) });
  } else {
    post("/team", { entry: message.entry, team: message.team })
      .then((result) => show(sender.tab.id, result));
  }
});

chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
