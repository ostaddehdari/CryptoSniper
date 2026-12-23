(() => {
  "use strict";
  const root = document.querySelector("[data-cornix-shell]");
  if (!root) return;

  const apiRoot = (root.dataset.apiRoot || "/").replace(/\/$/, "");
  const path = (value) => apiRoot + (value.startsWith("/") ? value : "/" + value);
  const quotes = [...document.querySelectorAll("[data-shell-market]")];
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
    if (document.hidden || inFlight || (!force && now - lastFetch < 1750)) return;
    inFlight = true;
    lastFetch = now;
    try {
      const response = await fetch(path("/api/v1/markets/header-ticker/?layout=exchanges"), {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" }
      });
      if (!response.ok) throw new Error("ticker unavailable");
      const payload = await response.json();
      const paint = (el, row, delta) => {
        const has = row?.price !== null && row?.price !== undefined;
        el.textContent = has ? fmt(row.price) : "—";
        el.classList.toggle("s32-quote-stale", !has || !!row.stale);
        el.title = has ? `${row.provider} · ${row.observed_at || "زمان نامعلوم"} · ${row.timestamp_source === "provider" ? "زمان صرافی" : "زمان دریافت"}${row.stale ? " · قدیمی" : ""}` : "ناموجود";
        if (delta) {
          const value = row?.change_percent;
          const num = Number(value);
          const valid = has && !row.stale && value !== null && value !== undefined && Number.isFinite(num);
          delta.textContent = valid ? `${num > 0 ? "+" : ""}${num.toFixed(2)}%` : "";
          delta.classList.toggle("s32-up", valid && num > 0);
          delta.classList.toggle("s32-down", valid && num < 0);
          delta.title = "تغییر نسبت به دریافت قبلی";
        }
      };
      quotes.forEach(el => {
        const [provider, symbol] = el.dataset.shellMarket.split(":");
        const delta = document.querySelector(`[data-shell-change="${el.dataset.shellMarket}"]`);
        paint(el, payload.markets?.[provider]?.[symbol], delta);
      });
      if (toman) paint(toman, payload.toman, null);
      if (status) status.textContent = payload.stale ? "داده قدیمی" : payload.unavailable ? "قیمت ناقص" : "قیمت عمومی";
    } catch (_) {
      // Shell remains usable if public price references are temporarily unavailable.
      if (status) status.textContent = "قیمت در دسترس نیست";
      [...quotes, toman].filter(Boolean).forEach(el => el.classList.add("s32-quote-stale"));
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
