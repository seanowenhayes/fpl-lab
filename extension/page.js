// Runs inside FPL's page, because FPL refuses the same request from an ordinary
// content script (HTTP 403): only requests from the page itself count as logged in.
// It makes two reads, as the console snippet does, and changes nothing on FPL.
// It never reads cookies, tokens or page storage itself.
(async () => {
  const WAITS = [0, 2000, 5000];    // the page may need a moment to set up the login

  async function read(path) {
    const r = await fetch(path, { credentials: "include" });
    if (!r.ok) throw new Error(`FPL answered HTTP ${r.status}`);
    return r.json();
  }

  let message;
  for (const wait of WAITS) {
    await new Promise((done) => setTimeout(done, wait));
    try {
      const entry = (await read("/api/me/")).player?.entry;
      if (!entry) throw new Error("you are not logged in to FPL");
      message = { entry, team: await read(`/api/my-team/${entry}/`) };
      break;
    } catch (e) {
      message = { problem: e.message };
    }
  }
  window.postMessage({ fplWorkspace: message }, location.origin);
})();
