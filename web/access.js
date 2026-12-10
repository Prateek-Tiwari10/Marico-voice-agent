// Demo access code. When the server asks for one (401), an in-page card asks for it, the code
// is kept in this browser (shared by the dashboard and the call page) and sent with every API
// call. Without a code on the server nothing changes.

(() => {
  const KEY = "marico-demo-access-code";
  const originalFetch = window.fetch.bind(window);
  let pending = null;

  const stored = () => localStorage.getItem(KEY) || "";

  // A link like /?code=XYZ saves the code, then takes it out of the address bar.
  const params = new URLSearchParams(location.search);
  const fromUrl = (params.get("code") || "").trim();
  if (params.has("code")) {
    if (fromUrl) localStorage.setItem(KEY, fromUrl);
    params.delete("code");
    const query = params.toString();
    history.replaceState(null, "", location.pathname + (query ? `?${query}` : "") + location.hash);
  }

  function showCard(message) {
    const overlay = document.createElement("div");
    overlay.className = "access-overlay";
    overlay.innerHTML = `
      <form class="panel access-card">
        <h2>Enter access code</h2>
        <p class="muted">This demo is protected. The code is shared with you separately.</p>
        <input type="password" autocomplete="off" aria-label="Access code" required>
        <p class="access-error" hidden></p>
        <button type="submit" class="primary">Continue</button>
      </form>`;
    const error = overlay.querySelector(".access-error");
    error.textContent = message;
    error.hidden = !message;
    document.body.append(overlay);
    const input = overlay.querySelector("input");
    input.focus();
    return new Promise((resolve) => {
      overlay.querySelector("form").addEventListener("submit", (event) => {
        event.preventDefault();
        const code = input.value.trim();
        if (!code) return;
        overlay.remove();
        resolve(code);
      });
    });
  }

  // Requests that fail together share one card.
  function askForCode(message) {
    pending ??= showCard(message).finally(() => {
      pending = null;
    });
    return pending;
  }

  function send(url, options, code) {
    const headers = { ...(options.headers || {}), "X-Access-Code": code };
    return originalFetch(url, { ...options, headers });
  }

  window.fetch = async (url, options = {}) => {
    if (!String(url).startsWith("/api/")) return originalFetch(url, options);
    for (;;) {
      const code = stored();
      const response = await send(url, options, code);
      if (response.status !== 401) return response;
      // Another request may already have saved a new code; try that before asking.
      if (stored() !== code) continue;
      const entered = await askForCode(code ? "Wrong access code, please try again" : "");
      localStorage.setItem(KEY, entered);
    }
  };

  // "Change access code" in the header, only when the server asks for one.
  async function addChangeLink() {
    try {
      const health = await (await originalFetch("/api/health")).json();
      if (!health.access_code_required) return;
    } catch {
      return;
    }
    const controls = document.querySelector("header .controls");
    if (!controls) return;
    const link = document.createElement("a");
    link.href = "#";
    link.className = "access-change";
    link.textContent = "Change access code";
    link.addEventListener("click", async (event) => {
      event.preventDefault();
      localStorage.setItem(KEY, await askForCode(""));
      location.reload();
    });
    controls.append(link);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addChangeLink);
  } else {
    addChangeLink();
  }
})();
