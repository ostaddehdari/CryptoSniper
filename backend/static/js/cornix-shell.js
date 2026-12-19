(() => {
  "use strict";
  const root = document.querySelector("[data-cornix-shell]");
  if (!root) return;

  const apiRoot = (root.dataset.apiRoot || "/").replace(/\/$/, "");
  const path = (value) => apiRoot + (value.startsWith("/") ? value : "/" + value);
  const usd = document.querySelector("[data-shell-usdt-usd]");
  const toman = document.querySelector("[data-shell-usdt-toman]");
  const clock = document.querySelector("[data-shell-live-time]");
  const status = document.querySelector("[data-shell-price-status]");
  let inFlight = false;
  let lastFetch = 0;

  const fmt = (value) => {
    if (value === null || value === undefined || value === "") return "—";
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(number);
  };

  async function refreshTicker(force = false) {
    const now = Date.now();
    if (clock) {
      clock.textContent = new Date().toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit"
      });
    }
    if (document.hidden || inFlight || (!force && now - lastFetch < 2000)) return;
    inFlight = true;
    lastFetch = now;
    try {
      const response = await fetch(path("/api/v1/markets/header-ticker/"), {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" }
      });
      if (!response.ok) throw new Error("ticker unavailable");
      const payload = await response.json();
      if (usd) usd.textContent = fmt(payload.usdt_usd);
      if (toman) toman.textContent = fmt(payload.usdt_toman);
      if (status) status.textContent = payload.stale ? "داده قدیمی" : payload.unavailable ? "قیمت ناقص" : "قیمت عمومی";
      if (usd) usd.title = `${payload.sources?.usdt_usd || "منبع نامعلوم"} · ${payload.source_times?.usdt_usd || "زمان نامعلوم"}`;
      if (toman) toman.title = `${payload.sources?.usdt_toman || "منبع نامعلوم"} · ${payload.source_times?.usdt_toman || "زمان نامعلوم"} · ${payload.units?.usdt_toman || "IRT"}`;
    } catch (_) {
      // Shell remains usable if public price references are temporarily unavailable.
      if (status) status.textContent = "قیمت در دسترس نیست";
    } finally {
      inFlight = false;
    }
  }

  refreshTicker(true);
  setInterval(() => refreshTicker(false), 2000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshTicker(true);
  });
})();
