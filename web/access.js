// Demo access code. When the server asks for one (401), the page asks once, keeps it in
// this browser and sends it with every API call. Without a code on the server nothing changes.

(() => {
  const KEY = "marico-demo-access-code";
  const originalFetch = window.fetch.bind(window);

  async function send(url, options, code) {
    const headers = { ...(options.headers || {}), "X-Access-Code": code };
    return originalFetch(url, { ...options, headers });
  }

  window.fetch = async (url, options = {}) => {
    if (!String(url).startsWith("/api/")) return originalFetch(url, options);
    const used = localStorage.getItem(KEY) || "";
    let response = await send(url, options, used);
    if (response.status !== 401) return response;

    // Another request may already have asked for the code; only ask if nothing new was saved.
    let code = localStorage.getItem(KEY) || "";
    if (code === used) {
      code = (window.prompt("Enter the demo access code") || "").trim();
      if (!code) return response;
      localStorage.setItem(KEY, code);
    }
    response = await send(url, options, code);
    if (response.status === 401) localStorage.removeItem(KEY);
    return response;
  };
})();
